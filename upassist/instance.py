"""Per-user single-instance lock and activation channel for Windows and macOS."""
import getpass
import hashlib
import tempfile
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QStandardPaths, Signal
from PySide6.QtNetwork import QAbstractSocket, QLocalServer, QLocalSocket


class SingleInstance(QObject):
    """Prevent duplicate normal instances and raise the existing window instead."""
    activated = Signal()

    def __init__(self, app_name="UP Assist"):
        super().__init__()
        try:
            user = getpass.getuser()
        except Exception:
            user = "user"
        digest = hashlib.sha256(f"{app_name}:{user}".encode("utf-8")).hexdigest()[:24]
        self.server_name = f"up-assist-{digest}"
        base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
        if not base:
            base = QStandardPaths.writableLocation(QStandardPaths.TempLocation) or tempfile.gettempdir()
        directory = Path(base) / "instance"
        self.filename = f"app-{digest}.lock"
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            directory = Path(tempfile.gettempdir())
        self.lock = QLockFile(str(directory / self.filename))
        self.lock.setStaleLockTime(0)
        self.server = self.activation_handle = self.waiter = None
        self.stopping = False

    def acquire(self):
        """Return True when this process owns the instance; False after notifying the owner."""
        if sys.platform == "win32":
            # A per-session auto-reset event carries only activation. This works
            # on desktops where the sandbox denies local named pipe listeners.
            import win32api
            import win32event
            event = win32event.CreateEvent(None, False, False, "Local\\" + self.server_name)
            if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                try:
                    win32event.SetEvent(event)
                finally:
                    event.Close()
                return False
            self.activation_handle = event
        try:
            return self._lock()
        except Exception:
            self.close()
            raise

    def _lock(self):
        if self.lock.tryLock(120):
            return self._listen()
        # Qt already checks for dead owners. Never forcibly remove a live lock.
        if self.lock.error() == QLockFile.PermissionError:
            if self.activation_handle is None and self.notify():
                return False
            self.lock = QLockFile(str(Path(tempfile.gettempdir()) / self.filename))
            self.lock.setStaleLockTime(0)
            if self.lock.tryLock(120):
                return self._listen()
            if self.lock.error() == QLockFile.PermissionError:
                raise PermissionError("Cannot create the single-instance lock.")
        if self.activation_handle is None:
            self.notify()
        self.close()
        return False

    def _activation(self):
        # Keep the PyHANDLE in pywin32. The GUI receives only a queued signal.
        import win32event
        while True:
            win32event.WaitForSingleObject(self.activation_handle, win32event.INFINITE)
            if self.stopping:
                return
            self.activated.emit()

    def _listen(self):
        # Windows contenders signal the event before attempting any socket.
        # Avoid creating a second listener (and a leaked handle on denied pipes).
        if self.activation_handle is not None:
            from threading import Thread
            self.stopping = False
            waiter = Thread(target=self._activation, name="UP Assist activation", daemon=True)
            waiter.start()
            self.waiter = waiter
            return True
        try:
            QLocalServer.removeServer(self.server_name)
            self.server = QLocalServer(self)
            try:
                self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
            except AttributeError:
                pass
            self.server.newConnection.connect(self._accept)
            if not self.server.listen(self.server_name):
                if self.server.serverError() == QAbstractSocket.SocketError.AddressInUseError:
                    QLocalServer.removeServer(self.server_name)
                    if not self.server.listen(self.server_name):
                        raise OSError(self.server.errorString())
                else:
                    raise OSError(self.server.errorString())
            return True
        except Exception:
            if self.server is not None:
                self.server.close()
                self.server = None
            self.lock.unlock()
            raise

    def _accept(self):
        if self.server is None:
            return
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                continue
            socket.readyRead.connect(lambda s=socket: self._receive(s))
            socket.disconnected.connect(socket.deleteLater)
            if socket.bytesAvailable():
                self._receive(socket)

    def _receive(self, socket):
        data = bytes(socket.readAll())
        if not data:
            return
        if data.strip() == b"show":
            self.activated.emit()
        socket.write(b"ok")
        socket.flush()
        socket.disconnectFromServer()

    def notify(self):
        for _ in range(15):
            socket = QLocalSocket()
            socket.connectToServer(self.server_name)
            if socket.waitForConnected(120):
                socket.write(b"show")
                socket.flush()
                socket.waitForBytesWritten(500)
                socket.waitForReadyRead(500)
                socket.disconnectFromServer()
                return True
            socket.abort()
        return False

    def close(self):
        if self.server is not None:
            self.server.close()
            self.server = None
        if self.lock.isLocked():
            if self.activation_handle is None:
                QLocalServer.removeServer(self.server_name)
            self.lock.unlock()
        if self.activation_handle is not None:
            if self.waiter is not None:
                import win32event
                self.stopping = True
                win32event.SetEvent(self.activation_handle)
                self.waiter.join()
                self.waiter = None
            self.activation_handle.Close()
            self.activation_handle = None
