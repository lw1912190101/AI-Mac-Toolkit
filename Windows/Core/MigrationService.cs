using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using System.Text.Json;

[assembly: System.Runtime.CompilerServices.InternalsVisibleTo("AIToolkit.Tests")]

namespace AIToolkit.Windows;

public sealed record MigrationPreview(string Summary, string Token);
public sealed record MigrationRecord(string Id, string Status, string Summary, bool CanAccept, bool Recent, bool Archived, bool Attachment);

public sealed class MigrationService
{
    private readonly string home, state;
    private readonly bool checkProcesses;
    internal Action<string, int>? TestCheckpoint { get; set; }
    private sealed record Entry(MigrationFile File, string? Original);
    private sealed class Journal
    {
        public int Version { get; set; } = 1;
        public string Id { get; set; } = "";
        public string Phase { get; set; } = "staging";
        public DateTimeOffset Created { get; set; }
        public DateTimeOffset SourceTime { get; set; }
        public DateTimeOffset? ImageTime { get; set; }
        public DateTimeOffset? TargetTime { get; set; }
        public DateTimeOffset? Accepted { get; set; }
        public bool Recent { get; set; }
        public bool Archived { get; set; }
        public bool Attachment { get; set; }
        public List<Entry> Files { get; set; } = new();
    }

