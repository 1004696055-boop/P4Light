"""Easy Collaboration (GCP) over the signed-in POPO CLI. Bind only advertised tools/fields."""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from html import escape
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

import popo
from perforce import UserError, escaped, stamp
from thumbnails import PHOTOSHOP, photoshop_png


def norm(key):
    return re.sub(r'[\s_.-]', '', key).casefold()


def parse_link(text):
    url = urlsplit(text.strip())
    if url.scheme not in ('https', 'http') or not re.fullmatch(r'[a-z0-9-]+\.' + re.escape(popo.PM_DOMAIN), url.netloc.lower()):
        raise UserError('请粘贴易协作单据的完整网页地址。')
    ids = set()
    for part in (url, urlsplit(url.fragment)):
        ids.update(re.findall(r'(?:^|/)(?:issues?|tickets?|tasks?|workitems?)/(?:detail/|show/)?(\d+)(?=/|$)', part.path, re.I))
        for key, values in parse_qs(part.query).items():
            if norm(key) in ('issueid', 'taskid', 'workitemid', 'ticketid') or (key == 'id' and 'issue' in part.path.lower()):
                ids.update(values)
    if len(ids) != 1 or not re.fullmatch('[1-9][0-9]*', next(iter(ids))):
        raise UserError('未识别到唯一单号，请复制打开单据详情后的地址。')
    return url.hostname, ids.pop()


def pm(action, host='', tool='', **values):
    args = ['pmmcp', action]
    if host:
        args += ['mcpTarget=gcp', 'gcpHost=' + host]
    if tool:
        args.append('toolName=' + tool)
    with TemporaryDirectory() as tmp:
        for key, value in values.items():
            path = Path(tmp) / (key + '.json')
            path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
            args.append(key + '=@file:' + str(path))
        result = popo.cli(*args)
    result = result.get('data', result)
    if action != 'tool_call':
        if isinstance(result, dict):
            for key in ('tools', 'schemas', 'instances', 'data'):
                if isinstance(result.get(key), list):
                    return result[key]
        return result
    try:
        reply = json.loads(result[0]['text'])
    except (ValueError, TypeError, KeyError, IndexError):
        raise UserError('未收到易协作可核实的回执，请查看单据后再操作。') from None
    if not isinstance(reply, dict) or reply.get('res_code') != 1 or reply.get('conflicts'):
        msg = reply.get('res_msg') if isinstance(reply, dict) else None
        detail = (reply.get('data') or {}) if isinstance(reply, dict) else {}
        errors = (detail.get('errors') or {}) if isinstance(detail, dict) else {}
        if isinstance(errors, dict) and isinstance(errors.get('issue'), list):
            msg = '；'.join(f"{i.get('name', '')}：{i.get('msg', '')}" for i in errors['issue']) or msg
        raise UserError('易协作：' + str(msg or '未确认操作，请核对单据。')[:300])
    data = reply.get('data')
    if isinstance(data, dict) and (data.get('conflicts') or data.get('success') is False):
        raise UserError('易协作返回冲突或操作失败，请重新读取单据。')
    return data


def call(host, name, **args):
    return pm('tool_call', host, name, arguments=args)


def put_image(draft, info, image):
    from http.client import HTTPSConnection, HTTPException
    upload = draft['upload']
    target = urlsplit(upload['url'])
    attachment = upload['attachment']
    if (target.scheme != 'https' or not (target.hostname or '').endswith('.' + popo.PM_DOMAIN) or
            target.username or target.password or target.port not in (443, None) or upload['method'].upper() != 'PUT' or
            any(attachment.get(k) != v for k, v in info.items()) or not attachment.get('sign')):
        raise UserError('易协作上传目标或文件信息不符，未传输图片。')
    channel = HTTPSConnection(target.hostname, timeout=120)
    try:
        channel.request('PUT', target.path + ('?' + target.query if target.query else ''), body=image, headers=upload['headers'])
        response = channel.getresponse()
        if not 200 <= response.status < 300:
            raise UserError(f'图片存储未确认上传（HTTP {response.status}），尚未挂到单据。')
    except (OSError, HTTPException):
        raise UserError('无法连接易协作图片存储，尚未挂到单据。') from None
    finally:
        channel.close()
    return attachment


