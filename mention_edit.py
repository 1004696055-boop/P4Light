"""Group-scoped mentions in the comparison note; typed text is never an authorization."""
from dataclasses import replace
import re

from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QPlainTextEdit, QTextEdit
from shiboken6 import isValid

import popo
from widgets import ROLE


class MentionEdit(QPlainTextEdit):
    def __init__(self, owner, text, mentions):
        super().__init__(text, owner)
        self.owner = owner
        self.refs = mentions
        self.groups = ()
        self.rosters = {}
        self.popup = QListWidget(owner)
        self.popup.setObjectName('results')
        self.popup.setFocusPolicy(Qt.NoFocus)
        self.popup.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.popup.itemClicked.connect(self.pick)
        self.popup.hide()
        self.generation = 0
        self.timer = QTimer(self, singleShot=True, interval=270)
        self.timer.timeout.connect(self.lookup)
        self.document().contentsChange.connect(self.adjust_refs)
        self.cursorPositionChanged.connect(self.suggest)
        owner.finished.connect(self.dismiss)

    def set_groups(self, groups):
        self.groups = tuple(groups)
        self.refs = tuple(m for m in self.refs if any(m.group == g.id for g in self.groups))
        self.highlight()
        self.dismiss()

    def adjust_refs(self, pos, removed, added):
        # Editing inside a tag turns it back into plain text, never a stale UID.
        self.refs = tuple(m if m.end <= pos else replace(m, start=m.start+added-removed)
                          for m in self.refs if m.end <= pos or m.start >= pos+removed)
        self.highlight()

    def highlight(self):
        spans = []
        for m in self.refs:
            span = QTextEdit.ExtraSelection()
            span.cursor = self.textCursor()
            span.cursor.setPosition(m.start)
            span.cursor.setPosition(m.end, QTextCursor.KeepAnchor)
            span.format.setBackground(self.palette().highlight())
            span.format.setForeground(self.palette().highlightedText())
            spans.append(span)
        self.setExtraSelections(spans)

    def dismiss(self):
        self.timer.stop()
        self.generation += 1
        self.popup.hide()

    def focusOutEvent(self, event):
        self.dismiss()
        super().focusOutEvent(event)

    def suggest(self):
        self.dismiss()
        cursor = self.textCursor()
        if not self.hasFocus() or cursor.hasSelection():
            return
        cursor.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
        match = re.search(r'(?<![a-zA-Z0-9_.+-])[@＠]([\w.-]{0,48})$', cursor.selectedText())
        if not match:
            return
        self.start = cursor.selectionEnd() - len(match[0].encode('utf-16-le'))//2
        if any(m.start <= self.start < m.end for m in self.refs):
            return
        self.query = match[1].casefold()
        self.hits = {}
        if not self.groups:
            return self.show_hits('先在「发送给」勾选群聊，再输入 @')
        for g in self.groups:
            for person in self.rosters.get(g.id, ([], False))[0]:
                self.add(g, person)
        needed = any(g.id not in self.rosters or (self.query and self.rosters[g.id][1]) for g in self.groups)
        self.show_hits('正在查找群成员…' if needed else '')
        if needed:
            self.timer.start(270 if self.query else 0)

    def add(self, group, person, remote=False):
        fields = (person.name, person.real_name, person.department, person.id.partition('@')[0])
        def matches(value):
            chars = iter(value.casefold())
            return all(c in chars for c in self.query)
        if person.person and (remote or any(matches(v) for v in fields)):
            self.hits[group.id, person.id.casefold()] = (group, person)

    def lookup(self):
        generation, account, groups = self.generation, self.owner.account, self.groups
        query, known = self.query, dict(self.rosters)
        def work():
            if generation != self.generation or popo.auth_status() != account:
                raise popo.UserError('请重新核对 POPO 账号。')
            matches, more = [], False
            for group in groups:
                if generation != self.generation:
                    return
                if group.id not in known:
                    known[group.id] = popo.team_members(group)
                roster, limited = known[group.id]
                if query and limited:
                    hits, pending = popo.find_members(group, query, roster, limited)
                    matches.extend((group, p) for p in hits)
                    more |= pending
            return matches, more
        def done(ok, result):
            if not isValid(self) or generation != self.generation or self.owner.contacts.account != account:
                return
            if not ok:
                return self.show_hits('群成员查询失败，请重试 · ' + str(result))
            self.rosters.update(known)
            for g in groups:
                for person in known[g.id][0]:
                    self.add(g, person)
            matches, more = result
            for group, person in matches:
                self.add(group, person, True)
            self.show_hits('还有匹配项，请输入更完整的姓名或账号' if more else '')
        self.owner.contacts.jobs.start(work, done)

    def show_hits(self, hint):
        box = self.popup
        box.clear()
        def option(group, person):
            name = f'{person.display} · {person.id.split("@")[0]}  {person.department}' if person else '所有人 · 提醒全群'
            item = QListWidgetItem(f'{name}　｜{group.name} ({group.id})', box)
            item.setToolTip(item.text())
            item.setData(ROLE, (group, person))
        for group, user in self.hits.values():
            option(group, user)
        if not self.query or self.query in '所有人':
            for group in self.groups:
                option(group, None)
        if not hint and not self.query and any(self.rosters.get(g.id, ([], False))[1] for g in self.groups):
            hint = '大群仅返回部分成员，继续输入姓名或账号搜索'
        if hint or not box.count():
            info = QListWidgetItem(hint or '未找到群成员，请换用姓名或账号', box)
            info.setFlags(Qt.NoItemFlags)
            info.setToolTip(info.text())
        box.setCurrentRow(0 if self.hits or self.query == '所有人' else -1)
        point = self.viewport().mapTo(self.owner, self.cursorRect().bottomLeft()) + QPoint(0, 4)
        width = min(self.owner.width()-24, 460)
        height = min(6, box.count()) * max(28, box.sizeHintForRow(0)) + 6
        y = point.y() if point.y()+height < self.owner.height() else point.y()-height-self.cursorRect().height()-8
        box.setGeometry(min(point.x(), self.owner.width()-width-12), y, width, height)
        box.show()
        box.raise_()

    def pick(self, item):
        if not item or not item.data(ROLE):
            return
        group, user = item.data(ROLE)
        mention = popo.Mention(self.start, group.id, user)
        cursor = self.textCursor()
        cursor.setPosition(self.start, QTextCursor.KeepAnchor)
        cursor.insertText(mention.token + ' ')
        self.refs = tuple(sorted((*self.refs, mention), key=lambda m: m.start))
        self.highlight()
        self.dismiss()

    def unbound(self):
        raw = self.toPlainText().encode('utf-16-le')
        for m in reversed(self.refs):
            raw = raw[:2*m.start] + b' \x00' + raw[2*m.end:]
        return re.search(r'(?<![a-zA-Z0-9_.+-])[@＠]\w', raw.decode('utf-16-le')) is not None

    def keyPressEvent(self, event):
        box = self.popup
        if box.isVisible():
            if event.key() == Qt.Key_Escape:
                return self.dismiss()
            if event.key() in (Qt.Key_Up, Qt.Key_Down):
                return box.keyPressEvent(event)
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab) and box.currentItem():
                return self.pick(box.currentItem())
        super().keyPressEvent(event)
