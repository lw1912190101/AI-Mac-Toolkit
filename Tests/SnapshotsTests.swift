import Foundation

private func check(_ condition: @autoclosure () throws -> Bool, _ explanation: String,
                   line: UInt = #line) throws {
    if try !condition() {
        throw NSError(domain: "SnapshotsTests", code: Int(line),
                      userInfo: [NSLocalizedDescriptionKey: "line \(line): \(explanation)"])
    }
}

private func root(_ path: String, _ allocated: Int64, logical: Int64? = nil,
                  category: String = "data", skipped: Int = 0,
                  children: [MeasuredDirectory]? = nil) -> MeasuredPath {
    var value = MeasuredPath(path: path, category: category, allocated: allocated,
                             logical: logical ?? allocated, skipped: skipped)
    value.directories = children
    return value
}

private func app(_ id: String, _ paths: [MeasuredPath]) -> MeasuredApp {
    MeasuredApp(id: id, name: id, custom: id.hasPrefix("custom:"), paths: paths,
                icon: "PRIVACY_TEST_ICON")
}

private func scan(_ date: Double, _ apps: [MeasuredApp]) -> ScanResult {
    ScanResult(date: date, apps: apps, supported: ["PRIVACY_TEST_SUPPORTED"])
}

private func first(_ comparison: SnapshotComparison, _ path: String) -> SnapshotPathChange? {
    comparison.apps.flatMap(\.paths).first { $0.path == path }
}

@main
struct SnapshotsTests {
    static func main() throws {
        if CommandLine.arguments.count == 4, CommandLine.arguments[1] == "--writer" {
            let directory = URL(fileURLWithPath: CommandLine.arguments[2])
            let date = Double(CommandLine.arguments[3])!
            let value = try SnapshotStore(directory: directory).record(scan(date, [app("a", [root("/a", Int64(date))])]))
            print(value.status, Int(value.date), Int(value.previousDate ?? 0))
            return
        }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        try basicAndChildren(directory.appendingPathComponent("basic"))
        try coverage(directory.appendingPathComponent("coverage"))
        try unreadableAndCustom(directory.appendingPathComponent("missing"))
        try storageRecoveries(directory.appendingPathComponent("store"))
        try competingProcesses(directory.appendingPathComponent("processes"))
        print("Disk snapshot tests passed (persistence, size and directory changes, scope, missing data, concurrent processes).")
    }

    private static func basicAndChildren(_ directory: URL) throws {
        let store = SnapshotStore(directory: directory)
        let olderChildren = [
            MeasuredDirectory(path: "/tool/cache/one", allocated: 40, logical: 45),
            MeasuredDirectory(path: "/tool/cache/gone", allocated: 10, logical: 15),
        ]
        let newerChildren = [
            MeasuredDirectory(path: "/tool/cache/one", allocated: 30, logical: 55),
            MeasuredDirectory(path: "/tool/cache/new", allocated: 20, logical: 5),
        ]
        let old = scan(10, [app("tool", [root("/tool/cache", 100, logical: 120, children: olderChildren),
                                        root("/tool/logs", 10, logical: 20), root("/same", 0)])])
        let baseline = try store.record(old)
        try check(baseline.status == "baseline" && baseline.previousDate == nil, "first scan is a baseline")
        let text = try String(contentsOf: directory.appendingPathComponent("latest.json"), encoding: .utf8)
        try check(!text.contains("PRIVACY_TEST") && !text.contains("\"icon\""), "stored snapshot contains display-only metadata")
        try check(text.contains("/tool/cache/one") || text.contains("one"), "eligible directories are persisted")

        let new = scan(20, [app("tool", [root("/tool/cache", 100, logical: 120, children: newerChildren),
                                        root("/tool/logs", 9, logical: 23), root("/same", 0)])])
        let delta = try SnapshotStore(directory: directory).record(new)
        try check(delta.status == "compared" && delta.previousDate == 10 && delta.comparedRoots == 3, "restart comparison")
        try check(delta.allocatedDelta == -1 && delta.logicalDelta == 3 && delta.apps[0].paths.count == 2, "distinct metrics, unchanged roots omitted")
        let breakdown = first(delta, "/tool/cache")
        try check(breakdown?.allocatedDelta == 0 && breakdown?.logicalDelta == 0, "children can change while the root stays constant")
        let children = breakdown?.directories ?? []
        try check(children.count == 3, "changed, added and removed children retained")
        try check(children.first { $0.path.hasSuffix("/gone") }?.present == false, "missing directory is not revealable")
        try check(children.first { $0.path.hasSuffix("/gone") }?.allocatedDelta == -10, "removed nested directory size")
        try check(children.first { $0.path.hasSuffix("/new") }?.logicalDelta == 5, "added nested directory size")
        let next = scan(30, [app("tool", [root("/tool/cache", 99, logical: 115),
                                         root("/tool/logs", 9, logical: 23), root("/same", 0)])])
        let missingBreakdown = try store.record(next)
        try check(first(missingBreakdown, "/tool/cache")?.allocatedDelta == -1, "root delta survives absent child metadata")
        try check(first(missingBreakdown, "/tool/cache")?.directories == nil, "absent breakdown is not mass removal")
        try check(try JSONDecoder().decode(SnapshotComparison.self, from: JSONEncoder().encode(delta)).date == 20, "bridge payload is Codable")
    }

