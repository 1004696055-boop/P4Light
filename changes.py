"""Plan against fresh scoped metadata, then verify again after user confirmation."""
from __future__ import annotations

import re
import shutil
import stat
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from send2trash import send2trash

from perforce import Entry, P4, UserError, chunks, join, stamp


@dataclass(frozen=True)
class Request:
    kind: str
    rel: str
    source: Path | None = None
    dest: str = ''
    revision: int = 0


@dataclass(frozen=True)
class Step:
    request: Request
    entry: Entry
    source_stamp: tuple | None = None

    @property
    def label(self):
        r = self.request
        if r.revision:
            return f'同步 #{r.revision}'
        if r.kind == 'put':
            return '替换' if self.entry.rev else '新增'
        if r.kind == 'move' and Path(r.rel).parent != Path(r.dest).parent:
            return '移动'
        return {'move': '改名', 'remote': '删除远端', 'local': '移除本地' if self.entry.have else '回收站',
                'sync': '同步'}[r.kind]

    @property
    def download(self):
        e = self.entry
        return self.request.kind in ('put', 'move', 'sync') and e.rev and (not e.local or e.rev != e.have)

    @property
    def transfer_size(self):
        download = max(1, self.entry.size) if self.download else 0
        return download + (max(1, self.source_stamp[0]) if self.request.kind == 'put' else 0)


def collect_uploads(folder, sources):
    requests = []
    for src in sources:
        if src.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise UserError(f'请勿上传链接：{src}')
        if src.is_dir():
            requests.extend(collect_uploads(join(folder, src.name), sorted(src.iterdir())))
        else:
            requests.append(Request('put', join(folder, src.name), source=src))
    return requests


def plan(p: P4, requests: list[Request], *, allow_current=False):
    if not requests:
        raise UserError('没有选中可操作的文件。')
    names = [r.rel for r in requests] + [r.dest for r in requests if r.kind == 'move']
    if not all(names) or len({n.casefold() for n in names}) != len(names):
        raise UserError('文件名重复、空名称或仅大小写不同，请更改后再试。')
    folded = {n.casefold() for n in names}
    if any('/'.join(n.split('/')[:i]).casefold() in folded for n in names for i in range(1, len(n.split('/')))):
        raise UserError('某个文件与目标文件夹重名。')
    p.validate_mappings(names)
    states = p.stat_files([p.spec(n) for n in names])
    steps = []
    for r in requests:
        path = p.path(r.rel)
        e = states.get(r.rel) or Entry(r.rel, stamp(path))
        if e.locked and r.kind != 'sync':
            raise UserError(f'{r.rel} 已锁定，只能下载或预览。请右键「查证」查看锁定人。')
        if e.filetype.startswith('symlink'):
            raise UserError(f'不支持符号链接：{r.rel}')
        if r.kind in ('sync', 'move', 'remote') and not e.rev:
            raise UserError(f'远端文件不存在：{r.rel}')
        if r.kind == 'local' and not e.local:
            raise UserError(f'本地文件不存在：{r.rel}')
        if r.revision:
            if r.kind != 'sync':
                raise UserError('仅同步允许指定历史版本。')
            version = next((v.entry for v in p.file_history(r.rel) if v.available and v.entry.rev == r.revision), None)
            if not version:
                raise UserError(f'无法获取历史版本 #{r.revision}：{r.rel}')
            e = replace(e, rev=version.rev, size=version.size, date=version.date, filetype=version.filetype)
        if r.kind == 'sync' and e.have == e.rev and e.local:
            continue
        if e.action:
            raise UserError(f'{r.rel} 已在 P4 中打开或锁定（{e.action}），请先处理签出或锁定。')
        if r.kind in ('move', 'put', 'sync') and e.rev and e.local and not e.have:
            raise UserError(f'本地有未关联的同名文件，不能覆盖：{r.rel}\n请先备份并移走该文件。')
        if r.kind in ('move', 'put', 'remote') and e.have and e.have != e.rev:
            raise UserError(f'版本已变化，请先同步并确认内容：{r.rel}')
        if r.kind == 'move':
            target = states.get(r.dest)
            if (target and (target.rev or target.action or target.have)) or p.path(r.dest).exists():
                raise UserError(f'改名目标已存在：{r.dest}')
        source_stamp = None
        if r.kind == 'put':
            source_stamp = stamp(r.source)
            if not source_stamp:
                raise UserError(f'源文件不存在：{r.source}')
            if e.local and not e.rev and r.source != path:
                raise UserError(f'目标已存在未提交的本地文件：{r.rel}')
            if r.source != path and r.source.is_relative_to(p.root) and r.source.relative_to(p.root).as_posix().casefold() in folded:
                raise UserError('不能在同一批中覆盖另一个上传源。')
        steps.append(Step(r, e, source_stamp))
    if not steps and not allow_current:
        raise UserError('工作区已经是所选版本。' if requests[0].revision else '所选文件已经是最新版本。')
    return steps


