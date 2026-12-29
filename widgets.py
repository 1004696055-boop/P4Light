"""Shared visual components for the native desktop interface."""
from html import escape
from functools import lru_cache
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import (Qt, QEvent, QMimeData, QUrl, QTimer, QObject, QPoint, QRect, QRectF, QSize, QThreadPool, Signal, Slot)
from PySide6.QtGui import (QColor, QDrag, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QListView,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QStyle, QStyledItemDelegate,
    QVBoxLayout, QTreeWidget, QMessageBox, QAbstractItemView, QLineEdit, QMenu,
    QApplication, QComboBox, QSlider, QStackedWidget, QSizePolicy, QWidget)

from thumbnails import PREVIEWABLE
from theme import tone

ACCENT = 'accent'
INK = 'ink'
DIM = 'muted'
ROLE = Qt.ItemDataRole.UserRole
ICONS = {
    'moon': 'M21 13A9 9 0 1 1 11 3a7.3 7.3 0 0 0 10 10Z',
    'sun': '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
    'folder': '<path d="M3 6a2 2 0 0 1 2-2h5l2.2 2.6H20a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" fill="{fill}" stroke="{color}"/><path d="M3 9h19" stroke="{color}"/>',
    'new': 'M4 20a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h6l2.3 3H20a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4 M12 10v7m-3.5-3.5h7',
    'up': 'M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4',
    'down': 'M12 3v13m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4',
    'replace': 'M3 7h17l-4-4m4 14H3l4 4M3 7v4m17 6v-4',
    'rename': 'M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8 M16 5l3 3M9 12l9-9q1.5-1.5 3 0t0 3l-9 9-4 1Z',
    'trash': 'M3 6h18M6 6l1 14q0 1 1 1h8q1 0 1-1l1-14M9 6V3h6v3M10 10v7m4-7v7',
    'lock': 'M5 10h14v11H5Z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3',
    'cloud': 'M6 18a4.5 4.5 0 0 1-1-8.9A7 7 0 0 1 18.5 9a4.6 4.6 0 0 1-.5 9Z',
    'local': 'M4 4h16q1 0 1 1v11q0 1-1 1H4q-1 0-1-1V5q0-1 1-1M8 21h8m-4 0v-4',
    'synced': '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    'search': '<circle cx="10.5" cy="10.5" r="6.8"/><path d="m16 16 5 5"/>',
    'refresh': 'M20 10a8 8 0 0 0-14-4L3 9m0-5v5h5m-4 5a8 8 0 0 0 14 4l3-3m0 5v-5h-5',
    'copy': '<rect x="8" y="8" width="13" height="13" rx="2.5"/><path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v9q0 2 2 2"/>',
    'grid': ''.join(f'<rect x="{x}" y="{y}" width="7" height="7" rx="1.5"/>' for x in [3,14] for y in [3,14]),
    'list': 'M8 5h13M8 12h13M8 19h13M3 5h.7M3 12h.7M3 19h.7',
    'sort': 'M4 6h10M4 12h7M4 18h4M18 4v16m-3-3 3 3 3-3',
    'focus': 'M3 9V5q0-2 2-2h4m6 0h4q2 0 2 2v4m0 6v4q0 2-2 2h-4M9 21H5q-2 0-2-2v-4M9 9h6v6H9Z',
    'settings': '<circle cx="12" cy="12" r="3.3"/><path d="M10 2h4l.7 2.5 2 .9L19 4.2l2.5 3-1.5 2.2.4 2.5 2 1.5-1 3.7-2.7.2-1.7 1.8.2 2.3-3.5 1-1.5-2-2.6-.3L8 22l-3.5-2 .6-2.5-1.3-2-2.2-.5v-4l2.2-.8 1.3-2-1-2.4L7 3.5l2 1Z"/>',
    'pin': 'm14 3 7 7-3 1-4 4v4l-9-9h4l4-4Z M9.5 14.5 3 21',
    'back': 'M19 12H5m6-6-6 6 6 6',
    'right': 'm9 6 6 6-6 6',
    'chevron': 'm6 9 6 6 6-6',
    'file': 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Zm0 0v6h6M8 13h8m-8 4h6',
    'image': '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="9" cy="9" r="2"/><path d="m21 15-5-4L6 21"/>',
    'brand': '<rect x="0" y="0" width="24" height="24" rx="6.5" fill="{color}" stroke="none"/><path d="m4 9 8-4.5L20 9l-8 4.5Z" fill="{fill}" stroke="none"/><path d="m5.2 13 6.8 3.8 6.8-3.8" stroke="{fill}" stroke-width="2"/>',
    'open': 'M14 3h7v7m0-7L10 14m0-9H5q-2 0-2 2v12q0 2 2 2h12q2 0 2-2v-5',
}


