"""Small original vector set, drawn at device-independent sizes."""
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QLabel, QPushButton, QFrame, QHBoxLayout, QVBoxLayout, QComboBox,
                               QPlainTextEdit)
from PySide6.QtCore import Signal

PATHS = {
    "overlay": "M3 5h18v14H3zM12 10h9v9h-9z",
    "mini": "M3 10V5q0-2 2-2h14q2 0 2 2v3M3 14v5q0 2 2 2h3"
            "M7 7l5 5m-5 0h5V7M21 17a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
    "resize": "M5 19L19 5M12 19l7-7",
    "down": "M5 9l7 7 7-7",
    "history": "M3 4h18v16H3zM9 4v16",
    "new": "M3 12h18M12 3v18",
    "small": "M4 10h6V4m10 10h-6v6M4 4l6 6m10 10-6-6",
    "large": "M4 10V4h6m10 10v6h-6M4 4l6 6m10 10-6-6",
    "settings": "M3 6h10m5 0h3M3 12h3m5 0h10M3 18h10m5 0h3"
                "M18 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0"
                "M11 12a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0"
                "M18 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0",
    "pin": "M9 3h11v3h-2l-1 6 3 3H5l3-3 3-6H9zM12 15l-3 6",
    "screen": "M4 4h16q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V6q0-2 2-2M12 17v4m-5 0h10",
    "region": "M3 8V3h5m8 0h5v5m0 8v5h-5m-8 0H3v-5M9 12h6m-3-3v6",
    "copy": "M9 8h10q2 0 2 2v10q0 1-2 1H9q-1 0-1-1V9q0-1 1-1M15 5V3H3v12h2",
    "send": "M12 20V4M5 11l7-7 7 7",
    "close": "M5 5l14 14M19 5 5 19",
    "stop": "M5 5h14v14H5z",
    "lock": "M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2M7 10V8a5 5 0 1 1 10 0v2M12 14v3",
    "key": "M10 14a6 6 0 1 0 0-8 6 6 0 0 0 0 8L3 21H1v-4l7-7M15 8h.5",
    "next": "M3 12h18m-7-7 7 7-7 7",
    "chat": "M5 4h14q2 0 2 2v10q0 2-2 2H9l-6 4V6q0-2 2-2M8 9h8m-8 4h5",
}


def art(name, color, size=18):
    if name == "logo":
        body = ('<rect width="24" height="24" rx="7" fill="#5056dc"/>'
                '<path d="M6 8v5a5 5 0 0 0 10 0V6m-4 4 4-4 4 4" '
                'stroke="white" stroke-width="2.1"/>')
    else:
        body = f'<path d="{PATHS[name]}" stroke="{color}" stroke-width="1.8"/>'
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           'stroke-linecap="round" stroke-linejoin="round">' + body + '</svg>')
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pm.setDevicePixelRatio(2)
    return pm


def button(text, icon, action, kind="", tip=""):
    b = QPushButton(text)
    b.setObjectName(kind)
    b.glyph = icon
    b.setIconSize(QSize(18, 18))
    b.setCursor(Qt.PointingHandCursor)
    b.setToolTip(tip or text)
    b.setAccessibleName(tip or text)
    b.clicked.connect(action)
    return b


def label(text, kind="muted", wrap=False):
    widget = QLabel(text)
    widget.setObjectName(kind)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(wrap)
    return widget


def panel(kind="", row=False, margin=0, gap=10):
    frame = QFrame()
    frame.setObjectName(kind)
    layout = (QHBoxLayout if row else QVBoxLayout)(frame)
    layout.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    layout.setSpacing(gap)
    return frame, layout


def paint_icons(window, dark):
    for b in window.findChildren(QPushButton):
        if getattr(b, "glyph", ""):
            color = "#ffffff" if b.objectName() == "primary" else ("#c7cef1" if dark else "#4b5274")
            b.setIcon(QIcon(art(b.glyph, color)))