IMAGE_TOOLS = {'preUploadAttachment', 'uploadAttachment', 'create_issue_comment',
               'get_issue_attachments', 'get_issue_journals'}


@lru_cache(maxsize=8)
def schemas(host):
    available = {t['name'] for t in pm('list_tool', host)}
    needed = {'get_issue_base', 'getIssueForm', 'getIssueFieldOptions', 'update_issue', 'getTimeEntryOptions',
              'get_user_info', 'saveOrUpdateTimeEntries'} | IMAGE_TOOLS
    if not {'get_issue_base', 'getIssueForm'} <= available:
        raise UserError('当前易协作实例未开放单据读取接口。')
    result = pm('tool_schema', host, toolNames=sorted(needed & available))
    return {t['name']: t['inputSchema']['properties'] for t in result}


@dataclass
class Field:
    label: str
    value: object
    display: str
    kind: str
    editable: bool
    choices: list

    def convert(self, raw):
        if not self.editable or raw is None or not str(raw).strip() or str(raw).strip().lower() == 'none':
            raise UserError(f'请填写「{self.label}」的有效值，或取消勾选。')
        try:
            if self.choices:
                return next(v for _, v in self.choices if str(v) == str(raw))
            text = str(raw).strip()
            if self.kind in ('localdate', 'date'):
                return date.fromisoformat(text).isoformat()
            if self.kind in ('float', 'number', 'decimal'):
                value = float(text)
                if not math.isfinite(value):
                    raise ValueError
                return value
            if self.kind in ('integer', 'int', 'issue'):
                return int(text)
            return text
        except (StopIteration, TypeError, ValueError, OverflowError):
            raise UserError(f'「{self.label}」格式不正确，请检查数值、日期或候选项。') from None


def field_value(issue, key):
    if key.startswith('cf_'):
        return (issue.get('custom_field_values') or {}).get(key[3:])
    return issue.get(key)


def options(items):
    result = {}
    for item in items:
        key = item.get('id')
        if key is None or item.get('disabled') or item.get('active') is False:
            continue
        name = item.get('name') or str(key)
        if item.get('mail'):
            name += ' · ' + item['mail'].split('@')[0]
        result[key] = name
    return [(name, key) for key, name in result.items()]


def unit(instance, key):
    return instance.get(key + '_unit_label') or ('小时' if instance.get(key + '_unit') == 'HOURS' else '人天')


