"""POPO personal CLI notifications. Never send from a bot or invite anyone."""
from __future__ import annotations

import ctypes
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from cache_store import temporary
from perforce import HIDDEN, UserError, stamp
from thumbnails import PHOTOSHOP, PREVIEWABLE, local_preview, native_jpeg, photoshop_png


# Only a locally configured, trusted service domain may be used for the integrations.
SERVICE_DOMAIN = os.environ.get('P4LIGHT_SERVICE_DOMAIN', '').strip().lower()
if not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', SERVICE_DOMAIN):
    SERVICE_DOMAIN = 'example.invalid'
ACCOUNT_DOMAINS = ('corp.' + SERVICE_DOMAIN, 'mesg.corp.' + SERVICE_DOMAIN)
PM_DOMAIN = 'pm.' + SERVICE_DOMAIN
AVATAR_HOSTS = {host for value in os.environ.get('P4LIGHT_AVATAR_HOSTS', '').split(',')
                if (host := value.strip().lower()).endswith('.' + SERVICE_DOMAIN) and re.fullmatch(r'[a-z0-9.-]+', host)}


@dataclass(frozen=True)
class Contact:
    id: str
    name: str
    real_name: str = ''
    department: str = ''
    member_lookup: tuple[str, int] | None = None
    avatar: str = ''
    position: str = ''

    @property
    def group(self):
        return self.id.isascii() and self.id.isdigit()

    @property
    def person(self):
        name, _, domain = self.id.partition('@')
        return domain in ACCOUNT_DOMAINS and bool(re.fullmatch(r'[a-zA-Z0-9_.-]+', name))

    @property
    def display(self):
        return self.real_name or self.name


@dataclass(frozen=True)
class Mention:
    # Qt document positions count UTF-16 code units, including surrogate pairs.
    start: int
    group: str
    user: Contact | None  # None only for an explicitly picked @所有人

    @property
    def token(self):
        return '@' + (self.user.display if self.user else '所有人')

    @property
    def end(self):
        return self.start + len(self.token.encode('utf-16-le')) // 2


@dataclass(frozen=True)
class Notice:
    team: Contact
    users: tuple[Contact, ...] = ()
    images: bool = False
    attachments: bool = False
    body: str = ''
    extra: tuple[tuple[Contact, tuple[Contact, ...]], ...] = ()
    account: str = ''

    @property
    def recipients(self):
        return ((self.team, self.users), *self.extra)

    @property
    def label(self):
        return f'{len(self.recipients)} 个会话' if self.extra else self.team.name

    @property
    def summary(self):
        return '\n'.join(f'单聊 · {team.display}（{team.id}）' if not team.group else
                          f'{team.name}（{team.id}）　' + ('  '.join('@' + u.name for u in users) or '不 @ 成员')
                         for team, users in self.recipients)


def unwrap(reply, *, pm=False):
    while isinstance(reply, dict):
        if (reply.get('ok') is False or reply.get('success') is False or
                str(reply.get('status', 1)) not in ('1', '200', 'ok', 'success') or
                str(reply.get('code', 0)) not in ('0', '1', '200', 'SUCCESS', 'OK', 'FABRIC_OK')):
            reason = reply.get('message') or reply.get('msg') or reply.get('code') or '请检查登录状态'
            raise UserError('POPO：' + str(reason)[:350])
        # A GCP issue has its own status and data fields; they are not Fabric envelopes.
        if pm and ('tool' in reply or 'downstream_http_status' in reply):
            break
        if 'data' not in reply or not isinstance(reply['data'], dict):
            break
        reply = reply['data']
    return reply


RUNTIME = Path(__file__).with_name('popo-runtime')


