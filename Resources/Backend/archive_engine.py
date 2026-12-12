"""Local, versioned, macOS migration archives. The manifest covers file bodies,
POSIX modes, the complete name tree, and symlink text. ditto copies Mac metadata.
No paths from an archive manifest are used as restore destinations.
"""

import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile


class ArchiveError(RuntimeError):
    """A backup or verification did not complete."""


FORMAT = "mac-chat-migration"
VERSION = 1
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_BLOCK = 2 * 1024 * 1024
_MANIFEST_LIMIT = 512 * 1024 * 1024


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _unchanged(before, after, display):
    if _signature(before) != _signature(after):
        raise ArchiveError(f"读取期间数据发生变化，请退出应用后重试：{display!r}")


def _filehash(fd):
    digest = hashlib.sha256()
    while True:
        block = os.read(fd, _BLOCK)
        if not block:
            return digest.hexdigest()
        digest.update(block)


def _scan_at(parent_fd, name, relative, entries, skipped_sockets, copied_dir_modes, metadata_only):
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    mode = info.st_mode
    if stat.S_ISSOCK(mode) and skipped_sockets is not None:
        skipped_sockets.append(relative)
        return
    entry = {"path": relative, "mode": stat.S_IMODE(mode)}
    entries.append(entry)
    if metadata_only and stat.S_ISREG(mode):
        entry.update(type="file", size=info.st_size)
        return
    if stat.S_ISLNK(mode):
        entry.update(type="link", target=os.readlink(name, dir_fd=parent_fd))
    elif stat.S_ISREG(mode) or stat.S_ISDIR(mode):
        flags = _READ | (os.O_DIRECTORY if stat.S_ISDIR(mode) else 0)
        fd = os.open(name, flags, dir_fd=parent_fd)
        try:
            _unchanged(info, os.fstat(fd), relative)
            if stat.S_ISDIR(mode):
                entry["type"] = "dir"
                desired = copied_dir_modes.get(relative)
                if desired is not None and entry["mode"] == desired & ~stat.S_ISGID:
                    os.fchmod(fd, desired)
                    info = os.fstat(fd)
                    entry["mode"] = stat.S_IMODE(info.st_mode)
                for child in sorted(os.listdir(fd)):
                    child_path = child if relative == "." else relative + "/" + child
                    _scan_at(fd, child, child_path, entries, skipped_sockets, copied_dir_modes, metadata_only)
            else:
                entry.update(type="file", size=info.st_size, sha256=_filehash(fd))
            _unchanged(info, os.fstat(fd), relative)
        finally:
            os.close(fd)
    else:
        raise ArchiveError(f"目录包含套接字、管道或设备文件，无法完整迁移：{relative!r}")
    _unchanged(info, os.stat(name, dir_fd=parent_fd, follow_symlinks=False), relative)


def _real_root(path):
    path = Path(path).absolute()
    mode = path.lstat().st_mode
    if path.parent == path or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise ArchiveError(f"备份项目必须是普通文件或真实目录：{path}")
    return path


def scan_tree(path, skipped_sockets=None, *, copied_dir_modes=None, metadata_only=False):
    """Inventory a real file or directory without following links inside the tree."""
    path = _real_root(path)
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    entries = []
    try:
        _scan_at(parent, path.name, ".", entries, skipped_sockets, copied_dir_modes or {}, metadata_only)
    finally:
        os.close(parent)
    if entries[0]["type"] not in ("file", "dir"):
        raise ArchiveError(f"项目在读取期间被替换：{path}")
    return entries


def verify_tree(path, expected_entries):
    """Require an exact inventory match and name an affected path on failure."""
    _compare_tree(path, scan_tree(path), expected_entries)


def verify_staged_copy(path, expected_entries, *, metadata_only=False):
    """Restore directory setgid stripped by ditto, only on the newly copied tree."""
    modes = {item["path"]: item["mode"] for item in expected_entries
             if item["type"] == "dir" and item["mode"] & stat.S_ISGID}
    actual = scan_tree(path, copied_dir_modes=modes, metadata_only=metadata_only)
    _compare_tree(path, actual, expected_entries, metadata_only=metadata_only)


