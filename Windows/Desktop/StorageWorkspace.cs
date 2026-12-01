using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace AIToolkit.Windows;

public sealed partial class MainForm
{
    private StorageReport? storage;
    private StorageComparison? comparison;
    private string? snapshotFailure;
    private List<string> customPaths = new();
    private readonly ComboBox sizeMode = new() { Name = "SizeMode", DropDownStyle = ComboBoxStyle.DropDownList, Width = 102, Anchor = AnchorStyles.Left };
    private readonly TextBox filter = new() { Name = "SoftwareSearch", PlaceholderText = "搜索软件或自选目录", Width = 175, Anchor = AnchorStyles.Left };
    private readonly Label spaceTotal = new() { AutoSize = true, Margin = new Padding(0, 0, 0, 2) };
    private readonly Label spaceScope = new() { AutoSize = true, ForeColor = Muted };
    private readonly Label snapshotBrief = new() { AutoSize = true, ForeColor = Muted };
    private readonly UsageBreakdown breakdown = new();
    private readonly Label snapshotInfo = new() { AutoSize = true, Dock = DockStyle.Fill, Padding = new Padding(3, 8, 3, 8) };
    private readonly ListView softwareList = DataList("SoftwareList");
    private readonly ListView snapshotList = DataList("SnapshotChanges");
    private readonly Button inspectApp = ActionButton("查看目录…", "StorageDetails");
    private readonly Button removeScope = ActionButton("移除自选目录…", "RemoveScope");
    private readonly Button inspectChange = ActionButton("查看变化位置…", "SnapshotDetails");
    private readonly TabControl storageTabs = new() { Name = "StorageViews", Dock = DockStyle.Fill };
    private static readonly (string Id, string Label)[] Categories = {
        ("application", "软件本体"), ("data", "用户数据"), ("cache", "缓存"),
        ("logs", "日志"), ("models", "模型")
    };
    private static readonly Dictionary<string, string> ScopeStatus = new()
    {
        ["added"] = "新纳入统计", ["removed"] = "本次未纳入",
        ["scopeChanged"] = "统计范围变化", ["unavailable"] = "读数不完整"
    };
    private bool Logical => sizeMode.SelectedIndex == 1;
    private string Metric => Logical ? "逻辑大小" : "磁盘占用";
    private long Bytes(StoragePath path) => Logical ? path.Logical : path.Allocated;

    internal static ListView DataList(string name) => new()
    {
        Name = name, Dock = DockStyle.Fill, View = View.Details, FullRowSelect = true,
        MultiSelect = false, HideSelection = false, GridLines = false, BorderStyle = BorderStyle.FixedSingle,
        HeaderStyle = ColumnHeaderStyle.Nonclickable, BackColor = Color.White, ForeColor = Ink
    };

