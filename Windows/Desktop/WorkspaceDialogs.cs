using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

namespace AIToolkit.Windows;

internal sealed record LocationRow(string Path, string Group, string Size, string State, bool CanReveal);

internal sealed class LocationsDialog : Form
{
    private readonly ListView list = MainForm.DataList("LocationList");

    internal LocationsDialog(string title, string metric, IEnumerable<LocationRow> entries)
    {
        Text = title;
        StartPosition = FormStartPosition.CenterParent;
        AutoScaleMode = AutoScaleMode.Dpi;
        MinimumSize = new Size(625, 350);
        ClientSize = new Size(895, 475);
        ShowInTaskbar = false;
        var shell = MainForm.Grid(1, 3);
        shell.Padding = new Padding(12);
        shell.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        shell.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        shell.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        Controls.Add(shell);
        shell.Controls.Add(MainForm.Caption(metric), 0, 0);
        list.Columns.Add("统计位置", 445);
        list.Columns.Add("类别", 85);
        list.Columns.Add("大小 / 变化", 101, HorizontalAlignment.Right);
        list.Columns.Add("状态", 108);
        foreach (var entry in entries)
        {
            var item = new ListViewItem(entry.Path) { Tag = entry };
            item.SubItems.AddRange(new[] { entry.Group, entry.Size, entry.State });
            list.Items.Add(item);
        }
        var tools = MainForm.ToolRow();
        var reveal = MainForm.ActionButton("在资源管理器中显示", "RevealLocation");
        var close = MainForm.ActionButton("关闭", "CloseLocations");
        close.DialogResult = DialogResult.Cancel;
        CancelButton = close;
        tools.Controls.AddRange(new Control[] { reveal, close });
        shell.Controls.Add(list, 0, 1);
        shell.Controls.Add(tools, 0, 2);
        LocationRow? Selection() => list.SelectedItems.Count == 0 ? null : list.SelectedItems[0].Tag as LocationRow;
        void Open()
        {
            if (Selection() is not { CanReveal: true } row) return;
            try
            {
                if (!File.Exists(row.Path) && !Directory.Exists(row.Path)) throw new IOException("此位置已移动或不可访问。");
                if (!Path.IsPathFullyQualified(row.Path) || row.Path.Contains('"')) throw new IOException("此路径无效。");
                string explorer = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe");
                using var process = Process.Start(new ProcessStartInfo(explorer) { UseShellExecute = false, Arguments = "/select,\"" + row.Path + "\"" });
            }
            catch (Exception ex) { MessageBox.Show(this, ex.Message, "无法打开位置", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
        }
        list.SelectedIndexChanged += (_, _) => reveal.Enabled = Selection()?.CanReveal == true;
        list.ItemActivate += (_, _) => Open();
        reveal.Click += (_, _) => Open();
        reveal.Enabled = false;
        list.Resize += (_, _) => list.Columns[0].Width = Math.Max(210, list.ClientSize.Width - 321);
    }
}

internal sealed class ArchivePasswordDialog : Form
{
    private readonly TextBox password = new() { Name = "ArchivePassword", UseSystemPasswordChar = true, Dock = DockStyle.Fill };
    private readonly TextBox repeated = new() { Name = "RepeatArchivePassword", UseSystemPasswordChar = true, Dock = DockStyle.Fill };
    internal string Password => password.Text;

    internal ArchivePasswordDialog(bool creating, string fileName)
    {
        Text = creating ? "设置备份密码" : "打开加密备份";
        ShowInTaskbar = false;
        StartPosition = FormStartPosition.CenterParent;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        var panel = new TableLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, ColumnCount = 1,
            Dock = DockStyle.Fill, Padding = new Padding(15), GrowStyle = TableLayoutPanelGrowStyle.AddRows };
        panel.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 390));
        Controls.Add(panel);
        var file = MainForm.Caption(fileName);
        file.MaximumSize = new Size(380, 0);
        panel.Controls.Add(file);
        panel.Controls.Add(MainForm.Caption(creating ? "新密码（至少 8 个字符，请保存在安全的位置）" : "备份密码"));
        panel.Controls.Add(password);
        if (creating)
        {
            panel.Controls.Add(MainForm.Caption("再次输入密码"));
            panel.Controls.Add(repeated);
        }
        var error = MainForm.Caption("");
        error.ForeColor = Color.Maroon;
        error.Visible = false;
        panel.Controls.Add(error);
        var actions = MainForm.ToolRow();
        var submit = MainForm.ActionButton(creating ? "创建备份" : "继续", "SubmitPassword", true);
        var cancel = MainForm.ActionButton("取消", "CancelPassword");
        cancel.DialogResult = DialogResult.Cancel;
        AcceptButton = submit;
        CancelButton = cancel;
        actions.Controls.AddRange(new Control[] { submit, cancel });
        panel.Controls.Add(actions);
        submit.Click += (_, _) =>
        {
            string? issue = password.Text.Length == 0 ? "请输入密码。" :
                creating && password.Text.Length < 8 ? "新密码至少需要 8 个字符。" :
                creating && password.Text != repeated.Text ? "两次输入的密码不同。" : null;
            if (issue != null) { error.Text = issue; error.Visible = true; return; }
            DialogResult = DialogResult.OK;
        };
        Shown += (_, _) => password.Focus();
    }
}

