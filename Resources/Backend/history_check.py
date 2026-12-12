"""Offline chat inventory. The byte manifest separately covers every file in every root."""

import contextlib
import ctypes
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile


class HistoryError(RuntimeError):
    pass


_AG = {"ag_app", "ag_cli", "ag_ide", "ag_backup"}
_UUID = re.compile(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$", re.I)
_TABLE_IDS = {
    "threads": "id", "thread_turns": "thread_id", "thread_items": "thread_id",
    "thread_realtime_items": "thread_id", "thread_history_projection_state": "thread_id",
    "conversation_summaries": "conversation_id", "trajectory_meta": "trajectory_id",
    "local_thread_catalog": "thread_id", "thread_timeline_ledger": "thread_id",
    "steps": None, "projects": None, "project_roots": None,
    "thread_attachments": "thread_id", "thread_sections": "thread_id", "settings": None,
}
_STATE = re.compile(r"(?:state|thread_history)(?:_\d+)?\.(?:sqlite|db)\Z|codex(?:-dev)?\.db\Z|\.codex-global-state\.sqlite\Z")
_NAMES = {"codex_home": "Codex", "codex_sqlite": "Codex 外部数据库",
          "ag_app": "Antigravity", "ag_ide": "Antigravity IDE",
          "ag_cli": "Antigravity CLI", "ag_backup": "Antigravity 历史备份"}


def _mode(path):
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return 0


def _directory(path):
    mode = _mode(path)
    if mode and not stat.S_ISDIR(mode):
        raise HistoryError(f"聊天数据目录类型异常或指向外部，请核实：{path.name!r}")
    return bool(mode)


def _file(path):
    mode = _mode(path)
    if mode and not stat.S_ISREG(mode):
        raise HistoryError(f"聊天数据文件类型异常或为符号链接：{path.name!r}")
    return bool(mode)


def _digest(values):
    digest = hashlib.sha256()
    count = 0
    for value in values:
        raw = value if isinstance(value, bytes) else str(value).encode("utf-8", "surrogateescape")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
        count += 1
    return {"count": count, "sha256": digest.hexdigest()}


def _file_inventory(files, ids):
    return {"files": _digest(sorted(files)), "ids": _digest(sorted(set(ids)))}


def _id(stem):
    match = _UUID.search(stem)
    return match.group(1).lower() if match else stem


def session_inventory(directory):
    files, ids = [], []
    compressed, compressed_ids = [], []
    if _directory(directory):
        def fail(error):
            raise error
        for path, dirs, names in os.walk(directory, onerror=fail, followlinks=False):
            for name in dirs:
                _directory(Path(path) / name)
            for name in names:
                if name.endswith((".jsonl", ".jsonl.zst")):
                    file = Path(path) / name
                    _file(file)
                    relative = file.relative_to(directory).as_posix()
                    if name.endswith(".zst"):
                        compressed.append(relative)
                        compressed_ids.append(_id(name.removesuffix(".jsonl.zst")))
                    else:
                        files.append(relative)
                        ids.append(_id(file.stem))
    result = _file_inventory(files, ids)
    result["compressed"] = _file_inventory(compressed, compressed_ids)
    return result


def _copy_private(src, dest):
    """Prefer APFS clone, then copy only this DB family and release it after checking."""
    library = ctypes.CDLL(None, use_errno=True)
    clone = getattr(library, "clonefile", None)
    if clone is not None:
        clone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        if clone(os.fsencode(src), os.fsencode(dest), 0) == 0:
            return
    size = src.stat().st_size
    if shutil.disk_usage(dest.parent).free < size:
        raise HistoryError(f"临时卷空间不足，无法核验带写入日志的数据库；"
                           f"当前文件需要约 {size / 1024**3:.2f} GiB。")
    shutil.copyfile(src, dest, follow_symlinks=False)


@contextlib.contextmanager
def _offline_database(path):
    """Do not let SQLite open original sidecars, including SHM, for writing."""
    _file(path)
    sidecars = []
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if _file(sidecar) and sidecar.stat().st_size:
            if suffix == "-wal":
                with sidecar.open("rb") as reader:
                    header = reader.read(32)
                if len(header) < 32 or header[:4] not in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"):
                    raise HistoryError(f"数据库 WAL 头损坏：{sidecar.name!r}")
            sidecars.append((sidecar, suffix))
    with contextlib.ExitStack() as lifetime:
        if sidecars:
            temp = lifetime.enter_context(tempfile.TemporaryDirectory(prefix="mac-chat-check-"))
            db = Path(temp) / "history.db"
            _copy_private(path, db)
            os.chmod(db, 0o600)
            for source, suffix in sidecars:
                target = db.with_name(db.name + suffix)
                _copy_private(source, target)
                os.chmod(target, 0o600)
            address = db.as_uri() + "?mode=rw"
        else:
            address = path.absolute().as_uri() + "?mode=ro&immutable=1"
        with contextlib.closing(sqlite3.connect(address, uri=True, timeout=1)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
            yield conn


def _database(path):
    try:
        with _offline_database(path) as conn:
            integrity = conn.execute("PRAGMA quick_check(1)").fetchone()
            if integrity != ("ok",):
                raise HistoryError(f"SQLite 结构校验失败：{path.name!r}")
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            result = {}
            for table, column in _TABLE_IDS.items():
                if table not in tables:
                    continue
                info = {"rows": conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]}
                columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                if column in columns:
                    rows = conn.execute(f'SELECT DISTINCT CAST("{column}" AS BLOB) AS id '
                                        f'FROM "{table}" WHERE "{column}" IS NOT NULL ORDER BY id')
                    info["ids"] = _digest(row[0] for row in rows)
                if table == "threads" and "archived" in columns:
                    info["archived_rows"] = conn.execute(
                        'SELECT COUNT(*) FROM "threads" WHERE archived = 1').fetchone()[0]
                result[table] = info
            return {"quick_check": "ok", "tables": result}
    except sqlite3.Error as exc:
        raise HistoryError(f"无法核验聊天数据库 {path.name!r}：{exc}") from exc


def _codex_dbs(directory, root, report, *, names_only=False):
    if not _directory(directory):
        return
    for p in sorted(directory.iterdir()):
        name = re.sub(r"-(?:wal|shm|journal)$", "", p.name)
        if not _STATE.fullmatch(name):
            continue
        if name != p.name:
            if not _file(directory / name):
                raise HistoryError(f"数据库主文件缺失：{name!r}")
        else:
            report[p.relative_to(root).as_posix()] = None if names_only else _database(p)


def relocation_indexes(staged):
    indexes = {}
    for key, root in staged.items():
        dbs = {}
        if key in ("codex_home", "codex_sqlite"):
            _codex_dbs(root, root, dbs, names_only=True)
            if key == "codex_home":
                _codex_dbs(root / "sqlite", root, dbs, names_only=True)
        elif key in _AG and _file(root / "conversation_summaries.db"):
            dbs["conversation_summaries.db"] = None
        if dbs:
            indexes[key] = {"databases": dbs}
    return indexes


def _codex(root, key):
    dbs = {}
    report = {"databases": dbs}
    if key == "codex_home":
        report["sessions"] = session_inventory(root / "sessions")
        report["archived_sessions"] = session_inventory(root / "archived_sessions")
        _codex_dbs(root / "sqlite", root, dbs)
    _codex_dbs(root, root, dbs)
    return report


def _ag(root):
    dbs = {}
    conv = root / "conversations"
    files, ids, other = [], [], []
    if _directory(conv):
        for p in sorted(conv.iterdir()):
            base = re.sub(r"-(?:wal|shm|journal)$", "", p.name)
            if base != p.name and Path(base).suffix in (".db", ".sqlite"):
                if not _file(conv / base):
                    raise HistoryError(f"会话数据库主文件缺失：{base!r}")
                continue
            if p.suffix not in (".db", ".sqlite", ".pb"):
                other.append(p.name)
                continue
            _file(p)
            files.append(p.name)
            ids.append(_id(p.stem))
            if p.suffix != ".pb":
                dbs["conversations/" + p.name] = _database(p)
    summary = root / "conversation_summaries.db"
    if _file(summary):
        dbs[summary.name] = _database(summary)
    elif any(_mode(summary.with_name(summary.name + ext)) for ext in ("-wal", "-shm", "-journal")):
        raise HistoryError("会话摘要数据库主文件缺失。")
    brain = root / "brain"
    folders, transcripts = [], []
    if _directory(brain):
        for p in sorted(brain.iterdir()):
            if stat.S_ISLNK(_mode(p)):
                raise HistoryError(f"会话工件目录中存在符号链接，请核实：{p.name!r}")
            if not stat.S_ISDIR(_mode(p)):
                continue
            folders.append(p.name)
            system = p / ".system_generated"
            logs = system / "logs"
            if _directory(system) and _directory(logs) and _file(logs / "transcript.jsonl"):
                transcripts.append(p.name)
    return {"databases": dbs, "conversations": _file_inventory(files, ids),
            "other_conversation_entries": _digest(sorted(other)),
            "brain_directories": _digest(sorted(folders)),
            "transcripts": _digest(sorted(transcripts))}


def inspect_history(roots, log=print):
    """Compare this stable, JSON-serializable result to the archived result on restore."""
    report = {}
    for key in sorted(set(roots).intersection(_NAMES)):
        root = Path(roots[key])
        if not _directory(root):
            raise HistoryError(f"缺少待核验的目录：{key}")
        log(f"正在核验 {_NAMES[key]} 聊天文件与 SQLite 结构…")
        report[key] = _ag(root) if key in _AG else _codex(root, key)
    return report


def human_summary(report):
    lines = []
    for key, entry in sorted(report.items()):
        info = []
        if "sessions" in entry:
            active = entry["sessions"]["files"]["count"]
            archived = entry["archived_sessions"]["files"]["count"]
            info.append(f"会话 JSONL {active} 个，归档 JSONL {archived} 个")
            packed = entry["sessions"]["compressed"]["files"]["count"]
            packed_archived = entry["archived_sessions"]["compressed"]["files"]["count"]
            info.append(f"压缩 JSONL.ZST 常规 {packed} 个，归档 {packed_archived} 个")
        if "conversations" in entry:
            info.append(f"会话 DB/PB 文件 {entry['conversations']['files']['count']} 个，"
                        f"文字记录 {entry['transcripts']['count']} 份")
            if entry["other_conversation_entries"]["count"]:
                info.append("还有未识别格式的会话目录项，已纳入文件清单")
        dbs = entry["databases"]
        info.append(f"已核验 SQLite {len(dbs)} 个")
        for name, data in sorted(dbs.items()):
            for table, title in (("threads", "会话索引"), ("thread_turns", "轮次"),
                                 ("thread_items", "历史条目"), ("conversation_summaries", "会话摘要")):
                if table in data["tables"]:
                    info.append(f"{title} {data['tables'][table]['rows']} 条")
        if dbs and any(not data["tables"] for data in dbs.values()):
            info.append("部分数据库为空或使用未识别的表结构")
        lines.append(f"{_NAMES.get(key, key)}　" + "；".join(info))
    return "\n".join(lines) or "未发现可识别的本地聊天目录。"
