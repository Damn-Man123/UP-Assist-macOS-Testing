"""Window presentation only. The main window always owns the live workspace."""
import json
from functools import partial

from PySide6.QtCore import QEvent, QIODevice, QObject, QPoint, QRect, QSaveFile, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QIcon, QPainter
from PySide6.QtWidgets import QApplication, QMenu, QPushButton, QSizeGrip, QSizePolicy, QSystemTrayIcon

from .design import art, button, label
from . import macos_native
from .diagnostics import log
from .system import MAC, REMEMBER, VIEWS, shortcut_label


def set_dock_visible(visible):
    """Keep Cocoa windows activatable even without a Dock icon."""
    if not MAC or QApplication.platformName() != "cocoa":
        return True
    try:
        result = macos_native.set_dock_visible(visible)
    except Exception:
        result = False
    log("dock_policy", visible=bool(visible), applied=bool(result))
    return bool(result)


def fit(rect, screens, minimum=QSize(1, 1)):
    """Choose the greatest overlap in logical pixels, falling back to the primary."""
    def area(screen):
        overlap = rect.intersected(screen)
        return overlap.width() * overlap.height()

    bounds = max(screens, key=area)
    size = rect.size().expandedTo(minimum).boundedTo(bounds.size())
    x = max(bounds.left(), min(rect.x(), bounds.right() + 1 - size.width()))
    y = max(bounds.top(), min(rect.y(), bounds.bottom() + 1 - size.height()))
    return QRect(QPoint(x, y), size)


def read_positions(path):
    positions = {}
    last = "Desktop"
    try:
        data = json.loads(path.read_text("utf-8"))
        if data.get("last") in VIEWS:
            last = data["last"]
        for mode in VIEWS:
            box = data.get(mode)
            if (isinstance(box, list) and len(box) == 4 and
                    all(type(n) is int and abs(n) < 1000000 for n in box)
                    and min(box[2:]) > 0):
                positions[mode] = QRect(*box)
    except (OSError, ValueError, AttributeError):
        pass
    return last, positions


class Grip(QSizeGrip):
    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.drawPixmap(2, 2, art("resize", "#858aaa", 16))


class Mini(QPushButton):
    def __init__(self, views):
        super().__init__()
        self.views = views
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            (Qt.Window if MAC else Qt.Tool))
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("UP Assist")
        self.setAccessibleName("Open Overlay")
        self.setToolTip("Open Overlay")
        self.setFixedSize(56, 56)
        self.setIcon(QIcon(art("logo", "", 56)))
        self.setIconSize(self.size())
        self.setStyleSheet("QPushButton { border:0; background:transparent; padding:0; }")
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(partial(views.switch, "Overlay"))
        self.press = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.press = event.globalPosition().toPoint()
            self.origin = self.pos()
            self.dragged = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.press is not None:
            delta = event.globalPosition().toPoint() - self.press
            if self.dragged or delta.manhattanLength() >= QApplication.startDragDistance():
                self.dragged = True
                self.move(self.origin + delta)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.press is not None:
            self.mouseMoveEvent(event)
            self.press = None
            if self.dragged:
                self.setDown(False)
                self.views.recover()
                return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        self.views.mini_menu.popup(event.globalPos())

    def closeEvent(self, event):
        event.ignore()
        self.views.hide()