def make_fields(form, detail, opts, time, spec, account):
    issue = form['issue']
    core = [item for group in detail['core_fields'] for item in group]
    shown = {f['key']: f for f in core + detail['cf_fields']}
    props = spec.get('update_issue', {}).get('issue', {}).get('properties', {})
    fields = {}
    for item in form['fields']:
        custom = item['type'] == 'CUSTOM'
        fid = str(item['id'])
        key = 'cf_' + fid if custom else fid
        kind = item['format'].lower()
        choice = opts.get('custom_fields' if custom else 'core_fields', {}).get(fid, {})
        choices = options(choice.get('options') or item.get('options') or [])
        if kind in ('bool', 'boolean'):
            choices = [('是', '1'), ('否', '0')]
        value = field_value(issue, key)
        display = shown.get(key, {}).get('value')
        if display is None:
            display = next((n for n, v in choices if str(v) == str(value)), value)
        writable = ('custom_field_values' if custom else key) in props and not item.get('readonly')
        # The detail view can forbid inline edits even for required, writable edit-form fields.
        writable = writable and not item.get('multiple') and item.get('readonly') is False
        writable = writable and (bool(choices) or kind in {'text','string','localdate','date','float','integer','int','number','decimal','issue'})
        fields[key] = Field(item['name'].strip(), value, str(display) if display is not None else '', kind, writable, choices)
    for key, item in shown.items():
        if key not in fields:
            fields[key] = Field(item['name'], item.get('value'), str(item.get('value') or ''), '', False, [])
    instance = account['instance']
    estimate_unit = unit(instance, 'estimated_hours')
    spent_unit = unit(instance, 'time_entry')
    if 'estimated_hours' in fields:
        fields['estimated_hours'].label += f'（{estimate_unit}）'
    if 'total_spent_hours' in fields:
        fields['total_spent_hours'].label += f'（{spent_unit}）'
    if time:
        total = time['list']['current']['currentIssueTime']
        fields['time_entries'] = Field('工时登记 · 本单合计', total, f'{total:g} {spent_unit}', '', False, [])
        activities = options(time['activities'])
        if (time.get('can_edit') and detail['role'].get('log_time') and activities and
                'time_entry' in spec.get('saveOrUpdateTimeEntries', {}) and
                str(time['time_entry'].get('user_id')) == str(account['user']['id'])):
            default = time.get('time_entry') or {}
            activity = default.get('activity_id')
            fields['time:hours'] = Field(f'登记工时 · 新增{spent_unit}', None, '', 'float', True, [])
            day = default.get('spent_on') or date.today().isoformat()
            fields['time:spent_on'] = Field('登记日期', day, day, 'date', True, [])
            fields['time:activity_id'] = Field('工时类型', activity, next((n for n, k in activities if k == activity), ''), 'activity', True, activities)
            fields['time:comments'] = Field('工时备注', '', '', 'text', True, [])
            order = [k for k in fields if not k.startswith('time:')]
            index = order.index('time_entries') + 1
            order[index:index] = [k for k in fields if k.startswith('time:')]
            fields = {k: fields[k] for k in order}
    return fields


def post_pictures(host, number, paths):
    mounted = []
    for path in paths:
        before = stamp(path)
        if not before or path.suffix.lower() not in PHOTOSHOP:
            raise UserError('请先同步 PSD / PSB 到本地。')
        image = photoshop_png(path)
        if stamp(path) != before:
            raise UserError('提取合成图时文件发生变化，请重新核对。')
        info = {'filename': path.with_suffix('.png').name, 'filesize': len(image),
                'digest': hashlib.md5(image).hexdigest(), 'content_type': 'image/png'}
        draft = call(host, 'preUploadAttachment', **info)
        attachment = put_image(draft, info, image)
        saved = call(host, 'uploadAttachment', id=number, attachments=[attachment])
        if (len(saved) != 1 or saved[0].get('container_id') != number or saved[0].get('container_type') != 'Issue' or
                any(saved[0].get(k) != v for k, v in info.items())):
            raise UserError('图片附件回执不符，请检查单据。')
        mounted.append(saved[0])
    ids = {r['id'] for r in call(host, 'get_issue_attachments', id=number)['list']}
    if any(r['id'] not in ids for r in mounted):
        raise UserError('未能核实单据图片附件，请检查单据。')
    tags = [f'<img src="/attachments/{r["id"]}/{escape(r["filename"])}" data-is-open-in-new-tab="true">' for r in mounted]
    comment = call(host, 'create_issue_comment', journalized_id=number, notes='<br>'.join(tags))
    history = call(host, 'get_issue_journals', id=number, preview=10)['list']
    record = next((str(r) for r in history if r['id'] == comment), '')
    if '<img' not in record or any(f'/attachments/{r["id"]}/' not in record for r in mounted):
        raise UserError('图片已挂为附件，但未核实图文显示，请查看单据动态。')
    return {'attachments': [(r['filename'], r['id']) for r in mounted], 'comment': comment}


