from __future__ import annotations

import os
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from shiboken6 import isValid
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIntValidator, QKeySequence, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog,
    QFormLayout, QGraphicsView, QGraphicsScene, QHBoxLayout, QHeaderView, QInputDialog, QKeySequenceEdit, QMessageBox, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
    QTableWidget, QTableWidgetItem, QTreeWidgetItem, QVBoxLayout, QWidget)

import cache_store
import issues
import popo
from changes import Request, plan
from contacts import ContactList, ContactSearch
from perforce import Profile, P4, UserError, check_rel, join, stamp
from thumbnails import PHOTOSHOP, PREVIEWABLE, local_preview
from widgets import (ACCENT, DIM, INK, ROLE, ComboBox, RowTree, tone, busy, button, error, human, icon, label, line, pretty_date, row, shortcut_text)


class Dialog(QDialog):
    def __init__(self, owner, title, width=580):
        super().__init__(owner)
        self.setWindowTitle(title + ' · 轻传')
        self.setMinimumWidth(width)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(25, 22, 25, 22)
        self.body.setSpacing(13)
        self.body.addWidget(label(title, 20, INK, True))
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

    def note(self, text, color=DIM):
        info = label(text, 12, color)
        info.setWordWrap(True)
        info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(info)
        return info

    def actions(self, text, danger=False, extra=None):
        self.confirm = button(text, self.accept, style='danger' if danger else 'primary')
        self.body.addSpacing(3)
        self.body.addLayout(row(*([extra] if extra else []), None, button('取消', self.reject), self.confirm))


def table(headings, count):
    grid = QTableWidget(count, len(headings))
    grid.setHorizontalHeaderLabels(headings)
    grid.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    grid.verticalHeader().hide()
    grid.verticalHeader().setDefaultSectionSize(36)
    grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    grid.setShowGrid(False)
    grid.setMinimumHeight(min(270, 43 + 36*max(count, 2)))
    grid.setMaximumHeight(300)
    grid.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    return grid


def cell(text, edit=False):
    item = QTableWidgetItem(text)
    item.setToolTip(text)
    if not edit:
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


class P4Login(Dialog):
    def __init__(self, owner, cfg):
        super().__init__(owner, '登录 P4', 480)
        self.cfg = cfg
        self.note('服务器　' + cfg.port, INK)
        form = QFormLayout()
        form.setSpacing(12)
        self.user = QLineEdit(cfg.user)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText('输入 P4 密码')
        form.addRow('P4 用户名', self.user)
        form.addRow('密码', self.password)
        self.body.addLayout(form)
        self.note('P4 与 POPO 独立登录。密码仅用于本次验证，不在轻传中保存。')
        self.actions('登录')
        self.user.returnPressed.connect(self.password.setFocus)
        self.password.returnPressed.connect(self.accept)
        self.finished.connect(self.password.clear)
        (self.password if cfg.user else self.user).setFocus()

    def accept(self):
        cfg = replace(self.cfg, user=self.user.text().strip())
        password = self.password.text()
        self.password.clear()
        if not cfg.user or not password:
            return error(self, '请填写 P4 用户名和密码。')
        try:
            busy(self, '正在验证 P4 登录…', lambda _: P4(cfg).login(password))
        except Exception as exc:
            self.password.setFocus()
            return error(self, exc, 'P4 登录')
        finally:
            password = None
        self.cfg = cfg
        super().accept()


class Checkout(Dialog):
    def __init__(self, owner, rels):
        super().__init__(owner, '查证 · Checked Out', 820)
        self.p = owner.p
        self.files = ComboBox()
        self.files.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.files.setMinimumContentsLength(30)
        for rel in rels:
            self.files.addItem(rel, rel)
        self.files.setEnabled(len(rels) > 1)
        self.chat = button('POPO 单聊', lambda: owner.chat_uploader(self.author))
        controls = row(self.files, button('刷新', self.refresh, 'refresh', 'flat'), self.chat)
        controls.setStretchFactor(self.files, 1)
        self.body.addLayout(controls)
        self.summary = self.note('', INK)
        self.body.addWidget(line())
        self.status = self.note('')
        self.grid = table(['用户', '锁定', '动作', '工作区', '待处理更改列表'], 0)
        header = self.grid.horizontalHeader()
        for i, width in [(0, 135), (1, 132), (2, 112), (4, 156)]:
            header.setSectionResizeMode(i, QHeaderView.Interactive)
            self.grid.setColumnWidth(i, width)
        self.grid.setMinimumHeight(154)
        self.body.addWidget(self.grid)
        self.body.addLayout(row(None, button('关闭', self.reject)))
        self.files.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        rel = self.files.currentData()
        path = self.p.cfg.depot + '/' + rel
        self.files.setToolTip(path)
        self.grid.setRowCount(0)
        self.summary.setText(path)
        self.chat.setEnabled(False)
        try:
            latest, opened = busy(self, '正在查询最新提交与签出状态…', lambda _: self.p.checkout(rel))
        except Exception as exc:
            self.status.setText('查询失败，锁定状态未知：' + str(exc))
            return
        if latest:
            self.author = latest['user0']
            self.chat.setText('联系上传人 · ' + self.author)
            self.chat.setEnabled(True)
            date = datetime.fromtimestamp(int(latest['time0'])).strftime('%Y-%m-%d  %H:%M')
            self.summary.setText(f'最近上传人　{latest["user0"]}　·　{date}　·　#{latest["rev0"]}　·　CL {latest["change0"]}\n{path}')
        else:
            self.summary.setText('暂无可见的提交版本\n' + path)
        self.status.setText(f'当前签出　{len(opened)} 条' if opened else '当前没有可见的签出记录')
        self.grid.setRowCount(len(opened))
        for i, values in enumerate(opened):
            for j, value in enumerate(values):
                self.grid.setItem(i, j, cell(str(value)))


class HelperSend(Dialog):
    def __init__(self, owner, account, files, depot):
        super().__init__(owner, '发送到 POPO 文件管理助手', 600)
        self.note(f'接收方　{account} 的文件传输助手　·　仅发给自己', INK)
        self.note('发送所选 Depot 版本，不会覆盖工作区文件。' if depot else '发送当前本地原件，不会提交到 P4。')
        grid = table(['文件', '版本', '大小'], len(files))
        for col in (1, 2):
            grid.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            grid.setColumnWidth(col, 100)
        for i, (file, version) in enumerate(files):
            grid.setItem(i, 0, cell(file.rel if depot else str(file)))
            grid.setItem(i, 1, cell(f'#{file.rev}' if depot else '本地'))
            grid.setItem(i, 2, cell(human(file.size if depot else version[0])))
        self.body.addWidget(grid)
        self.preview = QCheckBox('同时发送内嵌原尺寸 JPG（不缩小）')
        include_images = any(Path(f.name).suffix.lower() in PREVIEWABLE for f, _ in files)
        self.preview.setChecked(include_images)
        self.preview.setVisible(include_images)
        self.body.addWidget(self.preview)
        self.actions(f'发送 {len(files)} 个文件')


def send_helper(owner, selected, depot=None):
    try:
        files = [(f, f.rev if depot else stamp(f)) for f in selected]
        if any(not version for _, version in files):
            raise UserError('文件不存在或没有已提交版本，请刷新后重试。')
        account = busy(owner, '正在核对 POPO 登录账号…', lambda _: popo.auth_status())
        if not account:
            raise UserError('无法确认当前 POPO 账号，请在设置中重新登录。')
        dialog = HelperSend(owner, account, files, depot)
        accepted = dialog.exec()
        preview = dialog.preview.isChecked()
        dialog.deleteLater()
        if not accepted:
            return
        busy(owner, (0, 1, '正在核对文件助手账号…'),
             lambda progress: popo.send_helper_files(account, files, depot, preview, progress))
        QMessageBox.information(owner, 'POPO', f'已发送 {len(files)} 个文件到文件传输助手。')
    except Exception as exc:
        error(owner, exc, '发送到文件传输助手未完成')


class NewWorkspace(Dialog):
    def __init__(self, owner, cfg):
        super().__init__(owner, '新建本机工作区', 590)
        self.cfg = cfg
        self.note(f'{cfg.user}  ·  {cfg.port}')
        self.name = QLineEdit(cfg.client or cfg.user + '_' + os.environ.get('COMPUTERNAME', 'PC'))
        self.depot = QLineEdit(cfg.depot)
        self.depot.setPlaceholderText('//Depot/项目目录')
        drive = Path('D:/') if Path('D:/').is_dir() else Path.home()
        self.directory = QLineEdit(str(drive / 'P4Workspace'))
        form = QFormLayout()
        form.addRow('工作区名称', self.name)
        form.addRow('Depot 范围', self.depot)
        form.addRow('工作区根目录', row(self.directory, button('选择空目录', self.choose)))
        self.body.addLayout(form)
        self.mapping = self.note('', INK)
        self.note('仅为当前电脑创建以上映射，不下载文件。建议使用英文空目录；已有工作区请返回选择。')
        for field in (self.depot, self.directory):
            field.textChanged.connect(self.preview)
        self.preview()
        self.actions('确认创建工作区')

    def choose(self):
        path = QFileDialog.getExistingDirectory(self, '选择本地空目录')
        if path:
            self.directory.setText(str(Path(path)))

    def preview(self):
        depot = self.depot.text().strip().rstrip('/')
        self.mapping.setText('本地映射　' + str(Path(self.directory.text().strip()) / depot[2:]) if depot.startswith('//') else '请输入 Depot 目录')

    def accept(self):
        cfg = replace(self.cfg, client=self.name.text().strip(), depot=self.depot.text().strip().rstrip('/'))
        root = Path(self.directory.text().strip())
        try:
            busy(self, '正在检查名称并创建工作区…', lambda _: P4(cfg).create_workspace(root))
        except Exception as exc:
            return error(self, exc, '未确认创建工作区')
        self.cfg = cfg
        super().accept()


