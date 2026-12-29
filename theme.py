"""Shared colors for native Qt controls, style sheets, icons and custom painters."""
from pathlib import Path
from string import Template

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPalette, QRegion
from PySide6.QtWidgets import QApplication, QMenu

LIGHT = dict(
    window='#FFFFFF', side='#F6F8FB', field='#FFFFFF', card='#FFFFFF', canvas='#F0F3F8',
    ink='#202838', text='#33425B', muted='#59697F', contactSuffix='#686868', icon='#495871', disabled='#7D8999',
    accent='#1854BF', focus='#3473E5', ok='#117153', warning='#955514', dangerText='#B33132',
    hover='#EAF0F8', selected='#DFEBFF', segment='#E9EDF4', line='#DFE5EF', border='#C9D3E1',
    primary='#215ED4', primaryText='#FFFFFF', primaryHover='#1958C8', primaryPressed='#144AB5',
    activeTab='#FFFFFF', fileText='#202838', brand='#2266EF', brandMark='#FFFFFF', highlight='#215ED4', highlightText='#FFFFFF',
    danger='#BE3745', dangerHover='#A42C38', dangerInk='#FFFFFF',
    scroll='#BBC8D9', folderBack='#76AAEE', folderFace='#ACD4FF', folderIcon='#DCE9FF', folderEdge='#5889CF',
)
DARK = dict(
    window='#1D1C1B', side='#242321', field='#2D2C2A', card='#292826', canvas='#171615',
    ink='#ECEAE7', text='#C9C7C3', muted='#B3B0AB', contactSuffix='#BCB9B5', icon='#BCB9B5', disabled='#918E89',
    accent='#FFFFFF', focus='#DEDDDA', ok='#B4C6B5', warning='#D4C6B1', dangerText='#E5B9B2',
    hover='#353432', selected='#454340', segment='#191817', line='#403E3B', border='#5B5955',
    primary='#FFFFFF', primaryText='#000000', primaryHover='#EDECEB', primaryPressed='#D7D5D2',
    activeTab='#454340', fileText='#CECCC8', brand='#484643', brandMark='#F3F2F0', highlight='#595754', highlightText='#FFFFFF',
    danger='#583E3B', dangerHover='#6B4945', dangerInk='#FFE4DF',
    scroll='#6F6C67', folderBack='#75716B', folderFace='#A6A19A', folderIcon='#68645F', folderEdge='#C4C0B9',
)
_colors = LIGHT


def tone(name):
    return _colors.get(name, name)


class MenuCorners(QObject):
    """Include menus created internally by Qt, e.g. text field context menus."""
    def eventFilter(self, obj, event):
        if isinstance(obj, QMenu):
            if event.type() == QEvent.Polish:
                obj.setWindowFlag(Qt.FramelessWindowHint, True)
                obj.setAttribute(Qt.WA_TranslucentBackground)
            elif event.type() in (QEvent.Resize, QEvent.Show):
                outline = QPainterPath()
                outline.addRoundedRect(QRectF(obj.rect()), 8, 8)
                obj.setMask(QRegion(outline.toFillPolygon().toPolygon()))
        return False


def apply_theme(dark):
    global _colors
    _colors = DARK if dark else LIGHT
    app = QApplication.instance()
    if not hasattr(app, 'menu_corners'):
        app.menu_corners = MenuCorners(app)
        app.installEventFilter(app.menu_corners)
    if app.property('p4Dark') == dark:
        return
    app.setProperty('p4Dark', dark)
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    palette = QPalette()
    for role, name in {
        QPalette.Window: 'window', QPalette.WindowText: 'ink', QPalette.Base: 'field',
        QPalette.AlternateBase: 'side', QPalette.Text: 'ink', QPalette.Button: 'field',
        QPalette.ButtonText: 'text', QPalette.ToolTipBase: 'field', QPalette.ToolTipText: 'ink',
        QPalette.Link: 'accent', QPalette.LinkVisited: 'accent', QPalette.PlaceholderText: 'muted',
        QPalette.Highlight: 'highlight', QPalette.HighlightedText: 'highlightText', QPalette.Accent: 'focus',
        QPalette.Light: 'border', QPalette.Mid: 'border', QPalette.Dark: 'line', QPalette.Shadow: 'canvas',
    }.items():
        palette.setColor(role, QColor(tone(name)))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor(tone('disabled')))
    app.setPalette(palette)
    app.setStyleSheet(STYLE.substitute(_colors, checkIcon=Path(__file__).with_name('check.svg').as_posix()))