def shortcut_text(sequence):
    # Qt names the main Enter key Return and the keypad key Enter.
    return sequence.toString().replace('Num+Enter', 'Enter').replace('Return', 'Enter')


def pix(name, size=18, color='icon'):
    if name == 'brand':
        return _pix(name, size, tone('brand'), tone('brandMark'))
    if name == 'folder':
        return _pix(name, size, tone(ACCENT if color == ACCENT else 'folderEdge'), tone('folderIcon'))
    return _pix(name, size, tone(color))


@lru_cache(maxsize=128)
def _pix(name, size, color, fill='none'):
    body = ICONS[name].format(color=color, fill=fill)
    if not body.startswith('<'):
        body = f'<path d="{body}"/>'
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none">{body}</svg>'
    image = QPixmap(size * 2, size * 2)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    image.setDevicePixelRatio(2)
    return image


def icon(name, color='icon', size=18):
    return QIcon(pix(name, size, color))


def font(size=13, bold=False):
    f = QFont('Microsoft YaHei UI')
    f.setPixelSize(size)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return f


def label(text, size=13, color=INK, bold=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setFont(font(size, bold))
    if color.startswith('#'):
        widget.setStyleSheet('color:' + color + ';background:transparent;')
    else:
        widget.setProperty('tone', color)
    return widget


def set_symbol(b, symbol):
    b.setProperty('symbol', symbol)
    color = {'primary': 'primaryText', 'danger': 'dangerInk', 'active': ACCENT}.get(b.objectName(), 'icon')
    image = icon(symbol, ACCENT if symbol == 'synced' else color)
    if b.objectName() == 'flat':
        image.addPixmap(pix(symbol, 18, ACCENT), QIcon.Normal, QIcon.On)
    b.setIcon(image)


def button(text, action=None, symbol=None, style='plain', tip=''):
    b = QPushButton((' ' if text and symbol else '') + text)
    b.setObjectName(style)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setAutoDefault(False)
    b.setMinimumHeight(34)
    if symbol:
        set_symbol(b, symbol)
        b.setIconSize(QSize(17, 17))
        if not text:
            b.setFixedWidth(34)
            b.setAccessibleName(tip)
    if action:
        b.clicked.connect(lambda checked=False: action())
    b.setToolTip(tip)
    return b


def row(*widgets, gap=8):
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    for w in widgets:
        if w is None:
            layout.addStretch()
        elif isinstance(w, int):
            layout.addSpacing(w)
        else:
            layout.addWidget(w)
    return layout


def line(vertical=False):
    rule = QFrame()
    rule.setObjectName('rule')
    if vertical:
        rule.setFixedSize(1, 17)
    else:
        rule.setFixedHeight(1)
    return rule


def human(n):
    for suffix in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or suffix == 'TB':
            return (str(n) if suffix == 'B' else f'{n:.1f}') + ' ' + suffix
        n /= 1024


def pretty_date(e):
    seconds = e.date if e.rev else e.local[1] / 1e9 if e.local else 0
    return datetime.fromtimestamp(seconds).strftime('%Y-%m-%d  %H:%M') if seconds else '—'


def error(parent, detail, title='操作未完成'):
    box = QMessageBox(QMessageBox.Icon.Warning, title, '', QMessageBox.StandardButton.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(str(detail))
    box.button(QMessageBox.StandardButton.Ok).setText('知道了')
    box.exec()


class Jobs(QObject):
    finished = Signal(object, object, object)
    status = Signal(object)

    def __init__(self, limit):
        super().__init__()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(limit)
        self.finished.connect(self.deliver, Qt.ConnectionType.QueuedConnection)

    @Slot(object, object, object)
    def deliver(self, callback, ok, result):
        callback(ok, result)

    def start(self, work, callback, priority=0):
        def run():
            try:
                result = work()
            except Exception as exc:
                self.finished.emit(callback, False, exc)
            else:
                self.finished.emit(callback, True, result)
        self.pool.start(run, priority)


class Working(QDialog):
    def __init__(self, parent, text):
        super().__init__(parent)
        self.setWindowTitle('轻传 · P4')
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint | Qt.WindowType.WindowTitleHint)
        self.setFixedWidth(440)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 26)
        outer.setSpacing(20)
        self.text = label('', 14, INK, True)
        self.text.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 0)
        outer.addWidget(self.text)
        outer.addWidget(self.bar)
        self.set_status(text)

    @Slot(object)
    def set_status(self, value):
        if isinstance(value, tuple):
            done, total, text = value
            amount = int(1000 * done / total)
            self.bar.setRange(0, 1000)
            self.bar.setValue(amount)
            value = f'总进度 {amount // 10}%　{text}'
        self.text.setText(value)

    def reject(self):
        pass  # A running p4 submit must not look cancellable.


