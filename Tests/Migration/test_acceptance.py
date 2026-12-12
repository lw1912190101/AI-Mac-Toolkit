"""Synthetic evidence, compatibility, and a transaction that fails its final checks."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
import acceptance
import main
import profiles
from archive_engine import create_archive
from history_check import inspect_history
from image_store import INNER, new_image
from restore_engine import RestoreError
from test_end_to_end import fixture, fingerprints


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "old"
        self.target = self.base / "new"
        self.cx, self.ag = fixture(self.source, "fixture-src")
        self.roots = {"codex_home": self.cx, "ag_app": self.ag}
        self.quiet = lambda _: None

    def test_counts_optional_directories_and_links(self):
        (self.ag / "attachments").mkdir()
        (self.ag / "attachments/link").symlink_to(self.cx / "attachments", target_is_directory=True)
        explicit = self.ag / "brain/conversation/attachments"
        explicit.mkdir(parents=True)
        (explicit / "test.png").write_bytes(b"fake")
        hist = inspect_history(self.roots, self.quiet)
        stage = acceptance.measure(self.roots, hist)
        self.assertEqual(stage["counts"]["ag_app"]["attachments"], 1)
        self.assertEqual(stage["counts"]["codex_home"]["archived_threads"], 1)
        self.assertEqual(stage["counts"]["ag_app"]["summary_rows"], 1)
        source = {"source_evidence": {"version": 1, "stage": stage}}
        self.assertEqual(acceptance.check_source(source, stage), stage)
        (explicit / "test.png").unlink()
        updated = acceptance.measure(self.roots, hist)
        self.assertEqual(updated["counts"]["ag_app"]["attachments"], 0)
        with self.assertRaisesRegex(ValueError, "不一致"):
            acceptance.check_source(source, updated)
        self.assertIsNone(acceptance.check_source({}, updated))

    def test_multiple_state_dbs_report_rows_without_implying_unique_chats(self):
        hist = inspect_history(self.roots, self.quiet)
        dbs = hist["codex_home"]["databases"]
        dbs["state_4.sqlite"] = dbs["state_5.sqlite"]
        stage = acceptance.measure(self.roots, hist)
        self.assertEqual(stage["counts"]["codex_home"]["threads"], 4)
        self.assertEqual(stage["counts"]["codex_home"]["archived_threads"], 2)
        self.assertEqual(stage["counts"]["codex_home"]["active_logs"], 1)
        report = acceptance.report_for_image({}, stage, stage)
        self.assertTrue(any("不同数据库" in line for line in acceptance.coverage(report)))

    def test_samples_ignore_invalid_dates_and_unknown_names(self):
        folder = self.cx / "archived_sessions"
        for timestamp, suffix in (("2026-03-05T13-10-09", "00000001"), ("2026-03-06T15-10-09", "00000003"),
                                  ("2026-13-99T15-10-09", "00000004")):
            (folder / f"rollout-{timestamp}-00000000-0000-4000-8000-0000{suffix}.jsonl").touch()
        examples = acceptance.sample_chats(self.cx)
        self.assertNotIn("recent", examples)
        self.assertIn("2026-03-06 15:10:09", examples["archived"])
        self.assertTrue(examples["archived"].endswith("00000003"))
        self.assertEqual(acceptance.sample_chats(None), {})

    def test_legacy_image_and_unverified_target_rollback(self):
        # v1.1 saved profile_version=1 and history measured on the copied payload.
        # Build that exact format, deliberately supplying no independent source report.
        env = {k: v for k, v in os.environ.items() if k not in {"CODEX_HOME", "CODEX_SQLITE_HOME"}}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(profiles, "sync_required", return_value=[]):
            image = self.base / "legacy.sparseimage"
            phrase = "synthetic test image password"
            meta = {"profile_version": 1, "source_home": str(self.source), "source_arch": "test", "omissions": []}
            def seal(payload, info):
                info["history"] = inspect_history(payload, self.quiet)
                for folder in ("sessions", "archived_sessions"):
                    del info["history"]["codex_home"][folder]["compressed"]
            with new_image(image, 4096, phrase, self.quiet) as mount:
                create_archive(mount / INNER, self.roots, meta, log=self.quiet, before_seal=seal)
            target_cx, _ = fixture(self.target, "fixture-new")
            prior = fingerprints(target_cx)
            req = dict(image=str(image), password=phrase)
            def run(action, **extra):
                return main.dispatch(action, dict(req, **extra), home=self.target, log=self.quiet)
            self.assertIn("未保存独立的源机计数", run("verify")["summary"])
            token = run("preview")["preview_token"]
            original_measure = acceptance.measure
            def different_target(paths, history):
                stage = original_measure(paths, history)
                if paths.get("codex_home") == target_cx:
                    stage["counts"]["codex_home"]["attachments"] += 1
                return stage
            with mock.patch.object(acceptance, "measure", side_effect=different_target):
                with self.assertRaisesRegex(ValueError, "与已核验映像不符"):
                    run("restore", allow_replace=True, preview_token=token)
            self.assertEqual(fingerprints(target_cx), prior)
            failed = run("status")["reports"][0]
            self.assertEqual(failed["status"], "已回滚")
            self.assertIsNone(failed["target"])
            self.assertTrue(all(r["target"] is None for r in failed["rows"]))
            self.assertFalse(failed["editable"])
            checks = dict(recent="passed", archived="passed", attachment="passed")
            with self.assertRaises(RestoreError):
                run("save_acceptance", transaction_id=failed["id"], revision=0, checks=checks)
            for _ in range(2):
                token = run("preview")["preview_token"]
                run("restore", allow_replace=True, preview_token=token)
            newest, previous, _ = run("status")["reports"]
            self.assertTrue(newest["editable"])
            self.assertFalse(previous["editable"])
            self.assertIsNone(newest["source"])
            self.assertTrue(all(r["source"] is None and r["image"] == r["target"] for r in newest["rows"]))
            with self.assertRaises(RestoreError):
                run("save_acceptance", transaction_id=previous["id"], revision=0, checks=checks)

    def test_pre_report_journal_has_no_manufactured_evidence(self):
        ordinary = {"transaction_id": "legacy", "created": 1, "status": "committed"}
        display = acceptance.presentation(ordinary)
        self.assertFalse(display["editable"])
        self.assertFalse(display["rows"])
        self.assertIn("未保存验收报告", display["notes"][0])


if __name__ == "__main__":
    unittest.main()