    public MigrationService() : this(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), true) { }
    internal MigrationService(string profile, bool checkProcesses = false)
    {
        if (string.IsNullOrWhiteSpace(profile) || !Path.IsPathFullyQualified(profile)) throw new ArgumentException("未找到用户目录。");
        home = Path.GetFullPath(profile);
        state = Path.Combine(home, "AppData", "Local", "AI-Mac-Toolkit", "Migration");
        this.checkProcesses = checkProcesses;
    }

    private void RequireIdle()
    {
        if (!checkProcesses || !OperatingSystem.IsWindows()) return;
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
            { "Codex", "codex-app-server", "ChatGPT", "Antigravity", "Antigravity IDE", "antigravity-ide", "agy" };
        using var current = Process.GetCurrentProcess();
        using var identity = WindowsIdentity.GetCurrent();
        var all = Process.GetProcesses();
        try
        {
            foreach (Process process in all)
            {
                try
                {
                    string name = process.ProcessName;
                    if (!names.Contains(name) || process.SessionId != current.SessionId) continue;
                    using var handle = OpenProcess(0x1000, false, process.Id); // PROCESS_QUERY_LIMITED_INFORMATION
                    if (handle.IsInvalid || !OpenProcessToken(handle, 0x0008, out var token)) continue; // TOKEN_QUERY
                    using (token)
                    using (var owner = new WindowsIdentity(token.DangerousGetHandle()))
                    {
                        if (identity.User is not { } currentSid || owner.User?.Equals(currentSid) != true) continue;
                    }
                    if (name.Equals("ChatGPT", StringComparison.OrdinalIgnoreCase) &&
                        !(process.MainModule?.FileName.Contains("OpenAI.Codex_", StringComparison.OrdinalIgnoreCase) ?? false))
                        continue;
                    throw new IOException("请先退出 Codex、Antigravity、IDE 和相关命令行，再执行迁移。");
                }
                catch (InvalidOperationException) { } // Process exited while the list was inspected.
                catch (System.ComponentModel.Win32Exception) { } // The process belongs to a protected or unavailable session.
            }
        }
        finally { foreach (var process in all) process.Dispose(); }
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern SafeProcessHandle OpenProcess(uint access, bool inheritHandle, int processId);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool OpenProcessToken(SafeProcessHandle process, uint desiredAccess, out SafeAccessTokenHandle token);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
    private static extern bool MoveFileExW(string source, string destination, uint flags);

    private static void MoveDurably(string source, string destination, bool replace = false)
    {
        if (!OperatingSystem.IsWindows())
        {
            File.Move(source, destination, replace);
            return;
        }
        // WRITE_THROUGH, with REPLACE_EXISTING only for our atomic journal update.
        // Omitting COPY_ALLOWED ensures a data switch never becomes a cross-volume copy.
        if (!MoveFileExW(source, destination, 8u | (replace ? 1u : 0u)))
        {
            var error = new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            throw new IOException("无法在同一卷安全移动迁移文件。", error);
        }
    }

    private void RequireSupportedRoots() => MigrationFiles.CheckOverrides(home,
        checkProcesses ? Environment.GetEnvironmentVariable("CODEX_HOME") : null,
        checkProcesses ? Environment.GetEnvironmentVariable("CODEX_SQLITE_HOME") : null);
    private string ArchivePath(string path)
    {
        var full = Path.GetFullPath(path);
        MigrationFiles.SafePath(full);
        if (!string.Equals(Path.GetExtension(full), ".aitbackup", StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException("请选择 .aitbackup 格式的 Windows 备份。");
        if (new[] { state, Path.Combine(home, ".codex"), Path.Combine(home, ".gemini") }.Any(r => MigrationFiles.Below(full, r)))
            throw new ArgumentException("请把备份文件放在应用数据和恢复事务目录之外。");
        return full;
    }

    private static string Counts(IEnumerable<MigrationFile> files) => string.Join("\n",
        files.GroupBy(f => f.Category).OrderBy(g => g.Key, StringComparer.Ordinal).Select(g => $"  {g.Key}　{g.Count():N0} 个文件"));

    private const string Scope = "统计单位是已识别的本地文件。会话文件数可能与应用显示的聊天数不同。附件仅统计 Codex 附件目录内受支持的文档和媒体。云端数据、账号、程序及其他目录不在范围内。";

    public string Create(string backupPath, string password)
    {
        if (password.Length is < 8 or > 4096) throw new ArgumentException("备份密码需要 8 至 4096 个字符。");
        RequireIdle();
        RequireSupportedRoots();
        string output = ArchivePath(backupPath);
        if (File.Exists(output) || Directory.Exists(output)) throw new IOException("该文件已存在，请选择新的备份名称。");
        var manifest = new MigrationManifest(1, DateTimeOffset.UtcNow, MigrationFiles.Inventory(home));
        if (manifest.Files.Count == 0) throw new IOException("没有找到受支持的本地聊天文件。");
        string partial = Path.Combine(Path.GetDirectoryName(output)!, ".ait-backup-" + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            MigrationArchive.Create(home, partial, password, manifest);
            RequireIdle();
            if (!MigrationFiles.Inventory(home).SequenceEqual(manifest.Files))
                throw new IOException("备份期间源文件发生变化，未发布备份。");
            MigrationArchive.Read(partial, password);
            MigrationFiles.SafePath(output);
            MoveDurably(partial, output);
        }
        finally { if (File.Exists(partial)) File.Delete(partial); }
        return $"已创建加密备份，重新打开核验通过。\n{output}\n\n源机与备份核验一致：\n{Counts(manifest.Files)}\n\n{Scope}";
    }

    public string Verify(string backupPath, string password)
    {
        var verified = MigrationArchive.Read(ArchivePath(backupPath), password);
        return $"已逐文件核验 SHA-256 和备份身份验证标签。\n源机记录于 {verified.Manifest.SourceTime.ToLocalTime():g}。\n{Counts(verified.Manifest.Files)}\n\n{Scope}\n目标机尚未在本次核验中检查。";
    }

    private List<Entry> Targets(MigrationManifest manifest)
    {
        var entries = new List<Entry>(manifest.Files.Count);
        foreach (var file in manifest.Files)
        {
            string path = MigrationFiles.Local(home, file.Path);
            MigrationFiles.CheckDatabase(path);
            if (Directory.Exists(path)) throw new IOException("目标被同名目录占用，无法安全替换。");
            entries.Add(new(file, File.Exists(path) ? MigrationFiles.Inspect(home, file.Path).Hash : null));
        }
        return entries;
    }

    private string Token(string source, MigrationArchive.Verified verified, List<Entry> entries)
    {
        var evidence = JsonSerializer.SerializeToUtf8Bytes(new { source, home, verified.Identity,
            existing = entries.Select(x => new { x.File.Path, x.Original }) });
        return Convert.ToHexString(SHA256.HashData(evidence));
    }

    public MigrationPreview Preview(string backupPath, string password)
    {
        RequireSupportedRoots();
        string archive = ArchivePath(backupPath);
        var verified = MigrationArchive.Read(archive, password);
        var entries = Targets(verified.Manifest);
        int existing = entries.Count(x => x.Original != null);
        var roots = verified.Manifest.Files.Select(f => f.Path.StartsWith(".codex/", StringComparison.Ordinal)
            ? ".codex" : ".gemini/" + f.Path.Split('/')[1]).Distinct().Select(r => Path.Combine(home, r.Replace('/', Path.DirectorySeparatorChar)));
        var message = $"已核验备份。目标根目录：\n{string.Join("\n", roots)}\n\n新增 {entries.Count - existing:N0} 项，替换并保留原件 {existing:N0} 项。其他文件保持原位。\n{Counts(verified.Manifest.Files)}\n\n{Scope}\nCodex 数据库内保存的旧用户目录、会话记录及附件绝对路径会原样保留。账户名或路径不同时，迁入后请打开原应用核对侧栏和附件。";
        return new(message, Token(archive, verified, entries));
    }

    private FileStream Lock()
    {
        MigrationFiles.SafePath(state);
        Directory.CreateDirectory(state);
        string path = Path.Combine(state, "operation.lock");
        MigrationFiles.SafePath(path);
        return new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    }

    private static bool Active(string phase) => phase is "staging" or "applying" or "rolling_back" or "undoing";
    private string Folder(Journal j) => Path.Combine(state, j.Id);
    private string Slot(Journal j, string set, int number)
    {
        string path = Path.Combine(Folder(j), set, number.ToString("D6", CultureInfo.InvariantCulture));
        MigrationFiles.SafePath(path);
        return path;
    }

    private void Save(Journal j)
    {
        string file = Path.Combine(Folder(j), "journal.json");
        MigrationFiles.SafePath(file);
        string tmp = Path.Combine(Folder(j), "." + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            using (var output = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                JsonSerializer.Serialize(output, j);
                output.Flush(true);
            }
            MoveDurably(tmp, file, true);
        }
        finally { if (File.Exists(tmp)) File.Delete(tmp); }
    }

    private List<Journal> Journals()
    {
        MigrationFiles.SafePath(state);
        var records = new List<Journal>();
        if (!Directory.Exists(state)) return records;
        foreach (var dir in Directory.EnumerateDirectories(state))
        {
            string id = Path.GetFileName(dir);
            if (!Guid.TryParseExact(id, "N", out _)) continue;
            var path = Path.Combine(dir, "journal.json");
            MigrationFiles.SafePath(path);
            if (!File.Exists(path)) continue;
            using var input = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            var j = JsonSerializer.Deserialize<Journal>(input);
            if (j == null || j.Id != id || j.Version != 1 || j.Files == null || j.Files.Count is 0 or > 100000 ||
                (!Active(j.Phase) && j.Phase is not ("committed" or "undone" or "aborted")) ||
                j.Files.Any(e => e?.File == null || e.File.Category == null || MigrationFiles.Category(e.File.Path) != e.File.Category))
                throw new InvalidDataException("本地恢复记录不完整。");
            records.Add(j);
        }
        return records.OrderByDescending(j => j.Created).ThenByDescending(j => j.Id, StringComparer.Ordinal).ToList();
    }

    private static string Digest(string path)
    {
        using var input = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        return Convert.ToHexString(SHA256.HashData(input));
    }

    public string Restore(string backupPath, string password, string previewToken)
    {
        RequireSupportedRoots();
        string archive = ArchivePath(backupPath);
        RequireIdle();
        using var lease = Lock();
        if (Journals().Any(j => Active(j.Phase))) throw new IOException("存在未完成的事务，请先修复中断事务。");
        Journal? job = null;
        try
        {
            MigrationArchive.Read(archive, password, verified =>
            {
                var entries = Targets(verified.Manifest);
                if (!string.Equals(previewToken, Token(archive, verified, entries), StringComparison.Ordinal))
                    throw new IOException("备份、目标或预览凭据已经变化，请重新预览并确认。");
                job = new Journal { Id = Guid.NewGuid().ToString("N"), Created = DateTimeOffset.UtcNow,
                    SourceTime = verified.Manifest.SourceTime, Files = entries };
                foreach (string sub in new[] { "stage", "original", "after" })
                {
                    var dir = Path.Combine(Folder(job), sub);
                    MigrationFiles.SafePath(dir);
                    Directory.CreateDirectory(dir);
                }
                Save(job);
            }, i => new FileStream(Slot(job!, "stage", i), FileMode.CreateNew, FileAccess.Write, FileShare.None));
            var j = job!;
            RequireIdle();
            j.ImageTime = DateTimeOffset.UtcNow;
            j.Phase = "applying";
            Save(j);
            for (int i = 0; i < j.Files.Count; i++)
            {
                var entry = j.Files[i];
                string target = MigrationFiles.Local(home, entry.File.Path);
                MigrationFiles.CheckDatabase(target);
                if ((File.Exists(target) ? Digest(target) : null) != entry.Original || Directory.Exists(target))
                    throw new IOException("目标在预览后发生变化，已停止恢复。");
                Directory.CreateDirectory(Path.GetDirectoryName(target)!);
                if (entry.Original != null) MoveDurably(target, Slot(j, "original", i));
                TestCheckpoint?.Invoke("original", i);
                MigrationFiles.SafePath(target);
                MoveDurably(Slot(j, "stage", i), target);
                TestCheckpoint?.Invoke("installed", i);
            }
            RequireIdle();
            foreach (var entry in j.Files)
                if (MigrationFiles.Inspect(home, entry.File.Path) != entry.File) throw new IOException("新机文件核验失败。");
            RequireIdle();
            j.TargetTime = DateTimeOffset.UtcNow;
            j.Phase = "committed";
            Save(j);
            return Report(j, true).Summary;
        }
        catch
        {
            if (job != null && Directory.Exists(Folder(job)))
            {
                job.TargetTime = null;
                if (job.Phase == "staging") { ClearStage(job); job.Phase = "aborted"; Save(job); }
                else Reverse(job, false);
            }
            throw;
        }
    }

    private void ClearStage(Journal j)
    {
        for (int i = 0; i < j.Files.Count; i++)
        {
            string file = Slot(j, "stage", i);
            if (File.Exists(file)) File.Delete(file);
        }
    }

    private void Reverse(Journal j, bool undo)
    {
        RequireIdle();
        j.Phase = undo ? "undoing" : "rolling_back";
        Save(j);
        for (int i = j.Files.Count - 1; i >= 0; i--)
        {
            var entry = j.Files[i];
            string target = MigrationFiles.Local(home, entry.File.Path);
            MigrationFiles.CheckDatabase(target);
            var prior = Slot(j, "original", i);
            var after = Slot(j, "after", i);
            if (Directory.Exists(target)) throw new IOException("目标位置出现目录，已保留所有副本。");
            bool hasPrior = File.Exists(prior);
            if (entry.Original != null && !hasPrior)
            {
                if (!File.Exists(target)) throw new IOException("无法确认原目标文件，已保留事务记录。");
                continue; // Untouched, or a previous reversal already moved the original back.
            }
            if (hasPrior && Digest(prior) != entry.Original) throw new IOException("原件与记录不符，已保留所有副本。");
            if (!hasPrior && File.Exists(Slot(j, "stage", i))) continue; // This new file was never installed.
            if (File.Exists(target))
            {
                if (!File.Exists(after)) MoveDurably(target, after);
                else if (hasPrior) throw new IOException("目标和撤销后副本同时存在，已保留两者。");
            }
            if (hasPrior) MoveDurably(prior, target);
            TestCheckpoint?.Invoke("reversed", i);
        }
        j.Phase = undo ? "undone" : "aborted";
        Save(j); // Publish the terminal state before removing uninstalled staging evidence.
        ClearStage(j);
    }

    public string Undo()
    {
        RequireIdle();
        using var lease = Lock();
        var all = Journals();
        if (all.Any(j => Active(j.Phase))) throw new IOException("请先修复中断的事务。");
        var latest = all.FirstOrDefault(j => j.Phase == "committed") ?? throw new IOException("没有可撤销的恢复。");
        Reverse(latest, true);
        return "已撤销上次恢复。迁入后产生或修改的已迁移文件已保留在：\n" + Path.Combine(Folder(latest), "after");
    }

    public string Recover()
    {
        RequireIdle();
        using var lease = Lock();
        var pending = Journals().Where(j => Active(j.Phase)).ToList();
        foreach (var j in pending)
        {
            if (j.Phase == "staging") { ClearStage(j); j.Phase = "aborted"; Save(j); }
            else Reverse(j, j.Phase == "undoing");
        }
        return pending.Count == 0 ? "没有需要修复的中断事务。" : $"已处理 {pending.Count} 个中断事务。";
    }

    private MigrationRecord Report(Journal j, bool newest)
    {
        string status = j.Phase switch { "committed" => "已完成", "undone" => "已撤销", "aborted" => "已回滚",
            "staging" => "暂存中", "applying" => "恢复中", "rolling_back" => "回滚中", _ => "撤销中" };
        string image = j.ImageTime.HasValue ? j.ImageTime.Value.ToLocalTime().ToString("g") + "，全部文件验证通过" : "未完成核验";
        string target = j.TargetTime.HasValue ? j.TargetTime.Value.ToLocalTime().ToString("g") + "，安装后逐文件 SHA-256 一致" : "未完成核验";
        var lines = new List<string> { $"恢复事务 {j.Id}　{status}", $"旧机盘点：{j.SourceTime.ToLocalTime():g}",
            "映像核验：" + image, "新机核验：" + target, "", "备份时各类别文件数（本次已通过的核验阶段均与清单一致）：",
            Counts(j.Files.Select(e => e.File)), "", Scope,
            "请在原应用打开最近聊天、归档聊天和一个附件。数据库内的旧路径及云端附件需自行核对。" };
        if (j.Accepted.HasValue) lines.Add("人工验收已保存：" + j.Accepted.Value.ToLocalTime().ToString("g"));
        if (j.Phase != "committed" || !newest) lines.Add("这是历史记录，当时的计数不代表当前文件。");
        return new(j.Id, status, string.Join("\n", lines), newest && j.Phase == "committed", j.Recent, j.Archived, j.Attachment);
    }

    public IReadOnlyList<MigrationRecord> Records()
    {
        var jobs = Journals();
        string? newest = jobs.Any(j => Active(j.Phase)) ? null : jobs.FirstOrDefault(j => j.Phase == "committed")?.Id;
        return jobs.Select(j => Report(j, j.Id == newest)).ToList();
    }

    public string Status()
    {
        var records = Records();
        return records.Count == 0 ? "此账户尚无 Windows 恢复记录。" : string.Join("\n\n", records.Select(r => r.Summary));
    }

    public string Acceptance(string transactionId, bool recent, bool archived, bool attachment)
    {
        using var lease = Lock();
        var jobs = Journals();
        var j = jobs.FirstOrDefault(r => r.Phase == "committed");
        if (j == null || j.Id != transactionId || j.TargetTime == null || jobs.Any(r => Active(r.Phase)))
            throw new IOException("这份记录已经切换或尚未完成核验，请刷新事务列表。");
        j.Recent = recent; j.Archived = archived; j.Attachment = attachment;
        j.Accepted = DateTimeOffset.UtcNow;
        Save(j);
        return "人工验收结果已保存到本机。";
    }
}
