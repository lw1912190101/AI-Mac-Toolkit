import Foundation

@main
enum DirectoryMeasurementTests {
    static func main() throws {
        let fm = FileManager.default
        let sandbox = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at: sandbox, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: sandbox) }

        let root = sandbox.appendingPathComponent("profile")
        let first = root.appendingPathComponent("sessions")
        let second = root.appendingPathComponent("models")
        let excluded = first.appendingPathComponent("cache")
        for directory in [excluded, second] {
            try fm.createDirectory(at: directory, withIntermediateDirectories: true)
        }
        let firstFile = first.appendingPathComponent("entry.bin")
        try Data(repeating: 1, count: 8192).write(to: firstFile)
        try fm.linkItem(at: firstFile, to: first.appendingPathComponent("linked.bin"))
        try Data(repeating: 5, count: 32768).write(to: excluded.appendingPathComponent("ignored"))
        try Data(repeating: 3, count: 4096).write(to: second.appendingPathComponent("model"))
        try Data(repeating: 2, count: 16384).write(to: root.appendingPathComponent("direct-file"))
        try fm.createSymbolicLink(at: root.appendingPathComponent("model-link"), withDestinationURL: second)

        let roots = Set([excluded.path])
        let scan = StorageScanner().measure(path: root.path, excluding: roots, trackDirectories: true)
        let flat = StorageScanner().measure(path: root.path, excluding: roots)
        precondition(scan.allocatedBytes == flat.allocatedBytes && scan.logicalBytes == flat.logicalBytes)
        let children = scan.directories ?? []
        precondition(Set(children.map(\.path)) == Set([first.path, second.path]))
        for child in children {
            let independent = StorageScanner().measure(path: child.path, excluding: roots)
            precondition(child.allocated == independent.allocatedBytes && child.logical == independent.logicalBytes)
        }
        precondition(StorageScanner().measure(path: firstFile.path, trackDirectories: true).directories == nil)
        let empty = sandbox.appendingPathComponent("many")
        try fm.createDirectory(at: empty, withIntermediateDirectories: true)
        precondition(StorageScanner().measure(path: empty.path, trackDirectories: true).directories?.isEmpty == true)
        for index in 0...1024 {
            try fm.createDirectory(at: empty.appendingPathComponent(String(index)), withIntermediateDirectories: false)
        }
        let many = StorageScanner().measure(path: empty.path, trackDirectories: true)
        precondition(many.itemCount == 1026 && many.directories == nil)
        print("Immediate directory measurements passed")
    }
}
