"""Inspect pinned Depot revisions without updating the workspace or sending on selection."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from shiboken6 import isValid
from PySide6.QtCore import Qt, QTimer, QSignalBlocker, QBuffer, QIODevice, QSize, QPointF, QRectF, Signal
from PySide6.QtGui import QColor, QImageReader, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHeaderView, QLineEdit, QMenu, QMessageBox,
                               QFrame, QPlainTextEdit, QSizePolicy, QVBoxLayout, QWidget)

import popo
from mention_edit import MentionEdit
from dialogs import Dialog, FullPreview, cell, table
from contacts import ContactList, ContactSearch
from cache_store import temporary
from perforce import UserError
from thumbnails import PREVIEWABLE, native_jpeg
from widgets import ComboBox, DIM, INK, ROLE, busy, button, error, human, label, row, tone


def pictures(p, entries, progress):
    images = []
    total = len(entries) * 2
    for i, entry in enumerate(entries):
        with temporary('revision') as temp:
            def report(fraction):
                progress((2*i + fraction, total, f'读取 #{entry.rev} · {entry.name}'))
            report(0)
            path = p.export_revision(entry, Path(temp), report)
            progress((2*i+1, total, f'生成 #{entry.rev} 原尺寸 JPG'))
            images.append(native_jpeg(path))
    progress((total, total, '图片已就绪'))
    return images


def view(owner, entry, data):
    # Keep single-revision previews below Qt's image allocation limit as well.
    size, frame = read_compare_image(data, edge=7680)
    dialog = FullPreview(owner, entry, None)
    dialog.set_image(QPixmap.fromImage(frame), (size.width(), size.height()))
    dialog.exec()
    dialog.deleteLater()


class FileHistory(Dialog):
    def __init__(self, owner, entry, versions, change=None):
        super().__init__(owner, '版本历史与对比', 820)
        self.p, self.history = owner.p, owner.history
        self.large = owner.large
        self.contacts = owner.contacts
        self.versions = versions
        self.revision = None
        self.image = Path(entry.name).suffix.lower() in PREVIEWABLE
        local = f'本地 #{entry.have}' if entry.local and entry.have else '本地未同步'
        self.note(f'{entry.name}　·　Depot #{versions[0].entry.rev}　·　{local}', INK)
        self.grid = grid = table(['版本', '时间', '上传人', '变更单', '大小', '操作', '提交说明'], len(versions))
        grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.newer = ComboBox(self)
        for col, width in enumerate((66, 154, 110, 90, 90, 84)):
            grid.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            grid.setColumnWidth(col, width)
        for i, v in enumerate(versions):
            e = v.entry
            values = [f'#{e.rev}', datetime.fromtimestamp(e.date).strftime('%Y-%m-%d %H:%M'), v.user,
                      v.change, human(e.size) if v.available else '—', v.action, v.description]
            for col, value in enumerate(values):
                grid.setItem(i, col, cell(value))
            if v.available:
                self.newer.addItem(f'#{e.rev} · {v.user}', e)
        self.body.addWidget(grid)
        self.preview = button('预览所选版本', self.preview_selected)
        self.sync = button('同步此版到本地…', self.sync_selected)
        self.body.addLayout(row(self.preview, self.sync, None, button('关闭', self.reject)))
        if self.image:
            self.note('双击预览不会改变工作区。选中上表的一行作为旧版，再选择新版。' if self.newer.count() >= 2 else
                      '双击预览不会改变工作区。至少需要两个可用版本才能对比。')
            self.old = label('', 13, INK, True)
            self.compare = button('编辑对比消息…', self.edit, style='primary')
            self.body.addLayout(row(self.old, None, label('新版'), self.newer, self.compare))
            self.newer.currentIndexChanged.connect(self.selection)
            grid.cellDoubleClicked.connect(self.preview_selected)
        else:
            self.preview.hide()
            self.newer.hide()
        grid.currentCellChanged.connect(self.selection)
        if change and self.image:
            index = next((i for i, v in enumerate(versions) if v.change == str(change) and v.available), None)
            if index is None:
                raise UserError('未找到此次替换对应的版本，请在 Depot 右键查看最新历史。')
            self.newer.setCurrentIndex(sum(v.available for v in versions[:index]))
        latest = self.newer.currentData()
        previous = next((i for i, v in enumerate(versions) if v.available and latest and v.entry.rev < latest.rev), 0)
        grid.selectRow(previous if self.image else 0)
        self.selection()

    def selection(self):
        current = self.versions[self.grid.currentRow()]
        self.preview.setEnabled(current.available)
        self.sync.setEnabled(current.available)
        if self.image:
            newer = self.newer.currentData()
            self.old.setText(f'旧版  #{current.entry.rev}' if current.available else '此版无可用文件')
            self.compare.setEnabled(bool(current.available and newer and current.entry.rev < newer.rev))

    def sync_selected(self):
        self.revision = self.versions[self.grid.currentRow()].entry.rev
        self.accept()

    def preview_selected(self):
        if not self.preview.isEnabled():
            return
        entry = self.versions[self.grid.currentRow()].entry
        try:
            data, = busy(self, (0, 1, '读取历史版本'), lambda report: pictures(self.p, [entry], report))
            view(self, entry, data)
        except Exception as exc:
            error(self, exc)

    def edit(self):
        entries = (self.versions[self.grid.currentRow()].entry, self.newer.currentData())
        def prepare(report):
            with ThreadPoolExecutor(1) as pool:
                auth = pool.submit(popo.auth_status)
                images = pictures(self.p, entries, report)
                if not auth.done():
                    report((4, 4, '核对 POPO 登录账号…'))
                try:
                    account = auth.result()
                except UserError:
                    account = ''
            return images, account
        try:
            images, account = busy(self, (0, 1, '读取两个版本'), prepare)
            editor = Comparison(self, entries, images, account)
            editor.exec()
            editor.deleteLater()
        except Exception as exc:
            error(self, exc)


def read_compare_image(data, clip=None, scale=1, *, edge=2048):
    buf = QBuffer()
    buf.setData(data)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    size = reader.size()
    if clip is not None:
        reader.setClipRect(clip)
        if scale < 1:
            reader.setScaledSize(clip.size() * scale)
    elif max(size.width(), size.height()) > edge:
        reader.setScaledSize(size.scaled(QSize(edge, edge), Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise UserError('无法显示对比图，请重新检查源文件。')
    return size, image


class ComparisonCanvas(QWidget):
    changed = Signal()

    def __init__(self, images, jobs):
        super().__init__()
        self.images, self.jobs = images, jobs
        self.sizes, self.frames = zip(*(read_compare_image(data) for data in images))
        self.mode, self.current = 'split', 1
        self.divider = .5
        self.dragging_divider = False
        self.setMouseTracking(True)
        self.zoom, self.center = 1., QPointF(.5, .5)
        self.drag = None
        self.downscaled = {}
        self.detail = {}
        self.generation = 0
        self.timer = QTimer(self, singleShot=True, interval=160)
        self.timer.timeout.connect(self.sharpen)
        self.setMinimumHeight(120)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setCursor(Qt.OpenHandCursor)
        self.setAccessibleName('新旧版本同步对比')

    @property
    def overlay(self):
        return self.mode == 'overlay'

    @property
    def divider_x(self):
        return round(self.width() * self.divider)

    def panel(self, index):
        if self.mode != 'split':
            return QRectF(self.rect())
        width = (self.width() - 16) // 2
        return QRectF(index * (self.width() - width), 0, width, self.height())

    def image_rect(self, index):
        # One normalized focal point keeps corresponding details aligned across resolutions.
        panel = self.panel(index)
        size = self.sizes[index]
        scale = min(panel.width() / size.width(), panel.height() / size.height()) * self.zoom
        w, h = size.width() * scale, size.height() * scale
        return QRectF(panel.center().x() - self.center.x() * w, panel.center().y() - self.center.y() * h, w, h)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
            for i in ([self.current] if self.overlay else [0, 1]):
                panel = self.panel(i)
                path = QPainterPath()
                path.addRoundedRect(panel, 7, 7)
                painter.setClipPath(path)
                if self.mode == 'wipe':
                    # Only the clip moves; the two fitted images and native tiles stay aligned.
                    x = self.divider_x
                    left, right = (0, x) if i == 0 else (x, self.width())
                    painter.setClipRect(left, 0, right-left, self.height(), Qt.IntersectClip)
                painter.fillRect(panel, QColor(tone('canvas')))
                if i in self.detail:
                    rect, image = self.detail[i]
                else:
                    rect = self.image_rect(i)
                    image = self.frames[i]
                    # Area averaging preserves fine lines that bilinear sampling would skip.
                    width = max(1, round(rect.width() * self.devicePixelRatioF()))
                    if width * 2 < image.width():
                        if i not in self.downscaled or self.downscaled[i].width() != width:
                            self.downscaled[i] = image.scaledToWidth(width, Qt.SmoothTransformation)
                        image = self.downscaled[i]
                # Align both sides to physical pixels, including at 125% Windows scaling.
                dpr = self.devicePixelRatioF()
                rect = QRectF(*(round(n * dpr) / dpr for n in rect.getRect()))
                painter.drawImage(rect, image)
            if self.mode == 'wipe':
                painter.setClipping(False)
                x, y = self.divider_x, self.height() // 2
                for color, width in (('#80201e1c', 4), ('#ffffff', 2)):
                    painter.setPen(QPen(QColor(color), width))
                    painter.drawLine(x, 0, x, self.height())
                painter.setBrush(QColor('#292725'))
                painter.drawEllipse(QPointF(x, y), 14, 14)
                for side in (-1, 1):
                    painter.drawLine(x+side*4, y-4, x+side*8, y)
                    painter.drawLine(x+side*4, y+4, x+side*8, y)

    def invalidate(self):
        self.generation += 1
        self.detail.clear()
        self.timer.start()
        self.update()

    def sharpen(self):
        # Both stacked versions get the same treatment so flipping never triggers a decode.
        generation = self.generation
        regions = []
        for i, size in enumerate(self.sizes):
            rect = self.image_rect(i)
            ratio = rect.width() / size.width()
            scale = min(1., ratio * self.devicePixelRatioF())
            if size.width() * scale <= self.frames[i].width():
                continue
            visible = self.panel(i).intersected(rect).translated(-rect.topLeft())
            clip = QRectF(visible.topLeft() / ratio, visible.bottomRight() / ratio).toAlignedRect()
            clip = clip.intersected(QRectF(QPointF(), size).toRect())
            target = QRectF(clip.x()*ratio, clip.y()*ratio, clip.width()*ratio, clip.height()*ratio)
            regions.append((i, target.translated(rect.topLeft()), self.images[i], clip, scale))
        if regions:
            def work():
                return {i: (target, read_compare_image(data, clip, scale)[1])
                        for i, target, data, clip, scale in regions if self.generation == generation}
            def done(ok, result):
                if ok and isValid(self) and generation == self.generation:
                    self.detail = result
                    self.update()
            self.jobs.start(work, done)

    def resizeEvent(self, event):
        self.invalidate()

    def set_mode(self, mode, index=None):
        if index is not None:
            self.current = index
        if self.mode != mode:
            self.mode = mode
            self.setCursor(Qt.OpenHandCursor)
            self.invalidate()
        self.changed.emit()
        self.setFocus()
        self.update()

    def reset(self):
        self.divider = .5
        self.zoom, self.center = 1., QPointF(.5, .5)
        self.invalidate()
        self.changed.emit()

    def shift(self, offset, rect):
        self.center = QPointF(max(0., min(1., self.center.x() + offset.x()/rect.width())),
                              max(0., min(1., self.center.y() + offset.y()/rect.height())))
        self.invalidate()

    def at(self, pos):
        if self.overlay:
            return self.current
        return int(pos.x() >= (self.divider_x if self.mode == 'wipe' else self.width()/2))

    def on_divider(self, pos):
        radius = 16 if abs(pos.y() - self.height()/2) <= 16 else 8
        return self.mode == 'wipe' and abs(pos.x() - self.divider_x) <= radius

    def wheelEvent(self, event):
        pos = event.position()
        index = self.at(pos)
        steps = (event.angleDelta().y() or event.pixelDelta().y()) / 120
        if not steps or not self.panel(index).contains(pos):
            return
        event.accept()
        zoom = min(64., max(1., self.zoom * 1.2**steps))
        if zoom == 1:
            return self.reset()
        rect = self.image_rect(index)
        offset = (pos - self.panel(index).center()) * (1 - self.zoom/zoom)
        self.zoom = zoom
        self.shift(offset, rect)
        self.changed.emit()

    def mousePressEvent(self, event):
        i = self.at(event.position())
        if event.button() == Qt.LeftButton and self.panel(i).contains(event.position()):
            if self.on_divider(event.position()):
                self.dragging_divider = True
                self.setCursor(Qt.SplitHCursor)
                return
            self.drag = (i, event.position())
            self.moved = False
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.dragging_divider:
            self.divider = max(16, min(self.width()-16, event.position().x())) / self.width()
            self.update()
        elif self.drag:
            i, start = self.drag
            delta = start - event.position()
            if self.moved or delta.manhattanLength() >= 4:
                self.moved = True
                self.shift(delta, self.image_rect(i))
                self.drag = (i, event.position())
        else:
            self.setCursor(Qt.SplitHCursor if self.on_divider(event.position()) else Qt.OpenHandCursor)

    def mouseReleaseEvent(self, event):
        if self.dragging_divider and event.button() == Qt.LeftButton:
            self.dragging_divider = False
        elif self.drag and event.button() == Qt.LeftButton:
            self.drag = None
            self.setCursor(Qt.OpenHandCursor)
            if not self.moved and self.overlay:
                self.set_mode('overlay', 1-self.current)

    def mouseDoubleClickEvent(self, event):
        if self.overlay:
            self.mousePressEvent(event)  # Rapid A/B clicks must not reset the zoom.
        elif event.button() == Qt.LeftButton:
            self.reset()

    def keyPressEvent(self, event):
        if self.overlay and event.key() == Qt.Key_Space:
            if not event.isAutoRepeat():
                self.set_mode('overlay', 1-self.current)
            return
        super().keyPressEvent(event)


class Comparison(Dialog):
    def __init__(self, owner, entries, images, account):
        super().__init__(owner, '版本对比消息', 740)
        self.history, self.cfg, self.rel = owner.history, owner.p.cfg, entries[0].rel
        available = self.screen().availableGeometry()
        compact = available.height() < 710
        self.body.setSpacing(4 if compact else 7)
        if compact:
            self.body.setContentsMargins(16, 10, 16, 10)
        self.images, self.account, self.contacts = images, account, owner.contacts
        self.p, self.newer = owner.p, entries[1]
        self.contacts.use(account)
        receivers = self.history.receivers(self.cfg, self.rel, account) if account else ()
        self.chosen = {p.id.casefold(): p for p in receivers}
        draft = self.history.draft(self.cfg, self.rel) or (entries[0].name, '')
        self.source, self.routing = self.history.inserts(self.cfg, self.rel, account) if account else (False, False)
        refs = self.history.mentions(self.cfg, self.rel, account) if account else ()
        self.saved = (*draft, receivers, self.source, self.routing, refs)
        self.title = QLineEdit(self.saved[0])
        self.body.addLayout(row(label('文件名称'), self.title))
        self.canvas = ComparisonCanvas(images, owner.large)
        self.guide = label('', 12, DIM)
        self.fit = button('', self.canvas.reset, style='flat', tip='恢复适应大小和居中位置')
        self.split = button('并排', lambda: self.canvas.set_mode('split'), style='segment')
        self.overlay = button('叠加', lambda: self.canvas.set_mode('overlay'), style='segment')
        self.wipe = button('分割', lambda: self.canvas.set_mode('wipe'), style='segment', tip='左侧旧版、右侧新版，拖动分割线对比')
        modes = QFrame()
        modes.setObjectName('segments')
        tabs = row(self.split, self.overlay, self.wipe, gap=1)
        tabs.setContentsMargins(3, 3, 3, 3)
        modes.setLayout(tabs)
        for tab in (self.split, self.overlay, self.wipe):
            tab.setCheckable(True)
            tab.setMinimumSize(58, 28)
        heading = self.body.takeAt(0).widget()
        self.toolbar = QWidget()
        self.exit_full = button('退出全屏  Esc', style='flat')
        self.exit_full.hide()
        self.toolbar.setLayout(row(heading, None, self.guide, self.fit, modes, self.exit_full))
        self.body.insertWidget(0, self.toolbar)
        self.versions, self.large_buttons = [], []
        headers = row(gap=16)
        for i, (tag, entry) in enumerate(zip(('旧版', '新版'), entries)):
            size = self.canvas.sizes[i]
            version = button(f'{tag}  #{entry.rev}', lambda idx=i: self.canvas.set_mode('overlay', idx),
                             style='flat', tip='叠加查看此版')
            version.setCheckable(True)
            self.versions.append(version)
            dimensions = label(f'{size.width()} × {size.height()}', 12, DIM)
            large = button('看大图', lambda idx=i: self.fullscreen(idx), style='flat', tip='全屏对比两个版本')
            self.large_buttons.append(large)
            headers.addLayout(row(version, dimensions, None, large), 1)
        self.headers = QWidget()
        self.headers.setLayout(headers)
        self.body.addWidget(self.headers)
        self.body.addWidget(self.canvas, 6)
        self.canvas.changed.connect(self.display_mode)
        self.display_mode()
        self.extra = MentionEdit(self, self.saved[1], refs)
        self.extra.setPlaceholderText('其他说明 · 先选群聊，输入 @ 选择群成员或所有人 · 右键填充更多内容')
        self.extra.setStyleSheet('QPlainTextEdit { min-height:46px; max-height:46px; }')
        self.extra.setContextMenuPolicy(Qt.CustomContextMenu)
        self.extra.customContextMenuRequested.connect(self.extra_menu)
        self.body.addWidget(self.extra)
        cards = row()
        self.file_card = self.add_card(cards, Path(self.newer.name).suffix[1:].upper(), self.toggle_source)
        self.send_card = self.add_card(cards, '发送给', self.toggle_routing)
        self.body.addLayout(cards)
        self.query = ContactSearch(self, self.contacts, self.contacts.jobs)
        self.results, self.recipients = ContactList(self.contacts), ContactList(self.contacts)
        self.count = label('', 13, INK, True)
        self.remove = button('移除', self.remove_current, style='flat', tip='移除选中的收件人 (Delete)')
        self.remove.setEnabled(False)
        self.recipients.currentRowChanged.connect(lambda i: self.remove.setEnabled(i >= 0))
        self.recipients.itemDoubleClicked.connect(self.remove_current)
        shortcut = QShortcut(Qt.Key_Delete, self.recipients, context=Qt.WidgetShortcut)
        shortcut.activated.connect(self.remove_current)
        columns = row(gap=16)
        for header, items in ((row(self.query, self.query.more), self.results),
                              (row(self.count, None, self.remove), self.recipients)):
            pane = QVBoxLayout()
            pane.addLayout(header)
            items.setMinimumHeight(58 if compact else 116)
            pane.addWidget(items)
            columns.addLayout(pane, 1)
        self.body.addLayout(columns, 7)
        self.status = label('', 12, DIM)
        self.status.setWordWrap(True)
        self.body.addLayout(row(self.status, self.query.switch))
        self.state = label('', 12)
        self.confirm = button('确认发送', self.accept, style='primary')
        self.body.addLayout(row(self.state, None, button('关闭', self.reject), self.confirm))
        self.timer = QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self.autosave)
        self.title.textChanged.connect(self.changed)
        self.extra.textChanged.connect(self.changed)
        self.query.found.connect(self.show_results)
        self.results.itemChanged.connect(self.check_target)
        self.query.setEnabled(bool(account))
        self.query.switch.setEnabled(bool(account))
        if account:
            self.query.refresh()
        else:
            self.status.setText('请在设置中登录 POPO 后重新打开。文字可保存，插入卡片仅供本次预览。')
        self.render_targets()
        self.resize(min(870, available.width()-24), min(736, available.height()-48))
        self.set_state('文字及收件人随文件自动保存' if account else '文字随文件自动保存')

    def fullscreen(self, index):
        # Move the live viewer, not a second copy of either full-resolution image.
        dialog = QDialog(self, Qt.Dialog | Qt.FramelessWindowHint)
        dialog.setWindowTitle(self.newer.name + ' · 轻传全屏对比')
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 8, 12, 12)
        pieces = [self.toolbar, self.headers, self.canvas]
        positions = [self.body.indexOf(w) for w in pieces]
        stretch = self.body.stretch(positions[-1])
        if self.canvas.overlay:
            self.canvas.set_mode('overlay', index)
        for w in pieces:
            layout.addWidget(w, int(w is self.canvas))
        for b in self.large_buttons:
            b.hide()
        self.exit_full.clicked.connect(dialog.reject)
        self.exit_full.show()
        dialog.setGeometry(self.screen().geometry())
        dialog.setWindowState(Qt.WindowFullScreen)
        self.canvas.setFocus()
        try:
            dialog.exec()
        finally:
            self.exit_full.hide()
            self.exit_full.clicked.disconnect(dialog.reject)
            for b in self.large_buttons:
                b.show()
            for pos, w in zip(positions, pieces):
                self.body.insertWidget(pos, w)
                w.show()
            self.body.setStretchFactor(self.canvas, stretch)
            self.canvas.setFocus()
            dialog.deleteLater()

    def display_mode(self):
        overlay = self.canvas.overlay
        self.split.setChecked(self.canvas.mode == 'split')
        self.wipe.setChecked(self.canvas.mode == 'wipe')
        self.overlay.setChecked(overlay)
        for i, version in enumerate(self.versions):
            version.setChecked(overlay and self.canvas.current == i)
        self.guide.setText({'overlay': '单击或空格切版 · 滚轮缩放 · 拖动平移',
                            'wipe': '左右拖动分割线 · 滚轮缩放 · 拖图平移',
                            'split': '滚轮同步缩放 · 拖动同步平移 · 双击复位'}[self.canvas.mode])
        self.fit.setText(f'{self.canvas.zoom:.0%}  复位')

    def extra_menu(self, pos):
        menu = QMenu(self)
        menu.addAction('复制', self.extra.copy).setEnabled(self.extra.textCursor().hasSelection())
        menu.addAction('粘贴', self.extra.paste).setEnabled(self.extra.canPaste())
        menu.addSeparator()
        menu.addAction('填充文件名', lambda: self.extra.insertPlainText(self.newer.name))
        menu.addAction('填充单号', self.insert_number)
        menu.addAction('填充 Depot 地址', lambda: self.extra.insertPlainText(self.cfg.depot + '/' + self.rel))
        menu.addSeparator()
        for title, checked, toggle in (('填充源文件', self.source, self.toggle_source),
                                       ('填充发送给', self.routing, self.toggle_routing)):
            action = menu.addAction(title, toggle)
            action.setCheckable(True)
            action.setChecked(checked)
        menu.exec(self.extra.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def insert_number(self):
        try:
            records = self.history.read(self.cfg, self.rel)
        except UserError as exc:
            return error(self, exc)
        number = next((r['number'] for r in records if r.get('number')), None)
        if not number:
            return QMessageBox.information(self, '填充单号', '此文件还没有易协作单号，请先右键文件关联易协作。')
        self.extra.insertPlainText(str(number))

    def add_card(self, cards, badge, remove):
        card = QFrame()
        card.setObjectName('segments')
        tag = label(badge, 12, INK, True)
        tag.setObjectName('p4tag')
        tag.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        text = label('', 12)
        text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        close = button('×', remove, style='flat', tip='移除此项')
        close.setFixedWidth(28)
        layout = row(tag, text, close, gap=6)
        layout.setStretchFactor(text, 1)
        layout.setContentsMargins(7, 2, 3, 2)
        card.setLayout(layout)
        cards.addWidget(card, 1)
        return card, text

    def toggle_source(self):
        self.source = not self.source
        self.render_cards()
        self.autosave()

    def toggle_routing(self):
        self.routing = not self.routing
        self.render_cards()
        self.autosave()

    def render_cards(self):
        targets = self.chosen.values()
        names = ' '.join('@' + p.display for p in targets if p.person)
        if self.mixed_targets():
            summary = '群内 ' + names + ' · 私信：' + popo.synced_groups(targets)
        elif names:
            summary = '仅私信，不附加群同步说明'
        elif targets:
            summary = '仅群聊 · 在其他说明中输入 @ 选择成员'
        else:
            summary = '选择群聊和个人后自动添加 @ 和同步说明'
        entry = self.newer
        source = f'{entry.name}  #{entry.rev}' + (' · ' + human(entry.size) if entry.size else '')
        for (card, text), enabled, value in ((self.file_card, self.source, source), (self.send_card, self.routing, summary)):
            card.setVisible(enabled)
            text.setToolTip(value)
            width = 232 if self.source and self.routing else 560
            text.setText(text.fontMetrics().elidedText(value, Qt.ElideMiddle, width))
        self.body.setStretchFactor(self.canvas, 8 if self.source or self.routing else 6)
        self.validate()

    def show_results(self, people, status):
        self.results.clear()
        for person in people:
            self.results.add_contact(person, person.id.casefold() in self.chosen)
        self.status.setText(status + '　·　勾选添加，取消勾选或在右侧移除。')

    def check_target(self, item):
        person = item.data(ROLE)
        key = person.id.casefold()
        if item.checkState() == Qt.Checked:
            self.chosen[key] = person
        else:
            self.chosen.pop(key, None)
        self.render_targets()
        self.autosave()

    def remove_current(self):
        current = self.recipients.currentItem()
        if not current:
            return
        key = current.data(ROLE).id.casefold()
        self.chosen.pop(key)
        with QSignalBlocker(self.results):
            for i in range(self.results.count()):
                item = self.results.item(i)
                if item.data(ROLE).id.casefold() == key:
                    item.setCheckState(Qt.Unchecked)
        self.render_targets()
        self.autosave()

    def render_targets(self):
        self.extra.set_groups(p for p in self.chosen.values() if p.group)
        self.recipients.clear()
        for person in self.chosen.values():
            self.recipients.add_contact(person)
        self.recipients.scrollToBottom()
        groups = sum(p.group for p in self.chosen.values())
        self.count.setText(f'发送给　{groups} 群 · {len(self.chosen)-groups} 人')
        self.render_cards()

    def mixed_targets(self):
        targets = self.chosen.values()
        return any(p.group for p in targets) and any(p.person for p in targets)

    def validate(self):
        self.confirm.setEnabled(bool(self.title.text().strip() and self.account and self.chosen))

    def set_state(self, message):
        self.state.setText((f'发送账号：{self.account}　·　' if self.account else '') + message)

    def changed(self):
        self.validate()
        self.set_state('正在保存…')
        self.timer.start()

    def autosave(self):
        try:
            self.save()
        except Exception as exc:
            self.set_state('保存失败 · 关闭时将重试')
            self.state.setToolTip(str(exc))

    def save(self):
        self.timer.stop()
        draft = self.title.text(), self.extra.toPlainText(), tuple(self.chosen.values()), self.source, self.routing, self.extra.refs
        if self.saved != draft:
            self.history.save_draft(self.cfg, self.rel, *draft[:2], account=self.account, receivers=draft[2],
                                    source=self.source, routing=self.routing, mentions=self.extra.refs)
            self.saved = draft
        self.state.setToolTip('')
        self.set_state('已自动保存到本机')

    def reject(self):
        try:
            self.save()
        except Exception as exc:
            if QMessageBox.question(self, '草稿未保存', f'{exc}\n仍要放弃这次编辑并关闭吗？',
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        super().reject()

    def confirm_inserts(self, targets, mentions):
        dialog = Dialog(self, '核对发送内容', 570)
        if self.source:
            dialog.note(f'每个会话都会在图文后收到源文件：{self.file_card[1].toolTip()}', INK)
        routing = self.routing and self.mixed_targets()
        everyone = {m.group for m in self.extra.refs if not m.user}
        if everyone:
            dialog.note('注意：本次将 @所有人，提醒以下群的全体成员：' + '、'.join(p.name for p in targets if p.id in everyone), INK)
        if routing:
            dialog.note('先发群聊，只 @ 已核实的成员。所有群发送成功后，再向所选个人发送私信。')
        lines = []
        for p in sorted(targets, key=lambda t: not t.group) if routing else targets:
            line = f'{p.display}（{p.id}）'
            if mentions is not None and p.group:
                tags = ['@所有人'] if p.id in everyone else []
                tags.extend(f'@{u.name} ({u.id.split("@")[0]})' for u in mentions[p.id])
                line += '  ' + (' '.join(tags) or '不 @ 成员')
                verified = {u.id.casefold() for u in mentions[p.id]}
                skipped = [u.display for u in targets if routing and u.person and u.id.casefold() not in verified]
                if skipped:
                    line += '\n未核实在群内，不提醒：' + '、'.join(skipped)
            elif routing:
                line += '  ' + popo.synced_groups(targets)
            lines.append(line)
        summary = QPlainTextEdit('\n\n'.join(lines))
        summary.setReadOnly(True)
        dialog.body.addWidget(summary)
        dialog.actions('确认发送并 @所有人' if everyone else '确认发送')
        result = dialog.exec()
        dialog.deleteLater()
        return result

    def accept(self):
        if not self.confirm.isEnabled():
            return
        try:
            self.save()
            title, extra, targets, source, routing, inline = self.saved
            if self.extra.groups and self.extra.unbound():
                if QMessageBox.question(self, '存在未绑定的 @', '未高亮的 @ 只是文字，不会触发提醒。\n要继续按普通文字发送吗？选“否”可返回并从候选列表选人。',
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            mentions = None
            routing = routing and self.mixed_targets()
            if routing or inline:
                mentions = busy(self, '核对群成员…', lambda report: popo.comparison_mentions(
                    self.account, targets, report, inline=inline, routing=routing))
            if (source or mentions is not None) and not self.confirm_inserts(targets, mentions):
                return
            total = 3 + int(source) + len(targets) * (1 + int(source))
            def send(progress):
                if not source:
                    return popo.send_comparison(self.account, targets, title, self.images, extra, progress, mentions=mentions,
                                                inline=inline, routing=routing)
                with temporary('source') as temp:
                    path = self.p.export_revision(self.newer, Path(temp), lambda n: progress((n, total, '读取新版源文件')))
                    def report(status):
                        progress((1 + status[0], total, status[2]))
                    report((0, total, '核对 POPO 账号…'))
                    popo.send_comparison(self.account, targets, title, self.images, extra, report,
                                         mentions=mentions, attachment=path, inline=inline, routing=routing)
            busy(self, (0, total, '读取新版源文件' if source else '核对 POPO 账号…'), send)
        except Exception as exc:
            return error(self, exc)
        super().accept()
        QMessageBox.information(self, 'POPO', f'对比消息已发送至 {len(targets)} 个会话。')
