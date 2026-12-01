"""Build and verify the universal macOS bundle. Requires Xcode command line tools and Python 3.9+."""
import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
NAME = "AI 空间与迁移"
IDENTIFIER = "local.aispace.diskinventory"
ASSET = "AI-Mac-Toolkit-macOS-universal.zip"
PYTHON = "3.13.18"
RELEASE = "20261124"
RUNTIMES = {
    "arm64": ("aarch64", "296f0903cccda15a5c9d3d8393cd2204718aeffd9b095a00f812d75c7b1c0967"),
    "x86_64": ("x86_64", "bb16e167ec9e38368118ce3e43ba2c7852fea2cdba16e1852555a8997747f78a"),
}
OMIT = {
    "__pycache__", "test", "tests", "site-packages", "ensurepip", "venv", "idlelib",
    "tkinter", "turtledemo", "lib-dynload", "config-3.13-darwin", "pydoc_data",
}
RUNTIME_CHECK = """
import ctypes, fcntl, hashlib, os, pathlib, plistlib, sqlite3, subprocess, sys, tempfile, tomllib, uuid
assert sys.version_info[:3] == (3, 13, 18)
assert pathlib.Path(sys.base_prefix).resolve() == pathlib.Path(sys.executable).resolve().parents[1]
assert sqlite3.connect(':memory:').execute('pragma quick_check').fetchone() == ('ok',)
assert hasattr(ctypes.CDLL(None), 'clonefile')
"""


def run(*args):
    subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True)