def command():
    if getattr(sys, 'frozen', False) or RUNTIME.is_dir():
        node = RUNTIME / 'node.exe'
        script = RUNTIME / 'node_modules/@popo/cli/bin/popo.js'
        if not all(f.is_file() for f in (node, script, RUNTIME / 'node_modules/@fabric/cli/bin/fabric.js')):
            raise UserError('内置 POPO 组件不完整，请重新获取轻传。')
        return [str(node), str(script)]
    # The Windows npm .cmd shim invokes a shell; use its exact Node entry point instead.
    shim = shutil.which('popo-cli.cmd')
    node = shutil.which('node.exe')
    folder = Path(shim).parent if shim else Path(os.environ['APPDATA']) / 'npm'
    script = folder / 'node_modules' / '@popo' / 'cli' / 'bin' / 'popo.js'
    if not node or not script.is_file():
        raise UserError('未找到 popo-cli 或 Node.js，请先安装并执行 popo-cli auth login。')
    return [node, str(script)]


def command_env(node):
    if Path(node).parent == RUNTIME:
        # Keep HOME, APPDATA and USERPROFILE so both CLIs share the current user's login.
        return dict(os.environ, FABRIC_BIN=str(RUNTIME / 'node_modules/@fabric/cli/bin/fabric.js'),
                    PATH=str(RUNTIME) + os.pathsep + os.environ.get('PATH', ''))
    return None


def cli(*args):
    try:
        cmd = command()
        r = subprocess.run([*cmd, *args], capture_output=True, stdin=subprocess.DEVNULL, env=command_env(cmd[0]),
                           creationflags=HIDDEN, timeout=65)
    except subprocess.TimeoutExpired:
        if args[0] == 'pmmcp':
            raise UserError('易协作请求超时，若已确认写入，请先核对单据以免重复操作。') from None
        raise UserError('POPO 请求超时，若已点发送，请先检查会话以免重复。') from None
    text = (r.stdout.strip() or r.stderr.strip()).decode('utf-8', errors='replace')
    if 'FABRIC_NOT_AUTHENTICATED' in text or (r.returncode and '未登录' in text):
        raise UserError('POPO CLI 未登录，请在设置中点击「网页登录」。')
    try:
        response = json.loads(text)
    except ValueError:
        raise UserError('POPO CLI 未返回有效 JSON，请检查登录状态和版本。') from None
    data = unwrap(response, pm=args[0] == 'pmmcp')
    if r.returncode or not isinstance(data, dict):
        raise UserError('POPO 请求失败，请检查登录和权限。')
    if args[1] in ('message_send_team', 'message_send_filehelper', 'message_send_p2p') and not (response.get('ok') or response.get('success') or
            response.get('status') in (1, 200) or response.get('code') in (0, 200) or data.get('msgId')):
        raise UserError('未收到 POPO 发送确认，请在对应会话核实后再操作。')
    return data


def auth_status():
    result = cli('auth', 'status')
    if result.get('status') != 'ok':
        raise UserError('尚未登录 POPO')
    return str(result.get('login_id') or result.get('uid') or '').split('@')[0]


def login():
    # The CLI owns the OpenID browser flow, refresh and persistent credentials.
    try:
        cmd = command()
        result = subprocess.run([*cmd, 'auth', 'login'], stdin=subprocess.DEVNULL, env=command_env(cmd[0]),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=HIDDEN, timeout=200)
    except subprocess.TimeoutExpired:
        raise UserError('等待网页登录超时，请完成网页授权后刷新状态。') from None
    if result.returncode:
        raise UserError('POPO 授权未完成，请再次检查登录状态。')
    return auth_status()


def _query(text):
    text = text.strip()
    if not text or text.lower().startswith(('@text:', '@file:')):
        raise UserError('请输入要搜索的群名或成员。')
    return text


def _groups(text, page=0, size=10):
    extra = [] if text else ['sortType=1']
    data = cli('popo', 'team_search', 'query=' + (_query(text) if text else ''), 'type=3',
               f'page={page}', f'pageSize={size}', 'onlySearchJoinedTid=true', *extra)
    return data.get('search_results', {}).get('group') or [], data.get('hasMore') in (1, '1', True)