def _compare_tree(path, actual, expected_entries, *, metadata_only=False):
    if actual == expected_entries:
        return
    if not isinstance(expected_entries, list):
        raise ArchiveError("文件清单格式无效。")
    for current, expected in zip(actual, expected_entries):
        if metadata_only and isinstance(expected, dict) and expected.get("type") == "file":
            expected = expected.copy()
            expected.pop("sha256", None)
        if current != expected:
            suspect = expected.get("path") if isinstance(expected, dict) else None
            if suspect == current["path"]:
                if expected.get("type") != current["type"]:
                    difference = "条目类型不同"
                elif type(expected.get("mode")) is int and expected["mode"] != current["mode"]:
                    difference = f"权限应为 {expected['mode']:04o}，实际为 {current['mode']:04o}"
                elif current["type"] == "file":
                    difference = "文件大小或属性不同" if metadata_only else "文件大小或 SHA-256 不一致"
                else:
                    difference = "链接目标或清单属性不一致"
                raise ArchiveError(f"文件校验失败：{Path(path).name} 下的 {suspect[:500]!r}（{difference}）。")
            raise ArchiveError(f"文件校验失败：{Path(path).name} 下的 {str(suspect)[:500]!r}"
                               f"（实际位置 {current['path']!r}）。")
    if len(actual) != len(expected_entries):
        raise ArchiveError(f"{Path(path).name} 的文件清单数量不符："
                           f"应有 {len(expected_entries)} 项，实际 {len(actual)} 项。")


def _related_paths(first, second):
    return first == second or first in second.parents or second in first.parents


