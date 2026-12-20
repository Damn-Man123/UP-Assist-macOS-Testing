import asyncio
import io
import threading
import time

from PIL import Image
from PySide6.QtCore import QRect, Qt, QThread, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from .providers import Problem, provider_problem
from .responses import OVERALL_TIMEOUT, current_diag, current_options
from .shortcuts import Shortcuts
from .status import Status
from .routing import execute
from .system import MAC


class Request(QThread):
    """Keep the network event loop off the GUI thread, including SDK imports."""
    progress = Signal(str)

    def __init__(self, fn, args, diag=None, options=None):
        super().__init__()
        self.fn = fn
        self.args = args
        self.diag = diag
        self.options = dict(options or {})
        self.options["progress"] = self.progress.emit
        self.lock = threading.Lock()
        self.loop = self.task = None
        self.result = self.error = None
        self.cancelled = False

    def cancel(self):
        with self.lock:
            self.cancelled = True
            if self.diag is not None and not self.diag.outcome.startswith(("Answered", "No visible")):
                self.diag.outcome = "Cancelled"
                self.diag.notice = "Request cancelled."
            if self.task and self.loop:
                try:
                    self.loop.call_soon_threadsafe(self.task.cancel)
                except RuntimeError:
                    pass

    async def execute(self):
        with self.lock:
            if self.cancelled:
                if self.diag is not None:
                    self.diag.duration = 0.0
                return
            self.loop, self.task = asyncio.get_running_loop(), asyncio.current_task()
        diag_token = current_diag.set(self.diag)
        option_token = current_options.set(self.options)
        started = time.monotonic()
        try:
            async with asyncio.timeout(OVERALL_TIMEOUT):
                self.result = await execute(self.fn, self.args)
        finally:
            if self.diag is not None:
                self.diag.duration = time.monotonic() - started
            current_diag.reset(diag_token)
            current_options.reset(option_token)
            with self.lock:
                self.loop = self.task = None

    def run(self):
        try:
            asyncio.run(self.execute())
        except asyncio.CancelledError:
            if self.diag is not None:
                self.diag.outcome = "Cancelled"
                self.diag.notice = "Request cancelled."
        except Exception as exc:
            # Keep only sanitized information, never a traceback referencing the key.
            problem = provider_problem(exc)
            if self.diag is not None:
                self.diag.record_exception(exc)
                self.diag.outcome = "Cancelled" if problem.category == Status.CANCELLED else "Failed"
                self.diag.classification = problem.category.value
                self.diag.provider_code = problem.provider_code
                self.diag.scope = problem.scope
                self.diag.retry_after = problem.retry_after
                # Never copy arbitrary exception messages into diagnostic history.
                if not self.diag.notice:
                    self.diag.notice = ("Provider returned an empty response." if problem.category == Status.EMPTY
                                        else problem.category.value)
                if self.diag.request_id and self.args[1] in self.diag.request_id:
                    self.diag.request_id = None
            self.error = Problem(str(problem), problem.category)
            self.error.scope = problem.scope
            self.error.retry_after = problem.retry_after
        finally:
            self.args = ()
            self.options.pop("progress", None)


def grab(screen):
    if MAC:
        import Quartz
        if not Quartz.CGPreflightScreenCaptureAccess() and not Quartz.CGRequestScreenCaptureAccess():
            raise Problem("Allow Screen Recording in Privacy & Security, then restart UP Assist.")
    frame = screen.grabWindow(0)
    if frame.isNull():
        raise Problem("Capture failed. Check screen recording permission.")
    return frame


def encode(frame, region=None):
    if region is not None:
        # Qt selections are logical pixels, QPixmap.copy takes device pixels.
        dpr = frame.devicePixelRatio()
        left, top = round(region.x() * dpr), round(region.y() * dpr)
        right = round((region.x() + region.width()) * dpr)
        bottom = round((region.y() + region.height()) * dpr)
        frame = frame.copy(QRect(left, top, right - left, bottom - top))
    img = frame.toImage().convertToFormat(QImage.Format_RGBA8888)
    if img.isNull():
        raise Problem("No image captured. Please try again.")
    with Image.frombytes("RGBA", (img.width(), img.height()), img.constBits()) as raw:
        with raw.convert("RGB") as rgb, io.BytesIO() as stream:
            if rgb.getbbox() is None:
                raise Problem("The capture is black. Check screen permissions or try another window.")
            rgb.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            rgb.save(stream, "PNG", compress_level=2)
            if stream.tell() > 4_900_000:
                stream.seek(0)
                stream.truncate()
                rgb.thumbnail((1240, 1240), Image.Resampling.LANCZOS)
                rgb.save(stream, "PNG")
            return stream.getvalue()


class Region(QWidget):
    chosen = Signal(object, object)

    def __init__(self, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.frame = grab(screen)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CrossCursor)
        self.origin = None
        self.rect_selected = QRect()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.frame)
        painter.fillRect(self.rect(), QColor(7, 14, 32, 115))
        if self.origin is None:
            painter.setPen(Qt.white)
            painter.drawText(self.rect(), Qt.AlignCenter, "Drag to select an area    /    Esc to cancel")
        else:
            painter.setClipRect(self.rect_selected)
            painter.drawPixmap(0, 0, self.frame)
            painter.setClipping(False)
            painter.setPen(QPen(QColor("#32d9b5"), 2))
            painter.drawRect(self.rect_selected)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.origin = event.position().toPoint()
        else:
            self.chosen.emit(None, None)

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.rect_selected = QRect(self.origin, event.position().toPoint()).normalized() & self.rect()
            self.update()

    def mouseReleaseEvent(self, event):
        if self.origin is not None:
            self.mouseMoveEvent(event)
            if min(self.rect_selected.width(), self.rect_selected.height()) >= 3:
                self.chosen.emit(self.frame, self.rect_selected)
            else:
                self.chosen.emit(None, None)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.chosen.emit(None, None)

    def closeEvent(self, event):
        self.chosen.emit(None, None)
        event.accept()

    def dispose(self):
        self.hide()
        self.frame = QPixmap()
        self.deleteLater()
