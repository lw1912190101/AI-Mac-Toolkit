"""Mac integration test with two disposable homes and actual password-encrypted APFS images."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
import main
import profiles
from image_store import ImageError
from restore_engine import RestoreError, list_restores


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def row_db_with_wal(path, schema, insertions):
    # Snapshot a committed, uncheckpointed transaction from an idle writer
    # into the fixture, leaving it exactly as a stopped source would be.
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        db = Path(staging) / "template.db"
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.executescript(schema)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            for sql, rows in insertions:
                conn.executemany(sql, rows)
            conn.commit()
            assert Path(str(db) + "-wal").stat().st_size > 32
            for suffix in ("", "-wal", "-shm"):
                shutil.copy2(str(db) + suffix, str(path) + suffix)


def values(db, query):
    # Read a disposable DB+WAL copy. Assertion code cannot modify a tested tree.
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "db"
        for suffix in ("", "-wal"):
            p = Path(str(db) + suffix)
            if p.exists():
                shutil.copy2(p, str(copy) + suffix)
        with contextlib.closing(sqlite3.connect(copy)) as conn:
            return list(conn.execute(query))


def fingerprints(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def fixture(home, label):
    codex = home / ".codex"
    ag = home / ".gemini/antigravity"
    active = "00000000-0000-4000-8000-000000000001"
    archived = "00000000-0000-4000-8000-000000000002"
    for directory, identifier in (("sessions/2026/12/01", active), ("archived_sessions", archived)):
        put(codex / directory / ("rollout-" + identifier + ".jsonl"),
            json.dumps({"type": "turn", "text": label + identifier}) + "\n")
    put(codex / "attachments/图表.bin", b"\x00\xAB" + label.encode())
    row_db_with_wal(codex / "state_5.sqlite",
                    "CREATE TABLE threads(id TEXT PRIMARY KEY, archived INTEGER, cwd TEXT);",
                    [("INSERT INTO threads VALUES(?,?,?)",
                      [(label + active, 0, str(home / "Documents/Codex")),
                       (label + archived, 1, str(home / "Documents/Codex"))])])
    (ag / "conversations").mkdir(parents=True)
    row_db_with_wal(ag / "conversations" / (active + ".db"),
                    "CREATE TABLE steps(content TEXT);",
                    [("INSERT INTO steps VALUES(?)", [(label + "-antigravity-turn",)])])
    row_db_with_wal(ag / "conversation_summaries.db",
                    "CREATE TABLE conversation_summaries(conversation_id TEXT);",
                    [("INSERT INTO conversation_summaries VALUES(?)", [(label + active,)])])
    put(ag / "conversations" / (archived + ".pb"), b"\x01\x02" + label.encode())
    put(ag / "brain" / active / ".system_generated/logs/transcript.jsonl",
        json.dumps({"text": label + "-transcript"}) + "\n")
    put(ag / "brain" / active / "附件.png", bytes(range(255)) + label.encode())
    put(home / "Documents/Codex/项目 A/document.txt", label + "-document")
    return codex, ag


@unittest.skipUnless(sys.platform == "darwin", "requires macOS hdiutil / APFS")
class MigrationEndToEnd(unittest.TestCase):
    def test_quick_restore_skips_content_scans_and_keeps_relocation_and_undo(self):
        with tempfile.TemporaryDirectory(prefix="quick-") as folder, contextlib.ExitStack() as stack:
            base = Path(folder).resolve()
            old, new = base / "old-shortname", base / "new-user"
            stack.enter_context(mock.patch.dict(os.environ, HOME=str(new)))
            os.environ.pop("CODEX_HOME", None)
            os.environ.pop("CODEX_SQLITE_HOME", None)
            stack.enter_context(mock.patch.object(profiles, "_installed", return_value=({}, {})))
            stack.enter_context(mock.patch.object(profiles, "sync_required", return_value=[]))
            fixture(old, "old-Mac")
            put(new / ".codex/original", "preserve me")
            projects = [old / "Documents" / f"项目{i}" for i in range(11)]
            for project in projects:
                put(project / "example", project.name)
            request = dict(image=str(base / "test.sparseimage"), password="offline test",
                           projects=list(map(str, projects)), quick_restore=True)
            logs = []
            main.dispatch("backup", request, home=old, log=logs.append)
            self.assertIn("核验", main.dispatch("verify", request, home=new, log=logs.append)["summary"])
            logs.clear()
            for target in ("archive_engine._filehash", "main.inventory_guard", "main.acceptance.measure",
                           "main.acceptance.sample_chats", "main.verify_archive", "main.PathPlan.check"):
                stack.enter_context(mock.patch(target, side_effect=AssertionError(target)))
            confirm = stack.enter_context(mock.patch.object(main, "confirm_review", return_value=True))
            result = main.dispatch("review_restore", request, home=new, log=logs.append)
            self.assertIn("快速恢复", confirm.call_args.args[0])
            self.assertIn("已完成", result["summary"])
            self.assertNotIn("校验归档", "\n".join(logs))
            db = new / ".codex/state_5.sqlite"
            self.assertEqual(values(db, "SELECT DISTINCT cwd FROM threads"), [(str(new / "Documents/Codex"),)])
            for project in projects:
                self.assertEqual((new / "Documents" / project.name / "example").read_text(), project.name)
            report = main.dispatch("status", {}, home=new)["reports"][0]
            self.assertTrue(report["editable"])
            self.assertEqual(report["rows"], [])
            self.assertIn("快速恢复", report["notes"][0])
            self.assertIsNone(report["image"])
            self.assertIsNone(report["target"])
            main.dispatch("undo", {}, home=new, log=logs.append)
            self.assertEqual((new / ".codex/original").read_text(), "preserve me")

    def test_live_review_on_blank_mac(self):
        with tempfile.TemporaryDirectory(prefix="review-") as folder, contextlib.ExitStack() as stack:
            base = Path(folder).resolve()
            old, new = base / "old-shortname", base / "new-user"
            new.mkdir()
            stack.enter_context(mock.patch.dict(os.environ, HOME=str(new)))
            os.environ.pop("CODEX_HOME", None)
            os.environ.pop("CODEX_SQLITE_HOME", None)
            stack.enter_context(mock.patch.object(profiles, "_installed", return_value=({}, {})))
            stack.enter_context(mock.patch.object(profiles, "sync_required", return_value=[]))
            fixture(old, "old-Mac")
            projects = [old / "Documents" / f"项目{i}" for i in range(11)]
            for project in projects:
                put(project / "example", project.name)
            request = dict(image=str(base / "加密备份.sparseimage"), password="offline test",
                           projects=list(map(str, projects)))
            main.dispatch("backup", request, home=old, log=lambda _: None)
            marker = new / ".codex" / "local"
            script = (
                "import os,sys,runpy; from pathlib import Path; "
                "assert Path.home() == Path(sys.argv.pop(1)); "
                "sys.path.insert(0,str(Path(sys.argv[1]).parent)); "
                "import profiles; profiles.sync_required=lambda _: []; "
                "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')"
            )
            def review(reply, change=False):
                cmd = [sys.executable, "-IBu", "-c", script, str(new), main.__file__, "review_restore"]
                with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                    try:
                        child.stdin.write(json.dumps(request).encode() + b"\n")
                        child.stdin.flush()
                        logs = []
                        for line in child.stdout:
                            obj = json.loads(line)
                            if "review" in obj:
                                self.assertIn(str(new / ".codex"), obj["review"])
                                self.assertIn(str(new / "Documents" / "项目10"), obj["review"])
                                break
                            logs.append(obj.get("log"))
                        else:
                            self.fail("未收到恢复预览")
                        self.assertEqual(logs.count("以只读模式打开加密迁移包"), 1)
                        self.assertFalse(profiles.state_dir(new).exists())
                        if change:
                            put(marker, "keep")
                        output, _ = child.communicate(reply, timeout=60)
                        self.assertNotIn("以只读模式打开加密迁移包", output.decode())
                        return json.loads(output.splitlines()[-1])
                    finally:
                        if child.poll() is None:
                            child.stdin.close()
                            child.wait(timeout=30)

            for reply in (b"", b"yes\n"):
                self.assertTrue(review(reply)["cancelled"])
                self.assertEqual(list(new.iterdir()), [])
            denied = review(b"RESTORE\n", change=True)
            self.assertFalse(denied["ok"])
            self.assertIn(str(marker.parent), denied["error"])
            self.assertEqual(marker.read_text(), "keep")
            self.assertFalse(profiles.state_dir(new).exists())
            marker.unlink()
            marker.parent.rmdir()
            restored = review(b"RESTORE\n")
            self.assertTrue(restored["ok"], restored)
            self.assertTrue((new / ".codex/state_5.sqlite").is_file())
            for project in projects:
                self.assertEqual((new / "Documents" / project.name / "example").read_text(), project.name)

    def test_two_homes_encrypted_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="e2e-") as folder, contextlib.ExitStack() as stack:
            # The production mapper intentionally consults these environment overrides.
            # Remove them locally so a developer's actual data home can never be selected.
            for key in ("CODEX_HOME", "CODEX_SQLITE_HOME"):
                previous = os.environ.pop(key, None)
                if previous is not None:
                    stack.callback(os.environ.__setitem__, key, previous)
            base = Path(folder).resolve()
            old, new = base / "old-shortname", base / "new-user"
            cx_source, ag_source = fixture(old, "old-Mac")
            cx_dest, ag_dest = fixture(new, "new-Mac")
            active = next((cx_source / "sessions").rglob("*.jsonl"))
            active.rename(active.with_name(active.name.replace("rollout-", "rollout-2026-12-01T10-20-30-")))
            compressed = cx_source / "archived_sessions/rollout-2026-11-21T12-30-00-00000000-0000-4000-8000-000000000003.jsonl.zst"
            put(compressed, b"\x28\xb5\x2f\xfd\x20\x03\x19\x00\x00{}\n")
            source_cx, source_ag = fingerprints(cx_source), fingerprints(ag_source)
            sqlite_times = {p.name: p.stat().st_mtime_ns for p in cx_source.glob("state_5.sqlite*")}
            before_cx, before_ag = fingerprints(cx_dest), fingerprints(ag_dest)
            imported = old / "其他项目/实验"
            put(imported / "project.yaml", "project: integration-test")
            imported.chmod(0o2775)
            (old / "Documents/Codex/项目 A").chmod(0o2775)
            fake = old / "Applications/Synthetic.app"
            put(fake / "Contents/fixture.txt", "packaged-application")
            stack.enter_context(mock.patch.object(profiles, "_installed",
                return_value=({"bundle_codex": fake},
                              {"bundle_codex": {"name": "Codex.app", "version": "test",
                                                "architectures": [], "minimum_os": "13"}})))
            stack.enter_context(mock.patch.object(profiles, "sync_required", return_value=[]))
            # main.scan imported the same function by name.
            stack.enter_context(mock.patch.object(main, "sync_required", return_value=[]))
            logs = []
            def run(action, home, **req):
                return main.dispatch(action, req, home=home, log=logs.append)
            image = str(base / "加密备份.sparseimage")
            alternate = str(base / "另一份.sparseimage")
            shared = dict(image=image, password="离线 test phrase", projects=[str(imported)])
            scan = run("scan", old, **shared)["summary"]
            self.assertIn(str(cx_source), scan)
            self.assertIn("归档记录：JSONL 1 个，JSONL.ZST 1 个", scan)
            self.assertIn("已保存", run("backup", old, **shared)["summary"])
            self.assertEqual(fingerprints(cx_source), source_cx)
            self.assertEqual(fingerprints(ag_source), source_ag)
            self.assertEqual(sqlite_times, {p.name: p.stat().st_mtime_ns for p in cx_source.glob("state_5.sqlite*")})
            with self.assertRaises(ImageError):
                run("verify", new, image=image, password="wrong passphrase")
            verified = run("verify", new, **shared)["summary"]
            for text in ("归档 JSONL 1", "会话索引 2 条", "会话 DB/PB 文件 2 个", "文字记录 1", "会话摘要 1 条"):
                self.assertIn(text, verified)
            preview = run("preview", new, **shared)
            token = preview["preview_token"]
            self.assertEqual(len(token), 64)
            self.assertIn(str(cx_dest), preview["summary"])
            self.assertIn(str(old), preview["summary"])
            self.assertIn("保留现有内容", preview["summary"])
            self.assertIn("预计调整", preview["summary"])
            for consent, approval in [(False, token), (True, "0"*64)]:
                with self.assertRaisesRegex(ValueError, "预览"):
                    run("restore", new, **shared, allow_replace=consent, preview_token=approval)
            # A backup of another valid dataset must not accept the first image's preview.
            change = cx_source / "attachments/alternate-only.txt"
            put(change, "different manifest")
            run("backup", old, **dict(shared, image=alternate))
            change.unlink()
            with self.assertRaisesRegex(ValueError, "预览"):
                run("restore", new, **dict(shared, image=alternate), allow_replace=True, preview_token=token)
            self.assertEqual(fingerprints(cx_dest), before_cx)
            self.assertEqual(fingerprints(ag_dest), before_ag)
            # A target changed since preview invalidates it even with the same image.
            marker = cx_dest / "appeared-after-preview"
            put(marker, "changed")
            with self.assertRaisesRegex(ValueError, "预览"):
                run("restore", new, **shared, allow_replace=True, preview_token=token)
            marker.unlink()
            token = run("preview", new, **shared)["preview_token"]
            with mock.patch.object(main.PathPlan, "check", side_effect=ValueError("invalid relocated path")):
                with self.assertRaisesRegex(ValueError, "invalid relocated path"):
                    run("restore", new, **shared, allow_replace=True, preview_token=token)
            self.assertEqual(fingerprints(cx_dest), before_cx)
            self.assertEqual(fingerprints(ag_dest), before_ag)
            self.assertEqual(run("status", new)["reports"][0]["status"], "已回滚")
            token = run("preview", new, **shared)["preview_token"]
            restored = run("restore", new, **shared, allow_replace=True, preview_token=token)
            self.assertIn("已完成", restored["summary"])
            def non_index(files):
                return {name: digest for name, digest in files.items() if not name.startswith("state_5.sqlite")}
            self.assertEqual(non_index(fingerprints(cx_dest)), non_index(source_cx))
            self.assertEqual(values(cx_dest / "state_5.sqlite", "SELECT DISTINCT cwd FROM threads"),
                             [(str(new / "Documents/Codex"),)])
            self.assertEqual(fingerprints(ag_dest), source_ag)
            self.assertEqual(values(cx_dest / "state_5.sqlite", "SELECT archived FROM threads ORDER BY archived"), [(0,), (1,)])
            self.assertEqual(values(next((ag_dest / "conversations").glob("*.db")), "SELECT content FROM steps"),
                             [("old-Mac-antigravity-turn",)])
            record = list_restores(profiles.state_dir(new))[0]
            report = run("status", new)["reports"][0]
            self.assertTrue(report["editable"])
            self.assertTrue(report["source"] <= report["image"] <= report["target"])
            self.assertIn("2026-12-01 10:20:30", report["samples"]["recent"])
            self.assertIn("2026-11-21 12:30:00", report["samples"]["archived"])
            self.assertTrue(any("项目目录 2 条" in note for note in report["notes"]))
            for label in ("常规会话记录文件（JSONL）", "归档会话记录文件（JSONL）", "归档压缩记录（JSONL.ZST）", "附件目录中的普通文件"):
                row = next(r for r in report["rows"] if r["app"] == "Codex" and r["label"] == label)
                self.assertEqual([row[k] for k in ("source", "image", "target")], [1, 1, 1])
            self.assertFalse(any(r["app"] == "Antigravity" and "附件" in r["label"] for r in report["rows"]))
            serialized = json.dumps(report, ensure_ascii=False)
            for private in ("图表.bin", "old-Mac", str(old), shared["password"], "00000000-0000-4000"):
                self.assertNotIn(private, serialized)
            check_args = dict(transaction_id=report["id"], revision=0,
                              checks={"recent": "passed", "archived": "na", "attachment": "issue"})
            self.assertEqual(run("save_acceptance", new, **check_args)["reports"][0]["revision"], 1)
            with self.assertRaisesRegex(RestoreError, "已更新"):
                run("save_acceptance", new, **check_args)
            # A fresh interpreter simulates relaunch without pointing HOME at real data.
            restart = subprocess.run([sys.executable, "-IB", "-c",
                "import json,sys; sys.path.insert(0,sys.argv[1]); import main; "
                "print(json.dumps(main.dispatch('status',{},home=sys.argv[2])['reports'][0]))",
                str(Path(main.__file__).parent), str(new)], check=True, capture_output=True)
            self.assertEqual(json.loads(restart.stdout)["checks"], check_args["checks"])
            self.assertEqual(fingerprints(Path(record["backup_paths"]["codex_home"])), before_cx)
            self.assertEqual(fingerprints(Path(record["backup_paths"]["ag_app"])), before_ag)
            self.assertEqual((new / "Applications/Codex.app/Contents/fixture.txt").read_text(),
                             "packaged-application")
            project = next((new / "Documents/迁入项目").glob("实验-*/project.yaml"))
            self.assertEqual(project.read_text(), "project: integration-test")
            self.assertEqual(project.parent.stat().st_mode & 0o7777, 0o2775)
            self.assertEqual((new / "Documents/Codex/项目 A").stat().st_mode & 0o7777, 0o2775)
            put(cx_dest / "sessions/new-after-restore.jsonl", '{"text":"added later"}\n')
            self.assertIn("已完成", run("status", new)["summary"])
            self.assertIn("已恢复", run("undo", new)["summary"])
            self.assertEqual(fingerprints(cx_dest), before_cx)
            self.assertEqual(fingerprints(ag_dest), before_ag)
            record = list_restores(profiles.state_dir(new))[0]
            self.assertTrue((Path(record["preserved_paths"]["codex_home"]) /
                             "sessions/new-after-restore.jsonl").exists())
            self.assertIn("已撤销", run("status", new)["summary"])
            historical = run("status", new)["reports"][0]
            self.assertEqual(historical["checks"], check_args["checks"])
            self.assertFalse(historical["editable"])
            with self.assertRaises(RestoreError):
                run("save_acceptance", new, **dict(check_args, revision=1))
            self.assertIn("没有", run("recover", new)["summary"])
            self.assertEqual(fingerprints(cx_source), source_cx)
            self.assertEqual(fingerprints(ag_source), source_ag)


if __name__ == "__main__":
    unittest.main(verbosity=2)