def style(dark):
    bg, paper, ink, sub, edge, tint, accent, good = (
        ("#141622", "#1e2132", "#f3f5ff", "#b4b9d1", "#363a50", "#2f3354", "#bdc0ff", "#6fe4c2")
        if dark else
        ("#f5f6fb", "#ffffff", "#191e36", "#5b637d", "#dfe2ee", "#eceeff", "#494dc3", "#08785d"))
    return f"""
    QWidget {{color:{ink}; font-size:14px; background:transparent;}}
    QMainWindow, QDialog, QFrame#base {{background:{bg};}}
    QFrame#bar {{background:{paper};border-bottom:1px solid {edge};}}
    QFrame#card {{background:{paper}; border:1px solid {edge};border-radius:18px;}}
    QFrame#tint {{background:{tint}; border-radius:12px;}}
    QLabel#brand {{font-size:18px;font-weight:700;}}
    QLabel#heading {{font-size:25px;font-weight:700;}}
    QLabel#title {{font-weight:600;}}
    QLabel#muted, QLabel#notice {{color:{sub};font-size:13px;}}
    QLabel#footer {{color:{sub};font-size:12px;}}
    QLabel#good {{color:{good};font-size:13px;font-weight:600;}}
    QLabel#error {{color:{'#ffab99' if dark else '#b33334'};font-size:13px;}}
    QLabel#badge {{background:{tint};color:{accent};padding:6px 10px;border-radius:8px;font-size:12px;}}
    QPushButton {{padding:8px 11px;border:none;border-radius:9px;font-weight:600;}}
    QPushButton:hover, QPushButton:checked, QPushButton#light {{background:{tint};color:{accent};}}
    QPushButton#light:hover {{background:{edge};}}
    QPushButton:focus {{border:1px solid {accent};padding:7px 10px;}}
    QPushButton#primary {{background:#5056dc;color:white;padding:10px 16px;}}
    QPushButton#primary:hover {{background:#4045c0;}}
    QPushButton:disabled {{color:{sub};}}
    QPushButton#primary:disabled {{background:{edge};color:{sub};}}
    QLineEdit,QComboBox,QKeySequenceEdit {{background:{paper};border:1px solid {edge};
        border-radius:9px;padding:9px 12px;selection-background-color:#5056dc;selection-color:white;}}
    QLineEdit:focus,QComboBox:focus {{border:1px solid #7376ef;}}
    ShortcutRecorder:focus {{background:{tint};color:{accent};border:2px solid #7376ef;padding:8px 11px;}}
    QComboBox::drop-down {{border:none;width:30px;}}
    QComboBox QAbstractItemView,QToolTip {{background:{paper};color:{ink};padding:5px;
        border:1px solid {edge};selection-background-color:#5056dc;selection-color:white;}}
    QTextBrowser, QPlainTextEdit {{border:none;selection-background-color:#5056dc;selection-color:white;}}
    QPlainTextEdit#diagnostics {{background:{bg};border:1px solid {edge};border-radius:9px;
        padding:10px;font-family:Consolas,Menlo,monospace;font-size:12px;}}
    QLabel#speaker {{color:{accent};font-weight:700;padding-top:6px;}}
    QPlainTextEdit#source {{font-family:Consolas,Menlo,monospace;font-size:13px;}}
    QListWidget {{border:none;background:{paper};}}
    QListWidget::item {{padding:6px;}}
    QListWidget::item:selected {{background:{tint};color:{accent};}}
    QScrollBar:vertical {{width:10px;background:transparent;}}
    QScrollBar:horizontal {{height:10px;background:transparent;}}
    QScrollBar::handle:horizontal {{background:{sub};border-radius:4px;min-width:30px;}}
    QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {{width:0;}}
    QScrollBar::add-page,QScrollBar::sub-page {{background:transparent;}}
    QScrollBar::handle:vertical {{background:{sub};border-radius:4px;min-height:30px;}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {{height:0;}}
    QTabWidget::pane {{background:{paper};border:1px solid {edge};border-radius:8px;}}
    QTabBar::tab {{padding:11px 15px;border:0;background:{bg};}}
    QTabBar::tab:selected {{background:{tint};color:{accent};}}
    QCheckBox {{spacing:10px;}}
    """


class Selector(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.drawPixmap(self.width() - 24, (self.height() - 16) // 2,
                           art("down", "#858aaa", 16))


class Composer(QPlainTextEdit):
    submitted = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers():
            self.submitted.emit()
        else:
            super().keyPressEvent(event)
