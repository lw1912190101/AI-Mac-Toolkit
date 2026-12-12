"""Plan and validate local index changes on verified, private restore copies."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from archive_engine import scan_tree
from history_check import _offline_database


LABELS = {"session": "会话文件", "project": "项目目录", "attachment": "附件", "recent": "最近文件"}
CODEX_FIELDS = {
    "threads": {"rollout_path": "session", "cwd": "project"},
    "project_roots": {"path": "project"},
    "thread_attachments": {"path": "attachment", "file_path": "attachment",
                           "local_path": "attachment", "payload": "payload"},
}
AG_FIELDS = {"conversation_summaries": {"workspace_uris": "workspaces", "app_data_dir": "project"}}


def _local(value):
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    if value.startswith("/"):
        path = Path(value)
    elif value.startswith("file:"):
        try:
            uri = urlsplit(value)
            if uri.netloc not in ("", "localhost"):
                return None
            path = Path(unquote(uri.path, errors="strict"))
        except ValueError:
            return None
    else:
        return None
    if path.anchor != "/" or ".." in path.parts or "\0" in str(path):
        return None
    return path


def _references(raw, kind, convert):
    if kind in LABELS:
        return convert(raw, kind)
    if not isinstance(raw, str):
        return raw
    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    changed = False

    def field(record, key, category):
        nonlocal changed
        if not isinstance(record, dict) or key not in record:
            return
        previous = record[key]
        if key == "rootPaths" and isinstance(previous, list):
            record[key] = [convert(item, category) for item in previous]
        else:
            record[key] = convert(previous, category)
        changed |= previous != record[key]

    if kind == "workspaces" and isinstance(data, list):
        updated = [convert(item, "project") for item in data]
        changed = data != updated
        data = updated
    elif kind == "payload":
        for name in ("path", "filePath", "localPath", "file_path", "local_path", "url", "screenshotUrl"):
            field(data, name, "attachment")
    elif kind == "local-projects" and isinstance(data, dict):
        for project in data.values():
            field(project, "rootPaths", "project")
    elif kind == "recent-workspace-files-v3" and isinstance(data, dict):
        for item in data.values():
            if isinstance(item, dict) and item.get("hostId") == "local":
                field(item, "path", "recent")
    elif kind == "latex-project-main-files" and isinstance(data, list):
        for item in data:
            field(item, "root", "project")
            field(item, "mainFile", "recent")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False) if changed else raw


def _fields(connection, fields):
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'")}
    for table, columns in fields.items():
        if table not in tables:
            continue
        available = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        for column, kind in columns.items():
            if column not in available:
                continue
            if kind == "settings":
                if {"key", "scope"} <= available:
                    for scope, key, value in connection.execute(
                        "SELECT scope,key,value FROM settings WHERE key IN "
                        "('local-projects','recent-workspace-files-v3','latex-project-main-files')"):
                        yield table, column, (scope, key), key, value
            else:
                for rowid, value in connection.execute(
                        f'SELECT rowid,"{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'):
                    yield table, column, (rowid,), kind, value


def _replace_database(path, edits):
    family = [path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    for member in [path, *family]:
        try:
            info = member.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("索引文件含链接或异常类型，已停止恢复。")
    with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
        destination = Path(scratch) / "index.sqlite"
        with _offline_database(path) as source, closing(sqlite3.connect(destination)) as database:
            database.execute("PRAGMA trusted_schema=OFF")
            database.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
            source.backup(database)
            with database:
                for table, column, identity, before, after in edits:
                    match = "scope=? AND key=?" if table == "settings" else "rowid=?"
                    cursor = database.execute(
                        f'UPDATE "{table}" SET "{column}"=? WHERE {match} AND "{column}" IS ?',
                        (after, *identity, before))
                    if cursor.rowcount != 1:
                        raise ValueError("索引与预览不一致，已停止恢复。")
            if database.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                raise ValueError("索引写入尚未完成。")
            if database.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise ValueError("路径调整后的数据库未通过核验。")
        os.chmod(destination, stat.S_IMODE(path.stat().st_mode) & 0o777)
        for member in family:
            member.unlink(missing_ok=True)
        os.replace(destination, path)


class PathPlan:
    def __init__(self, meta, home, mapping, payload, history):
        self.home = home
        self.mapping = mapping
        old_home = _local(meta.get("source_home"))
        if old_home is None or old_home == Path("/") or str(old_home) != meta["source_home"]:
            raise ValueError("旧机主目录无效。")
        self.rules = {old_home: home}
        for key, destination in mapping.items():
            raw = meta.get("extra_projects", {}).get(key) or meta.get("source_paths", {}).get(key)
            if raw and (key.startswith("project_") or key in ("codex_home", "codex_sqlite", "codex_projects")):
                source = _local(raw)
                if not source or source == Path("/") or source in self.rules:
                    raise ValueError("原机数据目录映射无效。")
                self.rules[source] = destination
        self.prefixes = sorted(self.rules, key=lambda root: len(root.parts), reverse=True)
        self.edits = defaultdict(list)
        self.counts = Counter()
        self.references = defaultdict(set)
        self.databases = {}
        for key, entry in history.items():
            for name in entry["databases"]:
                if key.startswith("ag_") and name != "conversation_summaries.db":
                    continue
                fields = AG_FIELDS if key.startswith("ag_") else CODEX_FIELDS
                if name == ".codex-global-state.sqlite":
                    fields = {"settings": {"value": "settings"}}
                self.databases[key, name] = fields
                with _offline_database(payload[key] / name) as connection:
                    for table, column, identity, kind, value in _fields(connection, fields):
                        changed = _references(value, kind, self._convert)
                        if changed != value:
                            self.edits[key, name].append((table, column, identity, value, changed))

    def _convert(self, value, kind):
        path = _local(value)
        if path is None:
            return value
        for prefix in self.prefixes:
            if path.is_relative_to(prefix):
                target = self.rules[prefix] / path.relative_to(prefix)
                self.references[kind].add(target)
                if target == path:
                    return value
                self.counts[kind] += 1
                if value.startswith("file:"):
                    uri = urlsplit(value)
                    return urlunsplit(uri._replace(path=quote(str(target), safe="/")))
                return str(target)
        self.references[kind].add(path)
        return value

    def summary(self, preview):
        action = "预计调整" if preview else "已调整"
        return action + "的本地索引引用：" + "，".join(
            f"{label} {self.counts[kind]} 条" for kind, label in LABELS.items()) + "。"

    def prepare(self, staged, roots, *, quick=False):
        expected = dict(roots)
        for (key, name), edits in self.edits.items():
            path = staged[key] / name
            _replace_database(path, edits)
            if quick:
                continue
            updated = scan_tree(path)[0]
            updated["path"] = name
            removed = {name + suffix for suffix in ("-wal", "-shm", "-journal")}
            expected[key] = [updated if item["path"] == name else item for item in expected[key]
                             if item["path"] not in removed]
        return expected

    def _status(self, path, kind):
        base = next((root for root in self.mapping.values() if path.is_relative_to(root)), self.home)
        if not path.is_relative_to(base):
            return "external"
        try:
            current = base
            for part in path.relative_to(base).parts:
                current = current / part
                if current.is_symlink():
                    return "external"
            if kind == "project":
                return "ok" if path.is_dir() else "missing"
            if path.is_file():
                return "ok"
            if kind == "session" and path.suffix == ".jsonl":
                packed = path.with_name(path.name + ".zst")
                if not packed.is_symlink() and packed.is_file():
                    return "compressed"
            return "missing"
        except OSError:
            return "external"

    def check(self, installed):
        for (key, name), edits in self.edits.items():
            pending = {(table, column, identity): after for table, column, identity, _, after in edits}
            with _offline_database(installed[key] / name) as connection:
                for table, column, identity, _, value in _fields(connection, self.databases[key, name]):
                    field = (table, column, identity)
                    if field in pending and value != pending.pop(field):
                        raise ValueError("迁入后的索引路径与预览不符，正在回滚。")
            if pending:
                raise ValueError("迁入后缺少预期的索引记录，正在回滚。")
        notes = [self.summary(False)]
        if not self.references.get("attachment"):
            notes.append("未找到可自动检查的本地附件路径。请在原应用中打开附件抽查。")
        issues = []
        for kind, paths in self.references.items():
            counts = Counter()
            for path in sorted(paths):
                status = self._status(path, kind)
                counts[status] += 1
                if status == "missing" and len(issues) < 10:
                    issues.append(f"{LABELS[kind]}：{str(path)!r}")
            message = (f"{LABELS[kind]} · 去重后 {len(paths)} 个路径，"
                       f"可用 {counts['ok'] + counts['compressed']}，缺失 {counts['missing']}，"
                       f"外部或未能检查 {counts['external']}。")
            if counts["compressed"]:
                message += f"其中 {counts['compressed']} 个索引对应 .jsonl.zst 文件。"
            notes.append(message)
        return notes, issues
