"""Opt-in login registration for installed, frozen UP Assist applications."""
from pathlib import Path
import plistlib
import sys

from PySide6.QtCore import QIODevice, QSaveFile

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
LABEL = "app.upassist.desktop.login"
NAME = "UP Assist"


def executable():
    path = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        if sys.platform == "win32" and path.name == NAME + ".exe":
            return path
        if (sys.platform == "darwin" and path.parts[-4:] == (NAME + ".app", "Contents", "MacOS", NAME)
                and path.parts[1] != "Volumes" and "AppTranslocation" not in path.parts):
            return path
    return None


def agent():
    return Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def registered():
    if not executable():
        return False
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                value, kind = winreg.QueryValueEx(key, NAME)
                if kind != winreg.REG_SZ or not value.endswith('\\UP Assist.exe"'):
                    raise OSError("Unexpected login command")
        else:
            if agent().is_symlink() or plistlib.loads(agent().read_bytes()).get("Label") != LABEL:
                raise OSError("Unexpected login agent")
    except FileNotFoundError:
        return False
    except (ValueError, AttributeError, plistlib.InvalidFileException) as exc:
        raise OSError("Invalid login agent") from exc
    return True


def set_registered(enable):
    path = executable()
    if not path:
        raise OSError("Install UP Assist before enabling login startup")
    if registered() == enable:
        return
    if sys.platform == "win32":
        import winreg
        command = f'"{path}"'
        if enable and len(command) > 260:
            raise OSError("Login command too long")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command)
            else:
                winreg.DeleteValue(key, NAME)
    elif enable:
        agent().parent.mkdir(parents=True, exist_ok=True)
        data = plistlib.dumps(dict(Label=LABEL, RunAtLoad=True,
                                   ProgramArguments=["/usr/bin/open", str(path.parents[2])]))
        file = QSaveFile(str(agent()))
        if not file.open(QIODevice.WriteOnly) or file.write(data) != len(data) or not file.commit():
            raise OSError("Cannot install login agent")
    else:
        agent().unlink()