@dataclass
class Ticket:
    host: str
    number: int
    title: str
    fields: dict
    lock: int | None
    can_attach: bool
    required: tuple
    user_id: str
    receipt: dict = field(default_factory=dict, init=False, compare=False)

    @property
    def link(self):
        return f'https://{self.host}/v6/my?issue_id={self.number}'

    @property
    def path_key(self):
        hits = [k for k, f in self.fields.items() if norm(f.label) in ('p4v地址', 'p4v路径')
                and f.editable and f.kind in ('string', 'text')]
        return hits[0] if len(hits) == 1 else None

    def payload(self, changes):
        if not changes:
            return {}
        if self.lock is None:
            raise UserError('单据没有版本号，请刷新后再操作。')
        patch = {'lock_version': self.lock}
        entry = {}
        for key, raw in changes.items():
            value = self.fields[key].convert(raw)
            if key.startswith('cf_'):
                patch.setdefault('custom_field_values', {})[key[3:]] = str(value)
            elif key.startswith('time:'):
                entry[key[5:]] = value
            else:
                patch[key] = value
        missing = [self.fields[k].label for k in self.required if k not in changes]
        if missing and len(patch) > 1:
            raise UserError('单据还有必填项，请在「选择易协作字段」中填写：' + '、'.join(missing))
        payload = {'id': self.number, 'issue': patch}
        if entry:
            if entry.get('hours', 0) <= 0:
                raise UserError('请勾选「登记工时」并按显示的单位填写正数。')
            for key in ('spent_on', 'activity_id'):
                field = self.fields['time:' + key]
                entry[key] = field.convert(entry.get(key, field.value))
            payload['time_entry'] = entry
        return payload

    def update(self, changes, pictures=()):
        self.receipt.clear()
        if not changes and not pictures:
            return
        if pictures and not self.can_attach:
            raise UserError('该单据未开放上传图片或图文评论。')
        payload = self.payload(changes)
        current = read_form(self.host, self.number)['issue']
        if current.get('lock_version') != self.lock or current.get('subject') != self.title:
            raise UserError('单据已变化，请重新读取并核对，未写入。')
        if pictures:
            try:
                self.receipt.update(post_pictures(self.host, self.number, pictures))
            except Exception as exc:
                raise UserError(f'图片同步未确认，未继续修改字段。请先核对附件与动态，避免重复上传。\n{exc}') from exc
        if not payload:
            return
        done = '图片已同步。' if pictures else ''
        if len(payload['issue']) > 1:
            # Some successful GCP updates have no standard response envelope. Never retry a write.
            failure = None
            try:
                call(self.host, 'update_issue', id=self.number, issue=payload['issue'])
            except UserError as exc:
                failure = exc
            try:
                saved = read_form(self.host, self.number)['issue']
                if any(not matches(self.fields[k], field_value(saved, k), v) for k, v in changes.items() if not k.startswith('time:')):
                    raise failure or UserError('回读值与写入清单不一致，请检查权限或其他人的修改。')
            except Exception as exc:
                raise UserError(done + '字段写入未确认：' + str(exc)) from exc
            self.receipt['fields'] = True
            done += '字段已更新。'
        if 'time_entry' in payload:
            try:
                self.receipt['time_id'] = self.log_time(current['project_id'], payload['time_entry'])
            except Exception as exc:
                raise UserError(done + '工时未确认，请先查看明细，不要重复登记。\n' + str(exc)) from exc

    def log_time(self, project, entry):
        def read():
            return call(self.host, 'getTimeEntryOptions', id=self.number, project_id=project)['options']
        opts = read()
        current = opts['list']['current']
        if (not opts['can_edit'] or str(opts['time_entry']['user_id']) != self.user_id or
                not math.isclose(current['currentIssueTime'], self.fields['time_entries'].value)):
            raise UserError('账号、权限或工时已变化，请重新读取。')
        before = {e['id'] for e in current['currentIssueTimeEntry']}
        row = dict(entry, user_id=self.user_id, project_id=project, issue_id=self.number)
        call(self.host, 'saveOrUpdateTimeEntries', id=self.number, time_entry=[row])
        saved = read()['list']['current']
        new = [e for e in saved['currentIssueTimeEntry'] if e['id'] not in before]
        if (len(new) != 1 or not math.isclose(new[0]['hours'], entry['hours']) or
                any(str(new[0].get(k)) != str(v) for k, v in row.items() if k != 'hours')):
            raise UserError('新增记录与本次清单不符。')
        return new[0]['id']


def matches(field, actual, expected):
    if actual is None:
        return False
    if field.kind in ('float', 'number', 'decimal'):
        return math.isclose(float(actual), float(expected))
    return str(actual).replace('\r\n', '\n') == str(expected)