def copy_tree(source, new_destination, skipped_sockets=()):
    """Use ditto only with a real source and a new path in a private staging area."""
    source = _real_root(source).resolve(strict=True)
    destination = Path(new_destination).absolute()
    if os.path.lexists(destination):
        raise ArchiveError(f"复制目标已经存在：{destination}")
    if _related_paths(source, destination.resolve()):
        raise ArchiveError("复制的来源和目标位置重叠。")
    result = subprocess.run(
        ["/usr/bin/ditto", "--rsrc", "--extattr", "--acl", "--qtn",
         str(source), str(destination)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
    if result.returncode == 1 and skipped_sockets:
        # ditto reports ENOTSUP on each AF_UNIX endpoint it cannot copy.
        # Tolerate only diagnostics naming endpoints observed by lstat. The
        # verification passes still require every nonsocket and audit the list.
        errors = {os.fsencode(f"ditto: {source}/{prefix}{name}: "
                              f"{os.strerror(errno.EOPNOTSUPP)}\n")
                  for name in skipped_sockets for prefix in ("", "./")}
        reported = result.stderr.splitlines(keepends=True)
        if reported and all(line in errors for line in reported):
            return
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()[-1500:]
        raise ArchiveError(f"macOS 复制失败（{result.returncode}）：{detail}")


def _check_ids(roots):
    if not isinstance(roots, dict) or not roots:
        raise ArchiveError("归档不含可迁移项目。")
    if any(not isinstance(key, str) or not _ID.fullmatch(key) for key in roots):
        raise ArchiveError("归档项目标识无效。")
    if len({key.lower() for key in roots}) != len(roots):
        raise ArchiveError("归档含有大小写冲突的项目标识。")


def _read_small_file(path, limit):
    fd = os.open(path, _READ)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ArchiveError(f"归档控制文件不符合格式：{path.name}")
        result = stream.read(limit + 1)
        if len(result) > limit:
            raise ArchiveError(f"归档控制文件过大：{path.name}")
        _unchanged(info, os.fstat(fd), path.name)
        return result


def _dict_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ArchiveError("归档清单中有重复字段。")
        result[key] = value
    return result


def _check_directory(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ArchiveError(f"归档目录缺失或被替换：{path.name}")


def read_manifest(archive):
    """Read the sealed inventory without reading file bodies in the payload."""
    archive = Path(archive).absolute()
    try:
        _check_directory(archive)
        manifest_bytes = _read_small_file(archive / "manifest.json", _MANIFEST_LIMIT)
        seal = _read_small_file(archive / "complete.sha256", 65)
        if seal != hashlib.sha256(manifest_bytes).hexdigest().encode("ascii") + b"\n":
            raise ArchiveError("完整性标记与清单不吻合，归档可能尚未传完或已经损坏。")
        manifest = json.loads(manifest_bytes, object_pairs_hook=_dict_no_duplicates)
        if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT or
                type(manifest.get("version")) is not int or manifest["version"] != VERSION or
                not isinstance(manifest.get("metadata"), dict)):
            raise ArchiveError("无法识别该归档格式或版本。")
        roots = manifest.get("roots")
        _check_ids(roots)
        payload = archive / "payload"
        _check_directory(payload)
        # Finder may add its private display settings to a wrapper it opens.
        contents = {entry.name for entry in payload.iterdir()} - {".DS_Store"}
        if contents != set(roots):
            raise ArchiveError("归档中的项目与清单不符，请确认传输完整。")
        for key, entries in roots.items():
            _real_root(payload / key)
            if not isinstance(entries, list) or not entries or any(
                    not isinstance(entry, dict) or entry.get("type") not in ("file", "link", "dir")
                    or not isinstance(entry.get("path"), str) or type(entry.get("mode")) is not int
                    or (entry["type"] == "file" and
                        (type(entry.get("size")) is not int or entry["size"] < 0))
                    for entry in entries):
                raise ArchiveError(f"归档文件清单格式无效：{key}")
        return manifest
    except (OSError, ValueError, RecursionError) as error:
        raise ArchiveError(f"无法校验归档：{error}") from error


def verify_archive(archive, log=print):
    manifest = read_manifest(archive)
    try:
        for key, entries in manifest["roots"].items():
            log(f"校验归档：{key}")
            verify_tree(Path(archive) / "payload" / key, entries)
        return manifest
    except (OSError, ValueError, RecursionError) as error:
        raise ArchiveError(f"无法校验归档：{error}") from error


def _write_fsynced(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _publish(source, destination):
    # macOS RENAME_EXCL makes the non-overwrite promise atomic, including
    # when a second migration process selects the same empty destination.
    rename_excl = ctypes.CDLL(None, use_errno=True).renamex_np
    rename_excl.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename_excl.restype = ctypes.c_int
    if rename_excl(os.fsencode(source), os.fsencode(destination), 0x4):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(destination))


def create_archive(destination, roots, metadata, log=print, before_seal=None, skip_sockets=False):
    """Publish to the exact new bundle path only after source and payload match."""
    destination = Path(destination).absolute()
    if os.path.lexists(destination):
        raise ArchiveError(f"指定的归档已经存在：{destination}")
    _check_ids(roots)
    if not isinstance(metadata, dict):
        raise ArchiveError("归档元数据格式无效。")
    source_paths = {}
    for key, source in roots.items():
        source = _real_root(source).resolve(strict=True)
        if _related_paths(source, destination.resolve()):
            raise ArchiveError(f"请选择备份项目目录以外的位置保存归档：{key}")
        source_paths[key] = source
    stage = Path(tempfile.mkdtemp(prefix=".migration-incomplete-", dir=destination.parent))
    try:
        payload = stage / "payload"
        payload.mkdir(mode=0o700)
        manifest = {"format": FORMAT, "version": VERSION, "metadata": dict(metadata), "roots": {}}
        skipped = {}
        for key, source in source_paths.items():
            log(f"核对源数据：{key}")
            sockets = [] if skip_sockets else None
            manifest["roots"][key] = scan_tree(source, sockets)
            if sockets:
                skipped[key] = sockets
                log(f"{key} 有 {len(sockets)} 个不可迁移的 Unix 套接字，路径已记入清单。")
        for key, source in source_paths.items():
            log(f"复制并校验：{key}")
            if key in skipped:
                copy_tree(source, payload / key, skipped[key])
            else:
                copy_tree(source, payload / key)
            verify_staged_copy(payload / key, manifest["roots"][key])
        # A writer may have modified an earlier project while a later one
        # was copied. Re-read all source hashes before publishing the bundle.
        for key, source in source_paths.items():
            log(f"复核源数据：{key}")
            sockets = [] if skip_sockets else None
            actual = scan_tree(source, sockets)
            _compare_tree(source, actual, manifest["roots"][key])
            if skip_sockets and sockets != skipped.get(key, []):
                raise ArchiveError(f"{key} 的运行时套接字发生变化，请退出应用后重试。")
        if skip_sockets:
            manifest["metadata"]["skipped_sockets"] = skipped
        if before_seal is not None:
            before_seal({key: payload / key for key in source_paths}, manifest["metadata"])
        manifest_bytes = json.dumps(manifest, ensure_ascii=True, allow_nan=False,
                                    separators=(",", ":")).encode("utf-8")
        if len(manifest_bytes) > _MANIFEST_LIMIT:
            raise ArchiveError("归档文件清单超出本版本支持的大小。")
        _write_fsynced(stage / "manifest.json", manifest_bytes)
        seal = hashlib.sha256(manifest_bytes).hexdigest().encode("ascii") + b"\n"
        _write_fsynced(stage / "complete.sha256", seal)
        _publish(stage, destination)
        return destination
    finally:
        if stage.exists():
            shutil.rmtree(stage)