def busy(parent, text, work):
    dlg = Working(parent, text)
    jobs = Jobs(1)
    jobs.status.connect(dlg.set_status)
    outcome = []
    def finish(ok, result):
        outcome.extend((ok, result))
        dlg.accept()
    jobs.start(lambda: work(jobs.status.emit), finish)
    dlg.exec()
    if not outcome[0]:
        raise outcome[1]
    return outcome[1]


class ComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            color = 'icon' if self.isEnabled() else 'disabled'
            painter.drawPixmap(self.width()-22, (self.height()-15)//2, pix('chevron', 15, color))


class RefreshIcon(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(78, 20)
        self.setToolTip('正在刷新文件树和文件列表')
        self.setAccessibleName('正在刷新')
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self.tick)
        self.angle = 0
        self.hide()

    def tick(self):
        self.angle = (self.angle + 15) % 360
        self.update()

    def set_busy(self, active):
        if active != self.timer.isActive():
            self.setVisible(active)
            self.timer.start() if active else self.timer.stop()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setFont(font(12))
            p.setPen(QColor(tone(ACCENT)))
            p.drawText(self.rect().adjusted(24, 0, 0, 0), Qt.AlignVCenter, '刷新中')
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.translate(10, 10)
            p.rotate(self.angle)
            p.drawPixmap(-8, -8, pix('refresh', 16, ACCENT))


class AddressBar(QStackedWidget):
    navigate = Signal(str)

    def __init__(self):
        super().__init__()
        self.path = ''
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(36)
        self.links = label('', 13, DIM)
        self.links.setTextFormat(Qt.TextFormat.RichText)
        self.links.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.links.linkActivated.connect(self.follow)
        self.links.setCursor(Qt.CursorShape.PointingHandCursor)
        self.links.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.edit = QLineEdit()
        self.edit.setClearButtonEnabled(True)
        self.edit.setPlaceholderText('粘贴 Depot 或本地路径，回车或点击别处跳转')
        self.edit.returnPressed.connect(self.submit)
        self.addWidget(self.links)
        self.addWidget(self.edit)
        self.edit_tip = '编辑或粘贴路径 · Ctrl+L'
        self.toggle = button('', self.toggle_edit, 'rename', 'flat', self.edit_tip)
        self.currentChanged.connect(self.editing_changed)

    def toggle_edit(self):
        if self.currentWidget() is self.edit:
            self.submit()
        else:
            self.start_edit()

    def editing_changed(self, index):
        if index == 1:
            QApplication.instance().installEventFilter(self)
        else:
            QApplication.instance().removeEventFilter(self)
        set_symbol(self.toggle, 'synced' if index else 'rename')
        self.toggle.setToolTip('确认路径 · Enter' if index else self.edit_tip)

    def eventFilter(self, obj, event):
        # Clicks on labels and blank space do not move focus. Alt-Tab and the
        # editor's own clear button / paste menu must not submit a half-written path.
        if (event.type() in (QEvent.MouseButtonPress, QEvent.NonClientAreaMouseButtonPress)
                and isinstance(obj, QWidget) and obj.window() is self.window()
                and obj not in (self.edit, self.toggle) and not self.edit.isAncestorOf(obj)):
            self.submit()
        return False

    def start_edit(self):
        if self.currentIndex() != 1:
            self.edit.setText(self.path)
            self.setCurrentIndex(1)
        self.edit.setFocus()
        self.edit.selectAll()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.setCurrentIndex(0)
        else:
            super().keyPressEvent(event)

    def submit(self):
        if self.currentIndex() != 1:
            return
        text = self.edit.text().strip().strip('"')
        self.setCurrentIndex(0)
        if text and text != self.path:
            self.navigate.emit(text)

    def follow(self, link):
        if link == 'more':
            menu = QMenu(self)
            for name, path in self.parts[1:self.first]:
                menu.addAction(name.replace('&', '&&'), lambda checked=False, value=path: self.navigate.emit(value))
            menu.exec(self.mapToGlobal(QPoint(0, self.height())))
        else:
            self.navigate.emit(self.parts[int(link)][1])

    def set_path(self, path):
        self.setCurrentIndex(0)
        self.path = path
        self.links.setToolTip(path)
        if path.startswith('//'):
            names = path.rstrip('/')[2:].split('/')
            names[0] = '//' + names[0]
            self.parts = [(name, '/'.join(names[:i+1])) for i, name in enumerate(names)]
        else:
            names = Path(path).parts
            self.parts = [(name, str(Path(*names[:i+1]))) for i, name in enumerate(names)]
        self.render_links()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.path:
            self.render_links()

    def render_links(self):
        if not self.path or not self.parts:
            self.links.clear()
            return
        fm = self.links.fontMetrics()
        sep = '/' if self.path.startswith('//') else '\\'
        names = [name for name, _ in self.parts]
        if len(names) > 1:
            names[0] = names[0].removesuffix(sep)
        width = max(40, self.width() - 8)
        self.first = 1
        if len(names) == 1:
            names[0] = fm.elidedText(names[0], Qt.ElideMiddle, width)
        elif fm.horizontalAdvance(sep.join(names)) > width:
            # Keep the drive / depot visible; collapse only middle ancestors.
            names[0] = fm.elidedText(names[0], Qt.ElideMiddle, max(28, width // 3))
            gap = '…' + sep if len(names) > 2 else ''
            remaining = width - fm.horizontalAdvance(names[0] + sep + gap)
            names[-1] = fm.elidedText(names[-1], Qt.ElideMiddle, max(16, remaining))
            self.first = len(names) - 1
            while self.first > 1 and fm.horizontalAdvance(sep.join(names[self.first-1:])) <= remaining:
                self.first -= 1
        links = []
        for i, name in enumerate(names):
            if 0 < i < self.first:
                if i == 1:
                    links.append(f'<a style="color:{tone(DIM)};text-decoration:none" href="more">…</a>')
                continue
            color = tone(INK if i == len(names) - 1 else DIM)
            text = escape(name).replace(' ', '&nbsp;')
            links.append(f'<a style="color:{color};text-decoration:none" href="{i}">{text}</a>')
        self.links.setText(f'<span style="color:{tone(DIM)}">{sep}</span>'.join(links))


def dropped_files(event):
    urls = event.mimeData().urls()
    if urls and all(u.isLocalFile() and not u.host() for u in urls):
        return [Path(u.toLocalFile()) for u in urls]
    return []


def drag_files(view, paths, folder=False):
    drag = QDrag(view)
    data = QMimeData()
    if paths:
        data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    elif folder:
        data.setData('application/x-p4light-folder', b'1')
    elif view.depot_drag:
        data.setData('application/x-p4light-depot-files', b'1')
    else:
        return
    drag.setMimeData(data)
    drag.setPixmap(pix('folder' if folder else 'file', 30, ACCENT))
    drag.exec(Qt.DropAction.CopyAction)


class DropTab(QPushButton):
    dropped = Signal(object)

    def dragEnterEvent(self, event):
        if dropped_files(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.setStyleSheet(f'background:{tone("selected")}; color:{tone(ACCENT)};')

    def dragLeaveEvent(self, event):
        self.setStyleSheet('')

    def dropEvent(self, event):
        self.setStyleSheet('')
        paths = dropped_files(event)
        if paths:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.dropped.emit(paths)


class RowTree(QTreeWidget):
    # Paint one continuous highlight, including the native disclosure hit area.
    def drawRow(self, painter, option, index):
        painter.save()
        try:
            r = QRect(0, option.rect.y(), self.viewport().width(), option.rect.height())
            x = self.visualRect(index).left()
            selected = self.selectionModel().isSelected(index)
            hover = getattr(self, 'hover', None)
            target = hover == (index.data(ROLE), True)
            if selected or target or hover == (index.data(ROLE), False) or option.state & QStyle.State_MouseOver:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setBrush(QColor(tone('selected' if selected or target else 'hover')))
                painter.setPen(QPen(QColor(tone('focus')), 1.5) if target else Qt.NoPen)
                painter.drawRoundedRect(r.adjusted(1, 1, -1, -1), 6, 6)
            if index.model().hasChildren(index):
                arrow = 'chevron' if self.isExpanded(index) else 'right'
                painter.drawPixmap(x - (self.indentation()+14)//2, r.center().y()-6,
                                   pix(arrow, 14, ACCENT if selected else 'icon'))
            painter.drawPixmap(x+4, r.center().y()-8, pix('folder', 18, ACCENT if selected else 'icon'))
            painter.setPen(QColor(tone(ACCENT if selected else 'text')))
            painter.setFont(index.data(Qt.FontRole) or self.font())
            text = r.adjusted(x+28, 0, -6, 0)
            title = painter.fontMetrics().elidedText(index.data(), Qt.ElideRight, text.width())
            painter.drawText(text, Qt.AlignVCenter | Qt.AlignLeft, title)
        finally:
            painter.restore()


class FolderTree(RowTree):
    dropped = Signal(object, str)
    moved = Signal(str, str)
    files_moved = Signal(object, str)
    prefetch = Signal(str)

    def __init__(self, local):
        super().__init__()
        self.local = local
        self.drag_folder = self.hover = None
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setMouseTracking(True)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.hovered)
        self.itemEntered.connect(lambda item, col: self.watch(item, False))
        self.viewportEntered.connect(self.reset_hover)

    def watch(self, item, dragging):
        rel = item.data(0, ROLE) if item else None
        if self.hover != (rel, dragging):
            self.hover = (rel, dragging)
            self.timer.start(480 if dragging else (325 if self.local else 90))
            self.viewport().update()

    def hovered(self):
        if not self.hover or self.hover[0] is None or not self.isVisible():
            return
        rel, dragging = self.hover
        if dragging:
            item = self.window().find_node(self, rel)
            if item:
                item.setExpanded(True)
        self.prefetch.emit(rel)

    def reset_hover(self):
        self.timer.stop()
        self.hover = None
        self.viewport().update()

    def leaveEvent(self, event):
        self.reset_hover()
        super().leaveEvent(event)

    def startDrag(self, actions):
        item = self.currentItem()
        if not item or not item.parent():
            return
        self.drag_folder = item.data(0, ROLE)
        try:
            paths = [self.window().p.path(self.drag_folder)] if self.local else []
            drag_files(self, paths, folder=True)
        except Exception as exc:
            error(self, exc)
        finally:
            self.drag_folder = None
            self.reset_hover()

    def depot_files(self, event):
        source = event.source()
        if not self.local and isinstance(source, Gallery) and source.window() is self.window():
            return source.depot_drag

    def dragEnterEvent(self, event):
        if self.depot_files(event) or dropped_files(event) or (event.source() is self and self.drag_folder):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        self.watch(item, True)
        if not item:
            event.ignore()
            return
        bar = self.verticalScrollBar()
        if pos.y() < 20 or pos.y() > self.viewport().height()-20:
            bar.setValue(bar.value() + (-1 if pos.y() < 20 else 1))
        self.dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self.reset_hover()
        event.accept()

    def dropEvent(self, event):
        self.reset_hover()
        item = self.itemAt(event.position().toPoint())
        if not item:
            return
        folder = item.data(0, ROLE)
        event.setDropAction(Qt.DropAction.CopyAction)
        if entries := self.depot_files(event):
            event.accept()
            self.files_moved.emit(entries, folder)
        elif event.source() is self and self.drag_folder and not self.local:
            event.accept()
            self.moved.emit(self.drag_folder, folder)
        elif paths := dropped_files(event):
            event.accept()
            self.dropped.emit(paths, folder)


class Cards(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):
        return self.view.gridSize()

    def paint(self, painter, opt, index):
        painter.save()
        try:
            self.draw(painter, opt, index.data(ROLE))
        finally:
            painter.restore()

    def folder_cover(self, p, area, picture):
        width = min(round(area.width() * .8), round(area.height() * 1.1))
        frame = QRect(0, 0, width, round(width * .76))
        frame.moveCenter(area.center())
        x, y, w, h = frame.getRect()
        radius = max(3, w // 15)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(tone('folderBack')))
        p.drawRoundedRect(QRect(x, y, w//2, h//2), radius, radius)
        p.drawRoundedRect(frame.adjusted(0, h//8, 0, 0), radius, radius)
        face = frame.adjusted(0, h//4, 0, 0)
        p.setBrush(QColor(tone('folderFace')))
        p.drawRoundedRect(face, radius, radius)
        if picture:
            border = max(2, w//45)
            area = frame.adjusted(w//9, h//6, -w//9, -h//10)
            photo = QRect(QPoint(), picture.size().scaled(area.size(), Qt.KeepAspectRatio))
            photo.moveCenter(area.center())
            p.setBrush(QColor(tone('field')))
            p.drawRoundedRect(photo.adjusted(-border, -border, border, border), border+1, border+1)
            p.drawPixmap(photo, picture)
        else:
            side = h//3
            p.drawPixmap(face.center()-QPoint(side//2, side//2), pix('folder', side))

    @staticmethod
    def list_meta(r):
        if r.width() < 730:
            return QRect(r.x()+80, r.y()+28, r.width()-102, 23)
        return QRect(r.right()-440, r.y(), 422, r.height())

    @staticmethod
    def author_column(sub):
        return QRect(sub.x()+209, sub.y(), min(97, sub.width()-325), sub.height())

    def draw(self, p, opt, e):
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        grid = self.view.grid
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        compact = grid and opt.rect.width() < 184
        pad = 4 if compact else 7
        r = opt.rect.adjusted(pad, pad, -pad, -pad) if grid else opt.rect.adjusted(7, 1, -7, -1)
        p.setBrush(QColor(tone('selected' if selected else 'hover' if hover else 'card')))
        edge = ACCENT if selected else 'border' if hover else 'line' if grid else 'card'
        p.setPen(QPen(QColor(tone(edge)), 1.6 if selected else 1))
        p.drawRoundedRect(QRectF(r).adjusted(.7, .7, -.7, -.7), 10, 10)
        area = r.adjusted(2, 2, -2, -62) if grid else QRect(r.x()+9, r.y()+6, 58, r.height()-12)
        path = QPainterPath()
        path.addRoundedRect(QRectF(area), 8 if grid else 5, 8 if grid else 5)
        p.setClipPath(path)
        p.fillRect(area, QColor(tone('canvas')))
        suffix = '' if e.is_folder else Path(e.name).suffix.lower()
        picture = self.view.pictures.get(e.rel)
        if e.is_folder:
            if e.rel not in self.view.pictures and not self.view.preview_delay.isActive():
                self.view.request.emit(e)
            self.folder_cover(p, area, picture)
        elif picture:
            size = picture.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
            rect = QRect(QPoint(), size)
            rect.moveCenter(area.center())
            p.drawPixmap(rect, picture)
        else:
            image = suffix in PREVIEWABLE
            if image and e.rel not in self.view.pictures and not self.view.preview_delay.isActive():
                self.view.request.emit(e)
            side = 32 if grid else 23
            glyph = 'image' if image else 'file'
            p.drawPixmap(area.center()-QPoint(side//2, side//2), pix(glyph, side, ACCENT if selected else DIM))
        p.setClipping(False)
        if grid and suffix and not compact:
            ext = suffix[1:9].upper()
            p.setFont(font(10, True))
            badge = QRect(area.x()+9, area.y()+9, p.fontMetrics().horizontalAdvance(ext)+13, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(tone('field')))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor(tone('text')))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, ext)
        if grid:
            inset = 7 if compact else 12
            title = QRect(r.x()+inset, area.bottom()+7, r.width()-2*inset, 23)
            sub = QRect(title.x(), title.bottom()+1, title.width(), 21)
        else:
            sub = self.list_meta(r)
            title = (QRect(sub.x(), r.y()+4, sub.width(), 24) if r.width() < 730 else
                     QRect(area.right()+14, r.y(), sub.x()-area.right()-24, r.height()))
        p.setFont(font(12 if compact else 13, True))
        p.setPen(QColor(tone(ACCENT if selected else 'fileText')))
        p.drawText(title, Qt.AlignmentFlag.AlignVCenter, p.fontMetrics().elidedText(e.name, Qt.TextElideMode.ElideMiddle, title.width()))
        p.setFont(font(11 if grid else 12))
        p.setPen(QColor(tone(DIM)))
        if e.is_folder:
            count = self.view.folder_counts.get(e.rel)
            text = '数量未知' if e.rel in self.view.folder_counts else '读取中…'
            if count is not None:
                text = f'{count} 个文件'
            p.drawPixmap(sub.x(), sub.center().y()-8, pix('folder', 16, ACCENT if selected else 'icon'))
            p.drawText(sub.adjusted(20, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, text)
            return
        p.drawText(sub, Qt.AlignmentFlag.AlignVCenter, human(e.bytes))
        if not grid:
            p.drawText(sub.adjusted(78, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, pretty_date(e))
            if (e.rev or (e.disk_only and self.view.window().source)) and e.rel not in self.view.authors:
                self.view.author_requested.emit(e)
            name = self.view.authors.get(e.rel, '—')
            column = self.author_column(sub)
            p.save()
            if name not in self.view.no_author:
                link = p.font()
                link.setUnderline(True)
                p.setFont(link)
                p.setPen(QColor(tone(ACCENT)))
            p.drawText(column, Qt.AlignmentFlag.AlignVCenter,
                       p.fontMetrics().elidedText(name, Qt.ElideRight, column.width()))
            p.restore()
        state = e.status
        color = {'本地文件': DIM, '仅远端': DIM, '已同步': 'ok', '仅本地': DIM}.get(state, 'warning')
        glyph = 'lock' if e.locked else {'本地文件': 'local', '仅远端': 'cloud', '已同步': 'synced', '仅本地': 'local'}.get(state, 'refresh')
        p.setPen(QColor(tone(color)))
        state = '' if compact else p.fontMetrics().elidedText(state, Qt.TextElideMode.ElideRight, min(97, sub.width()-82))
        p.drawText(sub, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, state)
        p.drawPixmap(sub.right()-p.fontMetrics().horizontalAdvance(state)-17, sub.center().y()-6, pix(glyph, 14, color))


class Gallery(QListWidget):
    request = Signal(object)
    author_requested = Signal(object)
    author_clicked = Signal(str)
    no_author = ('—', '…', '查询失败', '')
    dropped = Signal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName('gallery')
        self.grid = True
        self.zoom = QSlider(Qt.Horizontal, self)
        self.zoom.setFixedWidth(86)
        self.zoom.setAccessibleName('缩略图大小')
        self.zoom.setPageStep(1)
        self.zoom.valueChanged.connect(self.reflow)
        self.pictures = {}
        self.first_paint = False
        self.preview_delay = QTimer(self, singleShot=True, interval=80)
        self.preview_delay.timeout.connect(self.viewport().update)
        self.authors = {}
        self.pressed_author = None
        self.depot_drag = None
        self.folder_counts = {}
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setUniformItemSizes(True)
        self.setItemDelegate(Cards(self))
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.set_mode(True)

    def author_at(self, pos):
        item = self.itemAt(pos) if not self.grid else None
        if not item:
            return None
        name = self.authors.get(item.data(ROLE).rel, '')
        sub = Cards.list_meta(self.visualItemRect(item).adjusted(7, 1, -7, -1))
        if name not in self.no_author and Cards.author_column(sub).contains(pos):
            return name

    def mouseMoveEvent(self, event):
        self.viewport().setCursor(Qt.PointingHandCursor if self.author_at(event.position().toPoint()) else Qt.ArrowCursor)
        if not self.pressed_author:
            super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        self.pressed_author = self.author_at(event.position().toPoint()) if event.button() == Qt.LeftButton else None
        if not self.pressed_author:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        name, self.pressed_author = self.pressed_author, None
        if not name:
            return super().mouseReleaseEvent(event)
        if event.button() == Qt.LeftButton and self.author_at(event.position().toPoint()) == name:
            self.author_clicked.emit(name)

    def mouseDoubleClickEvent(self, event):
        if not self.author_at(event.position().toPoint()):
            super().mouseDoubleClickEvent(event)

    def startDrag(self, actions):
        owner = self.window()
        selected = owner.selected()
        if not owner.ready or not selected:
            return
        depot = not owner.source and owner.mode == 'depot'
        if depot and not all(e.rev and not e.is_folder for e in selected):
            owner.status('请选择已提交的文件，移动文件夹请拖动左侧树节点。')
            return
        try:
            self.depot_drag = selected if depot else None
            paths = [] if depot and not all(e.local for e in selected) else [owner.file_path(e.rel) for e in selected]
            drag_files(self, paths)
        except Exception as exc:
            error(self, exc)
        finally:
            self.depot_drag = None

    def dragEnterEvent(self, event):
        if not self.window().source and event.source() is not self and dropped_files(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = dropped_files(event) if not self.window().source and event.source() is not self else []
        if paths:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.dropped.emit(paths)

    def set_mode(self, grid):
        self.grid = grid
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        # Static icon layout disables viewport drops even if the view reports DragDrop.
        self.viewport().setAcceptDrops(True)
        self.reflow()

    def wheelEvent(self, event):
        if self.grid and event.modifiers() & Qt.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self.zoom.setValue(self.zoom.value() + (1 if delta > 0 else -1))
            event.accept()
            return
        super().wheelEvent(event)

    def reflow(self):
        base = max(220, self.viewport().width() - 1)
        normal = max(1, base // 208)
        self.zoom.blockSignals(True)
        self.zoom.setRange(normal - base // 108, normal - max(1, round(base / 410)))
        self.zoom.blockSignals(False)
        cols = normal - self.zoom.value() if self.grid else 1
        self.zoom.setToolTip(f'缩略图大小 · 每行 {cols} 项 · Ctrl + 滚轮')
        width = base // cols
        size = QSize(width, round(width * .64) + 66 if self.grid else 60)
        if self.gridSize() == size:
            return
        anchor = self.currentItem()
        if not anchor or not self.viewport().rect().intersects(self.visualItemRect(anchor)):
            anchor = self.itemAt(10, 10)
        self.setGridSize(size)
        self.doItemsLayout()
        if anchor:
            self.scrollToItem(anchor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    def paintEvent(self, event):
        if self.first_paint:
            self.first_paint = False
            self.preview_delay.start()
        super().paintEvent(event)

    def populate(self, entries, defer_previews=False):
        # First paint metadata only. The next pass requests just the still-visible tiles.
        self.preview_delay.stop()
        self.first_paint = defer_previews
        self.clear()
        for e in entries:
            item = QListWidgetItem()
            item.setData(ROLE, e)
            item.setToolTip(e.rel + '\n文件数包含全部子文件夹，双击打开' if e.is_folder else f'{e.rel}\n{human(e.bytes)}　{e.status}　{pretty_date(e)}' + (f'　#{e.rev}' if e.rev else ''))
            self.addItem(item)
