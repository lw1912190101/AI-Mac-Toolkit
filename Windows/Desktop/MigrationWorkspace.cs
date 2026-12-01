using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace AIToolkit.Windows;

public sealed partial class MainForm
{
    private readonly MigrationService migration = new();
    private readonly TabControl migrationTabs = new() { Name = "MigrationViews", Dock = DockStyle.Fill };
    private readonly TextBox migrationOutput = ReportText("MigrationOutput");
    private readonly TextBox historyOutput = ReportText("RestoreHistoryText");
    private readonly ComboBox historyRecords = new() { Name = "RestoreHistorySelection", DropDownStyle = ComboBoxStyle.DropDownList, Dock = DockStyle.Fill };
    private readonly CheckBox recentCheck = Check("最近聊天已打开", "AcceptanceRecent");
    private readonly CheckBox archivedCheck = Check("归档聊天已打开", "AcceptanceArchived");
    private readonly CheckBox attachmentCheck = Check("附件已打开", "AcceptanceAttachment");
    private readonly Button acceptChecks = ActionButton("保存检查结果", "SaveAcceptance");
    private bool historyLoaded;
    private string historySummary = "";

    private static CheckBox Check(string caption, string name) => new()
    {
        Name = name, Text = caption, AutoSize = true, Anchor = AnchorStyles.Left, Margin = new Padding(5, 5, 8, 5)
    };

    private TabPage BuildMigrationPage()
    {
        var page = new TabPage("备份与迁移") { Name = "MigrationPage", Padding = new Padding(10, 9, 10, 7), BackColor = Paper };
        var layout = Grid(1, 2);
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        page.Controls.Add(layout);
        var scope = new TableLayoutPanel { ColumnCount = 1, RowCount = 2, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
            Dock = DockStyle.Fill, Padding = new Padding(12, 8, 12, 8), Margin = new Padding(0, 0, 0, 9), BackColor = Pale };
        scope.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        scope.Controls.Add(new Label { Text = "Windows 聊天迁移", AutoSize = true,
            Font = new Font(Font.FontFamily, 15F, FontStyle.Bold), ForeColor = Pine }, 0, 0);
        scope.Controls.Add(new Label { AutoSize = true, Dock = DockStyle.Fill, Text =
            "备份 Codex 的本地会话、归档和已识别的附件，以及 Antigravity / Antigravity IDE 的本地会话和文字记录。请先退出相关应用。WorkBuddy 支持空间盘点。", ForeColor = Muted }, 0, 1);
        layout.Controls.Add(scope, 0, 0);
        layout.Controls.Add(migrationTabs, 0, 1);

        var transfer = new TabPage("备份与恢复") { Name = "TransferView", Padding = new Padding(7), BackColor = Color.White };
        var tools = Grid(1, 3);
        tools.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        tools.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        tools.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        transfer.Controls.Add(tools);
        var actions = ToolRow();
        var backup = ActionButton("创建加密备份…", "CreateBackup", true);
        var verify = ActionButton("核验备份…", "VerifyBackup");
        var restore = ActionButton("预览并恢复…", "PreviewRestore");
        backup.Click += async (_, _) => await WithArchiveAsync(ArchiveAction.Create);
        verify.Click += async (_, _) => await WithArchiveAsync(ArchiveAction.Verify);
        restore.Click += async (_, _) => await WithArchiveAsync(ArchiveAction.Restore);
        actions.Controls.AddRange(new Control[] { backup, verify, restore });
        tools.Controls.Add(actions, 0, 0);
        tools.Controls.Add(Caption("操作结果"), 0, 1);
        migrationOutput.Text = Lines("在原电脑创建 .aitbackup 加密备份，复制到另一台 Windows 电脑后，选择“预览并恢复”。\n\n“核验备份”会检查文件完整性。恢复前的预览会列出本次写入的范围和目标。");
        tools.Controls.Add(migrationOutput, 0, 2);

        var history = new TabPage("恢复记录与验收") { Name = "HistoryView", Padding = new Padding(7), BackColor = Color.White };
        var records = Grid(1, 5);
        for (int i = 0; i < 2; i++) records.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        records.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        records.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        records.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        history.Controls.Add(records);
        var historyActions = ToolRow();
        var refresh = ActionButton("刷新记录", "ReadRestoreHistory");
        var undo = ActionButton("撤销上次恢复…", "UndoRestore");
        var recover = ActionButton("处理意外中断…", "RecoverRestore");
        refresh.Click += async (_, _) => await RefreshHistoryAsync();
        undo.Click += async (_, _) => await ManageRestoreAsync(false);
        recover.Click += async (_, _) => await ManageRestoreAsync(true);
        historyActions.Controls.AddRange(new Control[] { refresh, undo, recover });
        records.Controls.Add(historyActions, 0, 0);
        records.Controls.Add(historyRecords, 0, 1);
        records.Controls.Add(historyOutput, 0, 2);
        records.Controls.Add(Caption("在原应用中打开对应内容后勾选并保存。"), 0, 3);
        var checks = ToolRow();
        checks.Controls.AddRange(new Control[] { recentCheck, archivedCheck, attachmentCheck, acceptChecks });
        records.Controls.Add(checks, 0, 4);
        historyRecords.SelectedIndexChanged += (_, _) => RenderHistorySelection();
        acceptChecks.Click += async (_, _) => await SaveChecksAsync();
        migrationTabs.TabPages.AddRange(new[] { transfer, history });
        migrationTabs.SelectedIndexChanged += async (_, _) =>
        {
            if (migrationTabs.SelectedTab == history && !historyLoaded && operation == null)
                await RefreshHistoryAsync();
        };
        RenderHistorySelection();
        return page;
    }

