import contextlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
import acceptance
import main
from archive_engine import scan_tree, verify_tree
from history_check import inspect_history
from relocation import PathPlan
from test_end_to_end import fingerprints, put, row_db_with_wal, values


class RelocationTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        base = Path(storage.name).resolve()
        self.old = base / "old"
        self.new = base / "new-user"
        self.source = {"codex_home": self.old / ".codex",
                       "ag_app": self.old / ".gemini/antigravity",
                       "project_1234567890abcdef": self.old / "other/项目 A"}
        self.target = {"codex_home": self.new / ".codex",
                       "ag_app": self.new / ".gemini/antigravity",
                       "project_1234567890abcdef": self.new / "Documents/迁入项目/项目 A-1234567890abcdef"}
        self.meta = {"source_home": str(self.old), "source_paths": {key: str(path) for key, path in self.source.items()}}
        for root in self.source.values():
            root.mkdir(parents=True)
        codex = self.source["codex_home"]
        project = self.source["project_1234567890abcdef"]
        session = codex / "sessions/chat.jsonl"
        put(Path(str(session) + ".zst"), b"\x28\xb5\x2f\xfd\x20\x03\x19\x00\x00{}\n")
        put(codex / "attachments/图.png", b"image")
        attachment = {"filePath": str(codex / "attachments/图.png"), "text": str(session)}
        row_db_with_wal(codex / "state_5.sqlite", """
            CREATE TABLE threads(id TEXT, rollout_path TEXT, cwd TEXT, title TEXT);
            CREATE TABLE thread_attachments(thread_id TEXT, payload TEXT);
            CREATE TABLE project_roots(path TEXT);
            CREATE TRIGGER touch_title AFTER UPDATE ON threads BEGIN
                UPDATE threads SET title = 'modified'; END;
            """, [
            ("INSERT INTO threads VALUES(?,?,?,?)", [("a", str(session), str(project), str(self.old))]),
            ("INSERT INTO thread_attachments VALUES(?,?)", [("a", json.dumps(attachment))]),
            ("INSERT INTO project_roots VALUES(?)", [(str(self.old / "missing"),),
                                                     (str(base / "old-other"),), (str(self.old / "../outside"),)])])
        row_db_with_wal(codex / ".codex-global-state.sqlite",
            "CREATE TABLE settings(scope TEXT,key TEXT,value TEXT,PRIMARY KEY(scope,key)) WITHOUT ROWID;",
            [("INSERT INTO settings VALUES(?,?,?)", [
                ("a", "local-projects", json.dumps({"one": {"rootPaths": [str(project)]}})),
                ("b", "local-projects", json.dumps({"two": {"rootPaths": [str(project)]}})),
                ("a", "other", str(project))])])
        row_db_with_wal(self.source["ag_app"] / "conversation_summaries.db",
            "CREATE TABLE conversation_summaries(conversation_id TEXT,workspace_uris TEXT);",
            [("INSERT INTO conversation_summaries VALUES(?,?)",
              [("a", json.dumps([project.as_uri(), "file://other/remote", "https://example.org/"]))])])
        self.history = inspect_history(self.source, log=lambda _: None)

    def test_staged_relocation_and_fallback(self):
        before = fingerprints(self.old)
        plan = PathPlan(self.meta, self.new, self.target, self.source, self.history)
        for key, root in self.source.items():
            shutil.copytree(root, self.target[key])
        original = {key: scan_tree(root) for key, root in self.source.items()}
        expected = plan.prepare(self.target, original)
        for key, path in self.target.items():
            verify_tree(path, expected[key])
        self.assertEqual(fingerprints(self.old), before)
        self.assertEqual(self.history, inspect_history(self.target, log=lambda _: None))
        notes, issues = plan.check(self.target)
        self.assertTrue(any("1 个索引对应 .jsonl.zst" in note for note in notes))
        self.assertEqual(len(issues), 1)
        self.assertIn("missing", issues[0])
        codex = self.target["codex_home"]
        db = codex / "state_5.sqlite"
        project = self.target["project_1234567890abcdef"]
        self.assertEqual(values(db, "SELECT rollout_path,cwd,title FROM threads"),
                         [(str(codex / "sessions/chat.jsonl"), str(project), str(self.old))])
        roots = values(db, "SELECT path FROM project_roots")
        self.assertEqual(roots[1:], [(str(self.old.parent / "old-other"),), (str(self.old / "../outside"),)])
        payload = json.loads(values(db, "SELECT payload FROM thread_attachments")[0][0])
        self.assertEqual(payload["filePath"], str(codex / "attachments/图.png"))
        self.assertEqual(payload["text"], str(self.old / ".codex/sessions/chat.jsonl"))
        settings = values(codex / ".codex-global-state.sqlite", "SELECT key,value FROM settings ORDER BY key,scope")
        for _, value in settings[:2]:
            self.assertEqual(next(iter(json.loads(value).values()))["rootPaths"], [str(project)])
        self.assertEqual(settings[-1][1], str(self.source["project_1234567890abcdef"]))
        uris = values(self.target["ag_app"] / "conversation_summaries.db",
                      "SELECT workspace_uris FROM conversation_summaries")
        self.assertEqual(json.loads(uris[0][0]), [project.as_uri(), "file://other/remote", "https://example.org/"])
        with contextlib.closing(sqlite3.connect(db)) as connection, connection:
            connection.execute("UPDATE threads SET cwd='wrong'")
        with self.assertRaisesRegex(ValueError, "路径与预览不符"):
            plan.check(self.target)

    def test_old_report_counts_only_plain_jsonl(self):
        old = self.history["codex_home"]
        for name in ("sessions", "archived_sessions"):
            del old[name]["compressed"]
        source = acceptance.measure(self.source, self.history)
        meta = {"history": self.history, "source_evidence": {"version": 1, "stage": source}}
        verified = main.inventory_guard(self.source, self.history, lambda _: None)
        image = acceptance.measure(self.source, verified)
        self.assertEqual(acceptance.check_source(meta, image), source)
        self.assertEqual(image["counts"]["codex_home"]["active_zst"], 1)
        self.assertNotIn("active_zst", source["counts"]["codex_home"])
        (self.source["codex_home"] / "sessions/chat.jsonl.zst").rename(
            self.source["codex_home"] / "sessions/other.jsonl.zst")
        with self.assertRaisesRegex(ValueError, "不一致"):
            main.inventory_guard(self.source, verified, lambda _: None)