    private TabPage BuildStoragePage()
    {
        var page = new TabPage("空间盘点") { Name = "StoragePage", BackColor = Paper, Padding = new Padding(10, 9, 10, 7) };
        var body = Grid(1, 3);
        body.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        body.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        body.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        page.Controls.Add(body);

        var toolbar = ToolRow();
        var scan = ActionButton("重新扫描", "StartScan", true);
        var add = ActionButton("添加目录…", "AddScope");
        scan.Click += async (_, _) => await ScanStorageAsync();
        add.Click += async (_, _) => await AddCustomPathAsync();
        sizeMode.Items.AddRange(new object[] { "磁盘占用", "逻辑大小" });
        sizeMode.SelectedIndex = 0;
        sizeMode.SelectedIndexChanged += (_, _) => RenderStorage();
        toolbar.Controls.AddRange(new Control[] { scan, add, Caption("统计方式"), sizeMode });
        body.Controls.Add(toolbar, 0, 0);

        var summary = Grid(2, 1);
        summary.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 52));
        summary.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 48));
        summary.AutoSize = true;
        summary.BackColor = Pale;
        summary.Padding = new Padding(12, 8, 12, 8);
        summary.Margin = new Padding(0, 7, 0, 9);
        var totals = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, WrapContents = false,
            AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, BackColor = Pale, Dock = DockStyle.Fill,
            Margin = Padding.Empty };
        spaceTotal.Font = new Font(Font.FontFamily, 16, FontStyle.Bold);
        spaceTotal.ForeColor = Pine;
        totals.Controls.AddRange(new Control[] { spaceTotal, spaceScope, snapshotBrief });
        summary.Controls.Add(totals, 0, 0);
        summary.Controls.Add(breakdown, 1, 0);
        body.Controls.Add(summary, 0, 1);
        body.Controls.Add(storageTabs, 0, 2);

        var inventory = new TabPage("软件明细") { Name = "StorageInventory", Padding = new Padding(6), BackColor = Color.White };
        var table = Grid(1, 3);
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        inventory.Controls.Add(table);
        var tools = ToolRow();
        tools.Controls.AddRange(new Control[] { Caption("筛选"), filter });
        filter.TextChanged += (_, _) => RenderSoftware();
        table.Controls.Add(tools, 0, 0);
        softwareList.Columns.Add("软件 / 自选目录", 168);
        softwareList.Columns.Add("总计", 94, HorizontalAlignment.Right);
        foreach (var c in Categories) softwareList.Columns.Add(c.Label, 80, HorizontalAlignment.Right);
        softwareList.Columns.Add("读取状态", 110);
        table.Controls.Add(softwareList, 0, 1);
        var fields = ToolRow();
        fields.Controls.AddRange(new Control[] { inspectApp, removeScope, Caption("双击软件可查看统计位置。") });
        table.Controls.Add(fields, 0, 2);
        inspectApp.Click += (_, _) => OpenStorageDetails();
        removeScope.Click += async (_, _) => await RemoveCustomPathAsync();
        softwareList.ItemActivate += (_, _) => OpenStorageDetails();
        softwareList.SelectedIndexChanged += (_, _) => UpdateStorageButtons();

        var changes = new TabPage("快照对比") { Name = "StorageSnapshots", Padding = new Padding(6), BackColor = Color.White };
        var comparisonLayout = Grid(1, 3);
        comparisonLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        comparisonLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        comparisonLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        changes.Controls.Add(comparisonLayout);
        comparisonLayout.Controls.Add(snapshotInfo, 0, 0);
        snapshotList.Columns.Add("软件 / 自选目录", 210);
        snapshotList.Columns.Add("可比位置净变化", 135, HorizontalAlignment.Right);
        snapshotList.Columns.Add("有变化的位置", 110, HorizontalAlignment.Right);
        snapshotList.Columns.Add("范围或读取变化", 155);
        comparisonLayout.Controls.Add(snapshotList, 0, 1);
        var comparisonActions = ToolRow();
        comparisonActions.Controls.Add(inspectChange);
        comparisonLayout.Controls.Add(comparisonActions, 0, 2);
        inspectChange.Click += (_, _) => OpenSnapshotDetails();
        snapshotList.ItemActivate += (_, _) => OpenSnapshotDetails();
        snapshotList.SelectedIndexChanged += (_, _) => UpdateStorageButtons();
        storageTabs.TabPages.AddRange(new[] { inventory, changes });
        RenderStorage();
        return page;
    }

    private static string ScopeFile => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "AI-Mac-Toolkit", "Windows", "custom-directories.json");

    private static List<string> ReadPaths()
    {
        if (!File.Exists(ScopeFile)) return new();
        var data = JsonSerializer.Deserialize<List<string>>(File.ReadAllText(ScopeFile))
                   ?? throw new InvalidDataException("自选目录设置格式无效。");
        return data.Where(IsLocalPath)
            .Select(x => Path.TrimEndingDirectorySeparator(Path.GetFullPath(x))).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
    }

    private static bool IsLocalPath(string? path) =>
        path is { Length: >= 3 } && char.IsAsciiLetter(path[0]) && path[1] == ':' &&
        (path[2] == '\\' || path[2] == '/') && Path.IsPathFullyQualified(path) && !path.AsSpan(2).Contains(':');

    private static void ChangePaths(string path, bool add)
    {
        using var gate = new Mutex(false, @"Local\AIToolkit.Windows.CustomDirectories.v1");
        bool locked;
        try { locked = gate.WaitOne(TimeSpan.FromSeconds(5)); }
        catch (AbandonedMutexException) { locked = true; }
        if (!locked) throw new IOException("另一窗口正在更新自选目录，请稍后重试。");
        try
        {
            var paths = ReadPaths();
            if (add)
            {
                if (!paths.Contains(path, StringComparer.OrdinalIgnoreCase)) paths.Add(path);
            }
            else paths.RemoveAll(p => string.Equals(p, path, StringComparison.OrdinalIgnoreCase));
            Directory.CreateDirectory(Path.GetDirectoryName(ScopeFile)!);
            string temp = ScopeFile + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try { File.WriteAllText(temp, JsonSerializer.Serialize(paths)); File.Move(temp, ScopeFile, true); }
            finally { if (File.Exists(temp)) File.Delete(temp); }
        }
        finally { gate.ReleaseMutex(); }
    }

    private async Task AddCustomPathAsync()
    {
        using var picker = new FolderBrowserDialog { Description = "选择要加入统计的软件或数据目录", UseDescriptionForTitle = true, ShowNewFolderButton = false };
        if (picker.ShowDialog(this) != DialogResult.OK) return;
        string path = Path.TrimEndingDirectorySeparator(Path.GetFullPath(picker.SelectedPath));
        if (!IsLocalPath(path))
        {
            MessageBox.Show(this, "请选择本机驱动器上的文件夹。", "添加自选目录", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (storage?.Apps.SelectMany(app => app.Paths).Any(p => StringComparer.OrdinalIgnoreCase.Equals(p.Path, path)) == true)
        {
            status.Text = "该位置已在统计范围内。";
            return;
        }
        await ScanStorageAsync(() => ChangePaths(path, true));
    }

    private async Task RemoveCustomPathAsync()
    {
        if (customPaths.Count == 0) return;
        string? preferred = Selected<StorageApp>(softwareList) is { Custom: true } app ? CustomRoot(app) : null;
        using var dialog = new CustomScopeDialog(customPaths, preferred);
        if (dialog.ShowDialog(this) != DialogResult.OK || dialog.SelectedPath is not string path) return;
        await ScanStorageAsync(() => ChangePaths(path, false));
    }

    private string? CustomRoot(StorageApp app) =>
        customPaths.FirstOrDefault(x => app.Paths.Any(p => StringComparer.OrdinalIgnoreCase.Equals(p.Path, x)))
        ?? customPaths.FirstOrDefault(x => StringComparer.OrdinalIgnoreCase.Equals("custom:" + x, app.Id));

    private Task ScanStorageAsync(Action? change = null) => RunOperationAsync("扫描本机占用", true, async token =>
    {
        IProgress<string> scanProgress = new Progress<string>(value =>
        {
            if (operation != null && operation.Token == token && !token.IsCancellationRequested && cancellable)
                status.Text = value;
        });
        var (paths, found) = await Task.Run(() =>
        {
            change?.Invoke();
            var paths = ReadPaths();
            return (paths, StorageScanner.Scan(paths, token, scanProgress));
        }, token);
        token.ThrowIfCancellationRequested();
        cancellable = false;
        cancel.Visible = false;
        status.Text = "正在保存本机扫描快照…";
        snapshotFailure = null;
        comparison = null;
        try { comparison = await Task.Run(() => StorageSnapshots.Record(found)); }
        catch (Exception e) { snapshotFailure = e.GetBaseException().Message; }
        customPaths = paths;
        storage = found;
        RenderStorage();
        status.Text = snapshotFailure == null ? "扫描完成。" : "扫描完成，本次快照未保存。";
    });

    internal static string FormatSize(long bytes)
    {
        string[] units = { "B", "KB", "MB", "GB", "TB", "PB", "EB" };
        double value = Math.Abs((double)bytes);
        int unit = 0;
        while (value >= 1000 && unit < units.Length - 1) { value /= 1000; unit++; }
        return value.ToString(unit == 0 ? "0" : "0.##", CultureInfo.CurrentCulture) + " " + units[unit];
    }

    private static string Delta(long value) => (value > 0 ? "+" : value < 0 ? "−" : "") + FormatSize(value);
    private static string Category(string id) => Categories.FirstOrDefault(c => c.Id == id).Label ?? id;
    private static T? Selected<T>(ListView list) where T : class =>
        list.SelectedItems.Count == 0 ? null : list.SelectedItems[0].Tag as T;

    private void RenderStorage()
    {
        if (storage == null)
        {
            spaceTotal.Text = "本机占用";
            spaceScope.Text = "完成扫描后可查看软件、缓存、模型和自选目录。";
        }
        else
        {
            var paths = storage.Apps.SelectMany(a => a.Paths).ToList();
            spaceTotal.Text = Metric + "   " + FormatSize(paths.Sum(Bytes));
            spaceScope.Text = $"{storage.Apps.Count(a => !a.Custom)} 款软件  ·  {storage.Apps.Count(a => a.Custom)} 个自选目录  ·  {paths.Count} 个统计位置  ·  {storage.Date.LocalDateTime:G}";
            int skipped = paths.Sum(p => p.Skipped);
            if (skipped > 0) spaceScope.Text += $"  ·  {skipped} 项未读";
            breakdown.SetValues(Categories.Select(c => paths.Where(p => p.Category == c.Id).Sum(Bytes)).ToArray());
        }
        RenderSoftware();
        RenderChanges();
    }

    private sealed class UsageBreakdown : Control
    {
        private readonly Color[] colors = { Color.FromArgb(78, 158, 128), Color.FromArgb(144, 181, 94), Color.FromArgb(216, 158, 70),
            Color.FromArgb(145, 122, 174), Color.FromArgb(95, 153, 181) };
        private long[] values = new long[5];

        internal UsageBreakdown()
        {
            Name = "StorageBreakdown";
            Dock = DockStyle.Fill;
            Margin = new Padding(10, 0, 0, 0);
            MinimumSize = new Size(1, 77);
            AccessibleRole = AccessibleRole.Graphic;
            AccessibleName = "占用构成";
            DoubleBuffered = true;
            ResizeRedraw = true;
        }

        internal void SetValues(long[] next)
        {
            values = next;
            AccessibleDescription = string.Join("、", Categories.Select((c, i) => c.Label + " " + FormatSize(values[i])));
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            int unit = Math.Max(1, Font.Height / 14);
            int row = Font.Height + 2 * unit;
            int top = Math.Max(0, (Height - (3 * row + 9 * unit)) / 2);
            TextRenderer.DrawText(e.Graphics, "占用构成", Font, new Rectangle(0, top, Width, row), Muted,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            var bar = new Rectangle(0, top + row, Width, 6 * unit);
            using (var baseBrush = new SolidBrush(Color.FromArgb(199, 215, 202))) e.Graphics.FillRectangle(baseBrush, bar);
            double total = values.Sum(v => (double)v);
            int left = 0;
            double sum = 0;
            for (int i = 0; i < values.Length; i++)
            {
                using var brush = new SolidBrush(colors[i]);
                if (total > 0)
                {
                    sum += values[i];
                    int next = (int)Math.Round(Width * (sum / total));
                    e.Graphics.FillRectangle(brush, left, bar.Y, next - left, bar.Height);
                    left = next;
                }
                int cell = Width / 3;
                int x = i % 3 * cell;
                int y = bar.Bottom + 4 * unit + i / 3 * row;
                e.Graphics.FillRectangle(brush, x, y + row / 2 - 3 * unit, 6 * unit, 6 * unit);
                int inset = 10 * unit;
                TextRenderer.DrawText(e.Graphics, Categories[i].Label + " " + FormatSize(values[i]), Font,
                    new Rectangle(x + inset, y, Math.Max(0, cell - inset), row), Ink,
                    TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPadding);
            }
        }
    }

    private void RenderSoftware()
    {
        string query = filter.Text.Trim();
        softwareList.BeginUpdate();
        try
        {
            softwareList.Items.Clear();
            if (storage == null) return;
            foreach (var app in storage.Apps.Where(a => a.Name.Contains(query, StringComparison.CurrentCultureIgnoreCase))
                .OrderByDescending(a => a.Paths.Sum(Bytes)).ThenBy(a => a.Name))
            {
                var row = new ListViewItem(app.Name) { Tag = app };
                row.SubItems.Add(FormatSize(app.Paths.Sum(Bytes)));
                foreach (var c in Categories)
                    row.SubItems.Add(FormatSize(app.Paths.Where(p => p.Category == c.Id).Sum(Bytes)));
                int skipped = app.Paths.Sum(p => p.Skipped);
                row.SubItems.Add(app.Paths.Any(p => !p.Available) ? "有位置不可访问" : skipped > 0 ? $"{skipped} 项未读" : "已读取");
                softwareList.Items.Add(row);
            }
        }
        finally { softwareList.EndUpdate(); UpdateStorageButtons(); }
    }

    private void UpdateStorageButtons()
    {
        var app = Selected<StorageApp>(softwareList);
        inspectApp.Enabled = app != null;
        removeScope.Enabled = customPaths.Count > 0;
        inspectChange.Enabled = snapshotList.SelectedItems.Count > 0;
    }

    private void RenderChanges()
    {
        snapshotList.BeginUpdate();
        try
        {
            snapshotList.Items.Clear();
            if (snapshotFailure != null)
            {
                snapshotBrief.Text = "本次快照不可用";
                snapshotInfo.Text = "本次盘点结果仍可查看。快照处理失败：" + snapshotFailure;
                return;
            }
            if (comparison == null)
            {
                snapshotBrief.Text = "首次完成扫描时建立比较基线。";
                snapshotInfo.Text = "扫描完成后可查看快照。";
                return;
            }
            if (comparison.Status != "compared")
            {
                snapshotBrief.Text = comparison.Status == "baseline" ? "已建立基线，下一次扫描可查看变化。" : "已有更新的本机快照，请重新扫描。";
                snapshotInfo.Text = snapshotBrief.Text;
                return;
            }
            int comparable = comparison.ComparedRoots;
            var previous = comparison.PreviousDate?.LocalDateTime.ToString("G") ?? "—";
            string change = comparable == 0 ? "暂无可比位置" : Delta(Logical ? comparison.LogicalDelta : comparison.AllocatedDelta);
            snapshotBrief.Text = $"相比 {previous}   {Metric}净变化   {change}";
            snapshotInfo.Text = $"{comparable} 个位置可比。仅比较读取完整且统计范围相同的位置。";
            foreach (var app in comparison.Apps.OrderByDescending(a => Logical ? a.LogicalDelta : a.AllocatedDelta).ThenBy(a => a.Name))
            {
                int changed = app.Paths.Count(p => p.Status == "changed" && (Logical ? p.LogicalDelta : p.AllocatedDelta) != 0);
                int scoped = app.Paths.Count(p => p.Status != "changed");
                if (changed + scoped == 0) continue;
                var row = new ListViewItem(app.Name) { Tag = app };
                row.SubItems.Add(app.ComparedRoots == 0 ? "—" : Delta(Logical ? app.LogicalDelta : app.AllocatedDelta));
                row.SubItems.Add(changed.ToString());
                row.SubItems.Add(scoped > 0 ? $"{scoped} 个位置单独列出" : "—");
                snapshotList.Items.Add(row);
            }
            if (snapshotList.Items.Count == 0)
                snapshotInfo.Text = comparable > 0 ? $"{comparable} 个可比位置的{Metric}均无变化。" : "两次扫描没有可直接比较的位置。";
        }
        finally { snapshotList.EndUpdate(); UpdateStorageButtons(); }
    }

    private void OpenStorageDetails()
    {
        if (Selected<StorageApp>(softwareList) is not StorageApp app) return;
        var rows = app.Paths.OrderByDescending(Bytes).Select(p => new LocationRow(p.Path, Category(p.Category),
            p.Available ? FormatSize(Bytes(p)) : "—", p.Available ? p.Skipped == 0 ? "已读取" : $"{p.Skipped} 项未读" : "不可访问", p.Available));
        using var dialog = new LocationsDialog(app.Name, Metric + "   " + FormatSize(app.Paths.Sum(Bytes)), rows);
        dialog.ShowDialog(this);
    }

    private void OpenSnapshotDetails()
    {
        if (Selected<StorageAppChange>(snapshotList) is not StorageAppChange app || comparison == null) return;
        var available = storage!.Apps.Where(a => a.Id == app.Id).SelectMany(a => a.Paths)
            .Where(p => p.Available).Select(p => p.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var rows = app.Paths.Where(p => p.Status != "changed" || (Logical ? p.LogicalDelta : p.AllocatedDelta) != 0)
            .OrderBy(p => p.Status == "changed" ? 0 : 1).ThenByDescending(p => Logical ? p.LogicalDelta : p.AllocatedDelta)
            .Select(p =>
            {
                long? value = Logical ? p.LogicalDelta : p.AllocatedDelta;
                bool matched = p.Status == "changed";
                return new LocationRow(p.Path, matched ? "可比位置" : "单独列出", matched && value.HasValue ? Delta(value.Value) : "—",
                    matched ? "已比较" : ScopeStatus.GetValueOrDefault(p.Status, "范围变化"), available.Contains(p.Path));
            });
        using var dialog = new LocationsDialog(app.Name + " · 快照对比", Metric + "变化，仅统计可比位置", rows);
        dialog.ShowDialog(this);
    }
}
