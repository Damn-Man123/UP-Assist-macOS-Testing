import json
import platform
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PySide6.QtCore import QStandardPaths, QSaveFile, QIODevice, qVersion

from . import VERSION
from .limits import DEFAULT_LIMIT, RESPONSE_LIMITS
from .model_selection import sanitize_health
from .providers import PROVIDERS
from .registry import REGISTRY, load_profiles, identifier
from .catalog import MODES

MAC = sys.platform == "darwin"
OS = "macOS " + platform.mac_ver()[0] if MAC else platform.system() + " " + platform.release()
CPU = {"amd64": "x64", "x86_64": "x64", "arm64": "ARM64", "aarch64": "ARM64"}.get(
    platform.machine().lower(), platform.machine())
FOOTER = f"Operating system: {OS}  |  {CPU}  |  UP Assist v{VERSION}"
STORE = "macOS Keychain" if MAC else "Windows Credential Manager"
ACTIONS = ("Full screen", "Select region", "Hide assistant", "Show assistant", "Toggle assistant",
           "Overlay Mode", "Desktop Mode")
VIEWS = ("Desktop", "Overlay", "Mini")
REMEMBER = "Remember Last Mode"
MODS = ("Ctrl", "Alt", "Shift", "Cmd") if MAC else ("Ctrl", "Alt", "Shift", "Win")
DEFAULTS = (["Alt+Shift+Cmd+" + key for key in "SRHUT"] if MAC
            else ["Ctrl+Shift+" + key for key in "QRHU"] + ["Ctrl+Alt+Shift+Space"])
FUNCTION_KEYS = {f"F{i}" for i in range(1, 13)}
KEYS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") | FUNCTION_KEYS | {
    "Left", "Right", "Up", "Down", "Space"}
MAC_SYMBOLS = {"Cmd": "⌘", "Ctrl": "⌃", "Shift": "⇧", "Alt": "⌥",
               "Left": "←", "Right": "→", "Up": "↑", "Down": "↓"}


def shortcut_label(combo, mac=MAC):
    if not combo:
        return "Unassigned"
    if mac:
        return " ".join(MAC_SYMBOLS.get(part, part) for part in combo.split("+"))
    return combo


def normalize_combo(item):
    if not isinstance(item, str):
        raise ValueError("Invalid shortcut.")
    if not item:
        return ""
    aliases = {"Control": "Ctrl", "Option": "Alt", "Command": "Cmd", "Windows": "Win"}
    *mods, key = [s.strip().title() for s in item.split("+")]
    mods = [aliases.get(m, m) for m in mods]
    if key not in KEYS or not set(mods).issubset(MODS) or len(set(mods)) != len(mods):
        raise ValueError("Use one letter, number, function key, arrow or Space.")
    if not set(mods).difference({"Shift"}) and key not in FUNCTION_KEYS:
        raise ValueError("Add Control, Option or Command." if MAC else "Add Ctrl, Alt or Win.")
    return "+".join([m for m in MODS if m in mods] + [key])


def check_reserved(combo, mac=MAC):
    if not combo:
        return
    *mods, key = combo.split("+")
    held = frozenset(mods)
    if mac:
        reserved = ((held == {"Cmd"} and key in {"Space", "Q", "H", "M", "W"})
                    or (held == {"Shift", "Cmd"} and key in {"Q", "3", "4", "5"})
                    or (held == {"Alt", "Shift", "Cmd"} and key == "Q")
                    or (held == {"Ctrl", "Cmd"} and key == "Q"))
    else:
        reserved = (key == "F12" or (held == {"Alt"} and key == "F4")
                    or (held == {"Win"} and key in set("DEILPRSUVX") | {"Space", "Left", "Right", "Up", "Down"})
                    or (held == {"Win", "Shift"} and key == "S"))
    if reserved:
        raise ValueError(f"{shortcut_label(combo, mac)} is reserved by the operating system.")


def normalize(hotkeys, *, check_system=True):
    if not isinstance(hotkeys, list) or len(hotkeys) not in (4, 5, len(ACTIONS)):
        raise ValueError("Invalid shortcut configuration.")
    result = []
    for item in hotkeys:
        combo = normalize_combo(item)
        if check_system:
            check_reserved(combo)
        if combo and combo in result:
            raise ValueError(f"{shortcut_label(combo)} is already assigned to {ACTIONS[result.index(combo)]}.")
        result.append(combo)
    return result


