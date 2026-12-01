using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace AIToolkit.Windows;

internal sealed record MigrationFile(string Path, string Category, long Size, string Hash);
internal sealed record MigrationManifest(int Version, DateTimeOffset SourceTime, List<MigrationFile> Files);

internal static class MigrationFiles
{
    private static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;
    private static readonly string[] CodexDirs = { "sessions", "archived_sessions", "attachments" };
    private static readonly string[] Antigravity = { "antigravity", "antigravity-ide" };
    private static readonly HashSet<string> AttachmentExtensions = new(Names)
        { ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".pdf", ".mp3", ".m4a", ".wav", ".mp4", ".mov", ".webm" };
    private static readonly Regex IndexName = new(@"^(?:state|thread_history)(?:_[0-9]+)?\.sqlite$", RegexOptions.IgnoreCase);
    private static readonly Regex Reserved = new(@"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", RegexOptions.IgnoreCase);

    internal static void SafePath(string path)
    {
        string full = Path.GetFullPath(path);
        for (string? item = full; item != null; item = Path.GetDirectoryName(item))
        {
            try
            {
                var attributes = File.GetAttributes(item);
                if ((attributes & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("所选路径含符号链接或重解析点，已停止操作。");
                if (item != full && (attributes & FileAttributes.Directory) == 0)
                    throw new IOException("迁移路径的上级位置被普通文件占用。");
            }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
        }
    }

    internal static bool Below(string path, string root)
    {
        string prefix = Path.TrimEndingDirectorySeparator(Path.GetFullPath(root));
        var comparison = OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal;
        return string.Equals(path, prefix, comparison) || path.StartsWith(prefix + Path.DirectorySeparatorChar, comparison);
    }

    internal static string? Category(string relative)
    {
        if (string.IsNullOrEmpty(relative) || relative.Length > 2000 || relative.Contains('\\')) return null;
        var parts = relative.Split('/');
        if (parts.Any(p => p.Length is 0 or > 255 || p is "." or ".." || p.EndsWith(' ') || p.EndsWith('.') ||
            p.Any(c => c < 32 || "<>:\"|?*".Contains(c)) || Reserved.IsMatch(p))) return null;

        string file = parts[^1];
        string ext = Path.GetExtension(file);
        if (parts[0] == ".codex")
        {
            if (parts.Length == 2 && IndexName.IsMatch(file)) return "Codex 会话索引库";
            if (parts.Length == 2 && file == "session_index.jsonl") return "Codex 会话名称索引";
            if (parts.Length == 3 && parts[1] == "sqlite" && IndexName.IsMatch(file)) return "Codex 会话索引库";
            if (parts.Length < 3) return null;
            if (parts[1] == "attachments" && AttachmentExtensions.Contains(ext)) return "Codex 附件文件";
            if (file.StartsWith("rollout-", StringComparison.OrdinalIgnoreCase) && Names.Equals(ext, ".jsonl"))
                return parts[1] switch { "sessions" => "Codex 常规会话记录", "archived_sessions" => "Codex 归档会话记录", _ => null };
            return null;
        }
        if (parts.Length < 3 || parts[0] != ".gemini" || !Antigravity.Contains(parts[1])) return null;
        string app = parts[1] == "antigravity" ? "Antigravity " : "Antigravity IDE ";
        if (parts.Length == 3 && file == "conversation_summaries.db") return app + "会话摘要库";
        if (parts.Length == 4 && parts[2] == "conversations" && Guid.TryParseExact(Path.GetFileNameWithoutExtension(file), "D", out _) &&
            (Names.Equals(ext, ".db") || Names.Equals(ext, ".sqlite") || Names.Equals(ext, ".pb"))) return app + "会话文件";
        if (parts.Length == 7 && parts[2] == "brain" && Guid.TryParseExact(parts[3], "D", out _) &&
            parts[4] == ".system_generated" && parts[5] == "logs" && parts[6] == "transcript.jsonl") return app + "文字记录";
        return null;
    }

    internal static string Local(string home, string relative)
    {
        if (Category(relative) == null) throw new InvalidDataException("备份包含未经允许的聊天数据路径。");
        var absolute = Path.GetFullPath(Path.Combine(home, relative.Replace('/', Path.DirectorySeparatorChar)));
        if (!Below(absolute, home)) throw new InvalidDataException("数据目标不在用户目录内。");
        SafePath(absolute);
        return absolute;
    }

    private static IEnumerable<string> Children(string dir)
    {
        SafePath(dir);
        return Directory.Exists(dir) ? Directory.EnumerateFileSystemEntries(dir) : Enumerable.Empty<string>();
    }

    private static IEnumerable<string> Tree(string dir)
    {
        var dirs = new Stack<string>();
        dirs.Push(dir);
        while (dirs.TryPop(out var item))
        {
            foreach (var child in Children(item))
            {
                SafePath(child);
                if (Directory.Exists(child)) dirs.Push(child);
                else yield return child;
            }
        }
    }

    private static IEnumerable<string> Candidates(string home)
    {
        string codex = Path.Combine(home, ".codex");
        foreach (var dbHome in new[] { codex, Path.Combine(codex, "sqlite") })
        {
            foreach (string entry in Children(dbHome))
            {
                string name = Path.GetFileName(entry);
                if (IndexName.IsMatch(name) || (dbHome == codex && name == "session_index.jsonl")) yield return entry;
                RefuseOrphan(home, entry);
            }
        }
        foreach (var folder in CodexDirs)
            foreach (var item in Tree(Path.Combine(codex, folder))) yield return item;
        foreach (var profile in Antigravity)
        {
            string root = Path.Combine(home, ".gemini", profile);
            string summary = Path.Combine(root, "conversation_summaries.db");
            SafePath(summary);
            if (File.Exists(summary)) yield return summary;
            foreach (string suffix in new[] { "-wal", "-journal", "-shm" }) RefuseOrphan(home, summary + suffix);
            foreach (var entry in Children(Path.Combine(root, "conversations")))
            {
                RefuseOrphan(home, entry);
                yield return entry;
            }
            foreach (var entry in Children(Path.Combine(root, "brain")))
            {
                if (!Guid.TryParseExact(Path.GetFileName(entry), "D", out _)) continue;
                string transcript = Path.Combine(entry, ".system_generated", "logs", "transcript.jsonl");
                SafePath(transcript);
                if (File.Exists(transcript)) yield return transcript;
            }
        }
    }

    private static void RefuseOrphan(string home, string file)
    {
        int dash = file.LastIndexOf('-');
        if (dash < 0 || file[dash..] is not ("-wal" or "-shm" or "-journal")) return;
        string db = file[..dash];
        if (Category(Path.GetRelativePath(home, db).Replace(Path.DirectorySeparatorChar, '/')) != null &&
            File.Exists(file) && !File.Exists(db)) throw new IOException("发现缺少主数据库的 SQLite 日志，请核对应用数据后重试。");
    }

    internal static void CheckOverrides(string home, string? codexHome, string? sqliteHome)
    {
        string standard = Path.GetFullPath(Path.Combine(home, ".codex"));
        string sqlite = Path.Combine(standard, "sqlite");
        static bool At(string value, string expected) => Path.IsPathFullyQualified(value) &&
            string.Equals(Path.TrimEndingDirectorySeparator(Path.GetFullPath(value)), expected, StringComparison.OrdinalIgnoreCase);
        if (!string.IsNullOrWhiteSpace(codexHome) && !At(codexHome, standard))
            throw new IOException("已检测到自定义 CODEX_HOME。本版本仅迁移用户目录下 .codex 的聊天数据，无法对当前配置执行迁移。");
        if (!string.IsNullOrWhiteSpace(sqliteHome))
        {
            if (!At(sqliteHome, standard) && !At(sqliteHome, sqlite))
                throw new IOException("已检测到外部 CODEX_SQLITE_HOME。本版本支持 .codex 和 .codex/sqlite 中的会话索引。");
            return;
        }
        // Consult only this setting. Never copy or log the configuration file.
        string config = Path.Combine(standard, "config.toml");
        SafePath(config);
        if (!File.Exists(config)) return;
        foreach (string line in File.ReadLines(config))
        {
            string stripped = line.Trim();
            if (stripped.StartsWith('[')) break; // top-level settings precede named tables.
            var setting = Regex.Match(stripped, """^(?:sqlite_home|'sqlite_home'|"sqlite_home")\s*=\s*(.+)$""");
            if (!setting.Success) continue;
            string raw = setting.Groups[1].Value.Trim();
            var literal = Regex.Match(raw, """^'([^']*)'\s*(?:#.*)?$""");
            var quoted = Regex.Match(raw, """^("(?:\\.|[^"\\])*")\s*(?:#.*)?$""");
            string? value = literal.Success ? literal.Groups[1].Value : null;
            if (quoted.Success)
            {
                try { value = JsonSerializer.Deserialize<string>(quoted.Groups[1].Value); }
                catch (JsonException) { }
            }
            if (value == null || (!At(value, standard) && !At(value, sqlite)))
                throw new IOException("Codex 配置指定了其他 SQLite 目录或无法确认的位置。本版本支持 .codex 和 .codex/sqlite 中的会话索引。");
        }
    }

    internal static void CheckDatabase(string path)
    {
        string ext = Path.GetExtension(path);
        if (!Names.Equals(ext, ".db") && !Names.Equals(ext, ".sqlite")) return;
        foreach (var suffix in new[] { "-wal", "-journal", "-shm" })
        {
            var side = path + suffix;
            SafePath(side);
            if (File.Exists(side))
                throw new IOException("会话数据库仍带有 SQLite 日志或共享内存文件。请在原应用正常打开并彻底退出后重试，勿手动删除数据库日志。");
        }
    }

    internal static MigrationFile Inspect(string home, string relative)
    {
        string path = Local(home, relative);
        CheckDatabase(path);
        if (Directory.Exists(path)) throw new IOException("聊天文件位置被同名目录占用。");
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        return new(relative, Category(relative)!, stream.Length, Convert.ToHexString(SHA256.HashData(stream)));
    }

    internal static List<MigrationFile> Inventory(string home)
    {
        var result = new List<MigrationFile>();
        var names = new HashSet<string>(Names);
        foreach (var file in Candidates(home))
        {
            string relative = Path.GetRelativePath(home, file).Replace(Path.DirectorySeparatorChar, '/');
            if (Category(relative) == null) continue;
            if (!names.Add(relative)) throw new IOException("源机存在大小写冲突的迁移文件。");
            result.Add(Inspect(home, relative));
            if (result.Count > 100000) throw new IOException("本版本一次最多支持 100000 个聊天数据文件。");
        }
        return result.OrderBy(f => f.Path, StringComparer.Ordinal).ToList();
    }
}