def sync_folder(p, folder):
    entries = p.stat_files([p.spec(folder) + '/...'])
    return plan(p, [Request('sync', e.rel) for e in entries.values() if e.rev])


def _copy(source, target, expected, before):
    if source == target:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    # A failed or interrupted copy must never truncate the workspace version.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.p4light-', delete=False) as output:
        tmp = Path(output.name)
    try:
        shutil.copyfile(source, tmp)
        if stamp(source) != expected or stamp(target) != before:
            raise UserError(f'复制时文件发生变化：{target.name}')
        if before is None:
            tmp.rename(target)  # On Windows, never replaces an existing file.
        else:
            tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def execute(p: P4, steps: list[Step], description='', progress=lambda s: None, transferred=None, *, keep_source=False):
    modes = {s.request.kind for s in steps}
    if len(modes) != 1 or not modes <= {'put', 'move', 'remote', 'local', 'sync'}:
        raise UserError('请选择一种操作。')
    kind = next(iter(modes))
    submitting = kind in ('put', 'move', 'remote')
    if submitting and not description.strip():
        raise UserError('提交说明不能为空。')
    progress('正在复核映射与文件版本…')
    if plan(p, [s.request for s in steps]) != steps:
        raise UserError('确认后文件或版本发生了变化，请刷新重试。')
    protected = [p.spec(s.entry.rel) for s in steps if s.entry.have and s.entry.local and
                 kind != 'remote' and s.request.source != p.path(s.entry.rel)]
    for batch in chunks(protected):
        diff = p.run('diff', '-se', *batch, timeout=600)
        if diff:
            raise UserError('本地文件有未提交的修改，已停止：\n' + str(diff[0].get('depotFile', batch[0])))
    number = None
    try:
        if submitting:
            form = {'Change': 'new', 'Client': p.cfg.client, 'User': p.cfg.user,
                    'Status': 'new', 'Description': description.strip()}
            data = p.run('change', '-i', form=form)[0]['data']
            match = re.search(r'\b\d+\b', data)
            if not match:
                raise UserError(f'无法识别变更号，请检查 P4 变更单：{data}')
            number = match[0]
        expected = {}
        staged = {}
        downloaded = 0
        for i, step in enumerate(steps, 1):
            r, e = step.request, step.entry
            path = p.path(r.rel)
            spec = p.spec(r.rel)
            progress(f'{i} / {len(steps)}　{step.label}　{e.name}')
            if stamp(path) != e.local or (r.source and stamp(r.source) != step.source_stamp):
                raise UserError(f'文件状态已变化：{r.rel}')
            before = e.local
            if step.download:
                force = ['-f'] if not before and e.have == e.rev else []
                size = max(1, e.size)
                def report(count):
                    transferred(downloaded + min(count, size - 1))
                p.run('sync', *force, spec + f'#{e.rev}', timeout=None, io_progress=report if transferred else None)
                before = stamp(path)
                if before is None:
                    raise UserError(f'同步后找不到文件：{r.rel}')
                downloaded += size
                if transferred:
                    transferred(downloaded)
            if kind == 'sync':
                continue
            if kind == 'local':
                if e.have:
                    p.run('sync', spec + '#none', timeout=None)
                else:
                    send2trash(str(path))
                if path.exists():
                    raise UserError(f'未能移除本地文件：{r.rel}')
                continue
            if kind == 'remote':
                p.run('delete', '-c', number, '-k', '-v', spec)
                expected[spec] = 'delete'
            elif kind == 'move':
                target = p.spec(r.dest)
                p.path(r.dest).parent.mkdir(parents=True, exist_ok=True)
                # A Depot-only rename needs a staging file for submit, not a move of the user's copy.
                flags = ['-k'] if keep_source and e.local else []
                if flags:
                    _copy(path, p.path(r.dest), e.local, None)
                p.run('edit', *flags, '-c', number, spec)
                p.run('move', *flags, '-c', number, spec, target)
                expected[spec] = 'move/delete'
                expected[target] = 'move/add'
                staged[r.dest] = stamp(p.path(r.dest))
            elif kind == 'put':
                if e.rev:
                    p.run('edit', '-c', number, spec)
                _copy(r.source, path, step.source_stamp, before)
                if not e.rev:
                    flags = ['-f'] if any(c in str(path) for c in '@#%') else []
                    p.run('add', '-c', number, *flags, str(path))
                expected[spec] = 'edit' if e.rev else 'add'
                staged[r.rel] = stamp(path)
        if submitting:
            opened = p.run('opened', '-c', number)
            if {f['depotFile']: f['action'] for f in opened} != expected:
                raise UserError('变更中的文件与预览不一致，未执行提交。')
            if any(value is None or stamp(p.path(rel)) != value for rel, value in staged.items()):
                raise UserError('等待提交时文件发生变化，已停止。')
            progress(f'正在提交 CL {number}，请勿关闭应用…')
            uploading = (lambda count: transferred(downloaded + count)) if transferred else None
            rows = p.run('submit', '-c', number, timeout=None, io_progress=uploading)
            submitted = next((r['submittedChange'] for r in rows if r.get('submittedChange')), None)
            if not submitted:
                raise UserError('没有收到服务器的提交回执。')
            return submitted
    except Exception as exc:
        if number:
            raise UserError(f'{exc}\n请核对 CL {number}，可能留有已打开文件或本地改动。不要直接重复提交。') from exc
        raise UserError(f'{exc}\n请刷新目录检查已完成的文件。') from exc


