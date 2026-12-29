"""Local, read-only snapshots of uploads and issue links. No cached write permissions."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from popo import Contact, Mention
from perforce import UserError, check_rel


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def identity(cfg, rel):
    # Use the full Depot path, independent of the current browse root and tab.
    return encode([cfg.port.casefold(), cfg.user, cfg.depot + '/' + rel])


def source_key(cfg, source, stamp):
    return encode([cfg.port.casefold(), cfg.user, str(source).casefold(), stamp])


class History:
    def __init__(self, directory):
        self.path = directory / 'issue-history.sqlite3'

    @contextmanager
    def database(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, data TEXT, issue TEXT, notice TEXT, receipt TEXT)')
                db.execute('CREATE TABLE IF NOT EXISTS files (path TEXT, event INTEGER, data TEXT, origin TEXT)')
                db.execute('CREATE INDEX IF NOT EXISTS by_path ON files(path, event)')
                db.execute('CREATE INDEX IF NOT EXISTS by_origin ON files(origin)')
                db.execute('CREATE TABLE IF NOT EXISTS comparisons (path TEXT PRIMARY KEY, title TEXT, extra TEXT)')
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('CREATE TABLE IF NOT EXISTS comparison_receivers ('
                           'path TEXT REFERENCES comparisons(path) ON UPDATE CASCADE ON DELETE CASCADE, '
                           'account TEXT, data TEXT, PRIMARY KEY(path,account))')
                db.execute('CREATE TABLE IF NOT EXISTS comparison_inserts ('
                           'path TEXT REFERENCES comparisons(path) ON UPDATE CASCADE ON DELETE CASCADE, '
                           'account TEXT, source INTEGER, routing INTEGER, PRIMARY KEY(path,account))')
                db.execute('CREATE TABLE IF NOT EXISTS comparison_mentions ('
                           'path TEXT REFERENCES comparisons(path) ON UPDATE CASCADE ON DELETE CASCADE, '
                           'account TEXT, data TEXT, PRIMARY KEY(path,account))')
                yield db
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise UserError(f'本机关联记录读写失败：{exc}') from exc

    def draft(self, cfg, rel):
        with self.database() as db:
            return db.execute('SELECT title, extra FROM comparisons WHERE path=?', (identity(cfg, rel),)).fetchone()

    def receivers(self, cfg, rel, account):
        with self.database() as db:
            row = db.execute('SELECT data FROM comparison_receivers WHERE path=? AND account=?',
                             (identity(cfg, rel), account)).fetchone()
            return tuple(Contact(**fields) for fields in json.loads(row[0])) if row else ()

    def inserts(self, cfg, rel, account):
        with self.database() as db:
            row = db.execute('SELECT source,routing FROM comparison_inserts WHERE path=? AND account=?',
                             (identity(cfg, rel), account)).fetchone()
            return (bool(row[0]), bool(row[1])) if row else (False, False)

    def mentions(self, cfg, rel, account):
        with self.database() as db:
            row = db.execute('SELECT data FROM comparison_mentions WHERE path=? AND account=?',
                             (identity(cfg, rel), account)).fetchone()
            refs = []
            for pos, group, user in json.loads(row[0]) if row else ():
                if user and user.get('member_lookup'):
                    user['member_lookup'] = tuple(user['member_lookup'])
                refs.append(Mention(pos, group, Contact(**user) if user else None))
            return tuple(refs)

    def save_draft(self, cfg, rel, title, extra, *, account='', receivers=(), source=False, routing=False, mentions=()):
        key = identity(cfg, rel)
        with self.database() as db:
            # Text is shared; positions from another login must never bind to edited text.
            db.execute('DELETE FROM comparison_mentions WHERE path=? AND EXISTS '
                       '(SELECT 1 FROM comparisons WHERE path=? AND extra<>?)', (key, key, extra))
            db.execute('INSERT INTO comparisons VALUES(?,?,?) ON CONFLICT(path) DO UPDATE SET '
                       'title=excluded.title,extra=excluded.extra', (key, title, extra))
            if account:
                data = [dict(id=c.id, name=c.name, real_name=c.real_name, department=c.department,
                             avatar=c.avatar if not urlsplit(c.avatar).query else '') for c in receivers]
                db.execute('INSERT OR REPLACE INTO comparison_receivers VALUES(?,?,?)', (key, account, encode(data)))
                db.execute('INSERT OR REPLACE INTO comparison_inserts VALUES(?,?,?,?)', (key, account, source, routing))

                refs = []
                for m in mentions:
                    u = m.user
                    user = dict(id=u.id, name=u.name, real_name=u.real_name, department=u.department,
                                member_lookup=u.member_lookup) if u else None
                    refs.append((m.start, m.group, user))
                db.execute('INSERT OR REPLACE INTO comparison_mentions VALUES(?,?,?)', (key, account, encode(refs)))

    def read(self, cfg, rel):
        if not self.path.exists():
            return []
        with self.database() as db:
            rows = db.execute('''SELECT e.data, f.data, e.issue, e.notice, e.receipt
                                 FROM files f JOIN events e ON e.id=f.event
                                 WHERE f.path=? ORDER BY f.event DESC''', (identity(cfg, rel),))
            return [dict(json.loads(data), **json.loads(file), issue_state=issue, notice_state=notice,
                         receipt=json.loads(receipt)) for data, file, issue, notice, receipt in rows]

    def source_target(self, cfg, source, stamp):
        # A pinned external original may have been submitted under a different name.
        if self.path.exists() and stamp:
            with self.database() as db:
                rows = db.execute('SELECT DISTINCT path FROM files WHERE origin=? AND path IS NOT NULL',
                                  (source_key(cfg, source, stamp),)).fetchall()
                if len(rows) == 1:
                    server, user, target = json.loads(rows[0][0])
                    prefix = cfg.depot + '/'
                    if server == cfg.port.casefold() and user == cfg.user and target.startswith(prefix):
                        return check_rel(target[len(prefix):])
        raise UserError('未找到当前范围内唯一匹配的上传记录，请在 Depot 中选择已提交的文件。')

    def begin(self, cfg, rels, write, *, steps=(), change=None, description='', notice=None):
        # Store shared ticket and notification data once, even for a whole folder.
        data = dict(date=datetime.now().astimezone().isoformat(' ', timespec='seconds'),
                    user=cfg.user, client=cfg.client, server=cfg.port, change=change,
                    description=description, count=len(rels))
        issue_state = notice_state = ''
        if write:
            ticket = write.ticket
            data.update(link=ticket.link, number=ticket.number, title=ticket.title,
                        fields=list(write.field_rows(True)), pictures=[f.with_suffix('.png').name for f in write.pictures])
            issue_state = '未确认' if write.updates else '仅本机关联'
        if notice:
            data.update(recipients=notice.summary, body=notice.body, images=notice.images, attachments=notice.attachments)
            notice_state = '未确认'
        with self.database() as db:
            event = db.execute('INSERT INTO events(data,issue,notice,receipt) VALUES(?,?,?,?)',
                               (encode(data), issue_state, notice_state, '{}')).lastrowid
            for i, rel in enumerate(rels):
                key = identity(cfg, rel)
                info = dict(depot=cfg.depot + '/' + rel, local=str(Path(cfg.local) / rel), action='关联易协作')
                origin = None
                if steps:
                    step = steps[i]
                    origin = source_key(cfg, step.request.source, step.source_stamp)
                    info.update(source=str(step.request.source), size=step.source_stamp[0], action=step.label)
                    if not step.entry.rev:
                        # A newly added file must not inherit a deleted file's binding.
                        db.execute('UPDATE files SET path=NULL WHERE path=?', (key,))
                        db.execute('DELETE FROM comparisons WHERE path=?', (key,))
                db.execute('INSERT INTO files(path,event,data,origin) VALUES(?,?,?,?)', (key, event, encode(info), origin))
        return event

    def result(self, event, *, ticket=None, confirmed):
        with self.database() as db:
            state = '已确认' if confirmed else '未确认'
            if ticket:
                db.execute('UPDATE events SET issue=?,receipt=? WHERE id=?', (state, encode(ticket.receipt), event))
            else:
                db.execute('UPDATE events SET notice=? WHERE id=?', (state, event))

    def follow(self, cfg, steps):
        if not self.path.exists():
            return
        with self.database() as db:
            for step in steps:
                req = step.request
                old = identity(cfg, req.rel)
                if req.kind == 'move':
                    new = identity(cfg, req.dest)
                    db.execute('UPDATE files SET path=NULL WHERE path=?', (new,))
                    db.execute('UPDATE files SET path=? WHERE path=?', (new, old))
                    db.execute('DELETE FROM comparisons WHERE path=?', (new,))
                    db.execute('UPDATE comparisons SET path=? WHERE path=?', (new, old))
                elif req.kind == 'remote':
                    db.execute('UPDATE files SET path=NULL WHERE path=?', (old,))
                    db.execute('DELETE FROM comparisons WHERE path=?', (old,))