def group_page(text='', page=0):
    text = text.strip()
    hits, more = _groups(text, page)
    groups = {}
    for hit in hits:
        item = hit['content']
        tid = str(item.get('tid', ''))
        if tid.isascii() and tid.isdigit() and item.get('tname') and (text or item.get('lastMsgTime')):
            groups[tid] = Contact(tid, item['tname'], avatar=item.get('tphotoUrl') or '')
    if text in groups:
        return [groups[text]], False
    return list(groups.values()), more


def recent_teams():
    return group_page()[0]


def search(text, teams):
    text = _query(text)
    if teams:
        return group_page(text)[0]
    data = cli('popo', 'userinfo_search', 'query=' + text, 'type=2', 'page=0', 'pageSize=10',
               'searchRange=1', 'includeRobot=true')
    people = []
    for hit in data.get('search_results', {}).get('person') or []:
        item = hit['content']
        name = item.get('showName') or item.get('name')
        if item.get('uid') and name:
            people.append(Contact(item['uid'], name, item.get('name') or '', (item.get('company') or '').split(' - ')[-1],
                                  avatar=item.get('headPic') or '', position=item.get('jobTitle') or item.get('position') or ''))
    return people


def search_contacts(text, page=0):
    # The picker verifies login on entry and sending verifies it again.
    if not text or page:
        groups, more = group_page(text, page)
        return groups, more, ''
    with ThreadPoolExecutor(2) as pool:
        teams = pool.submit(group_page, text, page)
        people = pool.submit(search, text, False)
        warning = ''
        try:
            hits = [p for p in people.result() if p.person]
        except UserError:
            hits, warning = [], '同事搜索失败'
        try:
            groups, more = teams.result()
        except UserError:
            if warning:
                raise
            groups, more, warning = [], False, '群聊搜索失败'
    return hits + groups, more, warning


def uploader_contact(user):
    login = user.strip().casefold()
    if not re.fullmatch(r'[a-z0-9_.-]+', login) and not Contact(login, '').person:
        raise UserError('无法识别此 P4 账号，请在 POPO 中手动核对。')
    matches = {}
    for person in search(login.partition('@')[0], False):
        uid = person.id.casefold()
        if (uid.partition('@')[2] in ACCOUNT_DOMAINS and
                login in (uid, uid.partition('@')[0])):
            matches[uid] = person
    if len(matches) != 1:
        raise UserError(f'没有找到唯一匹配 {user} 的 POPO 账号，请手动核对。')
    return next(iter(matches.values()))


def _window_pid(hwnd):
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def _popo_window():
    # The MyPopo process also owns notification cards and a separate contacts window.
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    user.FindWindowW.restype = wintypes.HWND
    window = user.FindWindowW(None, '网易POPO')
    hwnd = wintypes.HWND(window)
    if not window or not user.IsWindowVisible(hwnd) or user.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
        return None
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, _window_pid(window))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(path))
        if (kernel.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, path, ctypes.byref(size))
                and Path(path.value).name.casefold() in ('mypopo.exe', 'popo.exe')):
            return window
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def foreground_chat():
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = wintypes.HWND
    # Leave focus alone if POPO already activated or the user switched apps.
    if _window_pid(user.GetForegroundWindow()) != os.getpid():
        return
    window = _popo_window()
    if window:
        hwnd = wintypes.HWND(window)
        if user.IsIconic(hwnd):
            user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE, preserve maximized windows otherwise
        user.SetForegroundWindow(hwnd)


def open_chat(contact):
    # Native POPO single-session protocol. No content or send action.
    payload = json.dumps({'opss': {'sstp': 0, 'ssid': contact.id}}, separators=(',', ':'))
    try:
        os.startfile('netease-popoapp://' + payload.encode('utf-8').hex())
    except OSError:
        raise UserError(f'无法唤起 POPO 客户端，请检查安装，或手动搜索 {contact.id}。') from None