    private enum ArchiveAction { Create, Verify, Restore }

    private async Task WithArchiveAsync(ArchiveAction action)
    {
        if (operation != null) return;
        bool creating = action == ArchiveAction.Create;
        string title = creating ? "创建加密备份" : action == ArchiveAction.Verify ? "核验备份" : "恢复备份";
        using FileDialog dialog = creating
            ? new SaveFileDialog { AddExtension = true, DefaultExt = "aitbackup", OverwritePrompt = false,
                FileName = "AI-聊天备份-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") }
            : new OpenFileDialog { Multiselect = false, CheckFileExists = true };
        dialog.Title = title;
        dialog.Filter = "Windows 加密备份 (*.aitbackup)|*.aitbackup";
        dialog.RestoreDirectory = true;
        if (dialog.ShowDialog(this) != DialogResult.OK) return;
        string file = dialog.FileName;
        if (creating && File.Exists(file))
        {
            MessageBox.Show(this, "该文件已存在，请选择新的文件名。", title, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        string secret;
        using (var credentials = new ArchivePasswordDialog(creating, Path.GetFileName(file)))
        {
            if (credentials.ShowDialog(this) != DialogResult.OK) return;
            secret = credentials.Password;
        }

        await RunOperationAsync(title, false, async _ =>
        {
            try
            {
                string result;
                if (creating) result = await Task.Run(() => migration.Create(file, secret));
                else if (action == ArchiveAction.Verify) result = await Task.Run(() => migration.Verify(file, secret));
                else
                {
                    status.Text = "正在核验备份并准备恢复预览…";
                    var preview = await Task.Run(() => migration.Preview(file, secret));
                    using var confirm = new RestorePreviewDialog(preview.Summary);
                    if (confirm.ShowDialog(this) != DialogResult.OK)
                    {
                        migrationOutput.Text = Lines("已取消恢复。\n\n" + preview.Summary);
                        status.Text = "已取消恢复。";
                        return;
                    }
                    status.Text = "正在恢复并核验目标文件，请保持窗口打开…";
                    result = await Task.Run(() => migration.Restore(file, secret, preview.Token));
                    historyLoaded = false;
                }
                migrationOutput.Text = Lines(result);
                migrationOutput.SelectionStart = 0;
                migrationOutput.ScrollToCaret();
                status.Text = title + "已完成。";
            }
            catch (Exception e)
            {
                migrationOutput.Text = Lines(title + "未完成。\n\n" + e.GetBaseException().Message);
                if (action == ArchiveAction.Restore) historyLoaded = false;
                throw;
            }
            finally { secret = string.Empty; }
        });
    }

    private sealed record HistoryItem(MigrationRecord Record)
    {
        public override string ToString() => Record.Status + "   ·   " + Record.Id;
    }

    private MigrationRecord? CurrentRecord => (historyRecords.SelectedItem as HistoryItem)?.Record;

    private async Task ReadHistoryAsync(string? selectedId = null)
    {
        var (overview, list) = await Task.Run(() => (migration.Status(), migration.Records()));
        SetHistory(overview, list, selectedId);
    }

    private void SetHistory(string overview, IReadOnlyList<MigrationRecord> list, string? selectedId = null)
    {
        historySummary = overview;
        historyLoaded = true;
        historyRecords.BeginUpdate();
        try
        {
            historyRecords.Items.Clear();
            int select = 0;
            foreach (var record in list)
            {
                if (record.Id == selectedId) select = historyRecords.Items.Count;
                historyRecords.Items.Add(new HistoryItem(record));
            }
            if (historyRecords.Items.Count > 0) historyRecords.SelectedIndex = select;
        }
        finally { historyRecords.EndUpdate(); }
        RenderHistorySelection();
    }

    private void RenderHistorySelection()
    {
        var record = CurrentRecord;
        historyRecords.Enabled = historyRecords.Items.Count > 0;
        historyOutput.Text = Lines(record?.Summary ?? (historySummary.Length > 0 ? historySummary : "完成恢复后，可在这里查看本机记录。"));
        recentCheck.Checked = record?.Recent == true;
        archivedCheck.Checked = record?.Archived == true;
        attachmentCheck.Checked = record?.Attachment == true;
        foreach (var ctl in new Control[] { recentCheck, archivedCheck, attachmentCheck, acceptChecks })
            ctl.Enabled = record?.CanAccept == true;
    }

    private Task RefreshHistoryAsync() => RunOperationAsync("读取恢复记录", false, async _ =>
    {
        await ReadHistoryAsync(CurrentRecord?.Id);
        status.Text = "本机恢复记录已刷新。";
    });

    private async Task RefreshAfterChangeAsync(string result, string? id = null)
    {
        historyLoaded = false;
        try { await ReadHistoryAsync(id); }
        catch (Exception error)
        {
            historyRecords.Items.Clear();
            RenderHistorySelection();
            historyOutput.Text = Lines(result + "\n\n本机记录刷新失败，请稍后点击“刷新记录”。\n" + error.GetBaseException().Message);
        }
    }

    private async Task ManageRestoreAsync(bool recover)
    {
        string title = recover ? "处理意外中断" : "撤销上次恢复";
        string question = recover ? "请先退出相关应用。检查并回滚未完成的恢复事务？"
            : "请先退出相关应用。将上次恢复写入的文件撤回到恢复前的状态？";
        if (MessageBox.Show(this, question, title, MessageBoxButtons.YesNo,
            MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
        await RunOperationAsync(title, false, async _ =>
        {
            string result = await Task.Run(() => recover ? migration.Recover() : migration.Undo());
            await RefreshAfterChangeAsync(result);
            status.Text = title + "已完成。";
            MessageBox.Show(this, result, title, MessageBoxButtons.OK, MessageBoxIcon.Information);
        });
    }

    private async Task SaveChecksAsync()
    {
        if (CurrentRecord is not { CanAccept: true } record) return;
        bool recent = recentCheck.Checked, archived = archivedCheck.Checked, attachment = attachmentCheck.Checked;
        await RunOperationAsync("保存验收记录", false, async _ =>
        {
            string result = await Task.Run(() => migration.Acceptance(record.Id, recent, archived, attachment));
            await RefreshAfterChangeAsync(result, record.Id);
            status.Text = "人工验收结果已保存。";
            if (result.Length > 0 && !historyOutput.Text.Contains(result, StringComparison.Ordinal))
                historyOutput.AppendText(Environment.NewLine + Lines(result));
        });
    }
}