class FavoriteContacts(Dialog):
    def __init__(self, owner):
        super().__init__(owner, '常用联系人', 590)
        self.book = owner.contacts
        self.note(f'仅保存在本机 · {self.book.account}　不修改 POPO 通讯录，也不会发送消息。')
        self.query = ContactSearch(self, self.book, self.book.jobs)
        self.body.addLayout(row(self.query, self.query.more, self.query.switch))
        self.results = ContactList(self.book)
        self.results.setMinimumHeight(280)
        self.body.addWidget(self.results)
        self.status = self.note('')
        self.toggle = button('加入常用', self.change)
        self.edit = button('编辑职能后缀…', self.edit_suffix, style='flat')
        self.body.addLayout(row(self.toggle, self.edit, None, button('完成', self.accept, style='primary')))
        self.query.found.connect(self.show_results)
        self.results.currentRowChanged.connect(self.selected)
        self.query.refresh()

    def show_results(self, people, status):
        current = self.results.currentItem()
        key = current.data(ROLE).id if current else None
        self.results.clear()
        for person in people:
            item = self.results.add_contact(person)
            if person.id == key:
                self.results.setCurrentItem(item)
        self.status.setText(status)
        self.selected()

    def selected(self):
        item = self.results.currentItem()
        saved = bool(item and item.data(ROLE).id.casefold() in self.book.favorites)
        self.toggle.setEnabled(bool(item))
        self.toggle.setText('移除常用' if saved else '加入常用')
        self.edit.setEnabled(saved)

    def change(self):
        person = self.results.currentItem().data(ROLE)
        try:
            self.book.save(person, None if person.id.casefold() in self.book.favorites else '')
        except Exception as exc:
            return error(self, exc)
        if not self.query.text().strip():
            self.query.refresh()
        self.selected()

    def edit_suffix(self):
        person = self.book.favorites[self.results.currentItem().data(ROLE).id.casefold()]
        suffix, ok = QInputDialog.getText(self, '编辑职能后缀', person.display + ' · 仅本机显示，留空恢复默认', text=person.position)
        if ok:
            try:
                self.book.save(person, suffix.strip())
            except Exception as exc:
                error(self, exc)



