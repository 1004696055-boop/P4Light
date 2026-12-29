"""P4 轻传 — Windows desktop entry point."""
from __future__ import annotations

import hashlib
import time
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from shiboken6 import isValid
from PySide6.QtCore import Qt, QSize, QTimer, QPoint, QSettings, Signal
from PySide6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QHBoxLayout,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSplitter, QStackedWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget, QStyleFactory)

import popo
import folder_cards
import cache_store
import file_clipboard
from issue_history import History
from contacts import ContactBook
from revisions import FileHistory
from changes import (Request, collect_uploads, copy_depot_locally, copy_local, execute, execute_folder, folder_requests,
                     execute_transfer, plan, prepare_transfer, sync_folder)
from dialogs import Checkout, Folder, FolderRename, FullPreview, IssueReview, NoticePicker, Preview, Rename, Review, Settings, send_helper
from perforce import (APP_DIR, SETTINGS, P4, Entry, Profile, UserError, check_rel, escaped, join, local_entries, read_snapshot, stamp,
                      write_snapshot)
from thumbnails import PHOTOSHOP, PREVIEWABLE, detail_pixels, local_preview, preview
from theme import apply_theme
from widgets import (ACCENT, DIM, INK, ROLE, AddressBar, DropTab, FolderTree, Gallery, Jobs, RefreshIcon, busy, button, error, font,
                     human, icon, label, line, pix, row, set_symbol, shortcut_text)


@dataclass(eq=False)
class Transfer:
    kind: str
    paths: set[Path]
    size: int
    done: int = 0
    status: str = '排队中'