def sha256(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def runtime_archive(arch):
    label, digest = RUNTIMES[arch]
    filename = f"cpython-{PYTHON}+{RELEASE}-{label}-apple-darwin-install_only_stripped.tar.gz"
    cache = BUILD / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / filename
    if path.is_file() and sha256(path) == digest:
        return path
    url = ("https://github.com/astral-sh/python-build-standalone/releases/download/"
           + RELEASE + "/" + filename.replace("+", "%2B"))
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        download = Path(temp) / filename
        run("/usr/bin/curl", "--fail", "--location", "--retry", "3", "--connect-timeout", "20",
            "--max-time", "600", "--output", download, url)
        if sha256(download) != digest:
            raise ValueError("Runtime checksum mismatch: " + filename)
        os.replace(download, path)
    return path


def zip_info(name, mode):
    entry = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
    entry.create_system = 3
    entry.external_attr = mode << 16
    if stat.S_ISDIR(mode):
        entry.external_attr |= 0x10
    return entry


def sign(path, identifier):
    run("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", "--identifier", identifier, path)


def bundle_runtime(arch, resources):
    destination = resources / ("runtime-" + arch)
    binary = destination / "bin" / "python3"
    binary.parent.mkdir(parents=True)
    library = destination / "lib"
    (library / "python3.13" / "lib-dynload").mkdir(parents=True)

    # Select regular members from the digest-pinned archive. Tar entry names
    # are never used as filesystem extraction destinations.
    with tarfile.open(runtime_archive(arch), "r|gz") as source, \
         zipfile.ZipFile(library / "python313.zip", "w") as modules:
        for member in source:
            entry = PurePosixPath(member.name)
            if not member.isfile() or entry.is_absolute() or ".." in entry.parts:
                continue
            if member.name == "python/bin/python3.13":
                with binary.open("wb") as output:
                    shutil.copyfileobj(source.extractfile(member), output)
            elif entry.parts[:3] == ("python", "lib", "python3.13") and entry.suffix == ".py":
                relative = entry.relative_to("python/lib/python3.13")
                if OMIT.isdisjoint(relative.parts):
                    modules.writestr(zip_info(str(relative), stat.S_IFREG | 0o644),
                                     source.extractfile(member).read(),
                                     compress_type=zipfile.ZIP_DEFLATED, compresslevel=7)
    binary.chmod(0o755)
    run("/usr/bin/lipo", binary, "-verify_arch", arch)
    sign(binary, IDENTIFIER + ".runtime." + arch)
    run("/usr/bin/codesign", "--verify", "--strict", binary)
    if platform.machine() == arch:
        run(binary, "-IB", "-c", RUNTIME_CHECK)


def bundle_info(version, repository):
    return {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": NAME,
        "CFBundleExecutable": "AIToolkit",
        "CFBundleIconFile": "AppIcon",
        "CFBundleIdentifier": IDENTIFIER,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleLocalizations": ["zh_CN"],
        "CFBundleName": NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "GitHubRepository": repository,
        "LSApplicationCategoryType": "public.app-category.utilities",
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
        "NSDesktopFolderUsageDescription": "读取你选择的工作区，或在桌面保存迁移包。",
        "NSDocumentsFolderUsageDescription": "读取或恢复你选择的 AI 工作区和迁移包。",
        "NSDownloadsFolderUsageDescription": "访问你在下载目录中选择的迁移包或工作区。",
        "NSRemovableVolumesUsageDescription": "在你选择的移动磁盘上读取或保存迁移包。",
        "NSNetworkVolumesUsageDescription": "访问你在访达中选择的网络卷。",
    }


def assemble(stage, version, repository):
    app = stage / (NAME + ".app")
    contents = app / "Contents"
    executables = contents / "MacOS"
    resources = contents / "Resources"
    executables.mkdir(parents=True)
    resources.mkdir()

    def ignore(folder, names):
        return [name for name in names if name.startswith(".") or name == "__pycache__" or name.endswith(".pyc")]

    for folder in ("UI", "Backend"):
        shutil.copytree(ROOT / "Resources" / folder, resources / folder, ignore=ignore)
    shutil.copytree(ROOT / "LICENSES", resources / "LICENSES", ignore=ignore)
    for arch in RUNTIMES:
        bundle_runtime(arch, resources)
    with (contents / "Info.plist").open("wb") as output:
        plistlib.dump(bundle_info(version, repository), output)

    iconset = stage / "AppIcon.iconset"
    run("/usr/bin/xcrun", "swift", "Tools/icon.swift", iconset)
    run("/usr/bin/iconutil", "-c", "icns", "-o", resources / "AppIcon.icns", iconset)
    sources = sorted(path.relative_to(ROOT) for path in (ROOT / "Sources").glob("*.swift"))
    binaries = []
    for arch in RUNTIMES:
        binary = stage / ("AIToolkit-" + arch)
        run("/usr/bin/xcrun", "swiftc", "-O", "-parse-as-library", "-module-name", "AIToolkit",
            "-target", arch + "-apple-macos13.0", *sources, "-o", binary)
        binaries.append(binary)
    executable = executables / "AIToolkit"
    run("/usr/bin/lipo", "-create", *binaries, "-output", executable)
    for arch in RUNTIMES:
        run("/usr/bin/lipo", executable, "-verify_arch", arch)
    sign(app, IDENTIFIER)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    return app


def archive_bundle(app, output):
    # Preserve executable permissions and empty directories. Fixed timestamps
    # keep local archive metadata independent of the build time.
    with zipfile.ZipFile(output, "w") as archive:
        for path in [app] + sorted(app.rglob("*")):
            relative = path.relative_to(app.parent).as_posix()
            if path.is_dir():
                archive.writestr(zip_info(relative + "/", stat.S_IFDIR | 0o755), b"")
            else:
                executable = path.stat().st_mode & 0o111
                mode = stat.S_IFREG | (0o755 if executable else 0o644)
                archive.writestr(zip_info(relative, mode), path.read_bytes(),
                                 compress_type=zipfile.ZIP_DEFLATED, compresslevel=7)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="1.2.0", help="Numeric MAJOR.MINOR.PATCH")
    parser.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY", ""), help="GitHub OWNER/REPO")
    args = parser.parse_args()
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", args.version, re.ASCII):
        parser.error("--version must be MAJOR.MINOR.PATCH")
    if args.repository and not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", args.repository):
        parser.error("--repository must be OWNER/REPO")
    if platform.system() != "Darwin":
        parser.error("macOS is required to build the application")

    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        stage = Path(tmp)
        app = assemble(stage, args.version, args.repository)
        archive = stage / ASSET
        archive_bundle(app, archive)
        extracted = stage / "unpacked"
        run("/usr/bin/ditto", "-x", "-k", archive, extracted)
        run("/usr/bin/codesign", "--verify", "--deep", "--strict", extracted / app.name)
        checksums = stage / "SHA256SUMS.txt"
        checksums.write_text(sha256(archive) + "  " + ASSET + "\n", encoding="utf-8")
        previous = BUILD / app.name
        if previous.exists():
            previous.rename(stage / "previous.app")
        os.replace(app, previous)
        os.replace(archive, BUILD / archive.name)
        os.replace(checksums, BUILD / checksums.name)
    print(BUILD / ASSET)


if __name__ == "__main__":
    main()
