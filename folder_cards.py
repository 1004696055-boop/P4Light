"""Visible folder cards only: scoped, recursive counts and a single cached cover."""
from dataclasses import replace
import hashlib
import os
import stat
import time
from pathlib import Path

import cache_store
from perforce import UserError, chunks
from thumbnails import PREVIEWABLE, local_preview, preview


def cache_path(directory, p, source, local, rel):
    key = ('disk', os.path.normcase((source or p.root) / rel)) if local else ('depot', p.cfg, rel)
    return directory / 'cards' / (hashlib.sha256(repr(key).encode()).hexdigest() + '.card')


def discard(directory, p, source, local, rel):
    try:
        cache_path(directory, p, source, local, rel).unlink(missing_ok=True)
    except OSError:
        pass


def read_card(path, local):
    try:
        if time.time() - path.stat().st_mtime < (120 if local else 900):
            number, data = path.read_bytes().split(b'\n', 1)
            return int(number), data
    except (OSError, ValueError):
        pass


def save_card(path, count, data):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f'.{os.getpid()}.tmp')
        tmp.write_bytes(str(count).encode() + b'\n' + (data or b''))
        tmp.replace(path)
        cache_store.changed.set()
    except OSError:
        pass  # A read-only cache must not break browsing.


def disk_card(path, cancelled):
    todo, candidates, count = [path], [], 0
    while todo:
        if cancelled():
            return None, []
        current = todo.pop()
        if current.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        with os.scandir(current) as entries:
            for e in entries:
                info = e.stat(follow_symlinks=False)
                if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    todo.append(Path(e.path))
                elif stat.S_ISREG(info.st_mode):
                    count += 1
                    if Path(e.name).suffix.lower() in PREVIEWABLE:
                        candidates.append(Path(e.path))
    candidates.sort(key=lambda f: (len(f.parts), f))
    return count, candidates


def scan(p, folders, source, local, cancelled):
    cards = {}
    if local:
        for rel in folders:
            if cancelled():
                break
            try:
                cards[rel] = disk_card(source / rel if source else p.path(rel), cancelled)
            except (OSError, UserError):
                cards[rel] = None, []
        return cards
    # Only ask for paths and liveness. Avoid -Ol, local lstat and size/digest work for every descendant.
    for batch in chunks(folders, 12):
        if cancelled():
            break
        depth = batch[0].count('/') + 1
        counts = dict.fromkeys(batch, 0)
        candidates = {rel: [] for rel in batch}
        specs = [p.spec(rel) + '/...' for rel in batch]
        rows = p.run('fstat', '-Rc', '-T', 'depotFile,headAction,headRev', *specs, empty=True, timeout=90)
        for row in rows:
            if not row.get('headRev') or row.get('headAction') in ('delete', 'move/delete', 'purge'):
                continue
            name = p.relative(row['depotFile'])
            parent = '/'.join(name.split('/', depth)[:depth])
            if parent in counts:
                counts[parent] += 1
                if Path(name).suffix.lower() in PREVIEWABLE:
                    candidates[parent].append(name)
        # Fetch full fstat for cover candidates only, in one batch across the visible folders.
        names = []
        for items in candidates.values():
            items.sort(key=lambda name: (name.count('/'), name.casefold()))
            names.extend(items[:3])
        entries = p.stat_files([p.spec(name) for name in names]) if names and not cancelled() else {}
        for rel in batch:
            cards[rel] = counts[rel], [entries[n] for n in candidates[rel][:3] if n in entries and entries[n].rev]
    return cards


def cover(p, candidates, local, cancelled):
    for image in candidates:
        if cancelled():
            return
        try:
            if local:
                return local_preview(image, 360)
            if image.local and image.have != image.rev:
                image = replace(image, local=None)
            return preview(p, image)
        except (OSError, UserError, ValueError):
            continue