class Preferences:
    def __init__(self, path=None):
        self.path = path or Path(QStandardPaths.writableLocation(
            QStandardPaths.AppConfigLocation)) / "preferences.json"
        self.dark = self.pin = False
        self.keep_history = False
        self.saved_provider = None
        self.response_limit = DEFAULT_LIMIT
        self.model_health = {}
        self.profiles = {}
        self.preferred = {}
        self.configured = []
        self.strategy = MODES[0]
        self.fallback = 0
        self.budget = None
        self.streaming = True
        self.stream_sdk = False
        self.remember = False
        self.keys = DEFAULTS.copy()
        self.startup_mode = REMEMBER
        self.opacity = 100
        try:
            data = json.loads(self.path.read_text("utf-8"))
            if data.get("startup_mode") in VIEWS:
                self.startup_mode = data["startup_mode"]
            if type(data.get("opacity")) is int and 30 <= data["opacity"] <= 100:
                self.opacity = data["opacity"]
            self.keep_history = data.get("keep_history") is True
            self.dark = data.get("dark") is True
            self.pin = data.get("pin") is True
            self.profiles = load_profiles(data.get("profiles"))
            known = {p for p, spec in REGISTRY.items() if spec.root} | self.profiles.keys()
            if isinstance(data.get("configured"), list):
                self.configured = [v for v in data["configured"] if isinstance(v, str) and v in known][:90]
            if isinstance(data.get("preferred"), dict):
                self.preferred = {p: n for p, n in data["preferred"].items() if p in known and identifier(n)}
            if data.get("strategy") in MODES:
                self.strategy = data["strategy"]
            if type(data.get("fallback")) is int and data["fallback"] in (1, 2):
                self.fallback = data["fallback"]
            if type(data.get("budget")) in (float, int) and 0 <= data["budget"] <= 100000:
                self.budget = data["budget"]
            self.streaming = data.get("streaming") is not False
            self.stream_sdk = data.get("stream_sdk") is True
            self.remember = data.get("remember") is True
            if data.get("saved_provider") in known:
                self.saved_provider = data["saved_provider"]
            if data.get("response_limit") in RESPONSE_LIMITS:
                self.response_limit = data["response_limit"]
            self.model_health = sanitize_health(data.get("model_health"), known)
            keys = normalize(data.get("shortcuts"), check_system=False)
            if len(keys) == 4:
                keys.append(DEFAULTS[-1] if DEFAULTS[-1] not in keys else "")
            self.keys = keys
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        values = dict(dark=bool(self.dark), pin=bool(self.pin), shortcuts=normalize(self.keys, check_system=False))
        if self.startup_mode in VIEWS:
            values["startup_mode"] = self.startup_mode
        if self.opacity != 100:
            values["opacity"] = self.opacity
        if self.keep_history:
            values["keep_history"] = True
        known = {p for p, spec in REGISTRY.items() if spec.root} | self.profiles.keys()
        if self.profiles:
            values["profiles"] = {p: asdict(v) for p, v in self.profiles.items() if v.identity == p}
        if self.preferred:
            values["preferred"] = {p: n for p, n in self.preferred.items() if p in known and identifier(n)}
        if self.configured:
            values["configured"] = [p for p in self.configured if p in known]
        for name, default in (("strategy", MODES[0]), ("fallback", 0), ("budget", None),
                              ("streaming", True), ("stream_sdk", False), ("remember", False)):
            if getattr(self, name) != default:
                values[name] = getattr(self, name)
        if self.saved_provider in known:
            values["saved_provider"] = self.saved_provider
        if self.response_limit in RESPONSE_LIMITS and self.response_limit != DEFAULT_LIMIT:
            values["response_limit"] = self.response_limit
        health = sanitize_health(self.model_health, known)
        if health:
            values["model_health"] = health
        data = json.dumps(values).encode()
        file = QSaveFile(str(self.path))
        if (not file.open(QIODevice.WriteOnly) or file.write(data) != len(data)
                or not file.commit()):
            raise OSError

    def about(self):
        return (f"UP Assist v{VERSION}\n{OS}  ·  {CPU}\n{platform.version()}\n\n"
                f"Python {platform.python_version()}  ·  Qt {qVersion()}\n"
                f"Key storage\n{STORE}\n\nPreferences\n{self.path}")


@dataclass(frozen=True, slots=True)
class Session:
    provider: str
    key: str = field(repr=False)
    temporary: bool = False


class Vault:
    def __init__(self, service="UP Assist"):
        self.service = service

    def _target(self, provider):
        return f"{self.service}/{provider}"

    def read(self, provider):
        if MAC:
            from keyring.backends.macOS import Keyring
            return Keyring().get_password(self.service, provider)
        import win32cred as cred
        import pywintypes
        try:
            record = cred.CredRead(self._target(provider), cred.CRED_TYPE_GENERIC, 0)
            return record["CredentialBlob"].decode("utf-16-le")
        except pywintypes.error as error:
            if error.winerror != 1168:
                raise
            return None

    def write(self, provider, key):
        if MAC:
            from keyring.backends.macOS import Keyring
            Keyring().set_password(self.service, provider, key)
            return
        import win32cred as cred
        cred.CredWrite(dict(Type=cred.CRED_TYPE_GENERIC, TargetName=self._target(provider),
                            UserName=provider, CredentialBlob=key,
                            Persist=cred.CRED_PERSIST_LOCAL_MACHINE), 0)

    def remove(self, provider):
        if MAC:
            from keyring.backends.macOS import Keyring
            if self.read(provider):
                Keyring().delete_password(self.service, provider)
        else:
            import pywintypes
            import win32cred as cred
            try:
                cred.CredDelete(self._target(provider), cred.CRED_TYPE_GENERIC, 0)
            except pywintypes.error as error:
                if error.winerror != 1168:
                    raise
