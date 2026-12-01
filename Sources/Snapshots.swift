import Darwin
import Foundation

struct SnapshotDirectoryChange: Codable {
    let path: String
    let allocatedDelta: Int64
    let logicalDelta: Int64
    let present: Bool
}

struct SnapshotPathChange: Codable {
    let path: String
    let category: String
    let status: String
    let previousAllocated: Int64?
    let currentAllocated: Int64?
    let previousLogical: Int64?
    let currentLogical: Int64?
    var allocatedDelta: Int64?
    var logicalDelta: Int64?
    var directories: [SnapshotDirectoryChange]?
}

struct SnapshotAppChange: Codable {
    let id: String
    let name: String
    var allocatedDelta: Int64 = 0
    var logicalDelta: Int64 = 0
    var comparedRoots = 0
    var paths: [SnapshotPathChange] = []
}

struct SnapshotComparison: Codable {
    let status: String
    let date: Double
    let previousDate: Double?
    var allocatedDelta: Int64 = 0
    var logicalDelta: Int64 = 0
    var comparedRoots = 0
    var apps: [SnapshotAppChange] = []
}

private enum SnapshotError: Error { case invalidMeasurement, unsupportedFormat }

private struct StoredApp: Codable {
    let id: String
    let name: String
    let custom: Bool
    let paths: [MeasuredPath]

    var missingCustomRoot: String? {
        guard custom, paths.isEmpty, id.hasPrefix("custom:/") else { return nil }
        return String(id.dropFirst("custom:".count))
    }
}

private struct StoredSnapshot: Codable {
    struct Header: Decodable { let version: Int }

    let version: Int
    let date: Double
    let apps: [StoredApp]

    init(_ result: ScanResult) {
        version = 1
        date = result.date
        // Project the report explicitly to keep icons, previous comparisons and
        // the supported-software catalog out of persistent storage.
        apps = result.apps.map { StoredApp(id: $0.id, name: $0.name, custom: $0.custom, paths: $0.paths) }
    }

    func validate() throws {
        guard date.isFinite, date >= 0, Set(apps.map(\.id)).count == apps.count else {
            throw SnapshotError.invalidMeasurement
        }
        var allocated: Int64 = 0
        var logical: Int64 = 0
        for app in apps {
            var seen: Set<String> = []
            for root in app.paths {
                let (nextAllocated, allocatedOverflow) = allocated.addingReportingOverflow(root.allocated)
                let (nextLogical, logicalOverflow) = logical.addingReportingOverflow(root.logical)
                guard root.path.hasPrefix("/"), seen.insert(root.path).inserted,
                      root.allocated >= 0, root.logical >= 0, root.skipped >= 0,
                      !allocatedOverflow, !logicalOverflow else { throw SnapshotError.invalidMeasurement }
                allocated = nextAllocated
                logical = nextLogical
                var children: Set<String> = []
                for child in root.directories ?? [] {
                    guard parent(of: child.path) == root.path, children.insert(child.path).inserted,
                          child.allocated >= 0, child.logical >= 0 else { throw SnapshotError.invalidMeasurement }
                }
            }
        }
    }
}

private func parent(of path: String) -> String? {
    guard path != "/", let slash = path.lastIndex(of: "/") else { return nil }
    return slash == path.startIndex ? "/" : String(path[..<slash])
}

/// Measurement excludes nested roots globally, including roots of other apps.
/// A retained parent can change coverage even when its own path stays the same.
private struct Coverage {
    var children: [String: Set<String>] = [:]
    var firstOwner: [String: String] = [:]

    init(_ snapshot: StoredSnapshot) {
        for app in snapshot.apps {
            for root in app.paths where firstOwner[root.path] == nil {
                firstOwner[root.path] = app.id
            }
        }
        for path in firstOwner.keys {
            var ancestor = parent(of: path)
            while let candidate = ancestor {
                if firstOwner[candidate] != nil {
                    children[candidate, default: []].insert(path)
                    break
                }
                ancestor = parent(of: candidate)
            }
        }
    }
}

private func changedDirectories(_ old: MeasuredPath, _ new: MeasuredPath) -> [SnapshotDirectoryChange]? {
    guard let oldList = old.directories, let newList = new.directories else { return nil }
    let before = Dictionary(uniqueKeysWithValues: oldList.map { ($0.path, $0) })
    let after = Dictionary(uniqueKeysWithValues: newList.map { ($0.path, $0) })
    var changes: [SnapshotDirectoryChange] = []
    for path in Set(before.keys).union(after.keys).sorted() {
        let allocated = (after[path]?.allocated ?? 0) - (before[path]?.allocated ?? 0)
        let logical = (after[path]?.logical ?? 0) - (before[path]?.logical ?? 0)
        if allocated != 0 || logical != 0 {
            changes.append(SnapshotDirectoryChange(path: path, allocatedDelta: allocated,
                                                   logicalDelta: logical, present: after[path] != nil))
        }
    }
    return changes
}

