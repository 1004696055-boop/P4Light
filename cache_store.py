"""Disk cache inventory. Only remove generated files; never walk a workspace or a database."""
import _winapi
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Event, Lock
import time

MB = 1024 ** 2
BROWSE = {'thumbs': ('文件缩略图', 'jpg'), 'cards': ('文件夹封面与计数', 'card'), 'folders': ('目录快照', 'json')}
RESIDUE = '异常退出残留'
HASH = r'[0-9a-f]{64}'
TEMP = re.compile(r'p4light-(revision|source|helper|upload|message|clipboard)-(?:(\d{1,10})-)?[a-z0-9_]{8}')
PICTURES = {'.psd', '.psb', '.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.bmp', '.gif', '.tga'}
changed = Event()


def temporary(kind):
    return tempfile.TemporaryDirectory(prefix=f'p4light-{kind}-{os.getpid()}-', ignore_cleanup_errors=kind == 'clipboard')


def exited(pid):
    # On Windows os.kill(pid, 0) would terminate the process. Check for a missing or signaled process.
    if not 0 < pid <= 0xffffffff:
        return False
    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
    except OSError as exc:
        return exc.winerror == 87  # Missing PID, not access denied.
    try:
        return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
    finally:
        _winapi.CloseHandle(handle)


def plain(path, directory=False):
    info = path.lstat()
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    if directory and stat.S_ISDIR(info.st_mode):
        return info
    if not directory and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return info


class CacheStore:
    def __init__(self, root, temp=None):
        self.root = root
        self.temp = temp or Path(tempfile.gettempdir())
        self.lock = Lock()

    def _leftovers(self):
        for path in self.temp.glob('p4light-*-*'):
            match = TEMP.fullmatch(path.name)
            if not match:
                continue
            kind, pid = match.groups()
            try:
                folder = plain(path, True)
                if not folder or (pid and not exited(int(pid))):
                    continue
                files = [(f, plain(f)) for f in path.iterdir()]
                if any(not info for _, info in files):
                    continue
                if kind in ('revision', 'source', 'helper'):
                    if len(files) > 1 or any(f.suffix.lower() not in PICTURES for f, _ in files):
                        continue
                    # Pre-v19 exports had no PID. Leave recent or ambiguous directories alone.
                    if not pid and (not files or time.time() - max(folder.st_mtime, files[0][1].st_mtime) < 86400):
                        continue
                elif kind == 'clipboard':
                    # Only remove exported filenames listed by this instance. Never follow a subtree.
                    manifest = path / '.p4light-files'
                    if not pid or not any(f == manifest for f, _ in files) or manifest.stat().st_size > 1024 * 1024:
                        continue
                    names = set(manifest.read_text(encoding='utf-8', errors='replace').splitlines())
                    if any(f != manifest and f.name not in names for f, _ in files):
                        continue
                elif not pid or any(f.name not in ('response.json', 'message.txt', 'uids.json', 'preview.txt',
                                                    'original.jpg', 'preview.jpg', 'composite.png', 'version-1.jpg',
                                                    'version-2.jpg') for f, _ in files):
                    continue
                yield path, files
            except OSError:
                continue

    def _browse(self, entries, stale, include_temp):
        if not self.root.exists() or not plain(self.root, True):
            return 0
        legacy = self.root / 'root.json'
        if legacy.exists() and (info := plain(legacy)):
            entries.append((info.st_mtime_ns, legacy, info.st_size, BROWSE['folders'][0]))
        failed = 0
        for name, (label, ext) in BROWSE.items():
            folder = self.root / name
            if not folder.exists() or not plain(folder, True):
                continue
            for path in folder.iterdir():
                try:
                    if re.fullmatch(HASH + r'\.' + ext, path.name):
                        if info := plain(path):
                            entries.append((info.st_mtime_ns, path, info.st_size, label))
                    elif include_temp and (m := re.fullmatch(HASH + r'\.(\d{1,10})(?:-[a-z0-9_]{8})?\.tmp', path.name)):
                        if exited(int(m[1])) and (info := plain(path)):
                            stale.append((None, [(path, info)]))
                except FileNotFoundError:
                    continue
                except OSError:
                    failed += 1
        return failed

    def sweep(self, limit=None, *, cleanup=False, clear=False, include_temp=True):
        """Return bytes by category, reclaimed bytes and the number of skipped errors."""
        with self.lock:
            sizes = {label: 0 for label, _ in BROWSE.values()}
            sizes[RESIDUE] = 0
            entries, stale = [], []
            freed = 0
            try:
                failed = self._browse(entries, stale, include_temp)
            except OSError:
                failed = 1
            if include_temp:
                stale.extend(self._leftovers())
            total = sum(size for _, _, size, _ in entries)
            if limit is not None and total > limit:
                entries.sort()
            for _, path, size, label in entries:
                if clear or (limit is not None and total > limit):
                    try:
                        path.unlink(missing_ok=True)
                        freed += size
                        total -= size
                        continue
                    except OSError:
                        failed += 1
                sizes[label] += size
            for folder, files in stale:
                for path, info in files:
                    if cleanup or clear:
                        try:
                            path.unlink(missing_ok=True)
                            freed += info.st_size
                            continue
                        except OSError:
                            failed += 1
                    sizes[RESIDUE] += info.st_size
                if folder and (cleanup or clear):
                    try:
                        folder.rmdir()  # Never recurse into a discovered directory.
                    except OSError:
                        failed += 1
            return sizes, freed, failed