class CacheDialog(Dialog):
    def __init__(self, owner):
        super().__init__(owner, '缓存管理', 500)
        self.window_owner = owner.parent()
        self.total = label('正在统计…', 16, INK, True)
        self.refresh = button('刷新', self.read, style='flat')
        self.body.addLayout(row(self.total, None, self.refresh))
        self.values = {}
        for name in [x[0] for x in cache_store.BROWSE.values()] + [cache_store.RESIDUE]:
            self.values[name] = label('—', 13, INK, True)
            self.body.addLayout(row(label(name), None, self.values[name]))
        self.body.addWidget(line())
        self.limit = QLineEdit(str(self.window_owner.cache_limit))
        self.limit.setValidator(QIntValidator(1, 102400, self.limit))
        self.limit.setFixedWidth(100)
        self.apply = button('应用上限', self.set_limit, style='primary')
        self.body.addLayout(row(label('浏览缓存上限'), None, self.limit, label('MB'), self.apply))
        self.note('可设 1–102400 MB，超限时先清理最早写入的浏览缓存。启动时自动清理异常残留，跳过进行中的任务。')
        self.note('不会删除工作区文件、登录信息、联系人、易协作关联记录或消息草稿。')
        self.status = label('', 12, DIM)
        self.body.addWidget(self.status)
        self.clear = button('一键清理', self.clear_cache)
        self.body.addLayout(row(self.clear, None, button('关闭', self.reject)))
        self.read()

    def read(self):
        for item in (self.refresh, self.apply, self.clear):
            item.setEnabled(False)
        self.status.setText('正在统计缓存…')
        def done(ok, result):
            if not isValid(self):
                return
            self.refresh.setEnabled(True)
            if ok:
                self.show_usage(result)
            else:
                self.status.setText('统计失败，请刷新重试。')
                self.status.setToolTip(str(result))
        self.window_owner.jobs.start(self.window_owner.cache.sweep, done)

    def show_usage(self, result, message=''):
        sizes, freed, failed = result
        for name, size in sizes.items():
            self.values[name].setText(human(size))
        self.total.setText('可清理缓存　' + human(sum(sizes.values())))
        self.apply.setEnabled(True)
        self.clear.setEnabled(bool(sum(sizes.values())))
        if freed:
            message += '　已释放 ' + human(freed)
        if failed:
            message += f'　{failed} 项无法访问，请稍后刷新。'
        self.status.setText(message.strip())

    def set_limit(self):
        value = self.limit.text().strip()
        if not value.isdecimal() or not 1 <= int(value) <= 102400:
            self.status.setText('请输入 1–102400 之间的整数。')
            return
        w = self.window_owner
        w.appearance.setValue('cacheLimitMB', int(value))
        w.appearance.sync()
        if w.appearance.status() != w.appearance.Status.NoError:
            return error(self, '无法保存缓存上限，请检查配置目录权限。')
        w.cache_limit = int(value)
        self.run(f'已应用 {value} MB 上限', limit=w.cache_limit * cache_store.MB)

    def clear_cache(self):
        if QMessageBox.question(self, '清理缓存', '清理以上缓存及异常残留？下次浏览时会自动重建缓存。',
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.run('清理完成', clear=True)

    def run(self, message, **options):
        try:
            result = busy(self, '正在整理缓存…', lambda _: self.window_owner.cache.sweep(**options))
            self.show_usage(result, message)
        except Exception as exc:
            error(self, exc)


class ShortcutDialog(Dialog):
    def __init__(self, owner):
        super().__init__(owner, '快捷键', 520)
        self.owner_window = owner.parent()
        self.note('点击右侧输入框后按下组合键。清空可停用，保存后立即生效。')
        self.grid = table(['操作', '快捷键'], len(self.owner_window.shortcuts))
        self.grid.setSelectionMode(QAbstractItemView.NoSelection)
        self.grid.verticalHeader().setDefaultSectionSize(42)
        self.grid.setFixedHeight(338 + self.grid.horizontalHeader().sizeHint().height())
        self.fields = {}
        for i, (key, (title, default, shortcut)) in enumerate(self.owner_window.shortcuts.items()):
            self.grid.setItem(i, 0, cell(title))
            field = QKeySequenceEdit(shortcut.key())
            field.layout().setContentsMargins(1, 4, 8, 4)
            field.setStyleSheet('QLineEdit { padding: 3px 9px; }')
            field.setMaximumSequenceLength(1)
            field.setClearButtonEnabled(True)
            field.setAccessibleName(title)
            self.grid.setCellWidget(i, 1, field)
            self.fields[key] = field
        self.body.addWidget(self.grid)
        self.body.addSpacing(4)
        self.note('文件区：Ctrl+A 全选，Ctrl / Shift 多选，Ctrl+滚轮缩放。')
        self.actions('保存快捷键', extra=button('恢复默认', self.reset, style='flat'))

    def reset(self):
        for key, field in self.fields.items():
            field.setKeySequence(QKeySequence(self.owner_window.shortcuts[key][1]))

    def accept(self):
        used = {}
        for key, field in self.fields.items():
            seq = field.keySequence()
            if seq.isEmpty():
                continue
            title = self.owner_window.shortcuts[key][0]
            text = shortcut_text(seq)
            if text in used:
                return error(self, f'「{title}」与「{used[text]}」都使用了 {text}，请更换其中一个。', '快捷键重复')
            if text in ('Ctrl+A', 'Ctrl+X', 'Ctrl+Z', 'Ctrl+Y', 'Esc', 'Tab') or (
                    len(text) == 1 and text.isprintable()):
                return error(self, f'{text} 已保留给选择、输入或系统操作，请换一个组合键。', '快捷键不可用')
            used[text] = title
        for key, field in self.fields.items():
            self.owner_window.appearance.setValue('keys/' + key, shortcut_text(field.keySequence()))
        self.owner_window.appearance.sync()
        self.owner_window.apply_shortcuts()
        super().accept()


class Settings(Dialog):
    def __init__(self, owner, cfg, first=False):
        super().__init__(owner, '首次设置 · 连接 P4' if first else '连接与浏览范围', 620)
        if first:
            self.note('已读取本机 P4V 连接。核对工作区与浏览目录后即可连接。' if cfg.user else
                      '无需安装 P4V。请填写自己的 P4 服务器地址、账号和浏览目录，核对字符集后登录。')
        else:
            self.note('内置 P4 命令行，无需安装 P4V。可复用已有登录，或填写服务器、用户后登录。轻传不保存密码。')
        form = QFormLayout()
        form.setSpacing(10)
        self.port, self.user, self.client = QLineEdit(), QLineEdit(), QLineEdit()
        self.port.setPlaceholderText('服务器地址:端口')
        self.user.setPlaceholderText('P4 用户名，不是 POPO 授权')
        self.client.setPlaceholderText('选择已有工作区，或新建')
        self.charset = ComboBox()
        self.charset.addItems(['cp936', 'utf8', 'none', 'auto'])
        self.charset.setEditable(True)
        self.charset.setFixedWidth(112)
        form.addRow('服务器', row(self.port, self.charset))
        self.charset.setToolTip('服务器字符集')
        form.addRow('用户', row(self.user, button('登录 P4…', self.login_p4), button('从 P4V 导入', self.detect)))
        form.addRow('工作区', row(self.client, button('选择已有…', self.pick_client), button('新建工作区…', self.new_client)))
        self.body.addLayout(form)
        self.body.addWidget(line())
        self.body.addWidget(label('只浏览这个目录及其子目录', 14, INK, True))
        self.root = QLineEdit()
        self.root.setPlaceholderText('输入 //Depot/目录 或本地绝对路径')
        self.body.addLayout(row(self.root, button('选择本地', self.choose)))
        self.mapping = self.note('')
        self.body.addLayout(row(None, button('验证映射', self.test)))
        self.fill(cfg)
        self.root.setText(cfg.depot or cfg.local)
        self.mapping.setText('本地：' + cfg.local if cfg.local else '可改为你的项目目录。连接只加载文件列表，不自动下载。')
        self.root.setCursorPosition(0)
        for field in [self.root, self.port, self.user, self.client]:
            field.textChanged.connect(self.mapping.clear)
        self.charset.currentTextChanged.connect(self.mapping.clear)
        self.body.addWidget(line())
        self.auth = label('正在检查登录…', 12, DIM)
        self.login = button('网页登录', lambda: self.check_popo(True))
        self.check = button('刷新', self.check_popo, style='flat')
        self.contacts = owner.contacts
        self.favorites = button('常用联系人…', self.manage_contacts)
        self.favorites.setEnabled(False)
        self.to_me = button('发到文件助手…', self.send_to_me)
        self.body.addLayout(row(label('POPO', 14, INK, True), self.auth, None, self.check, self.login, self.favorites, self.to_me))
        self.note('已内置 Node.js 和 POPO CLI，沿用本机授权。首次使用请点击「网页登录」。')
        self.check_popo()
        self.cache_button = button('缓存管理…', self.manage_cache, style='flat')
        self.keys_button = button('快捷键…', self.manage_keys, style='flat')
        tools = QWidget()
        tools.setLayout(row(self.cache_button, self.keys_button))
        self.actions('连接并保存', extra=tools)

    def manage_keys(self):
        dialog = ShortcutDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def manage_cache(self):
        dialog = CacheDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def check_popo(self, login=False):
        self.auth.setText('请在浏览器中授权…' if login else '正在检查登录…')
        for b in (self.login, self.check, self.favorites, self.to_me):
            b.setEnabled(False)
        def done(ok, result):
            if not isValid(self.auth):
                return
            self.auth.setText('已登录  ' + str(result)[:24] if ok else '未登录或不可用')
            self.auth.setToolTip(str(result))
            self.login.setEnabled(True)
            self.check.setEnabled(True)
            self.to_me.setEnabled(ok)
            if ok and result:
                if self.contacts.account != result:
                    self.parent().last_notice = None
                try:
                    self.contacts.use(result)
                    self.favorites.setEnabled(True)
                except Exception as exc:
                    self.auth.setToolTip(str(exc))
            else:
                self.contacts.use('')
            if not ok and login and self.isVisible():
                error(self, result, 'POPO 登录')
        self.parent().jobs.start(popo.login if login else popo.auth_status, done)

    def manage_contacts(self):
        dialog = FavoriteContacts(self)
        dialog.exec()
        dialog.deleteLater()

    def send_to_me(self):
        filename = QFileDialog.getOpenFileName(self, '发送给自己的 POPO 文件传输助手')[0]
        if filename:
            send_helper(self, [Path(filename)])

    def fill(self, cfg):
        self.port.setText(cfg.port)
        self.user.setText(cfg.user)
        self.client.setText(cfg.client)
        self.charset.setCurrentText(cfg.charset)

    def detect(self):
        cfg = Profile.detect()
        if not cfg.port or not cfg.user:
            return error(self, '未读取到 P4V 连接参数，可直接手动填写。')
        self.fill(cfg)
        self.mapping.setText('已导入 P4V 连接参数，浏览范围保持不变。')

    def workspace_profile(self):
        cfg = Profile(self.port.text().strip(), self.user.text().strip(), self.client.text().strip(),
                      self.charset.currentText().strip(), self.root.text().strip(), '')
        if not cfg.user or not cfg.port:
            error(self, '请先填写服务器和用户，并登录 P4。')
            return None
        return cfg

    def pick_client(self):
        cfg = self.workspace_profile()
        if not cfg:
            return
        try:
            names = busy(self, '正在读取本机可用工作区…', lambda _: P4(replace(cfg, client='P4Light')).workspaces())
        except Exception as exc:
            return error(self, exc)
        if not names:
            return QMessageBox.information(self, '工作区', '没有找到此账号可在本机使用的工作区，请选择「新建工作区」。')
        name, ok = QInputDialog.getItem(self, '选择工作区', '本机可用工作区', names, 0, False)
        if ok:
            self.client.setText(name)

    def new_client(self):
        cfg = self.workspace_profile()
        if not cfg:
            return
        dialog = NewWorkspace(self, replace(cfg, client='', depot=cfg.depot if cfg.depot.startswith('//') else ''))
        if dialog.exec():
            self.client.setText(dialog.cfg.client)
            self.root.setText(dialog.cfg.depot)
            self.mapping.setText('工作区已创建。请点击「连接并保存」验证映射。')
        dialog.deleteLater()

    def login_p4(self):
        cfg = Profile(self.port.text().strip(), self.user.text().strip(), '', self.charset.currentText().strip(), '', '')
        if not cfg.port or not cfg.charset:
            return error(self, '请先填写 P4 服务器和字符集。')
        dialog = P4Login(self, cfg)
        if dialog.exec():
            if self.user.text().strip() != dialog.cfg.user:
                self.client.clear()
            self.user.setText(dialog.cfg.user)
            self.mapping.setText('P4 登录成功，请核对工作区并验证映射。')
        dialog.deleteLater()

    def choose(self):
        directory = QFileDialog.getExistingDirectory(self, '选择工作区映射内的本地目录')
        if directory:
            self.root.setText(str(Path(directory)))

    def test(self):
        value = self.root.text().strip()
        depot = value.rstrip('/') if value.startswith('//') else ''
        try:
            cfg = Profile(self.port.text().strip(), self.user.text().strip(), self.client.text().strip(),
                          self.charset.currentText().strip(), depot, '' if depot else value)
            self.connection = busy(self, '正在验证登录状态和双向映射…', lambda _: P4(cfg).connect())
            c = self.connection.cfg
            self.mapping.setText(f'已连接　{c.depot}\n本地　{c.local}')
            return True
        except Exception as exc:
            error(self, exc, '连接失败')
            return False

    def accept(self):
        if self.test():
            try:
                self.connection.cfg.save()
            except OSError as ex:
                error(self, ex)
                return
            super().accept()


class FolderRename(Dialog):
    def __init__(self, owner, folder):
        super().__init__(owner, '重命名文件夹', 510)
        self.folder = folder
        self.note(folder)
        self.name = QLineEdit(folder.rsplit('/', 1)[-1])
        self.name.selectAll()
        self.body.addWidget(self.name)
        self.linked = QCheckBox('同步重命名 Depot 和本地文件夹')
        self.linked.setChecked(True)
        self.body.addWidget(self.linked)
        self.keep = QCheckBox('保留文件夹内的文件（含子目录）')
        self.keep.setChecked(True)
        self.body.addWidget(self.keep)
        scope = self.note('')
        def explain(checked):
            if checked:
                scope.setText('两端使用同一新名称。受控文件提交到 Depot，未上传的草稿和空目录只在本地移动。')
            elif getattr(owner, 'mode', 'depot') == 'local':
                scope.setText('仅重命名本地文件夹，Depot 保持原名。新路径下的文件不会自动上传。')
            else:
                scope.setText('仅重命名 Depot 文件夹。本地原件保留在旧路径，新路径下的文件需要重新同步。')
        self.linked.toggled.connect(explain)
        explain(True)
        self.keep.setToolTip('取消勾选仅允许重命名空目录，不会删除文件。')
        self.actions('下一步：核对更改')

    def accept(self):
        try:
            self.dest = join(self.folder.rpartition('/')[0], self.name.text().strip())
            if self.dest.casefold() == self.folder.casefold():
                raise UserError('请输入新名称，不能仅修改大小写。')
        except UserError as exc:
            return error(self, exc)
        super().accept()


class Folder(Dialog):
    def __init__(self, owner, path, local=False):
        super().__init__(owner, '新建本地文件夹' if local else '新建 Depot 文件夹', 500)
        self.local_only = local
        self.note(path)
        self.name = QLineEdit()
        self.name.setPlaceholderText('文件夹名称')
        self.body.addWidget(self.name)
        self.files = []
        if local:
            self.note('只在工作区创建文件夹，不提交到服务器。')
            self.actions('在本地创建')
        else:
            self.note('Perforce 不保存空目录。选择首批文件并确认提交后，目录才会出现在 Depot。')
            self.actions('选择文件并上传')

    def accept(self):
        try:
            join('', self.name.text().strip())
        except UserError as exc:
            return error(self, exc)
        if self.local_only:
            return super().accept()
        files = QFileDialog.getOpenFileNames(self, '选择要上传的文件')[0]
        if files:
            self.files = list(map(Path, files))
            super().accept()


class IssueFields(Dialog):
    def __init__(self, owner):
        super().__init__(owner, '选择易协作字段', 920)
        self.ticket = owner.ticket
        self.note('左侧勾选要显示的字段。只有勾选且值已改变的可写字段会加入清单，取消勾选不会清空原值。')
        search = QLineEdit()
        search.setPlaceholderText('搜索字段，例如：目标版本、工时、AI')
        search.setClearButtonEnabled(True)
        self.body.addWidget(search)
        self.names = QListWidget()
        self.names.setObjectName('results')
        self.names.setFixedWidth(222)
        self.grid = table(['字段', '单据当前值', '本次写入值'], 0)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.grid.setFixedHeight(324)
        self.grid.verticalHeader().setDefaultSectionSize(44)
        self.body.addLayout(row(self.names, self.grid, gap=14))
        self.grid.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.grid.setColumnWidth(0, 175)
        self.hint = self.note('', ACCENT)
        self.actions('应用到本次操作')
        self.keys = []
        for key, field in self.ticket.fields.items():
            if key == owner.path_key:
                continue
            i = len(self.keys)
            self.keys.append(key)
            name = QListWidgetItem(field.label + (' · 必填' if key in self.ticket.required else '' if field.editable else ' · 只读'))
            name.setCheckState(Qt.Checked if key in owner.changes else Qt.Unchecked)
            name.setToolTip(f'{field.label}：{field.display or "未设置"}')
            self.names.addItem(name)
            self.grid.insertRow(i)
            self.grid.setItem(i, 0, cell(field.label))
            self.grid.setItem(i, 1, cell(field.display or '未设置'))
            if field.editable:
                value = owner.changes.get(key, field.value)
                opts = field.choices
                if opts:
                    edit = ComboBox()
                    edit.addItem('请选择…', None)
                    if len(opts) > 12:
                        edit.setEditable(True)
                        edit.setInsertPolicy(QComboBox.NoInsert)
                        edit.completer().setFilterMode(Qt.MatchContains)
                    for title, data in opts:
                        edit.addItem(title, data)
                        if str(data) == str(value):
                            edit.setCurrentIndex(edit.count() - 1)
                else:
                    edit = QLineEdit('' if value is None else str(value))
                    edit.setPlaceholderText('YYYY-MM-DD' if field.kind in ('date', 'localdate') else '输入 ID' if key.endswith('_id') else '输入新值')
                edit.setToolTip(field.label)
                self.grid.setCellWidget(i, 2, edit)
            else:
                msg = '请勾选「登记工时」新增' if key == 'time_entries' and 'time:hours' in self.ticket.fields else '只读'
                self.grid.setItem(i, 2, cell(msg))
        self.names.itemChanged.connect(self.render)
        search.textChanged.connect(lambda text: self.filter(text.strip().casefold()))
        self.render()

    def filter(self, text):
        for i in range(self.names.count()):
            item = self.names.item(i)
            item.setHidden(text not in item.text().casefold())

    def render(self):
        count = 0
        for i in range(len(self.keys)):
            show = self.names.item(i).checkState() == Qt.Checked
            self.grid.setRowHidden(i, not show)
            count += show
        note = ''
        if 'time:hours' in self.keys:
            kind = self.ticket.fields['time:activity_id'].display or '未选择'
            day = self.ticket.fields['time:spent_on'].display
            note = f'　·　新增工时默认：{day}，{kind}。可勾选登记日期、工时类型更改。'
        self.hint.setText(f'已选 {count} / {len(self.keys)} 项' + note)

    def accept(self):
        self.changes = {}
        try:
            for i, key in enumerate(self.keys):
                edit = self.grid.cellWidget(i, 2)
                if self.grid.isRowHidden(i) or not edit:
                    continue
                field = self.ticket.fields[key]
                if isinstance(edit, QComboBox) and edit.currentText() != edit.itemText(edit.currentIndex()):
                    raise UserError(f'请从「{field.label}」候选项中选择，不能只输入搜索词。')
                value = edit.currentData() if isinstance(edit, QComboBox) else edit.text()
                if str(value) == str(field.value) or (value in ('', None) and field.value in (None, '')):
                    continue
                self.changes[key] = field.convert(value)
        except UserError as exc:
            return error(self, exc)
        super().accept()


class IssueReview(Dialog):
    def __init__(self, owner, write, operation=''):
        super().__init__(owner, '确认易协作写入清单', 800)
        ticket = write.ticket
        self.note(f'{ticket.host}   ·   #{ticket.number}　{ticket.title}', INK)
        rows = list(write.field_rows())
        for path in write.pictures:
            rows.append(('原尺寸合成图', '新增附件和图片动态', path.with_suffix('.png').name))
        grid = table(['字段', '当前值', '本次写入'], len(rows))
        for i, values in enumerate(rows):
            for j, text in enumerate(values):
                grid.setItem(i, j, cell(text))
            grid.setRowHeight(i, min(180, 36 + 20 * values[2].count('\n')))
        self.body.addWidget(grid)
        if operation:
            self.note('仅在 P4 提交成功后写入。易协作失败不会撤销已提交的文件。')
            self.actions('确认上传并同步单据' if operation == 'put' else '下一步 · 检查改名')
        else:
            self.note('不改名，不提交 P4，仅执行以上易协作操作。')
            self.actions('确认写入易协作')


class FileRecords:
    """Browse snapshots without treating old settings as new edits."""
    def __init__(self, owner, entries):
        self.owner = owner
        self.entries = entries
        if len(entries) > 1:
            self.files = ComboBox()
            self.files.addItems([e.rel for e in entries])
            owner.body.addLayout(row(label('查看文件', 12, DIM), self.files))
            self.files.currentIndexChanged.connect(self.load)
        self.events, self.section = ComboBox(), ComboBox()
        self.events.setMinimumContentsLength(20)
        self.events.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.section.setMinimumWidth(162)
        controls = row(label('本机记录', 13, INK, True), self.events, self.section)
        controls.setStretchFactor(self.events, 1)
        owner.body.addLayout(controls)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setFixedHeight(232)
        owner.body.addWidget(self.details)
        self.events.currentIndexChanged.connect(self.select)
        self.section.currentIndexChanged.connect(self.render)
        self.load(0)

    def load(self, index):
        entry = self.entries[index]
        self.records = self.owner.parent().history.read(self.owner.p.cfg, entry.rel)
        self.events.blockSignals(True)
        self.events.clear()
        for data in self.records:
            cl = f'  ·  CL {data["change"]}' if data['change'] else ''
            issue = f'  ·  #{data["number"]}' if data.get('link') else ''
            self.events.addItem(f'{data["date"][:19]}  ·  {data["action"]}{cl}{issue}')
        if not self.records:
            self.events.addItem('暂无记录')
        self.events.setEnabled(bool(self.records))
        self.events.blockSignals(False)
        self.select(0)

    def select(self, index):
        self.section.blockSignals(True)
        self.section.clear()
        self.section.addItem('记录详情', 'summary')
        if self.records:
            record = self.records[index]
            fields = record.get('fields', [])
            count = sum(after is not None for _, _, after in fields)
            if count:
                self.section.addItem(f'写入清单（{count}）', 'changes')
            if fields:
                self.section.addItem(f'全部字段（{len(fields)}）', 'fields')
            if record['notice_state']:
                self.section.addItem('POPO 群通知', 'notice')
        self.section.setEnabled(self.section.count() > 1)
        self.section.blockSignals(False)
        self.render()

    def render(self):
        if not self.records:
            self.details.setPlainText('该文件暂无本机上传记录。可粘贴单据地址并读取，保存关联不会修改单据。')
            return
        data = self.records[self.events.currentIndex()]
        page = self.section.currentData()
        if page in ('changes', 'fields'):
            lines = ['读取时的值  →  本次计划值    ·    ' + data['issue_state']]
            for label_, before, after in data['fields']:
                if after is not None:
                    lines.append(f'{label_}：{before}  →  {after}')
                elif page == 'fields':
                    lines.append(f'{label_}：{before}')
        elif page == 'notice':
            lines = ['群通知 · ' + data['notice_state'], data['recipients'],
                     '内嵌图片：' + ('是' if data['images'] else '否') + '　　发送源文件：' + ('是' if data['attachments'] else '否'),
                     '', '消息正文', data['body']]
        else:
            lines = []
            if data.get('link'):
                lines.extend([f'#{data["number"]}  {data["title"]}  ·  {data["issue_state"]}', data['link']])
            lines.extend([f'{data["date"]}  ·  {data["user"]}  ·  本批 {data["count"]} 个文件',
                          '当时的 Depot：' + data['depot'], '工作区文件：' + data['local'],
                          f'工作区：{data["client"]}  ·  {data["server"]}'])
            if data['change']:
                lines.append(f'P4 变更单：CL {data["change"]}')
            if data.get('source'):
                lines.extend([f'原文件：{data["source"]}  ·  {human(data["size"])}（{data["size"]} 字节）',
                              '提交说明：' + data['description']])
            if data.get('pictures'):
                lines.append('合成图清单：' + '、'.join(data['pictures']))
            receipt = data['receipt']
            for name, aid in receipt.get('attachments', []):
                lines.append(f'已核实附件：{name}  ·  #{aid}')
            if receipt.get('comment'):
                lines.append(f'图片动态：#{receipt["comment"]}')
            if receipt.get('fields'):
                lines.append('单据字段：已回读核实')
            if receipt.get('time_id'):
                lines.append(f'工时记录：#{receipt["time_id"]}')
            if data['notice_state']:
                lines.append('POPO 群通知：' + data['notice_state'])
        self.details.setPlainText('\n'.join(lines))


class Rename(Dialog):
    def __init__(self, owner, entries, *, upload=False, associate=False):
        title = '关联易协作' if associate else '关联易协作 · 上传命名' if upload else '批量改名'
        super().__init__(owner, title, 790 if associate else 760)
        self.associate = associate
        self.upload = upload
        self.p = owner.parent().p if upload else owner.p
        self.write = None
        self.entries = entries
        self.ticket, self.path_key, self.changes = None, None, {}
        if associate:
            self.note(self.p.cfg.depot + '/' + entries[0].rel if len(entries) == 1 else
                      f'已选 {len(entries)} 个文件 · 保存时会将同一张单据关联到全部所选文件。', INK)
        self.link = QLineEdit()
        self.link.setPlaceholderText('粘贴易协作单据地址 · 使用当前 POPO 登录')
        self.link.setClearButtonEnabled(True)
        self.body.addLayout(row(self.link, button('读取最新单据' if associate else '读取单据', self.load_issue)))
        if not associate:
            self.issue_name = QLineEdit()
            self.issue_name.setPlaceholderText('可手动输入单名，多个文件自动追加 _01、_02…')
            self.use_title = QCheckBox('使用单据名称')
            self.body.addLayout(row(self.use_title, self.issue_name))
        self.write_path = QCheckBox('回填 P4V 地址')
        self.write_path.setToolTip('按最终文件名填写完整 Depot 路径，每个文件一行。')
        self.pick_fields = button('选择易协作字段…', self.choose_fields)
        self.picture = QCheckBox('同步 PSD / PSB 合成图')
        self.picture.setToolTip('将原尺寸 PNG 挂为单据附件，并在单据动态里直接显示图片，不上传 PSD 源文件到易协作。')
        self.body.addLayout(row(self.write_path, self.picture, None, self.pick_fields))
        self.issue_note = self.note('', DIM)
        self.body.addWidget(line())
        if associate:
            self.history = FileRecords(self, entries)
            self.actions('保存本机关联')
            self.picture.toggled.connect(self.update_action)
            self.write_path.toggled.connect(self.update_action)
        else:
            self.fields = []
            for text in ('查找', '替换为', '添加前缀', '添加后缀'):
                field = QLineEdit()
                field.setPlaceholderText(text)
                field.textChanged.connect(self.update_names)
                self.fields.append(field)
            self.body.addLayout(row(*self.fields))
            self.grid = table(['原文件名', '改名后 · 可编辑'], len(entries))
            for i, entry in enumerate(entries):
                self.grid.setItem(i, 0, cell(entry.name))
                self.grid.setItem(i, 1, cell(entry.name, True))
            self.body.addWidget(self.grid)
            self.actions('应用到上传清单' if upload else '检查改名与单据')
            self.use_title.toggled.connect(self.update_names)
            self.issue_name.textEdited.connect(lambda _: self.use_title.setChecked(True))
            self.issue_name.textChanged.connect(self.update_names)
        self.link.setFocus()
        self.link.textChanged.connect(self.clear_issue)
        self.link.returnPressed.connect(self.load_issue)
        self.clear_issue()
        if upload and owner.write:
            write = owner.write
            self.link.setText(write.ticket.link)
            self.bind_ticket(write.ticket)
            self.changes = write.changes.copy()
            self.write_path.setChecked(self.changes.pop(self.path_key, None) is not None)
            self.picture.setChecked(bool(write.pictures))
            self.issue_status()
        elif len(entries) == 1 and (associate or (upload and entries[0].rev)):
            records = self.history.records if associate else owner.parent().history.read(self.p.cfg, entries[0].rel)
            saved = next((r for r in records if r.get('link')), None)
            if saved:
                self.link.setText(saved['link'])
                self.link.setCursorPosition(0)
                self.issue_note.setText(f'已记录 #{saved["number"]}  {saved["title"]}  ·  读取最新单据后可调整，不会自动重发图片或登记工时。')

    def update_action(self):
        if self.associate:
            self.confirm.setEnabled(bool(self.ticket))
            updates = self.changes or self.write_path.isChecked() or self.picture.isChecked()
            self.confirm.setText('核对易协作写入…' if updates else '保存本机关联')

    def clear_issue(self):
        if self.ticket and not self.associate:
            self.use_title.setChecked(False)
            self.issue_name.clear()
        self.ticket, self.path_key, self.changes = None, None, {}
        self.pick_fields.setEnabled(False)
        self.write_path.setChecked(False)
        self.write_path.setEnabled(False)
        self.picture.setChecked(False)
        self.picture.setEnabled(False)
        self.issue_note.setText('读取后可仅保存关联；只有勾选的改动才会写入易协作。' if self.associate else
                                '单据为可选项。只写入已勾选的改动，双击可编辑文件名。')
        self.update_action()

    def load_issue(self):
        link = self.link.text().strip()
        try:
            ticket = busy(self, '通过 POPO 核对实例、单据和字段权限…', lambda _: issues.load(link))
        except Exception as exc:
            return error(self, exc, '无法读取易协作')
        self.bind_ticket(ticket)

    def bind_ticket(self, ticket):
        self.clear_issue()
        self.ticket = ticket
        if not self.associate:
            self.issue_name.setText(ticket.title)
        self.pick_fields.setEnabled(bool(ticket.fields))
        self.path_key = ticket.path_key
        self.write_path.setEnabled(bool(self.path_key))
        self.picture.setEnabled(ticket.can_attach and any(Path(e.name).suffix.lower() in PHOTOSHOP for e in self.entries))
        self.issue_status()

    def issue_status(self):
        ticket = self.ticket
        text = f'#{ticket.number}　{ticket.title}　·　已调整 {len(self.changes)} 个字段'
        missing = [ticket.fields[k].label for k in ticket.required if k not in self.changes and k != self.path_key]
        if missing:
            text += '\n尚未填写的必填项：' + '、'.join(missing)
        if not self.path_key:
            text += '　·　未找到唯一可写的 P4V 地址字段'
        self.issue_note.setText(text)
        self.update_action()

    def choose_fields(self):
        dlg = IssueFields(self)
        if dlg.exec():
            self.changes = dlg.changes
            self.issue_status()
        dlg.deleteLater()

    def update_names(self):
        find, to, prefix, suffix = (f.text() for f in self.fields)
        use = self.use_title.isChecked()
        for f in self.fields[:2]:
            f.setEnabled(not use)
        title = re.sub(r'[\x00-\x1f<>:"/\\|?*]|\.{3,}', '_', self.issue_name.text().strip()).rstrip('. ')
        for i, entry in enumerate(self.entries):
            path = Path(entry.name)
            stem = path.stem.replace(find, to) if find else path.stem
            if use and title:
                stem = title + (f'_{i+1:02}' if len(self.entries) > 1 else '')
            self.grid.item(i, 1).setText(prefix + stem + suffix + path.suffix)

    def accept(self):
        self.requests = []
        self.destinations = []
        self.write = None
        try:
            if self.associate and not self.ticket:
                raise UserError('请先读取单据。')
            if not self.associate and self.use_title.isChecked() and not self.issue_name.text().strip():
                raise UserError('请先输入或读取单据名称。')
            for i, entry in enumerate(self.entries):
                name = entry.name if self.associate else self.grid.item(i, 1).text()
                dest = join(entry.rel.rpartition('/')[0], name)
                if name != entry.name:
                    self.requests.append(Request('move', entry.rel, dest=dest))
                self.destinations.append(dest)
            changes = self.changes.copy()
            if self.write_path.isChecked():
                changes[self.path_key] = ''
            if self.ticket and (self.associate or self.upload or changes or self.picture.isChecked()):
                if self.picture.isChecked() and not self.upload and any(
                        not e.local and e.rel == d and Path(d).suffix.lower() in PHOTOSHOP
                        for e, d in zip(self.entries, self.destinations)):
                    raise UserError('请先同步仅远端的 PSD / PSB 到本地。')
                self.write = issues.Write(self.ticket, changes, [])
                self.write.target(self.p, self.destinations, self.picture.isChecked())
            elif not self.requests and not self.upload:
                raise UserError('请先修改文件名或选择易协作操作。')
        except UserError as exc:
            return error(self, exc)
        super().accept()


class RecipientPicker(Dialog):
    def __init__(self, owner):
        super().__init__(owner, '选择 POPO 接收方', 880)
        self.contacts = getattr(owner, 'contacts', None)
        self.jobs = owner.jobs
        self.team = owner.team
        previous = ((owner.team, owner.users), *getattr(owner, 'extra', ())) if owner.team else ()
        self.chosen = {team.id: team for team, _ in previous}
        self.mentions = {team.id: {u.id.casefold(): u for u in users} for team, users in previous}
        self.users = self.mentions[self.team.id] if self.team else {}
        self.member_no = 0
        self.roster = None
        panes = QHBoxLayout()
        panes.setSpacing(20)
        self.body.addLayout(panes)
        left, right = QVBoxLayout(), QVBoxLayout()
        panes.addLayout(left, 1)
        panes.addLayout(right, 1)
        self.groups, self.people = ContactList(self.contacts), ContactList(self.contacts)
        self.common_users = button('常用 @', self.show_common_users, style='flat')
        self.group_query = ContactSearch(self, self.contacts, self.jobs)
        self.group_query.found.connect(self.show_groups)
        self.member_query = QLineEdit()
        self.member_query.setClearButtonEnabled(True)
        self.member_query.setPlaceholderText('姓名、昵称或账号')
        self.member_query.returnPressed.connect(self.load_members)
        self.group_note, self.member_note = label('', 12, DIM), label('请先从左侧选择群。', 12, DIM)
        self.more_members = button('继续查找', lambda: self.load_members(self.member_page+1), style='flat')
        self.more_members.hide()
        left.addLayout(row(label('勾选收件人 · 可多选', 14, INK, True), None, self.group_query.more,
                           self.group_query.switch))
        left.addWidget(self.group_query)
        right.addLayout(row(label('提醒成员 · 各群独立', 14, INK, True), None, self.more_members, self.common_users))
        right.addLayout(row(self.member_query, button('搜索', self.load_members)))
        for pane, results, note in ((left, self.groups, self.group_note), (right, self.people, self.member_note)):
            results.setMinimumHeight(276)
            note.setWordWrap(True)
            pane.addWidget(results, 1)
            pane.addWidget(note)
        self.member_query.textEdited.connect(lambda text: self.load_members() if not text else None)
        self.groups.itemSelectionChanged.connect(self.select_group)
        self.groups.itemChanged.connect(self.check_group)
        self.people.itemChanged.connect(self.check_user)
        self.people.itemDoubleClicked.connect(lambda item: item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked))
        self.summary = self.note('', ACCENT)
        self.actions('使用所选', extra=button('查看已选', self.show_chosen, style='flat'))
        self.clear_mentions = button('清空当前群的 @', self.clear_users, style='flat')
        right.addWidget(self.clear_mentions)
        self.group_query.refresh()
        if not self.groups.count():
            self.group_query.lookup()
        if self.team:
            self.load_members()

    def recipients(self):
        return tuple((team, tuple(self.mentions.get(tid, {}).values())) for tid, team in self.chosen.items())

    def render_summary(self):
        self.confirm.setEnabled(bool(self.chosen))
        groups = sum(t.group for t in self.chosen.values())
        self.confirm.setText(f'使用所选（{groups} 群 · {len(self.chosen)-groups} 人）')
        group = bool(self.team and self.team.group)
        self.member_query.setEnabled(group)
        self.clear_mentions.setEnabled(group)
        self.common_users.setEnabled(group and bool(self.contacts and any(p.person for p in self.contacts.favorites.values())))
        users = '  '.join('@' + u.display for u in self.users.values())
        target = self.team.display if self.team else '请选择左侧会话'
        self.summary.setText('当前查看　' + target + '　' + users + '\n发送给　' +
                             ('、'.join(('群 · ' if t.group else '单聊 · ') + t.display for t in self.chosen.values()) or '未选择'))

    def add_group(self, group):
        return self.groups.add_contact(group, group.id in self.chosen)

    def show_chosen(self):
        self.group_query.clear()
        self.group_query.cancel()
        self.group_query.switch.setText('我的常用')
        self.groups.clear()
        for team in self.chosen.values():
            self.add_group(team)
        self.group_note.setText('仅显示已选会话，取消勾选可移除。')
        if self.groups.count():
            self.groups.setCurrentRow(0)

    def check_group(self, item):
        team = item.data(ROLE)
        if item.checkState() == Qt.Checked:
            self.chosen[team.id] = team
            self.groups.setCurrentItem(item)
        else:
            self.chosen.pop(team.id, None)
            if self.team and self.team.id == team.id:
                self.clear_users()
            self.mentions.pop(team.id, None)
        self.render_summary()

    def show_groups(self, people, status):
        self.groups.clear()
        query = self.group_query.text().strip()
        for person in people:
            item = self.add_group(person)
            if person.id == query or (self.team and self.team.id == person.id):
                self.groups.setCurrentItem(item)
        self.render_summary()
        self.group_note.setText(status + '  ·  勾选同事将单独私信。')

    def select_group(self):
        selected = self.groups.selectedItems()
        if not selected:
            return
        team = selected[0].data(ROLE)
        if self.team and self.team.id == team.id:
            self.team = team
            return self.render_summary()
        self.team = team
        self.users = self.mentions.setdefault(team.id, {})
        self.roster = None
        self.member_query.clear()
        self.render_summary()
        self.load_members()

    def show_common_users(self):
        if not self.team or not self.team.group:
            return
        self.member_no += 1
        self.member_query.clear()
        self.more_members.hide()
        self.people.clear()
        for person in self.contacts.favorites.values():
            if person.person:
                self.people.add_contact(person, person.id.casefold() in self.users)
        self.member_note.setText('勾选时核实群成员身份，只在当前群 @，不会另发私信。')

    def load_members(self, page=0):
        if not self.team or not self.team.group:
            self.member_no += 1
            self.people.clear()
            self.more_members.hide()
            self.member_note.setText('单聊不需要 @ 成员。' if self.team else '请先选择群聊。')
            return
        team, query, roster = self.team, self.member_query.text().strip(), self.roster
        if page and query != self.member_text:
            page = 0
        self.member_text, self.member_page = query, page
        self.member_no += 1
        request = self.member_no
        self.people.clear()
        self.more_members.hide()
        self.member_note.setText('正在核对群成员…')
        def work():
            members, limited = roster or popo.team_members(team)
            hits, more = popo.find_members(team, query, members, limited, page) if query else (members, False)
            return (members, limited), hits, more
        def done(ok, result):
            if not isValid(self) or request != self.member_no or query != self.member_query.text().strip():
                return
            if not ok:
                self.member_note.setText(str(result))
                return
            self.roster, hits, more = result
            for person in hits:
                self.people.add_contact(person, person.id.casefold() in self.users)
            self.more_members.setVisible(more)
            hint = f'已匹配群内成员 {len(hits)} 人' if hits else '没有核实到匹配的群成员。'
            if not query and self.roster[1]:
                hint = 'POPO 最多列出 20 人，可输入姓名继续查找群内其他成员。'
            elif more:
                hint += ' 还有结果可继续查找。'
            self.member_note.setText(hint)
        self.jobs.start(work, done)

    def check_user(self, item):
        person = item.data(ROLE)
        if item.checkState() == Qt.Checked:
            known = self.roster and any(u.id.casefold() == person.id.casefold() for u in self.roster[0])
            if not known and not person.member_lookup:
                try:
                    busy(self, '正在核实群成员…', lambda _: popo.check_members(popo.Notice(self.team, (person,))))
                except Exception as exc:
                    item.setCheckState(Qt.Unchecked)
                    return error(self, exc)
            self.users[person.id.casefold()] = person
            self.mentions[self.team.id] = self.users
            self.chosen[self.team.id] = self.team
            for i in range(self.groups.count()):
                group = self.groups.item(i)
                if group.data(ROLE).id == self.team.id:
                    group.setCheckState(Qt.Checked)
                    break
        else:
            self.users.pop(person.id.casefold(), None)
        self.render_summary()

    def clear_users(self):
        self.users.clear()
        for i in range(self.people.count()):
            self.people.item(i).setCheckState(Qt.Unchecked)
        self.render_summary()


