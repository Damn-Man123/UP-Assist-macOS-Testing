"""Focused shortcut recording and OS registrations for specific combinations only."""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLineEdit

from .providers import Problem
from .system import MAC, MODS, check_reserved, normalize, normalize_combo, shortcut_label


MODIFIER_KEYS = {
    Qt.Key_Control: "Cmd" if MAC else "Ctrl",
    Qt.Key_Meta: "Ctrl" if MAC else "Win",
    Qt.Key_Shift: "Shift", Qt.Key_Alt: "Alt",
}
MODIFIER_FLAGS = {
    Qt.ControlModifier: MODIFIER_KEYS[Qt.Key_Control],
    Qt.MetaModifier: MODIFIER_KEYS[Qt.Key_Meta],
    Qt.ShiftModifier: "Shift", Qt.AltModifier: "Alt",
}
SPECIAL_KEYS = {
    Qt.Key_Left: "Left", Qt.Key_Right: "Right", Qt.Key_Up: "Up",
    Qt.Key_Down: "Down", Qt.Key_Space: "Space",
    **{Qt.Key_F1 + i: f"F{i+1}" for i in range(12)},
}
WIN_KEYS = {
    "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "Space": 0x20,
    **{f"F{i+1}": 0x70 + i for i in range(12)},
    **{c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
}
WIN_MODS = {"Alt": 1, "Ctrl": 2, "Shift": 4, "Win": 8}
MAC_KEYS = {
    **dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
               [0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6])),
    **dict(zip("0123456789", [29, 18, 19, 20, 21, 23, 22, 26, 28, 25])),
    **{f"F{i+1}": n for i, n in enumerate([122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111])},
    "Space": 49, "Left": 123, "Right": 124, "Down": 125, "Up": 126,
}
MAC_MODS = {"Cmd": 256, "Shift": 512, "Alt": 2048, "Ctrl": 4096}
MAC_QUARTZ_MODS = {"Cmd": 0x100000, "Shift": 0x20000, "Alt": 0x80000, "Ctrl": 0x40000}
MAC_QUARTZ_MASK = sum(MAC_QUARTZ_MODS.values())


def mac_quartz_flags(combo):
    *mods, key = combo.split("+")
    return MAC_KEYS[key], sum(MAC_QUARTZ_MODS[m] for m in mods)


def key_name(event):
    key = event.key()
    if key in SPECIAL_KEYS:
        return SPECIAL_KEYS[key]
    # Shift+digit may arrive as punctuation. Never read event.text().
    native = event.nativeVirtualKey()
    if MAC and native:
        return next((name for name, code in MAC_KEYS.items() if code == native), None)
    if Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
        return chr(key)
    if not MAC and (48 <= native <= 57 or 65 <= native <= 90):
        return chr(native)
    return None


