import logging
import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from upassist import VERSION
from upassist.instance import SingleInstance
from upassist.window import Window


def check_credentials():
    """Exit-only smoke check for dynamic dependencies in a frozen Windows build."""
    from upassist.providers import PROVIDERS
    from upassist.system import Vault

    vault = Vault("UP Assist build test " + os.urandom(16).hex())
    try:
        for provider in PROVIDERS:
            if vault.read(provider) is not None:
                return 2
            try:
                for _ in range(2):
                    mock = os.urandom(56).hex()
                    vault.write(provider, mock)
                    if vault.read(provider) != mock:
                        return 3
            finally:
                vault.remove(provider)
            if vault.read(provider) is not None:
                return 4
    except Exception:
        return 5
    return 0


def main():
    logging.disable(logging.CRITICAL)  # No HTTP or SDK debug output in the desktop app.
    if sys.argv[1:] == ["--diagnose"]:
        from upassist.diagnostics import diagnostic_report
        print(diagnostic_report())
        return 0
    if sys.platform in ("win32", "darwin") and sys.argv[1:] == ["--check-credentials"]:
        return check_credentials()
    app = QApplication(sys.argv)
    app.setApplicationName("UP Assist")
    app.setApplicationVersion(VERSION)
    app.setQuitOnLastWindowClosed(False)
    if sys.platform == "darwin":
        from upassist.macos_native import prepare_application
        prepare_application()
    from upassist.diagnostics import log
    from upassist.provenance import source_revision
    log("startup", version=VERSION, revision=source_revision(), frozen=bool(getattr(sys, "frozen", False)))
    instance = SingleInstance("UP Assist")
    if not instance.acquire():
        return 0
    try:
        window = Window()
    except Exception:
        instance.close()
        raise
    instance.activated.connect(window.restore, Qt.QueuedConnection)
    app.aboutToQuit.connect(window.shutdown)
    app.aboutToQuit.connect(instance.close)
    try:
        window.views.start()
        return app.exec()
    finally:
        window.shutdown()
        instance.close()


if __name__ == "__main__":
    sys.exit(main())