def copy_depot_locally(p, steps, progress):
    """Unchecked Depot move: export pinned revisions, never change either original."""
    if plan(p, [step.request for step in steps]) != steps:
        raise UserError('确认后文件或版本发生了变化，请刷新重试。')
    for i, step in enumerate(steps, 1):
        target = p.path(step.request.dest)
        progress(f'仅复制到本地　{i} / {len(steps)}　{step.entry.name}')
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix='.p4light-') as temp:
            source = p.export_revision(step.entry, Path(temp))
            source.rename(target)  # On Windows a concurrent destination is never overwritten.


def copy_local(p, folder, sources, progress=lambda text: None):
    """A local drop copies only. Refuse the entire selection on name conflicts."""
    files, directories, seen = [], [], set()

    def collect(parent, source):
        if source.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise UserError(f'不支持复制链接：{source}')
        rel = join(parent, source.name)
        path = p.path(rel)
        if rel.casefold() in seen or path.exists():
            raise UserError(f'本地目标已存在或重名，未复制：{path}')
        seen.add(rel.casefold())
        if source.is_dir():
            if path.resolve().is_relative_to(source.resolve()):
                raise UserError('不能复制到自身或自己的子目录。')
            directories.append(rel)
            for child in source.iterdir():
                collect(rel, child)
        else:
            files.append((source, rel, stamp(source)))

    for src in sources:
        collect(folder, src)
    for rel in directories:
        p.path(rel).mkdir(parents=True)
    for i, (src, rel, version) in enumerate(files, 1):
        progress(f'复制到本地　{i} / {len(files)}　{src.name}')
        _copy(src, p.path(rel), version, None)
    return len(files)


def folder_contents(p, folder, local):
    """Return a stable manifest; a folder operation never expands to include new files."""
    if not folder:
        raise UserError('不允许删除或移动浏览根目录。')
    if not local:
        entries = p.stat_files([p.spec(folder) + '/...'])
        files = sorted(e.rel for e in entries.values() if e.rev)
        if not files or any(not f.startswith(folder + '/') for f in files):
            raise UserError('找不到可操作的远端文件。')
        return files, []
    files, directories = [], []

    def walk(rel):
        for path in p.path(rel).iterdir():
            name = join(rel, path.name)
            if p.path(name).is_dir():
                walk(name)
            else:
                stamp(path)
                files.append(name)
        directories.append(rel)

    walk(folder)
    return sorted(files), sorted(directories, key=lambda rel: (-rel.count('/'), rel))