class ShortcutRecorder(QLineEdit):
    changed = Signal()
    invalid = Signal(str)

    def __init__(self, title, combo):
        super().__init__()
        self.setAccessibleName(title)
        self.setReadOnly(True)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.setAcceptDrops(False)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.recording = False
        self.held = set()
        self.primary = None
        self.chord = ""
        self.release_timer = QTimer(self)
        self.release_timer.setInterval(25)
        self.release_timer.timeout.connect(self.check_release)
        self.assign(combo)

    def assign(self, combo):
        self.release_timer.stop()
        self.recording = False
        self.held.clear()
        self.primary = None
        self.chord = ""
        self.combo = combo
        self.setText(shortcut_label(combo))
        self.setToolTip(combo.replace("Alt", "Option").replace("Cmd", "Command").replace(
            "Ctrl", "Control") if MAC and combo else self.text())
        if self.hasFocus():
            self.clearFocus()

    def begin(self):
        if self.hasFocus() and not self.recording:
            self.recording = True
            self.setText("Press your shortcut...")
            self.deselect()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self.begin()
        event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.MouseFocusReason):
            self.begin()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self.recording:
            self.assign(self.combo)

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and self.recording and self.hasFocus():
            event.accept()
            return True
        return super().event(event)

    def fail(self, message):
        self.assign(self.combo)
        self.invalid.emit(message)

    def keyPressEvent(self, event):
        event.accept()
        if not self.hasFocus() or not self.recording or event.isAutoRepeat():
            return
        code = event.key()
        if code == Qt.Key_Escape:
            self.assign(self.combo)
            self.changed.emit()
            return
        if code == Qt.Key_Backspace:
            self.assign("")
            self.changed.emit()
            return
        if code in MODIFIER_KEYS:
            self.held.add(MODIFIER_KEYS[code])
        else:
            main = key_name(event)
            if not main or (self.primary and self.primary != main):
                self.fail("Press one letter, number, function key, arrow or Space with modifiers.")
                return
            self.primary = main
        mods = self.held | {m for flag, m in MODIFIER_FLAGS.items() if event.modifiers() & flag}
        parts = [m for m in MODS if m in mods]
        if self.primary:
            parts.append(self.primary)
        self.chord = "+".join(parts)
        self.setText(shortcut_label(self.chord))

    def keyReleaseEvent(self, event):
        event.accept()
        if not self.hasFocus() or not self.recording or event.isAutoRepeat():
            return
        mod = MODIFIER_KEYS.get(event.key())
        if mod:
            self.held.discard(mod)
        elif self.primary and key_name(event) == self.primary:
            self.primary = None
        if not self.held and not self.primary:
            self.finish()

    def registered(self, combo, released=False):
        # The OS may consume the ordinary Qt key press for an existing binding.
        if not self.recording or not self.hasFocus():
            return
        if released:
            if self.chord == combo:
                self.finish()
            return
        self.chord = combo
        self.primary = combo.split("+")[-1]
        self.setText(shortcut_label(combo))
        if not MAC:
            self.release_timer.start()

    def check_release(self):
        # Windows posts WM_HOTKEY without a corresponding hotkey-up message.
        if not self.recording or not self.hasFocus():
            self.release_timer.stop()
            return
        if self.primary and not ctypes.windll.user32.GetKeyState(WIN_KEYS[self.primary]) & 0x8000:
            self.primary = None
        if not self.held and not self.primary:
            self.finish()

    def finish(self):
        try:
            combo = normalize_combo(self.chord)
        except ValueError as error:
            self.fail(str(error))
            return
        self.assign(combo)
        self.changed.emit()


