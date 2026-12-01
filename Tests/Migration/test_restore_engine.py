import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Resources" / "Backend"))
import archive_engine as arch
import restore_engine as re


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.base = Path(self.scratch.name).resolve()
        self.state = self.base / 'transaction-state'
        self.targets = {'one': self.base/'dest'/'one', 'two': self.base/'dest'/'two'}
        roots = {}
        for key, dest in self.targets.items():
            root = self.base / 'sources' / key
            root.mkdir(parents=True)
            (root/'chat').write_text('migrated ' + key)
            (root/'project').symlink_to('../shared')
            roots[key] = root
            dest.mkdir(parents=True)
            (dest/'chat').write_text('original ' + key)
        self.archive = self.base/'data.macmigration'
        arch.create_archive(self.archive, roots, {}, log=lambda *_:None)

    def restore(self, allow=True, **kwargs):
        return re.restore_archive(self.archive, self.targets, self.state,
                                  allow_replace=allow, log=lambda *_:None, **kwargs)

    def original(self):
        for key, dest in self.targets.items():
            self.assertEqual((dest/'chat').read_text(), 'original ' + key)

    def test_refusal(self):
        preview = re.preview_restore(self.archive, self.targets, self.state, log=lambda *_:None)
        self.assertEqual(set(preview['conflicts']), {'one', 'two'})
        with self.assertRaises(re.RestoreError):
            self.restore(False)
        self.original()

    def test_restore_and_undo_preserves_post_restore_chats(self):
        result = self.restore()
        for key, dest in self.targets.items():
            self.assertEqual((Path(result['backup_paths'][key])/'chat').read_text(), 'original ' + key)
            self.assertEqual((dest/'chat').read_text(), 'migrated ' + key)
            self.assertEqual(os.readlink(dest/'project'), '../shared')
            (dest/'chat').write_text('fresh message')
        undone = re.undo_restore(result['transaction_id'], self.targets, self.state, log=lambda *_:None)
        self.original()
        for key in self.targets:
            self.assertEqual((Path(undone['preserved_paths'][key])/'chat').read_text(), 'fresh message')
        self.assertEqual(re.list_restores(self.state)[0]['status'], 'undone')

    def test_verification_failure_rolls_back(self):
        check = re.verify_tree
        def fail_on_installed(path, entries):
            if path == self.targets['one']:
                raise RuntimeError('simulated checksum failure')
            check(path, entries)
        with mock.patch.object(re, 'verify_tree', fail_on_installed):
            with self.assertRaisesRegex(RuntimeError, 'simulated checksum failure'):
                self.restore()
        self.original()
        self.assertEqual(re.list_restores(self.state)[0]['status'], 'aborted')

    def test_killed_process_during_switch_or_undo(self):
        move = re._move
        def crash_after_first_rename(source, dest):
            move(source, dest)
            os._exit(42)
        pid = os.fork()
        if pid == 0:
            with mock.patch.object(re, '_move', crash_after_first_rename):
                self.restore()
            os._exit(3)
        self.assertEqual(os.waitpid(pid, 0)[1] >> 8, 42)
        self.assertEqual(len(re.recover_pending(self.targets, self.state, log=lambda *_:None)), 1)
        self.original()
        result = self.restore()
        (self.targets['two']/'new').write_text('later')
        pid = os.fork()
        if pid == 0:
            with mock.patch.object(re, '_move', crash_after_first_rename):
                re.undo_restore(result['transaction_id'], self.targets, self.state, log=lambda *_:None)
            os._exit(3)
        self.assertEqual(os.waitpid(pid, 0)[1] >> 8, 42)
        self.assertEqual(len(re.recover_pending(self.targets, self.state, log=lambda *_:None)), 1)
        self.original()
        self.assertEqual((Path(re.list_restores(self.state)[0]['preserved_paths']['two'])/'new').read_text(), 'later')

    def test_overlap_and_symlink_parent_refused(self):
        for invalid in [self.archive, self.targets['two']/'nested', self.state/'nested']:
            with self.assertRaises(re.RestoreError):
                re.restore_archive(self.archive, dict(self.targets, one=invalid), self.state,
                                   allow_replace=True, log=lambda *_:None)
        alias = self.base/'linked'
        alias.symlink_to(self.targets['one'].parent, target_is_directory=True)
        with self.assertRaises(re.RestoreError):
            re.restore_archive(self.archive, dict(self.targets, one=alias/'one'),
                               self.state, allow_replace=True, log=lambda *_:None)
        self.original()

    def test_clean_target_and_undo_without_prior_root(self):
        fresh = {key: self.base/'fresh'/key for key in self.targets}
        result = re.restore_archive(self.archive, fresh, self.state, log=lambda *_:None)
        self.assertEqual(result['backup_paths'], {})
        outcome = re.undo_restore(result['transaction_id'], fresh, self.state, log=lambda *_:None)
        self.assertTrue(all(not p.exists() for p in fresh.values()))
        self.assertTrue(all(Path(p).is_dir() for p in outcome['preserved_paths'].values()))

    def test_before_commit_blocked(self):
        def stop():
            raise RuntimeError('app was launched')
        with self.assertRaisesRegex(RuntimeError, 'app was launched'):
            self.restore(before_commit=stop)
        self.original()
        self.assertEqual(re.list_restores(self.state)[0]['status'], 'aborted')

    def test_nested_recovery_must_run_newest_first(self):
        first = self.restore()
        second = self.restore()
        with self.assertRaises(re.RestoreError):
            re.undo_restore(first['transaction_id'], self.targets, self.state, log=lambda *_:None)
        for result in (second, first):
            re.undo_restore(result['transaction_id'], self.targets, self.state, log=lambda *_:None)
        self.original()


if __name__ == '__main__':
    unittest.main(verbosity=2)
