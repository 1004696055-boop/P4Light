import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from cache_store import CacheStore, RESIDUE


class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'app'
        self.temp = Path(tmp.name) / 'temp'
        self.store = CacheStore(self.root, self.temp)

    def file(self, path, size=11):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b'x' * size)
        return path

    def test_clear_and_limit_only_generated_files_oldest_first(self):
        keep = [self.file(self.root / name) for name in ('settings.json', 'appearance.ini', 'popo-contacts.sqlite3',
                'issue-history.sqlite3', 'issue-history.sqlite3-wal', 'p4tickets.txt', 'thumbs/notes.jpg',
                'cards/1.card', 'folders/user.json', 'thumbs/sub/' + '1'*64 + '.jpg')]
        old = self.file(self.root / 'thumbs' / ('a'*64 + '.jpg'), 10)
        self.file(self.root / 'cards' / ('2'*64 + '.card'), 15)
        self.file(self.root / 'folders' / ('b'*64 + '.json'), 5)
        self.file(self.root / 'root.json', 8)
        os.utime(old, (10, 10))
        self.assertEqual(list(self.store.sweep()[0].values()), [10, 15, 13, 0])
        sizes, freed, failed = self.store.sweep(28)
        self.assertEqual((sum(sizes.values()), freed, failed), (28, 10, 0))
        self.assertFalse(old.exists())
        self.assertEqual(self.store.sweep(clear=True)[1:], (28, 0))
        self.assertTrue(all(f.read_bytes() == b'x'*11 for f in keep))
        self.assertEqual(sum(self.store.sweep()[0].values()), 0)

    def test_clipboard_cleanup_only_owns_exported_files(self):
        child = subprocess.Popen([sys.executable, '-c', 'pass'], creationflags=subprocess.CREATE_NO_WINDOW)
        child.wait()
        folder = self.temp / f'p4light-clipboard-{child.pid}-abcde123'
        export = self.file(folder / '资料.txt')
        self.store.sweep(cleanup=True)
        self.assertTrue(export.exists())
        manifest = folder / '.p4light-files'
        manifest.write_text('不同文件.txt', encoding='utf-8')
        self.store.sweep(cleanup=True)
        self.assertTrue(export.exists())
        manifest.write_text(export.name, encoding='utf-8')
        self.store.sweep(cleanup=True)
        self.assertFalse(folder.exists())

    def test_crash_recovery_skips_active_unknown_and_recent_legacy(self):
        child = subprocess.Popen([sys.executable, '-c', 'pass'], creationflags=subprocess.CREATE_NO_WINDOW)
        child.wait()
        pid = child.pid
        dead = [self.file(self.temp / f'p4light-{kind}-{pid}-abcdef12' / name) for kind, name in
                [('revision','稿.psd'), ('source','稿.psb'), ('message','message.txt'), ('upload','version-1.jpg')]]
        dead.append(self.file(self.root / 'thumbs' / ('c'*64 + f'.{pid}-abcdefgh.tmp')))
        legacy = self.file(self.temp / 'p4light-revision-aaa22222' / '旧.psd')
        past = time.time()-90000
        for path in (legacy, legacy.parent):
            os.utime(path, (past, past))
        keep = [self.file(self.temp / name / 'x.psd') for name in (f'p4light-revision-{os.getpid()}-abcdefgh',
                'p4light-revision-12345678', 'p4light-test-abcdefgh', 'p4light-source-other')]
        keep += [self.file(self.temp / f'p4light-helper-{pid}-abcdefgh' / 'issue-history.sqlite3'),
                 self.file(self.root / 'folders' / ('a'*64 + f'.{os.getpid()}.tmp'))]
        self.assertEqual(self.store.sweep()[0][RESIDUE], 66)
        self.assertEqual(self.store.sweep(cleanup=True)[1:], (66, 0))
        self.assertTrue(all(not path.exists() for path in dead+[legacy]))
        self.assertFalse(legacy.parent.exists())
        self.store.sweep(clear=True)
        self.assertTrue(all(path.exists() for path in keep))
