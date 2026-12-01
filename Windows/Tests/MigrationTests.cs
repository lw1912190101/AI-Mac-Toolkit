using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;

namespace AIToolkit.Windows;

public static class MigrationTests
{
    private static void Check(bool yes, string message)
    {
        if (!yes) throw new InvalidOperationException("Migration test failed: " + message);
    }

    private static void Refuses(Action action)
    {
        try { action(); }
        catch (Exception e) when (e is IOException or ArgumentException or InvalidDataException or CryptographicException) { return; }
        throw new InvalidOperationException("Migration should have refused this operation.");
    }

    private static void Put(string home, string path, string value)
    {
        string file = Path.Combine(home, path);
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        File.WriteAllText(file, value);
    }

    public static void Run(string tempDirectory)
    {
        string source = Directory.CreateDirectory(Path.Combine(tempDirectory, "from")).FullName;
        string target = Directory.CreateDirectory(Path.Combine(tempDirectory, "to")).FullName;
        var old = new MigrationService(source);
        var fresh = new MigrationService(target);
        const string active = ".codex/sessions/2026/rollout-test.jsonl";
        const string archived = ".codex/archived_sessions/rollout-archived.jsonl";
        const string picture = ".codex/attachments/figure.png";
        const string db = ".codex/state_5.sqlite";
        const string index = ".codex/session_index.jsonl";
        const string conv = ".gemini/antigravity/conversations/00000000-0000-4000-8000-000000000001.pb";
        const string transcript = ".gemini/antigravity-ide/brain/00000000-0000-4000-8000-000000000002/.system_generated/logs/transcript.jsonl";
        const string pass = "synthetic-only passphrase";
        foreach (string relative in new[] { active, archived, picture, db, index, conv, transcript })
            Put(source, relative, "synthetic source " + relative);
        Put(source, picture, new string('s', MigrationArchive.Chunk + 3333));
        Put(source, archived, "");
        Put(source, ".codex/auth.json", "excluded-test-credential");
        Put(source, ".codex/config.toml", "excluded-test-config");
        Put(source, ".codex/attachments/passwords.json", "excluded-test-config");
        Put(source, ".codex/sessions/unrelated.jsonl", "not a session");
        Put(source, ".gemini/antigravity/credentials.json", "excluded-test-credential");
        Put(target, active, "original active");
        Put(target, db, "original index");
        Put(target, ".codex/auth.json", "retain original credentials");
        Put(target, ".codex/attachments/keep.txt", "unrelated existing file");
        Refuses(() => MigrationFiles.CheckOverrides(source, target, null));
        Refuses(() => MigrationFiles.CheckOverrides(source, null, target));
        MigrationFiles.CheckOverrides(source, Path.Combine(source, ".codex"), Path.Combine(source, ".codex", "sqlite"));
        Put(source, ".codex/config.toml", "sqlite_home = 'external-db'");
        Refuses(() => MigrationFiles.CheckOverrides(source, null, null));
        Put(source, ".codex/config.toml", "model = 'synthetic' # excluded from backup");
        string archive = Path.Combine(tempDirectory, "sample.aitbackup");
        Refuses(() => old.Create(archive, "abc"));
        string wal = Path.Combine(source, db + "-wal");
        File.WriteAllText(wal, "sqlite uncheckpointed sidecar fixture");
        Refuses(() => old.Create(archive, pass));
        Check(!File.Exists(archive), "never publish a partial archive");
        File.Delete(wal);
        string report = old.Create(archive, pass);
        Check(report.Contains("归档") && report.Contains("Antigravity IDE") && !report.Contains(pass), "backup source report");
        byte[] raw = File.ReadAllBytes(archive);
        Check(!Encoding.ASCII.GetString(raw).Contains("rollout-test") && !Encoding.ASCII.GetString(raw).Contains(pass), "encrypted names and passphrase");
        Refuses(() => old.Create(archive, pass));
        Refuses(() => fresh.Verify(archive, "incorrect"));
        Check(fresh.Verify(archive, pass).Contains("SHA-256"), "verify valid archive");
        string broken = Path.Combine(tempDirectory, "damaged.aitbackup");
        byte[] copy = (byte[])raw.Clone();
        copy[^18] ^= 0x40;
        File.WriteAllBytes(broken, copy);
        Refuses(() => fresh.Verify(broken, pass));
        File.WriteAllBytes(broken, raw[..^6]);
        Refuses(() => fresh.Verify(broken, pass));
        File.WriteAllBytes(broken, raw.Concat(new byte[] { 42 }).ToArray());
        Refuses(() => fresh.Verify(broken, pass));

        var first = fresh.Preview(archive, pass);
        Put(target, active, "edited after preview");
        Refuses(() => fresh.Restore(archive, pass, first.Token));
        Check(File.ReadAllText(Path.Combine(target, active)) == "edited after preview", "stale preview must have no side effects");
        Put(target, active, "original active");
        File.WriteAllText(Path.Combine(target, db + "-shm"), "open fixture");
        Refuses(() => fresh.Preview(archive, pass));
        File.Delete(Path.Combine(target, db + "-shm"));

        // Interrupt after an actual installation and again after a rollback rename.
        bool interruptedRollback = false;
        fresh.TestCheckpoint = (point, i) =>
        {
            if (point == "installed" && i == 2) throw new IOException("synthetic failure");
            if (point == "reversed" && !interruptedRollback) { interruptedRollback = true; throw new IOException("synthetic interruption"); }
        };
        Refuses(() => fresh.Restore(archive, pass, fresh.Preview(archive, pass).Token));
        var reopened = new MigrationService(target);
        Check(reopened.Records().All(r => !r.CanAccept), "interrupted operations cannot be accepted");
        reopened.Recover();
        Check(reopened.Records()[0].Status == "已回滚", "failed transaction rolls back");
        Check(File.ReadAllText(Path.Combine(target, active)) == "original active", "original content recovered");
        Check(File.ReadAllText(Path.Combine(target, db)) == "original index", "original index preserved");
        Check(!File.Exists(Path.Combine(target, picture)), "new file removed after rollback");

        reopened.Restore(archive, pass, reopened.Preview(archive, pass).Token);
        foreach (string p in new[] {active, archived, picture, db, index, conv, transcript})
            Check(File.ReadAllBytes(Path.Combine(source, p)).SequenceEqual(File.ReadAllBytes(Path.Combine(target, p))), "byte-exact restoration");
        Check(!File.Exists(Path.Combine(target, ".codex/config.toml")) && !File.Exists(Path.Combine(target, ".codex/attachments/passwords.json")), "credentials and config excluded");
        Check(!File.Exists(Path.Combine(target, ".codex/sessions/unrelated.jsonl")), "only named chat records");
        Check(File.ReadAllText(Path.Combine(target, ".codex/auth.json")) == "retain original credentials", "unrelated credentials preserved");
        Check(File.ReadAllText(Path.Combine(target, ".codex/attachments/keep.txt")) == "unrelated existing file", "out-of-scope files remain in place");
        var record = reopened.Records()[0];
        Check(record.CanAccept && record.Summary.Contains("安装后逐文件 SHA-256 一致"), "target evidence only after verification");
        reopened.Acceptance(record.Id, true, false, true);
        var later = new MigrationService(target);
        Check(later.Records()[0] is { Recent: true, Archived: false, Attachment: true }, "persisted acceptance");
        Put(target, active, "written after restore");
        later.Undo();
        Check(File.ReadAllText(Path.Combine(target, active)) == "original active", "undo restores original");
        Check(later.Records()[0] is { Status: "已撤销", CanAccept: false }, "undo invalidates current acceptance");
        Refuses(() => later.Acceptance(record.Id, true, true, true));
        var preserved = Path.Combine(target, "AppData", "Local", "AI-Mac-Toolkit", "Migration", record.Id, "after");
        Check(Directory.EnumerateFiles(preserved).Any(x => File.ReadAllText(x) == "written after restore"), "undo keeps edited content");

        foreach (string invalid in new[] { "../.codex/sessions/rollout-x.jsonl", ".codex/sessions/../rollout-x.jsonl",
            ".codex/sessions/CON/rollout-test.jsonl", ".codex/sessions/rollout-test.jsonl:payload",
            ".codex/auth.json", ".codex/config.toml", ".gemini/antigravity/conversations/credentials.db" })
            Check(MigrationFiles.Category(invalid) == null, "reject unsafe archive paths");
        string link = Path.Combine(source, ".codex", "sessions", "external");
        bool linkCreated = false;
        try { Directory.CreateSymbolicLink(link, target); linkCreated = true; }
        catch (UnauthorizedAccessException) { }
        catch (IOException) when (OperatingSystem.IsWindows()) { } // Developer mode may be disabled.
        if (linkCreated)
        {
            try { Refuses(() => old.Create(Path.Combine(tempDirectory, "link.aitbackup"), pass)); }
            finally { Directory.Delete(link); }
        }
    }
}