def team_members(team):
    if not re.fullmatch('[0-9]+', team.id):
        raise UserError('请选择搜索到的 POPO 群。')
    data = cli('popo', 'team_info_query', 'tid=' + team.id, 'type=2')
    if str(data.get('tid', team.id)) != team.id:
        raise UserError('成员列表与选中群号不匹配，请重新选择。')
    rows = data.get('members') or []
    members = [Contact(m['email'], m.get('nick') or m.get('name') or m['email'],
                       m.get('name') or '', m.get('departmentName') or '', avatar=m.get('headPic') or '')
               for m in rows if m.get('email')]
    return members, len(rows) >= 20 or '超出' in str(data.get('tips', ''))


def member_hits(team, text, page=0):
    # team_info_query stops at 20. Only accept matches returned under this exact team ID.
    hits, more = _groups(_query(text), page, 50)
    for hit in hits:
        if str(hit['content']['tid']) == team.id:
            return {m['uid'].casefold(): m for m in hit.get('member') or [] if m.get('uid')}, False
    return {}, more


def find_members(team, text, roster, limited, page=0):
    text = _query(text)
    hits, more = member_hits(team, text, page) if limited else ({}, False)
    known = {m.id.casefold(): m for m in roster}
    matches = {uid: m for uid, m in known.items() if text.casefold() in
               ' '.join((m.name, m.real_name, m.id, m.department)).casefold()}
    for uid, item in hits.items():
        name = item.get('name') or item.get('nickname') or item['uid']
        matches[uid] = Contact(item['uid'], name, name, (item.get('company') or '').split(' - ')[-1], (text, page))
    # The directory can supply display names and departments, never proof of membership.
    for person in search(text, False):
        uid = person.id.casefold()
        if uid in hits or uid in known:
            matches[uid] = replace(person, member_lookup=None if uid in known else (text, page))
    return list(matches.values()), more


def validate_recipients(notice):
    if notice.account and auth_status() != notice.account:
        raise UserError('POPO 登录账号已改变，请重新选择接收方。')
    seen = set()
    for team, users in notice.recipients:
        if team.id.casefold() in seen or not (team.group or (team.person and not users)):
            raise UserError('接收方重复或无效，单聊不能携带群提醒。')
        seen.add(team.id.casefold())


def check_members(notice):
    validate_recipients(notice)
    for team, users in notice.recipients:
        if not team.group:
            continue
        try:
            _check_team(team, users)
        except UserError as exc:
            raise UserError(f'{team.name}（{team.id}）：{exc}') from exc


def _check_team(team, users):
    if not re.fullmatch('[0-9]+', team.id):
        raise UserError('请选择搜索到的 POPO 群。')
    if not users:
        return
    verified, incomplete = _verified_members(team, users)
    missing = [user.name for user in users if user.id.casefold() not in verified]
    if missing:
        reason = '群成员列表不完整，无法核实：' if incomplete else '以下用户不在所选群内或无法验证：'
        raise UserError(reason + '、'.join(missing))


def _verified_members(team, users):
    members, incomplete = team_members(team)
    verified = {m.id.casefold() for m in members}
    for user in users:
        if user.id.casefold() not in verified and incomplete:
            query, page = user.member_lookup or (user.real_name or user.name, 0)
            hits, _ = member_hits(team, query, page)
            verified.update(hits)
    return verified, incomplete


def _fp_url(value):
    url = urlsplit(value)
    if (url.scheme not in ('http', 'https') or not (url.hostname or '').endswith('.' + SERVICE_DOMAIN)
            or url.username or re.search(r'[\s\[\]"]', value)):
        raise UserError('POPO 返回的图片地址异常。')
    return value


def upload_preview(path, *, full_size=False, progress=None):
    png = full_size and path.suffix.lower() in PHOTOSHOP
    content = photoshop_png(path) if png else local_preview(path)
    return _upload_image(content, 'composite.png' if png else 'preview.jpg', progress)