    private static func coverage(_ directory: URL) throws {
        let store = SnapshotStore(directory: directory)
        _ = try store.record(scan(1, [
            app("alpha", [root("/a", 5), root("/a/b", 95), root("/original", 20), root("/gone", 9)]),
            app("beta", [root("/dup", 100)]), app("gamma", [root("/dup", 0)])
        ]))
        let next = try store.record(scan(2, [
            app("alpha", [root("/a", 7), root("/a/b", 5), root("/original", 25, category: "cache")]),
            app("new", [root("/a/b/cache", 90), root("/else", 50)]), app("gamma", [root("/dup", 100)])
        ]))
        try check(next.allocatedDelta == 2 && next.comparedRoots == 1, "scope changes never contribute bytes")
        try check(first(next, "/a")?.allocatedDelta == 2, "already excluded subtree keeps outer ancestor comparable")
        try check(first(next, "/a/b")?.status == "scopeChanged", "new nested root changes nearest retained parent's coverage across apps")
        try check(first(next, "/original")?.status == "scopeChanged", "reclassification is a scope change")
        try check(first(next, "/gone")?.status == "removed" && first(next, "/gone")?.allocatedDelta == nil, "removed root is scope only")
        try check(first(next, "/else")?.status == "added" && first(next, "/else")?.currentAllocated == 50, "new root points to current observed size")
        try check(next.apps.first { $0.id == "gamma" }?.paths.first?.status == "scopeChanged", "shared root changing owner is incomparable")
        let removedNested = try store.record(scan(3, [app("alpha", [root("/a", 7), root("/a/b", 99)])]))
        try check(first(removedNested, "/a/b")?.status == "scopeChanged" && removedNested.allocatedDelta == 0, "removing an exclusion does not invent growth")
    }

    private static func unreadableAndCustom(_ directory: URL) throws {
        let store = SnapshotStore(directory: directory)
        let id = "custom:/Volumes/Test"
        let path = "/Volumes/Test"
        _ = try store.record(scan(1, [app("tool", [root("/a", 100)]), app(id, [root(path, 999)])]))
        let partial = try store.record(scan(2, [app("tool", [root("/a", 3, skipped: 1)]), app(id, [])]))
        try check(partial.comparedRoots == 0 && partial.allocatedDelta == 0, "unreadable or detached data cannot imply a decrease")
        try check(first(partial, path)?.status == "unavailable" && first(partial, path)?.currentAllocated == nil, "custom directory went offline")
        try check(first(partial, "/a")?.status == "unavailable", "incomplete scan root")
        let restored = try store.record(scan(3, [app("tool", [root("/a", 120)]), app(id, [root(path, 1000)])]))
        try check(restored.comparedRoots == 0 && restored.logicalDelta == 0, "permission and volume recovery cannot imply growth")
        let removed = try store.record(scan(4, [app("tool", [root("/a", 125)])]))
        try check(removed.allocatedDelta == 5 && first(removed, path)?.status == "removed", "removing a custom root only changes coverage")
    }

    private static func storageRecoveries(_ directory: URL) throws {
        let store = SnapshotStore(directory: directory)
        _ = try store.record(scan(10, [app("a", [root("/a", 100)])]))
        let old = try store.record(scan(9, []))
        try check(old.status == "outdated" && old.previousDate == 10, "late scan cannot overwrite the newer scan")
        var refused = false
        do { _ = try store.record(scan(11, [app("duplicate", [root("/x", 5), root("/x", 6)])])) } catch { refused = true }
        try check(refused, "invalid input must preserve previous baseline")
        let after = try store.record(scan(12, [app("a", [root("/a", 101)])]))
        try check(after.previousDate == 10 && after.allocatedDelta == 1, "baseline survived stale and invalid input")
        let file = directory.appendingPathComponent("latest.json")
        try Data("{".utf8).write(to: file, options: .atomic)
        try check(try store.record(scan(13, [])).status == "baseline", "corrupt file recovers")
        let future = Data("{\"version\":99}".utf8)
        try future.write(to: file, options: .atomic)
        refused = false
        do { _ = try store.record(scan(14, [])) } catch { refused = true }
        try check(refused && (try Data(contentsOf: file)) == future, "future format cannot be overwritten")
    }

    private static func competingProcesses(_ directory: URL) throws {
        let executable = URL(fileURLWithPath: CommandLine.arguments[0]).standardizedFileURL
        var writers: [(Process, Pipe)] = []
        for date in [3, 1, 7, 8, 2, 12, 5, 9, 6, 11, 4, 10] {
            let process = Process()
            let output = Pipe()
            process.executableURL = executable
            process.arguments = ["--writer", directory.path, String(date)]
            process.standardOutput = output
            try process.run()
            writers.append((process, output))
        }
        var accepted: [(date: Int, previous: Int)] = []
        for (process, output) in writers {
            process.waitUntilExit()
            try check(process.terminationStatus == 0, "concurrent writer failed")
            let bytes = output.fileHandleForReading.readDataToEndOfFile()
            let fields = String(decoding: bytes, as: UTF8.self).split(whereSeparator: \.isWhitespace)
            try check(fields.count == 3, "subprocess response")
            if fields[0] != "outdated" { accepted.append((Int(fields[1])!, Int(fields[2])!)) }
        }
        accepted.sort { $0.date < $1.date }
        var end = 0
        for operation in accepted {
            try check(operation.previous == end, "concurrent accepted writers must form one history chain")
            end = operation.date
        }
        let last = try SnapshotStore(directory: directory).record(scan(13, [app("a", [root("/a", 13)])]))
        try check(end == 12 && last.previousDate == 12 && last.allocatedDelta == 1, "concurrent restarts preserve latest timestamp and bytes")
    }
}
