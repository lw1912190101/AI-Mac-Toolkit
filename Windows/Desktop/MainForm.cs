using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace AIToolkit.Windows;

public sealed partial class MainForm : Form
{
    internal static readonly Color Pine = Color.FromArgb(22, 77, 58);
    internal static readonly Color Ink = Color.FromArgb(32, 49, 41);
    internal static readonly Color Muted = Color.FromArgb(77, 96, 85);
    internal static readonly Color Paper = Color.FromArgb(246, 248, 245);
    internal static readonly Color Pale = Color.FromArgb(228, 239, 228);

    private readonly TabControl workspaces = new() { Name = "Workspaces", Dock = DockStyle.Fill };
    private readonly Label status = new() { Name = "OperationStatus", AutoEllipsis = true, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private readonly ProgressBar progress = new() { Name = "OperationProgress", Style = ProgressBarStyle.Marquee, MarqueeAnimationSpeed = 24, Visible = false, Size = new Size(90, 16), Anchor = AnchorStyles.None };
    private readonly Button cancel = ActionButton("取消", "CancelOperation");
    private readonly Button updates = ActionButton("检查更新", "CheckUpdates");
    private CancellationTokenSource? operation;
    private bool cancellable;
    private bool exitAfterOperation;
    private bool closingApproved;

    public MainForm() : this(true) { }

    internal MainForm(bool scanOnShow)
    {
        Text = "AI 空间与迁移";
        Name = "AIToolkitMain";
        Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular, GraphicsUnit.Point);
        ForeColor = Ink;
        BackColor = Paper;
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.CenterScreen;
        MinimumSize = new Size(855, 605);
        ClientSize = new Size(1060, 735);
        Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;

        var shell = Grid(1, 3);
        shell.RowStyles.Add(new RowStyle(SizeType.Absolute, 64));
        shell.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        shell.RowStyles.Add(new RowStyle(SizeType.Absolute, 43));
        Controls.Add(shell);

        var header = Grid(2, 1);
        header.BackColor = Pine;
        header.Padding = new Padding(17, 7, 15, 7);
        header.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        header.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        header.Controls.Add(new Label { Text = Text, AutoSize = true, Anchor = AnchorStyles.Left, ForeColor = Color.White, Font = new Font(Font.FontFamily, 17F, FontStyle.Bold) }, 0, 0);
        updates.Anchor = AnchorStyles.Right;
        header.Controls.Add(updates, 1, 0);
        shell.Controls.Add(header, 0, 0);

        var tabsHost = new Panel { Padding = new Padding(12, 12, 12, 0), Dock = DockStyle.Fill };
        tabsHost.Controls.Add(workspaces);
        shell.Controls.Add(tabsHost, 0, 1);
        workspaces.TabPages.Add(BuildStoragePage());
        workspaces.TabPages.Add(BuildMigrationPage());

        var foot = Grid(3, 1);
        foot.Padding = new Padding(17, 1, 13, 1);
        foot.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        foot.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        foot.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        status.Text = "就绪";
        status.ForeColor = Muted;
        foot.Controls.Add(status, 0, 0);
        foot.Controls.Add(progress, 1, 0);
        foot.Controls.Add(cancel, 2, 0);
        cancel.Visible = false;
        cancel.Click += (_, _) => RequestCancellation();
        shell.Controls.Add(foot, 0, 2);

        updates.Click += async (_, _) =>
            await RunOperationAsync("检查更新", true, async token =>
            {
                await UpdateService.CheckAsync(this, token);
                token.ThrowIfCancellationRequested();
                status.Text = "更新检查已结束。";
            });
        if (scanOnShow) Shown += async (_, _) => await ScanStorageAsync();
    }

    internal static TableLayoutPanel Grid(int columns, int rows) => new()
    {
        ColumnCount = columns, RowCount = rows, Dock = DockStyle.Fill,
        Margin = Padding.Empty, GrowStyle = TableLayoutPanelGrowStyle.FixedSize
    };

    internal static Button ActionButton(string caption, string name, bool primary = false)
    {
        var b = new Button
        {
            Name = name, Text = caption, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
            MinimumSize = new Size(68, 31), Padding = new Padding(8, 1, 8, 1),
            FlatStyle = FlatStyle.Flat, BackColor = primary ? Pine : Color.White,
            ForeColor = primary ? Color.White : Ink, UseVisualStyleBackColor = false,
            Margin = new Padding(3), Anchor = AnchorStyles.Left
        };
        b.FlatAppearance.BorderColor = primary ? Pine : Color.FromArgb(195, 209, 198);
        return b;
    }

    internal static FlowLayoutPanel ToolRow() => new()
    {
        AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Dock = DockStyle.Fill,
        FlowDirection = FlowDirection.LeftToRight, WrapContents = true, Margin = Padding.Empty
    };

    internal static Label Caption(string text) => new()
    {
        Text = text, AutoSize = true, ForeColor = Muted, Anchor = AnchorStyles.Left,
        Margin = new Padding(4, 7, 5, 5)
    };

    internal static TextBox ReportText(string name) => new()
    {
        Name = name, Multiline = true, ReadOnly = true, Dock = DockStyle.Fill,
        ScrollBars = ScrollBars.Vertical, WordWrap = true, BackColor = Color.White,
        ForeColor = Ink, BorderStyle = BorderStyle.FixedSingle
    };

    internal static string Lines(string text) => text.ReplaceLineEndings(Environment.NewLine);