def folder_requests(p, folder, kind, target=None):
    manifest = folder_contents(p, folder, kind == 'local')
    files, _ = manifest
    if kind == 'move':
        dest = join(target, folder.rsplit('/', 1)[-1])
        check_folder_target(p, folder, dest, True)
        requests = [Request('move', rel, dest=dest + rel[len(folder):]) for rel in files]
    else:
        requests = [Request(kind, rel) for rel in files]
    return manifest, plan(p, requests) if requests else []


def execute_folder(p, folder, kind, manifest, steps, description='', progress=lambda text: None):
    if folder_contents(p, folder, kind == 'local') != manifest:
        raise UserError('确认后文件夹内容已变化，请重新检查。')
    result = execute(p, steps, description, progress) if steps else None
    if kind == 'local':
        for rel in manifest[1]:
            path = p.path(rel)
            if path.exists():
                path.rmdir()  # Only empty, individually confirmed directories; never rmtree.
    return result


def check_folder_target(p, folder, dest, check_depot, allow_empty=False):
    if not folder or not dest:
        raise UserError('不能移动或替换浏览根目录。')
    if (dest + '/').casefold().startswith((folder + '/').casefold()):
        raise UserError('不能粘贴到原位置、自己或自己的子目录，也不能只修改大小写。')
    empty_dirs = ()
    if p.path(dest).exists():
        if allow_empty and p.path(dest).is_dir():
            files, dirs = folder_contents(p, dest, True)
            if not files:
                empty_dirs = tuple(dirs)
        if not empty_dirs:
            raise UserError(f'本地目标已存在，不能合并或覆盖：{p.path(dest)}')
    if check_depot:
        spec = p.spec(dest)
        if any(e.rev or e.action or e.have for e in p.stat_files([spec, spec + '/...']).values()):
            raise UserError('Depot 目标已存在或有待处理的更改，不能合并或覆盖。')
    return empty_dirs


def move_parents(folder, remote):
    # A sync performed by execute() may create directories absent from the original disk snapshot.
    parents = set()
    for entry in remote:
        rel = entry.rel.rpartition('/')[0]
        while rel and rel not in parents:
            parents.add(rel)
            if rel == folder:
                break
            rel = rel.rpartition('/')[0]
    return parents


def remove_empty_dirs(p, directories):
    for rel in sorted(directories, key=lambda name: -name.count('/')):
        path = p.path(rel)
        if path.exists():
            path.rmdir()  # Never remove files, links or newly created subtrees.


@dataclass(frozen=True)
class FolderTransfer:
    folder: str
    dest: str
    source_mode: str
    target_mode: str
    move: bool
    linked: bool
    empty_target: tuple[str, ...]
    remote: tuple[Entry, ...]
    local: tuple[Entry, ...]
    directories: tuple[str, ...]
    steps: tuple[Step, ...]

    def target(self, rel):
        return self.dest + rel[len(self.folder):]


def prepare_transfer(p, folder, dest, source_mode, target_mode, move=False, *, linked=True):
    if move and source_mode != target_mode:
        raise UserError('剪切请在同一侧粘贴。跨端请用「复制文件夹」，不会删除原件。')
    rename = move and folder.rpartition('/')[0] == dest.rpartition('/')[0]
    empty_target = check_folder_target(p, folder, dest, move or target_mode == 'depot', rename and linked)
    remote, local, directories, steps = (), (), (), ()
    if move or source_mode == 'depot':
        entries = p.stat_files([p.spec(folder) + '/...'])
        if move and any(e.action or (e.have and not e.rev) for e in entries.values()):
            raise UserError('目录内有待处理的更改或旧版本，请先处理后再移动。')
        remote = tuple(entries[k] for k in sorted(entries) if entries[k].rev)
        if source_mode == 'depot' and not remote:
            raise UserError('找不到可操作的远端文件，请刷新。')
        if any(not e.rel.startswith(folder + '/') or e.filetype.startswith('symlink') for e in remote):
            raise UserError('目录包含映射不一致的文件或链接，已停止。')
    if source_mode == 'local' or (move and p.path(folder).exists()):
        files, dirs = folder_contents(p, folder, True)
        tracked = {e.rel.casefold() for e in remote}
        local = tuple(Entry(rel, stamp(p.path(rel))) for rel in files if rel.casefold() not in tracked)
        directories = tuple(dirs)
    if empty_target:
        # Only reuse a matching empty scaffold left by a previous version, never an unrelated tree.
        expected = {dest + d[len(folder):] for d in move_parents(folder, remote) | set(directories)}
        if not remote or not set(empty_target) <= expected:
            raise UserError('本地目标已存在，不能合并或覆盖。')
    if move and not linked and source_mode == 'local':
        if any(e.locked and e.local for e in remote):
            raise UserError('目录中有已锁定的文件，不能改名。')
    elif move and remote:
        steps = tuple(plan(p, [Request('move', e.rel, dest=dest + e.rel[len(folder):]) for e in remote]))
    elif not move and target_mode == 'depot' and not (remote or local):
        raise UserError('Depot 不保存空文件夹，请先添加文件。')
    return FolderTransfer(folder, dest, source_mode, target_mode, move, linked, empty_target, remote, local, directories, steps)