private func compare(_ previous: StoredSnapshot, _ current: StoredSnapshot) -> SnapshotComparison {
    let previousCoverage = Coverage(previous)
    let currentCoverage = Coverage(current)
    let oldApps = Dictionary(uniqueKeysWithValues: previous.apps.map { ($0.id, $0) })
    let newApps = Dictionary(uniqueKeysWithValues: current.apps.map { ($0.id, $0) })
    var report = SnapshotComparison(status: "compared", date: current.date, previousDate: previous.date)

    for id in Set(oldApps.keys).union(newApps.keys).sorted() {
        let oldApp = oldApps[id], newApp = newApps[id]
        let oldPaths = Dictionary(uniqueKeysWithValues: (oldApp?.paths ?? []).map { ($0.path, $0) })
        let newPaths = Dictionary(uniqueKeysWithValues: (newApp?.paths ?? []).map { ($0.path, $0) })
        var paths = Set(oldPaths.keys).union(newPaths.keys)
        let missing = [oldApp?.missingCustomRoot, newApp?.missingCustomRoot].compactMap { $0 }
        paths.formUnion(missing)
        var app = SnapshotAppChange(id: id, name: newApp?.name ?? oldApp?.name ?? id)
        for path in paths.sorted() {
            let old = oldPaths[path], new = newPaths[path]
            let status: String
            if missing.contains(path) || (old?.skipped ?? 0) > 0 || (new?.skipped ?? 0) > 0 {
                status = "unavailable"
            } else if old == nil {
                status = "added"
            } else if new == nil {
                status = "removed"
            } else if old?.category != new?.category ||
                        previousCoverage.children[path] != currentCoverage.children[path] ||
                        previousCoverage.firstOwner[path] != currentCoverage.firstOwner[path] {
                status = "scopeChanged"
            } else {
                status = "changed"
            }
            var change = SnapshotPathChange(path: path, category: new?.category ?? old?.category ?? "data",
                                            status: status, previousAllocated: old?.allocated,
                                            currentAllocated: new?.allocated, previousLogical: old?.logical,
                                            currentLogical: new?.logical)
            if status == "changed", let old, let new {
                let allocated = new.allocated - old.allocated
                let logical = new.logical - old.logical
                app.comparedRoots += 1
                app.allocatedDelta += allocated
                app.logicalDelta += logical
                let children = changedDirectories(old, new)
                if allocated == 0 && logical == 0 && (children?.isEmpty ?? true) { continue }
                change.allocatedDelta = allocated
                change.logicalDelta = logical
                change.directories = children
            }
            app.paths.append(change)
        }
        report.allocatedDelta += app.allocatedDelta
        report.logicalDelta += app.logicalDelta
        report.comparedRoots += app.comparedRoots
        report.apps.append(app)
    }
    return report
}

struct SnapshotStore {
    let directory: URL

    init(directory: URL? = nil) {
        self.directory = directory ?? FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/local.aispace.diskinventory/ScanHistory", isDirectory: true)
    }

    /// Pass completed scans only. A separate lock inode remains stable when the
    /// data file is atomically replaced; process termination releases the lock.
    func record(_ result: ScanResult) throws -> SnapshotComparison {
        let current = StoredSnapshot(result)
        try current.validate()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let lockURL = directory.appendingPathComponent("snapshot.lock")
        let descriptor = open(lockURL.path, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard descriptor >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        defer { close(descriptor) }
        var resultCode: Int32
        repeat { resultCode = flock(descriptor, LOCK_EX) } while resultCode < 0 && errno == EINTR
        guard resultCode == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        defer { flock(descriptor, LOCK_UN) }

        let url = directory.appendingPathComponent("latest.json")
        let previous = try load(url)
        if let previous, previous.date >= current.date {
            return SnapshotComparison(status: "outdated", date: current.date, previousDate: previous.date)
        }
        let comparison = previous.map { compare($0, current) } ??
            SnapshotComparison(status: "baseline", date: current.date, previousDate: nil)
        try JSONEncoder().encode(current).write(to: url, options: .atomic)
        return comparison
    }

    private func load(_ url: URL) throws -> StoredSnapshot? {
        let data: Data
        do { data = try Data(contentsOf: url) }
        catch let error as CocoaError where error.code == .fileReadNoSuchFile { return nil }
        let decoder = JSONDecoder()
        // Recover from malformed or incomplete data as a fresh baseline while
        // leaving future formats untouched if an older binary runs.
        guard let header = try? decoder.decode(StoredSnapshot.Header.self, from: data) else { return nil }
        guard header.version == 1 else { throw SnapshotError.unsupportedFormat }
        guard let snapshot = try? decoder.decode(StoredSnapshot.self, from: data),
              (try? snapshot.validate()) != nil else { return nil }
        return snapshot
    }
}
