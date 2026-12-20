"""Opt-in text-only local history. No attachment, prompt draft or session serialization."""
import json
from pathlib import Path
import re
from uuid import uuid4

from PySide6.QtCore import QFileDevice, QIODevice, QSaveFile, Qt
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFrame, QInputDialog, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout)

from .design import button, label, panel
from .registry import profile_id

SECRET = re.compile(r"(?:(?:oc_sk_|gsk_|xai-|nvapi-)[a-zA-Z0-9_-]{8,}|sk-[a-zA-Z0-9_-]{8,}|AIza[\w-]{12,}|AQ\.[\w.-]{12,}|"
                    r"(?i:bearer|x-api-key:|x-goog-api-key:)\s+\S+)")


def clean(text, key=""):
    if key:
        text = text.replace(key, "[redacted]")
    return SECRET.sub("[redacted]", text)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = QSaveFile(str(path))
    if not dest.open(QIODevice.WriteOnly):
        raise OSError
    if (not dest.setPermissions(QFileDevice.ReadOwner | QFileDevice.WriteOwner)
            or dest.write(data) != len(data) or not dest.commit()):
        dest.cancelWriting()
        raise OSError


def valid(record):
    return (isinstance(record, dict) and set(record) == {"id", "title", "provider", "turns"}
            and isinstance(record["id"], str) and re.fullmatch("[0-9a-f]{32}", record["id"])
            and isinstance(record["title"], str) and profile_id(record["provider"])
            and isinstance(record["turns"], list) and record["turns"]
            and all(isinstance(t, list) and len(t) == 3 and all(isinstance(s, str) for s in t)
                    for t in record["turns"]))


class Archive:
    def __init__(self, prefs):
        self.path = prefs.path.with_suffix(".chats.json")
        self.backup = self.path.with_suffix(".recovery")
        self.records = []
        self.warning = ""
        self.enabled = prefs.keep_history
        self.active = None
        self.private = False
        for path in (self.path, self.backup):
            try:
                records = json.loads(path.read_text("utf-8"))
                if not isinstance(records, list) or not all(valid(r) for r in records):
                    raise ValueError
                self.records = records
                if path == self.backup:
                    self.warning = "Recovered local chats from the last intact copy."
                break
            except FileNotFoundError:
                continue
            except (ValueError, OSError, RecursionError, TypeError):
                self.warning = "Local history is unreadable. Clear All History to reset storage."
        self.saved = {r["id"] for r in self.records}
        self.blocked = bool(self.warning and "unreadable" in self.warning)

    def flush(self):
        if self.blocked:
            raise OSError
        saved = [r for r in self.records if r["id"] in self.saved]
        if not saved:
            return
        data = json.dumps(saved, ensure_ascii=False).encode("utf-8")
        atomic(self.path, data)
        atomic(self.backup, data)
        self.warning = ""

    def append(self, provider, model, question, answer, key):
        if self.private or not profile_id(provider):
            return
        turn = [clean(s, key) for s in (model, question, answer)]
        if self.active is None:
            self.active = dict(id=uuid4().hex, title=" ".join(turn[1].split())[:70] or "Chat",
                               provider=provider, turns=[])
            if self.enabled:
                self.saved.add(self.active["id"])
        elif not self.enabled and self.active["id"] in self.saved:
            self.active = dict(self.active, id=uuid4().hex, turns=list(self.active["turns"]))
        else:
            self.records.remove(self.active)
        self.active["turns"].append(turn)
        self.records.insert(0, self.active)
        if self.enabled and self.active["id"] in self.saved:
            self.flush()

    def delete(self, record=None):
        if record is None:
            self.backup.unlink(missing_ok=True)
            self.path.unlink(missing_ok=True)
            self.blocked = False
            self.warning = ""
            self.records.clear()
            self.saved.clear()
            self.active = None
            return
        remaining = [r for r in self.records if r is not record]
        if record["id"] in self.saved:
            if self.blocked:
                raise OSError
            self.backup.unlink(missing_ok=True)
            data = [r for r in remaining if r["id"] in self.saved]
            if data:
                atomic(self.path, json.dumps(data).encode())
            else:
                self.path.unlink(missing_ok=True)
            self.saved.discard(record["id"])
        if self.active is record:
            self.active = None
        self.records = remaining


