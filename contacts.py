"""POPO address book and shared recipient rows. No login credentials are stored here."""
from dataclasses import replace
import io
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler

from PIL import Image, ImageOps
from shiboken6 import isValid
from PySide6.QtCore import QObject, QTimer, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QLineEdit, QListWidget, QListWidgetItem, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem)

import popo
from perforce import UserError
from widgets import Jobs, ROLE, button, font, tone


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def avatar_image(url):
    u = urlsplit(url)
    if u.scheme != 'https' or u.netloc not in popo.AVATAR_HOSTS:
        return None
    limit = 2 * 1024 * 1024
    with build_opener(NoRedirect).open(url, timeout=5) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        return None
    with Image.open(io.BytesIO(data), formats=('JPEG', 'PNG', 'GIF', 'WEBP', 'BMP')) as source:
        if source.width * source.height > 12_000_000:
            return None
        out = io.BytesIO()
        ImageOps.fit(source.convert('RGBA'), (88, 88), Image.Resampling.LANCZOS).save(out, 'PNG')
        return out.getvalue()


class ContactBook(QObject):
    changed = Signal()

    def __init__(self, directory):
        super().__init__()
        self.path = directory / 'popo-contacts.sqlite3'
        self.jobs = Jobs(3)
        self.account = ''
        self.favorites = {}
        self.profiles = {}
        self.images = {}

    def use(self, account):
        if self.account == account:
            return
        self.jobs.pool.clear()
        self.account = account
        self.favorites.clear()
        self.profiles.clear()
        self.images.clear()
        if account and self.path.exists():
            with closing(sqlite3.connect(self.path)) as db:
                for uid, name, real, dept, url, suffix in db.execute(
                        'SELECT uid,name,real,dept,url,suffix FROM favorites WHERE account=? ORDER BY rowid DESC', (account,)):
                    self.favorites[uid.casefold()] = popo.Contact(uid, name, real, dept, avatar=url, position=suffix)
        self.changed.emit()

    def match(self, query):
        return [p for p in self.favorites.values() if query.casefold() in
                ' '.join((p.display, p.name, p.id, p.position, p.department)).casefold()]

    def save(self, person, suffix):
        # None removes a favorite. Labels are local display metadata, not part of a POPO name or @.
        if not self.account or not (person.person or person.group):
            raise UserError('请先登录 POPO，选择同事或已加入的群聊。')
        key = person.id.casefold()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS favorites(account TEXT, uid TEXT COLLATE NOCASE,
                        name TEXT, real TEXT, dept TEXT, url TEXT, suffix TEXT, PRIMARY KEY(account,uid))''')
            if suffix is None:
                db.execute('DELETE FROM favorites WHERE account=? AND uid=?', (self.account, person.id))
            else:
                url = person.avatar if not urlsplit(person.avatar).query else ''
                db.execute('INSERT OR REPLACE INTO favorites VALUES(?,?,?,?,?,?,?)',
                           (self.account, person.id, person.name, person.real_name, person.department, url, suffix))
        self.favorites.pop(key, None)
        if suffix is not None:
            self.favorites = {key: replace(person, member_lookup=None, position=suffix), **self.favorites}
        self.changed.emit()

    def visible(self, person):
        # Called only for rendered rows. team_info_query often returns just email and name.
        key = person.id.casefold()
        favorite = self.favorites.get(key)
        if not person.avatar:
            person = self.profiles.get(key) or favorite or person
        if self.account and not person.avatar and person.person and key not in self.profiles:
            account = self.account
            self.profiles[key] = None
            def lookup():
                return next((p for p in popo.search(key.partition('@')[0], False) if p.id.casefold() == key), None)
            def done(ok, result):
                if ok and result and self.account == account:
                    self.profiles[key] = result
                    self.changed.emit()
            self.jobs.start(lookup, done, priority=-1)
        url = person.avatar
        if self.account and url and url not in self.images:
            account = self.account
            self.images[url] = None
            def loaded(ok, data):
                if ok and data and self.account == account:
                    picture = QPixmap()
                    if picture.loadFromData(data):
                        self.images[url] = picture
                        self.changed.emit()
            self.jobs.start(lambda: avatar_image(url), loaded)
        suffix = (favorite.position if favorite else '') or person.position
        if not suffix and person.department:
            suffix = '部门：' + person.department
        return person, suffix, self.images.get(url)


def identity(person):
    return '群号 ' + person.id if person.group else person.id


class ContactDelegate(QStyledItemDelegate):
    def __init__(self, view, book):
        super().__init__(view)
        self.book = book
        if book:
            book.changed.connect(view.viewport().update)

    def sizeHint(self, option, index):
        return QSize(240, 54)

    def paint(self, painter, option, index):
        person = index.data(ROLE)
        if not person:
            return super().paint(painter, option, index)
        style = QStyleOptionViewItem(option)
        self.initStyleOption(style, index)
        style.text = ''
        style.widget.style().drawControl(QStyle.CE_ItemViewItem, style, painter, style.widget)
        pad = 34 if index.data(Qt.CheckStateRole) is not None else 10
        self.draw(painter, option.rect.adjusted(pad, 0, -8, 0), person, index.data(ROLE+1))

    def draw(self, painter, rect, person, detail=None):
        painter.save()
        painter.setClipRect(rect)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if self.book:
            person, suffix, picture = self.book.visible(person)
        else:
            suffix, picture = person.position, None
        square = QRect(rect.left(), rect.top() + (rect.height()-34)//2, 34, 34)
        mask = QPainterPath()
        mask.addEllipse(QRectF(square))
        painter.save()
        painter.setClipPath(mask)
        if picture:
            painter.drawPixmap(square, picture)
        else:
            painter.fillRect(square, QColor(tone('segment')))
            painter.setFont(font(13, True))
            painter.setPen(QColor(tone('muted')))
            painter.drawText(square, Qt.AlignCenter, '群' if person.group else person.display[:1])
        painter.restore()
        line = rect.adjusted(44, 4, 0, 0)
        line.setHeight(23)
        name = font(13, True)
        small = font(12)
        width = max(0, line.width())
        if suffix:
            width -= min(width // 2, QFontMetrics(small).horizontalAdvance(suffix)+10)
        title = QFontMetrics(name).elidedText(person.display, Qt.ElideRight, width)
        painter.setFont(name)
        painter.setPen(QColor(tone('ink')))
        painter.drawText(line, Qt.AlignVCenter, title)
        painter.setFont(small)
        painter.setPen(QColor(tone('contactSuffix')))
        tail = line.adjusted(QFontMetrics(name).horizontalAdvance(title)+9, 0, 0, 0)
        painter.drawText(tail, Qt.AlignVCenter, QFontMetrics(small).elidedText(suffix, Qt.ElideRight, max(0, tail.width())))
        detail = detail or identity(person)
        painter.drawText(line.translated(0, 20), Qt.AlignVCenter, QFontMetrics(small).elidedText(detail, Qt.ElideRight, line.width()))
        painter.restore()


class ContactList(QListWidget):
    def __init__(self, book):
        super().__init__()
        self.setObjectName('results')
        self.setItemDelegate(ContactDelegate(self, book))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

    def add_contact(self, person, checked=None, detail=None):
        text = f'{person.display}　{person.department}\n{detail or identity(person)}'
        item = QListWidgetItem(text)
        item.setToolTip(text)
        item.setData(ROLE, person)
        if detail:
            item.setData(ROLE+1, detail)
        if checked is not None:
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.addItem(item)
        return item

    def show_targets(self, notice):
        self.clear()
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setFixedHeight(min(2, len(notice.recipients))*54+4)
        for contact, users in notice.recipients:
            detail = identity(contact) if contact.group else '单聊 · ' + contact.id
            if users:
                detail += '　' + '  '.join('@' + u.display for u in users)
            self.add_contact(contact, detail=detail)


class ContactSearch(QLineEdit):
    found = Signal(object, str)

    def __init__(self, owner, book, jobs):
        super().__init__(owner)
        self.book, self.jobs = book, jobs
        self.account = book.account if book else ''
        self.setClearButtonEnabled(True)
        self.setPlaceholderText('搜索同事或群聊 · 姓名、账号、群名、群号')
        self.switch = button('最近群聊', self.switch_view, style='flat')
        self.more = button('更多群聊', lambda: self.lookup(self.page + 1), style='flat')
        self.more.hide()
        self.timer = QTimer(self, singleShot=True, interval=320)
        self.timer.timeout.connect(self.lookup)
        self.generation = 0
        self.hits = {}
        self.textChanged.connect(self.refresh)
        self.returnPressed.connect(self.lookup)
        owner.finished.connect(self.cancel)

    def cancel(self):
        self.timer.stop()
        self.generation += 1
        self.more.hide()

    def refresh(self):
        self.cancel()
        self.switch.setText('最近群聊')
        query = self.text().strip()
        local = self.book.match(query) if self.book else []
        self.hits = {p.id.casefold(): p for p in local}
        if query:
            self.timer.start()
            status = '正在搜索同事和群聊…'
        else:
            status = f'我的常用 · {len(local)} 项' if local else '输入姓名、账号、群名或群号即可搜索。'
        self.found.emit(local, status)

    def switch_view(self):
        if self.switch.text() == '我的常用':
            self.refresh()
        else:
            self.clear()
            self.lookup()

    def lookup(self, page=0):
        self.cancel()
        request, account, query = self.generation, self.account, self.text().strip()
        if not page and not query:
            self.switch.setText('我的常用')
            self.hits = {}
            self.found.emit([], '正在读取最近群聊…')
        def done(ok, result):
            if not isValid(self) or request != self.generation or (self.book and self.book.account != account):
                return
            if not ok:
                self.found.emit(list(self.hits.values()), str(result))
                return
            contacts, more, warning = result
            self.page = page
            self.more.setVisible(more)
            for person in contacts:
                if person.group or person.person:
                    self.hits.setdefault(person.id.casefold(), person)
            name = '同事和群聊' if query else '最近群聊'
            status = f'{name} · {len(self.hits)} 项' if self.hits else '没有匹配项'
            self.found.emit(list(self.hits.values()), status + (' · ' + warning if warning else ''))
        def work():
            # Skip obsolete queries that were still waiting for a worker.
            if request == self.generation:
                return popo.search_contacts(query, page)
        self.jobs.start(work, done)