STYLE = Template('''
QMainWindow, QDialog, QMessageBox, QWidget#main { background:$window; color:$ink; }
QWidget#side { background:$side; }
QSplitter::handle:horizontal { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 $side,stop:0.42 $side,stop:0.43 $line,stop:0.57 $line,stop:0.58 $window,stop:1 $window); }
QSplitter::handle:horizontal:hover, QSplitter::handle:horizontal:pressed { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 $side,stop:0.31 $side,stop:0.32 $focus,stop:0.68 $focus,stop:0.69 $window,stop:1 $window); }
QFrame#rule { background:$line; }
QLabel { color:$text; background:transparent; }
QLabel[tone="ink"] { color:$ink; }
QLabel[tone="muted"] { color:$muted; }
QLabel[tone="accent"] { color:$accent; }
QLabel[tone="ok"] { color:$ok; font-weight:600; }
QLabel[tone="dangerText"] { color:$dangerText; }
QLabel#p4tag { background:$selected; color:$accent; border-radius:4px; padding:2px 6px; }
QLabel#preview { background:$canvas; color:$muted; border-radius:9px; }
QPushButton { color:$text; padding:0 12px; border:1px solid $border; border-radius:7px; background:$field; }
QPushButton:hover { color:$accent; border-color:$focus; background:$hover; }
QPushButton:pressed { background:$selected; }
QPushButton:disabled { color:$disabled; background:transparent; }
QPushButton#primary, QPushButton#danger { color:$primaryText; background:$primary; border:0; padding:0 18px; font-weight:600; }
QPushButton#primary:hover { background:$primaryHover; }
QPushButton#primary:pressed { background:$primaryPressed; }
QPushButton#primary:disabled, QPushButton#danger:disabled { background:$segment; color:$disabled; }
QPushButton#danger { color:$dangerInk; background:$danger; }
QPushButton#danger:hover { background:$dangerHover; }
QPushButton#flat, QPushButton#active, QPushButton#segment { background:transparent; border:none; padding:0 7px; }
QPushButton#flat:hover, QPushButton#segment:hover, QPushButton#flat:focus { background:$hover; }
QPushButton#active, QPushButton#flat:checked { color:$accent; background:$selected; font-weight:600; }
QPushButton#flat:disabled { background:transparent; color:$disabled; }
QSlider::groove:horizontal { background:$border; border-radius:2px; height:4px; }
QSlider::sub-page:horizontal { background:$focus; border-radius:2px; }
QSlider::handle:horizontal { background:$field; border:2px solid $focus; width:9px; margin:-5px 0; border-radius:6px; }
QWidget#segments { background:$segment; border-radius:8px; }
QPushButton#segment { color:$muted; }
QPushButton#segment:checked { color:$accent; background:$activeTab; border:1px solid $line; font-weight:600; }
QTreeWidget, QListWidget, QTableWidget { color:$text; background:transparent; outline:0; border:0; }
QTreeWidget::item { height:34px; padding:0 3px; }
QLineEdit, QComboBox, QPlainTextEdit, QTextEdit { border:1px solid $border; background:$field; padding:6px 9px; color:$ink; border-radius:7px; min-height:20px; selection-background-color:$highlight; selection-color:$highlightText; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus { border:1px solid $focus; }
QLineEdit#search { background:$side; border-color:$line; }
QLineEdit#search:focus { background:$field; border-color:$focus; }
QComboBox { padding:7px 28px 7px 10px; border:none; background:$side; }
QComboBox:hover, QComboBox:focus { background:$hover; }
QTableWidget QComboBox { background:$canvas; }
QTableWidget QComboBox:hover, QTableWidget QComboBox:focus { background:$hover; }
QComboBox QLineEdit { padding:0; border:none; background:transparent; }
QComboBox::drop-down { border:none; background:transparent; width:28px; }
QComboBox::down-arrow { image:none; width:0; height:0; }
QComboBox QAbstractItemView, QTableWidget, QListWidget#results { color:$text; border:1px solid $border; border-radius:7px; background:$field; gridline-color:$line; selection-color:$accent; selection-background-color:$selected; outline:none; }
QHeaderView, QTableCornerButton::section { background:$side; border:none; }
QHeaderView::section { background:$side; border:0; color:$muted; padding:7px; text-align:left; }
QTableWidget::item, QListWidget#results::item { padding:5px; }
QMenu { background:$field; border:1px solid $border; border-radius:8px; padding:5px; color:$ink; }
QMenu::item { padding:8px 20px; border-radius:5px; }
QMenu::item:selected { background:$selected; color:$accent; }
QMenu::item:disabled { color:$disabled; }
QMenu::separator { background:$line; height:1px; margin:4px 8px; }
QScrollBar:vertical { background:transparent; width:10px; margin:0; }
QScrollBar::handle:vertical { background:$scroll; min-height:28px; border-radius:4px; margin:0 1px; }
QScrollBar::handle:vertical:hover { background:$muted; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
QProgressBar { border:none; background:$line; } QProgressBar::chunk { background:$focus; }
QCheckBox { color:$text; spacing:7px; } QCheckBox::indicator { width:16px; height:16px; }
QCheckBox:checked { color:$accent; }
QCheckBox::indicator:checked, QListWidget#results::indicator:checked { image:url("$checkIcon"); background:$highlight; border:1px solid $accent; border-radius:3px; }
QCheckBox::indicator:unchecked, QListWidget#results::indicator:unchecked { background:$field; border:1px solid $muted; border-radius:3px; }
QCheckBox::indicator:unchecked:hover, QListWidget#results::indicator:unchecked:hover { border:1px solid $focus; background:$selected; }
QCheckBox::indicator:unchecked:disabled { border-color:$border; background:$segment; }
QCheckBox:disabled, QLineEdit:disabled, QComboBox:disabled, QLabel:disabled { color:$disabled; }
QToolTip { background:$field; color:$ink; border:1px solid $border; padding:4px; }
''')
