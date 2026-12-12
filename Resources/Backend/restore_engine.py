"""Stage and verify local Mac migration roots, then switch them using journalled renames."""

import contextlib
import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
import unicodedata
import uuid

from archive_engine import copy_tree, verify_archive, verify_staged_copy, verify_tree
from acceptance import CHECK_KEYS, CHECK_VALUES


class RestoreError(RuntimeError):
    pass


_TX = re.compile(r"[0-9]{19,20}-[0-9a-f]{12}\Z")
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}\Z")
_ACTIVE = {"staging", "committing", "rolling_back", "undoing"}
_STATES = _ACTIVE | {"committed", "undone", "aborted"}


def _absolute(raw):
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise RestoreError(f"需要明确的绝对路径：{path}")
    return path


def _key(path):
    return tuple(unicodedata.normalize("NFD", part).casefold() for part in path.parts)


def _overlap(a, b):
    a, b = _key(a), _key(b)
    return a[:len(b)] == b or b[:len(a)] == a


def _plain_parents(path):
    for parent in reversed(path.parents):
        if parent.is_symlink():
            raise RestoreError(f"目录路径含符号链接，请先核实真实位置：{parent}")
        if parent.exists() and not parent.is_dir():
            raise RestoreError(f"路径的上级不是目录：{parent}")


def _state_path(state_dir):
    path = _absolute(state_dir)
    _plain_parents(path)
    if path.is_symlink() or (path.exists() and
            (not path.is_dir() or path.stat().st_uid != os.geteuid()
             or path.stat().st_mode & 0o022)):
        raise RestoreError(f"事务目录必须是当前用户拥有且不允许其他用户写入的真实目录：{path}")
    return path


def _target_paths(ids, targets, state_dir, archive=None):
    result = {}
    reserved = [state_dir]
    if archive is not None:
        reserved.append(archive)
        if _overlap(archive, state_dir):
            raise RestoreError("迁移包与恢复事务目录互相包含。")
    for name in ids:
        if not isinstance(name, str) or not _ID.fullmatch(name) or name not in targets:
            raise RestoreError(f"本机没有为这个迁移项目指定可信的目标位置：{name!r}")
        target = _absolute(targets[name])
        _plain_parents(target)
        if any(_overlap(target, other) for other in reserved):
            raise RestoreError(f"恢复路径互相包含或重复：{target}")
        reserved.append(target)
        result[name] = target
    if not result:
        raise RestoreError("迁移包没有可恢复的项目。")
    return result


def _sync_dir(path):
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _move(source, dest):
    # os.rename can silently replace an existing file. These flags enforce
    # no-overwrite inside the filesystem operation, including against a race.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        function = libc.renamex_np
        function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = function(os.fsencode(source), os.fsencode(dest), 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        function = libc.renameat2
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                             ctypes.c_char_p, ctypes.c_uint]
        result = function(-100, os.fsencode(source), -100, os.fsencode(dest), 1)
    else:
        raise RestoreError("当前系统不支持排他性重命名。")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(source), None, str(dest))
    _sync_dir(source.parent)
    if source.parent != dest.parent:
        _sync_dir(dest.parent)