def read_form(host, number):
    form = call(host, 'getIssueForm', issue={'id': number})
    if not form or form['issue'].get('id') != number or not form['issue'].get('subject'):
        raise UserError('返回的单号不符或无读取权限。')
    return form


def load(link):
    host, number = parse_link(link)
    number = int(number)
    spec = schemas(host)
    with ThreadPoolExecutor(max_workers=3) as pool:
        if 'get_user_info' not in spec:
            raise UserError('当前实例无法核对工时和工作量单位，请联系管理员。')
        account = pool.submit(call, host, 'get_user_info')
        base = pool.submit(call, host, 'get_issue_base', id=number)
        form = read_form(host, number)
        issue = form['issue']
        context = {k: issue[k] for k in ('id', 'project_id', 'tracker_id')}
        options_spec = spec.get('getIssueFieldOptions', {})
        names = options_spec.get('core_fields', {}).get('items', {}).get('properties', {}).get('name', {}).get('enum', [])
        core = [{'name': f['id'].upper()} for f in form['fields'] if str(f['id']).upper() in names and not f.get('readonly') and not f.get('multiple')]
        custom = [{'id': int(f['id'])} for f in form['fields'] if f['type'] == 'CUSTOM' and f['format'].lower() in ('user','list','version','cascader')]
        opts = pool.submit(call, host, 'getIssueFieldOptions', issue=context, core_fields=core, custom_fields=custom) if options_spec else None
        time = pool.submit(call, host, 'getTimeEntryOptions', id=number, project_id=context['project_id']) if 'getTimeEntryOptions' in spec and any(f['id'] == 'time_entries' for f in form['fields']) else None
        detail = base.result()
        if not detail or any(detail['base'].get(k) != v for k, v in context.items()):
            raise UserError('详情和表单不一致，请刷新后再试。')
        user = account.result()
        fields = make_fields(form, detail, opts.result() if opts else {}, time.result()['options'] if time else {}, spec, user)
    required = []
    for item in form['fields']:
        key = ('cf_' if item['type'] == 'CUSTOM' else '') + str(item['id'])
        if item.get('required') and fields[key].editable and fields[key].value in (None, ''):
            required.append(key)
    enabled = {f['id'] for f in form['fields'] if not f.get('readonly')}
    pictures = IMAGE_TOOLS <= spec.keys() and {'comments','attachment_ids'} <= enabled
    return Ticket(host, number, issue['subject'], fields, issue.get('lock_version'), pictures, tuple(required), str(user['user']['id']))


@dataclass
class Write:
    ticket: Ticket
    changes: dict
    pictures: list

    @property
    def updates(self):
        return bool(self.changes or self.pictures)

    def field_rows(self, include_unchanged=False):
        values = self.changes.copy()
        if 'time:hours' in values:
            for k in ('time:spent_on', 'time:activity_id'):
                values.setdefault(k, self.ticket.fields[k].value)
        for key in (self.ticket.fields if include_unchanged else values):
            f = self.ticket.fields[key]
            value = values.get(key)
            target = next((name for name, v in f.choices if str(v) == str(value)), str(value)) if key in values else None
            yield f.label, f.display or '未设置', target

    def target(self, p, rels, pictures=False):
        key = self.ticket.path_key
        changes = self.changes.copy()
        if key in changes:
            changes[key] = '\n'.join(p.cfg.depot + '/' + rel for rel in rels)
        if pictures or self.pictures:
            paths = [p.path(rel) for rel in rels if Path(rel).suffix.lower() in PHOTOSHOP]
            if not paths:
                raise UserError('请选择 PSD / PSB 文件，或取消勾选同步图片。')
            self.pictures = paths
        self.ticket.payload(changes)
        self.changes = changes

    def apply(self, p):
        self.ticket.receipt.clear()
        for path in self.pictures:
            p.published_file(path)
            if p.run('diff', '-se', escaped(str(path)), timeout=600):
                raise UserError('图片与已提交版本不一致，已停止同步。')
        self.ticket.update(self.changes, self.pictures)
