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
let selectedChange = null, showAllChanges = false, showScopeChanges = false;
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
  updateStatus(); renderRows(); renderSnapshot();
}

const scopeLabels = {
  added: '新纳入统计', removed: '本次未纳入', scopeChanged: '统计范围变化', unavailable: '读数不完整'
};
function deltaKey() { return mode === 'allocated' ? 'allocatedDelta' : 'logicalDelta'; }
function modeLabel() { return mode === 'allocated' ? '磁盘占用' : '逻辑大小'; }
function shortPath(path) { return homePath && path.startsWith(homePath + '/') ? '~' + path.slice(homePath.length) : path; }
function snapshotTime(time) {
  return new Date(time).toLocaleString('zh-CN', {
    year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false
  });
}
function deltaText(value) { return (value > 0 ? '+' : value < 0 ? '−' : '') + fmt(Math.abs(value)); }
function deltaNode(value) {
  const node = el('span', 'delta-number ' + (value > 0 ? 'increase' : value < 0 ? 'decrease' : 'neutral'), deltaText(value));
  node.title = (value > 0 ? '+' : '') + exact(value);
  return node;
}
function visibleDirectories(path) { return (path.directories || []).filter(d => d[deltaKey()] !== 0); }
function changedPaths(app) {
  return app.paths.filter(p => p.status === 'changed' && (p[deltaKey()] !== 0 || visibleDirectories(p).length));
}
function scopePaths(app) { return app.paths.filter(p => Object.prototype.hasOwnProperty.call(scopeLabels, p.status)); }
function changeRow(app, scopeOnly = false) {
  const row = el('button', 'change-row');
  row.type = 'button';
  const current = report.apps.find(a => a.id === app.id);
  const name = el('span', 'change-name');
  name.append(appIcon(current || app), el('span', 'app-name', app.name));
  row.append(name);
  if (scopeOnly) {
    const count = scopePaths(app).length;
    row.append(el('span', 'scope-count', count + ' 个位置'));
    row.setAttribute('aria-label', app.name + '，查看 ' + count + ' 个统计范围或读取状态有变化的位置');
  } else {
    row.append(deltaNode(app[deltaKey()]));
    row.setAttribute('aria-label', app.name + '，' + modeLabel() + '净变化 ' + deltaText(app[deltaKey()]) + '，查看目录');
  }
  const arrow = icon('chevron'); arrow.classList.add('arrow'); row.append(arrow);
  row.addEventListener('click', () => openChange(app, scopeOnly));
  return row;
}
function renderSnapshot() {
  const body = $('snapshot-body'), dates = $('snapshot-dates'), amount = $('snapshot-total');
  const snapshot = report?.snapshot;
  body.replaceChildren(); amount.replaceChildren(); amount.hidden = true;
  if (!report) {
    dates.textContent = busy ? '正在扫描，完成后将建立或读取快照。' : '完成扫描后可查看快照。';
    return;
  }
  if (report.snapshotError || !snapshot) {
    dates.textContent = '本次快照不可用，仍可查看下方的软件明细。';
    return;
  }
  if (snapshot.status === 'baseline') {
    dates.textContent = '基线已建立 · ' + snapshotTime(snapshot.date);
    body.append(el('p', 'snapshot-note', '下次完成扫描后，可查看每款软件和目录的变化。'));
    return;
  }
  if (snapshot.status !== 'compared') {
    dates.textContent = '已有更新的快照，请重新扫描后查看对比。';
    return;
  }
  dates.textContent = snapshotTime(snapshot.previousDate) + ' → ' + snapshotTime(snapshot.date);
  const apps = snapshot.apps, compared = snapshot.comparedRoots;
  if (compared > 0) {
    amount.hidden = false;
    amount.append(el('span', 'delta-caption', modeLabel() + '净变化'), deltaNode(snapshot[deltaKey()]));
  }
  const changed = apps.filter(a => changedPaths(a).length).sort((a, b) =>
    b[deltaKey()] - a[deltaKey()] || a.name.localeCompare(b.name, 'zh-CN'));
  if (changed.length) {
    const head = el('div', 'change-list-heading');
    head.append(el('strong', '', '按净增长排序'), el('span', '', compared + ' 个位置可比'));
    body.append(head);
    const list = el('div', 'change-list');
    (showAllChanges ? changed : changed.slice(0, 3)).forEach(a => list.append(changeRow(a)));
    body.append(list);
    if (changed.length > 3) {
      const more = el('button', 'change-more', showAllChanges ? '收起列表' : '查看全部 ' + changed.length + ' 项变化');
      more.setAttribute('aria-expanded', String(showAllChanges));
      more.onclick = () => { showAllChanges = !showAllChanges; renderSnapshot(); $('snapshot-body').querySelector('.change-more')?.focus(); };
      body.append(more);
    }
  } else {
    body.append(el('p', 'snapshot-note', compared ? compared + ' 个可比位置的' + modeLabel() + '均无变化。' : '两次扫描没有可直接比较的位置。'));
  }
  const scoped = apps.map(app => ({app, paths:scopePaths(app)})).filter(entry => entry.paths.length)
    .sort((a, b) => b.paths.length - a.paths.length || a.app.name.localeCompare(b.app.name, 'zh-CN'));
  if (scoped.length) {
    const disclosure = el('details', 'scope-disclosure');
    disclosure.open = showScopeChanges;
    disclosure.addEventListener('toggle', () => { if (disclosure.isConnected) showScopeChanges = disclosure.open; });
    const summary = el('summary');
    const allPaths = scoped.flatMap(entry => entry.paths);
    const counts = Object.entries(scopeLabels).map(([status, label]) => {
      const count = allPaths.filter(p => p.status === status).length;
      return count ? label + ' ' + count : '';
    }).filter(Boolean);
    summary.append(el('span', '', '范围与读取（' + allPaths.length + '）'), el('span', 'scope-summary', counts.join(' · ')), icon('down'));
    disclosure.append(summary);
    disclosure.append(el('p', 'scope-explanation', '以下位置单独列出，净变化只计算可比位置。'));
    scoped.forEach(entry => disclosure.append(changeRow(entry.app, true)));
    body.append(disclosure);
  }
}

