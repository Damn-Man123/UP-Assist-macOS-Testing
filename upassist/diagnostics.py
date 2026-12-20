"""Safe terminal diagnostics for the source-testing package.

This module never reads credentials, conversation archives, prompts, screenshots
or clipboard contents. Logging is opt-in with UP_ASSIST_LOG=1 and diagnostics
only query permission preflight APIs, which never prompt."""
import os
import platform
import sys
import time

from . import VERSION
from .provenance import source_revision


PRIVATE_FIELDS = {"key", "token", "secret", "password", "prompt", "answer",
                  "content", "image", "screenshot", "clipboard", "credential"}


def _clean(value):
    text = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return text[:200]


def log(event, **fields):
    """Write short, safe diagnostic lines to the terminal when enabled."""
    if os.environ.get("UP_ASSIST_LOG", "").strip().lower() not in ("1", "true", "yes", "on"):
        return
    parts = []
    for name, value in fields.items():
        if name.lower() in PRIVATE_FIELDS or not isinstance(value, (str, int, float, bool, type(None))):
            continue
        parts.append(f"{name}={_clean(value)}")
    suffix = " " + " ".join(parts) if parts else ""
    print(f"[UP Assist {time.strftime('%H:%M:%S')}] {_clean(event)}{suffix}",
          file=sys.stderr, flush=True)


def _preflight(module, name):
    function = getattr(module, name, None)
    if not callable(function):
        return "unavailable"
    try:
        return "granted" if bool(function()) else "not granted"
    except Exception as exc:
        return "error: " + type(exc).__name__


def diagnostic_report():
    from PySide6.QtCore import qVersion
    from .system import CPU, FOOTER, OS, STORE

    lines = [
        f"UP Assist v{VERSION}",
        f"Source revision: {source_revision()}",
        f"Footer: {FOOTER}",
        f"Runtime: {'frozen bundle' if getattr(sys, 'frozen', False) else 'source'}",
        f"Python: {platform.python_version()}",
        f"Qt: {qVersion()}",
        f"System: {OS}",
        f"Architecture: {CPU}",
        f"Secure storage: {STORE}",
    ]
    if sys.platform == "darwin":
        try:
            import AppKit  # noqa: F401
            import Quartz
            appkit = "available"
        except Exception as exc:
            appkit = "unavailable: " + type(exc).__name__
            Quartz = None
        lines.append("AppKit/PyObjC: " + appkit)
        if Quartz is not None:
            lines.append("Screen Recording permission: " + _preflight(
                Quartz, "CGPreflightScreenCaptureAccess"))
            lines.append("Input Monitoring permission: " + _preflight(
                Quartz, "CGPreflightListenEventAccess"))
        try:
            from ApplicationServices import AXIsProcessTrusted
            lines.append("Accessibility trusted: " + ("yes" if bool(AXIsProcessTrusted()) else "no"))
        except Exception:
            lines.append("Accessibility trusted: unavailable")
        lines += [
            "Shortcuts: Carbon hotkey registration with listen-only Quartz event-tap fallback; "
            "Input Monitoring may be required.",
            "Floating windows: NSFloatingWindowLevel with CanJoinAllSpaces and FullScreenAuxiliary; "
            "Desktop keeps normal level unless Always on top is enabled.",
            "Dock/menu bar: Regular for Desktop; Accessory for Overlay, Mini, Hidden and Click-through. "
            "No public activation policy shows only this app's Dock icon without its menu bar.",
        ]
    return "\n".join(lines)