def _upload_image(content, filename, progress=None):
    fp = cli('popo', 'message_fp_upload_url')
    token = fp['token']
    if re.search(r'[\r\n"\\]', token):
        raise UserError('POPO 图片凭证格式异常。')
    with temporary('upload') as temp:
        pic = Path(temp) / filename
        pic.write_bytes(content)
        curl = shutil.which('curl.exe')
        if not curl:
            raise UserError('找不到 curl.exe，未发送图片。')
        result = Path(temp) / 'response.json'
        args = [curl, '-q', '--progress-bar', '--fail', '--max-time', '180', '--config', '-',
                '-X', 'POST', '-H', f'Content-Length: {len(content)}', '--data-binary',
                '@' + str(pic), '--output', str(result), _fp_url(fp['uploadUrl'])]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              text=True, encoding='utf-8', errors='replace', creationflags=HIDDEN) as proc:
            proc.stdin.write(f'header = "Authorization: {token}"\n')
            proc.stdin.close()
            for line in proc.stderr:
                match = re.search(r'([0-9.]+)%\s*$', line)
                if progress and match:
                    progress(min(.99, float(match[1]) / 100))
        if proc.returncode:
            raise UserError(f'POPO 图片上传失败（curl {proc.returncode}）。')
        return _fp_url(json.loads(result.read_bytes())['url'])


def send(notice, pictures, progress=None):
    body = notice.body.strip()
    validate_recipients(notice)
    if not body:
        raise UserError('请填写消息正文。')
    # Only images this app uploaded may create inline image tags.
    text = re.sub(r'\[(/?img)\]', r'【\1】', body, flags=re.I)
    images = [p for p in pictures if notice.images and p.suffix.lower() in PREVIEWABLE]
    attachments = pictures if notice.attachments else ()
    per_team = 1 + len(attachments)
    total = len(images) + len(notice.recipients) * per_team
    for i, path in enumerate(images):
        def reported(n):
            progress((i+n, total, '上传内嵌图片 · ' + path.name))
        if progress:
            reported(0)
        url = upload_preview(path, full_size=True, progress=reported if progress else None)
        text += '\n[img]' + url + '[/img]'
    _deliver(notice, text, attachments, len(images), progress)


def _deliver(notice, text, attachments, offset, progress, *, bodies=None, everyone=()):
    per_team = 1 + len(attachments)
    total = offset + len(notice.recipients) * per_team
    sent = []
    for index, (team, users) in enumerate(notice.recipients):
        def team_progress(n, stage):
            progress((offset + index * per_team + n, total, stage + ' · ' + team.name))
        if progress:
            team_progress(0, '发送至群聊' if team.group else '发送至单聊')
        try:
            body = text if bodies is None else text + bodies[team.id]
            _send_chat(team, users, body, attachments, team_progress if progress else None,
                       formatted=bodies is not None, at_all=team.id in everyone)
        except Exception as exc:
            if not notice.extra:
                raise
            remaining = '、'.join(t.name for t, _ in notice.recipients[index+1:])
            raise UserError(f'已发：{"、".join(sent) or "无"}。未确认：{team.name}（{team.id}）。'
                            f'尚未发送：{remaining or "无"}。请分别核对，不要重复群发。\n{exc}') from exc
        sent.append(team.name)
    if progress:
        progress((total, total, '已收到消息回执'))


def _send_chat(team, users, text, pictures, progress=None, *, formatted=False, at_all=False):
    if users and not formatted:
        text += '\n' + ' '.join('@' + user.name for user in users)
    with temporary('message') as temp:
        msg = Path(temp) / 'message.txt'
        msg.write_bytes(text.encode('utf-8'))
        args = ['popo', 'message_send_team' if team.group else 'message_send_p2p',
                'message=@text:' + str(msg), 'receiver=' + team.id, 'source=AGENT']
        if team.group:
            args.append('isAtAll=true' if at_all else 'isAtAll=false')
        if users:
            ids = Path(temp) / 'uids.json'
            ids.write_bytes(json.dumps([user.id for user in users]).encode('utf-8'))
            args.append('atUids=@file:' + str(ids))
        cli(*args)
    if pictures:
        for i, path in enumerate(pictures, 1):
            try:
                def reported(n):
                    progress(i + min(.99, n), f'上传附件 {i}/{len(pictures)}')
                if progress:
                    reported(0)
                send_attachment(path, team.id, progress=reported if progress else None)
            except Exception as exc:
                raise UserError(f'消息已发出。第 {i}/{len(pictures)} 个附件未确认：{path.name}。请先核对会话。\n{exc}') from exc


