using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32.SafeHandles;

namespace AIToolkit.Windows;

public sealed record StorageLocation(string Id, string Name, bool Custom, string Path, string Category);
public sealed record StoragePath(string Path, string Category, long Allocated, long Logical, int Skipped, bool Available);
public sealed record StorageApp(string Id, string Name, bool Custom, List<StoragePath> Paths);
public sealed record StorageReport(DateTimeOffset Date, List<StorageApp> Apps);

public static class StorageScanner
{
    internal static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;

    public static StorageReport Scan(IReadOnlyList<string> customPaths, CancellationToken cancellation,
                                     IProgress<string>? progress = null)
    {
        cancellation.ThrowIfCancellationRequested();
        var roots = StorageCatalog.Discover(cancellation);
        foreach (string raw in customPaths)
        {
            string path = Normalize(raw);
            roots.Add(new("custom:" + path, Path.GetFileName(path) is { Length: > 0 } name ? name : path,
                          true, path, "data"));
        }
        return ScanRoots(roots, cancellation, progress);
    }

    public static StorageReport ScanRoots(IEnumerable<StorageLocation> locations, CancellationToken cancellation,
                                          IProgress<string>? progress = null)
    {
        cancellation.ThrowIfCancellationRequested();
        var claimed = new HashSet<string>(Names);
        var roots = new List<StorageLocation>();
        foreach (var location in locations)
        {
            string path = Normalize(location.Path);
            if (claimed.Add(path)) roots.Add(location with { Path = path });
        }
        var apps = new Dictionary<string, StorageApp>(Names);
        var seen = new HashSet<FileId>();
        foreach (var root in roots)
        {
            cancellation.ThrowIfCancellationRequested();
            progress?.Report("正在统计 " + root.Name);
            if (!apps.TryGetValue(root.Id, out var app))
            {
                app = new(root.Id, root.Name, root.Custom, new());
                apps.Add(root.Id, app);
            }
            app.Paths.Add(Measure(root, claimed, seen, cancellation));
        }
        cancellation.ThrowIfCancellationRequested();
        return new(DateTimeOffset.UtcNow, apps.Values.ToList());
    }

