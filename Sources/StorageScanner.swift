import Darwin
import Foundation

struct MeasuredDirectory: Codable {
    let path: String
    let allocated: Int64
    let logical: Int64
}

struct DiskUsage {
    var directories: [MeasuredDirectory]?
    var allocatedBytes: Int64 = 0
    var logicalBytes: Int64 = 0
    var itemCount = 0
    var skippedCount = 0
    var cancelled = false
    var exists = false
}

/// Use one instance serially for all roots of a scan. The first root to
/// encounter an inode receives its size. Start a new instance for a rescan.
final class StorageScanner {
    private struct FileIdentity: Hashable {
        let device: dev_t
        let inode: ino_t

        init(_ info: stat) {
            device = info.st_dev
            inode = info.st_ino
        }
    }

    private final class Exclusion {
        var omit = false
        var children: [String: Exclusion] = [:]
    }

    private struct ChildStart {
        let name: String
        let allocatedBefore: Int64
        let logicalBefore: Int64
    }

    private struct DirectoryFrame {
        let stream: UnsafeMutablePointer<DIR>
        let exclusion: Exclusion?
        let childStart: ChildStart?
    }

    private var seen: Set<FileIdentity> = []

    /// Counts each inode's st_blocks (512-byte units) and st_size, including
    /// directory metadata. Links are measured as links. Exclusions are absolute
    /// paths and also prune their descendants. Progress is the number of
    /// counted items in this root. Missing roots have exists == false.
    func measure(
        path: String,
        excluding: Set<String> = [],
        trackDirectories: Bool = false,
        isCancelled: () -> Bool = { false },
        progress: ((Int) -> Void)? = nil
    ) -> DiskUsage {
        var usage = DiskUsage()
        guard !isCancelled() else {
            usage.cancelled = true
            return usage
        }
        // Strip trailing slashes so lstat never follows the final symlink.
        let root = Self.absolutePath(path)
        guard let root, !root.utf8.contains(0) else { return usage }
        var rootInfo = stat()
        guard lstat(root, &rootInfo) == 0 else {
            if errno != ENOENT && errno != ENOTDIR {
                usage.exists = true
                usage.skippedCount = 1
            }
            return usage
        }
        usage.exists = true
        let rules = Self.exclusions(for: root, paths: excluding)
        guard rules?.omit != true else { return usage }

        if trackDirectories && (rootInfo.st_mode & S_IFMT) == S_IFDIR {
            usage.directories = []
        }
        let prefix = root == "/" ? "/" : root + "/"
        var stack: [DirectoryFrame] = []
        // Keep only the current depth of directory descriptors open. Directory
        // streams must also be closed when cancellation unwinds the traversal.
        defer { for frame in stack { closedir(frame.stream) } }

        func account(_ info: stat, name: UnsafePointer<CChar>, parent: Int32, rule: Exclusion?) {
            let identity = FileIdentity(info)
            guard seen.insert(identity).inserted else { return }
            let isDirectory = (info.st_mode & S_IFMT) == S_IFDIR
            var child: ChildStart?
            if isDirectory && stack.count == 1 && usage.directories != nil, let childName = String(validatingUTF8: name) {
                child = ChildStart(name: childName, allocatedBefore: usage.allocatedBytes, logicalBefore: usage.logicalBytes)
            }
            usage.itemCount += 1
            usage.logicalBytes += max(0, info.st_size)
            usage.allocatedBytes += max(0, info.st_blocks) * 512
            if usage.itemCount.isMultiple(of: 512) { progress?(usage.itemCount) }
            guard isDirectory else { return }

            let descriptor = openat(parent, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
            guard descriptor >= 0 else {
                usage.skippedCount += 1
                return
            }
            var opened = stat()
            // A renamed or replaced directory must not redirect this scan.
            guard fstat(descriptor, &opened) == 0, FileIdentity(opened) == identity,
                  let stream = fdopendir(descriptor) else {
                close(descriptor)
                usage.skippedCount += 1
                return
            }
            stack.append(DirectoryFrame(stream: stream, exclusion: rule, childStart: child))
        }

        root.withCString { account(rootInfo, name: $0, parent: AT_FDCWD, rule: rules) }
        while let frame = stack.last {
            if isCancelled() {
                usage.cancelled = true
                break
            }
            errno = 0
            guard let entry = readdir(frame.stream) else {
                if errno != 0 { usage.skippedCount += 1 }
                // Depth-first traversal keeps every byte attributed to this child adjacent.
                if let child = frame.childStart, let count = usage.directories?.count {
                    if count < 1024 {
                        let directory = MeasuredDirectory(path: prefix + child.name,
                            allocated: usage.allocatedBytes - child.allocatedBefore,
                            logical: usage.logicalBytes - child.logicalBefore)
                        usage.directories?.append(directory)
                    } else {
                        // A partial list would report spurious changes on the next scan.
                        usage.directories = nil
                    }
                }
                closedir(frame.stream)
                stack.removeLast()
                continue
            }
            let parent = dirfd(frame.stream)
            withUnsafeBytes(of: &entry.pointee.d_name) { bytes in
                guard let name = bytes.bindMemory(to: CChar.self).baseAddress else { return }
                if name[0] == 46 && (name[1] == 0 || (name[1] == 46 && name[2] == 0)) {
                    return
                }
                var rule: Exclusion?
                if let branches = frame.exclusion?.children, let key = String(validatingUTF8: name) {
                    rule = branches[key]
                    if rule?.omit == true { return }
                }
                var info = stat()
                guard fstatat(parent, name, &info, AT_SYMLINK_NOFOLLOW) == 0 else {
                    usage.skippedCount += 1
                    return
                }
                account(info, name: name, parent: parent, rule: rule)
            }
        }
        progress?(usage.itemCount)
        return usage
    }

    // Normalize lexically: URL standardization may resolve a filesystem link.
    private static func absolutePath(_ path: String) -> String? {
        let expanded = (path as NSString).expandingTildeInPath
        guard expanded.hasPrefix("/") else { return nil }
        var parts: [Substring] = []
        for part in expanded.split(separator: "/") {
            if part == "." { continue }
            if part == ".." {
                if !parts.isEmpty { parts.removeLast() }
            } else {
                parts.append(part)
            }
        }
        return "/" + parts.joined(separator: "/")
    }

    private static func exclusions(for root: String, paths: Set<String>) -> Exclusion? {
        guard !paths.isEmpty else { return nil }
        let base = root.split(separator: "/")
        let tree = Exclusion()
        for path in paths {
            guard let path = absolutePath(path) else { continue }
            let parts = path.split(separator: "/")
            if base.starts(with: parts) {
                tree.omit = true
                return tree
            }
            guard parts.starts(with: base) else { continue }
            var node = tree
            for part in parts.dropFirst(base.count) {
                let key = String(part)
                if let existing = node.children[key] {
                    node = existing
                } else {
                    let child = Exclusion()
                    node.children[key] = child
                    node = child
                }
            }
            node.omit = true
        }
        return tree.children.isEmpty ? nil : tree
    }
}