class Window(QMainWindow):
    progress_changed = Signal(object, object)
    p4_submitted = Signal(str, object)

    def __init__(self, profile=None):
        super().__init__()
        self.appearance = QSettings(str(APP_DIR / 'appearance.ini'), QSettings.IniFormat)
        self.dark = self.appearance.value('dark', False, type=bool)
        apply_theme(self.dark)
        self.clip_export = None
        self.cache = cache_store.CacheStore(APP_DIR)
        self.cache_limit = self.appearance.value('cacheLimitMB', 1024, type=int)
        if not 1 <= self.cache_limit <= 102400:
            self.cache_limit = 1024
        self.history = History(APP_DIR)
        self.contacts = ContactBook(APP_DIR)
        self.setWindowTitle('轻传  ·  P4 文件工作台  25')
        self.setWindowIcon(icon('brand', size=48))
        QApplication.setWindowIcon(self.windowIcon())
        self.resize(1250, 825)
        self.setMinimumSize(980, 630)
        self.jobs, self.thumbs, self.disk = Jobs(3), Jobs(3), Jobs(1)
        self.large = Jobs(1)
        self.transfer_jobs = Jobs(2)
        self.transfers = set()
        self.checking = False
        self.progress_changed.connect(self.update_transfer, Qt.QueuedConnection)
        self.p4_submitted.connect(self.submitted, Qt.QueuedConnection)
        self.refreshing = set()
        self.pending_folders = set()
        self.refresh_failed = False
        self.replacement = None
        self.mode, self.order, self.folder = 'depot', '名称', ''
        self.shared, self.source = '', None
        self.split_names = {}
        self.folder_clipboard = None
        self.trees = {}
        self.tabs = {}
        self.last_result = ''
        self.last_notice = None
        self.epoch = self.page = 0
        self.pages = {}
        self.loading = set()
        self.warming = False
        self.warm_timer = QTimer(self, singleShot=True, interval=180)
        self.warm_timer.timeout.connect(self.warm_children)
        self.busy_write = False
        self.entries, self.dirs = [], []
        self.p = None
        self.cfg = profile or Profile.load()
        self.build()
        if profile is None and not SETTINGS.is_file():
            self.connect_label.setText('●  未连接')
            self.status('完成首次设置后即可浏览文件。')
            self.empty('欢迎使用轻传', '请先设置 P4 连接和工作区。', True)
            QTimer.singleShot(0, lambda: self.settings(first=True))
        else:
            QTimer.singleShot(0, self.connect)

    def build(self):
        self.base = QWidget()
        self.base.setObjectName('main')
        self.setCentralWidget(self.base)
        shell = QHBoxLayout(self.base)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(7)
        shell.addWidget(self.splitter)
        side = QWidget()
        side.setObjectName('side')
        side.setMinimumWidth(218)
        self.splitter.addWidget(side)
        left = QVBoxLayout(side)
        left.setContentsMargins(15, 19, 15, 16)
        left.setSpacing(10)
        self.mark = label('')
        self.mark.setPixmap(pix('brand', 34))
        tag = label('P4', 11, ACCENT, True)
        tag.setObjectName('p4tag')
        tag.setFixedHeight(21)
        self.username = label('', 12, DIM)
        self.username.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        brand = row(4, self.mark, label('轻传', 20, INK, True), tag, self.username, gap=6)
        brand.setStretchFactor(self.username, 1)
        left.addLayout(brand)
        left.addSpacing(14)
        self.tree_title = label('文件树', 14, INK, True)
        left.addLayout(row(1, self.tree_title, None,
                           button('', self.settings, 'focus', 'flat', '设置浏览范围，只读指定目录树'), gap=4))
        segment = QWidget()
        segment.setObjectName('segments')
        choices = QHBoxLayout(segment)
        choices.setContentsMargins(3, 3, 3, 3)
        choices.setSpacing(1)
        self.modes = QButtonGroup(self)
        self.stack = QStackedWidget()
        for mode, title, tip in [('depot', 'Depot', '拖入文件，预览后提交到当前远端目录'),
                                 ('local', '本地', '拖入文件，复制到当前本地目录，不上传')]:
            b = self.tabs[mode] = DropTab(title)
            b.setObjectName('segment')
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda checked=False, m=mode: self.switch_mode(m))
            b.setAcceptDrops(True)
            b.dropped.connect(lambda files, m=mode: self.drop_files(files, self.tab_folder(m), m))
            b.setMinimumHeight(28)
            b.setCheckable(True)
            b.setChecked(mode == self.mode)
            self.modes.addButton(b)
            choices.addWidget(b, 1)
            # The two drop-target trees keep their own expansion and selection.
            for pinned in (False, True):
                tree = self.trees[pinned, mode] = FolderTree(mode == 'local')
                tree.setHeaderHidden(True)
                tree.setIndentation(16)
                tree.setIconSize(QSize(18, 18))
                tree.setUniformRowHeights(True)
                tree.setAnimated(False)
                tree.setExpandsOnDoubleClick(False)
                tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                tree.setTextElideMode(Qt.TextElideMode.ElideRight)
                tree.currentItemChanged.connect(self.visit)
                tree.itemExpanded.connect(self.expand_branch)
                tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                tree.customContextMenuRequested.connect(self.folder_menu)
                tree.prefetch.connect(self.prefetch)
                tree.dropped.connect(lambda files, folder, m=mode: self.drop_files(files, folder, m))
                tree.files_moved.connect(self.move_depot_files)
                tree.moved.connect(lambda src, target: self.folder_action(src, 'move', target))
                self.stack.addWidget(tree)
        left.addWidget(segment)
        self.tree = self.trees[False, self.mode]
        self.stack.setCurrentWidget(self.tree)
        left.addWidget(self.stack, 1)
        left.addWidget(line())
        self.connect_label = label('正在连接…', 12, DIM)
        self.account = label('', 12, DIM)
        self.account.setMinimumWidth(0)
        self.account.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.theme_toggle = button('', self.toggle_theme, 'moon', 'flat')
        self.theme_icon()
        left.addLayout(row(2, self.connect_label, None, self.theme_toggle,
                           button('', self.settings, 'settings', 'flat', '连接与浏览范围'), gap=4))
        left.addWidget(self.account)
        workspace = QWidget()
        workspace.setMinimumWidth(650)
        self.splitter.addWidget(workspace)
        right = QVBoxLayout(workspace)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.up = button('', self.parent_dir, 'back', 'flat', '上一级目录 · Backspace')
        self.crumbs = AddressBar()
        self.crumbs.navigate.connect(self.navigate)
        self.edit_btn = self.crumbs.toggle
        self.copy_btn = button('', self.copy, 'copy', 'flat', '复制当前路径')
        self.search = QLineEdit()
        self.search.setObjectName('search')
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(209)
        self.search_icon = self.search.addAction(icon('search', DIM), QLineEdit.ActionPosition.LeadingPosition)
        self.refresh_button = button('', self.refresh, 'refresh', 'flat')
        self.search.textChanged.connect(self.filter_files)
        bar = row(self.up, self.crumbs, self.edit_btn, self.copy_btn, 12, self.search,
                  self.refresh_button, gap=6)
        bar.setContentsMargins(18, 15, 20, 14)
        right.addLayout(bar)
        right.addWidget(line())
        self.title = label('', 24, INK, True)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary = label('', 12, DIM)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head = QVBoxLayout()
        head.setSpacing(5)
        head.addWidget(self.title)
        self.page_spinner = RefreshIcon()
        stats = row(self.page_spinner, self.summary)
        stats.setStretchFactor(self.summary, 1)
        head.addLayout(stats)
        self.new = button('新建文件夹', self.create_folder, 'new')
        self.upload = button('上传文件', self.choose_files, 'up', 'primary', '选择多个文件，也可以拖放文件或文件夹到这里')
        self.upload_more = button('', self.upload_menu, 'chevron', 'flat', '上传文件夹或本地选中项')
        self.upload.setContextMenuPolicy(Qt.CustomContextMenu)
        self.upload.customContextMenuRequested.connect(lambda pos: self.upload_menu(self.upload.mapToGlobal(pos)))
        self.upload.setFixedHeight(38)
        self.new.setFixedHeight(38)
        top = QHBoxLayout()
        top.setContentsMargins(29, 22, 18, 15)
        top.setSpacing(10)
        top.addLayout(head, 1)
        self.pin = button('固定本地目录', self.toggle_pin, 'pin', 'flat', '固定右侧的本地文件，左侧独立选择上传或复制目录')
        self.pin.setCheckable(True)
        self.pin.setEnabled(False)
        self.pick_source = button('更换目录', self.choose_source, 'folder')
        self.send_selected = button('上传所选', self.transfer_selected, 'up', 'primary')
        self.send_selected.setFixedHeight(38)
        self.pick_source.hide()
        self.send_selected.hide()
        top.addWidget(self.pin)
        top.addWidget(self.pick_source)
        top.addWidget(self.send_selected)
        top.addWidget(self.new)
        top.addWidget(self.upload)
        top.addWidget(self.upload_more)
        right.addLayout(top)
        self.receipt = QWidget()
        self.refresh_note = label('', 13, ACCENT, True)
        self.refresh_note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.refresh_note.setMinimumHeight(26)
        self.compare_button = button('版本对比…', lambda: self.file_history(*self.replacement), style='flat')
        receipt = row(self.refresh_note, self.compare_button)
        receipt.setStretchFactor(self.refresh_note, 1)
        receipt.setContentsMargins(29, 0, 24, 6)
        self.receipt.setLayout(receipt)
        self.receipt.hide()
        self.receipt_timer = QTimer(self, singleShot=True, interval=12000)
        self.receipt_timer.timeout.connect(self.receipt.hide)
        right.addWidget(self.receipt)
        self.sync = button('同步目录', self.sync_selection, 'down', 'flat', '同步所选文件；未选择时预览整个目录及子目录')
        self.swap = button('替换', self.replace_file, 'replace', 'flat')
        self.rename = button('批量改名', self.rename_files, 'rename', 'flat')
        self.trash = button('', self.delete_menu, 'trash', 'flat', '删除选项 · 本地或远端')
        self.sort = button('', self.sort_menu, 'sort', 'flat', '排序 · 名称')
        self.grid_button = button('', lambda: self.view(True), 'grid', 'flat', '缩略图视图')
        self.list_button = button('', lambda: self.view(False), 'list', 'flat', '列表视图')
        for b in (self.list_button, self.grid_button):
            b.setCheckable(True)
        self.tool_line = line(True)
        self.target_name = label('', 13, ACCENT, True)
        self.target_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.target_name.hide()
        self.gallery = Gallery()
        self.zoom = self.gallery.zoom
        self.smaller = button('−', lambda: self.zoom.setValue(self.zoom.value()-1), style='flat', tip='缩小缩略图 · Ctrl + 滚轮向下')
        self.larger = button('+', lambda: self.zoom.setValue(self.zoom.value()+1), style='flat', tip='放大缩略图 · Ctrl + 滚轮向上')
        for b in (self.smaller, self.larger):
            b.setFixedWidth(24)
            b.setFont(font(16))
        tools = row(self.sync, self.tool_line, self.swap, self.rename, self.trash, self.target_name, None,
                    self.smaller, self.zoom, self.larger, 4, self.sort, line(True), self.grid_button, self.list_button, gap=4)
        tools.setStretchFactor(self.target_name, 4)
        tools.setContentsMargins(22, 0, 24, 7)
        right.addLayout(tools)
        self.gallery.request.connect(self.queue_thumb)
        self.author_queue = {}
        self.gallery.author_requested.connect(self.queue_author)
        self.gallery.author_clicked.connect(self.chat_uploader)
        self.gallery.itemSelectionChanged.connect(self.selection)
        self.gallery.itemDoubleClicked.connect(self.open_item)
        self.gallery.dropped.connect(self.drop_files)
        self.gallery.customContextMenuRequested.connect(self.file_menu)
        outer = QHBoxLayout()
        outer.setContentsMargins(21, 0, 12, 8)
        outer.addWidget(self.gallery)
        right.addLayout(outer, 1)
        self.blank = QWidget(self.base)
        center = QVBoxLayout(self.blank)
        center.addStretch()
        placeholder = label('')
        placeholder.setPixmap(pix('folder', 46))
        center.addWidget(placeholder, 0, Qt.AlignmentFlag.AlignCenter)
        self.empty_title = label('正在读取目录…', 16, INK, True)
        self.empty_note = label('', 12, DIM)
        for item in (self.empty_title, self.empty_note):
            item.setAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setWordWrap(True)
            center.addWidget(item)
        self.fix = button('检查连接与映射', self.settings)
        center.addWidget(self.fix, 0, Qt.AlignmentFlag.AlignCenter)
        self.fix.hide()
        center.addStretch()
        self.blank.hide()
        right.addWidget(line())
        self.feedback = label('正在连接 P4…', 12, DIM)
        self.feedback.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tip = label('拖入文件或文件夹即可上传', 12, DIM)
        self.tip.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.task_panel = QWidget()
        self.task_label = label('', 12, INK, True)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setStyleSheet('QProgressBar, QProgressBar::chunk {border-radius:3px;}')
        self.amount = label('', 12, DIM)
        task_row = row(self.task_label, self.progress, self.amount, gap=12)
        task_row.setStretchFactor(self.progress, 1)
        self.task_panel.setLayout(task_row)
        self.task_panel.hide()
        self.refresh_icon = RefreshIcon()
        foot = row(self.feedback, self.task_panel, 14, self.refresh_icon, self.tip)
        foot.setStretchFactor(self.feedback, 1)
        foot.setStretchFactor(self.task_panel, 1)
        foot.setContentsMargins(28, 11, 25, 12)
        right.addLayout(foot)
        self.view(True)
        self.shortcuts = {}
        def bind(key, title, default, action, scope=None):
            shortcut = QShortcut(scope or self)
            if scope:
                shortcut.setContext(Qt.WidgetShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(action)
            self.shortcuts[key] = (title, default, shortcut)
        bind('copy', '复制文件', 'Ctrl+C', self.copy_files, self.gallery)
        bind('image', '复制文件为图片', 'Ctrl+Alt+C', lambda: self.copy_files(True), self.gallery)
        bind('path', '复制路径', 'Ctrl+Shift+C', self.copy_selection, self.gallery)
        bind('paste', '粘贴文件', 'Ctrl+V', self.paste_files)
        bind('preview', '查看预览', 'Space', lambda: self.detail(self.gallery.currentItem()), self.gallery)
        bind('open', '打开文件或文件夹', 'Enter', self.open_current, self.gallery)
        bind('folder', '打开本地目录', 'Ctrl+Enter', lambda: self.open_folder(None if self.source else self.folder), self.gallery)
        self.tree_folder = QShortcut(self.stack)
        self.tree_folder.setContext(Qt.WidgetWithChildrenShortcut)
        self.tree_folder.setAutoRepeat(False)
        self.tree_folder.activated.connect(self.open_tree_folder)
        for key, title, default in (
            ('popo', '发送到 POPO', 'Ctrl+P'),
            ('helper', '发送到 POPO 文件管理助手', 'Ctrl+Shift+P'),
            ('issue', '关联易协作', 'Ctrl+Shift+I'),
            ('check', '查证', 'Ctrl+I'),
            ('history', '版本历史与对比', 'Ctrl+H'),
            ('sync', '同步到本地', 'Ctrl+D'),
            ('uploadSelected', '上传所选到 Depot', 'Ctrl+Shift+U'),
            ('replace', '替换', 'Ctrl+R'),
        ):
            bind(key, title, default, lambda k=key: self.run_file_command(k), self.gallery)
        bind('rename', '批量改名', 'F2', self.rename_files, self.gallery)
        bind('delete', '打开删除选项', 'Del', self.trash.click, self.gallery)
        bind('new', '新建文件夹', 'Ctrl+Shift+N', lambda: self.new.click() if not self.source else None)
        bind('upload', '上传文件', 'Ctrl+U', self.choose_files)
        bind('parent', '上一级目录', 'Backspace', self.parent_dir, self.gallery)
        bind('up', '上一级目录（备用）', 'Alt+Up', self.parent_dir)
        bind('search', '搜索当前目录', 'Ctrl+F', self.search.setFocus)
        bind('address', '编辑地址栏', 'Ctrl+L', self.crumbs.start_edit)
        bind('addressAlt', '编辑地址栏（备用）', 'F4', self.crumbs.start_edit)
        bind('refresh', '刷新', 'F5', self.refresh)
        bind('grid', '缩略图视图', 'Ctrl+1', self.grid_button.click)
        bind('list', '列表视图', 'Ctrl+2', self.list_button.click)
        self.apply_shortcuts()
        self.enabled(False)
        self.splitter.handle(1).setToolTip('左右拖动调整文件树宽度')
        self.splitter.resize(self.size())
        width = self.width() - self.splitter.handleWidth()
        sidebar = round(width * self.appearance.value('sideRatio', 252 / width, type=float))
        self.splitter.setSizes([sidebar, width - sidebar])
        self.splitter.splitterMoved.connect(self.split_moved)

    def apply_shortcuts(self):
        # Saved bindings take precedence over defaults added in newer releases.
        used = set()
        for key in sorted(self.shortcuts, key=lambda k: not self.appearance.contains('keys/' + k)):
            _, default, shortcut = self.shortcuts[key]
            text = shortcut_text(QKeySequence(self.appearance.value('keys/' + key, default)))
            keys = []
            if text and text not in used:
                used.add(text)
                keys.append(QKeySequence(text))
                if text.endswith('Enter'):
                    keys.append(QKeySequence(text.replace('Enter', 'Return')))
            shortcut.setKeys(keys)
        self.tree_folder.setKeys(self.shortcuts['folder'][2].keys())
        def hint(text, key):
            seq = self.shortcuts[key][2].key().toString()
            return text + (' · ' + seq if seq else '')
        self.search.setPlaceholderText(hint('搜索当前目录', 'search'))
        self.crumbs.edit_tip = hint('编辑或粘贴路径', 'address')
        if not self.crumbs.currentIndex():
            self.edit_btn.setToolTip(self.crumbs.edit_tip)
        self.up.setToolTip(hint('上一级目录', 'parent'))
        self.refresh_button.setToolTip(hint('刷新', 'refresh'))
        self.upload.setToolTip(hint('选择文件上传，右键可粘贴文件', 'paste'))
        self.sync.setToolTip(hint('同步所选文件或目录', 'sync') + '；未选择时点击可预览整个目录及子目录')
        self.swap.setToolTip(hint('替换所选文件', 'replace'))

    def open_current(self):
        item = self.gallery.currentItem()
        if item and item.isSelected():
            self.open_item(item)

    def split_moved(self, pos, index):
        sizes = self.splitter.sizes()
        self.appearance.setValue('sideRatio', sizes[0] / sum(sizes))
        self.layout_blank()

    def theme_icon(self):
        tip = '切换到浅色模式' if self.dark else '切换到深色模式'
        self.theme_toggle.setToolTip(tip)
        self.theme_toggle.setAccessibleName(tip)
        set_symbol(self.theme_toggle, 'sun' if self.dark else 'moon')

    def toggle_theme(self):
        self.dark = not self.dark
        self.appearance.setValue('dark', self.dark)
        apply_theme(self.dark)
        for b in self.findChildren(QPushButton):
            if symbol := b.property('symbol'):
                set_symbol(b, symbol)
        self.theme_icon()
        self.mark.setPixmap(pix('brand', 34))
        self.setWindowIcon(icon('brand', size=48))
        QApplication.setWindowIcon(self.windowIcon())
        self.search_icon.setIcon(icon('search', DIM))
        self.crumbs.render_links()
        self.layout_blank()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'blank'):
            QTimer.singleShot(0, self.layout_blank)

    def layout_blank(self):
        vp = self.gallery.viewport()
        self.blank.setGeometry(vp.rect().translated(vp.mapTo(self.base, QPoint(0, 0))).adjusted(40, 0, -40, 0))
        self.username.setText(self.username.fontMetrics().elidedText(self.cfg.user, Qt.ElideRight, self.username.width()))
        self.account.setText(self.account.fontMetrics().elidedText(self.cfg.client, Qt.ElideMiddle, self.account.width()))
        self.update_path()

    def directory_path(self):
        if self.source:
            return str(self.source)
        if self.mode == 'local':
            return str(Path(self.cfg.local) / self.folder)
        return self.cfg.depot + ('/' + self.folder if self.folder else '')

    def file_path(self, rel):
        return self.source / rel if self.source else self.p.path(rel)

    def update_path(self):
        path = self.directory_path()
        if self.crumbs.path != path:
            self.crumbs.set_path(path)
        name = path.rsplit('/', 1)[-1] if path.startswith('//') else Path(path).name or path
        self.title.setText(self.title.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, max(150, self.title.width())))
        self.title.setToolTip(path)
        self.up.setEnabled(self.source.parent != self.source if self.source else bool(self.folder))

    def navigate(self, text):
        if not self.p:
            return
        try:
            depot = text.startswith('//')
            if depot:
                path = text.rstrip('/').removesuffix('/...').rstrip('/')
                if not path.startswith('//') or not check_rel(path[2:]):
                    raise UserError('请输入具体的 Depot 目录。')
                inside = path == self.cfg.depot or path.startswith(self.cfg.depot + '/')
                rel = path[len(self.cfg.depot):].lstrip('/') if inside else ''
            else:
                path = Path(text)
                if not path.is_absolute() or path.drive.startswith('\\\\') or '..' in path.parts:
                    raise UserError('请输入 // 开头的 Depot 路径或本机绝对路径。')
                if self.source:
                    return self.set_source(path)
                inside = path.is_relative_to(self.p.root)
                rel = '/'.join(path.relative_to(self.p.root).parts) if inside else ''
            if self.source and depot:
                if not inside:
                    raise UserError('目标必须在已选 Depot 范围内；请在设置中更改范围。')
                self.switch_mode('depot', rel)
            elif inside:
                target = 'depot' if depot else 'local'
                self.switch_mode(target, rel)
            else:
                if self.transfers or self.checking:
                    raise UserError('传输中可以浏览当前范围，请等传输结束后再切换根目录。')
                if QMessageBox.question(self, '切换浏览范围', f'路径在当前范围之外。要将以下目录设为本次浏览根吗？\n{path}\n\n不会修改已保存的设置。',
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
                cfg = replace(self.cfg, depot=path if depot else '', local='' if depot else str(path))
                connection = busy(self, '正在核对新的浏览范围…', lambda _: P4(cfg).connect())
                self.cfg = connection.cfg
                self.mode = 'depot' if depot else 'local'
                self.connect(connection)
        except Exception as exc:
            error(self, exc, '无法跳转')

    def toggle_pin(self):
        self.pin.setChecked(bool(self.source))
        if self.source:
            self.source = None
            self.switch_mode(self.browse_mode, self.shared)
            return
        try:
            path = self.p.path(self.shared)
            if not path.is_dir():
                return self.choose_source()
            self.set_source(path)
        except Exception as exc:
            error(self, exc)

    def choose_source(self):
        name = QFileDialog.getExistingDirectory(self, '选择要固定在右侧的本地目录', str(self.source or self.p.root))
        if name:
            try:
                self.set_source(Path(name))
            except Exception as exc:
                error(self, exc)

    def set_source(self, path):
        if not path.is_absolute() or path.drive.startswith('\\\\') or '..' in path.parts or not path.is_dir():
            raise UserError('本地来源必须是已有的本机文件夹。')
        entering = self.source is None
        self.source = path
        if entering:
            self.browse_mode = self.mode
            self.switch_mode(self.mode, self.shared)
            if self.ready and str(path) == self.crumbs.path:
                # Reuse this local listing without losing search, selection or scroll.
                dirs = [d.rsplit('/', 1)[-1] for d in self.dirs]
                files = [replace(e, rel=e.name) for e in self.entries]
                self.update_path()
                self.display((dirs, files))
                return
        self.read_source()

    def read_source(self):
        self.clear_view(self.folder)
        path, page = self.source, self.page
        token = object()
        self.mark_refresh(token, True)
        def done(ok, result):
            self.mark_refresh(token, False, ok)
            if self.page != page:
                return
            if ok:
                self.display(result)
            else:
                self.empty('无法读取本地来源', str(result))
                self.status('请重新选择本地来源')
        self.disk.start(lambda: local_entries(path), done)


    def empty(self, title, text='', settings=False):
        self.empty_title.setText(title)
        self.empty_note.setText(text)
        self.fix.setVisible(settings)
        self.blank.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not settings)
        self.layout_blank()
        self.blank.show()

    def enabled(self, on):
        self.ready = on
        for ctrl in (self.new, self.upload, self.upload_more, self.gallery, self.search):
            ctrl.setEnabled(on)
        self.selection()

    def status(self, text):
        self.feedback.setText(text)
        self.feedback.setToolTip(text)

    def connection_tone(self, color):
        self.connect_label.setProperty('tone', color)
        style = self.connect_label.style()
        style.unpolish(self.connect_label)
        style.polish(self.connect_label)

    def connect(self, existing=None):
        self.epoch += 1
        epoch = self.epoch
        self.p = None
        self.pin.setEnabled(False)
        self.shared, self.source = '', None
        self.split_names = {}
        self.folder_clipboard = None
        for tree in self.trees.values():
            tree.clear()
        self.pages.clear()
        self.loading.clear()
        self.refreshing.clear()
        self.refresh_icon.set_busy(False)
        self.page_spinner.set_busy(False)
        self.pending_folders.clear()
        self.receipt.hide()
        self.clear_view('')
        self.connect_label.setText('●  正在连接')
        self.connection_tone(DIM)
        self.username.setToolTip(self.cfg.user)
        self.account.setToolTip(f'{self.cfg.user}\n{self.cfg.client}\n{self.cfg.port}')
        self.status('正在核对 P4 登录与映射…')
        self.copy_btn.setEnabled(False)
        def connected(ok, result):
            if epoch != self.epoch:
                return
            if not ok:
                self.connect_label.setText('●  连接失败')
                self.connection_tone('dangerText')
                self.status('连接失败，请在设置中检查 P4 登录和工作区。')
                self.empty('无法读取工作区', str(result), True)
                return
            self.p = result
            self.copy_btn.setEnabled(True)
            self.pin.setEnabled(True)
            self.cfg = result.cfg
            self.connect_label.setText('●  P4 已连接')
            self.connection_tone('ok')
            self.reset_tree()
        if existing:
            connected(True, existing)
        else:
            self.jobs.start(P4(self.cfg).connect, connected)

    def start_cache_maintenance(self):
        self.cache_timer = QTimer(self, interval=5000)
        self.cache_timer.timeout.connect(self.trim_cache)
        self.cache_timer.start()
        self.trim_cache(startup=True)

    def trim_cache(self, startup=False):
        if startup or cache_store.changed.is_set():
            cache_store.changed.clear()
            self.disk.start(lambda: self.cache.sweep(self.cache_limit * cache_store.MB, cleanup=startup,
                                                    include_temp=startup), lambda *_: None)

    def settings(self, rel=None, *, first=False):
        if self.transfers or self.checking:
            return error(self, '传输完成后再修改连接或浏览范围。')
        cfg = self.cfg
        if rel is not None and self.p:
            cfg = replace(cfg, depot=self.cfg.depot + '/' + rel, local=str(self.p.path(rel)))
        dlg = Settings(self, cfg, first=first)
        if dlg.exec():
            self.cfg = dlg.connection.cfg
            self.connect(dlg.connection)

    def upload_target(self):
        if self.mode == 'depot':
            return self.folder
        for pinned in ((True, False) if self.source else (False,)):
            selected = self.trees[pinned, 'depot'].currentItem()
            if selected:
                return selected.data(0, ROLE)
        return self.shared

    def tab_folder(self, mode):
        if self.source:
            if mode == 'depot':
                return self.upload_target()
            item = self.trees[True, mode].currentItem()
            if item:
                return item.data(0, ROLE)
        # After a one-sided rename, don't construct a phantom path on the other tab.
        if self.split_names and not self.source:
            current = self.split_names[self.mode]
            if (self.shared + '/').startswith(current + '/'):
                return self.split_names[mode] + self.shared[len(current):]
        return self.shared

    def switch_mode(self, mode, rel=None):
        if not self.p:
            self.tabs[self.mode].setChecked(True)
            return
        if mode == self.mode and rel is None:
            return
        pinned = bool(self.source)
        if rel is None:
            rel = self.tab_folder(mode)
        self.mode = mode
        self.tree = self.trees[pinned, mode]
        self.stack.setCurrentWidget(self.tree)
        self.tabs[mode].setChecked(True)
        self.tree_title.setText('目标目录' if pinned else '文件树')
        self.pin.setChecked(pinned)
        self.pin.setText(' 取消固定' if pinned else ' 固定本地目录')
        self.pin.setToolTip('返回固定前的文件树和目录' if pinned else '固定当前本地目录，拖到左侧 Depot 上传或拖到本地复制')
        for control in (self.pick_source, self.send_selected, self.target_name):
            control.setVisible(pinned)
        for control in (self.new, self.upload, self.upload_more, self.tool_line, self.sync, self.swap, self.rename, self.trash):
            control.setVisible(not pinned)
        self.goto(rel)

    def reset_tree(self):
        for tree in self.trees.values():
            root = self.node('', tree)
            root.setToolTip(0, self.cfg.local if tree.local else self.cfg.depot)
        self.switch_mode(self.mode, '')

    def node(self, folder, parent):
        name = (folder or self.cfg.depot).rsplit('/', 1)[-1]
        node = QTreeWidgetItem(parent, [name])
        node.setData(0, ROLE, folder)
        node.setToolTip(0, str(self.p.root / folder) if (node.treeWidget() or self.tree).local else self.cfg.depot + '/' + folder)
        node.setIcon(0, icon('folder'))
        node.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        if not folder:
            node.setFont(0, font(13, True))
        return node

    def find_node(self, tree, folder, create=False):
        item = tree.topLevelItem(0)
        prefix = ''
        for part in folder.split('/') if folder else []:
            prefix = join(prefix, part)
            if create:
                item.setExpanded(True)
            child = next((item.child(i) for i in range(item.childCount()) if item.child(i).data(0, ROLE) == prefix), None)
            if not child:
                if not create:
                    return None
                child = self.node(prefix, item)
            item = child
        return item

    def goto(self, folder):
        self.p.path(folder)
        selected = self.tree.currentItem()
        if selected and selected.data(0, ROLE) == folder:
            self.visit(selected, keep_expansion=True)
            if folder:
                self.load('')
            return
        item = self.find_node(self.tree, folder, True)
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)
        if folder:
            self.load('')

    def expand_branch(self, item):
        if item.treeWidget() == self.tree and self.p:
            self.load(item.data(0, ROLE))

    def visit(self, item, old=None, keep_expansion=False):
        if not item or not self.p or item.treeWidget() != self.tree:
            return
        folder = item.data(0, ROLE)
        if self.source:
            self.folder = folder
            self.show_target()
        else:
            self.shared = folder
            self.clear_view(folder)
        self.load(folder, display=True)
        if not keep_expansion:
            item.setExpanded(True)

    def show_target(self):
        local = self.mode == 'local'
        target = str(self.p.root / self.folder) if local else self.cfg.depot + ('/' + self.folder if self.folder else '')
        verb = '复制到' if local else '上传到'
        name = Path(target).name if local else target.rsplit('/', 1)[-1]
        self.target_name.setText(('复制目标' if local else '上传目标') + '　·　' + name)
        self.target_name.setToolTip(target)
        self.status(verb + '　' + target)
        self.send_selected.setText(' 复制所选' if local else ' 上传所选')
        set_symbol(self.send_selected, 'copy' if local else 'up')
        self.send_selected.setToolTip(verb + '：' + target)
        self.selection()

    def parent_dir(self):
        if self.source:
            self.navigate(str(self.source.parent))
            return
        node = self.tree.currentItem()
        if node and node.parent():
            self.tree.setCurrentItem(node.parent())

    def clear_view(self, folder):
        self.warm_timer.stop()
        self.page += 1
        self.thumbs.pool.clear()
        self.gallery.pictures.clear()
        self.gallery.authors.clear()
        self.author_queue.clear()
        self.gallery.folder_counts.clear()
        self.folder_queue = []
        self.pending, self.problems = set(), {}
        self.folder = folder
        self.last_result = ''
        self.entries, self.dirs = [], []
        self.search.clear()
        self.gallery.verticalScrollBar().setValue(0)
        self.gallery.clear()
        self.enabled(False)
        self.summary.setText('正在读取…')
        self.empty('正在读取目录…', '仅读取当前层级，不同步工作区文件。')

    def submitted(self, change, steps):
        self.receipt_timer.stop()
        first = steps[0].entry
        self.replacement = (first.rel, change) if len(steps) == 1 and first.rev and Path(first.name).suffix.lower() in PREVIEWABLE else None
        self.compare_button.setVisible(bool(self.replacement))
        self.receipt_title = f'已提交 CL {change} · {len(steps)} 个文件'
        self.refresh_note.setText(self.receipt_title + ' · 正在更新文件列表…')
        self.refresh_note.setToolTip(self.cfg.depot + '/' + first.rel)
        self.receipt.show()
        self.after_write(self.receipt_title, [s.entry.rel.rpartition('/')[0] for s in steps])

    def finish_refresh(self):
        if self.refreshing:
            return
        self.pending_folders.clear()
        if not self.receipt.isHidden() and not self.receipt_timer.isActive():
            result = '部分目录刷新失败，请点击刷新重试' if self.refresh_failed else '文件列表已刷新'
            self.refresh_note.setText(self.receipt_title + ' · ' + result)
            self.receipt_timer.start()

    def mark_refresh(self, key, active, ok=True):
        if active:
            self.refreshing.add(key)
        else:
            if key in self.refreshing and not ok:
                self.refresh_failed = True
            self.refreshing.discard(key)
            if not self.refreshing:
                QTimer.singleShot(0, self, self.finish_refresh)
        self.refresh_icon.set_busy(bool(self.refreshing))
        self.page_spinner.set_busy(bool(self.refreshing))

    def refresh(self):
        if self.p and self.tree.currentItem():
            # F5 bypasses both the listing and the persistent cards of this page.
            for rel in self.dirs:
                folder_cards.discard(APP_DIR, self.p, self.source, bool(self.source) or self.mode == 'local', rel)
            self.last_result = ''
            self.load(self.folder, force=True, display=True)
            if self.source:
                self.read_source()
        elif not self.p:
            self.connect()

    def prefetch(self, folder):
        if self.p and not self.busy_write and len(self.loading) < 2:
            self.load(folder)

    def warm_children(self):
        if (self.warming or self.busy_write or not self.isVisible() or self.source or self.mode != 'depot'
                or not self.ready or self.loading or self.jobs.pool.activeThreadCount() >= 2):
            return
        item = self.tree.currentItem()
        if not item or not item.isExpanded():
            return
        p, epoch, started = self.p, self.epoch, time.monotonic()
        folders = []
        for i in range(item.childCount()):
            child = item.child(i)
            rect = self.tree.visualItemRect(child)
            if rect.top() >= self.tree.viewport().height():
                break
            rel = child.data(0, ROLE)
            cached = self.pages.get(('depot', rel))
            if rect.bottom() >= 0 and (not cached or started - cached[0] >= 45):
                folders.append(rel)
                if len(folders) == 6:
                    break
        if not folders:
            return
        self.warming = True
        def done(ok, listings):
            self.warming = False
            if not ok or self.epoch != epoch:
                return
            for rel, result in listings.items():
                key = ('depot', rel)
                # A click never waits for this batch, and its own result always wins.
                if key not in self.loading and self.pages.get(key, (0,))[0] < started:
                    self.pages[key] = (started, result)
                    self.save_listing(rel, result)
        self.jobs.start(lambda: p.read_depot_dirs(folders), done, priority=-1)

    def save_listing(self, folder, result):
        def save():
            if self.pages.get(('depot', folder), (None, None))[1] is result:
                write_snapshot(self.snapshot_path(folder), self.p, folder, result)
        QTimer.singleShot(30, self, save)

    def snapshot_path(self, folder):
        cache_key = hashlib.sha256(repr((self.p.cfg, folder)).encode()).hexdigest()
        return APP_DIR / 'folders' / (cache_key + '.json')

    def load(self, folder, force=False, display=False, mode=None):
        p, epoch = self.p, self.epoch
        mode = mode or self.mode
        key = (mode, folder)
        show = display and not self.source and self.mode == mode and self.folder == folder
        cache = self.snapshot_path(folder)
        if not force and key in self.pages:
            when, result = self.pages[key]
            fresh = time.monotonic() - when < (4 if mode == 'local' else 45)
            self.update_trees(mode, folder, result[0])
            if show:
                self.display(result, cached=not fresh)
                if fresh and mode == 'depot' and result[0]:
                    self.warm_timer.start()
            if fresh:
                return
        elif show and not force and mode == 'depot':
            old = read_snapshot(cache, p, folder)
            if old is None and not folder:
                old = read_snapshot(APP_DIR / 'root.json', p, folder)
            if old is not None:
                self.update_trees(mode, folder, old[0])
                self.display(old, cached=True)
        if show or force:
            self.mark_refresh(key, True)
        if key in self.loading:
            return
        self.loading.add(key)
        if show and not self.entries:
            self.status('正在更新目录…')
        def done(ok, result):
            if epoch != self.epoch:
                return
            self.loading.discard(key)
            self.mark_refresh(key, False, ok)
            visible = not self.source and self.mode == mode and self.folder == folder
            if not ok:
                if visible:
                    self.enabled(False)
                    self.gallery.clear()
                    self.summary.setText('读取失败')
                    self.empty('目录读取失败', str(result), True)
                    self.status('读取失败：' + str(result))
                elif self.source and self.mode == mode and self.folder == folder:
                    self.status('目标读取失败：' + str(result))
                return
            self.pages[key] = (time.monotonic(), result)
            self.update_trees(mode, folder, result[0])
            if visible:
                if mode == 'depot' and not force and self.ready and result == (self.dirs, self.entries):
                    self.status(self.last_result or '已更新')
                else:
                    self.display(result)
            if mode == 'depot':
                self.save_listing(folder, result)
                if visible and result[0]:
                    self.warm_timer.start()
            elif result[1]:
                self.local_metadata(folder, result, force)
        reader = self.disk if mode == 'local' else self.jobs
        reader.start(lambda: p.read_dir(folder, mode), done, priority=2 if show else int(force))

    def local_metadata(self, folder, listing, force):
        p, epoch = self.p, self.epoch
        key = ('local', folder)
        dirs, files = listing
        def done(ok, states):
            if epoch != self.epoch or not ok or self.pages.get(key, (None, None))[1] is not listing:
                return
            updated = [replace(states[e.rel], local=e.local) if e.rel in states else replace(e, disk_only=False) for e in files]
            self.pages[key] = (self.pages[key][0], (dirs, updated))
            if not self.source and self.mode == 'local' and self.folder == folder:
                self.entries = updated
                by_name = {e.rel: e for e in updated}
                for i in range(self.gallery.count()):
                    item = self.gallery.item(i)
                    if not item.data(ROLE).is_folder:
                        item.setData(ROLE, by_name[item.data(ROLE).rel])
                self.selection()
        remote = self.pages.get(('depot', folder))
        if not force and remote and time.monotonic() - remote[0] < 45:
            done(True, {e.rel: e for e in remote[1][1]})
        else:
            token = object()
            if force or (not self.source and self.mode == 'local' and folder == self.folder):
                self.mark_refresh(token, True)
            def finish(ok, states):
                self.mark_refresh(token, False, ok)
                done(ok, states)
            self.jobs.start(lambda: p.stat_files([p.spec(e.rel) for e in files]), finish)

    def update_trees(self, mode, folder, dirs):
        for tree in self.trees.values():
            if tree.local != (mode == 'local'):
                continue
            item = self.find_node(tree, folder)
            if item is None:
                continue
            selected = tree.currentItem()
            selected_rel = selected.data(0, ROLE) if selected else ''
            old = {item.child(i).data(0, ROLE) for i in range(item.childCount())}
            if old != set(dirs):
                for i in range(item.childCount()-1, -1, -1):
                    rel = item.child(i).data(0, ROLE)
                    if rel not in dirs and not (selected_rel + '/').startswith(rel + '/'):
                        item.takeChild(i)
                for i, rel in enumerate(dirs):
                    if rel not in old:
                        child = self.node(rel, None)
                        child.setToolTip(0, str(self.p.root / rel) if tree.local else self.cfg.depot + '/' + rel)
                        item.insertChild(i, child)
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)


    def display(self, result, cached=False):
        self.page += 1
        self.thumbs.pool.clear()
        self.pending, self.problems = set(), {}
        self.gallery.pictures.clear()
        self.gallery.authors.clear()
        self.author_queue.clear()
        self.gallery.folder_counts.clear()
        self.folder_queue = []
        self.dirs, self.entries = result
        prefix = '本地来源　·　' if self.source else ''
        self.summary.setText(prefix + f'{len(self.dirs)} 个文件夹　·　{len(self.entries)} 个文件　·　{human(sum(e.bytes for e in self.entries))}')
        previous = {e.name for e in self.selected()}
        scroll = self.gallery.verticalScrollBar().value()
        # Even from a snapshot, every operation re-queries its exact targets before confirmation.
        self.enabled(True)
        self.filter_files()
        if previous:
            for i in range(self.gallery.count()):
                item = self.gallery.item(i)
                if item.data(ROLE).name in previous:
                    if not self.gallery.currentItem():
                        self.gallery.setCurrentItem(item)
                    item.setSelected(True)
        self.gallery.verticalScrollBar().setValue(scroll)
        self.status('上次浏览快照 · 正在核对版本…' if cached else self.last_result or '已更新')
        if self.source and not self.last_result:
            self.show_target()

    def filter_files(self):
        query = self.search.text().strip().casefold()
        entries = [e for e in self.entries if query in e.name.casefold()]
        if self.order != '名称':
            entries.sort(key=lambda e: e.bytes if self.order == '大小' else e.date or (e.local[1] if e.local else 0)/1e9, reverse=True)
        entries = [Entry(rel, is_folder=True) for rel in self.dirs if query in rel.rsplit('/', 1)[-1].casefold()] + entries
        self.gallery.populate(entries, defer_previews=self.mode == 'depot' and not self.source)
        self.blank.hide()
        if not entries:
            if query:
                self.empty('当前目录没有匹配的文件', '试试其他名称或扩展名。')
            elif self.source:
                self.empty('本地目录是空的', '点击「更换目录」或粘贴其他本地文件夹路径。')
            elif self.mode == 'local':
                self.empty('本地暂无文件', '拖入文件只复制到本地，或切换到 Depot 同步这个目录。')
            else:
                self.empty('目录是空的', '拖入文件或文件夹，或点击右上角上传文件。')
        self.selection()
        if query:
            self.status(f'找到 {len(entries)} 项')

    def queue_author(self, entry):
        if not self.p or (self.source and not self.source.is_relative_to(self.p.root)):
            self.gallery.authors[entry.rel] = '—'
            return
        self.gallery.authors[entry.rel] = '…'
        self.author_queue[entry.rel] = entry.rev
        if len(self.author_queue) == 1:
            page = self.page
            QTimer.singleShot(35, lambda: self.read_authors(page))

    def read_authors(self, page):
        if page != self.page or not self.author_queue:
            return
        p = self.p
        pending, self.author_queue = self.author_queue, {}
        keys = {rel: (self.source / rel).relative_to(p.root).as_posix() if self.source else rel for rel in pending}
        def finish(ok, rows):
            if page != self.page:
                return
            for rel, key in keys.items():
                row = rows.get(key, {}) if ok else {}
                author = '—' if row.get('action0') in ('delete', 'move/delete', 'purge') else row.get('user0', '—')
                self.gallery.authors[rel] = author if ok else '查询失败'
            self.gallery.viewport().update()
        self.jobs.start(lambda: p.revisions({keys[rel]: rev for rel, rev in pending.items()}), finish)

    def chat_uploader(self, user):
        owner = QApplication.activeModalWidget() or self
        try:
            contact = busy(owner, f'正在匹配 {user} 的 POPO 账号…', lambda _: popo.uploader_contact(user))
            popo.open_chat(contact)
            QTimer.singleShot(350, self, popo.foreground_chat)
            self.status(f'已请求打开 POPO 单聊　{contact.name} · {contact.id}')
        except Exception as exc:
            error(owner, f'P4 上传人：{user}\n{exc}', '未打开 POPO 单聊')

    def queue_thumb(self, entry):
        if entry.rel in self.pending or not self.p:
            return
        self.pending.add(entry.rel)
        p, page = self.p, self.page
        if entry.is_folder:
            self.folder_queue.append(entry.rel)
            if len(self.folder_queue) == 1:
                QTimer.singleShot(25, lambda: self.read_folders(page))
            return
        def finish(ok, result):
            if page != self.page:
                return
            self.pending.discard(entry.rel)
            if self.gallery.pictures.get(entry.rel):
                return
            image = QPixmap()
            if not ok or not result or not image.loadFromData(result):
                self.problems[entry.rel] = str(result) if not ok else '未能读取预览。'
                image = None
            self.gallery.pictures[entry.rel] = image
            if image is None:
                for i in range(self.gallery.count()):
                    item = self.gallery.item(i)
                    if item.data(ROLE).rel == entry.rel:
                        item.setToolTip(item.toolTip() + '\n' + self.problems[entry.rel])
                        break
            self.gallery.viewport().update()
        if self.source:
            path = self.file_path(entry.rel)
            self.thumbs.start(lambda: local_preview(path, 640), finish)
        else:
            self.thumbs.start(lambda: preview(p, entry), finish)

    def read_folders(self, page):
        if page != self.page:
            return
        folders, self.folder_queue = self.folder_queue, []
        source, p, epoch = self.source, self.p, self.epoch
        local = bool(source) or self.mode == 'local'
        paths = {r: folder_cards.cache_path(APP_DIR, p, source, local, r) for r in folders}

        def cancelled():
            return self.page != page or self.epoch != epoch

        def show(rel, count, data):
            self.pending.discard(rel)
            self.gallery.folder_counts[rel] = count
            image = QPixmap()
            self.gallery.pictures[rel] = image if data and image.loadFromData(data) else None
            self.gallery.viewport().update()

        def covered(rel, count, ok, data):
            if cancelled():
                return
            if ok and count is not None:
                show(rel, count, data)
                folder_cards.save_card(paths[rel], count, data)

        def scanned(ok, cards):
            if cancelled():
                return
            for rel in missing:
                count, candidates = cards[rel] if ok else (None, [])
                show(rel, count, None)
                if candidates:
                    self.thumbs.start(lambda es=candidates: folder_cards.cover(p, es, local, cancelled),
                                      lambda ok, data, r=rel, n=count: covered(r, n, ok, data))
                elif count is not None:
                    folder_cards.save_card(paths[rel], count, None)

        missing = []
        def cached(ok, cards):
            if cancelled():
                return
            for rel in folders:
                if ok and cards[rel] is not None:
                    show(rel, *cards[rel])
                else:
                    missing.append(rel)
            if missing:
                self.thumbs.start(lambda: folder_cards.scan(p, missing, source, local, cancelled), scanned)
        self.thumbs.start(lambda: {r: folder_cards.read_card(path, local) for r, path in paths.items()}, cached)

    def view(self, grid):
        self.grid_button.setChecked(grid)
        self.list_button.setChecked(not grid)
        for control in (self.smaller, self.zoom, self.larger):
            control.setVisible(grid)
        self.gallery.set_mode(grid)

    def sort_menu(self):
        menu = QMenu(self)
        for name, title in [('名称', '按名称排序'), ('大小', '大文件优先'), ('时间', '最新修改优先')]:
            def choose(n=name):
                self.order = n
                self.sort.setToolTip('排序 · ' + n)
                self.sort.setAccessibleName(self.sort.toolTip())
                self.filter_files()
            action = menu.addAction(title)
            action.triggered.connect(lambda checked=False, fn=choose: fn())
            action.setCheckable(True)
            action.setChecked(name == self.order)
        self.popup(menu, self.sort)

    def selected(self):
        return [item.data(ROLE) for item in self.gallery.selectedItems()]

    def selection(self):
        items = self.selected()
        controlled = not self.source and bool(items) and all(e.rev for e in items)
        self.sync.setText(' 同步到本地' if items else ' 同步目录')
        self.sync.setEnabled(self.ready and not self.source and (not items or controlled))
        writable = not any(e.locked for e in items)
        self.rename.setEnabled(self.ready and controlled and writable)
        self.swap.setEnabled(self.ready and controlled and writable and len(items) == 1)
        self.trash.setEnabled(self.ready and writable and not self.source and bool(items) and not any(e.is_folder for e in items))
        self.send_selected.setEnabled(bool(self.source and self.ready and items))
        if items:
            size = '' if any(e.is_folder for e in items) else '　·　' + human(sum(e.bytes for e in items))
            self.tip.setText(f'已选 {len(items)} 项{size}')
        elif self.source:
            self.tip.setText('拖到本地只复制' if self.mode == 'local' else '拖到 Depot 确认后上传')
        else:
            self.tip.setText('拖入文件，确认后上传' if self.mode == 'depot' else '拖入只复制 · 拖到 Depot 标签可上传')

    def item_path(self, rel):
        return self.cfg.depot + '/' + rel if not self.source and self.mode == 'depot' else str(self.file_path(rel))

    def copy(self, rel=None):
        QApplication.clipboard().setText(self.directory_path() if rel is None else self.item_path(rel))
        self.status('已复制当前路径')

    def copy_selection(self):
        selected = self.selected()
        if selected:
            QApplication.clipboard().setText('\n'.join(self.item_path(e.rel) for e in selected))
            self.status('已复制所选路径')

    def open_item(self, item):
        entry = item.data(ROLE)
        suffix = Path(entry.name).suffix.lower()
        if not self.source and self.mode == 'depot' and entry.rev and (suffix in PREVIEWABLE or not entry.local or entry.have != entry.rev):
            return self.review([Request('sync', entry.rel)], open_after=entry.rel)
        if (self.source or self.mode == 'local') and entry.local and suffix in PREVIEWABLE:
            try:
                os.startfile(str(self.file_path(entry.rel)), 'open', show_cmd=3)
                return
            except UserError as exc:
                return error(self, exc)
            except OSError as exc:
                self.status('Windows 看图程序无法打开，改用内置预览：' + str(exc))
                return self.detail(item, fullscreen=suffix in PHOTOSHOP)
        self.detail(item)

    def open_download(self, rel):
        if Path(rel).suffix.lower() not in PREVIEWABLE:
            return
        try:
            path = self.p.path(rel)
            if not path.is_file():
                raise UserError('同步后没有找到本地图片。')
            os.startfile(str(path), 'open', show_cmd=3)
        except (OSError, UserError) as exc:
            error(self, exc, '无法打开本地图片')

    def detail(self, item, fullscreen=False):
        if not item or not isValid(item):
            return
        e = item.data(ROLE)
        if e.is_folder:
            return self.navigate(str(self.file_path(e.rel))) if self.source else self.goto(e.rel)
        image = self.gallery.pictures.get(e.rel)
        reason = self.problems.get(e.rel, '')
        if e.rel in self.pending:
            reason = '缩略图仍在读取中，请稍后再试。'
        dlg = FullPreview(self, e, image) if fullscreen else Preview(self, e, image, reason)
        if e.local and Path(e.name).suffix.lower() in PHOTOSHOP:
            path, page = self.file_path(e.rel), self.page
            screen = self.screen()
            edge = max(4096, round(screen.size().width() * screen.devicePixelRatio())) if fullscreen else 1800
            def loaded(ok, data):
                if not isValid(dlg) or not dlg.isVisible():
                    return
                if not ok:
                    return dlg.failed(str(data))
                rgb, (width, height), native = data
                large = QPixmap.fromImage(QImage(rgb, width, height, width * 3, QImage.Format_RGB888))
                dlg.set_image(large, native)
                if page == self.page:
                    self.gallery.pictures[e.rel] = large.scaled(640, 640, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    self.gallery.viewport().update()
            self.large.pool.clear()
            self.large.start(lambda: detail_pixels(path, e.local, edge), loaded)
        accepted = dlg.exec()
        dlg.deleteLater()
        if accepted and not fullscreen:
            if e.local:
                self.open_folder(None if self.source else self.folder)
            else:
                self.review([Request('sync', e.rel)])

    def open_tree_folder(self):
        node = self.tree.currentItem()
        if node and self.p:
            self.open_folder(node.data(0, ROLE))

    def open_folder(self, folder):
        try:
            path = self.source if self.source and folder is None else self.p.path(folder)
            if not path.is_dir():
                raise UserError('还没有本地目录，请先同步文件。')
            os.startfile(str(path))
        except Exception as exc:
            error(self, exc)

    def popup(self, menu, anchor):
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height()+3)))

    def folder_menu(self, pos):
        node = self.tree.itemAt(pos)
        if not node or not self.p:
            return
        rel = node.data(0, ROLE)
        menu = QMenu(self)
        if rel:
            menu.addAction('只浏览此目录树', lambda: self.settings(rel))
        local = self.mode == 'local'
        menu.addAction('新建本地文件夹…' if local else '新建 Depot 文件夹…', lambda: self.create_folder(rel))
        if rel:
            menu.addAction('重命名…', lambda: self.rename_folder(rel))
            menu.addSeparator()
            menu.addAction('复制文件夹', lambda: self.remember_folder(rel, False))
            menu.addAction('剪切文件夹', lambda: self.remember_folder(rel, True))
        paste = menu.addAction('粘贴文件夹', lambda: self.paste_folder(rel))
        paste.setEnabled(self.folder_clipboard is not None)
        menu.addSeparator()
        path = str(self.p.root / rel) if local else self.cfg.depot + ('/' + rel if rel else '')
        menu.addAction('复制本地路径' if local else '复制 Depot 路径', lambda: QApplication.clipboard().setText(path))
        self.menu_action(menu, '打开本地目录', lambda: self.open_folder(rel), 'folder')
        menu.addSeparator()
        menu.addAction('同步此目录及子目录…', lambda: self.review(folder=rel))
        if rel:
            menu.addSeparator()
            menu.addAction('删除本地文件夹…' if local else '删除远端文件夹…',
                           lambda: self.folder_action(rel, 'local' if local else 'remote'))
        menu.exec(self.tree.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def remember_folder(self, rel, cut):
        self.folder_clipboard = (rel, self.mode, cut)
        verb = '剪切' if cut else '复制'
        self.status(f'已选择{verb}「{rel}」 · 请右键目标目录粘贴，确认前不会更改文件')

    def paste_folder(self, parent):
        if self.folder_clipboard:
            folder, mode, cut = self.folder_clipboard
            dest = join(parent, folder.rsplit('/', 1)[-1])
            self.transfer_folder(folder, dest, mode, '移动' if cut else '复制')

    def rename_folder(self, folder):
        dialog = FolderRename(self, folder)
        if dialog.exec():
            self.transfer_folder(folder, dialog.dest, self.mode, '重命名', dialog.keep.isChecked(),
                                 linked=dialog.linked.isChecked())

    def transfer_folder(self, folder, dest, mode, verb, keep=True, *, linked=True):
        if not self.p or self.busy_write:
            return
        if self.transfers or self.checking:
            return error(self, '请等传输完成后再操作文件夹。')
        p, target, move = self.p, self.mode, verb != '复制'
        self.busy_write = True
        try:
            op = busy(self, '正在核对所有子目录和文件…', lambda _: prepare_transfer(
                p, folder, dest, mode, target, move, linked=linked))
            disk_count = len(op.local) + sum(bool(e.local) for e in op.remote)
            if not keep and (op.steps or disk_count):
                return error(self, '文件夹内有文件。请勾选「保留文件夹内的文件」后再重命名。')
            def path(rel, side):
                return str(p.path(rel)) if side == 'local' else p.cfg.depot + '/' + rel
            if move and op.steps and linked:
                scope = (f'同步更改 Depot 和本地，提交 {len(op.remote)} 个文件，按需下载。\n'
                         f'另有 {len(op.local)} 个未上传文件只在本地移动。')
                if op.empty_target:
                    scope += '\n本地目标仅有匹配的空目录，将直接使用，不覆盖文件。'
            elif move and op.steps:
                scope = f'只更改 Depot，提交 {len(op.steps)} 个文件。本地原件保留在旧路径，不同步新目录。'
            elif move:
                scope = f'仅更改本地目录，保留 {disk_count} 个文件，不提交到 Depot。'
            else:
                source = 'Depot 已提交版本' if mode == 'depot' else '本地内容'
                action = '提交到 Depot 并写入工作区，不提交空目录' if target == 'depot' else '只写入本地，不提交'
                scope = f'复制 {source}，共 {len(op.remote or op.local)} 个文件，保留原件。\n{action}。'
            prompt = f'从：{path(folder, mode)}\n到：{path(dest, target)}\n\n{scope}'
            if move and linked and op.steps:
                other = 'local' if mode == 'depot' else 'depot'
                prompt += f'\n\n另一端的新路径：{path(dest, other)}'
            if QMessageBox.question(self, f'确认{verb}文件夹', prompt, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                return
            description = f'{verb}文件夹：{folder} → {dest}'
            change, warning = busy(self, f'正在{verb}文件夹…', lambda progress: execute_transfer(p, op, description, progress))
        except Exception as exc:
            error(self, exc, '文件夹操作未完成')
            self.refresh()
            return
        finally:
            self.busy_write = False
        if move:
            if change:
                self.follow_history(op.steps)
            self.follow_folder(folder, dest, mode if not linked else None)
        message = f'已{verb} · {dest}' + (f' · CL {change}' if change else '')
        self.after_write(message, [folder if move else folder.rpartition('/')[0], dest])
        if warning:
            error(self, warning, '请核对本地目录')

    def follow_folder(self, folder, dest, only=None):
        def inside(rel):
            return (rel + '/').casefold().startswith((folder + '/').casefold())
        self.split_names = {side: dest if side == only else folder for side in ('local', 'depot')} if only else {}
        if self.folder_clipboard and inside(self.folder_clipboard[0]):
            self.folder_clipboard = None
        browsing = self.browse_mode if self.source else self.mode
        if inside(self.shared) and (not only or only == browsing):
            self.shared = dest + self.shared[len(folder):]
        if only != 'depot' and self.source and self.source.is_relative_to(self.p.root / folder):
            self.source = self.p.root / dest / self.source.relative_to(self.p.root / folder)
        for (_, side), tree in self.trees.items():
            if only and side != only:
                continue
            selected = tree.currentItem()
            if selected and inside(rel := selected.data(0, ROLE)):
                tree.setCurrentItem(self.find_node(tree, dest + rel[len(folder):], True))

    def can_copy(self, items, image=False):
        if not items or (image and (len(items) != 1 or items[0].is_folder or
                                    Path(items[0].name).suffix.lower() not in file_clipboard.IMAGE_TYPES)):
            return False
        if not self.source and self.mode == 'depot':
            return all(e.rev and not e.is_folder for e in items)
        return all(e.local or e.is_folder for e in items)

    def copy_files(self, image=False):
        items = self.selected()
        if not self.ready or not self.p or self.busy_write or not self.can_copy(items, image):
            return self.status('请选择一张 JPG、GIF、PSD 或 PSB 图片。' if image else '请先选择可复制的文件。')
        # A previous export may still be the source of a background upload.
        if not image and self.clip_export and (self.checking or self.conflicting({Path(self.clip_export.name)})):
            return self.status('剪贴板中的文件还在核对或传输，请完成后再复制文件。')
        depot = not self.source and self.mode == 'depot'
        temp = None
        try:
            paths = [self.file_path(e.rel) for e in items]
            if self.conflicting(set(paths)):
                raise UserError('所选文件正在传输，请完成后再复制。')
            if depot:
                temp = cache_store.temporary('clipboard')
                paths = busy(self, '正在读取已提交版本…', lambda progress:
                             file_clipboard.export_files(self.p, items, Path(temp.name), progress))
            elif not all(p.is_dir() if e.is_folder else stamp(p) for p, e in zip(paths, items)):
                raise UserError('文件或文件夹已不存在，请刷新后再复制。')
            if image:
                jpeg, pixels = busy(self, '正在生成原尺寸 JPG…', lambda _: file_clipboard.image_pixels(paths[0]))
                data = file_clipboard.image_data(jpeg, pixels)
                message = f'已复制原尺寸图片 · {pixels.width()} × {pixels.height()} px'
            else:
                data = file_clipboard.file_data(paths)
                message = f'已复制 {len(paths)} 项' + (' · 请在退出轻传前粘贴' if depot else '')
            QApplication.clipboard().setMimeData(data)
            if not image:
                # Explorer resolves the file URLs only when the user pastes.
                old, self.clip_export, temp = self.clip_export, temp, None
                if old:
                    old.cleanup()
            self.status(message)
        except Exception as exc:
            error(self, exc, '复制未完成')
        finally:
            if temp:
                temp.cleanup()

    def paste_files(self):
        if not self.ready or self.busy_write or not self.p or self.source:
            return self.status('请在未固定的本地或 Depot 目录中粘贴文件。')
        paths = file_clipboard.pasted_files()
        if not paths:
            return self.status('请先在资源管理器复制文件或文件夹。')
        self.drop_files(paths, self.folder, self.mode)

    def menu_action(self, menu, title, callback, key):
        action = menu.addAction(title, callback)
        action.setShortcut(self.shortcuts[key][2].key())
        action.setShortcutContext(Qt.WidgetShortcut)
        return action

    def paste_action(self, menu):
        title = '粘贴到本地' if self.mode == 'local' else '粘贴并上传到 Depot…'
        action = self.menu_action(menu, title, self.paste_files, 'paste')
        action.setEnabled(not self.busy_write and bool(file_clipboard.pasted_files()))

    def file_commands(self, items):
        # Keep shortcut eligibility identical to the context menu, including pinned sources.
        if not items:
            return {}
        commands = {}
        single = len(items) == 1
        local = self.mode == 'local'
        on_disk = all(e.local or (e.is_folder and (self.source or local)) for e in items)
        if on_disk and not any(e.locked for e in items):
            commands['uploadSelected'] = self.upload_local
        if not self.source and single and items[0].is_folder:
            commands['sync'] = lambda: self.review(folder=items[0].rel)
        elif self.sync.isEnabled():
            commands['sync'] = self.sync.click
        if self.swap.isEnabled():
            commands['replace'] = self.swap.click
        if not any(e.is_folder for e in items):
            if single and not self.source and not local and items[0].rev:
                commands['history'] = lambda: self.file_history(items[0].rel)
            commands['check'] = lambda: self.check_files(items)
            if single and items[0].local:
                commands['popo'] = lambda: self.notify_file(self.file_path(items[0].rel))
            commands['helper'] = lambda: self.helper_files(items)
            commands['issue'] = lambda: self.rename_files(associate=True)
        return commands

    def run_file_command(self, key):
        if not self.ready or not self.p or self.busy_write:
            return
        items = self.selected()
        command = self.file_commands(items).get(key)
        if not command:
            if key == 'popo':
                return self.status('发送到 POPO 需单选已提交且已同步到本地的文件。')
            if key == 'history':
                return self.status('请在 Depot 中单选已提交的文件查看版本历史。')
            return self.status('当前选择不支持「' + self.shortcuts[key][0] + '」' if items else '请先选择文件或文件夹。')
        try:
            command()
        except UserError as exc:
            error(self, exc)

    def file_menu(self, pos):
        if not self.ready:
            return
        item = self.gallery.itemAt(pos)
        point = self.gallery.viewport().mapToGlobal(pos)
        if not item:
            if not self.source:
                self.upload_menu(point)
            return
        if not item.isSelected():
            self.gallery.clearSelection()
            self.gallery.setCurrentItem(item)
            item.setSelected(True)
        menu = QMenu(self)
        items = self.selected()
        single = len(items) == 1
        files = not any(e.is_folder for e in items)
        local = self.mode == 'local'
        writable = not any(e.locked for e in items)
        commands = self.file_commands(items)
        def add(key, title=None):
            if key in commands:
                self.menu_action(menu, title or self.shortcuts[key][0] + '…', commands[key], key)
        if single:
            self.menu_action(menu, '查看预览' if files else '打开文件夹', lambda: self.detail(item), 'preview')
        self.menu_action(menu, '打开本地目录', lambda: self.open_folder(None if self.source else self.folder), 'folder')
        menu.addSeparator()
        if self.can_copy(items):
            self.menu_action(menu, '复制文件', lambda: self.copy_files(), 'copy')
        if self.can_copy(items, True):
            self.menu_action(menu, '复制文件为图片', lambda: self.copy_files(True), 'image')
        self.menu_action(menu, '复制路径', self.copy_selection, 'path')
        if not self.source:
            self.paste_action(menu)
        menu.addSeparator()
        if self.source and local:
            menu.addAction(self.send_selected.text().strip() + '…', self.transfer_selected)
        add('uploadSelected', '上传所选…' if self.source and not local else '上传到 Depot…')
        add('sync', '同步此目录及子目录…' if not files else None)
        add('replace')
        if self.rename.isEnabled():
            self.menu_action(menu, '批量改名…', self.rename.click, 'rename')
        if files:
            menu.addSeparator()
            add('history')
            add('check')
            menu.addSeparator()
            add('popo')
            add('helper')
            add('issue')
        if not self.source and writable and files:
            menu.addSeparator()
            self.delete_items(menu)
        elif not self.source and single and not files:
            menu.addSeparator()
            menu.addAction('删除本地文件夹…' if local else '删除远端文件夹…',
                           lambda: self.folder_action(items[0].rel, 'local' if local else 'remote'))
        menu.exec(point)
        menu.deleteLater()

    def helper_files(self, entries):
        if not self.p or self.busy_write:
            return
        depot = not self.source and self.mode == 'depot'
        try:
            paths = [self.file_path(e.rel) for e in entries]
            if self.conflicting(set(paths)):
                raise UserError('所选文件正在传输，请稍后再试。')
        except UserError as exc:
            return error(self, exc)
        if depot:
            send_helper(self, entries, self.p)
        else:
            send_helper(self, paths)

    def depot_rels(self, entries):
        if not self.source:
            return [e.rel for e in entries]
        if self.source.is_relative_to(self.p.root):
            return [self.file_path(e.rel).relative_to(self.p.root).as_posix() for e in entries]
        return [self.history.source_target(self.p.cfg, self.file_path(e.rel), e.local) for e in entries]

    def file_history(self, rel, change=None):
        p = self.p
        def fetch(_):
            versions = p.file_history(rel)
            entry = p.stat_files([p.spec(rel)]).get(rel, Entry(rel))
            return entry, versions
        try:
            entry, versions = busy(self, '读取 Depot 文件历史…', fetch)
            dialog = FileHistory(self, entry, versions, change)
            if dialog.exec() and dialog.revision:
                self.review([Request('sync', rel, revision=dialog.revision)])
            dialog.deleteLater()
        except Exception as exc:
            error(self, exc, '版本历史')

    def check_files(self, entries):
        try:
            rels = list(dict.fromkeys(self.depot_rels(entries)))
        except UserError as exc:
            return error(self, exc, '查证')
        dialog = Checkout(self, rels)
        dialog.exec()
        dialog.deleteLater()

    def delete_items(self, menu):
        items = self.selected()
        menu.addAction('仅移除本地文件…', lambda: self.remove('local')).setEnabled(all(e.local for e in items))
        menu.addAction('仅删除远端文件…', lambda: self.remove('remote')).setEnabled(all(e.rev for e in items))

    def delete_menu(self):
        menu = QMenu(self)
        self.delete_items(menu)
        self.popup(menu, self.trash)

    def remove(self, kind):
        self.review([Request(kind, e.rel) for e in self.selected()])

    def choose_files(self):
        if self.source or not self.ready:
            return
        paths = QFileDialog.getOpenFileNames(self, '选择上传到当前目录的文件')[0]
        if paths:
            self.upload_sources(list(map(Path, paths)))

    def choose_directory(self):
        path = QFileDialog.getExistingDirectory(self, '上传整个文件夹并保留子目录')
        if path:
            self.upload_sources([Path(path)])

    def transfer_selected(self):
        if self.source and self.ready:
            self.drop_files([self.file_path(e.rel) for e in self.selected()], self.folder, self.mode)

    def upload_local(self):
        self.upload_sources([self.file_path(e.rel) for e in self.selected()], self.upload_target())

    def upload_menu(self, point=None):
        if not self.ready or self.source:
            return
        menu = QMenu(self)
        self.paste_action(menu)
        self.menu_action(menu, '新建文件夹…', lambda: self.create_folder(), 'new')
        menu.addSeparator()
        self.menu_action(menu, '选择文件上传…', self.choose_files, 'upload')
        menu.addAction('上传整个文件夹…', self.choose_directory)
        selected = self.selected()
        action = self.menu_action(menu, '上传选中的本地文件…', self.upload_local, 'uploadSelected')
        action.setEnabled('uploadSelected' in self.file_commands(selected))
        menu.addSeparator()
        menu.addAction('选择本地目录并固定…', self.choose_source)
        if point is not None:
            menu.exec(point)
        else:
            self.popup(menu, self.upload_more)
        menu.deleteLater()

    def upload_sources(self, files, folder=None):
        if not files:
            return
        if not self.p or self.busy_write:
            self.status('请在工作区连接成功后再拖入文件。')
            return
        target = self.folder if folder is None else folder
        try:
            requests = busy(self, '正在整理文件清单…', lambda _: collect_uploads(target, files)) if any(f.is_dir() for f in files) else collect_uploads(target, files)
        except Exception as exc:
            return error(self, exc)
        if not requests:
            return error(self, '选中的文件夹里没有可上传的文件。')
        self.review(requests, upload_root=target)

    def move_depot_files(self, entries, folder):
        if not self.ready or not self.p or self.source or self.mode != 'depot' or not entries:
            return
        if any(e.is_folder or not e.rev for e in entries):
            return error(self, '只能移动已提交的 Depot 文件。')
        if any(e.locked for e in entries):
            return error(self, '已锁定的文件只能下载或预览，不能移动。')
        if any(e.rel.rpartition('/')[0] == folder for e in entries):
            return self.status('文件已在目标目录，无需移动。')
        self.review([Request('move', e.rel, dest=join(folder, e.name)) for e in entries])

    def drop_files(self, files, folder=None, mode=None):
        if not files or not self.p or self.busy_write:
            return
        target = self.folder if folder is None else folder
        mode = mode or self.mode
        if mode != 'local':
            return self.upload_sources(files, target)
        if self.conflicting({self.p.root / target / f.name for f in files} | set(files)):
            return error(self, '拖入的文件或目标正在传输，请稍后再试。')
        try:
            if any(f.is_dir() for f in files):
                if QMessageBox.question(self, '复制到本地', f'保留原件并复制到此目录？不会上传。\n{self.p.path(target)}',
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            count = busy(self, '正在复制到本地…', lambda progress: copy_local(self.p, target, files, progress))
            self.after_write(f'已复制 {count} 个文件到本地 · 未提交 P4', [target])
        except Exception as exc:
            error(self, exc, '本地复制未完成')
            self.refresh()

    def create_folder(self, folder=None):
        if not self.p:
            return
        folder = self.folder if folder is None else folder
        local = self.mode == 'local'
        path = str(self.p.root / folder) if local else self.cfg.depot + ('/' + folder if folder else '')
        dialog = Folder(self, path, local)
        if not dialog.exec():
            return
        name = dialog.name.text().strip()
        try:
            rel = join(folder, name)
            if not local:
                listing = self.pages.get(('depot', folder))
                if listing and rel.casefold() in {d.casefold() for d in listing[1][0]}:
                    raise UserError('这个文件夹已经存在，请直接在左侧选择后上传。')
                self.upload_sources(dialog.files, rel)
            else:
                busy(self, '正在验证目录映射…', lambda _: self.p.mkdir(folder, name))
                self.after_write('已在本地创建文件夹 · 未提交 P4', [folder])
        except Exception as exc:
            error(self, exc)

    def folder_action(self, folder, kind, target=None):
        if not self.p or not folder or self.busy_write:
            return
        if self.transfers or self.checking:
            return error(self, '请等传输完成后再删除或移动文件夹。')
        p = self.p
        try:
            manifest, steps = busy(self, '正在核对所有子目录和文件…', lambda _: folder_requests(p, folder, kind, target))
            description = ''
            if steps:
                dialog = Review(self, steps, folder)
                if not dialog.exec():
                    return
                description = dialog.description
            else:
                if QMessageBox.warning(self, '删除本地空文件夹', f'确认删除此目录及其空子目录（共 {len(manifest[1])} 个）？\n{p.path(folder)}\n不会修改 Depot。',
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            self.busy_write = True
            try:
                change = busy(self, '正在复核文件夹…', lambda progress: execute_folder(
                    p, folder, kind, manifest, steps, description, progress))
            finally:
                self.busy_write = False
        except Exception as exc:
            error(self, exc, '文件夹操作未完成')
            self.refresh()
            return
        if change:
            self.follow_history(steps)
        parent = folder.rpartition('/')[0]
        if (self.folder + '/').startswith(folder + '/'):
            self.goto(parent)
        message = f'已提交 CL {change} · {len(steps)} 个文件' if change else '已移除本地文件夹 · 未删除远端'
        self.after_write(message, [parent, folder] + ([target] if target is not None else []))

    def after_write(self, message, folders):
        self.epoch += 1
        self.pages.clear()
        self.loading.clear()
        self.refreshing.clear()
        self.last_result = message
        self.refresh_failed = False
        self.pending_folders.update(folders)
        changed = self.pending_folders.copy()
        # A change below A/B also changes the count and possibly the cover of A.
        for folder in list(changed):
            while folder:
                folder = folder.rpartition('/')[0]
                changed.add(folder)
        for folder in changed:
            try:
                self.snapshot_path(folder).unlink(missing_ok=True)
                if not folder:
                    (APP_DIR / 'root.json').unlink(missing_ok=True)
            except OSError:
                self.refresh_failed = True
            for local in (False, True):
                folder_cards.discard(APP_DIR, self.p, None, local, folder)
        self.load(self.folder, force=True, display=True)
        if self.source:
            self.read_source()
            self.last_result = message
        # Update both sets of trees, including the inactive tab and pinned targets.
        for mode in ('depot', 'local'):
            for folder in changed:
                if (mode, folder) == (self.mode, self.folder):
                    continue
                if ((mode == 'depot' and len(self.pending_folders) == 1 and folder in self.pending_folders) or
                        any(self.find_node(self.trees[pinned, mode], folder) for pinned in (False, True))):
                    self.load(folder, force=True, mode=mode)
        self.status(message)

    def replace_file(self):
        selected = self.selected()
        if len(selected) != 1:
            return
        entry = selected[0]
        filename = QFileDialog.getOpenFileName(self, '选择替换文件 · 保留原文件名 ' + entry.name)[0]
        if filename:
            self.review([Request('put', entry.rel, Path(filename))])

    def follow_history(self, steps):
        try:
            self.history.follow(self.p.cfg, steps)
        except UserError as exc:
            error(self, exc, 'P4 已提交，本机关联记录未更新')

    def rename_files(self, *, associate=False):
        if not self.p or (not associate and not self.rename.isEnabled()):
            return
        entries = self.selected()
        if not entries or any(e.is_folder for e in entries):
            return
        try:
            if self.source:
                rels = self.depot_rels(entries)
                entries = [Entry(rel, stamp(self.p.path(rel))) for rel in dict.fromkeys(rels)]
            dlg = Rename(self, entries, associate=associate)
        except UserError as exc:
            return error(self, exc, '无法读取本机关联')
        accepted = dlg.exec()
        dlg.deleteLater()
        if not accepted:
            return
        write, requests, destinations = dlg.write, dlg.requests, dlg.destinations
        if self.conflicting({self.p.root / e.rel for e in entries}):
            return error(self, '所选文件正在传输，请稍后再试。')
        if write and write.updates and not IssueReview(self, write, 'move' if requests else '').exec():
            return
        change = None
        if requests:
            change = self.review(requests)
            if not change:
                return
        if not write:
            return
        self.busy_write = True
        prefix = 'P4 已改名，' if change else ''
        def save(progress):
            if associate:
                current = self.p.stat_files([self.p.spec(e.rel) for e in entries])
                if any(e.rel not in current or not current[e.rel].rev for e in entries):
                    raise UserError('仅能关联已提交的文件，请先上传或刷新。')
            return self.save_details(self.p, destinations, write, change=change, progress=progress)
        try:
            failures = busy(self, '正在核对文件和易协作关联…', save)
            if failures:
                return error(self, '\n'.join(failures) + '\n请先核对记录，不要重复提交。', prefix + '部分操作未确认')
            result = '已核对更新' if write.updates else '已保存本机关联'
            self.last_result = prefix + f'易协作 #{write.ticket.number} {result}'
            self.status(self.last_result)
        except Exception as exc:
            error(self, exc, prefix + '易协作关联未完成')
        finally:
            self.busy_write = False

    def save_details(self, p, rels, write, *, progress, change=None, steps=(), description='', notice=None):
        # The P4 commit is final. A local or downstream failure must never retry it.
        failures = []
        try:
            event = self.history.begin(p.cfg, rels, write, steps=steps, change=change, description=description, notice=notice)
        except Exception as exc:
            event = None
            failures.append(f'本机记录：{exc}')
        def mark(confirmed, ticket=None):
            if event:
                try:
                    self.history.result(event, confirmed=confirmed, ticket=ticket)
                except Exception as exc:
                    failures.append(f'本机记录：{exc}')
        if write and write.updates:
            progress(f'正在同步易协作 #{write.ticket.number}…')
            try:
                write.apply(p)
            except Exception as err:
                failures.append(f'易协作 #{write.ticket.number}：{err}')
                mark(False, write.ticket)
            else:
                mark(True, write.ticket)
        if notice:
            progress(f'CL {change} 已提交，正在通知 POPO…')
            try:
                popo.send(notice, [p.path(rel) for rel in rels])
            except Exception as err:
                failures.append('POPO：' + str(err))
                mark(False)
            else:
                mark(True)
        return failures

    def sync_selection(self):
        selected = self.selected()
        if selected:
            self.review([Request('sync', e.rel) for e in selected])
        else:
            self.review(folder=self.folder)

    def notify_file(self, path):
        if not self.p or self.busy_write:
            return
        if self.conflicting({path}):
            return error(self, '此文件正在传输，请完成后再通知。')
        p = self.p
        try:
            published = busy(self, '正在确认已提交的 Depot 文件…', lambda _: p.published_file(path))
            picker = NoticePicker(self, [published[0]], published_path=path)
            if not picker.exec():
                return
            notice = picker.notice
            def perform(progress):
                popo.check_members(notice)
                progress((1, 3, '正在复核本地文件与 Depot 版本…'))
                if (p.published_file(path) != published or
                        p.run('diff', '-se', escaped(str(path)), timeout=600)):
                    raise UserError('文件已变化，请确认版本后重新编辑消息。')
                def sending(value):
                    done, total, stage = value
                    progress((2 + done / total, 3, stage))
                popo.send(notice, [path], progress=sending)
            self.busy_write = True
            busy(self, (0, 3, '正在核对 POPO 接收方…'), perform)
            self.last_notice = popo.Notice(notice.team, notice.users, extra=notice.extra, account=notice.account)
            self.status('已通知 ' + notice.label + '　·　未重新提交 P4')
        except Exception as exc:
            error(self, exc, 'POPO 消息未确认')
        finally:
            self.busy_write = False

    def conflicting(self, paths):
        if not self.transfers:
            return False
        reserved = set().union(*(t.paths for t in self.transfers))
        return (not paths.isdisjoint(reserved) or any(not reserved.isdisjoint(f.parents) for f in paths)
                or any(not paths.isdisjoint(f.parents) for f in reserved))

    def review(self, requests=None, folder=None, *, upload_root=None, open_after=None):
        if not self.p or self.busy_write:
            return
        if self.checking:
            return error(self, '正在核对上一份文件清单，请稍后再试。')
        p = self.p
        if folder is not None or (requests and requests[0].kind in ('put', 'sync')):
            paths = {p.root / r.rel for r in requests or []}
            paths.update(r.source for r in requests or [] if r.source)
            if self.conflicting(paths):
                return error(self, '所选文件或目标正在传输，请勿重复操作。')
            self.checking = True
            self.render_transfers()
            def checked(ok, steps):
                self.checking = False
                self.render_transfers()
                if not ok:
                    return error(self, steps, '检查结果')
                if open_after and not steps:
                    return self.open_download(open_after)
                paths.update(p.root / step.entry.rel for step in steps)
                if self.conflicting(paths):
                    return error(self, '目录内有文件正在传输，请完成后再试。')
                if open_after:
                    return self.start_transfer(steps, paths, '', None, open_after=open_after)
                dialog = Review(self, steps, upload_root=upload_root)
                if dialog.exec():
                    final_paths = {p.root / s.entry.rel for s in dialog.steps}
                    final_paths.update(s.request.source for s in dialog.steps if s.request.source)
                    self.start_transfer(dialog.steps, final_paths, dialog.description, dialog.notice, write=dialog.write)
                dialog.deleteLater()
            self.jobs.start(lambda: sync_folder(p, folder) if folder is not None else plan(p, requests, allow_current=bool(open_after)), checked)
            return
        if self.transfers:
            return error(self, '请等传输结束后再改名或删除文件。')
        try:
            steps = busy(self, '正在检查目标、映射与冲突…', lambda _: plan(p, requests))
        except Exception as exc:
            return error(self, exc, '检查结果')
        review = Review(self, steps)
        if not review.exec():
            review.deleteLater()
            return
        self.busy_write = True
        change = None
        try:
            if review.copy_only:
                busy(self, '正在复制 Depot 版本到本地…', lambda progress: copy_depot_locally(p, steps, progress))
                message = f'已复制 {len(steps)} 个文件到本地 · 未提交 P4'
            else:
                change = busy(self, '正在处理…', lambda progress: execute(p, steps, review.description, progress))
                message = (f'已提交 CL {change}' if change else '操作完成') + f'　·　{len(steps)} 个文件'
        except Exception as exc:
            message = '操作未完成，请检查 P4 连接和工作区。'
            error(self, exc)
        finally:
            self.busy_write = False
        if change:
            self.follow_history(steps)
        affected = [path.rpartition('/')[0] for s in steps for path in (s.request.rel, s.request.dest) if path]
        self.after_write(message, affected)
        review.deleteLater()
        return change

    def start_transfer(self, steps, paths, description, notice, *, open_after=None, write=None):
        p = self.p
        if not self.transfers:
            self.batch_size = self.batch_done = self.batch_errors = 0
        task = Transfer(steps[0].request.kind, paths, sum(s.transfer_size for s in steps))
        self.batch_size += task.size
        self.transfers.add(task)
        self.render_transfers()
        if notice:
            self.last_notice = popo.Notice(notice.team, notice.users, extra=notice.extra, account=notice.account)

        def progress(value):
            self.progress_changed.emit(task, value)

        def perform():
            if notice:
                progress('正在核对 POPO 接收方…')
                popo.check_members(notice)
            change = execute(p, steps, description, progress, transferred=progress)
            failures = []
            if change and task.kind == 'put':
                self.p4_submitted.emit(str(change), steps)
                progress(task.size)
                failures = self.save_details(p, [s.request.rel for s in steps], write, steps=steps,
                                             change=change, description=description, notice=notice, progress=progress)
            return change, failures

        def finish(ok, result):
            self.transfers.remove(task)
            issue = None
            if ok:
                self.batch_done += task.size
                change, failures = result
                message = (f'已提交 CL {change}' if change else '同步完成') + f'　·　{len(steps)} 个文件'
                if write and not any(s.startswith('易协作') for s in failures):
                    if write.updates:
                        message += f'　·　已同步易协作 #{write.ticket.number}'
                    elif not any(s.startswith('本机记录') for s in failures):
                        message += f'　·　已关联易协作 #{write.ticket.number}'
                if notice and not any(s.startswith('POPO') for s in failures):
                    message += '　·　已通知 ' + notice.label
                if failures:
                    message += '　·　部分操作未确认'
                    issue = f'{message}，不要重复上传。\n' + '\n'.join(failures)
            else:
                self.batch_size -= task.size
                self.batch_errors += 1
                message = '传输未完成，请检查 P4 连接和工作区。'
                issue = result
            if not self.transfers and self.batch_errors:
                message = f'有 {self.batch_errors} 个传输任务未完成，请检查 P4 连接和工作区。'
            self.render_transfers()
            if ok and change and task.kind == 'put':
                self.last_result = message
                self.status(message)
            else:
                self.after_write(message, [s.entry.rel.rpartition('/')[0] for s in steps])
            if issue:
                error(self, issue, '提交成功，后续操作未确认' if ok else '传输未完成')
            elif ok and open_after:
                self.open_download(open_after)

        self.transfer_jobs.start(perform, finish)

    def update_transfer(self, task, value):
        if task not in self.transfers:
            return
        if isinstance(value, str):
            task.status = value
        else:
            task.done = max(task.done, min(task.size, value))
        self.render_transfers()

    def render_transfers(self):
        active = bool(self.transfers) or self.checking
        self.task_panel.setVisible(active)
        self.feedback.setVisible(not active)
        if not self.transfers:
            self.task_label.setText('正在核对文件清单…')
            self.progress.setRange(0, 0)
            self.amount.clear()
            self.task_panel.setToolTip('')
            return
        uploads = sum(t.kind == 'put' for t in self.transfers)
        downloads = len(self.transfers) - uploads
        counts = [f'{name} {n}' for name, n in [('上传', uploads), ('下载', downloads)] if n]
        if self.checking:
            counts.append('核对中')
        self.task_label.setText('  ·  '.join(counts))
        done = self.batch_done + sum(t.done for t in self.transfers)
        # Never claim completion before the last command has acknowledged success.
        percent = min(99, done * 100 // self.batch_size)
        self.progress.setRange(0, 100)
        self.progress.setValue(percent)
        self.amount.setText(f'{human(done)} / {human(self.batch_size)}　{percent}%')
        self.task_panel.setToolTip('按文件读写量估算，完成以服务器回执为准。\n' + '\n'.join(t.status for t in self.transfers))

    def closeEvent(self, event):
        if self.busy_write or self.transfers or self.checking:
            if self.task_panel.isVisible():
                self.task_label.setText('请等任务结束再关闭')
            return event.ignore()
        self.epoch += 1
        self.page += 1
        self.warm_timer.stop()
        self.jobs.pool.clear()
        self.disk.pool.clear()
        self.large.pool.clear()
        self.thumbs.pool.clear()
        self.contacts.jobs.pool.clear()
        if self.clip_export:
            self.clip_export.cleanup()
            self.clip_export = None
        event.accept()


def application():
    app = QApplication(sys.argv)
    app.setStyle(QStyleFactory.create('Fusion'))
    apply_theme(False)
    app.setFont(font())
    app.setWindowIcon(icon('brand', size=48))
    app.setApplicationName('P4Light')
    return app


if __name__ == '__main__':
    app = application()
    window = Window()
    window.start_cache_maintenance()
    window.show()
    exit_code = app.exec()
    window.contacts.jobs.pool.waitForDone()
    window.transfer_jobs.pool.waitForDone()
    window.large.pool.waitForDone()
    window.disk.pool.waitForDone()
    window.jobs.pool.waitForDone()
    window.thumbs.pool.waitForDone()
    sys.exit(exit_code)
