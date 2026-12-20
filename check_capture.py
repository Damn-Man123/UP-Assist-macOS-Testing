"""One-shot local capture check. Only geometry, Boolean checks and fixed labels leave memory."""
import argparse
import io
import sys

from PIL import Image
from PySide6.QtCore import QEventLoop, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from upassist.desktop import Shortcuts, encode, grab
from upassist.status import Problem

COLORS = ((49, 156, 225), (224, 110, 55), (50, 183, 112))
CHORD = "Ctrl+Alt+Shift+9"


def input_desktop():
    """Query only our own Windows desktop. Do not open or switch desktops."""
    if sys.platform != "win32":
        return None
    import ctypes as c
    from ctypes import wintypes as w

    user = c.WinDLL("user32")
    user.GetThreadDesktop.restype = w.HANDLE
    user.GetUserObjectInformationW.argtypes = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD,
                                               c.POINTER(w.DWORD)]
    desktop = user.GetThreadDesktop(c.windll.kernel32.GetCurrentThreadId())
    receiving = w.BOOL()
    if desktop and user.GetUserObjectInformationW(desktop, 6, c.byref(receiving),
                                                  c.sizeof(receiving), None):  # UOI_IO
        return bool(receiving.value)
    return None


def close_color(pixel, target):
    return all(abs(a-b) <= 12 for a, b in zip(pixel[:3], target))


class Pattern(QWidget):
    def __init__(self, screen, color):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.color = color
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(*self.color))
        painter.fillRect(self.width()//4-48, self.height()//3-48, 96, 96, QColor(*COLORS[2]))
        painter.setPen(Qt.white)
        painter.drawText(self.rect().adjusted(0, 28, 0, 0), Qt.AlignHCenter | Qt.AlignTop,
                         "UP Assist  /  Offline display check")
        painter.end()


def all_black(frame):
    # Test the full raw RGB buffer before cropping, thumbnailing or PNG conversion.
    image = frame.toImage().convertToFormat(QImage.Format_RGB888)
    with Image.frombytes("RGB", (image.width(), image.height()), image.constBits(),
                         "raw", "RGB", image.bytesPerLine(), 1) as pixels:
        return pixels.getbbox() is None


def sample(image, color):
    return close_color(image.getpixel((image.width//2, image.height//2)), color)


def inspect_frame(frame, size, color):
    """Exercise the real full and region encoders independently, even on black inputs."""
    dpr = frame.devicePixelRatio()
    match = (abs(frame.width()-size.width()*dpr) <= 1 and
             abs(frame.height()-size.height()*dpr) <= 1)
    area = QRect(size.width()//4-16, size.height()//3-16, 32, 32)
    checks = {"geometry": match, "nonblack": not all_black(frame)}
    for label, region, target in (("full", None, color), ("region", area, COLORS[2])):
        try:
            with Image.open(io.BytesIO(encode(frame, region))) as image:
                ok = sample(image, target)
                if region is not None:
                    ok = ok and all(abs(n-32*dpr) <= 1 for n in image.size)
                checks[label] = ok
        except Problem:
            checks[label] = False
    return checks


def native_marker(probe):
    """Compare only our own center marker using the current desktop's GDI context."""
    if sys.platform != "win32":
        return "n/a"
    import ctypes
    import win32gui
    try:
        left, top, right, bottom = win32gui.GetWindowRect(int(probe.winId()))
        dc = win32gui.GetDC(0)
        if not dc:
            return "unavailable"
        try:
            x, y = (left+right)//2, (top+bottom)//2
            if not ctypes.windll.gdi32.PtVisible(ctypes.c_void_p(dc), x, y):
                return "outside visible GDI region"
            value = win32gui.GetPixel(dc, x, y)
        finally:
            win32gui.ReleaseDC(0, dc)
        if value in (-1, 0xffffffff):
            return "unavailable"
        if value == 0:
            return "black"
        rgb = tuple((value >> n) & 255 for n in (0, 8, 16))
        return "matched" if close_color(rgb, probe.color) else "mismatch"
    except (OSError, RuntimeError, win32gui.error):
        return "unavailable"


def verify(screen, index):
    probe = Pattern(screen, COLORS[index % 2])
    try:
        probe.show()
        loop = QEventLoop()
        QTimer.singleShot(650, loop.quit)
        loop.exec()
        placed = (probe.screen() == screen and
                  probe.mapToGlobal(QPoint(0, 0)) == screen.geometry().topLeft() and
                  probe.size() == screen.geometry().size())
        control = inspect_frame(probe.grab(), probe.size(), probe.color)
        print("  Pattern control:", "PASS" if all(control.values()) else "FAIL",
              "| placement:", "PASS" if placed else "FAIL", "| native marker:", native_marker(probe))
        frame = grab(screen)
        checks = inspect_frame(frame, screen.geometry().size(), probe.color)
        print(f"  Raw {frame.width()} x {frame.height()} at {frame.devicePixelRatio():g}x",
              "|", "nonblack" if checks["nonblack"] else "ALL BLACK")
        print("  " + "  ".join(f"{key}: {'PASS' if value else 'FAIL'}"
                               for key, value in checks.items() if key != "nonblack"))
        return placed and all(control.values()) and all(checks.values())
    finally:
        probe.close()
        probe.deleteLater()


def shortcut_test():
    """Require an actual user keypress. No simulated input, clipboard or global key listener."""
    shortcuts = Shortcuts()
    received = []
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    shortcuts.activated.connect(received.append)
    shortcuts.activated.connect(loop.quit)
    try:
        try:
            shortcuts.start([CHORD, "", "", "", ""])
        except (Problem, ValueError, OSError):
            print("Shortcut unavailable. Check conflicts or OS permissions.")
            return False
        print(f"Press {CHORD} once within 20 seconds. This test only checks delivery.", flush=True)
        timer.start(20000)
        loop.exec()
        print("Physical shortcut:", "PASS" if received == [0] else "NOT CONFIRMED")
        return received == [0]
    finally:
        timer.stop()
        shortcuts.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shortcut", action="store_true", help="also check a physical Windows shortcut")
    parser.add_argument("--batch", action="store_true", help="run the display test once without prompts")
    args = parser.parse_args()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    active = input_desktop()
    print("UP Assist 1.4.0 - local verification only. No API calls, saved screenshots or clipboard.")
    print("Windows input desktop:", {True: "yes", False: "no", None: "unknown or not Windows"}[active])
    if not args.batch:
        print("Use only a permitted, nonsensitive desktop. Each screen briefly shows a color pattern.")
        if input("Press Enter to test, or type Q to cancel. ").strip():
            return 2
    screens = app.screens()
    passed = bool(screens)
    for index, screen in enumerate(screens):
        area = screen.geometry()
        print(f"Display {index+1}: {area.width()} x {area.height()} logical, "
              f"scale {screen.devicePixelRatio()*100:g}%")
        try:
            if not verify(screen, index):
                passed = False
        except (Problem, OSError, RuntimeError, ValueError):
            print("  Capture unavailable. Check permissions and display access.")
            passed = False
    print("Display verification:", "PASS" if passed else "INCOMPLETE")
    if active is False:
        print("This desktop is not receiving input. Repeat from an unlocked physical desktop.")
        passed = False
    elif sys.platform == "win32" and (args.shortcut or (
            not args.batch and input("Press Y for the optional physical shortcut test. ").lower() == "y")):
        passed = shortcut_test() and passed
    if not args.batch:
        input("Press Enter to close. ")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