def execute_transfer(p, op, description, progress=lambda text: None):
    def verify():
        if prepare_transfer(p, op.folder, op.dest, op.source_mode, op.target_mode, op.move, linked=op.linked) != op:
            raise UserError('确认后文件夹内容已变化，请刷新并重新确认。')

    verify()
    dest = p.path(op.dest)
    if op.move:
        if not op.steps:
            dest.parent.mkdir(parents=True, exist_ok=True)
            p.path(op.folder).rename(dest)
            # Only forget files moved off their mapped paths. No file delete or Depot submission.
            try:
                for batch in chunks([p.spec(e.rel) + '#none' for e in op.remote if e.local and e.have]):
                    p.run('sync', '-k', *batch)
            except UserError as exc:
                return None, f'本地已改名，但工作区同步记录更新失败，请核对原路径。\n{exc}'
            return None, ''
        change = execute(p, list(op.steps), description, progress, keep_source=not op.linked)
        # P4 only moves tracked files. Keep private files and empty directories private.
        try:
            parents = move_parents(op.folder, op.remote)
            if not op.linked:
                # Remove only our freshly submitted, unmodified staging files, using P4 sync #none.
                cleanup = plan(p, [Request('local', step.request.dest) for step in op.steps])
                if any(not s.entry.have or s.entry.have != s.entry.rev for s in cleanup):
                    raise UserError('暂存版本已变化，未移除本地文件。')
                execute(p, cleanup, progress=progress)
                remove_empty_dirs(p, {op.target(d) for d in parents})
                remove_empty_dirs(p, parents.difference(op.directories))
                return change, ''
            for rel in reversed(op.directories):
                p.path(op.target(rel)).mkdir(parents=True, exist_ok=True)
            for e in op.local:
                path = p.path(e.rel)
                if stamp(path) != e.local:
                    raise UserError(f'本地文件发生变化：{e.rel}')
                path.rename(p.path(op.target(e.rel)))
            remove_empty_dirs(p, parents.union(op.directories))
        except (OSError, UserError) as exc:
            return change, f'CL {change} 已提交，但本地整理未完成，请检查新旧目录，不要重复提交。\n{exc}'
        return change, ''

    with tempfile.TemporaryDirectory(prefix='p4light-folder-') as temp:
        source = p.path(op.folder)
        if op.source_mode == 'depot':
            source = Path(temp) / op.folder.rsplit('/', 1)[-1]
            for i, e in enumerate(op.remote, 1):
                progress(f'读取 Depot 版本 {i} / {len(op.remote)}　{e.name}')
                parent = (source / e.rel[len(op.folder)+1:]).parent
                parent.mkdir(parents=True, exist_ok=True)
                p.export_revision(e, parent)
            verify()
        parent = op.dest.rpartition('/')[0]
        if op.target_mode == 'local':
            copy_local(p, parent, [source], progress)
            return None, ''
        requests = [Request('put', op.target(e.rel), source / e.rel[len(op.folder)+1:])
                    for e in op.remote or op.local]
        steps = plan(p, requests)
        if any(s.entry.rev or s.entry.local or s.entry.have for s in steps):
            raise UserError('复制目标已存在，已停止。')
        return execute(p, steps, description, progress), ''
