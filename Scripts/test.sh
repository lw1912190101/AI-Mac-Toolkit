#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")/.."
app="build/AI 空间与迁移.app"
runtime="$app/Contents/Resources/runtime-$(uname -m)/bin/python3"
if [[ ! -x "$runtime" ]]; then
    echo "Build the application with python3 Scripts/build.py first." >&2
    exit 1
fi

test_dir="$(mktemp -d)"
trap 'rm -rf "$test_dir"' EXIT
xcrun swiftc -D UPDATE_CHECKER_TESTING Sources/Updates.swift Tests/UpdatesTests.swift -o "$test_dir/UpdatesTests"
"$test_dir/UpdatesTests"
xcrun swiftc Sources/{AppCatalog,StorageScanner,Measurement,Snapshots}.swift Tests/SnapshotsTests.swift -o "$test_dir/SnapshotsTests"
"$test_dir/SnapshotsTests"
xcrun swiftc Sources/StorageScanner.swift Tests/DirectoryMeasurementTests.swift -o "$test_dir/DirectoryMeasurementTests"
"$test_dir/DirectoryMeasurementTests"
"$runtime" -I -B -m unittest discover -s Tests/Migration -p 'test_*.py' -v