class WindowsKeys(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.ids = {}
        self.user = ctypes.windll.user32
        QApplication.instance().installNativeEventFilter(self)

    def nativeEventFilter(self, kind, message):
        if bytes(kind).startswith(b"windows"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x312 and msg.wParam in self.ids:
                self.callback(self.ids[msg.wParam])
                return True, 0
        return False, 0

    def register(self, token, combo):
        *mods, key = combo.split("+")
        mask = 0x4000 | sum(WIN_MODS[m] for m in mods)  # MOD_NOREPEAT
        if not self.user.RegisterHotKey(None, token, mask, WIN_KEYS[key]):
            raise Problem(f"{shortcut_label(combo)} is unavailable. Choose a different shortcut.")
        self.ids[token] = combo

    def unregister(self, token):
        self.user.UnregisterHotKey(None, token)
        self.ids.pop(token)

    def close(self):
        QApplication.instance().removeNativeEventFilter(self)


class HotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("identifier", ctypes.c_uint32)]


class EventType(ctypes.Structure):
    _fields_ = [("event_class", ctypes.c_uint32), ("kind", ctypes.c_uint32)]


class MacEventTap:
    """Listen-only Quartz fallback for macOS versions where Carbon hotkeys fail.

    It observes only configured key-down/up events and modifier flags. No text,
    prompts or other keystrokes are read, stored, logged or transmitted."""
    def __init__(self, callback, quartz=None):
        self.callback = callback
        self._quartz = quartz
        self.bindings = {}
        self.by_key = {}
        self.by_token = {}
        self.pressed = {}
        self.tap = self.source = self._handler = None
        self.active = False
        self.permission = "unknown"

    @property
    def quartz(self):
        if self._quartz is None:
            import Quartz
            self._quartz = Quartz
        return self._quartz

    def _preflight(self):
        try:
            check = getattr(self.quartz, "CGPreflightListenEventAccess", None)
            return True if not callable(check) else bool(check())
        except Exception:
            return False

    def request(self):
        try:
            check = getattr(self.quartz, "CGRequestListenEventAccess", None)
            if callable(check) and not check():
                self.permission = "denied"
                return False
            granted = self._preflight()
            self.permission = "granted" if granted else "denied"
            return granted
        except Exception:
            self.permission = "unavailable"
            return False

    def update(self, ids):
        self.bindings = dict(ids)
        self.by_key = {}
        self.by_token = {}
        for token, combo in self.bindings.items():
            try:
                code, flags = mac_quartz_flags(combo)
            except (KeyError, ValueError):
                continue
            self.by_key.setdefault(code, []).append((flags, token))
            self.by_token[token] = combo
        self.pressed.clear()

    def start(self):
        if self.active:
            return True
        try:
            q = self.quartz
        except Exception:
            self.permission = "unavailable"
            return False
        if not self._preflight():
            self.permission = "denied"
            return False
        try:
            if self.tap is not None:
                q.CGEventTapEnable(self.tap, True)
                self.active = True
                self.permission = "granted"
                return True
            down = int(getattr(q, "kCGEventKeyDown", 10))
            up = int(getattr(q, "kCGEventKeyUp", 11))
            mask_fn = getattr(q, "CGEventMaskBit", None)
            mask = (mask_fn(down) | mask_fn(up)) if callable(mask_fn) else ((1 << down) | (1 << up))
            self._handler = self._handle
            tap = q.CGEventTapCreate(
                int(getattr(q, "kCGSessionEventTap", 1)),
                int(getattr(q, "kCGHeadInsertEventTap", 0)),
                int(getattr(q, "kCGEventTapOptionListenOnly", 1)),
                mask, self._handler, None)
            if not tap:
                self.permission = "denied"
                return False
            source = q.CFMachPortCreateRunLoopSource(None, tap, 0)
            q.CFRunLoopAddSource(q.CFRunLoopGetMain(), source, q.kCFRunLoopCommonModes)
            q.CGEventTapEnable(tap, True)
            self.tap, self.source = tap, source
            self.active = True
            self.permission = "granted"
            return True
        except Exception:
            self.tap = self.source = None
            self.active = False
            self.permission = "unavailable"
            return False

    def _handle(self, proxy, kind, event, refcon=None):
        try:
            q = self.quartz
            disabled = (getattr(q, "kCGEventTapDisabledByTimeout", 0xFFFFFFFE),
                        getattr(q, "kCGEventTapDisabledByUserInput", 0xFFFFFFFF))
            if kind in disabled:
                self.pressed.clear()
                try:
                    q.CGEventTapEnable(proxy if proxy is not None else self.tap, True)
                except Exception:
                    self.active = False
                return event
            down = getattr(q, "kCGEventKeyDown", 10)
            up = getattr(q, "kCGEventKeyUp", 11)
            if kind not in (down, up):
                return event
            keycode = int(q.CGEventGetIntegerValueField(
                event, getattr(q, "kCGKeyboardEventKeycode", 9)))
            if kind == down:
                if int(q.CGEventGetIntegerValueField(
                        event, getattr(q, "kCGKeyboardEventAutorepeat", 8))):
                    return event
                flags = int(q.CGEventGetFlags(event)) & MAC_QUARTZ_MASK
                for needed, token in self.by_key.get(keycode, ()):
                    if flags == needed:
                        if token not in self.pressed:
                            self.pressed[token] = keycode
                            self.callback(self.by_token[token], False)
                        break
            else:
                token = next((t for t, code in self.pressed.items() if code == keycode), None)
                if token is not None:
                    self.pressed.pop(token, None)
                    combo = self.by_token.get(token)
                    if combo is not None:
                        self.callback(combo, True)
        except Exception:
            pass
        return event

    def stop(self):
        self.active = False
        self.pressed.clear()
        if self.tap is None:
            return
        tap, source = self.tap, self.source
        self.tap = self.source = None
        try:
            q = self.quartz
            try:
                q.CGEventTapEnable(tap, False)
            except Exception:
                pass
            if source is not None:
                try:
                    q.CFRunLoopRemoveSource(
                        q.CFRunLoopGetMain(), source, q.kCFRunLoopCommonModes)
                except Exception:
                    pass
            invalidate = getattr(q, "CFMachPortInvalidate", None)
            if callable(invalidate):
                invalidate(tap)
        except Exception:
            pass


class MacKeys:
    """Native hotkeys: Carbon registration plus a listen-only Quartz fallback."""
    signature = int.from_bytes(b"UPAs", "big")

    def __init__(self, callback, *, carbon=None, quartz=None):
        self.callback = callback
        self.ids = {}
        self.refs = {}
        self.pressed = set()
        self.carbon_ok = False
        self.carbon_error = ""
        self.tap_permission_requested = False
        self.tap = MacEventTap(callback, quartz=quartz)
        try:
            self.lib = carbon or ctypes.CDLL(
                "/System/Library/Frameworks/Carbon.framework/Carbon")
            ptr, uint = ctypes.c_void_p, ctypes.c_uint32
            handler_type = ctypes.CFUNCTYPE(ctypes.c_int32, ptr, ptr, ptr)
            self.handler = handler_type(self._dispatch)
            self.handler_ref = ptr()
            self.lib.GetApplicationEventTarget.restype = ptr
            self.target = self.lib.GetApplicationEventTarget()
            self.lib.GetEventKind.argtypes = [ptr]
            self.lib.GetEventParameter.argtypes = [ptr, uint, uint, ptr, uint, ptr, ptr]
            self.lib.RegisterEventHotKey.argtypes = [uint, uint, HotKeyID, ptr, uint, ptr]
            self.lib.UnregisterEventHotKey.argtypes = [ptr]
            self.lib.InstallEventHandler.argtypes = [ptr, handler_type, uint, ptr, ptr, ptr]
            self.lib.RemoveEventHandler.argtypes = [ptr]
            keyboard = int.from_bytes(b"keyb", "big")
            events = (EventType * 2)(EventType(keyboard, 5), EventType(keyboard, 6))
            if self.lib.InstallEventHandler(self.target, self.handler, 2, events, None,
                                            ctypes.byref(self.handler_ref)):
                raise Problem("macOS could not start global shortcuts.")
            self.carbon_ok = True
        except Exception as exc:
            self.carbon_error = str(exc) if not isinstance(exc, Problem) else "Carbon unavailable"
            self.carbon_ok = False

    def _dispatch(self, next_handler, event, context):
        if self.tap.active:
            return 0
        hotkey = HotKeyID()
        status = self.lib.GetEventParameter(
            event, int.from_bytes(b"----", "big"), int.from_bytes(b"hkid", "big"),
            None, ctypes.sizeof(hotkey), None, ctypes.byref(hotkey))
        token = hotkey.identifier
        if status or hotkey.signature != self.signature or token not in self.ids:
            return -9874  # eventNotHandledErr
        released = self.lib.GetEventKind(event) == 6
        if released:
            self.pressed.discard(token)
        elif token in self.pressed:
            return 0
        else:
            self.pressed.add(token)
        self.callback(self.ids[token], released)
        return 0

    def register(self, token, combo):
        *mods, main = combo.split("+")
        if self.carbon_ok:
            ref = ctypes.c_void_p()
            mask = sum(MAC_MODS[m] for m in mods)
            if self.lib.RegisterEventHotKey(MAC_KEYS[main], mask, HotKeyID(self.signature, token),
                                            self.target, 0, ctypes.byref(ref)):
                raise Problem(f"{shortcut_label(combo)} is unavailable. Check macOS Keyboard Shortcuts.")
            self.refs[token] = ref
        self.ids[token] = combo

    def unregister(self, token):
        ref = self.refs.pop(token, None)
        if ref is not None and self.carbon_ok:
            self.lib.UnregisterEventHotKey(ref)
        self.pressed.discard(token)
        self.ids.pop(token, None)

    def ready(self):
        if not self.ids:
            self.tap.update({})
            self.tap.stop()
            self.tap.permission = "unknown"
            return
        self.tap.update(self.ids)
        if self.tap.active:
            return
        if self.tap._preflight():
            if self.tap.start():
                from .diagnostics import log
                log("shortcuts", backend="quartz_tap", registered=len(self.ids))

    def refresh(self):
        self.ready()
        return self.permission_status()

    def request_permission(self):
        if not self.ids:
            return self.permission_status()
        if self.tap.active:
            return "granted"
        if not self.tap_permission_requested:
            self.tap_permission_requested = True
            granted = self.tap.request()
            from .diagnostics import log
            log("shortcut_permission", requested=True, granted=bool(granted))
        self.ready()
        if not self.tap.active:
            if self.tap._preflight():
                self.tap.start()
            elif self.tap.permission != "unavailable":
                self.tap.permission = "denied"
        return self.permission_status()

    def permission_status(self):
        if self.tap.active or self.tap.permission == "granted":
            return "granted"
        if self.tap.permission in ("denied", "unavailable"):
            return self.tap.permission
        return "carbon" if self.carbon_ok else "unavailable"

    def close(self):
        self.tap.stop()
        if self.carbon_ok:
            try:
                self.lib.RemoveEventHandler(self.handler_ref)
            except Exception:
                pass


class Shortcuts(QObject):
    activated = Signal(int)

    def __init__(self):
        super().__init__()
        self.listener = None
        self.bindings = {}
        self.actions = {}
        self.next_id = 0x6A10

    def _dispatch(self, combo, released=False):
        field = QApplication.focusWidget()
        if isinstance(field, ShortcutRecorder) and field.recording:
            field.registered(combo, released)
        elif not released and not QApplication.activeModalWidget() and combo in self.actions:
            self.activated.emit(self.actions[combo])

    def start(self, keys, *, initial=False):
        keys = normalize(keys, check_system=not initial)
        if self.listener is None:
            self.listener = (MacKeys if MAC else WindowsKeys)(self._dispatch)
        actions = {}
        unavailable = []
        # Reserve new combinations before releasing anything. Swapping actions needs
        # no new registrations and a conflict leaves the old mappings intact.
        added = {}
        try:
            for index, combo in enumerate(keys):
                if not combo:
                    continue
                if combo in self.bindings:
                    actions[combo] = index
                    continue
                while True:
                    token = self.next_id
                    self.next_id = 0x6A10 if token == 0xBFFF else token + 1
                    if token not in self.listener.ids:
                        break
                try:
                    check_reserved(combo)
                    self.listener.register(token, combo)
                except (ValueError, Problem):
                    if not initial:
                        raise
                    unavailable.append(shortcut_label(combo))
                    continue
                added[combo] = token
                actions[combo] = index
        except Exception:
            for token in added.values():
                self.listener.unregister(token)
            if hasattr(self.listener, "ready"):
                self.listener.ready()
            raise
        for combo in self.bindings.keys() - actions.keys():
            self.listener.unregister(self.bindings.pop(combo))
        self.bindings.update(added)
        self.actions = actions
        if hasattr(self.listener, "ready"):
            self.listener.ready()
        if unavailable:
            raise Problem("Unavailable shortcuts in Settings: " + ", ".join(unavailable))

    def refresh(self):
        listener = self.listener
        if listener is not None and hasattr(listener, "refresh"):
            try:
                return listener.refresh()
            except Exception:
                return "unavailable"
        return "granted"

    def request_permission(self):
        listener = self.listener
        if listener is not None and hasattr(listener, "request_permission"):
            try:
                return listener.request_permission()
            except Exception:
                return "unavailable"
        return "granted"

    def permission_status(self):
        listener = self.listener
        if listener is not None and hasattr(listener, "permission_status"):
            try:
                return listener.permission_status()
            except Exception:
                return "unavailable"
        return "granted"

    def stop(self):
        if self.listener is not None:
            for token in self.bindings.values():
                self.listener.unregister(token)
            self.listener.close()
            self.listener = None
        self.bindings.clear()
        self.actions.clear()