class Sidebar(QFrame):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.archive = main.archive
        self.setObjectName("card")
        self.setFixedWidth(228)
        layout = QVBoxLayout(self)
        layout.addWidget(label("Conversations", "title"))
        self.keep = QCheckBox("Save new chats locally")
        self.keep.setChecked(self.archive.enabled)
        self.keep.toggled.connect(self.consent)
        layout.addWidget(self.keep)
        self.private = QCheckBox("Private Chat")
        self.private.toggled.connect(self.change_mode)
        layout.addWidget(self.private)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search conversations")
        self.search.textChanged.connect(self.refresh)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.itemActivated.connect(self.reopen)
        layout.addWidget(self.list, 1)
        for actions in ((("Open", self.reopen), ("Rename", self.rename)),
                        (("Export", self.export), ("Delete", self.delete))):
            bar, row = panel(row=True, gap=2)
            for title, slot in actions:
                row.addWidget(button(title, "", slot))
            layout.addWidget(bar)
        layout.addWidget(button("Clear All History", "", self.clear))
        self.refresh()

    def refresh(self):
        self.list.clear()
        query = self.search.text().casefold()
        for index, r in enumerate(self.archive.records):
            if query and query not in (r["title"]+" "+r["provider"]+" "+" ".join(
                    s for turn in r["turns"] for s in turn)).casefold():
                continue
            badge = "Saved" if r["id"] in self.archive.saved else "Session"
            item = QListWidgetItem(f'{r["title"]}\n{r["provider"]} · {badge}')
            item.setData(Qt.UserRole, index)
            self.list.addItem(item)

    def current(self):
        item = self.list.currentItem()
        if item:
            return self.archive.records[item.data(Qt.UserRole)]
        self.main.notice("Select a conversation first.")

    def consent(self, on):
        if on and QMessageBox.question(
                self, "Save new chats locally?",
                "New chats will be saved as readable text on this computer, including a recovery copy. "
                "Screenshots and drafts stay temporary. Turning this off keeps existing saved chats. "
                "Use Clear All History to delete them. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            self.set_check(self.keep, False)
            return
        prefs = self.main.prefs
        prefs.keep_history = on
        try:
            prefs.save()
        except OSError:
            prefs.keep_history = not on
            self.set_check(self.keep, not on)
            self.main.notice("Cannot change history preferences.", True)
            return
        self.archive.enabled = on
        self.main.notice("Saving applies to new chats." if on else "New chats stay in this session.")

    @staticmethod
    def set_check(widget, value):
        widget.blockSignals(True)
        widget.setChecked(value)
        widget.blockSignals(False)

    def can_leave(self):
        if self.main.job:
            return False
        if self.main.editor.toPlainText() or self.main.image or (self.archive.private and self.main.history):
            return QMessageBox.question(self, "Change chat?", "Discard private messages, draft and attachment?",
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        return True

    def change_mode(self, private):
        if not self.can_leave():
            self.set_check(self.private, not private)
            return
        self.archive.private = private
        self.main.reset()
        self.main.new.setToolTip("Private Chat" if private else "New Chat")
        self.main.notice("Private Chat · No local history" if private else "New chat")

    def reopen(self, *_):
        record = self.current()
        if not record or not self.can_leave():
            return
        self.main.reset()
        self.set_check(self.private, False)
        self.archive.private = False
        self.main.new.setToolTip("New Chat")
        self.archive.active = record
        for model, prompt, answer in record["turns"]:
            self.main.history.extend([("user", prompt), ("assistant", answer)])
        self.main.render()
        self.main.notice(f'Opened {record["provider"]} · {record["turns"][-1][0]}. '
                         "Only the original provider can receive follow-ups.")
        self.hide()

    def rename(self):
        r = self.current()
        if r:
            title, ok = QInputDialog.getText(self, "Rename chat", "Title", text=r["title"])
            if ok and title.strip():
                key = self.main.session.key if self.main.session else ""
                r["title"] = clean(title.strip(), key)[:100]
                self.refresh()
                if r["id"] in self.archive.saved:
                    try:
                        self.archive.flush()
                    except OSError:
                        self.main.notice("Could not save the title.", True)

    def export(self):
        r = self.current()
        if not r:
            return
        name, _ = QFileDialog.getSaveFileName(self, "Export chat", "conversation.md", "Markdown (*.md)")
        if name:
            data = [f'# {r["title"]}', r["provider"]]
            for model, prompt, answer in r["turns"]:
                data.extend(["## You", prompt, "## UP Assist · "+model, answer])
            try:
                atomic(Path(name), "\n\n".join(data).encode("utf-8"))
            except OSError:
                self.main.notice("Could not export chat.", True)

    def delete(self):
        record = self.current()
        if record:
            self.remove(record)

    def clear(self):
        self.remove(None)

    def remove(self, record):
        title = "Delete this conversation?" if record else "Clear all conversation history, including saved chats?"
        if QMessageBox.question(self, "History", title, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        reset = not record or self.archive.active is record
        try:
            self.archive.delete(record)
            if record is None:
                self.search.clear()
        except OSError:
            self.main.notice("Could not complete deletion. Check local file permissions.", True)
            return
        if reset:
            self.main.reset()
        self.refresh()