class Views(QObject):
    def __init__(self, window, bar, row, footer):
        super().__init__(window)
        self.w = window
        self.bar, self.footer = bar, footer
        self.mode = "Desktop"
        self.background = self.passthrough = self.hidden = False
        self.refit = False
        self.tray = self.mini = self.drag = None
        self.desktop_size = window.size()
        self.path = window.prefs.path.with_suffix(".windows.json")
        self.last, self.positions = read_positions(self.path)
        self.overlay = button("", "overlay", partial(self.switch, "Overlay"), tip="Overlay Mode")
        row.insertWidget(row.indexOf(window.pin), self.overlay)
        # Keep the original narrow desktop width while retaining normal button hints.
        for control in (window.library, window.mini, window.pin, window.settings):
            control.setMinimumWidth(34)
        self.overlay.setMinimumWidth(36)
        self.desktop = button("", "screen", partial(self.switch, "Desktop"), tip="Desktop Mode")
        self.shrink = button("", "mini", partial(self.switch, "Mini"), tip="Collapse to Mini Mode")
        self.dismiss = button("", "close", self.hide, tip="Hide UP Assist")
        for b in (self.desktop, self.shrink, self.dismiss):
            row.addWidget(b)
            b.hide()
        self.indicator = label("", "badge")
        self.indicator.setAlignment(Qt.AlignCenter)
        self.indicator.hide()
        window.centralWidget().layout().insertWidget(1, self.indicator)
        self.body_policy = window.body.sizePolicy()
        self.grip = Grip(window)
        self.grip.setFixedSize(20, 20)
        self.grip.setToolTip("Resize overlay")
        self.grip.hide()
        self.overlay.setContextMenuPolicy(Qt.CustomContextMenu)
        self.overlay.customContextMenuRequested.connect(self.popup)
        bar.installEventFilter(self)
        window.installEventFilter(self)
        self.recheck = QTimer(self)
        self.recheck.setSingleShot(True)
        self.recheck.timeout.connect(self.recover)
        self.safety = QTimer(self)
        self.safety.setInterval(5000)
        self.safety.timeout.connect(self.check_access)
        self.native_timer = QTimer(self)
        self.native_timer.setSingleShot(True)
        self.native_timer.setInterval(0)
        self.native_timer.timeout.connect(self.apply_native)
        self.space_observer = None
        self.native_ok = True

    def start(self):
        if self.background or self.w.closing:
            return
        self.background = True
        app = QApplication.instance()
        self.mini = Mini(self)
        self.mini_menu = QMenu()
        self.tray_menu = QMenu()
        for menu, items in (
                (self.mini_menu, [("Open Overlay", "Overlay"), ("Open Desktop", "Desktop")]),
                (self.tray_menu, [(v + " Mode", v) for v in VIEWS])):
            if menu is self.tray_menu:
                menu.addAction("Open UP Assist", self.w.restore)
                menu.addSeparator()
            for title, mode in items:
                menu.addAction(title, partial(self.switch, mode))
            menu.addSeparator()
            menu.addAction("Settings", self.w.open_settings)
            if menu is self.mini_menu:
                menu.addAction("Hide", self.hide)
            menu.addAction("Quit", self.w.quit_app)
            if MAC:
                for action in menu.actions():
                    action.setMenuRole(QAction.NoRole)
        self.tray = QSystemTrayIcon(self)
        self.tray.setToolTip("UP Assist")
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.activated)
        app.screenRemoved.connect(self.screen_change)
        app.screenAdded.connect(self.watch)
        for screen in app.screens():
            self.watch(screen)
        app.applicationStateChanged.connect(self.app_state)
        if MAC and self.space_observer is None:
            self.space_observer = macos_native.observe_space_changes(self.space_changed)
        mode = self.w.prefs.startup_mode
        self.switch(self.last if mode == REMEMBER else mode, initial=True)
        if not self.available():
            self.w.notice("Tray unavailable. Hide minimizes the window. Right-click Overlay Mode to quit.")

    def popup(self, point):
        if self.tray:
            self.tray_menu.popup(self.overlay.mapToGlobal(point))

    def activated(self, reason):
        if not MAC and reason == QSystemTrayIcon.Trigger:
            self.w.restore()

    def app_state(self, state):
        if state == Qt.ApplicationActive and not self.w.closing:
            self.check_access()
            self.apply_native()
            if hasattr(self.w, "refresh_shortcut_permission"):
                self.w.refresh_shortcut_permission()
        if MAC and not self.w.closing:
            self.schedule_native()

    def schedule_native(self):
        if MAC and QApplication.platformName() == "cocoa":
            self.native_timer.start()

    def apply_native(self, reset=False):
        if not MAC or QApplication.platformName() != "cocoa":
            return
        widget = self.active
        if widget is None or (not reset and not widget.isVisible()):
            return
        mode = "Desktop" if reset else self.mode
        ok = macos_native.apply_window(widget, mode, False if reset else self.w.prefs.pin)
        self.native_ok = bool(ok)
        log("native_window", mode=mode, applied=bool(ok), reset=bool(reset))

    def space_changed(self):
        if self.w.closing:
            return
        self.apply_native()
        self.screen_change()

    def available(self):
        # An intentionally hidden icon can still be used for recovery.
        return bool(self.tray and self.tray.isSystemTrayAvailable())

    def sync_tray(self):
        if self.background:
            visible = self.hidden or self.mode == "Desktop" or self.passthrough
            # Qt on Windows initializes the native tray handler on setIcon,
            # even before show(). Keep floating launches completely tray-free.
            if visible and self.tray.icon().isNull():
                self.tray.setIcon(self.w.windowIcon())
            self.tray.setVisible(visible)

    def recovery_ready(self):
        return self.available() and self.tray.isVisible()

    def recovery_key(self):
        combo = self.w.prefs.keys[3]
        return combo if combo and self.w.shortcuts.actions.get(combo) == 3 else ""

    def check_access(self):
        if self.w.closing or self.w.capturing:
            return
        if (self.passthrough and not self.recovery_key()) or (
                (self.hidden or self.passthrough) and not self.recovery_ready()):
            self.w.restore()

    def set_passthrough(self, enabled):
        enabled = bool(enabled and self.mode == "Overlay" and not self.hidden
                       and self.available() and self.recovery_key())
        if self.passthrough == enabled:
            return
        w = self.w
        self.passthrough = enabled
        if enabled:
            self.sync_tray()
            if not self.recovery_ready():
                self.passthrough = False
                self.sync_tray()
                return
        pos, visible = w.pos(), w.isVisible()
        self.indicator.setText("Click-through on   /   " + shortcut_label(w.prefs.keys[3]) + " to restore")
        self.indicator.setVisible(enabled)
        w.setWindowFlag(Qt.WindowTransparentForInput, enabled)
        w.move(pos)
        if visible:
            w.show()
        self.schedule_native()
        if enabled:
            self.safety.start()
        else:
            self.safety.stop()
            self.sync_tray()

    def watch(self, screen):
        screen.availableGeometryChanged.connect(self.screen_change)
        screen.geometryChanged.connect(self.screen_change)
        screen.logicalDotsPerInchChanged.connect(self.screen_change)
        self.screen_change()

    def screen_change(self, *_):
        if not self.w.closing:
            self.refit = True
            self.recheck.start(120)

    @property
    def active(self):
        return self.mini if self.mode == "Mini" else self.w

    def bounds(self, widget):
        # QWidget.move uses the outer frame origin, resize uses client dimensions.
        handle = widget.windowHandle()
        margins = handle.frameMargins() if handle else None
        dx = margins.left() + margins.right() if margins else 0
        dy = margins.top() + margins.bottom() if margins else 0
        return [s.availableGeometry().adjusted(0, 0, -dx, -dy)
                for s in QApplication.screens()]

    def place(self, rect):
        widget = self.active
        screens = self.bounds(widget)
        if not screens:
            return
        target = fit(rect, screens, widget.minimumSize())
        widget.resize(target.size())
        if widget.isVisible():
            if widget.windowHandle().framePosition() != target.topLeft():
                widget.windowHandle().setFramePosition(target.topLeft())
        else:
            widget.move(target.topLeft())

    def recover(self):
        widget = self.active
        if (not self.w.closing and widget.isVisible() and not widget.isMinimized()
                and not widget.isMaximized() and not widget.isFullScreen()):
            self.place(QRect(widget.windowHandle().framePosition(), widget.size()))
            self.refit = False

    def remember(self):
        widget = self.active
        if not widget.isMinimized() and not widget.isMaximized() and not widget.isFullScreen():
            size = self.w.old_size if self.mode == "Desktop" and self.w.compact else widget.size()
            pos = widget.windowHandle().framePosition() if widget.windowHandle() else widget.pos()
            self.positions[self.mode] = QRect(pos, size)

    def default(self):
        area = QApplication.primaryScreen().availableGeometry()
        if self.mode == "Desktop":
            rect = QRect(QPoint(), self.desktop_size)
            rect.moveCenter(area.center())
            return rect
        size = self.mini.size() if self.mode == "Mini" else QSize(440, 610)
        return QRect(area.right() - size.width() - 23, area.center().y() - size.height() // 2,
                     size.width(), size.height())

    def reset(self):
        self.positions.clear()
        self.active.showNormal()
        self.place(self.default())

    def eventFilter(self, obj, event):
        if self.mode == "Overlay":
            kind = event.type()
            if obj is self.w and kind == QEvent.LayoutRequest:
                # Make space for attachments, errors and response controls.
                minimum = self.w.minimumSizeHint().expandedTo(QSize(400, 500))
                if minimum != self.w.minimumSize():
                    self.w.setMinimumSize(minimum)
                    self.recheck.start(0)
            if obj is self.w and kind == QEvent.Resize:
                self.grip.move(self.w.width() - self.grip.width(), self.w.height() - self.grip.height())
            if obj is self.bar:
                if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                    self.drag = event.globalPosition().toPoint() - self.w.windowHandle().framePosition()
                    return True
                if kind == QEvent.MouseMove and self.drag is not None and event.buttons() & Qt.LeftButton:
                    self.w.windowHandle().setFramePosition(event.globalPosition().toPoint() - self.drag)
                    return True
                if kind == QEvent.MouseButtonRelease:
                    self.drag = None
                    self.recover()
        return False

    def layout(self):
        w = self.w
        overlay = self.mode == "Overlay"
        chat = w.pages.currentWidget() is w.chat
        self.bar.setCursor(Qt.SizeAllCursor if overlay else Qt.ArrowCursor)
        self.bar.layout().setContentsMargins(*((12, 5, 6, 5) if overlay else (18, 12, 14, 12)))
        for control in (self.overlay, w.pin, self.footer):
            control.setVisible(not overlay)
        for control in (self.desktop, self.shrink, self.dismiss, self.grip):
            control.setVisible(overlay)
        self.grip.raise_()
        for control in (w.mini, w.new, w.library):
            control.setVisible(chat and not overlay)
        w.full.setText("" if overlay else "Screen")
        w.region.setText("" if overlay else "Region")
        w.copy.setText("" if overlay else "Copy")
        w.editor.setFixedHeight(48 if overlay else 70)
        content = w.body.parentWidget().layout()
        content.setSpacing(5 if overlay else 9)
        content.setContentsMargins(*((12, 7, 12, 3) if overlay else (16, 13, 16, 4)))
        w.body.setSizePolicy(QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
                             if overlay else self.body_policy)
        w.body.setMinimumHeight(70 if overlay else 0)
        w.status.setMinimumHeight(28 if overlay else 45)
        w.form_card.setMinimumWidth(340 if overlay else 375)
        w.setMinimumSize(400 if overlay else 0, 500 if overlay else 0)
        # Change type while hidden. Windows tool windows omit the taskbar
        # button but can still take focus. Cocoa uses an ordinary window.
        flags = w.windowFlags() & ~(Qt.WindowType_Mask | Qt.FramelessWindowHint |
                                    Qt.WindowStaysOnTopHint)
        flags |= Qt.Tool if overlay and not MAC else Qt.Window
        if overlay:
            flags |= Qt.FramelessWindowHint
        if overlay or w.prefs.pin:
            flags |= Qt.WindowStaysOnTopHint
        w.setWindowFlags(flags)
        w.setWindowOpacity(w.prefs.opacity / 100 if overlay else 1)
        w.layout().activate()
        self.schedule_native()

    def switch(self, mode, checked=False, *, initial=False):
        w = self.w
        if w.closing or w.capturing or QApplication.activeModalWidget() or mode not in VIEWS:
            return
        if not initial and mode == self.mode:
            w.restore()
            return
        if not initial:
            self.remember()
        self.set_passthrough(False)
        self.active.hide()
        if w.compact:
            w.toggle_size()
        if self.mode == "Desktop":
            self.sidebar_open = not w.sidebar.isHidden()
            w.sidebar.hide()
        self.mode = mode
        if mode != "Mini":
            w.setWindowState(Qt.WindowNoState)
            if mode == "Desktop" and self.sidebar_open:
                w.sidebar.show()
            if not initial or mode == "Overlay":
                self.layout()
        target = None
        if not initial or mode in self.positions or mode != "Desktop":
            target = self.positions.get(mode, self.default())
            self.place(target)
        self.show(target)

    def hide(self):
        if self.w.closing or self.w.capturing:
            return
        # Install the recovery icon before removing the last interactive window.
        self.hidden = True
        self.sync_tray()
        self.set_passthrough(False)
        if self.background and not self.recovery_ready():
            self.hidden = False
            if self.mode != "Desktop":
                self.switch("Desktop")
            self.w.showMinimized()
            return
        self.active.hide()
        self.apply_native(reset=True)
        if self.background:
            set_dock_visible(False)
            self.safety.start()

    def show(self, target=None):
        if self.w.closing or self.w.capturing:
            return
        self.hidden = False
        self.safety.stop()
        self.set_passthrough(False)
        widget = self.active
        if self.background and not set_dock_visible(self.mode == "Desktop"):
            self.w.notice("macOS could not change Dock visibility.", True)
        if widget.isMinimized():
            widget.setWindowState(widget.windowState() & ~Qt.WindowMinimized)
        widget.show()
        self.apply_native()
        self.schedule_native()
        self.sync_tray()
        # Native decoration margins change when switching frameless flags.
        if target is not None:
            self.place(target)
        elif self.refit or not any(
                s.availableGeometry().contains(QRect(widget.windowHandle().framePosition(), QSize(54, 28)))
                for s in QApplication.screens()):
            # Ordinary hide/show preserves a user-positioned, reachable window.
            self.recover()
        widget.raise_()
        widget.activateWindow()
        if widget is self.w:
            (widget.editor if widget.pages.currentWidget() is widget.chat else widget.secret).setFocus()

    def stop(self):
        self.safety.stop()
        self.recheck.stop()
        self.native_timer.stop()
        if self.space_observer is not None:
            macos_native.unobserve_space_changes(self.space_observer)
            self.space_observer = None
        if not self.background:
            return
        self.remember()
        self.tray.hide()
        self.tray.activated.disconnect(self.activated)
        self.tray.setContextMenu(None)
        self.mini.hide()
        for widget in (self.tray_menu, self.mini_menu, self.mini, self.tray):
            widget.deleteLater()
        self.background = False
        # Store only geometry in a sidecar. Closing never rewrites an old profile.
        values = {mode: rect.getRect() for mode, rect in self.positions.items()}
        data = json.dumps(dict(values, last=self.mode)).encode()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            file = QSaveFile(str(self.path))
            if file.open(QIODevice.WriteOnly) and file.write(data) == len(data):
                file.commit()
        except OSError:
            pass