def _identity(path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    return [entry.st_dev, entry.st_ino, stat.S_IFMT(entry.st_mode)]


def _dir_identity(path):
    identity = _identity(path)
    if not identity or identity[2] != stat.S_IFDIR:
        raise RestoreError(f"恢复暂存目录不存在或已被替换：{path}")
    return identity


def _journal_path(state, tid):
    if not isinstance(tid, str) or not _TX.fullmatch(tid):
        raise RestoreError("事务编号无效。")
    return state / (tid + ".json")


def _save(state, journal):
    location = _journal_path(state, journal["id"])
    fd, tmp = tempfile.mkstemp(prefix=".journal-", dir=str(state))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(journal, stream, ensure_ascii=True, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, location)
        _sync_dir(state)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def _load(state, tid):
    path = _journal_path(state, tid)
    if path.is_symlink() or not path.is_file():
        raise RestoreError(f"找不到可信的恢复事务记录：{path}")
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    if (not isinstance(data, dict) or data.get("version") != 1 or data.get("id") != tid
            or data.get("status") not in _STATES or not isinstance(data.get("entries"), dict)
            or not data["entries"]):
        raise RestoreError(f"恢复事务记录不完整：{path}")
    return data


def _journals(state):
    if not state.exists():
        return []
    return [_load(state, path.stem) for path in sorted(state.glob("*.json"))
            if _TX.fullmatch(path.stem)]


@contextlib.contextmanager
def _lock(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    _state_path(state)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    fd = os.open(str(state / ".restore.lock"), flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RestoreError("另一项恢复或撤销操作正在进行。") from exc
        yield
    finally:
        os.close(fd)


def _holding(tid, target, name):
    return target.parent / (".macmigration-" + tid + "-" + name)


def _parts(journal, name, targets):
    entry = journal["entries"][name]
    target = targets[name]
    if entry.get("target") != str(target):
        raise RestoreError(f"这个事务使用了不同的目标位置：{entry.get('target')}")
    _plain_parents(target)
    holding = _holding(journal["id"], target, name)
    identity = entry.get("holding_identity")
    if identity is not None and _dir_identity(holding) != identity:
        raise RestoreError(f"暂存目录身份已改变：{holding}")
    return entry, target, holding


def _check_space(paths, manifest):
    by_device = {}
    total = 0
    for name, dest in paths.items():
        parent = dest.parent
        while not parent.exists():
            parent = parent.parent
        stats = parent.stat()
        size = sum(item.get("size", 0) for item in manifest["roots"][name]
                   if item.get("type") == "file")
        # Allow one small allocation per entry in addition to file bytes.
        size += 4096 * len(manifest["roots"][name])
        total += size
        bucket = by_device.setdefault(stats.st_dev, [parent, 0])
        bucket[1] += size
    for parent, required in by_device.values():
        free = shutil.disk_usage(str(parent)).free
        if free < required:
            raise RestoreError(f"{parent} 可用空间不足：预计需要 {required:,} 字节，可用 {free:,} 字节。")
    return total


def _prepare(archive, targets, state, log, verified_manifest=None):
    archive = Path(archive).resolve(strict=True)
    manifest = verified_manifest if verified_manifest is not None else verify_archive(archive, log=log)
    paths = _target_paths(manifest["roots"], targets, state, archive)
    required = _check_space(paths, manifest)
    conflicts = {name: str(path) for name, path in paths.items() if _identity(path) is not None}
    return manifest, paths, {
        "roots": {name: str(path) for name, path in paths.items()},
        "conflicts": conflicts, "required_bytes": required,
    }


def preview_restore(archive, targets, state_dir, log=print, *, verified_manifest=None):
    """Verify archive and disk capacity. Every existing root counts as a conflict."""
    state = _state_path(state_dir)
    return _prepare(archive, targets, state, log, verified_manifest)[2]


def _summarize(journal):
    tid = journal["id"]
    backups, preserved = {}, {}
    for name, entry in journal["entries"].items():
        if not _ID.fullmatch(name):
            raise RestoreError("恢复事务项目编号无效。")
        target = _absolute(entry["target"])
        hold = _holding(tid, target, name)
        if entry.get("original") is not None and journal["status"] == "committed":
            backups[name] = str(hold / "original")
        if entry.get("preserved"):
            preserved[name] = str(hold / "after-restore")
    return {"transaction_id": tid, "status": journal["status"],
            "created": journal["created"], "backup_paths": backups,
            "preserved_paths": preserved, "acceptance": journal.get("acceptance"),
            "targets": {name: entry["target"] for name, entry in journal["entries"].items()}}


def _listed(state):
    records = []
    newer_targets = set()
    for journal in reversed(_journals(state)):
        record = _summarize(journal)
        roots = {_absolute(value) for value in record["targets"].values()}
        record["superseded"] = any(_overlap(a, b) for a in roots for b in newer_targets)
        if record["status"] == "committed" or record["status"] in _ACTIVE:
            newer_targets.update(roots)
        records.append(record)
    return records


def list_restores(state_dir):
    """Most recent first; pending records can be passed to recover_pending."""
    return _listed(_state_path(state_dir))


def save_acceptance_checks(state_dir, tid, revision, checks):
    """Serialize manual observations with restore, rollback and other reviewers."""
    if (not isinstance(checks, dict) or set(checks) != CHECK_KEYS
            or any(not isinstance(v, str) or v not in CHECK_VALUES for v in checks.values())):
        raise RestoreError("请为三项人工验收分别选择有效结果。")
    state = _state_path(state_dir)
    with _lock(state):
        journal = _load(state, tid)
        reports = _listed(state)
        entry = next(r for r in reports if r["transaction_id"] == tid)
        report = journal.get("acceptance")
        if (journal["status"] != "committed" or entry["superseded"] or not report or not report.get("target")):
            raise RestoreError("该事务没有可验收的已核验目标，或目标已切换。请刷新记录。")
        if type(revision) is not int or revision != report["revision"]:
            raise RestoreError("验收记录已更新，请刷新后再保存。")
        report.update(checks=checks, revision=revision + 1, saved=time.time())
        _save(state, journal)


def _reverse_entry(journal, name, targets):
    entry, target, hold = _parts(journal, name, targets)
    if entry["step"] in {"waiting", "reversed"}:
        return
    old, saved, stage = hold / "original", hold / "after-restore", hold / "stage"
    expected = entry["original"]
    old_id, target_id = _identity(old), _identity(target)
    if expected is not None:
        if old_id is None:
            if target_id == expected:
                # The first rename never happened, or a prior reversal finished.
                entry["preserved"] = _identity(saved) is not None
                return
            raise RestoreError(f"未能确认原目标的位置；所有副本均已保留：{hold}")
        if old_id != expected:
            raise RestoreError(f"备份的目录或文件身份已经变化；请检查：{old}")
    elif entry["step"] == "moving_stage" and _identity(stage) is not None:
        # No installation occurred, even if another process created target.
        return

    if target_id is not None:
        if _identity(saved) is not None:
            raise RestoreError(f"撤销时目标和保留副本同时存在，请检查：{target} 以及 {saved}")
        _move(target, saved)
    entry["preserved"] = _identity(saved) is not None
    if expected is not None:
        _move(old, target)


def _reverse(state, journal, targets, final_status, log):
    paths = _target_paths(journal["entries"], targets, state)
    # Validate every mapping before changing a single root.
    for name in paths:
        _parts(journal, name, paths)
    journal["status"] = "undoing" if final_status == "undone" else "rolling_back"
    _save(state, journal)
    for name in reversed(paths):
        entry = journal["entries"][name]
        if entry["step"] != "reversed":
            _reverse_entry(journal, name, paths)
            entry["step"] = "reversed"
            _save(state, journal)
    journal["status"] = final_status
    _save(state, journal)
    log("已还原迁移前的目标状态。")
    return _summarize(journal)


def _cancel_staging(state, journal, targets):
    # In this phase no application path can have moved. Remove only our
    # explicitly identified private staging directories, never application roots.
    paths = _target_paths(journal["entries"], targets, state)
    for name in paths:
        entry, _, hold = _parts(journal, name, paths)
        if entry.get("holding_identity") is None:
            continue
        if any(child.name != "stage" for child in hold.iterdir()):
            raise RestoreError(f"暂存目录有额外文件，已保留：{hold}")
        # Persist the intent first: a crash after deletion can now be retried.
        entry["holding_identity"] = None
        _save(state, journal)
        shutil.rmtree(hold)
        _sync_dir(hold.parent)
    journal["status"] = "aborted"
    _save(state, journal)


def _recover(state, targets, log):
    finished = []
    for journal in _journals(state):
        status = journal["status"]
        if status == "staging":
            _cancel_staging(state, journal, targets)
        elif status in {"committing", "rolling_back", "undoing"}:
            _reverse(state, journal, targets, "undone" if status == "undoing" else "aborted", log)
        else:
            continue
        finished.append(journal["id"])
    return finished


def recover_pending(targets, state_dir, log=print):
    """After closing both apps, finish interrupted rollbacks and undo operations."""
    state = _state_path(state_dir)
    with _lock(state):
        return _recover(state, targets, log)


def restore_archive(archive, targets, state_dir, allow_replace=False, log=print,
                    before_commit=None, *, prepare_stage=None, after_install=None, verified_manifest=None,
                    acceptance=None, quick=False):
    """Returns transaction id and locations of preserved original roots."""
    state = _state_path(state_dir)
    manifest, paths, preview = _prepare(archive, targets, state, log, verified_manifest)
    archive = Path(archive).resolve(strict=True)
    with _lock(state):
        if any(j["status"] in _ACTIVE for j in _journals(state)):
            raise RestoreError("存在尚未完成的恢复事务，请先恢复上次中断的操作。")
        if preview["conflicts"] and allow_replace is not True:
            raise RestoreError("目标位置已有数据。确认保留原数据并切换后才能继续。")
        tid = str(time.time_ns()) + "-" + uuid.uuid4().hex[:12]
        entries = {name: {"target": str(path), "original": _identity(path), "step": "waiting",
                          "holding_identity": None} for name, path in paths.items()}
        if allow_replace is not True and any(e["original"] is not None for e in entries.values()):
            raise RestoreError("预检后目标位置出现了数据，请重新确认。")
        journal = {"version": 1, "id": tid, "created": time.time(), "status": "staging",
                   "entries": entries}
        if acceptance is not None:
            journal["acceptance"] = dict(acceptance)
        _save(state, journal)
        try:
            staged = {}
            for name, dest in paths.items():
                _plain_parents(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                hold = _holding(tid, dest, name)
                hold.mkdir(mode=0o700)
                entries[name]["holding_identity"] = _dir_identity(hold)
                _save(state, journal)
                log(f"正在复制 {name}…" if quick else f"正在暂存并核验 {name}…")
                copy_tree(archive / "payload" / name, hold / "stage")
                verify_staged_copy(hold / "stage", manifest["roots"][name], metadata_only=quick)
                staged[name] = hold / "stage"
                entries[name]["staged"] = _identity(hold / "stage")
            expected = manifest["roots"]
            if prepare_stage is not None:
                expected = prepare_stage(staged, expected)
            if before_commit is not None:
                before_commit()
            journal["status"] = "committing"
            _save(state, journal)
            for name, dest in paths.items():
                entry, _, hold = _parts(journal, name, paths)
                if _identity(dest) != entry["original"] or _identity(hold / "stage") != entry["staged"]:
                    raise RestoreError(f"预检后目标或暂存项目已变化，请重新执行：{dest}")
                if entry["original"] is not None:
                    entry["step"] = "moving_original"
                    _save(state, journal)
                    _move(dest, hold / "original")
                entry["step"] = "moving_stage"
                _save(state, journal)
                _move(hold / "stage", dest)
                entry["step"] = "installed"
                _save(state, journal)
            if not quick:
                for name, dest in paths.items():
                    log(f"正在核验已安装的数据 {name}…")
                    verify_tree(dest, expected[name])
            if after_install is not None:
                target_stage = after_install(paths)
                if acceptance is not None:
                    journal["acceptance"]["target"] = target_stage
            journal["status"] = "committed"
            _save(state, journal)
        except BaseException as failure:
            try:
                if journal["status"] == "staging":
                    _cancel_staging(state, journal, paths)
                else:
                    _reverse(state, journal, paths, "aborted", log)
            except BaseException as rollback:
                raise RestoreError(f"操作中断，原数据和事务均已保留。请在应用退出后重试恢复中断事务 {tid}。"
                                   f" 错误：{failure}；回滚：{rollback}") from rollback
            raise
        return _summarize(journal)


def undo_restore(transaction_id, targets, state_dir, log=print):
    """Restore the pre-migration roots, retaining current data in 'after-restore'."""
    state = _state_path(state_dir)
    with _lock(state):
        journal = _load(state, transaction_id)
        history = _journals(state)
        if any(j["status"] in _ACTIVE for j in history):
            raise RestoreError("请先恢复上次中断的操作。")
        if journal["status"] != "committed":
            raise RestoreError("只有已成功完成的恢复事务可以撤销。")
        roots = [_absolute(entry["target"]) for entry in journal["entries"].values()]
        for other in history:
            if other["id"] <= transaction_id or other["status"] != "committed":
                continue
            others = [_absolute(entry["target"]) for entry in other["entries"].values()]
            if any(_overlap(a, b) for a in roots for b in others):
                raise RestoreError("请先撤销更新的、涉及相同路径的恢复事务。")
        return _reverse(state, journal, targets, "undone", log)
