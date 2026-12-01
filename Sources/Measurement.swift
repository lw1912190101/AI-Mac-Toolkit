import Foundation

struct MeasuredPath: Codable {
    let path: String
    let category: String
    let allocated: Int64
    let logical: Int64
    let skipped: Int
    var directories: [MeasuredDirectory]? = nil
}

struct MeasuredApp: Codable {
    let id: String
    let name: String
    let custom: Bool
    let paths: [MeasuredPath]
    var icon: String?
}

struct CustomEntry: Codable {
    let url: URL
    let name: String
    var id: String { "custom:" + url.path }
}

struct ScanResult: Codable {
    let date: Double
    var apps: [MeasuredApp]
    let supported: [String]
    var snapshot: SnapshotComparison? = nil
    var snapshotError: Bool? = nil
}

final class ScanToken: @unchecked Sendable {
    private let lock = NSLock()
    private enum State { case running, cancelled, completed }
    private var state = State.running

    var cancelled: Bool {
        lock.lock()
        defer { lock.unlock() }
        return state == .cancelled
    }

    @discardableResult
    func cancel() -> Bool {
        transition(to: .cancelled)
    }

    func finish() -> Bool {
        transition(to: .completed)
    }

    private func transition(to newState: State) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard state == .running else { return false }
        state = newState
        return true
    }
}

enum Measurement {
    typealias Root = (url: URL, category: String)
    struct Product {
        let id: String
        let name: String
        let isCustom: Bool
        let roots: [Root]
    }

    static func run(custom: [CustomEntry], token: ScanToken,
                    progress: (String, Int, Int) -> Void) -> ScanResult? {
        let catalog = AppCatalog.discover()
        var products = catalog.map { app in
            Product(id: app.id, name: app.name, isCustom: false,
                    roots: app.paths.map { ($0.url, $0.category.rawValue) })
        }
        var claimed = Set(products.flatMap { $0.roots.map { $0.url.standardizedFileURL.path } })
        for entry in custom {
            let root = entry.url.standardizedFileURL
            guard claimed.insert(root.path).inserted else { continue }
            let kind: StorageCategory = root.pathExtension.lowercased() == "app" ? .application : .data
            products.append(Product(id: entry.id, name: entry.name, isCustom: true, roots: [(root, kind.rawValue)]))
        }

        let roots = products.flatMap { $0.roots.map { $0.url.standardizedFileURL.path } }
        let scanner = StorageScanner()
        let rootCount = roots.count
        var finished = 0
        var results: [MeasuredApp] = []
        for product in products where !product.roots.isEmpty {
            var paths: [MeasuredPath] = []
            for root in product.roots {
                if token.cancelled { return nil }
                let path = root.url.standardizedFileURL.path
                let prefix = path == "/" ? "/" : path + "/"
                let nested = Set(roots.filter { $0 != path && $0.hasPrefix(prefix) })
                progress(product.name, finished, rootCount)
                let usage = scanner.measure(path: path, excluding: nested, trackDirectories: root.category != StorageCategory.application.rawValue,
                                            isCancelled: { token.cancelled })
                if token.cancelled || usage.cancelled { return nil }
                if usage.exists || usage.skippedCount > 0 {
                    paths.append(MeasuredPath(path: path, category: root.category,
                                              allocated: usage.allocatedBytes, logical: usage.logicalBytes,
                                              skipped: usage.skippedCount, directories: usage.directories))
                }
                finished += 1
            }
            if !paths.isEmpty || product.isCustom {
                results.append(MeasuredApp(id: product.id, name: product.name, custom: product.isCustom, paths: paths))
            }
        }
        if token.cancelled { return nil }
        return ScanResult(date: Date().timeIntervalSince1970 * 1000, apps: results, supported: catalog.map { $0.name })
    }
}