class NoticePicker(Dialog):
    def __init__(self, owner, depots, current=None, *, published_path=None):
        super().__init__(owner, '发送到 POPO', 710)
        standalone = published_path is not None
        window = owner if standalone else owner.parent()
        self.jobs = window.jobs
        self.contacts = window.contacts
        recipients = current or window.last_notice
        # Never inherit a private chat from another upload, even within the current session.
        if not current and recipients and any(not c.group for c, _ in recipients.recipients):
            recipients = None
        if recipients and recipients.account and recipients.account != self.contacts.account:
            recipients = None
        self.account = recipients.account if recipients else ''
        self.team = recipients.team if recipients else None
        self.users = list(recipients.users) if recipients else []
        self.extra = recipients.extra if recipients else ()
        self.standalone = standalone
        self.target = ContactList(self.contacts)
        self.target.setFixedHeight(56)
        targets = row(self.target, button('选择接收方…', self.pick_recipients))
        targets.setStretchFactor(self.target, 1)
        self.body.addLayout(targets)
        self.body.addWidget(line())
        right = self.body
        self.default = '\n'.join(depots)
        self.editor = QPlainTextEdit()
        self.editor.setPlainText(current.body if current else self.default)
        self.editor.setPlaceholderText('编辑正文；请在上方选择要提醒的成员。')
        right.addLayout(row(label('消息正文', 13, INK, True), None,
                            button('恢复路径', lambda: self.editor.setPlainText(self.default), style='flat')))
        right.addWidget(self.editor, 1)
        types = [Path(d).suffix.lower() for d in depots]
        self.images = QCheckBox(f'内嵌图片（{sum(t in PREVIEWABLE for t in types)} 张）')
        self.images.setEnabled(any(t in PREVIEWABLE for t in types))
        self.images.setChecked(current.images if current else any(t in PHOTOSHOP for t in types))
        self.attachments = QCheckBox(f'另发完整源文件（{len(depots)} 个）')
        self.attachments.setChecked(bool(current and current.attachments))
        right.addLayout(row(self.images, None, self.attachments))
        if len(types) == 1 and types[0] in PHOTOSHOP:
            source = published_path or owner.steps[0].request.source
            picture = label('预览中…', 12, DIM)
            picture.setFixedSize(115, 70)
            picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
            caption = label(Path(depots[0]).name + '\n原尺寸合成图 · PNG', 12, DIM)
            caption.setWordWrap(True)
            right.addLayout(row(picture, caption))
            def show_image(ok, data):
                if not isValid(picture):
                    return
                pix = QPixmap()
                if ok and pix.loadFromData(data):
                    picture.setPixmap(pix.scaled(picture.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                else:
                    picture.setText('暂无缩略图')
            self.jobs.start(lambda: local_preview(source, 180), show_image)
            for widget in (picture, caption):
                widget.setVisible(self.images.isChecked())
                self.images.toggled.connect(widget.setVisible)
        else:
            hint = label('正文后依次显示图片和所选 @ 成员。PSD / PSB 使用原尺寸合成图，其他图片使用预览。', 12, DIM)
            hint.setWordWrap(True)
            right.addWidget(hint)
        self.body.addWidget(line())
        warning = '只发消息，不提交 P4。发送后需自行在 POPO 撤回。' if standalone else '保存为本次上传草稿，提交成功后才发送。不会自动撤回。'
        self.actions('确认发送' if standalone else '使用此草稿', extra=label(warning, 12, DIM))
        self.render_target()

    def pick_recipients(self):
        try:
            account = busy(self, '正在核对 POPO 账号…', lambda _: popo.auth_status())
            if not account:
                raise UserError('请先登录 POPO。')
            self.contacts.use(account)
            if self.account and self.account != account:
                self.team, self.users, self.extra = None, [], ()
                self.render_target()
        except Exception as exc:
            return error(self, exc)
        picker = RecipientPicker(self)
        if picker.exec():
            self.account = account
            first, *others = picker.recipients()
            self.team, self.users = first
            self.extra = tuple(others)
            self.render_target()
        picker.deleteLater()

    def render_target(self):
        if not self.team:
            self.target.clear()
            self.target.addItem('未选择接收方')
            return
        notice = popo.Notice(self.team, tuple(self.users), extra=self.extra)
        self.target.show_targets(notice)
        if self.standalone:
            self.confirm.setText(f'确认发送到 {len(notice.recipients)} 个会话')

    def accept(self):
        if not self.team:
            return error(self, '请先选择接收方。')
        body = self.editor.toPlainText().strip()
        if not body:
            return error(self, '请填写消息正文。')
        self.notice = popo.Notice(self.team, tuple(self.users), self.images.isChecked(), self.attachments.isChecked(), body, self.extra, self.account)
        super().accept()


class DepotPicker(Dialog):
    def __init__(self, owner, window, folder):
        super().__init__(owner, '选择上传到的 Depot 目录', 630)
        self.p = window.p
        self.jobs = window.jobs
        self.pages = window.pages
        self.loaded = set()
        self.path = QLineEdit()
        self.path.returnPressed.connect(self.accept)
        self.body.addWidget(self.path)
        self.tree = RowTree()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(305)
        self.tree.itemExpanded.connect(self.expand)
        self.tree.currentItemChanged.connect(lambda item, _: item and self.path.setText(item.toolTip(0)))
        self.body.addWidget(self.tree)
        self.hint = self.note('选择文件夹或粘贴浏览范围内的 Depot 路径。')
        self.actions('使用此目录')
        node = self.node(self.tree, '')
        prefix = ''
        for part in folder.split('/') if folder else ():
            prefix = join(prefix, part)
            node = self.node(node, prefix)
        self.tree.setCurrentItem(node)
        parent = node.parent() or node
        while parent:
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree.scrollToItem(node)

    def node(self, parent, rel):
        item = QTreeWidgetItem(parent, [(rel or self.p.cfg.depot).rsplit('/', 1)[-1]])
        item.setIcon(0, icon('folder'))
        item.setData(0, ROLE, rel)
        item.setToolTip(0, self.p.cfg.depot + ('/' + rel if rel else ''))
        item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        return item

    def expand(self, item):
        folder = item.data(0, ROLE)
        if folder in self.loaded:
            return
        self.loaded.add(folder)
        p = self.p
        def done(ok, dirs):
            if not isValid(self) or not isValid(item):
                return
            if not ok:
                self.loaded.discard(folder)
                self.hint.setText(str(dirs))
                return
            existing = {item.child(i).data(0, ROLE) for i in range(item.childCount())}
            for rel in dirs:
                if rel not in existing:
                    self.node(item, rel)
            item.sortChildren(0, Qt.AscendingOrder)
            item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicatorWhenChildless)
        cached = self.pages.get(('depot', folder))
        if cached:
            done(True, cached[1][0])
        else:
            self.jobs.start(lambda: [p.relative(r['dir']) for r in p.run('dirs', '-C', p.spec(folder) + '/*', empty=True)], done)

    def accept(self):
        root = self.p.cfg.depot
        path = self.path.text().strip().strip('"').rstrip('/')
        if path != root and not path.startswith(root + '/'):
            return error(self, '目标必须在当前 Depot 浏览范围内。')
        try:
            self.folder = check_rel(path[len(root)+1:])
            self.p.path(self.folder)
        except UserError as exc:
            return error(self, exc)
        super().accept()


class Review(Dialog):
    def __init__(self, owner, steps, folder=None, *, upload_root=None):
        self.steps = steps
        self.upload_root = self.base_folder = upload_root
        self.wrapper = ''
        self.write = None
        kind = steps[0].request.kind
        text = {'put': '上传文件', 'move': '批量改名', 'remote': '仅删除远端文件',
                'local': '仅移除本地文件', 'sync': '同步到本地'}[kind]
        moving = kind == 'move' and steps[0].label == '移动'
        self.file_move = moving and folder is None
        self.copy_only = False
        if moving:
            text = '移动 Depot 文件' if self.file_move else '移动 Depot 文件夹'
        elif folder is not None:
            text = '移除本地文件夹' if kind == 'local' else '删除远端文件夹'
        super().__init__(owner, '是否应用更改？' if self.file_move else text, 720)
        if steps[0].request.revision:
            self.note(f'将工作区文件切换到 #{steps[0].request.revision}，不会修改 Depot。可用「同步到本地」恢复最新版。', INK)
        if folder is not None:
            self.note('包含所有子目录：' + folder + '/', 'dangerText')
        self.setMaximumWidth(900)
        self.submitting = kind in ('put', 'move', 'remote')
        self.destination = label('', 12, INK)
        self.destination.setWordWrap(True)
        self.destination.setTextInteractionFlags(Qt.TextSelectableByMouse)
        destination = row(self.destination)
        destination.setStretchFactor(self.destination, 1)
        if upload_root is not None:
            destination.addWidget(button('更改目录…', self.choose_target, 'folder'))
            self.wrap = button('放入文件夹…', self.choose_wrapper)
            destination.addWidget(self.wrap)
        self.body.addLayout(destination)
        column = '文件路径（相对目标目录）' if kind == 'put' else '文件路径（相对根目录）'
        self.grid = grid = table(['操作', column, '大小'], len(steps))
        if kind == 'put':
            grid.setMaximumHeight(grid.minimumHeight() + 9)
        grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for col in (0, 2):
            grid.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            grid.setColumnWidth(col, 105)
        self.body.addWidget(grid)
        if kind == 'put' and len(steps) == 1:
            self.note('来源　' + str(steps[0].request.source))
        self.totals = self.note('', INK)
        self.render_steps()
        if kind == 'remote':
            self.note('将在服务器提交删除版本，影响其他成员后续同步。保留当前本地副本和远端历史。', 'dangerText')
        if kind == 'local':
            self.note('不删除远端版本。受控文件从本地移除后可重新同步；未受控文件移入回收站。', 'dangerText')
        self.notice = None
        self.choice = None
        self.description = ''
        if self.file_move:
            self.both = QCheckBox('同步更改 Depot 和本地')
            self.both.setChecked(True)
            self.body.addWidget(self.both)
            self.move_note = self.note('')
        if self.submitting:
            self.body.addWidget(line())
            self.desc_label = label('提交说明', 13, INK, True)
            self.body.addWidget(self.desc_label)
            self.desc = QPlainTextEdit()
            self.desc.setFixedHeight(65)
            self.desc.setPlaceholderText('填写本次提交说明')
            self.desc.setPlainText(f'{text}：{steps[0].entry.name}' + (f' 等 {len(steps)} 个文件' if len(steps) > 1 else ''))
            self.body.addWidget(self.desc)
        if kind == 'put':
            self.notify = QCheckBox('提交成功后通知 POPO')
            self.pick = button('发送到 POPO…', self.select_notice)
            self.issue_link = button('关联易协作…', self.edit_issue)
            self.unlink = button('取消关联', self.unlink_issue, style='flat')
            self.unlink.hide()
            self.body.addLayout(row(self.notify, self.pick, None, self.issue_link, self.unlink))
            self.targets = ContactList(owner.contacts)
            self.body.addWidget(self.targets)
            self.targets.hide()
            self.details = self.note('')
            self.details.hide()
            self.notify.toggled.connect(self.toggle)
        caption = {'put': '确认上传并提交', 'move': '确认改名并提交', 'remote': '确认删除远端',
                   'local': '确认移除本地', 'sync': '开始同步'}[kind]
        self.actions('确认移动并提交' if moving else caption, kind in ('local', 'remote'))

        if self.file_move:
            self.both.toggled.connect(self.move_mode)
            self.move_mode(True)

    def move_mode(self, both):
        self.copy_only = not both
        self.desc_label.setVisible(both)
        self.desc.setVisible(both)
        self.move_note.setText('将移动原文件并提交一个 P4 变更单，工作区同步移动。' if both else
                               '只将所选 Depot 版本复制到目标本地目录。保留原文件，不改动 Depot，不覆盖同名文件。')
        self.confirm.setText('应用更改并提交' if both else '仅复制到本地')
        self.render_steps()

    def render_steps(self):
        p, steps, grid = self.parent().p, self.steps, self.grid
        kind = steps[0].request.kind
        moving = kind == 'move' and steps[0].label == '移动'
        root = self.upload_root
        if root is None:
            root = steps[0].entry.rel.rpartition('/')[0] if kind == 'put' else ''
        prefix = root + '/' if root else ''
        remote = p.cfg.depot + ('/' + root if root else '')
        if self.file_move:
            target = steps[0].request.dest.rpartition('/')[0]
            dest = p.cfg.depot + ('/' + target if target else '')
            self.destination.setText(('' if self.copy_only else f'目标 Depot　{dest}\n') + f'目标本地　{p.root / target}')
        else:
            self.destination.setText(f'Depot　{remote}\n本地　  {p.root / root}')
        total = 0
        for i, s in enumerate(steps):
            r = s.request
            size = s.source_stamp[0] if s.source_stamp else s.entry.local[0] if kind == 'local' else s.entry.bytes
            total += size
            item = cell('复制' if self.copy_only else s.label)
            if s.label in ('替换', '删除远端', '回收站', '移除本地'):
                item.setForeground(QColor(tone('dangerText')))
            grid.setItem(i, 0, item)
            name = r.rel.removeprefix(prefix) if not r.dest else r.rel + '   →   ' + (r.dest if moving else Path(r.dest).name)
            file = cell(name)
            if r.source:
                file.setToolTip(f'来源：{r.source}\n目标：{p.cfg.depot}/{r.rel}')
            grid.setItem(i, 1, file)
            grid.setItem(i, 2, cell(human(size)))
        details = [f'{len(steps)} 个文件', human(total)]
        download = sum(s.entry.size for s in steps if s.download)
        if self.copy_only:
            details.append('不提交 P4')
        elif download and kind != 'sync':
            details.append('需先同步 ' + human(download))
        if kind == 'put':
            count = sum(1 for s in steps if s.entry.rev)
            details.append(f'新增 {len(steps)-count}，替换 {count}')
        self.totals.setText('　·　'.join(details))

    def choose_target(self):
        picker = DepotPicker(self, self.parent(), self.base_folder)
        if picker.exec() and picker.folder != self.base_folder:
            self.retarget(picker.folder)
        picker.deleteLater()

    def choose_wrapper(self):
        name, ok = QInputDialog.getText(self, '放入文件夹', '在目标目录下放入一层文件夹。留空可取消，源文件不移动。', text=self.wrapper)
        if ok and name.strip() != self.wrapper:
            self.retarget(self.base_folder, name.strip())

    def retarget(self, folder, wrapper=None):
        wrapper = self.wrapper if wrapper is None else wrapper
        try:
            root = join(folder, wrapper) if wrapper else folder
        except UserError as exc:
            return error(self, exc)
        old = self.upload_root + '/' if self.upload_root else ''
        prefix = root + '/' if root else ''
        rels = [prefix + s.request.rel.removeprefix(old) for s in self.steps]
        if self.replan(rels, root, self.write):
            self.base_folder, self.wrapper = folder, wrapper
            self.wrap.setText('修改文件夹…' if wrapper else '放入文件夹…')

    def edit_issue(self):
        try:
            dialog = Rename(self, [s.entry for s in self.steps], upload=True)
        except UserError as exc:
            return error(self, exc, '无法读取本机关联')
        if self.upload_root is None:
            dialog.use_title.setEnabled(False)
            dialog.issue_name.setReadOnly(True)
            dialog.grid.setEditTriggers(QAbstractItemView.NoEditTriggers)
            for field in dialog.fields:
                field.setEnabled(False)
        if dialog.exec():
            if dialog.destinations != [s.entry.rel for s in self.steps]:
                if self.upload_root is None:
                    return error(self, '替换文件不能更改名称。')
                if not self.replan(dialog.destinations, self.upload_root, dialog.write):
                    return
            self.write = dialog.write
            self.issue_link.setText(f'易协作 #{self.write.ticket.number}…' if self.write else '关联易协作…')
            self.confirm.setText(('核对易协作并上传…' if self.write.updates else '确认上传并关联') if self.write else '确认上传并提交')
            self.unlink.setVisible(bool(self.write))
        dialog.deleteLater()

    def unlink_issue(self):
        self.write = None
        self.issue_link.setText('关联易协作…')
        self.confirm.setText('确认上传并提交')
        self.unlink.hide()

    def replan(self, rels, folder, write):
        window = self.parent()
        p = window.p
        requests = [replace(s.request, rel=rel) for s, rel in zip(self.steps, rels)]
        if window.conflicting({p.root / r.rel for r in requests}):
            return error(self, '新目标正在传输，请选择其他目录。')
        try:
            steps = busy(self, '正在重新检查映射、版本和重名文件…', lambda _: plan(p, requests))
            if write:
                write.target(p, rels)
        except Exception as exc:
            return error(self, exc, '无法更改上传目录')
        if self.choice:
            paths = {p.cfg.depot+'/'+a.entry.rel: p.cfg.depot+'/'+b.entry.rel for a, b in zip(self.steps, steps)}
            body = self.choice.body
            if body != '\n'.join(paths):
                self.notify.setChecked(False)
                self.pick.setText('请重新核对消息…')
            self.choice = replace(self.choice, body='\n'.join(paths.get(line, line) for line in body.split('\n')))
        auto = '上传文件：' + self.steps[0].entry.name + (f' 等 {len(steps)} 个文件' if len(steps) > 1 else '')
        if self.desc.toPlainText() == auto:
            self.desc.setPlainText(auto.replace(self.steps[0].entry.name, steps[0].entry.name, 1))
        self.steps, self.upload_root = steps, folder
        self.render_steps()
        return True

    def toggle(self, on):
        if on and not self.choice:
            return self.select_notice()
        self.targets.setVisible(on)
        self.details.setVisible(on)
        if on:
            n = self.choice
            self.targets.show_targets(n)
            text = f'将发送到 {len(n.recipients)} 个会话'
            if n.images:
                text += '　·　内嵌图片'
            if n.attachments:
                text += f'　·　另外发送 {len(self.steps)} 个完整源文件'
            self.details.setText(text)

    def select_notice(self):
        depots = [self.parent().p.cfg.depot + '/' + s.entry.rel for s in self.steps]
        picker = NoticePicker(self, depots, self.choice)
        if picker.exec():
            self.choice = picker.notice
            self.pick.setText('发送到 POPO…')
            self.notify.setChecked(True)
            self.toggle(True)
        elif not self.choice:
            self.notify.setChecked(False)
        picker.deleteLater()

    def accept(self):
        if self.submitting and not self.copy_only:
            self.description = self.desc.toPlainText().strip()
            if not self.description:
                return error(self, '请填写提交说明。')
        self.notice = None
        if self.steps[0].request.kind == 'put' and self.notify.isChecked():
            if not self.choice:
                return error(self, '请选择接收方。')
            self.notice = self.choice
        if self.write and self.write.updates and not IssueReview(self, self.write, 'put').exec():
            return
        super().accept()


class Preview(Dialog):
    def __init__(self, owner, entry, picture, reason):
        super().__init__(owner, '文件预览', 620)
        self.setMaximumWidth(800)
        self.note(entry.name, INK)
        self.area = label(reason or '该文件格式没有缩略图。', 12, DIM)
        self.area.setWordWrap(True)
        self.area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if picture or (entry.local and Path(entry.rel).suffix.lower() in PHOTOSHOP):
            self.area.setObjectName('preview')
            self.area.setFixedSize(660, 395)
            self.area.setText('正在读取高清合成图…')
            if picture:
                self.set_image(picture)
        self.body.addWidget(self.area)
        self.hint = self.note('')
        self.hint.hide()
        self.note(f'{entry.status}　·　{human(entry.bytes)}　·　{pretty_date(entry)}' + (f'　·　#{entry.rev}' if entry.rev else ''))
        self.note(str(owner.file_path(entry.rel)) if owner.source else owner.p.cfg.depot + '/' + entry.rel + '\n' + str(owner.p.path(entry.rel)))
        self.body.addLayout(row(button('复制路径', lambda: owner.copy(entry.rel), 'copy'), None,
                                button('关闭', self.reject), button('打开所在文件夹' if entry.local else '同步到本地',
                                self.accept, 'folder' if entry.local else 'down', 'primary')))

    def set_image(self, picture, native=None):
        ratio = self.devicePixelRatioF()
        scaled = picture.scaled(self.area.size() * ratio, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        self.area.setPixmap(scaled)
        if native:
            self.area.setToolTip(f'原图 {native[0]} × {native[1]}')

    def failed(self, reason):
        if self.area.pixmap().isNull():
            self.area.setText(reason)
        else:
            self.hint.setText('仅显示内嵌缩略图 · ' + reason)
            self.hint.show()


class ImageView(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.photo = self.scene().addPixmap(QPixmap())
        self.photo.setTransformationMode(Qt.SmoothTransformation)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet('background:#141311; border:0;')

    def fit(self):
        self.fitInView(self.photo, Qt.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def wheelEvent(self, event):
        step = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        if 0.01 < self.transform().m11() * step < 12:
            self.scale(step, step)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.fit()
        event.accept()


class FullPreview(QDialog):
    def __init__(self, owner, entry, picture):
        super().__init__(owner, Qt.Dialog | Qt.FramelessWindowHint)
        self.setWindowTitle(entry.name + ' · 轻传全屏预览')
        self.setStyleSheet('QDialog {background:#141311;} QPushButton {color:white; background:#332F2A; border:0;} QPushButton:hover {background:#4A443D;}')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 10)
        self.hint = label('正在读取高清合成图…', 12, '#C9C1B8')
        layout.addLayout(row(label(entry.name, 13, '#F8F4EF', True), self.hint, None,
                             label('滚轮缩放 · 拖动平移', 12, '#C9C1B8'),
                             button('适应屏幕', lambda: self.view.fit()), button('退出  Esc', self.reject)))
        self.view = ImageView()
        layout.addWidget(self.view, 1)
        if picture:
            self.set_image(picture)
        self.setWindowState(Qt.WindowFullScreen)

    def set_image(self, picture, native=None):
        self.view.photo.setPixmap(picture)
        self.view.scene().setSceneRect(self.view.photo.boundingRect())
        self.view.fit()
        if native:
            self.hint.setText(f'{native[0]} × {native[1]}')

    def failed(self, reason):
        self.hint.setText('无法读取高清合成图' if self.view.photo.pixmap().isNull() else '仅显示内嵌缩略图')
        self.hint.setToolTip(reason)