def send_attachment(path, team_id=None, *, progress=None):
    if team_id is not None:
        target = Contact(team_id, '')
        if not (target.group or target.person):
            raise UserError('请核对文件接收方。')
    node, script = command()
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    args = [str(ps), '-NoProfile', '-NonInteractive', '-File', str(Path(__file__).with_name('send-file.ps1')),
            '-Source', str(path), '-Node', node, '-Cli', script, '-ServiceDomain', SERVICE_DOMAIN]
    if team_id is not None:
        args += ['-TeamId', team_id]
    text = ''
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=HIDDEN,
                          stdin=subprocess.DEVNULL, env=command_env(node), text=True,
                          encoding='utf-8-sig', errors='replace') as proc:
        for line in proc.stdout:
            if progress and re.fullmatch(r'PROGRESS \d+(?:\.\d+)?', line.strip()):
                progress(float(line.split()[1]) / 100)
            elif line.startswith(('SENT ', 'FAILED ')):
                text = line.strip()
    if proc.returncode or not text.startswith('SENT '):
        raise UserError(text[:320] if text.startswith('FAILED ') else '未收到文件发送回执，请检查会话，避免重复发送。')
    return text


def send_helper_preview(path, caption, *, progress=None):
    if path.suffix.lower() not in PREVIEWABLE:
        raise UserError('不支持预览的格式。')
    url = _upload_image(native_jpeg(path), 'original.jpg', progress)
    if progress:
        progress(1)
    with temporary('message') as temp:
        msg = Path(temp) / 'preview.txt'
        msg.write_text(caption + '\n[img]' + url + '[/img]', encoding='utf-8')
        return cli('popo', 'message_send_filehelper', 'message=@text:' + str(msg), 'source=AGENT')


def send_helper_files(account, files, depot, preview, progress):
    if auth_status() != account:
        raise UserError('POPO 登录账号已改变，请重新确认接收方。')
    total = len(files) * (3 if depot else 2) + 2 * sum(
        preview and Path(f.name).suffix.lower() in PREVIEWABLE for f, _ in files)
    done = 0
    for i, (file, version) in enumerate(files, 1):
        def report(stage, fraction=0):
            progress((done + fraction, total, f'{i}/{len(files)} · {stage} · {file.name}'))
        sent = False
        try:
            with temporary('helper') as temp:
                path = file
                if depot:
                    report(f'下载 #{file.rev}')
                    path = depot.export_revision(file, Path(temp), lambda n: report(f'下载 #{file.rev}', n))
                    done += 1
                if not depot and stamp(path) != version:
                    raise UserError('确认后本地文件已变化，请重新选择。')
                report('校验并上传原件')
                send_attachment(path, progress=lambda n: report('等待原件回执' if n == 1 else f'上传原件 {n:.0%}', n))
                sent = True
                done += 2
                if preview and path.suffix.lower() in PREVIEWABLE:
                    if not depot and stamp(path) != version:
                        raise UserError('文件发生变化，未发送预览。')
                    report('生成原尺寸 JPG')
                    send_helper_preview(path, '轻传 · 文件预览', progress=lambda n: report(
                        '等待图片回执' if n == 1 else f'上传原尺寸 JPG {n:.0%}', n))
                    done += 2
                report('已收到回执')
        except Exception as exc:
            state = '原件已发送，后续步骤未确认' if sent else '原件未确认'
            raise UserError(f'第 {i}/{len(files)} 个文件「{file.name}」{state}，已停止。请先核对文件助手，避免重复发送。\n{exc}') from exc


def synced_groups(receivers):
    names = [p.name if p.name.endswith('群') else p.name + '群' for p in receivers if p.group]
    return '已同步' + '、'.join(names)