internal sealed class RestorePreviewDialog : Form
{
    internal RestorePreviewDialog(string summary)
    {
        Name = "RestorePreviewDialog";
        Text = "确认恢复范围";
        StartPosition = FormStartPosition.CenterParent;
        AutoScaleMode = AutoScaleMode.Dpi;
        MinimumSize = new Size(590, 380);
        ClientSize = new Size(780, 545);
        ShowInTaskbar = false;
        var root = MainForm.Grid(1, 3);
        root.Padding = new Padding(12);
        root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        Controls.Add(root);
        var text = MainForm.ReportText("RestorePreviewText");
        text.Text = MainForm.Lines(summary);
        root.Controls.Add(MainForm.Caption("核对下列目标并退出相关应用。确认后将写入数据，恢复完成前请保持此窗口打开。"), 0, 0);
        root.Controls.Add(text, 0, 1);
        var buttons = MainForm.ToolRow();
        var go = MainForm.ActionButton("确认并恢复", "ConfirmRestore", true);
        var cancel = MainForm.ActionButton("取消", "CancelRestore");
        go.DialogResult = DialogResult.OK;
        cancel.DialogResult = DialogResult.Cancel;
        AcceptButton = cancel;
        CancelButton = cancel;
        Shown += (_, _) => cancel.Focus();
        buttons.Controls.AddRange(new Control[] { cancel, go });
        root.Controls.Add(buttons, 0, 2);
    }
}

internal sealed class CustomScopeDialog : Form
{
    private readonly ListBox choices = new() { Name = "SavedCustomScopes", Dock = DockStyle.Fill, HorizontalScrollbar = true };
    internal string? SelectedPath => choices.SelectedItem as string;

    internal CustomScopeDialog(IEnumerable<string> paths, string? preferred)
    {
        Text = "移除自选目录";
        StartPosition = FormStartPosition.CenterParent;
        AutoScaleMode = AutoScaleMode.Dpi;
        MinimumSize = new Size(455, 230);
        ClientSize = new Size(665, 310);
        ShowInTaskbar = false;
        var layout = MainForm.Grid(1, 3);
        layout.Padding = new Padding(12);
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        Controls.Add(layout);
        layout.Controls.Add(MainForm.Caption("选择要从自选范围中移除的目录，磁盘上的文件会保留。"), 0, 0);
        foreach (string path in paths) choices.Items.Add(path);
        if (preferred != null) choices.SelectedItem = preferred;
        if (choices.SelectedIndex < 0 && choices.Items.Count > 0) choices.SelectedIndex = 0;
        layout.Controls.Add(choices, 0, 1);
        var actions = MainForm.ToolRow();
        var confirm = MainForm.ActionButton("移出自选范围", "ConfirmScopeRemoval", true);
        var cancel = MainForm.ActionButton("取消", "CancelScopeRemoval");
        confirm.DialogResult = DialogResult.OK;
        cancel.DialogResult = DialogResult.Cancel;
        CancelButton = cancel;
        actions.Controls.AddRange(new Control[] { confirm, cancel });
        layout.Controls.Add(actions, 0, 2);
    }
}
