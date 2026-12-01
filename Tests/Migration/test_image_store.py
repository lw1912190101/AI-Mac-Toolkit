import contextlib
import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
import archive_engine as ae
import image_store as im

class ImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.temp.name)
        self.src = self.base / "src"
        self.src.mkdir()
        (self.src / "会话日记.jsonl").write_text('{"test":"好"}\n')
        self.parent = self.base / "备份磁盘 测试"
        self.parent.mkdir()
        self.image = self.parent / "合成迁移.sparseimage"
        self.password = "示例-中文🔐a 密码"
        self.quiet = lambda _:None
    def tearDown(self):
        self.temp.cleanup()
    def pack(self):
        with im.new_image(self.image,13,self.password, self.quiet) as mount:
            ae.create_archive(mount / im.INNER, {"codex":self.src}, {}, log=self.quiet)

    def test_roundtrip(self):
        self.pack()
        self.assertTrue(plistlib.loads(im._run(["isencrypted",self.image,"-plist"]))["encrypted"])
        with self.assertRaises(im.ImageError):
            with im.open_image(self.image, "错误的测试密码", self.quiet):
                self.fail("wrong pass")
        with im.open_image(self.image,self.password,self.quiet) as mount:
            self.assertTrue(os.statvfs(mount).f_flag & os.ST_RDONLY)
            self.assertTrue(ae.verify_archive(mount/im.INNER, self.quiet))
            with self.assertRaises(OSError):
                (mount/"should-not-write").touch()
            with self.assertRaises(im.ImageError):
                with im.open_image(self.image, self.password,self.quiet):
                    self.fail("should refuse already attached")
            self.assertTrue(os.path.ismount(mount))
        self.assertFalse(im._attachments(self.image.resolve()))
        with self.assertRaises(im.ImageError):
            with im.new_image(self.image,13,self.password,self.quiet):
                self.fail("no clobber")

    def test_missing_inner_and_exception(self):
        with self.assertRaises(ae.ArchiveError):
            with im.new_image(self.image,0,self.password,self.quiet):
                pass
        self.assertFalse(self.image.exists())
        with self.assertRaisesRegex(RuntimeError,"abort fixture"):
            with im.new_image(self.image,0,self.password,self.quiet):
                raise RuntimeError("abort fixture")
        self.assertFalse(self.image.exists())
        self.assertFalse(list(self.base.glob(".migration-image-*")))

    def test_bad_password(self):
        with self.assertRaises(im.ImageError):
            with im.new_image(self.image,0,"",self.quiet):
                self.fail("no password")
        self.assertFalse(self.image.exists())

    def test_cleartext_refused(self):
        im._run(["create","-type","SPARSE","-fs","APFS","-size","96m",self.image])
        with self.assertRaises(im.ImageError):
            with im.open_image(self.image,self.password,self.quiet):
                self.fail("plaintext")

if __name__ == "__main__":
    unittest.main()
