import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
from project_paths import project_targets, project_target_from_journal


def key(raw):
    return "project_" + hashlib.sha256(os.fsencode(raw)).hexdigest()[:16]


class ProjectPaths(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name).resolve() / "新账户"
        self.home.mkdir()
        self.old = Path("/Users/源账户")
    def tearDown(self):
        self.temp.cleanup()
    def plan(self,*projects):
        extras = {key(str(x)):str(x) for x in projects}
        meta = {"source_home": str(self.old), "extra_projects":extras.copy(), "source_paths":extras.copy()}
        return project_targets(self.home,meta,["codex_home",*extras])
    def test_mirror_and_journal(self):
        for base in ("Documents","Desktop","Projects","Developer","Code","src"):
            src = self.old / base / "研究" / "Project 🌱"
            ident = key(src)
            dest = self.home / base / "研究" / "Project 🌱"
            self.assertEqual(self.plan(src),{ident:dest})
            self.assertEqual(project_target_from_journal(self.home, ident, str(dest)), dest)
            self.assertFalse(dest.exists())

    def test_external_and_unsuitable(self):
        for src in (Path("/Volumes/盘A/研究"),self.old / "Downloads" / "研究",
                    self.old/"研究",self.old/"Library/我的项目",
                    self.old/"Code"/".隐藏目录"/"项目"):
            dest = self.plan(src)[key(src)]
            self.assertEqual(dest, self.home/"Documents/迁入项目"/(src.name+"-"+key(src)[8:]))
            self.assertEqual(project_target_from_journal(self.home,key(src),dest),dest)
        a,b = Path("/Volumes/A/same"),Path("/Volumes/B/same")
        self.assertEqual(len(set(self.plan(a,b).values())),2)

    def test_spoofed_ids_and_metadata(self):
        src = self.old/"Projects/x"; fake="project_"+"1"*16
        for name,extras,listed in [(fake,{fake:str(src)},{fake:str(src)}),
                (key(src),{},{}), (key(src),{key(src):str(src)},{key(src):"/changed"}),
                ("project_BAD",{"project_BAD":str(src)},{"project_BAD":str(src)})]:
            with self.subTest(id=name),self.assertRaises(ValueError):
                project_targets(self.home,{"source_home":str(self.old),"extra_projects":extras,
                                "source_paths":listed},[name])
        self.assertEqual(project_targets(self.home,{},["codex_home"]),{})
        with self.assertRaises(ValueError):
            project_targets(self.home,{"source_home":str(self.old),
                "extra_projects":{key(src):str(src)},
                "source_paths":{key(src):str(src),"codex_home":str(src/"custom-data")}},
                ["codex_home",key(src)])

    def test_source_traversal_and_protected(self):
        for src in ("/",str(self.old.parent),str(self.old),str(self.old/"Developer"),
                    str(self.old/"Documents"),str(self.old/"Documents/cOdEx/session"),
                    str(self.old/"Documents/迁入项目"),"/Volumes", "/Volumes/磁盘",
                    str(self.old)+"/Projects/../.ssh", str(self.old)+"/Projects//a",
                    str(self.old)+"/Projects/a\nb", "relative"):
            with self.subTest(src=src),self.assertRaises(ValueError):
                self.plan(src)

    def test_symlink_parent(self):
        outside = Path(self.temp.name).resolve()/"elsewhere"
        outside.mkdir()
        (self.home/"Projects").symlink_to(outside)
        src = self.old/"Projects/code"
        with self.assertRaises(ValueError):
            self.plan(src)
        with self.assertRaises(ValueError):
            project_target_from_journal(self.home,key(src),self.home/"Projects/code")
        (self.home/"Documents").mkdir()
        (self.home/"Documents/迁入项目").symlink_to(outside)
        with self.assertRaises(ValueError):
            self.plan("/Volumes/Drive/hey")

    def test_bad_journal_and_overlap(self):
        ident=key(self.old/"Documents/one")
        for dest in (self.home,self.home.parent,self.home/"Desktop",self.home/".codex/abc",
                     self.home/"Documents/Codex/project",self.home/"Documents/.private",
                     self.home/"Documents/迁入项目/name-deadbeef",self.home/"Documents/迁入项目",
                     self.home/"Documents/迁入项目"/("root-"+ident[8:])/"child"):
            with self.subTest(dest=dest),self.assertRaises(ValueError):
                project_target_from_journal(self.home,ident,dest)
        for first, second in [("Code/X","code/x/y"),("Documents/é","Documents/e\u0301")]:
            with self.assertRaises(ValueError):
                self.plan(self.old/first,self.old/second)

if __name__=="__main__":
    unittest.main()
