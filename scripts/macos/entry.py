"""Mac bundle entry and isolated, offline installation smoke check."""
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from main import main


def runtime_check(headless=False):
    # Import each native/runtime dependency in the installed bundle itself.
    import AppKit
    import anthropic
    from google import genai
    import objc
    import openai
    import Quartz
    import keyring.backends.macOS
    from PIL import Image
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from upassist import VERSION
    from upassist import adapters, catalog, connections, providers, registry, routing
    from upassist.system import FOOTER, Preferences
    from upassist.window import Window

    if not getattr(sys, "frozen", False) or sys.platform != "darwin":
        return 10
    if f"UP Assist v{VERSION}" not in FOOTER:
        return 15
    try:
        import plistlib
        info = plistlib.loads((Path(sys.executable).resolve().parent.parent / "Info.plist").read_bytes())
        if info.get("CFBundleShortVersionString") != VERSION or info.get("CFBundleVersion") != VERSION:
            return 16
    except Exception:
        return 16
    for module in (AppKit, anthropic, genai, objc, openai, Quartz, keyring.backends.macOS, Image,
                   adapters, catalog, connections, providers, registry, routing):
        if not Path(module.__file__).resolve().is_relative_to(Path(sys._MEIPASS).resolve().parent):
            return 11
    if len(registry.REGISTRY) != 20:
        return 14
    if headless:
        # A frozen import check cannot establish GUI startup or screen permissions.
        return 0
    app = QApplication([])
    if app.platformName() != "cocoa":
        return 12
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory(prefix="upassist-smoke-") as tmp:
        prefs = Preferences(Path(tmp) / "empty.json")
        prefs.keys = [""] * len(prefs.keys)
        window = Window(prefs, api=None)
        window.setEnabled(False)
        window.show()

        def finish():
            visible = window.isVisible() and window.windowHandle().isExposed()
            closed = window.close()
            app.exit(0 if visible and closed and window.closing else 13)

        QTimer.singleShot(1500, finish)
        return app.exec()


if __name__ == "__main__":
    if sys.argv[1:] in (["--check-runtime"], ["--check-dependencies"]):
        logging.disable(logging.CRITICAL)
        sys.exit(runtime_check(headless=sys.argv[1] == "--check-dependencies"))
    sys.exit(main())
