'use strict';
const $ = id => document.getElementById(id);
const categories = [
  {id:'application', label:'软件本体', color:'#62b59b'},
  {id:'data', label:'用户数据', color:'#add779'},
  {id:'cache', label:'缓存', color:'#edc171'},
  {id:'logs', label:'日志', color:'#b6a3d2'},
  {id:'models', label:'模型', color:'#7ab8d2'}
];
let report = null, mode = 'allocated', busy = false, message = '', selected = null, homePath = '';
let toastTimer;
function send(action, value = null) { window.webkit.messageHandlers.bridge.postMessage({action, value}); }
function el(tag, cls, content) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (content !== undefined) node.textContent = content;
  return node;
}
function icon(name) {
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg'), use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '#'+name); svg.setAttribute('aria-hidden', 'true'); svg.append(use); return svg;
}
function pieces(bytes) {
  if (!bytes) return ['0','B'];
  const units = ['B','KB','MB','GB','TB','PB'], exp = Math.min(Math.floor(Math.log(bytes)/Math.log(1000)), units.length-1);
  const value = bytes/(1000**exp);
  return [value.toLocaleString('zh-CN', {maximumFractionDigits:exp===0?0:exp>=3||value<10?2:1}), units[exp]];
}
function fmt(bytes) { return pieces(bytes).join(' '); }
function exact(bytes) { return bytes.toLocaleString('zh-CN')+' 字节'; }
function total(paths) { return paths.reduce((sum,p) => sum+p[mode],0); }
function sums(paths) { return categories.map(c => total(paths.filter(p => p.category===c.id))); }
function key(c) {
  const span = el('span','key-name'), dot = el('i');
  dot.style.backgroundColor = c.color; span.append(dot,document.createTextNode(c.label)); return span;
}
function paintBar(node, values) {
  node.replaceChildren();
  values.forEach((size,i) => {
    if (!size) return;
    const part = el('i'); part.style.flexGrow = size; part.style.backgroundColor = categories[i].color;
    part.title = categories[i].label+' · '+fmt(size); node.append(part);
  });
}
function appIcon(app) {
  if (!app.icon) return el('span','app-icon fallback',app.name.slice(0,1));
  const img = el('img','app-icon'); img.alt = ''; img.src = app.icon; return img;
}
function updateStatus() {
  if (message) { $('status').textContent = message; return; }
  if (!report) { $('status').textContent = '等待扫描'; return; }
  const date = new Date(report.date);
  const skipped = report.apps.flatMap(a=>a.paths).reduce((n,p)=>n+p.skipped,0);
  $('status').textContent = '上次扫描 '+date.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false})+(skipped?' · '+skipped+' 项未能读取':'');
}
function renderOverview() {
  const paths = report ? report.apps.flatMap(a=>a.paths) : [], values = sums(paths);
  const [value,unit] = pieces(total(paths));
  $('total').replaceChildren(report?document.createTextNode(value):document.createTextNode('—'));
  if (report) $('total').append(el('small','',unit));
  $('total').title = report?exact(total(paths)):'';
  $('total-label').textContent = mode==='allocated'?'磁盘占用合计':'逻辑大小合计';
  $('size-head').textContent = mode==='allocated'?'磁盘占用':'逻辑大小';
  const customCount = report?.apps.filter(a=>a.custom).length || 0;
  $('scope-count').textContent = report?(report.apps.length-customCount)+' 款软件'+(customCount?'  ·  '+customCount+' 个自选目录':'')+'  ·  '+paths.length+' 个统计位置':busy?'正在识别软件和目录':'等待扫描结果';
  paintBar($('overall-bar'),values);
  $('legend').replaceChildren(...categories.map((c,i) => {
    const item = el('div','legend-item'); item.append(key(c),el('span','legend-value',report?fmt(values[i]):'—')); return item;
  }));
  $('app-count').textContent = report?report.apps.length:'—';
  updateStatus(); renderRows();
}
function renderRows() {
  const rows = $('rows'); rows.replaceChildren();
  if (!report && busy) {
    for(let i=0;i<4;i++) rows.append(el('div','skeleton'));
    return;
  }
  const q = $('query').value.trim().toLocaleLowerCase();
  const apps = (report?.apps||[]).filter(a => a.name.toLocaleLowerCase().includes(q));
  const byName = (a,b)=>a.name.localeCompare(b.name,'zh-CN');
  apps.sort($('sort').value==='name'?byName:(a,b)=>total(b.paths)-total(a.paths)||byName(a,b));
  if (!apps.length) {
    const empty = el('div','empty'); empty.append(el('strong','',q?'没有匹配的软件':report?'未发现可统计的软件':'尚无扫描结果'));
    empty.append(document.createTextNode(q?'试试其他软件名称。':report?'可以添加软件或数据目录来测量占用。':'点击右上方的扫描按钮查看本机占用。'));rows.append(empty);return;
  }
  for (const app of apps) {
    const row = el('button','app-row row-grid'); row.type='button'; row.setAttribute('aria-label',app.name+'，'+fmt(total(app.paths))+'，查看详情');
    const name = el('span','app-cell'); name.append(appIcon(app),el('span','app-name',app.name));
    const composition = el('span','row-vis'), bar = el('span','bar rowbar'); paintBar(bar,sums(app.paths)); composition.append(bar);
    const arrow = icon('chevron'); arrow.classList.add('arrow');
    const amount = el('span','num app-size',fmt(total(app.paths))); amount.title = exact(total(app.paths));
    row.append(name,composition,amount,arrow); row.addEventListener('click',()=>openDetail(app)); rows.append(row);
  }
}
function openDetail(app) {
  selected = app.id;
  const body = $('detail-body');body.replaceChildren();
  const title = el('div','detail-title'); title.append(appIcon(app),el('h2','',app.name)); body.append(title);
  const metric = el('div','detail-amount');metric.append(el('span','',mode==='allocated'?'磁盘占用':'逻辑大小'),el('strong','',fmt(total(app.paths))));body.append(metric);
  if (app.custom) body.append(el('p','detail-note',app.paths.length?'此项是手动添加的目录。':'此自定义目录已移动或当前不可用。'));
  else if (!app.paths.some(p=>p.category==='application')) body.append(el('p','detail-note','在已识别的位置只发现了软件数据。'));
  for (const c of categories) {
    const entries = app.paths.filter(p=>p.category===c.id).sort((a,b)=>b[mode]-a[mode]||a.path.localeCompare(b.path));
    if (!entries.length) continue;
    const group = el('details','group');group.open=true;
    const summary = el('summary');summary.append(key(c),el('span','group-total',fmt(total(entries))));group.append(summary);
    for (const p of entries) {
      const path = p.path.startsWith(homePath+'/')?'~'+p.path.slice(homePath.length):p.path;
      const row = el('div','path-row'), label = el('span','path-label',path); label.title=p.path;
      if(p.skipped) label.append(el('span','warn','（'+p.skipped+' 项未能读取）'));
      const reveal = el('button','icon-btn'); reveal.title='在访达中显示';reveal.setAttribute('aria-label','在访达中显示 '+path);reveal.append(icon('folder'));reveal.addEventListener('click',()=>send('reveal',p.path));
      const amount=el('span','path-value',fmt(p[mode]));amount.title=exact(p[mode]);
      row.append(label,amount,reveal);group.append(row);
    }
    body.append(group);
  }
  if (app.custom) {
    const actions=el('div','dialog-actions'),remove=el('button','button','移出统计');remove.addEventListener('click',()=>send('remove',app.id));actions.append(remove);body.append(actions);
  }
  if(!$('detail').open){$('detail').showModal();$('detail').scrollTop=0;}
}
function setBusy(value) {
  busy=value; $('scan-icon').setAttribute('href',value?'#stop':'#refresh');
  $('scan-label').textContent=value?'取消扫描':report?'重新扫描':'开始扫描';
}
function toast(value) {
  $('toast').textContent=value;$('toast').hidden=false;clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>{$('toast').hidden=true;},3500);
}
window.nativeEvent = function(event, data) {
  if(event==='home') homePath=data;
  if(event==='start'){setBusy(true);message='正在查找本机 AI 软件…';renderOverview();}
  if(event==='progress'){message='正在统计 '+data.name+'  ·  '+data.done+' / '+data.count+' 个位置';updateStatus();}
  if(event==='cancel'){setBusy(false);message=report?'扫描已取消，当前显示上次结果':'扫描已取消';renderOverview();}
  if(event==='result'){
    report=data;message='';setBusy(false);renderOverview();$('supported').textContent=data.supported.join('、');
    if($('detail').open){const app=data.apps.find(a=>a.id===selected);if(app)openDetail(app);else $('detail').close();}
  }
  if(event==='toast')toast(data);
  if(event==='search'){$('query').focus();$('query').select();}
};
function showHelp(){ $('help').showModal(); }
$('scan').onclick=()=>send(busy?'cancel':'scan');
$('add').onclick=()=>send('add'); $('info').onclick=showHelp;
$('sort').onchange=renderRows; $('query').oninput=renderRows;
document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>{
  mode=b.dataset.mode;
  document.querySelectorAll('[data-mode]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));
  renderOverview();
});
document.querySelectorAll('dialog').forEach(d=>{
  d.querySelector('.close').onclick=()=>d.close();
  d.addEventListener('click',e=>{if(e.target===d){const r=d.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)d.close();}});
});
$('supported').textContent='扫描完成后显示支持的软件列表。';
renderOverview();send('ready');
