import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
import archive_engine as engine


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.src = self.base / "src"
        self.src.mkdir()
        self.file = self.src / "会话🌿.jsonl"
        self.file.write_bytes('{"example": "line"}\n'.encode())
        self.file.chmod(0o600)
        (self.src / "空文件").touch()
        (self.src / "空目录").mkdir()
        (self.src / "link.jsonl").symlink_to(self.file.name)
        (self.src / "dangling").symlink_to("/nonexistent-away")
        os.link(self.file, self.src / "hardlink")
        self.archive = self.base / "迁移.macmigration"

    def tearDown(self):
        self.tmp.cleanup()

    def pack(self):
        return engine.create_archive(self.archive, {"codex": self.src}, {"count": 1}, log=lambda _:None)

    def mutate_manifest(self, transform):
        path = self.archive / "manifest.json"
        data = json.loads(path.read_bytes())
        transform(data)
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        (self.archive / "complete.sha256").write_text(hashlib.sha256(raw).hexdigest()+"\n")

    def test_success_metatdata_and_roundtrip(self):
        subprocess.run(["/usr/bin/xattr", "-w", "com.example.migrationcheck", "fixture", self.file], check=True)
        self.assertEqual(self.pack(), self.archive)
        manifest = engine.verify_archive(self.archive, log=lambda _:None)
        copy = self.base / "restored"
        engine.copy_tree(self.archive / "payload" / "codex", copy)
        engine.verify_tree(copy, manifest["roots"]["codex"])
        self.assertEqual((copy/self.file.name).read_bytes(), self.file.read_bytes())
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), stat.S_IMODE(self.src.stat().st_mode))
        self.assertEqual(os.readlink(copy / "dangling"), "/nonexistent-away")
        self.assertEqual((copy/"hardlink").stat().st_ino, (copy/self.file.name).stat().st_ino)
        xattr = subprocess.check_output(["/usr/bin/xattr", "-p", "com.example.migrationcheck", copy/self.file.name])
        self.assertEqual(xattr.strip(), b"fixture")

    def test_socket_exclusion_and_callback(self):
        import socket
        endpoint = self.src / "link.sock"
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(endpoint))
            def count(roots, metadata):
                self.assertFalse((roots["codex"]/"link.sock").exists())
                metadata["history"] = {"codex":1}
            engine.create_archive(self.archive, {"codex":self.src}, {}, log=lambda _:None,
                                  skip_sockets=True, before_seal=count)
            meta = engine.verify_archive(self.archive, log=lambda _:None)["metadata"]
            self.assertEqual(meta["skipped_sockets"], {"codex":["link.sock"]})
            self.assertEqual(meta["history"], {"codex":1})

    def test_socket_exclusion_doesnt_mask_unrelated_errors(self):
        import socket
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.src / "allowed.sock"))
            command = subprocess.CompletedProcess([],1,b"",b"ditto: bad: Permission denied\n")
            with patch.object(engine.subprocess, "run", return_value=command):
                with self.assertRaises(engine.ArchiveError):
                    engine.create_archive(self.archive, {"codex":self.src}, {}, log=lambda _:None,
                                          skip_sockets=True)
        os.mkfifo(self.src/"fifo")
        with self.assertRaises(engine.ArchiveError):
            engine.create_archive(self.archive, {"codex":self.src}, {}, log=lambda _:None,
                                  skip_sockets=True)

    def test_single_file(self):
        engine.create_archive(self.archive, {"file":self.file}, {}, log=lambda _:None)
        manifest = engine.verify_archive(self.archive, log=lambda _:None)
        self.assertEqual(len(manifest["roots"]["file"]), 1)

    def test_setgid_repair_is_limited_to_newly_copied_directories(self):
        directory = self.src / "protocol"
        directory.mkdir()
        directory.chmod(0o2775)
        (directory / "keep").write_bytes(b"data")
        expected = engine.scan_tree(self.src)
        copied = self.base / "copy"
        engine.copy_tree(self.src, copied)
        target = copied / "protocol"
        target.chmod(0o775)
        with self.assertRaisesRegex(engine.ArchiveError, "2775.*0775"):
            engine.verify_tree(copied, expected)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o775)
        engine.verify_staged_copy(copied, expected)
        engine.verify_tree(copied, expected)
        target.chmod(0o700)
        with self.assertRaisesRegex(engine.ArchiveError, "2775.*0700"):
            engine.verify_staged_copy(copied, expected)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)
        target.chmod(0o775)
        (target / "keep").write_bytes(b"edit")
        with self.assertRaisesRegex(engine.ArchiveError, "SHA-256"):
            engine.verify_staged_copy(copied, expected)
        engine.verify_tree(self.src, expected)

    def test_fast_staging_uses_only_metadata(self):
        self.pack()
        root = self.archive / "payload" / "codex"
        file = root / self.file.name
        with patch.object(engine, "_filehash", side_effect=AssertionError("read file body")):
            entries = engine.read_manifest(self.archive)["roots"]["codex"]
            file.write_bytes(b"X" * file.stat().st_size)
            engine.verify_staged_copy(root, entries, metadata_only=True)
            file.write_bytes(b"short")
            with self.assertRaisesRegex(engine.ArchiveError, "大小"):
                engine.verify_staged_copy(root, entries, metadata_only=True)
            file.write_bytes(self.file.read_bytes())
            (root / "link.jsonl").unlink()
            (root / "link.jsonl").symlink_to("/other")
            with self.assertRaisesRegex(engine.ArchiveError, "链接"):
                engine.verify_staged_copy(root, entries, metadata_only=True)
            (self.archive / "complete.sha256").write_bytes(b"invalid")
            with self.assertRaisesRegex(engine.ArchiveError, "完整性"):
                engine.read_manifest(self.archive)

    def test_corrupt_same_length(self):
        self.pack()
        p = self.archive / "payload" / "codex" / self.file.name
        p.write_bytes(b"X"*p.stat().st_size)
        with self.assertRaises(engine.ArchiveError):
            engine.verify_archive(self.archive)

    def test_control_symlink(self):
        self.pack()
        real = self.archive / "manifest.json"
        moved = self.base / "manifest.json"
        real.rename(moved); real.symlink_to(moved)
        with self.assertRaises(engine.ArchiveError):
            engine.verify_archive(self.archive)

    def test_invalid_id(self):
        self.pack()
        self.mutate_manifest(lambda data: data["roots"].update({"../../outside":[]}))
        with self.assertRaises(engine.ArchiveError):
            engine.verify_archive(self.archive)

    def test_unsupported(self):
        self.pack()
        self.mutate_manifest(lambda data: data.update(version=8))
        with self.assertRaises(engine.ArchiveError):
            engine.verify_archive(self.archive)

    def test_unfinished(self):
        self.pack()
        (self.archive / "complete.sha256").unlink()
        with self.assertRaises(engine.ArchiveError):
            engine.verify_archive(self.archive)

    def test_symlink_root(self):
        alias = self.base / "alias"; alias.symlink_to(self.src, target_is_directory=True)
        with self.assertRaises(engine.ArchiveError):
            engine.create_archive(self.archive, {"codex":alias}, {})

    def test_stale_source(self):
        original = engine.copy_tree
        def changed(src, dest):
            original(src, dest)
            self.file.write_bytes(b"different")
        with patch.object(engine, "copy_tree", changed), self.assertRaises(engine.ArchiveError):
            self.pack()
        self.assertFalse(self.archive.exists())
        self.assertFalse(list(self.base.glob(".migration-incomplete-*")))

    def test_atomic_noreplace(self):
        def log(message):
            if message.startswith("复核源数据"):
                self.archive.mkdir()
        with self.assertRaises(FileExistsError):
            engine.create_archive(self.archive, {"codex":self.src}, {}, log=log)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_existing_no_clobber(self):
        self.archive.write_text("keep")
        with self.assertRaises(engine.ArchiveError):
            self.pack()
        self.assertEqual(self.archive.read_text(), "keep")

    def test_prohibit_recursive_copy_and_fifo(self):
        with self.assertRaises(engine.ArchiveError):
            engine.create_archive(self.src / "recursive", {"codex":self.src}, {})
        os.mkfifo(self.src / "fifo")
        with self.assertRaises(engine.ArchiveError):
            self.pack()
        self.assertFalse(self.archive.exists())

if __name__ == "__main__":
    unittest.main()