    internal static string Normalize(string path)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(path);
        if (path.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase)) path = @"\\" + path[8..];
        else if (path.StartsWith(@"\\?\", StringComparison.Ordinal)) path = path[4..];
        // Preserve an unreachable network selection as a removable row, without
        // enumerating the share or contacting the server.
        if (path.StartsWith(@"\\", StringComparison.Ordinal) && !path.StartsWith(@"\\.\", StringComparison.Ordinal))
            return Path.TrimEndingDirectorySeparator(Path.GetFullPath(path));
        if (!Path.IsPathFullyQualified(path) || path.Length < 3 || !char.IsAsciiLetter(path[0]) ||
            path[1] != ':' || (path[2] != '\\' && path[2] != '/') || path.AsSpan(2).Contains(':'))
            throw new ArgumentException("请选择本机驱动器上的完整目录路径。", nameof(path));
        return Path.TrimEndingDirectorySeparator(Path.GetFullPath(path));
    }

    private const FileAttributes Excluded = FileAttributes.ReparsePoint | FileAttributes.Offline |
        (FileAttributes)0x40000 | (FileAttributes)0x400000; // RecallOnOpen, RecallOnDataAccess
    private static readonly EnumerationOptions Children = new()
    {
        RecurseSubdirectories = false, AttributesToSkip = 0, IgnoreInaccessible = false,
        ReturnSpecialDirectories = false,
    };

    private static bool FileError(Exception error) =>
        error is IOException or UnauthorizedAccessException or Win32Exception or System.Security.SecurityException;

    private static StoragePath Measure(StorageLocation root, HashSet<string> claimed, HashSet<FileId> seen,
                                       CancellationToken cancellation)
    {
        long allocated = 0, logical = 0;
        int skipped = 0;
        bool available = false;
        var ancestors = new Stack<SafeFileHandle>();
        var stack = new Stack<(SafeFileHandle Handle, IEnumerator<string> Children)>();
        try
        {
            if (root.Path.StartsWith(@"\\", StringComparison.Ordinal))
                return new(root.Path, root.Category, 0, 0, 1, false);
            var drive = new DriveInfo(Path.GetPathRoot(root.Path)!);
            if (drive.DriveType == DriveType.Network) return new(root.Path, root.Category, 0, 0, 1, false);
            // Pin each ancestor against rename, reject junctions, and retain these
            // handles until the walk ends. This also covers a user-selected path
            // whose final component is normal but whose parent is a junction.
            var lineage = new Stack<string>();
            for (var dir = Directory.GetParent(root.Path); dir != null; dir = dir.Parent)
                lineage.Push(dir.FullName);
            foreach (var directory in lineage)
            {
                cancellation.ThrowIfCancellationRequested();
                var handle = Native.Open(directory, directory: true);
                ancestors.Push(handle);
                if ((Native.Attributes(handle) & Excluded) != 0)
                    return new(root.Path, root.Category, 0, 0, 1, false);
            }

            Inspect(root.Path, true);
            while (stack.Count != 0)
            {
                cancellation.ThrowIfCancellationRequested();
                var frame = stack.Peek();
                string? child = null;
                try { if (frame.Children.MoveNext()) child = frame.Children.Current; }
                catch (Exception error) when (FileError(error)) { skipped++; }
                if (child == null)
                {
                    stack.Pop();
                    frame.Children.Dispose();
                    frame.Handle.Dispose();
                }
                else if (!claimed.Contains(child)) Inspect(child, false);
            }
        }
        catch (Exception error) when (FileError(error)) { skipped++; }
        finally
        {
            foreach (var frame in stack) { frame.Children.Dispose(); frame.Handle.Dispose(); }
            foreach (var handle in ancestors) handle.Dispose();
        }
        return new(root.Path, root.Category, allocated, logical, skipped, available);

        void Inspect(string path, bool isRoot)
        {
            SafeFileHandle? handle = null;
            try
            {
                var attributes = File.GetAttributes(path);
                if ((attributes & Excluded) != 0) { skipped++; return; }
                handle = Native.Open(path, attributes.HasFlag(FileAttributes.Directory));
                attributes = Native.Attributes(handle);
                if ((attributes & Excluded) != 0) { skipped++; return; }
                if (attributes.HasFlag(FileAttributes.Directory))
                {
                    var children = Directory.EnumerateFileSystemEntries(path, "*", Children).GetEnumerator();
                    stack.Push((handle, children));
                    handle = null; // the directory frame owns this handle
                }
                else
                {
                    var (size, length, links) = Native.Sizes(handle, attributes);
                    if (links > 1 && !seen.Add(Native.Identity(handle)))
                    {
                        if (isRoot) available = true;
                        return;
                    }
                    allocated = checked(allocated + size);
                    logical = checked(logical + length);
                }
                if (isRoot) available = true;
            }
            catch (Exception error) when (FileError(error)) { skipped++; }
            finally { handle?.Dispose(); }
        }
    }

    private readonly record struct FileId(ulong Volume, ulong Low, ulong High);

    private static class Native
    {
        private const uint ReadAttributes = 0x80, OpenExisting = 3;
        private const uint BackupSemantics = 0x02000000, OpenReparsePoint = 0x00200000, OpenNoRecall = 0x00100000;
        private const int StandardInfoClass = 1, CompressionInfoClass = 8, FileIdInfoClass = 18;

        [StructLayout(LayoutKind.Sequential)]
        private struct StandardInfo { public long AllocationSize, EndOfFile; public uint Links; public byte DeletePending, Directory; }
        [StructLayout(LayoutKind.Sequential)]
        private struct CompressionInfo { public long CompressedSize; public ushort Format; public byte Unit, Chunk, Cluster, Padding1, Padding2, Padding3; }
        [StructLayout(LayoutKind.Sequential)]
        private struct IdInfo { public ulong Volume, Low, High; }
        [StructLayout(LayoutKind.Sequential)]
        private struct LegacyInfo
        {
            public uint Attributes, CreatedLow, CreatedHigh, AccessedLow, AccessedHigh, WrittenLow, WrittenHigh;
            public uint Volume, LengthHigh, LengthLow, Links, IndexHigh, IndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
        private static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security,
                                                         uint creation, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle handle, out LegacyInfo info);
        [DllImport("kernel32.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool Standard(SafeFileHandle handle, int kind, out StandardInfo info, uint size);
        [DllImport("kernel32.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool Compression(SafeFileHandle handle, int kind, out CompressionInfo info, uint size);
        [DllImport("kernel32.dll", EntryPoint = "GetFileInformationByHandleEx", SetLastError = true)]
        private static extern bool FileIdentity(SafeFileHandle handle, int kind, out IdInfo info, uint size);

        private static Win32Exception LastError() => new(Marshal.GetLastWin32Error());

        public static SafeFileHandle Open(string path, bool directory)
        {
            // Directories are held without delete sharing during enumeration.
            // Regular files only need a stable metadata handle and allow rename.
            var handle = CreateFileW(@"\\?\" + path, ReadAttributes, directory ? 3u : 7u, IntPtr.Zero,
                                     OpenExisting, BackupSemantics | OpenReparsePoint | OpenNoRecall, IntPtr.Zero);
            if (!handle.IsInvalid) return handle;
            var error = LastError();
            handle.Dispose();
            throw error;
        }

        public static FileAttributes Attributes(SafeFileHandle handle)
        {
            if (!GetFileInformationByHandle(handle, out var info)) throw LastError();
            return (FileAttributes)info.Attributes;
        }

        public static (long Allocated, long Logical, uint Links) Sizes(SafeFileHandle handle, FileAttributes attributes)
        {
            if (!Standard(handle, StandardInfoClass, out var info, (uint)Marshal.SizeOf<StandardInfo>())) throw LastError();
            long size = info.AllocationSize;
            if ((attributes & (FileAttributes.Compressed | FileAttributes.SparseFile)) != 0)
            {
                if (!Compression(handle, CompressionInfoClass, out var compression, (uint)Marshal.SizeOf<CompressionInfo>())) throw LastError();
                size = compression.CompressedSize;
            }
            if (size < 0 || info.EndOfFile < 0) throw new IOException("无效的文件大小。");
            return (size, info.EndOfFile, info.Links);
        }

        public static FileId Identity(SafeFileHandle handle)
        {
            if (FileIdentity(handle, FileIdInfoClass, out var id, (uint)Marshal.SizeOf<IdInfo>()) && (id.Low | id.High) != 0)
                return new(id.Volume, id.Low, id.High);
            if (!GetFileInformationByHandle(handle, out var info)) throw LastError();
            if ((info.IndexHigh | info.IndexLow) == 0) throw new IOException("无法识别硬链接文件。");
            return new(info.Volume, (ulong)info.IndexHigh << 32 | info.IndexLow, 0);
        }
    }
}