function finderButton(path) {
  const button = el('button', 'icon-btn');
  button.title = '在访达中显示'; button.setAttribute('aria-label', '在访达中显示 ' + shortPath(path));
  button.append(icon('folder')); button.onclick = () => send('reveal', path);
  return button;
}
function pathChangeCard(path, appID) {
  const card = el('div', 'change-path-card');
  const heading = el('div', 'change-path-heading');
  const label = el('span', 'path-label', shortPath(path.path)); label.title = path.path;
  const category = categories.find(c => c.id === path.category);
  if (category) label.prepend(el('span', 'change-category', category.label));
  heading.append(label);
  if (path.status !== 'removed' && path.status !== 'unavailable' &&
      report.apps.some(app => app.id === appID && app.paths.some(p => p.path === path.path))) {
    heading.append(finderButton(path.path));
  }
  card.append(heading);
  const suffix = mode === 'allocated' ? 'Allocated' : 'Logical';
  const previous = path['previous' + suffix], current = path['current' + suffix];
  if (path.status === 'changed') {
    const metrics = el('div', 'path-metrics');
    if (previous != null && current != null) {
      const readings = el('span', '', '上次 ' + fmt(previous) + ' → 本次 ' + fmt(current));
      readings.title = '上次 ' + exact(previous) + '，本次 ' + exact(current); metrics.append(readings);
    }
    metrics.append(deltaNode(path[deltaKey()])); card.append(metrics);
    const dirs = visibleDirectories(path).sort((a, b) => Math.abs(b[deltaKey()]) - Math.abs(a[deltaKey()]) || a.path.localeCompare(b.path));
    if (dirs.length) {
      const group = el('details', 'child-changes'), summary = el('summary');
      group.open = true;
      summary.append(el('span', '', '一级子目录变化（' + dirs.length + '）'), icon('down')); group.append(summary);
      for (const dir of dirs) {
        const line = el('div', 'child-change'), name = el('span', 'path-label', dir.path.slice(path.path.length).replace(/^\//, ''));
        name.title = dir.path;
        if (dir.present === false) name.append(el('span', 'child-missing', '本次未发现'));
        line.append(name, deltaNode(dir[deltaKey()]));
        if (dir.present) line.append(finderButton(dir.path));
        group.append(line);
      }
      card.append(group);
    }
  } else {
    const state = el('div', 'scope-reading');
    state.append(el('span', 'scope-reason', scopeLabels[path.status]));
    if (path.status === 'added' && current != null) state.append(el('span', '', '本次 ' + fmt(current)));
    if (path.status === 'removed' && previous != null) state.append(el('span', '', '上次 ' + fmt(previous)));
    card.append(state);
  }
  return card;
}
function openChange(app, scopeFirst = false) {
  const dialog = $('change-detail'), body = $('change-detail-body'), snapshot = report.snapshot;
  selectedChange = {id:app.id, scopeFirst};
  body.replaceChildren();
  const title = el('div','detail-title'), titleText = el('h2','',app.name);
  titleText.id = 'change-detail-title'; title.append(appIcon(report.apps.find(a => a.id === app.id) || app), titleText);
  body.append(title, el('p', 'snapshot-dialog-dates', snapshotTime(snapshot.previousDate) + ' → ' + snapshotTime(snapshot.date)));
  if (app.comparedRoots) {
    const metric = el('div', 'change-metric'); metric.append(el('span', '', modeLabel() + '净变化'), deltaNode(app[deltaKey()]));
    body.append(metric);
  }
  const changed = changedPaths(app).sort((a, b) => Math.abs(b[deltaKey()]) - Math.abs(a[deltaKey()]) || a.path.localeCompare(b.path));
  const scope = scopePaths(app).sort((a,b) => a.path.localeCompare(b.path));
  const changedGroup = {title:'可比位置', paths:changed};
  const scopeGroup = {title:'范围与读取', paths:scope};
  for (const group of (scopeFirst ? [scopeGroup, changedGroup] : [changedGroup, scopeGroup])) {
    if (!group.paths.length) continue;
    body.append(el('h3', 'change-detail-subhead', group.title + '（' + group.paths.length + '）'));
    if (group === scopeGroup) body.append(el('p', 'scope-explanation', '这些位置未参与净变化计算。'));
    for (const path of group.paths) body.append(pathChangeCard(path, app.id));
  }
  if (!dialog.open) { dialog.showModal(); dialog.scrollTop = 0; }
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
  if(event==='error'){setBusy(false);message=typeof data==='string'?data:'扫描未完成，请重试。';renderOverview();}
  if(event==='result'){
    report=data;message='';showAllChanges=false;showScopeChanges=false;setBusy(false);renderOverview();$('supported').textContent=data.supported.join('、');
    if($('detail').open){const app=data.apps.find(a=>a.id===selected);if(app)openDetail(app);else $('detail').close();}
    refreshChangeDialog();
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
  if($('detail').open){const app=report?.apps.find(a=>a.id===selected);if(app)openDetail(app);}
  refreshChangeDialog();
});
function refreshChangeDialog(){
  const dialog=$('change-detail');
  if(!dialog.open)return;
  const app=!report?.snapshotError&&report?.snapshot?.apps.find(a=>a.id===selectedChange?.id);
  if(app&&(changedPaths(app).length||scopePaths(app).length))openChange(app,selectedChange.scopeFirst);
  else dialog.close();
}
document.querySelectorAll('dialog').forEach(d=>{
  d.querySelector('.close').onclick=()=>d.close();
  d.addEventListener('click',e=>{if(e.target===d){const r=d.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)d.close();}});
});
$('supported').textContent='扫描完成后显示支持的软件列表。';
renderOverview();send('ready');