def comparison_mentions(account, receivers, progress, *, inline=(), routing=True):
    groups = [p for p in receivers if p.group]
    users = [p for p in receivers if p.person] if routing else []
    if not groups or (not users and not inline):
        raise UserError('填充发送给需要同时选择群聊和个人。')
    if not account or auth_status() != account:
        raise UserError('POPO 登录账号已改变，请重新选择接收方。')
    if any(m.group not in {g.id for g in groups} for m in inline):
        raise UserError('提醒对应的群已移除，请重新选择。')
    mentions, directory = {}, {}
    for i, group in enumerate(groups):
        progress((i, len(groups), '核实群成员 · ' + group.name))
        explicit = {m.user.id.casefold(): m.user for m in inline if m.group == group.id and m.user}
        requested = dict(explicit)
        for user in users:
            requested.setdefault(user.id.casefold(), user)
        verified = _verified_members(group, requested.values())[0] if requested else set()
        for uid, person in explicit.items():
            if uid not in verified:
                raise UserError(f'{group.name}：无法核实 {person.display} 的群成员身份，请重新选择。')
        for uid in requested:
            if uid in verified and uid not in directory:
                # Roster nicknames and locally edited favorites are not POPO showNames.
                directory[uid] = uploader_contact(uid)
        mentions[group.id] = tuple(directory[uid] for uid in requested if uid in verified)
    return mentions


def comparison_note(text, inline, team, users):
    raw = text.encode('utf-16-le')
    cursor, result, seen = 0, [], set()
    names = {u.id.casefold(): u.name for u in users}
    for m in inline:
        start, end = 2*m.start, 2*m.end
        if start < cursor or raw[start:end] != m.token.encode('utf-16-le'):
            raise UserError('群提醒与正文不符，请重新选择 @ 成员。')
        result.append(raw[cursor:start].decode('utf-16-le'))
        if m.group == team.id and team.group:
            if m.user:
                uid = m.user.id.casefold()
                if uid not in names:
                    raise UserError('未核实群成员，请重新选择。')
                seen.add(uid)
                result.append('@' + names[uid])
            else:
                result.append('@所有人')
        cursor = end
    result.append(raw[cursor:].decode('utf-16-le'))
    remaining = ' '.join('@' + name for uid, name in names.items() if uid not in seen)
    return '\n'.join(part for part in (''.join(result).strip(), remaining) if part)


def send_comparison(account, receivers, title, pictures, extra, progress, *, mentions=None, attachment=None, inline=(), routing=None):
    if not account or not receivers or not title.strip() or len(pictures) != 2:
        raise UserError('请核对发送账号、文件名称、两个版本和接收人。')
    if routing is None:
        routing = mentions is not None and not inline
    if inline and (mentions is None or any(m.group not in {p.id for p in receivers if p.group} for m in inline)):
        raise UserError('请先核实每个群的提醒对象。')
    if routing:
        # A private copy can claim delivery only after every group has acknowledged it.
        receivers = sorted(receivers, key=lambda p: not p.group)
    chats = [(p, mentions[p.id] if mentions is not None and p.group else ()) for p in receivers]
    notice = Notice(*chats[0], extra=tuple(chats[1:]), account=account)
    validate_recipients(notice)
    files = (attachment,) if attachment else ()
    total = 3 + len(receivers) * (1 + len(files))
    def plain(text):
        return re.sub(r'\[(/?img)\]', r'【\1】', text.strip(), flags=re.I)
    bodies = {}
    everyone = {m.group for m in inline if not m.user}
    for team, users in chats:
        note = plain(comparison_note(extra, inline, team, users))
        bodies[team.id] = '\n' + note if note else ''
        if routing and team.person:
            bodies[team.id] += '\n' + plain(synced_groups(receivers))
    parts = [plain(title)]
    for i, data in enumerate(pictures, 1):
        stage = '上传旧版 JPG' if i == 1 else '上传新版 JPG'
        progress((i, total, stage))
        url = _upload_image(data, f'version-{i}.jpg', lambda n: progress((i+n, total, stage)))
        parts.append(f'[img]{url}[/img]')
    _deliver(notice, '\n'.join(parts), files, 3, progress, bodies=bodies, everyone=everyone)
