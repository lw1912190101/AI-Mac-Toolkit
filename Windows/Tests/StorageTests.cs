using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using AIToolkit.Windows;
using Microsoft.Win32.SafeHandles;

namespace AIToolkit.Windows;

public static class StorageTests
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool CreateHardLinkW(string name, string existingFile, IntPtr security);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool DeviceIoControl(SafeFileHandle handle, uint control, IntPtr input, uint inputSize,
                                              IntPtr output, uint outputSize, out uint written, IntPtr overlapped);

    private static void Expect(bool value, string message)
    {
        if (!value) throw new InvalidOperationException("Storage fixture: " + message);
    }

    public static void Run(string tempDirectory)
    {
        string root = Directory.CreateDirectory(Path.Combine(tempDirectory, "storage-" + Guid.NewGuid().ToString("N"))).FullName;
        try { Catalog(root); FileFixtures(root); Snapshots(root); }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static void Catalog(string root)
    {
        string home = Path.Combine(root, "user");
        string local = Path.Combine(home, "AppData", "Local"), roaming = Path.Combine(home, "AppData", "Roaming");
        string programs = Path.Combine(local, "Programs"), store = Path.Combine(root, "WindowsApps");
        const string family = "OpenAI.Codex_2p2nqsd0c76g0";
        string state = Path.Combine(local, "Packages", family);
        string real = Path.Combine(store, "OpenAI.Codex_1.0.0.0_x64__2p2nqsd0c76g0");
        string impostor = Path.Combine(local, "Packages", "OpenAI.Codex_unrelated");
        string otherInstall = Path.Combine(store, "OpenAI.Codex_unrelated");
        string antigravity = Path.Combine(programs, "Antigravity IDE");
        string buddy = Path.Combine(roaming, "WorkBuddy");
        string homeOverride = Path.Combine(root, "custom-codex-home");
        foreach (string path in new[] { state, real, impostor, otherInstall, antigravity, buddy, homeOverride })
            Directory.CreateDirectory(path);
        var roots = StorageCatalog.DiscoverIn(home, local, roaming, [programs],
            name => name == family ? [real] : [], variable => variable == "CODEX_HOME" ? homeOverride : null, CancellationToken.None);
        Expect(roots.Any(p => p.Id == "codex" && p.Path == real && p.Category == "application") &&
               roots.Any(p => p.Id == "codex" && p.Path == state) && roots.Any(p => p.Id == "codex" && p.Path == homeOverride),
               "registered Store path, exact family data and configured Codex home are recognized");
        Expect(!roots.Any(p => p.Path == impostor || p.Path == otherInstall), "unrelated packages are excluded");
        Expect(roots.Any(p => p.Id == "antigravity" && p.Path == antigravity) && roots.Any(p => p.Id == "workbuddy" && p.Path == buddy),
               "per-user Antigravity installation and WorkBuddy profile");
        Expect(StorageCatalog.StorePackages.Installations("AIToolkit.StorageFixture_2p2nqsd0c76g0").Count == 0,
               "native package-family lookup is available on the Windows host");
    }

    private static void FileFixtures(string work)
    {
        string alpha = Directory.CreateDirectory(Path.Combine(work, "Alpha")).FullName;
        string nested = Directory.CreateDirectory(Path.Combine(alpha, "缓存")).FullName;
        string beta = Directory.CreateDirectory(Path.Combine(work, "Beta")).FullName;
        string outside = Directory.CreateDirectory(Path.Combine(work, "Outside")).FullName;
        string first = Path.Combine(alpha, "a.bin");
        File.WriteAllBytes(first, new byte[8_111]);
        File.WriteAllBytes(Path.Combine(nested, "c.bin"), new byte[9_001]);
        string hard = Path.Combine(beta, "alias.bin");
        if (!CreateHardLinkW(hard, first, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
        string sparse = Path.Combine(beta, "sparse.bin");
        const long sparseLength = 32L * 1024 * 1024;
        using (var file = new FileStream(sparse, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.Read))
        {
            if (!DeviceIoControl(file.SafeFileHandle, 0x900c4, IntPtr.Zero, 0, IntPtr.Zero, 0, out _, IntPtr.Zero))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            file.SetLength(sparseLength);
            file.Write(new byte[4096]);
        }
        string junction = Path.Combine(alpha, "junction");
        var cmd = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"))
        {
            UseShellExecute = false, CreateNoWindow = true,
            Arguments = "/d /c mklink /J \"%STORAGE_TEST_LINK%\" \"%STORAGE_TEST_TARGET%\""
        };
        cmd.Environment["STORAGE_TEST_LINK"] = junction;
        cmd.Environment["STORAGE_TEST_TARGET"] = outside;
        using (var process = Process.Start(cmd)!) { process.WaitForExit(); Expect(process.ExitCode == 0, "create junction"); }
        string externalFile = Path.Combine(outside, "private.bin");
        File.WriteAllBytes(externalFile, new byte[14000]);
        try
        {
            string missing = Path.Combine(work, "detached");
            StorageLocation[] roots =
            [
                new("a","Alpha",false,alpha,"data"), new("a","Alpha",false,nested,"cache"),
                new("b","Beta",false,beta,"data"), new("custom:missing","Detached",true,missing,"data"),
                new("explicit-link","Linked",true,Path.Combine(junction, "private.bin"),"data")
            ];
            var report = StorageScanner.ScanRoots(roots, CancellationToken.None);
            var a = report.Apps.Single(p => p.Id == "a");
            var b = report.Apps.Single(p => p.Id == "b").Paths.Single();
            Expect(a.Paths[0].Available && a.Paths[0].Logical == 8111 && a.Paths[0].Skipped == 1,
                   "parent should exclude both nested root and junction target");
            Expect(a.Paths[1].Logical == 9001 && a.Paths[1].Allocated > 0 && a.Paths[1].Skipped == 0,
                   "explicit nested directory allocation");
            Expect(b.Available && b.Logical == sparseLength && b.Allocated < b.Logical && b.Skipped == 0,
                   "sparse allocation and global hard-link deduplication");
            Expect(!report.Apps.Single(p => p.Id == "custom:missing").Paths[0].Available, "detached custom root");
            Expect(!report.Apps.Single(p => p.Id == "explicit-link").Paths[0].Available, "junction in explicit path's ancestors");
            using var cancelled = new CancellationTokenSource();
            cancelled.Cancel();
            bool interrupted = false;
            try { _ = StorageScanner.ScanRoots(roots, cancelled.Token); } catch (OperationCanceledException) { interrupted = true; }
            Expect(interrupted, "cancelled scans do not produce a report");
        }
        finally { Directory.Delete(junction); }
        Expect(File.Exists(externalFile), "junction target remains intact");
        string offline = Path.Combine(work, "offline.bin");
        File.WriteAllText(offline, "synthetic offline fixture");
        File.SetAttributes(offline, File.GetAttributes(offline) | FileAttributes.Offline);
        try
        {
            var item = StorageScanner.ScanRoots([new("offline", "Offline", true, offline, "data")],
                                                CancellationToken.None).Apps[0].Paths[0];
            Expect(!item.Available && item.Skipped == 1 && item.Allocated == 0,
                   "offline data should not be opened or counted");
        }
        finally { File.SetAttributes(offline, FileAttributes.Normal); }
    }

    private static void Snapshots(string work)
    {
        string store = Path.Combine(work, "history");
        string parent = Path.Combine(work, "TestProfile");
        string child = Path.Combine(parent, "Cache");
        string other = Path.Combine(work, "Other");
        StoragePath P(string path, long allocated, long logical, int skipped = 0, bool available = true)
            => new(path, "data", allocated, logical, skipped, available);
        StorageReport Scan(int tick, params StoragePath[] paths) => new(DateTimeOffset.UnixEpoch.AddSeconds(tick),
            [new StorageApp("tool", "Tool", false, paths.ToList())]);
        var baseline = StorageSnapshots.Record(Scan(1, P(parent, 100, 300), P(other, 10, 10)), store);
        Expect(baseline.Status == "baseline", "first observation establishes baseline");
        var split = StorageSnapshots.Record(Scan(2, P(parent, 40, 200), P(child, 60, 100), P(other, 16, 14)), store);
        Expect(split.AllocatedDelta == 6 && split.LogicalDelta == 4 && split.ComparedRoots == 1 &&
               split.Apps[0].Paths.Any(p => p.Path == parent && p.Status == "scopeChanged") &&
               split.Apps[0].Paths.Any(p => p.Path == child && p.Status == "added"), "nested scope across restart");
        var partial = StorageSnapshots.Record(Scan(3, P(parent, 0, 0, 1), P(child, 0, 0, 1, false), P(other, 15, 17)), store);
        Expect(partial.AllocatedDelta == -1 && partial.LogicalDelta == 3 &&
               partial.Apps[0].Paths.Count(p => p.Status == "unavailable") == 2, "incomplete reads do not report reclaimed bytes");
        var reconnected = StorageSnapshots.Record(Scan(4, P(parent, 45, 250), P(child, 70, 110)), store);
        Expect(reconnected.ComparedRoots == 0 && reconnected.Apps[0].Paths.Any(p => p.Status == "removed"),
               "reconnection and removed paths are excluded from deltas");
        Expect(StorageSnapshots.Record(Scan(2, P(parent, 888, 888)), store).Status == "outdated", "stale writers ignored");
        string shared = Path.Combine(work, "concurrent");
        Task.WaitAll(Enumerable.Range(1, 12).Select(i => Task.Run(() =>
            StorageSnapshots.Record(Scan(i, P(parent, i, i)), shared))).ToArray());
        var final = StorageSnapshots.Record(Scan(13, P(parent, 13, 13)), shared);
        Expect(final.PreviousDate == DateTimeOffset.UnixEpoch.AddSeconds(12) && final.AllocatedDelta == 1,
               "concurrent snapshots preserve latest complete baseline");
    }
}