    private async Task RunOperationAsync(string label, bool allowCancel, Func<CancellationToken, Task> work)
    {
        if (operation != null) return;
        using var source = new CancellationTokenSource();
        operation = source;
        cancellable = allowCancel;
        status.Text = label + "…";
        progress.Visible = true;
        cancel.Enabled = true;
        cancel.Visible = allowCancel;
        updates.Enabled = false;
        workspaces.Enabled = false;
        try
        {
            await work(source.Token);
        }
        catch (OperationCanceledException) when (source.IsCancellationRequested)
        {
            status.Text = "操作已取消。";
        }
        catch (Exception error)
        {
            status.Text = label + "未完成。";
            MessageBox.Show(this, error.GetBaseException().Message, status.Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally
        {
            operation = null;
            cancellable = false;
            cancel.Visible = false;
            progress.Visible = false;
            updates.Enabled = true;
            workspaces.Enabled = true;
            if (exitAfterOperation)
            {
                closingApproved = true;
                BeginInvoke(new Action(Close));
            }
        }
    }

    private void RequestCancellation()
    {
        if (!cancellable || operation == null || operation.IsCancellationRequested) return;
        cancel.Enabled = false;
        status.Text = "正在取消，请稍候…";
        operation.Cancel();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        base.OnFormClosing(e);
        if (closingApproved || operation == null) return;
        e.Cancel = true;
        if (!cancellable)
        {
            MessageBox.Show(this, "请等待当前操作完成后再关闭窗口。", "操作进行中", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (exitAfterOperation) return;
        if (MessageBox.Show(this, "取消当前操作并退出？", Text, MessageBoxButtons.YesNo,
                            MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes)
        {
            exitAfterOperation = true;
            RequestCancellation();
        }
    }

    // Used by the Windows smoke entry point, with automatic scanning and disk writes disabled.
    public static void RunSmokeTest()
    {
        ApplicationConfiguration.Initialize();
        using var main = new MainForm(false) { ShowInTaskbar = false, StartPosition = FormStartPosition.Manual, Location = new Point(-2400, -1200) };
        main.Show();
        Application.DoEvents();
        string? directory = Environment.GetEnvironmentVariable("AI_TOOLKIT_SMOKE_IMAGES");
        void Capture(string name)
        {
            if (directory == null || !Directory.Exists(directory)) return;
            Application.DoEvents();
            var panel = main.Controls[0];
            using var image = new Bitmap(panel.Width, panel.Height);
            panel.DrawToBitmap(image, panel.ClientRectangle);
            image.Save(Path.Combine(directory, name), ImageFormat.Png);
        }
        var date = new DateTimeOffset(2026, 12, 2, 9, 10, 0, TimeSpan.Zero);
        main.storage = new(date, [
            new("codex", "Codex", false, [
                new(@"C:\Apps\Codex", "application", 650_000_000, 770_000_000, 0, true),
                new(@"C:\Demo\.codex", "data", 2_900_000_000, 3_250_000_000, 0, true),
                new(@"C:\Demo\.codex\cache", "cache", 520_000_000, 680_000_000, 0, true)]),
            new("antigravity", "Antigravity", false, [
                new(@"C:\Apps\Antigravity", "application", 740_000_000, 840_000_000, 0, true),
                new(@"C:\Demo\.gemini\antigravity", "data", 1_400_000_000, 1_600_000_000, 0, true)]),
            new("workbuddy", "WorkBuddy", false, [
                new(@"C:\Apps\WorkBuddy", "application", 415_000_000, 430_000_000, 0, true),
                new(@"C:\Demo\.workbuddy", "data", 230_000_000, 255_000_000, 0, true)])]);
        main.comparison = new("compared", date.AddDays(-1), 512_000_000, 647_000_000, 7, [
            new("codex", "Codex", 512_000_000, 647_000_000, 3, [
                new(@"C:\Demo\.codex", "changed", 512_000_000, 647_000_000)])]);
        main.RenderStorage();
        if (main.softwareList.Items.Count != 3 || main.snapshotList.Items.Count != 1)
            throw new InvalidOperationException("Storage and snapshot fixtures did not render.");
        main.sizeMode.SelectedIndex = 1;
        if (!main.spaceTotal.Text.StartsWith("逻辑大小", StringComparison.Ordinal))
            throw new InvalidOperationException("Logical size mode did not render.");
        main.sizeMode.SelectedIndex = 0;
        Capture("windows-storage.png");
        void Check(params string[] names)
        {
            foreach (string name in names)
                if (main.Controls.Find(name, true).Length != 1)
                    throw new InvalidOperationException("Missing or ambiguous Windows control: " + name);
        }
        Check("Workspaces", "StartScan", "AddScope", "SizeMode", "SoftwareList", "StorageDetails",
              "SnapshotChanges", "SnapshotDetails", "CheckUpdates", "CancelOperation");
        main.workspaces.SelectedIndex = 1;
        Application.DoEvents();
        Capture("windows-migration.png");
        Check("CreateBackup", "VerifyBackup", "PreviewRestore", "ReadRestoreHistory", "UndoRestore",
              "RecoverRestore", "AcceptanceRecent", "AcceptanceArchived", "AcceptanceAttachment", "SaveAcceptance");
        main.Size = main.MinimumSize;
        main.PerformLayout();
        Application.DoEvents();
        foreach (string name in new[] { "CreateBackup", "VerifyBackup", "PreviewRestore" })
        {
            Control button = main.Controls.Find(name, true)[0];
            var bounds = main.RectangleToClient(button.RectangleToScreen(button.ClientRectangle));
            if (!main.ClientRectangle.Contains(bounds))
                throw new InvalidOperationException("Clipped migration action at minimum size: " + name);
        }
        if (main.workspaces.SelectedTab?.Name != "MigrationPage" || main.cancel.Visible)
            throw new InvalidOperationException("Unexpected initial Windows workspace state.");
        main.Close();
    }
}
