from collections import deque
from dataclasses import replace
import time
from uuid import uuid4
from hmac import compare_digest

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QCursor, QIcon, QPixmap
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QLineEdit, QMainWindow,
                               QMessageBox, QPlainTextEdit, QSizePolicy, QStackedWidget, QVBoxLayout)

from . import connections
from .catalog import MODES, STATES, TTL
from .registry import REGISTRY, Profile, SDK_PROVIDERS, GO, identifier
from .routing import alternatives, rank, within_budget, fits
from .design import Composer, Selector, art, button, label, paint_icons, panel, style
from .desktop import Region, Request, Shortcuts, encode, grab
from .limits import effective_limit, requested_tokens
from .model_selection import (AUTO_LABEL, choose_model, diagnose, record_failure,
                              record_success, sanitize_health)
from .providers import (Model, Problem, Status, call, detect, normalize_model,
                        validate)
from .responses import Diagnostics, OVERALL_TIMEOUT, UsageTracker, image_metadata
from .settings import Settings
from .views import Views
from .history import Archive, Sidebar
from .rendering import Transcript
from .system import FOOTER, MAC, STORE, Preferences, Session, Vault, shortcut_label


class Window(QMainWindow):
    def __init__(self, prefs=None, vault=None, api=call, shortcuts=None):
        super().__init__()
        self.prefs = prefs or Preferences()
        self.vault = vault or Vault()
        self.api = api
        self.shortcuts = shortcuts or Shortcuts()
        self.session = self.restored = self.retry_provider = None
        self._shortcut_notice = ""
        self.catalog_time = 0
        self.chat_id = uuid4().hex
        self.coding_allowed = False
        self.manual_id = ""
        self.manual_only_active = False
        self.change_models = False
        self.image = self.job = self.pending = None
        self.history = []
        self.archive = Archive(self.prefs)
        self.catalog = []
        self.overlays = []
        self.compact = self.closing = self.capturing = False
        self.usage = UsageTracker()
        self.last_diag = self.last_failure = self.last_success = None
        self.retry_at = {}
        self.diagnostics = deque(maxlen=30)
        self.recommended = None
        self.conversation = 0
        self.request_seq = 0
        self.inflight = None
        self.setWindowTitle("UP Assist")
        self.setWindowIcon(QIcon(art("logo", "", 64)))
        self.resize(660, min(790, self.screen().availableGeometry().height() - 60))
        if MAC:
            self.build_menu()

        base, outer = panel("base", gap=0)
        self.setCentralWidget(base)
        bar, row = panel("bar", True, (18, 12, 14, 12), 4)
        logo = label("")
        logo.setPixmap(art("logo", "", 32))
        row.addWidget(logo)
        row.addSpacing(5)
        row.addWidget(label("UP Assist", "brand"))
        row.addStretch()
        self.library = button("", "history", self.toggle_history, tip="Conversation history")
        self.new = button("New Chat", "new", self.reset, "light")
        self.mini = button("", "small", self.toggle_size, tip="Toggle compact mode")
        self.pin = button("", "pin", self.toggle_pin, tip="Always on top")
        self.pin.setCheckable(True)
        self.settings = button("", "settings", self.open_settings, tip="Settings")
        for b in (self.library, self.new, self.mini, self.pin, self.settings):
            row.addWidget(b)
        outer.addWidget(bar)
        self.pages = QStackedWidget()
        self.login = self.build_login()
        self.chat, chat_row = panel(row=True, gap=0)
        self.sidebar = Sidebar(self)
        self.sidebar.hide()
        chat_row.addWidget(self.sidebar)
        chat_row.addWidget(self.build_chat(), 1)
        self.pages.addWidget(self.login)
        self.pages.addWidget(self.chat)
        outer.addWidget(self.pages, 1)
        self.status = label("", "notice", True)
        self.status.setAlignment(Qt.AlignCenter)
        self.status.setContentsMargins(16, 4, 16, 4)
        self.status.setMinimumHeight(45)
        outer.addWidget(self.status)
        foot = label(FOOTER, "footer", True)
        foot.setAlignment(Qt.AlignCenter)
        foot.setContentsMargins(6, 8, 6, 13)
        outer.addWidget(foot)
        self.views = Views(self, bar, row, foot)
        self.connect_page()
        self.apply_settings(save=False)
        self.restore_key()
        self.shortcuts.activated.connect(self.shortcut, Qt.QueuedConnection)
        try:
            self.shortcuts.start(self.prefs.keys, initial=True)
        except Exception as exc:
            self.notice(str(exc) if isinstance(exc, Problem) else "Shortcuts unavailable. Check Settings.", True)
        if MAC and any(self.prefs.keys) and isinstance(self.shortcuts, Shortcuts):
            QTimer.singleShot(0, self.request_shortcut_permission)

    def request_shortcut_permission(self):
        if not MAC or self.closing or not isinstance(self.shortcuts, Shortcuts):
            return
        try:
            status = self.shortcuts.request_permission()
        except Exception:
            status = "unavailable"
        self.apply_shortcut_permission(status)

    def refresh_shortcut_permission(self):
        if not MAC or self.closing or not isinstance(self.shortcuts, Shortcuts):
            return
        try:
            status = self.shortcuts.refresh()
        except Exception:
            status = "unavailable"
        self.apply_shortcut_permission(status)

    def apply_shortcut_permission(self, status):
        message = ("Global shortcuts are not active. Allow UP Assist in System Settings → "
                   "Privacy & Security → Input Monitoring, then return to UP Assist.")
        if status == "denied":
            self._shortcut_notice = message
            if not self.status.text() or self.status.text() == self._shortcut_notice:
                self.notice(self._shortcut_notice, True)
        elif (status == "granted" and self._shortcut_notice
              and self.status.text() == self._shortcut_notice):
            self._shortcut_notice = ""
            self.notice()

    def build_menu(self):
        # Native macOS menu bar; Windows keeps the compact in-window controls only.
        from PySide6.QtGui import QAction
        # A parentless native bar is also available when Mini owns focus.
        from PySide6.QtWidgets import QMenuBar
        menu = self.native_menu = QMenuBar()
        app_menu = menu.addMenu("UP Assist")
        for title, shortcut, slot in (("Show UP Assist", "Ctrl+Shift+U", self.restore),
                                      ("New Chat", "Ctrl+N", self.reset),
                                      ("Settings…", "Ctrl+,", self.open_settings)):
            action = QAction(title, self)
            action.setShortcut(shortcut)
            action.triggered.connect(slot)
            app_menu.addAction(action)
        app_menu.addSeparator()
        hide = QAction("Hide UP Assist", self)
        hide.setShortcut("Ctrl+H")
        hide.triggered.connect(lambda: self.views.hide())
        app_menu.addAction(hide)
        quit_action = QAction("Quit UP Assist", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.triggered.connect(self.quit_app)
        app_menu.addAction(quit_action)
        menu.addMenu("Chat")

    def build_login(self):
        return connections.build(self)

    def profile(self):
        return self.prefs.profiles.get(self.provider) or Profile(self.provider)

    def destination(self):
        return self.provider if self.provider in SDK_PROVIDERS else self.profile().destination

    def verification(self):
        verified = max((m.verified for m in self.catalog), default=0)
        return ("Last verified " + time.strftime("%Y-%m-%d %H:%M", time.localtime(verified))
                if verified else "Generation unverified")

    def browse_models(self):
        dialog = connections.Models(self)
        dialog.exec()
        dialog.deleteLater()

    def refresh_models(self):
        if self.job or not self.provider:
            return
        profile = self.profile()
        if not profile.spec.listing:
            self.notice("Manual model. Open Connections to change the model ID.")
            return
        self.start((profile.service, self.session.key), "Refreshing models…",
                   Diagnostics(self.provider, operation="Model discovery"),
                   {"profile": profile, "refresh": True, "manual": self.manual_id})

    def remember_pick(self):
        return self.prefs.remember or self.profile().service not in SDK_PROVIDERS

    def set_models(self, models, preferred=""):
        self.change_models = True
        self.catalog = list(models)
        self.catalog_time = time.time()
        self.models.clear()
        self.models.addItem(AUTO_LABEL, AUTO_LABEL)
        for model in self.catalog:
            self.models.addItem(model.name, model)
            item = self.models.model().item(self.models.count()-1)
            item.setEnabled(model.usable)
            item.setToolTip(model.description())
        choice = preferred or (self.prefs.preferred.get(self.provider, "") if self.remember_pick() else "")
        index = self.models.findText(choice)
        if index > 0 and self.catalog[index-1].usable:
            self.models.setCurrentIndex(index)
        else:
            self.models.setCurrentIndex(0)
        self.change_models = False
        self.model_changed()

    def build_chat(self):
        page, col = panel(margin=(16, 13, 16, 4), gap=9)
        bar, row = panel(row=True, gap=6)
        self.account = button("Connect", "key", self.connect_page, "light", "Manage provider and API key")
        self.models = Selector()
        self.models.setMinimumWidth(110)
        self.models.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.models.currentIndexChanged.connect(self.model_changed)
        self.models.activated.connect(self.model_changed)
        row.addWidget(self.account)
        row.addWidget(self.models, 1)
        col.addWidget(bar)
        details, row = panel(row=True)
        self.connection = label("Disconnected")
        self.connection.setWordWrap(True)
        self.capability = label("", "badge")
        self.copy = button("Copy", "copy", self.copy_last, tip="Copy latest response")
        row.addWidget(self.connection)
        row.addWidget(self.capability)
        row.addStretch()
        row.addWidget(self.copy)
        col.addWidget(details)
        self.actual_model = label("", "muted", True)
        self.actual_model.setMinimumWidth(0)
        self.actual_model.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.actual_model.setVisible(False)
        col.addWidget(self.actual_model)
        self.suggest, suggest_row = panel("tint", True, 10, 8)
        self.suggest_text = label("", "muted", True)
        self.suggest_btn = button("Use model", "next", self.apply_recommendation, "light")
        suggest_row.addWidget(self.suggest_text, 1)
        suggest_row.addWidget(self.suggest_btn)
        self.suggest.hide()
        col.addWidget(self.suggest)
        self.resume = button("Continue", "next", self.continue_answer, "light")
        self.resume.hide()
        col.addWidget(self.resume)
        self.body = QStackedWidget()
        blank, content = panel(gap=12)
        content.addStretch()
        mark = label("")
        mark.setPixmap(art("chat", "#7479dc", 40))
        content.addWidget(mark, 0, Qt.AlignCenter)
        content.addWidget(label("How can I help?", "heading"), 0, Qt.AlignCenter)
        suggestion = label("Ask a question or attach a screenshot.", wrap=True)
        suggestion.setAlignment(Qt.AlignCenter)
        suggestion.setMinimumHeight(38)
        content.addWidget(suggestion)
        content.addStretch()
        self.body.addWidget(blank)
        self.transcript = Transcript()
        self.body.addWidget(self.transcript)
        self.partial = QPlainTextEdit()
        self.partial.setReadOnly(True)
        self.body.addWidget(self.partial)
        col.addWidget(self.body, 1)
        box, inside = panel("card", margin=11, gap=6)
        self.attachment, row = panel("tint", True, 6, 6)
        self.thumb = label("")
        row.addWidget(self.thumb)
        row.addWidget(button("Preview", "", self.preview))
        row.addStretch()
        row.addWidget(button("", "close", self.detach, tip="Remove screenshot"))
        self.attachment.hide()
        inside.addWidget(self.attachment)
        self.editor = Composer()
        self.editor.setPlaceholderText("Ask anything…")
        self.editor.setFixedHeight(70)
        self.editor.submitted.connect(self.send)
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.timeout.connect(self.preview_model)
        self.editor.textChanged.connect(lambda: self.preview_timer.start(180))
        inside.addWidget(self.editor)
        tools, row = panel(row=True, gap=3)
        self.full = button("Screen", "screen", lambda: self.capture(False))
        self.region = button("Region", "region", lambda: self.capture(True))
        self.submit = button("Send", "send", self.send, "primary")
        row.addWidget(self.full)
        row.addWidget(self.region)
        row.addStretch()
        row.addWidget(self.submit)
        inside.addWidget(tools)
        col.addWidget(box)
        self.privacy = label("", "footer", True)
        self.privacy.setMinimumHeight(34)
        self.privacy.setAlignment(Qt.AlignCenter)
        col.addWidget(self.privacy)
        return page

    def notice(self, text="", error=False):
        self.status.setText(text)
        self.status.setObjectName("error" if error else "notice")
        self.status.style().polish(self.status)
        self.status.setVisible(bool(text))

    def open_settings(self):
        if self.capturing or self.closing or QApplication.activeModalWidget():
            return
        self.restore()
        dialog = Settings(self)
        if self.views.mode == "Overlay":
            bounds = self.screen().availableGeometry()
            left = self.x() - dialog.width() - 22
            right = self.x() + self.width() + 16
            x = left if left >= bounds.left() else right
            if x + dialog.width() <= bounds.right():
                dialog.move(x, bounds.top() + max(0, (bounds.height() - dialog.height() - 36) // 2))
        dialog.exec()
        dialog.deleteLater()

    def apply_settings(self, save=True):
        prefs = self.prefs
        self.setStyleSheet(style(prefs.dark))
        self.pin.setChecked(prefs.pin)
        self.full.setToolTip("Capture this display   " + shortcut_label(prefs.keys[0]))
        self.region.setToolTip("Select a region   " + shortcut_label(prefs.keys[1]))
        paint_icons(self, prefs.dark)
        visible = self.isVisible()
        overlay = self.views.mode == "Overlay"
        self.setWindowFlag(Qt.WindowStaysOnTopHint, prefs.pin or overlay)
        self.setWindowOpacity(prefs.opacity / 100 if overlay else 1)
        if visible:
            self.show()
        if save:
            try:
                prefs.save()
            except OSError:
                self.notice("Could not save preferences. Changes apply to this session only.", True)
        if not self.job:
            self.render()

    def toggle_pin(self, on):
        self.prefs.pin = on
        self.apply_settings()

    def toggle_history(self):
        if self.compact:
            self.toggle_size()
        if self.sidebar.isHidden():
            self.sidebar.refresh()
            self.sidebar.show()
            if self.archive.warning:
                self.notice(self.archive.warning, True)
        else:
            self.sidebar.hide()

    def toggle_size(self):
        self.sidebar.hide()
        self.compact = not self.compact
        if self.compact:
            self.old_size = self.size()
        self.mini.glyph = "large" if self.compact else "small"
        self.new.setText("" if self.compact else "New Chat")
        self.library.setVisible(not self.compact)
        self.full.setText("" if self.compact else "Screen")
        self.region.setText("" if self.compact else "Region")
        self.editor.setFixedHeight(48 if self.compact else 70)
        paint_icons(self, self.prefs.dark)
        if self.compact:
            self.resize(410, 520)
        else:
            self.resize(self.old_size)

    @property
    def provider(self):
        return self.session.provider if self.session else None

    def restore_key(self):
        # Retrieve locally on restart. Only Connect may send a key for validation.
        provider = self.prefs.saved_provider
        if provider not in REGISTRY and provider not in self.prefs.profiles:
            return
        self.choice.setCurrentIndex(self.choice.findData(provider))
        profile = self.prefs.profiles.get(provider) or Profile(provider)
        try:
            key = self.vault.read(provider)
            if not key and profile.spec.local:
                return
            if not key:
                self.connection_error(Status.STORAGE, "Saved key missing. Paste a key to reconnect.")
                return
            key = validate(profile.service, key)
        except Exception:
            self.connection_error(Status.STORAGE, f"Cannot load the saved key from {STORE}. Paste a key or retry.")
            return
        self.restored = (provider, key)
        self.hint.setText("Saved key available. Click Connect to verify access.")

    def remember_provider(self, provider):
        if self.prefs.saved_provider == provider:
            return
        self.prefs.saved_provider = provider
        try:
            self.prefs.save()
        except OSError:
            self.notice("Could not update startup preferences. Select the provider manually next time.", True)

    def persist_health(self):
        self.prefs.model_health = sanitize_health(self.prefs.model_health, REGISTRY.keys() | self.prefs.profiles.keys())
        try:
            self.prefs.save()
        except OSError:
            pass

    def disconnect_provider(self):
        self.session = self.restored = self.retry_provider = None
        self.catalog = []
        self.models.clear()
        self.usage.set_active(None)
        self.reset()
        self.connect_page()
        self.remember_provider(None)

    def connect_page(self, checked=False, *, advanced=False):
        if self.job:
            return
        if self.compact:
            self.toggle_size()
        self.pages.setCurrentWidget(self.login)
        self.login.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.login.verticalScrollBar().setValue(0)
        self.mini.hide()
        self.new.hide()
        self.library.hide()
        self.secret.clear()
        selected = self.provider or self.retry_provider
        self.advanced = advanced
        self.search.clear()
        connections.populate(self, selected)
        self.secret.setEchoMode(QLineEdit.Password)
        self.reveal.setText("Show")
        self.disconnect_btn.setVisible(bool(self.provider))
        self.update_connection()
        self.back.setText("Back to chat" if self.provider else "Open workspace")
        self.notice()
        self.key_changed()
        self.secret.setFocus()

    def workspace(self):
        if self.job:
            self.cancel()
            return
        self.restored = None
        self.secret.clear()
        self.pages.setCurrentWidget(self.chat)
        self.login.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        for control in (self.mini, self.new, self.library):
            control.setVisible(self.views.mode != "Overlay")
        self.account.setText((self.profile().name or self.provider)[:18] if self.provider else "Connect")
        self.models.setEnabled(bool(self.provider))
        if self.models.count() == 0:
            self.models.setPlaceholderText("Choose a model")
        self.update_connection()
        self.privacy.setText(
            f"Send shares recent chat and the attached image with {self.destination()}. Remove the image to stop sharing it."
            if self.provider else "Captures stay on this device. Connect a provider to send a message.")
        self.notice()
        self.model_changed()
        self.render()
        self.editor.setFocus()

    def update_connection(self):
        state = Status.TEMPORARY if self.session and self.session.temporary else Status.CONNECTED
        if self.provider and (self.manual_only_active or not self.profile().spec.listing) and not any(
                m.verified for m in self.catalog):
            state = Status.UNVERIFIED
        self.set_state(state if self.provider else Status.DISCONNECTED)

    def set_state(self, state):
        self.state = state
        self.connection.setText(state.value)
        if state in (Status.CONNECTED, Status.TEMPORARY):
            style_name = "good"
        elif state in (Status.CONNECTING, Status.DISCONNECTED, Status.UNVERIFIED):
            style_name = "muted"
        else:
            style_name = "error"
        self.connection.setObjectName(style_name)
        self.connection.style().polish(self.connection)

    def connection_error(self, state, message):
        self.set_state(state)
        if self.pages.currentWidget() is self.login:
            message = f"{state.value}. {message}"
        self.notice(message, True)

    def key_changed(self):
        self.restored = None
        key = self.secret.text().strip()
        selected = self.choice.currentData()
        provider = selected or detect(key)
        self.remove.setVisible(bool(selected and (selected in self.prefs.profiles or
                                                 (selected in REGISTRY and REGISTRY[selected].root))))
        self.remove.setText("Remove profile" if selected in self.prefs.profiles else "Remove saved key")
        if not provider:
            message = "Select the provider manually for this key." if key else (
                "Select a provider to configure model access." if self.advanced else
                "Supports OpenAI, Anthropic Claude and Google Gemini.")
        elif selected and not key:
            message = "Leave blank to use a saved key. A new key replaces it on success."
        else:
            message = "Connect will check model access with " + (self.choice.currentText() if selected else provider) + "."
        if selected and (self.manual_only.isChecked() or
                         not REGISTRY[(self.prefs.profiles.get(selected) or Profile(selected)).service].listing):
            message = "Manual setup. Neither key nor model access can be verified before sending."
        if self.retry_provider and provider == self.retry_provider:
            message += " Your draft and attachment will be kept."
        elif self.provider or self.history or self.image or self.editor.toPlainText():
            message += " Connecting starts a separate chat."
        self.hint.setText(message)

    def connect_key(self, checked=False, *, test=False):
        if self.job:
            return
        key = self.secret.text().strip()
        save = bool(key)
        restored, self.restored = self.restored, None
        try:
            profile = connections.selected_profile(self, detect(key))
            provider, spec = profile.identity, profile.spec
            manual = self.manual.text().strip()
            skip = self.manual_only.isChecked()
            if manual and not identifier(manual):
                raise Problem("Check the model ID. Do not enter credentials here.")
            if not spec.listing or skip:
                if test:
                    raise Problem("Manual setup cannot verify access without sending a prompt.")
                if not manual:
                    raise Problem("Enter a model ID from the provider.")
            if profile.service == GO and not (test or self.coding.isChecked()):
                raise Problem("Confirm eligible coding use before connecting to Go.")
            if not key:
                key = (restored[1] if restored and restored[0] == provider else self.vault.read(provider)) or ""
                if not key and not spec.local:
                    raise Problem("No saved key. Paste an API key to connect.", Status.STORAGE)
            if key:
                key = validate(profile.service, key)
                if key in profile.name or key in spec.root or key in manual:
                    raise Problem("Remove credentials from profile, URL and model fields.", Status.INVALID)
            if save and (not spec.listing or skip) and self.vault.read(provider):
                if QMessageBox.question(self, "Replace saved key?",
                        "This configuration cannot verify the replacement key before saving. Replace it anyway?",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            if self.session and self.provider != provider and key and compare_digest(key, self.session.key):
                if QMessageBox.question(self, "Use the same key?",
                        f"Send the active key to {profile.destination}? Only continue if this service issued it.",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
        except Problem as exc:
            self.connection_error(exc.category, str(exc))
            return
        except Exception:
            self.connection_error(Status.STORAGE, f"Cannot read {STORE}. Check permissions.")
            return
        self.pending = (provider, key, save)
        self.secret.clear()
        self.secret.setEchoMode(QLineEdit.Password)
        self.reveal.setText("Show")
        self.set_state(Status.CONNECTING)
        self.hide_recommendation()
        diag = Diagnostics(provider=provider, operation="Model discovery")
        self.start((profile.service, key), f"Checking {profile.title}…", diag=diag,
                   options={"profile": profile, "test": test, "manual": manual,
                            "manual_only": skip, "coding": self.coding.isChecked()})

    def remove_key(self):
        provider = self.choice.currentData()
        if self.job or not provider:
            return
        if QMessageBox.question(self, "Remove saved key",
                                "Remove this configuration and saved key? Saved chats will be kept.") != QMessageBox.Yes:
            return
        try:
            self.vault.remove(provider)
        except Exception:
            self.connection_error(Status.STORAGE, f"Could not remove the key from {STORE}.")
            return
        self.restored = None
        if provider in (self.provider, self.retry_provider):
            self.disconnect_provider()
        self.invalidate(provider)
        self.prefs.profiles.pop(provider, None)
        self.prefs.preferred.pop(provider, None)
        if provider in self.prefs.configured:
            self.prefs.configured.remove(provider)
        if provider == self.prefs.saved_provider:
            self.remember_provider(None)
        self.persist_health()
        self.connect_page()
        self.notice("Saved key removed.")

    def invalidate(self, provider):
        self.prefs.model_health.pop(provider, None)
        self.retry_at = {k: v for k, v in self.retry_at.items() if k[0] != provider}

    def model_changed(self):
        if hasattr(self, "suggest") and self.suggest.isVisible():
            self.hide_recommendation()
        model = self.models.currentData()
        if (self.provider and self.sender() == self.models and not self.change_models and
                not self.job and model is not None and self.remember_pick()):
            old = self.prefs.preferred.get(self.provider)
            if isinstance(model, Model):
                self.prefs.preferred[self.provider] = model.name
            else:
                self.prefs.preferred.pop(self.provider, None)
            if self.prefs.preferred.get(self.provider) != old:
                self.persist_health()
        self.actual_model.setVisible(self.models.currentText() == AUTO_LABEL)
        self.preview_model()
        if isinstance(model, Model):
            self.capability.setVisible(True)
            self.capability.setText(model.label)
            self.models.setToolTip(model.description())
        elif self.models.currentText() == AUTO_LABEL:
            self.capability.setVisible(True)
            self.capability.setText(self.prefs.strategy)
            self.models.setToolTip("Automatically selects the best compatible model from the discovered list.")
        else:
            self.capability.setVisible(False)
            self.capability.clear()
            self.models.setToolTip("")

    def preview_model(self):
        if self.provider and not self.job and self.models.currentData() == AUTO_LABEL:
            model, _ = self.resolve_selected_model(bool(self.image), self.complexity(self.editor.toPlainText()))
            self.actual_model.setText(f"Auto · {model.name}" if model else "No compatible model")

    def complexity(self, prompt):
        if self.image and (len(prompt) > 280 or len(self.history) >= 2):
            return 2
        if len(prompt) > 900 or len(self.history) >= 8:
            return 2
        if self.image or len(prompt) > 280 or self.history:
            return 1
        return 0

    def original_selection(self):
        return (self.provider in SDK_PROVIDERS and self.prefs.strategy == AUTO_LABEL
                and self.prefs.budget is None)

    def input_estimate(self):
        # Rough text planning estimate only, never a billing guarantee.
        chars = sum(len(t) for _, t in self.history[-24:]) + len(self.editor.toPlainText())
        return 64 + (chars + 2) // 3

    def ranked(self, image, complexity):
        return rank(self.provider, self.catalog, self.prefs.model_health, self.prefs.strategy,
                    self.prefs.budget, image, complexity, self.input_estimate(),
                    requested_tokens(self.prefs.response_limit))

    def resolve_selected_model(self, needs_image, complexity):
        data = self.models.currentData()
        if isinstance(data, Model):
            return data, False
        if self.original_selection():
            return choose_model(self.provider, self.catalog, self.prefs.model_health,
                                needs_image=needs_image, complexity=complexity)
        ranked = self.ranked(needs_image, complexity)
        return (ranked[0] if ranked else None), False

    def show_recommendation(self, name, reason=""):
        if not name:
            self.hide_recommendation()
            return
        self.recommended = name
        if self.models.currentData() == AUTO_LABEL:
            self.actual_model.setText(f"Auto · next {name} if you press Send")
        self.suggest_text.setText(f"{reason}. Compatible alternative: {name}. Pricing may differ.")
        self.suggest_btn.setText(f"Use {name}" if len(name) < 16 else "Use model")
        self.suggest_btn.setToolTip("Select this model without resending. Review and press Send when ready.")
        self.suggest.setVisible(True)
        self.suggest_btn.setEnabled(not bool(self.job))
        paint_icons(self, self.prefs.dark)

    def hide_recommendation(self):
        self.recommended = None
        if hasattr(self, "suggest"):
            self.suggest.hide()

    def apply_recommendation(self):
        if not self.recommended or self.job:
            return
        name = self.recommended
        for index in range(self.models.count()):
            data = self.models.itemData(index)
            if isinstance(data, Model) and data.name == name:
                self.models.setCurrentIndex(index)
                self.hide_recommendation()
                self.notice(f"Selected {name}. Press Send to try again. No request was sent.")
                self.editor.setFocus()
                return

    def start(self, args, message, diag=None, options=None, conversation=None):
        self.request_seq += 1
        job = Request(self.api, args, diag, options)
        job.seq = self.request_seq
        job.conversation = conversation
        self.job = job
        job.finished.connect(self.finished)
        job.progress.connect(self.show_progress)
        self.busy(True)
        self.notice(message)
        job.start()

    @Slot(str)
    def show_progress(self, text):
        if self.job and self.sender() == self.job and not self.job.cancelled and self.job.conversation == self.conversation:
            self.partial.setPlainText(text)
            bar = self.partial.verticalScrollBar()
            bar.setValue(bar.maximum())
            self.body.setCurrentWidget(self.partial)

    def busy(self, on):
        self.form_card.setDisabled(on)
        for w in (self.choice, self.secret, self.remove, self.disconnect_btn, self.account, self.settings,
                  self.editor, self.attachment, self.full, self.region, self.suggest_btn,
                  self.sidebar, self.resume):
            w.setDisabled(on)
        self.models.setEnabled(not on and bool(self.provider))
        self.back.setText("Cancel" if on else ("Back to chat" if self.provider else "Open workspace"))
        self.connect_btn.setDisabled(on)
        self.submit.setText("Cancel" if on else "Send")
        self.submit.glyph = "stop" if on else "send"
        paint_icons(self, self.prefs.dark)

    def cancel(self):
        if self.job:
            self.job.cancel()
            self.pending = None
            self.notice("Cancelling…")

    @Slot()
    def finished(self):
        worker, self.job = self.job, None
        pending, self.pending = self.pending, None
        worker.deleteLater()
        if self.closing:
            self.close()
            return
        self.busy(False)
        if self.body.currentWidget() is self.partial:
            self.body.setCurrentIndex(int(bool(self.history)))
        self.partial.clear()
        diag = worker.diag
        if diag is not None:
            self.last_diag = diag
            self.diagnostics.append(diag)
            if worker.error:
                self.last_failure = diag
            elif not worker.cancelled and diag.operation == "Request":
                self.last_success = diag
        stale = worker.conversation is not None and worker.conversation != self.conversation
        if stale:
            # A late reply must never appear in a new conversation.
            if diag is not None and diag.operation == "Request":
                self.usage.record(diag, ok=worker.error is None and not worker.cancelled)
            self.inflight = None
            if not self.job:
                self.notice("New chat")
            return
        if worker.cancelled:
            if diag is not None and diag.operation == "Request":
                self.usage.record(diag, ok=False)
            self.update_connection()
            self.notice("Request cancelled.")
            self.inflight = None
            return
        attempts = worker.options.get("attempts", [])
        recovery = ""
        if attempts:
            for failed, category in attempts:
                self.mark_failure(failed, category, "model")
                record_failure(self.prefs.model_health, self.provider, failed, category, image=bool(self.image))
            recovery = "Fallback after " + ", ".join(f"{m} ({s.value})" for m, s in attempts) + f". Used {diag.model}. "
        if worker.error:
            in_chat = self.pages.currentWidget() is self.chat
            category = worker.error.category
            generation = diag is not None and diag.operation == "Request"
            if generation:
                self.usage.record(diag, ok=False)
                self.mark_failure(diag.model, category, worker.error.scope)
            if (not worker.options.get("test") and category == Status.INVALID and self.provider and
                    (in_chat or (pending and len(pending) == 3 and pending[0] == self.provider
                                 and compare_digest(pending[1], self.session.key)))):
                self.retry_provider = self.provider
                self.session = None
                self.catalog = []
                self.models.clear()
                self.usage.set_active(None)
                self.hide_recommendation()
                if in_chat:
                    self.workspace()
                else:
                    self.connect_page()
            elif generation and self.provider:
                model_name = (diag.model if diag and diag.model else
                              (self.inflight.name if self.inflight else self.models.currentText()))
                scoped = worker.error.scope == "model"
                if worker.error.retry_after:
                    self.retry_at[self.provider, model_name if scoped else None] = (
                        time.monotonic() + worker.error.retry_after)
                if scoped:
                    record_failure(self.prefs.model_health, self.provider, model_name, category,
                                   image=bool(self.image), retry_after=worker.error.retry_after)
                    self.persist_health()
                    if category == Status.UNSUPPORTED_IMAGE and self.image:
                        for index, model in enumerate(self.catalog):
                            if model.name == model_name:
                                self.catalog[index] = replace(model, vision=False)
                                self.models.setItemData(index + 1, self.catalog[index])
                diagnosis = diagnose(category, self.provider, model_name, self.catalog,
                                     self.prefs.model_health, needs_image=bool(self.image),
                                     complexity=self.complexity(pending if isinstance(pending, str) else ""))
                recommended = diagnosis.recommended
                if not self.original_selection():
                    recommended = next((m.name for m in self.ranked(bool(self.image), self.complexity(pending))
                                        if m.name != model_name), None)
                if scoped and recommended:
                    self.show_recommendation(recommended, category.value)
                else:
                    self.hide_recommendation()
            self.inflight = None
            self.connection_error(category, recovery + str(worker.error))
            return
        self.notice()
        if worker.options.get("test"):
            self.update_connection()
            self.notice(f"Model list received ({len(worker.result)}). Key not saved. Generation and billing unverified.")
            return
        if worker.options.get("refresh"):
            self.prefs.model_health.pop(self.provider, None)
            self.set_models(worker.result, self.models.currentText())
            self.update_connection()
            self.notice("Model list refreshed. Generation access remains unverified.")
            return
        if self.pages.currentWidget() is self.login:
            provider, key, save = pending
            previous_provider = self.provider
            temporary = False
            if save:
                try:
                    self.vault.write(provider, key)
                    verified = self.vault.read(provider)
                    if not verified or not compare_digest(verified, key):
                        raise ValueError
                except Exception:
                    self.set_state(Status.STORAGE)
                    if QMessageBox.question(
                            self, Status.STORAGE.value,
                            f"Saving the key in {STORE} could not be verified. "
                            "A copy may already have been written. Use this key in memory "
                            "for this session only? You may need to paste it again after restarting.",
                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                        self.connection_error(Status.STORAGE, "Secure storage unverified. Connection cancelled.")
                        self.inflight = None
                        return
                    temporary = True
            profile = worker.options["profile"]
            if save:
                self.invalidate(provider)
            if profile.name:
                self.prefs.profiles[provider] = profile
            if profile.service not in SDK_PROVIDERS and provider not in self.prefs.configured and not temporary:
                self.prefs.configured.append(provider)
            self.manual_id = worker.options.get("manual", "")
            self.manual_only_active = worker.options.get("manual_only", False)
            self.coding_allowed = worker.options.get("coding", False)
            self.session = Session(provider, key, temporary)
            active = self.archive.active
            if provider != self.retry_provider and not (active and active["provider"] == provider
                                                        and self.history and previous_provider != provider):
                self.reset()
            self.retry_provider = None
            self.set_models(worker.result, self.manual_id)
            if self.manual_id and self.remember_pick():
                self.prefs.preferred[provider] = self.manual_id
            self.hide_recommendation()
            selected, _ = self.resolve_selected_model(False, 0)
            self.usage.set_active(provider, selected.name if selected else None)
            self.inflight = None
            self.workspace()
            self.remember_provider(None if temporary else provider)
            self.persist_health()
            if not profile.spec.listing or worker.options.get("manual_only"):
                self.notice("Manual configuration. API key and model access unverified.")
            elif self.remember_pick() and self.prefs.preferred.get(provider) and self.models.currentIndex() == 0:
                self.notice("Preferred model missing. Review available models before sending.", True)
        else:
            model_name = diag.model if diag and diag.model else (
                self.inflight.name if self.inflight else self.models.currentText())
            if diag is not None and diag.operation == "Request" and diag.outcome == "Pending":
                diag.outcome = "Answer received"
            if model_name:
                self.usage.set_active(self.provider, model_name)
                record_success(self.prefs.model_health, self.provider, model_name,
                               image=bool(self.image), duration=diag.duration if diag else None)
                self.persist_health()
                self.usage.record(diag, ok=True)
                for index, model in enumerate(self.catalog):
                    if model.name == model_name:
                        updated = replace(model, text=True, verified=time.time(), state="Available",
                                          vision=True if self.image else model.vision,
                                          image_verified=bool(self.image) or model.image_verified,
                                          stream_verified=model.stream_verified or bool(worker.options.get("streamed")))
                        self.catalog[index] = updated
                        self.models.setItemData(index + 1, updated)
                        break
                if isinstance(self.models.currentData(), Model) and self.models.currentData().name == model_name:
                    self.model_changed()
            self.inflight = None
            self.update_connection()
            self.hide_recommendation()
            if isinstance(pending, str):
                self.editor.clear()
                self.append_history(pending, worker.result)
                self.resume.setVisible(bool(diag and diag.continuable))
                if self.models.currentData() == AUTO_LABEL:
                    self.actual_model.setText(f"Auto · last used {model_name}")
                self.editor.setFocus()
            notice = recovery + (diag.notice if diag is not None else "")
            if recovery:
                self.actual_model.setText("Last used · " + model_name)
                self.actual_model.show()
            if self.archive.warning and self.archive.enabled and not self.archive.private:
                self.notice(self.archive.warning, True)
            elif notice:
                self.notice(notice)
            else:
                self.notice()

    def mark_failure(self, name, category, scope):
        for index, model in enumerate(self.catalog):
            if model.name == name:
                state = STATES.get(category, "Unverified")
                if category in (Status.DENIED, Status.MODEL_UNAVAILABLE, Status.API_VERSION) and (
                        scope != "model" or self.provider in SDK_PROVIDERS):
                    # Keep manual retries possible where provider scope is ambiguous.
                    state = "Access unconfirmed"
                updated = replace(model, state=state,
                                  vision=False if category == Status.UNSUPPORTED_IMAGE else model.vision)
                self.catalog[index] = updated
                self.models.setItemData(index + 1, updated)
                break

    def append_history(self, prompt, answer):
        from .history import clean
        if self.session and self.session.key:
            prompt, answer = (clean(t, self.session.key) for t in (prompt, answer))
        model = self.last_diag.model if self.last_diag else self.models.currentText()
        try:
            self.archive.append(self.provider, model, prompt, answer,
                                self.session.key if self.session else "")
        except OSError:
            self.archive.warning = "Chat save failed. Check local storage before closing."
        if not self.sidebar.isHidden():
            self.sidebar.refresh()
        first = not self.history
        self.history.extend([("user", prompt), ("assistant", answer)])
        if first:
            self.render()
            return
        self.copy.setVisible(True)
        self.transcript.add("user", prompt, self.prefs.dark)
        self.transcript.add("assistant", answer, self.prefs.dark)
        paint_icons(self.transcript, self.prefs.dark)

    def continue_answer(self):
        if self.job or not self.history or self.resume.isHidden():
            return
        if self.editor.toPlainText():
            self.notice("Keep or clear your draft before continuing.")
            return
        if QMessageBox.question(self, "Continue answer?",
                                "Send a new request with recent chat and any attached screenshot? "
                                "Provider charges may apply.", QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            self.editor.setPlainText("Continue the previous answer from where it stopped.")
            self.send()

    def send(self):
        if self.job:
            self.cancel()
            return
        if not self.provider:
            self.set_state(Status.DISCONNECTED)
            self.notice("Connect a provider before sending.", True)
            return
        if self.archive.active and self.archive.active["provider"] != self.provider:
            self.notice("Connect the original provider or start a new chat. Nothing was sent.", True)
            return
        prompt = self.editor.toPlainText().strip()
        if not prompt and self.image:
            prompt = "Describe and explain this screenshot."
        if not prompt:
            return
        if (self.catalog_time and time.time() - self.catalog_time > TTL and self.profile().spec.listing
                and not self.manual_only_active and self.profile().service not in SDK_PROVIDERS):
            self.notice("Model information expired. Refresh models in Settings before sending.", True)
            return
        if self.session.key and self.session.key in prompt:
            prompt = prompt.replace(self.session.key, "[redacted]")
        complexity = self.complexity(prompt)
        data = self.models.currentData()
        if isinstance(data, Model):
            model = data
            if not model.usable:
                self.connection_error(Status.DENIED, "Choose a compatible model or reconnect to refresh.")
                return
            if self.image and model.vision is False:
                self.notice("Choose an image-capable model or remove the screenshot.", True)
                return
        else:
            if self.prefs.strategy == MODES[-1] or (self.remember_pick() and self.prefs.preferred.get(self.provider)):
                self.notice("Select an available model manually before sending.", True)
                return
            model, cooling = self.resolve_selected_model(bool(self.image), complexity)
            if not model:
                self.notice("No compatible model is available for this request. "
                            "Remove the screenshot or reconnect to refresh models.", True)
                return
        if not within_budget(model, self.prefs.strategy, self.prefs.budget):
            self.notice("Model price is unknown or outside your selected budget. Check Settings.", True)
            return
        if not self.original_selection() and not fits(model, self.input_estimate(), requested_tokens(self.prefs.response_limit)):
            self.notice("Estimated context too long. Shorten the conversation or reduce the response limit.", True)
            return
        wait = max(self.retry_at.get((self.provider, key), 0) for key in (None, model.name)) - time.monotonic()
        if wait > 0:
            self.notice(f"Provider requested a wait. Try again in {int(wait) + 1} seconds.", True)
            return
        if self.models.currentData() == AUTO_LABEL:
            self.actual_model.setText(f"Auto · {model.name}")
            used = self.usage.active_model
            old = next((m for m in self.catalog if m.name == used), None)
            if old and old.name != model.name and (
                    (old.cost is not None and model.cost is not None and model.cost > old.cost)
                    or (old.prices and (not model.prices or any(a > b for a,b in zip(model.prices, old.prices))))):
                self.show_recommendation(model.name, "Higher or unknown cost")
                self.notice("Select this model manually to confirm the higher cost.", True)
                return
            if self.recommended and model.name == self.recommended:
                if any(t in model.name.lower().split("-") for t in ("opus", "pro", "ultra")):
                    self.notice("Review the alternative and select it before retrying. Pricing may differ.")
                    return
        self.pending = prompt
        self.inflight = model
        self.hide_recommendation()
        profile = self.profile()
        model_name = normalize_model(profile.service, model.name)
        diag = Diagnostics(provider=self.provider, model=model_name, operation="Request")
        tokens, _, _ = effective_limit(profile.service, model_name, self.prefs.response_limit,
                                       model.output_limit)
        diag.budget = tokens
        diag.requested_budget = requested_tokens(self.prefs.response_limit)
        dimensions, size = image_metadata(self.image)
        diag.images = 1 if self.image else 0
        diag.dimensions = dimensions
        diag.size = size
        options = {"limit": self.prefs.response_limit, "advertised": model.output_limit,
                   "profile": profile, "entry": model, "coding": self.coding_allowed,
                   "conversation": self.chat_id,
                   "stream": self.prefs.streaming and (profile.service not in SDK_PROVIDERS or self.prefs.stream_sdk)}
        if self.prefs.fallback and self.models.currentData() == AUTO_LABEL:
            ready = [m for m in self.ranked(bool(self.image), complexity)
                     if self.retry_at.get((self.provider, m.name), 0) <= time.monotonic()]
            options["alternatives"] = alternatives(model, ready,
                self.prefs.model_health.get(self.provider, {}), bool(self.image), self.prefs.fallback)
        self.start((profile.service, self.session.key, model_name, self.history[-24:], prompt, self.image),
                   "Waiting for " + self.provider + "…", diag=diag, options=options,
                   conversation=self.conversation)

    def render(self):
        self.privacy.setText(("Private Chat · " if self.archive.private else "") +
                             (f"Send shares recent chat and the attached image with {self.destination()}."
                              if self.provider else "Connect a provider to send a message."))
        self.copy.setVisible(bool(self.history))
        self.body.setCurrentIndex(int(bool(self.history)))
        self.transcript.clear()
        for role, text in self.history:
            self.transcript.add(role, text, self.prefs.dark)
        paint_icons(self.transcript, self.prefs.dark)

    def copy_last(self):
        if self.history:
            QApplication.clipboard().setText(self.history[-1][1])
            self.notice("Response copied.")

    def reset(self):
        self.archive.active = None
        self.resume.hide()
        self.conversation += 1
        self.chat_id = uuid4().hex
        self.cancel()
        self.history.clear()
        self.editor.clear()
        self.detach()
        self.hide_recommendation()
        self.inflight = None
        self.render()
        self.notice("New chat" if not self.job else "Clearing request…")

    def detach(self):
        self.image = None
        self.thumb.clear()
        self.preview_model()
        self.attachment.hide()
        if hasattr(self, "suggest") and self.suggest.isVisible():
            self.hide_recommendation()

    def preview(self):
        if not self.image:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Screenshot preview")
        view = label("")
        pm = QPixmap()
        pm.loadFromData(self.image)
        view.setPixmap(pm.scaled(self.screen().availableSize() * 0.85, Qt.KeepAspectRatio,
                                 Qt.SmoothTransformation))
        QVBoxLayout(dialog).addWidget(view)
        dialog.exec()
        dialog.deleteLater()

    @Slot(int)
    def shortcut(self, which):
        if self.closing or self.capturing or QApplication.activeModalWidget():
            return
        if which in (5, 6):
            self.views.switch("Overlay" if which == 5 else "Desktop")
        elif which == 4:
            if self.views.active.isVisible() and not self.views.active.isMinimized():
                self.views.hide()
            else:
                self.restore()
        elif which == 2:
            self.views.hide()
        elif which == 3:
            self.restore()
        elif not self.job:
            if self.pages.currentWidget() is self.login:
                self.workspace()
            self.capture(which == 1)

    def restore(self):
        if modal := QApplication.activeModalWidget():
            modal.raise_()
            modal.activateWindow()
            return
        self.views.show()

    def capture(self, region):
        if self.job or self.capturing:
            return
        self.capturing = True
        screen = QApplication.screenAt(QCursor.pos()) or self.screen()
        self.views.active.hide()
        QTimer.singleShot(220, lambda: self.take(region, screen))

    def take(self, region, screen):
        if self.closing:
            return
        try:
            if region:
                for display in QApplication.screens():
                    overlay = Region(display)
                    self.overlays.append(overlay)
                    overlay.chosen.connect(self.selected)
                for overlay in self.overlays:
                    overlay.show()
                    overlay.raise_()
                self.overlays[0].activateWindow()
            else:
                self.selected(grab(screen), None)
        except Exception as exc:
            self.selected(None, None)
            self.notice(str(exc) if isinstance(exc, Problem) else "Capture unavailable. Check permissions.", True)

    def selected(self, frame, rect):
        for overlay in self.overlays:
            overlay.dispose()
        self.overlays.clear()
        self.capturing = False
        self.restore()
        if frame is None:
            self.notice("Capture cancelled.")
            return
        try:
            data = encode(frame, rect)
            pixmap = QPixmap()
            if not pixmap.loadFromData(data):
                raise ValueError
            self.thumb.setPixmap(pixmap.scaled(96, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.image = data
            self.attachment.show()
            self.preview_model()
            self.notice("Review the screenshot before sending.")
            self.editor.setFocus()
        except Exception as exc:
            self.notice(str(exc) if isinstance(exc, Problem) else "Could not prepare this screenshot.", True)

    def quit_app(self):
        self.shutdown()
        QApplication.quit()

    def shutdown(self):
        if getattr(self, "_shutdown", False):
            return
        self._shutdown = True
        self.closing = True
        self.views.stop()
        if MAC:
            self.native_menu.deleteLater()
        self.hide()
        self.persist_health() if self.prefs.model_health else None
        self.preview_timer.stop()
        self.session = self.restored = None
        self.set_state(Status.DISCONNECTED)
        self.shortcuts.stop()
        if self.job:
            self.job.cancel()
            self.job.wait(int((OVERALL_TIMEOUT + 5) * 1000))
        self.pending = None
        self.history.clear()
        self.archive.records.clear()
        self.archive.active = None
        for overlay in self.overlays:
            try:
                overlay.dispose()
            except Exception:
                pass
        self.overlays.clear()
        self.capturing = False
        self.detach()
        self.secret.clear()
        self.catalog = []
        self.hide_recommendation()

    def closeEvent(self, event):
        if self.views.background and not self.closing:
            event.ignore()
            self.views.hide()
            return
        if self.job and self.job.isRunning():
            self.closing = True
            self.cancel()
            event.ignore()
            return
        self.shutdown()
        event.accept()
