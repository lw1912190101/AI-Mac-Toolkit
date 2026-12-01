using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;

namespace AIToolkit.Windows;

public sealed record StoragePathChange(string Path, string Status, long? AllocatedDelta, long? LogicalDelta);
public sealed record StorageAppChange(string Id, string Name, long AllocatedDelta, long LogicalDelta,
                                     int ComparedRoots, List<StoragePathChange> Paths);
public sealed record StorageComparison(string Status, DateTimeOffset? PreviousDate, long AllocatedDelta,
                                      long LogicalDelta, int ComparedRoots, List<StorageAppChange> Apps);

public static class StorageSnapshots
{
    private sealed record Envelope(int Version, StorageReport Report);
    private static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;

    /// Store only the most recent completed scan. A stable lock file serializes
    /// read/compare/replace across app windows and independent processes.
    public static StorageComparison Record(StorageReport report, string? directory = null)
    {
        Validate(report);
        directory ??= Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                   "AI-Mac-Toolkit", "Windows", "StorageHistory");
        Directory.CreateDirectory(directory);
        using var guard = Acquire(Path.Combine(directory, "snapshot.lock"));
        string file = Path.Combine(directory, "last-scan.json");
        var previous = Read(file);
        if (previous != null && previous.Date >= report.Date) return new("outdated", previous.Date, 0, 0, 0, []);
        var result = previous == null ? new StorageComparison("baseline", null, 0, 0, 0, []) : Compare(previous, report);
        string stage = Path.Combine(directory, Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            using (var stream = new FileStream(stage, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                JsonSerializer.Serialize(stream, new Envelope(1, report));
                stream.Flush(flushToDisk: true);
            }
            File.Move(stage, file, overwrite: true);
        }
        finally { File.Delete(stage); }
        return result;
    }

    private static FileStream Acquire(string path)
    {
        var timer = Stopwatch.StartNew();
        while (true)
        {
            try { return new(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
            catch (IOException error) when (timer.Elapsed < TimeSpan.FromSeconds(4) &&
                ((error.HResult & 0xffff) is 32 or 33 || !OperatingSystem.IsWindows()))
            { Thread.Sleep(35); }
        }
    }

    private static StorageReport? Read(string path)
    {
        try
        {
            using var file = File.OpenRead(path);
            using var document = JsonDocument.Parse(file);
            if (!document.RootElement.TryGetProperty("Version", out var value) || !value.TryGetInt32(out int version)) return null;
            if (version != 1) throw new NotSupportedException("检测到较新版本的扫描快照。");
            var data = document.Deserialize<Envelope>();
            if (data?.Report == null) return null;
            Validate(data.Report);
            return data.Report;
        }
        catch (FileNotFoundException) { return null; }
        catch (JsonException) { return null; }
        catch (InvalidDataException) { return null; }
        catch (InvalidOperationException) { return null; }
    }

    private static void Validate(StorageReport report)
    {
        var apps = new HashSet<string>(Names);
        var roots = new HashSet<string>(Names);
        long allocated = 0, logical = 0;
        if (report.Apps == null) throw new InvalidDataException();
        foreach (var app in report.Apps)
        {
            if (app == null || string.IsNullOrWhiteSpace(app.Id) || string.IsNullOrWhiteSpace(app.Name) ||
                !apps.Add(app.Id) || app.Paths == null) throw new InvalidDataException();
            foreach (var path in app.Paths)
            {
                if (path == null || string.IsNullOrWhiteSpace(path.Path) || !roots.Add(path.Path) ||
                    path.Skipped < 0 || path.Allocated < 0 || path.Logical < 0 ||
                    path.Allocated > long.MaxValue - allocated || path.Logical > long.MaxValue - logical)
                    throw new InvalidDataException();
                allocated += path.Allocated;
                logical += path.Logical;
            }
        }
    }

    private static Dictionary<string, HashSet<string>> Boundaries(StorageReport report)
    {
        var paths = report.Apps.SelectMany(a => a.Paths).Select(p => p.Path).ToHashSet(Names);
        var result = new Dictionary<string, HashSet<string>>(Names);
        foreach (var child in paths)
        {
            for (string? ancestor = Path.GetDirectoryName(child); ancestor != null; ancestor = Path.GetDirectoryName(ancestor))
            {
                if (!paths.Contains(ancestor)) continue;
                if (!result.TryGetValue(ancestor, out var set)) result.Add(ancestor, set = new(Names));
                set.Add(child);
                break;
            }
        }
        return result;
    }

    private static StorageComparison Compare(StorageReport previous, StorageReport current)
    {
        var oldApps = previous.Apps.ToDictionary(a => a.Id, Names);
        var newApps = current.Apps.ToDictionary(a => a.Id, Names);
        var oldBoundaries = Boundaries(previous);
        var newBoundaries = Boundaries(current);
        var empty = new HashSet<string>(Names);
        var apps = new List<StorageAppChange>();
        foreach (var id in oldApps.Keys.Union(newApps.Keys, Names).OrderBy(k => k, Names))
        {
            var oldApp = oldApps.GetValueOrDefault(id);
            var newApp = newApps.GetValueOrDefault(id);
            var oldPaths = (oldApp?.Paths ?? []).ToDictionary(p => p.Path, Names);
            var newPaths = (newApp?.Paths ?? []).ToDictionary(p => p.Path, Names);
            long allocated = 0, logical = 0;
            int compared = 0;
            var changes = new List<StoragePathChange>();
            foreach (var path in oldPaths.Keys.Union(newPaths.Keys, Names).OrderBy(k => k, Names))
            {
                var old = oldPaths.GetValueOrDefault(path);
                var now = newPaths.GetValueOrDefault(path);
                string status;
                if (old is { Available: false } or { Skipped: > 0 } || now is { Available: false } or { Skipped: > 0 })
                    status = "unavailable";
                else if (old == null) status = "added";
                else if (now == null) status = "removed";
                else if (old.Category != now.Category ||
                         !oldBoundaries.GetValueOrDefault(path, empty).SetEquals(newBoundaries.GetValueOrDefault(path, empty)))
                    status = "scopeChanged";
                else
                {
                    compared++;
                    long da = now.Allocated - old.Allocated, dl = now.Logical - old.Logical;
                    allocated += da;
                    logical += dl;
                    if (da != 0 || dl != 0) changes.Add(new(path, "changed", da, dl));
                    continue;
                }
                changes.Add(new(path, status, null, null));
            }
            apps.Add(new(id, (newApp ?? oldApp)!.Name, allocated, logical, compared, changes));
        }
        return new("compared", previous.Date, apps.Sum(a => a.AllocatedDelta), apps.Sum(a => a.LogicalDelta),
                   apps.Sum(a => a.ComparedRoots), apps);
    }
}
