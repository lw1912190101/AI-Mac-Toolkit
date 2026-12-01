import contextlib
import hashlib
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
from history_check import HistoryError, human_summary, inspect_history


class HistoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.codex = self.root / "codex"
        self.ag = self.root / "agy"
        self.codex.mkdir()
        self.ag.mkdir()

    def scan(self):
        return inspect_history({"codex_home": self.codex, "ag_app": self.ag}, log=lambda _: None)

    def test_committed_wal_only_and_relocatable(self):
        source = self.root / "source.sqlite"
        with contextlib.closing(sqlite3.connect(str(source))) as live, live:
            live.execute("PRAGMA journal_mode=wal")
            live.execute("CREATE TABLE threads(id TEXT, archived INT)")
            live.commit()
            live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            live.execute("INSERT INTO threads VALUES ('id-1', 1)")
            live.commit()
            target = self.codex / "state_5.sqlite"
            shutil.copyfile(source, target)
            shutil.copyfile(str(source) + "-wal", str(target) + "-wal")
            (self.codex / "sessions").mkdir()
            (self.codex / "sessions" / "rollout-00000000-0000-0000-0000-000000000001.jsonl").write_text("{}\n")
            def image(directory):
                return {p.name: (hashlib.sha256(p.read_bytes()).digest(), p.stat().st_mtime_ns)
                        for p in directory.iterdir() if p.is_file()}
            before = image(self.codex)
            report = self.scan()
            self.assertEqual(before, image(self.codex))
            self.assertFalse(Path(str(target) + "-shm").exists())
            row = report["codex_home"]["databases"]["state_5.sqlite"]["tables"]["threads"]
            self.assertEqual(row["rows"], 1)
            self.assertEqual(row["archived_rows"], 1)
            self.assertEqual(row["ids"]["count"], 1)
            self.assertEqual(report["codex_home"]["sessions"]["ids"]["count"], 1)
            relocated = self.root / "replacement"
            shutil.copytree(self.codex, relocated)
            self.assertEqual(report["codex_home"],
                             inspect_history({"codex_home": relocated}, log=lambda _: None)["codex_home"])

    def test_ag_and_db_corruption(self):
        conv = self.ag / "conversations"
        conv.mkdir()
        (conv / "legacy.pb").write_bytes(b"opaque protocol data")
        transcript = self.ag / "brain" / "abc" / ".system_generated" / "logs"
        transcript.mkdir(parents=True)
        (transcript / "transcript.jsonl").write_text("{}\n")
        with contextlib.closing(sqlite3.connect(str(conv / "abc.db"))) as con, con:
            con.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_payload BLOB)")
            con.execute("INSERT INTO steps VALUES(1, NULL)")
        report = self.scan()
        self.assertEqual(report["ag_app"]["conversations"]["ids"]["count"], 2)
        self.assertEqual(report["ag_app"]["transcripts"]["count"], 1)
        self.assertEqual(report["ag_app"]["databases"]["conversations/abc.db"]["tables"]["steps"]["rows"], 1)
        self.assertIn("DB/PB 文件 2 个", human_summary(report))
        (conv / "abc.db").write_bytes(b"invalid")
        with self.assertRaises(HistoryError):
            self.scan()

    def test_invalid_wal_and_orphan(self):
        p = self.codex / "state_5.sqlite"
        with contextlib.closing(sqlite3.connect(str(p))) as con, con:
            con.execute("CREATE TABLE threads(id TEXT)")
        Path(str(p) + "-wal").write_bytes(b"invalid wal header")
        with self.assertRaises(HistoryError):
            self.scan()
        p.unlink()
        with self.assertRaises(HistoryError):
            self.scan()

    def test_no_symlink_follow(self):
        external = self.root / "outside"
        external.mkdir()
        (self.codex / "sessions").symlink_to(external)
        with self.assertRaises(HistoryError):
            self.scan()

    def test_id_check_not_just_count(self):
        p = self.codex / "state_5.sqlite"
        with contextlib.closing(sqlite3.connect(str(p))) as con, con:
            con.execute("CREATE TABLE threads(id TEXT)")
            con.execute("INSERT INTO threads VALUES('x')")
        report = self.scan()
        with contextlib.closing(sqlite3.connect(str(p))) as con, con:
            con.execute("UPDATE threads SET id='y'")
        self.assertNotEqual(report, self.scan())


if __name__ == "__main__":
    unittest.main()
