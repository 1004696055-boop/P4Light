"""Small, scoped adapter for the standalone P4 command-line client on Windows."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import io
import json
import marshal
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass, replace
from xml.etree import ElementTree as ET

import cache_store

APP_DIR = Path(os.environ['LOCALAPPDATA']) / 'P4Light'
SETTINGS = APP_DIR / 'settings.json'
HIDDEN = subprocess.CREATE_NO_WINDOW


class UserError(Exception):
    pass


@dataclass(frozen=True)
class Profile:
    port: str
    user: str
    client: str
    charset: str
    depot: str
    local: str

    def save(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS.with_suffix('.tmp')
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(SETTINGS)

    @classmethod
    def load(cls):
        if SETTINGS.is_file():
            return cls(**json.loads(SETTINGS.read_text(encoding='utf-8')))
        detected = cls.detect()
        if detected.port and detected.user:
            return detected
        return cls('', '', '', 'utf8', '', '')

    @classmethod
    def detect(cls):
        qt = Path.home() / '.p4qt'
        def xml(file):
            try:
                return ET.parse(qt / file).getroot()
            except (OSError, ET.ParseError):
                return ET.Element('empty')
        app = xml('ApplicationSettings.xml')
        opened = app.findtext(".//StringList[@varName='OpenWorkspaces']/String")
        last = opened or app.findtext(".//String[@varName='LastConnection']", '')
        port, user, client = ([s.strip() for s in last.split(',')] + ['', '', ''])[:3]
        charset = 'cp936'
        for m in xml('connectionmap.xml').iter('ConnectionMap'):
            if (m.findtext('P4Port'), m.findtext('User')) == (port, user):
                workspace = xml(m.findtext('Name', '') + 'Clients/WorkspaceSettings.xml')
                charset = workspace.findtext(".//String[@varName='Charset']", charset)
                client = client or workspace.findtext(".//StringList[@varName='RecentlyUsedWorkspaces']/String", '')
                break
        return cls(port, user, client, charset, '', '')


def validate_name(name: str):
    if (not name or name in ('.', '..') or '...' in name or name.endswith((' ', '.'))
            or re.search(r'[\x00-\x1f<>:"/\\|?*]', name) or PureWindowsPath(name).is_reserved()):
        raise UserError(f'不支持的 Windows / Perforce 名称：{name!r}')
    return name


def check_rel(rel: str):
    if rel:
        for part in rel.split('/'):
            validate_name(part)
    return rel


def join(folder: str, name: str):
    validate_name(name)
    return folder + '/' + name if folder else name


def escaped(value):
    return value.replace('%', '%25').replace('#', '%23').replace('@', '%40').replace('*', '%2A')


def unescape(value):
    return re.sub(r'%(23|40|2[aA]|25)', lambda m: chr(int(m[1], 16)), value)


def stamp(path):
    try:
        s = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    if s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISREG(s.st_mode):
        raise UserError(f'不是普通文件：{path}')
    return s.st_size, s.st_mtime_ns


@dataclass(frozen=True)
class Entry:
    rel: str
    local: tuple | None = None
    rev: int = 0
    have: int = 0
    size: int = 0
    date: int = 0
    action: str = ''
    filetype: str = ''
    disk_only: bool = False
    is_folder: bool = False
    locked: bool = False

    @property
    def name(self):
        return self.rel.rsplit('/', 1)[-1]

    @property
    def status(self):
        if self.disk_only:
            return '本地文件'
        if self.locked:
            return '已锁定 · 只读'
        if self.action:
            return '已打开 · ' + self.action
        if not self.rev:
            return '仅本地'
        if not self.local:
            return '仅远端'
        if not self.have:
            return '本地同名'
        return '有更新' if self.have != self.rev else '已同步'

    @property
    def bytes(self):
        return self.size if self.rev else self.local[0] if self.local else 0


def local_entries(path, folder=''):
    dirs, files = [], []
    if path.is_dir():
        with os.scandir(path) as listing:
            for item in listing:
                info = item.stat(follow_symlinks=False)
                if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                rel = join(folder, item.name)
                if stat.S_ISDIR(info.st_mode):
                    dirs.append(rel)
                elif stat.S_ISREG(info.st_mode):
                    files.append(Entry(rel, (info.st_size, info.st_mtime_ns), disk_only=True))
    elif path.exists():
        raise UserError('请输入文件夹路径，而非文件名。')
    return sorted(dirs, key=str.casefold), sorted(files, key=lambda e: e.name.casefold())


def chunks(values, size=40):
    for i in range(0, len(values), size):
        yield values[i:i+size]


@dataclass(frozen=True)
class Revision:
    entry: Entry
    change: str
    user: str
    action: str
    description: str

    @property
    def available(self):
        return self.action not in ('delete', 'move/delete', 'purge', 'archive') and not self.entry.filetype.startswith('symlink')


def _transfer(cmd, upload, report):
    # The bundled p4 -G cannot use -I. Sample only this child process, keeping
    # the structured output and server acknowledgement as the source of truth.
    counters = (ctypes.c_ulonglong * 6)()
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=HIDDEN) as proc:
        handle = ctypes.c_void_p(int(proc._handle))
        while True:
            try:
                out, err = proc.communicate(timeout=0.2)
                return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
            except subprocess.TimeoutExpired:
                if ctypes.windll.kernel32.GetProcessIoCounters(handle, ctypes.byref(counters)):
                    report(counters[3 if upload else 4])  # ReadTransferCount / WriteTransferCount


class P4:
    def __init__(self, profile: Profile):
        self.cfg = profile
        self.root = Path(profile.local)
        bundled = Path(__file__).resolve().parent / 'p4' / 'p4.exe'
        self.exe = str(bundled) if bundled.is_file() else None
        if not self.exe and not getattr(sys, 'frozen', False):
            self.exe = shutil.which('p4.exe')
        self.encoding = {'none': 'mbcs', 'auto': 'mbcs', 'utf8': 'utf-8'}.get(profile.charset, profile.charset)
        # Windows p4.exe receives argv in the system code page, even for UTF-8 workspaces.
        self.command_charset = []
        if profile.charset == 'utf8' and ctypes.windll.kernel32.GetACP() == 936:
            self.command_charset = ['-Q', 'cp936']
            self.encoding = 'cp936'
        self.connected = False

    def check_server(self):
        c = self.cfg
        if not self.exe:
            raise UserError('找不到 p4.exe，请重新解压完整安装包。源码运行需将 P4 CLI 加入 PATH。')
        if not all((c.port, c.user, c.charset)):
            raise UserError('请在连接设置中填写服务器、用户和字符集。')
        if (c.port.strip().casefold().startswith('rsh:') or
                any(v.startswith('-') or re.search(r'\s', v) for v in (c.port, c.user, c.charset))):
            raise UserError('请检查网络 P4 服务器、用户和字符集。')

    def login(self, password):
        self.check_server()
        c = self.cfg
        if not password or any(ch in password for ch in '\r\n\0'):
            raise UserError('请输入有效的 P4 密码。')
        cmd = [self.exe, '-p', c.port, '-u', c.user, '-C', c.charset, 'login']
        try:
            # Only stdin carries the password. Do not propagate CLI output or secrets in errors.
            data = (password + '\n').encode('utf8' if c.charset == 'utf8' else self.encoding)
            result = subprocess.run(cmd, input=data, creationflags=HIDDEN, timeout=60,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not result.returncode:
                result = subprocess.run([*cmd, '-s'], stdin=subprocess.DEVNULL, creationflags=HIDDEN,
                                        timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (LookupError, UnicodeError):
            raise UserError('当前字符集无法编码密码，请检查服务器字符集。') from None
        except subprocess.TimeoutExpired:
            raise UserError('P4 登录超时，请先检查连接和登录状态。') from None
        if result.returncode:
            raise UserError('P4 登录未确认，请检查服务器、P4 用户名和密码。如需单点登录，请按管理员指引完成认证。')

    def run(self, *args, form=None, empty=False, timeout=45, binary=False, io_progress=None):
        c = self.cfg
        self.check_server()
        if not c.client:
            raise UserError('请在连接设置中填写服务器、用户、工作区和字符集。')
        cmd = [self.exe, '-G', '-p', c.port, '-u', c.user, '-c', c.client, '-C', c.charset, *self.command_charset, *args]
        for arg in cmd[1:]:
            try:
                if arg.encode(self.encoding).decode(self.encoding) != arg:
                    raise UserError(f'当前字符集无法准确表示：{arg}')
            except (UnicodeError, LookupError):
                raise UserError(f'请检查 {c.charset} 字符集或文件名：{arg}') from None
        body = None
        if form is not None:
            body = marshal.dumps({k.encode(): str(v).encode(self.encoding) for k, v in form.items()}, 0)
        try:
            if io_progress is not None and args[0] in ('sync', 'submit', 'print') and timeout is None:
                result = _transfer(cmd, args[0] == 'submit', io_progress)
            else:
                result = subprocess.run(cmd, input=body, capture_output=True, creationflags=HIDDEN,
                                        stdin=subprocess.DEVNULL if body is None else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise UserError(f'p4 {args[0]} 等待超时，请检查网络和 P4 服务器状态。') from None
        out = io.BytesIO(result.stdout)
        rows, errors = [], []
        while out.tell() < len(result.stdout):
            raw = marshal.load(out)
            row = {k.decode('ascii'): (v.decode(self.encoding) if isinstance(v, bytes) and not
                   (binary and k == b'data' and raw.get(b'code') in (b'binary', b'text')) else v)
                   for k, v in raw.items()}
            if row.get('code') == 'error':
                if empty and row.get('generic') == 17 and row.get('severity', 3) <= 2:
                    continue
                errors.append(row.get('data', 'P4 请求失败').strip())
            else:
                rows.append(row)
        if result.returncode or errors:
            details = '\n'.join(errors[:4]) or result.stderr.decode(self.encoding, 'replace').strip()
            raise UserError(f'p4 {args[0]}：{details or "执行失败"}')
        return rows

    def workspaces(self):
        self.run('login', '-s')
        host = self.run('info')[0]['clientHost']
        return sorted(r['client'] for r in self.run('clients', '-u', self.cfg.user, empty=True)
                      if r.get('client') and r.get('Owner', '').casefold() == self.cfg.user.casefold()
                      and r.get('Host', '').casefold() in ('', host.casefold()))

    def create_workspace(self, root):
        c = self.cfg
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', c.client) or '...' in c.client:
            raise UserError('工作区名请使用英文、数字、下划线、点或短横线。')
        if not c.depot.startswith('//') or not c.depot[2:] or any(ch in c.depot for ch in '@#%'):
            raise UserError('请填写不带通配符或版本号的 //Depot/目录。')
        rel = check_rel(c.depot[2:])
        if not root.is_absolute() or root.drive.startswith('\\') or root.parent == root or '..' in root.parts:
            raise UserError('请选择本机磁盘下的空文件夹，不可用盘符根目录。')
        check_rel('/'.join(root.parts[1:]))
        if not root.parent.is_dir() or root.resolve() != root or (root.exists() and (not root.is_dir() or any(root.iterdir()))):
            raise UserError('请选择本机空目录或在已有目录下新建一层，不能使用链接或已有文件的目录。')
        self.run('login', '-s')
        host = self.run('info')[0]['clientHost']
        if self.run('clients', '-E', c.client, empty=True):
            raise UserError('工作区名称已存在，请选择已有工作区或换一个名称，轻传不会修改已有映射。')
        form = {'Client': c.client, 'Owner': c.user, 'Host': host, 'Root': root,
                'View0': f'"{c.depot}/..." "//{c.client}/{rel}/..."'}
        self.run('client', '-i', form=form)

    def connect(self):
        c = self.cfg
        self.connected = False
        info = self.run('info')[0]
        if info.get('clientName') != c.client or not info.get('clientRoot'):
            raise UserError('工作区不存在或不属于本机，请检查工作区名称及所属主机。')
        self.run('login', '-s')
        # Resolve in both directions. Do not infer a mapping from the drive letter.
        if c.depot:
            if not c.depot.startswith('//') or not c.depot[2:]:
                raise UserError('Depot 根目录必须以 // 开头。')
            check_rel(c.depot[2:])
            spec = escaped(c.depot) + '/...'
        elif self.root.is_absolute() and not self.root.drive.startswith('\\\\'):
            spec = escaped(str(self.root / '...'))
        else:
            raise UserError('请填写 Depot 路径或本机绝对路径。')
        mapping = self.where([spec])[0]
        depot = unescape(mapping['depotFile']).removesuffix('/...')
        local = Path(mapping['path']).parent
        if (c.depot and c.depot != depot) or (c.local and local != self.root):
            raise UserError(f'工作区映射不一致。服务器实际映射：\n{depot}\n{local}')
        if not local.is_absolute() or not local.is_relative_to(Path(info['clientRoot'])):
            raise UserError('目录超出工作区根路径。')
        reverse = self.where([escaped(str(local / '...'))])[0]
        if reverse['depotFile'] != mapping['depotFile'] or not depot.startswith('//'):
            raise UserError('Depot 与本地路径不是唯一双向映射。')
        check_rel(depot[2:])
        self.cfg = replace(c, depot=depot, local=str(local))
        self.root = local
        self.client_root = Path(info['clientRoot'])
        self.path('')
        self.connected = True
        return self

    def where(self, specs):
        rows = self.run('where', *specs)
        if len(rows) != len(specs) or any('unmap' in r or 'path' not in r for r in rows):
            raise UserError('路径未映射，或存在多个映射；请检查工作区 View。')
        return rows

    def path(self, rel):
        path = self.root / check_rel(rel)
        current = path
        while current != self.client_root:
            if current.parent == current:
                raise UserError('路径超出工作区。')
            try:
                if current.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise UserError(f'拒绝访问链接或重解析点：{current}')
            except FileNotFoundError:
                pass
            current = current.parent
        return path

    def spec(self, rel):
        if not self.connected:
            raise UserError('请先验证 P4 连接与工作区映射。')
        return escaped(self.cfg.depot + ('/' + check_rel(rel) if rel else ''))

    def relative(self, depot_file):
        prefix = self.cfg.depot + '/'
        value = unescape(depot_file)
        if not value.startswith(prefix):
            raise UserError('服务器返回的路径超出指定范围。')
        return check_rel(value[len(prefix):])

    def published_file(self, path):
        # In 当前 the explicitly selected file can belong to another depot in this workspace.
        if (not self.connected or not path.is_relative_to(self.client_root)
                or path.resolve() != self.client_root.resolve() / path.relative_to(self.client_root)):
            raise UserError('请选择当前工作区内已提交的普通文件。')
        check_rel(path.relative_to(self.client_root).as_posix())
        local = stamp(path)
        fields = 'depotFile,clientFile,isMapped,headAction,headRev,haveRev,action'
        rows = self.run('fstat', '-Rc', '-T', fields, escaped(str(path)), empty=True)
        if not local or len(rows) != 1 or 'isMapped' not in rows[0] or Path(rows[0]['clientFile']) != path:
            raise UserError('此文件没有唯一的已提交 Depot 路径，请先上传。')
        row = rows[0]
        if (not row.get('haveRev') or row['haveRev'] != row.get('headRev') or row.get('action')
                or row.get('headAction') in ('delete', 'move/delete', 'purge')):
            raise UserError('本地文件与 Depot 最新版本不一致，请先同步或提交。')
        return unescape(row['depotFile']), row['haveRev'], local

    def validate_mappings(self, paths):
        for batch in chunks(paths):
            specs = [self.spec(rel) for rel in batch]
            rows = self.where(specs)
            for rel, spec, row in zip(batch, specs, rows):
                if row['depotFile'] != spec or Path(row['path']) != self.path(rel):
                    raise UserError(f'子路径映射不一致：{rel}')

    def stat_files(self, specs, *, listing=False):
        fields = 'depotFile,clientFile,headRev,headAction,headType,headTime,haveRev,fileSize,action,isMapped,otherLock,ourLock,otherOpen,type'
        entries = {}
        for batch in chunks(specs):
            rows = self.run('fstat', '-Rc', '-Ol', '-T', fields, *batch, empty=True)
            parents = {}
            for row in rows:
                rel = self.relative(row['depotFile'])
                if listing:
                    # Check the common ancestor chain once per listing. stamp() still
                    # rejects a link/reparse point at each leaf; writes use full path().
                    parent, _, name = rel.rpartition('/')
                    if parent not in parents:
                        parents[parent] = self.path(parent)
                    path = parents[parent] / name
                else:
                    path = self.path(rel)
                if 'isMapped' not in row or Path(row['clientFile']) != path:
                    raise UserError(f'该文件的 View 映射与指定目录不符：{rel}')
                deleted = row.get('headAction') in ('delete', 'move/delete', 'purge')
                action = row.get('action', '')
                exclusive = 'l' in row.get('type', row.get('headType', '')).partition('+')[2]
                locked = 'otherLock' in row or 'ourLock' in row or (exclusive and bool(action or row.get('otherOpen')))
                entries[rel] = Entry(rel, stamp(path), 0 if deleted else int(row.get('headRev', 0)),
                                     int(row.get('haveRev', 0)), int(row.get('fileSize', 0)),
                                     int(row.get('headTime', 0)), action, row.get('headType', ''), locked=locked)
        return entries

    def revisions(self, versions):
        # Query only the displayed files, not all siblings or their history.
        specs = [self.spec(rel) + (f'#{int(rev)}' if rev else '') for rel, rev in versions.items()]
        result = {}
        for batch in chunks(specs):
            for row in self.run('filelog', '-m', '1', *batch, empty=True):
                if 'depotFile' in row and 'rev0' in row:
                    rel = self.relative(row['depotFile'])
                    if rel in versions and (not versions[rel] or int(row['rev0']) == versions[rel]):
                        result[rel] = row
        return result

    def checkout(self, rel):
        latest = self.revisions({rel: 0}).get(rel)
        opened = []
        for row in self.run('opened', '-a', self.spec(rel), empty=True):
            if 'depotFile' not in row or self.relative(row['depotFile']) != rel:
                continue
            kind = row.get('type', '')
            locks = []
            if 'ourLock' in row or 'otherLock' in row or 'locked' in row:
                locks.append('已锁定')
            if 'l' in kind.partition('+')[2]:
                locks.append('独占签出')
            opened.append((row['user'], ' · '.join(locks) or '未锁定', row['action'], row['client'], row['change']))
        return latest, opened

    def file_history(self, rel):
        spec = self.spec(rel)
        revisions = []
        for row in self.run('filelog', '-l', spec):
            if row.get('depotFile') != spec:
                continue  # History can also contain records for paths before a move.
            i = 0
            while f'rev{i}' in row:
                entry = Entry(rel, rev=int(row[f'rev{i}']), size=int(row.get(f'fileSize{i}') or 0),
                              date=int(row[f'time{i}']), filetype=row[f'type{i}'])
                revisions.append(Revision(entry, row[f'change{i}'], row[f'user{i}'], row[f'action{i}'],
                                          row.get(f'desc{i}', '').strip()))
                i += 1
        if not revisions:
            raise UserError('没有找到此 Depot 路径的历史版本。')
        return revisions

    def export_revision(self, entry, directory, progress=None):
        # Temporary checkout-free copy. Never send or replace a dirty workspace file.
        if not entry.rev or entry.filetype.startswith('symlink'):
            raise UserError('请选择有已提交版本的普通 Depot 文件。')
        spec = self.spec(entry.rel)
        target = directory / entry.name
        def report(_):
            current = stamp(target)
            if current and entry.size:
                progress(min(.99, current[0] / entry.size))
        rows = self.run('print', '-q', '-o', str(target), spec + f'#{entry.rev}', timeout=None,
                        io_progress=report if progress else None)
        if (len(rows) != 1 or rows[0].get('depotFile') != spec or int(rows[0].get('rev', 0)) != entry.rev
                or not stamp(target)):
            raise UserError('未取得指定的 Depot 版本，请刷新后重试。')
        return target

    def read_depot_dirs(self, folders):
        # Batch visible siblings in two round trips, never use a recursive wildcard.
        if not folders:
            return {}
        for folder in folders:
            self.path(folder)
        specs = [self.spec(folder) + '/*' for folder in folders]
        dirs = {folder: set() for folder in folders}
        files = {folder: {} for folder in folders}
        with ThreadPoolExecutor(1) as pool:
            directory = pool.submit(self.run, 'dirs', '-C', *specs, empty=True)
            remote = self.stat_files(specs, listing=True)
            for row in directory.result():
                rel = self.relative(row['dir'])
                dirs[rel.rpartition('/')[0]].add(rel)
        for rel, entry in remote.items():
            if entry.rev or entry.action:
                files[rel.rpartition('/')[0]][rel] = entry
        return {folder: self._listing(dirs[folder], files[folder]) for folder in folders}

    def read_dir(self, folder, mode='all'):
        if mode == 'local':
            return local_entries(self.path(folder), folder)
        dirs, entries = self.read_depot_dirs([folder])[folder]
        if mode == 'depot':
            return dirs, entries
        local_dirs, local_files = local_entries(self.path(folder), folder)
        files = {e.rel: e for e in entries}
        for e in local_files:
            files.setdefault(e.rel, replace(e, disk_only=False))
        return self._listing(set(dirs).union(local_dirs), files)

    @staticmethod
    def _listing(dirs, files):
        names = [v.casefold() for v in (*dirs, *files)]
        if len(set(names)) != len(names):
            raise UserError('目录内存在 Windows 不可区分的同名路径，请检查服务器路径大小写。')
        return sorted(dirs, key=str.casefold), sorted(files.values(), key=lambda e: e.name.casefold())

    def mkdir(self, folder, name):
        rel = join(folder, name)
        self.validate_mappings([join(rel, '_mapping_')])
        self.path(rel).mkdir(parents=True, exist_ok=False)
        return rel

    def read_bytes(self, entry, limit, offset=0):
        if entry.filetype.split('+')[0] != 'binary':
            return b''
        start = ['--offset', str(offset)] if offset else []
        # Small raster covers already request the whole pinned revision. Older servers lack --size.
        size = [] if not offset and limit == entry.size else ['--size', str(limit)]
        rows = self.run('print', '-q', *start, *size, self.spec(entry.rel) + f'#{entry.rev}',
                        timeout=30, binary=True)
        return b''.join(r['data'] for r in rows if r.get('code') in ('binary', 'text'))


def read_snapshot(cache, p, folder):
    try:
        data = json.loads(cache.read_text(encoding='utf-8'))
        if data['profile'] != asdict(p.cfg) or data.get('folder', '') != folder:
            return None
        files = [Entry(**dict(e, local=tuple(e['local']) if e['local'] else None)) for e in data['files']
                 if e['rev'] or e['action']]
        for rel in data['dirs'] + [e.rel for e in files]:
            if not rel or rel.rpartition('/')[0] != folder:
                return None
            p.spec(rel)
        return data['dirs'], files
    except (ValueError, TypeError, KeyError, OSError, UserError, AttributeError):
        return None


def write_snapshot(cache, p, folder, result):
    dirs, entries = result
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps({'profile': asdict(p.cfg), 'folder': folder, 'dirs': dirs,
                                   'files': [vars(e) for e in entries]}, ensure_ascii=False), encoding='utf-8')
        tmp.replace(cache)
        cache_store.changed.set()
    except OSError:
        pass
