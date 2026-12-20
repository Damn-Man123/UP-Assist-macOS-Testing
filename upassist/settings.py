from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QLineEdit,
                               QPlainTextEdit, QScrollArea, QSlider, QTabWidget, QVBoxLayout)

from .design import button, label, panel, paint_icons
from .limits import DEFAULT_LIMIT, LIMIT_ORDER, limit_label, limit_name
from .providers import Problem, has_sdk
from .registry import REGISTRY
from .catalog import MODES
from .shortcuts import ShortcutRecorder
from .system import MAC, DEFAULTS, ACTIONS, STORE, REMEMBER, VIEWS, normalize, shortcut_label
from . import startup


class Settings(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(448)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        outer.setSpacing(14)
        outer.addWidget(label("Settings", "heading"))
        tabs = self.tabs = QTabWidget()
        tabs.setUsesScrollButtons(True)
        outer.addWidget(tabs)
        def add_tab(page, title):
            scroll = QScrollArea()
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            tabs.addTab(scroll, title)

        prefs = parent.prefs
        general, col = panel(margin=20, gap=12)
        add_tab(general, "General")
        self.dark = QCheckBox("Dark theme")
        self.dark.setChecked(prefs.dark)
        self.top = QCheckBox("Always on top")
        self.top.setChecked(prefs.pin)
        col.addWidget(self.dark)
        col.addWidget(self.top)
        col.addWidget(label("Response limit", "title"))
        self.limit = QComboBox()
        for name in LIMIT_ORDER:
            self.limit.addItem(limit_label(name), name)
        self.limit.setCurrentIndex(max(0, self.limit.findData(
            prefs.response_limit if prefs.response_limit in LIMIT_ORDER else DEFAULT_LIMIT)))
        self.limit.setAccessibleName("Response limit")
        col.addWidget(self.limit)
        col.addWidget(label("Maximum output tokens per answer. The selected provider and model may "
                            "enforce a lower limit. Models with hidden reasoning share this budget.",
                            "muted", True))
        col.addWidget(label("Connection", "title"))
        col.addWidget(label((parent.profile().name or parent.provider) if parent.provider else "Disconnected"))
        col.addWidget(label("To switch providers or replace a key, open Connections. "
                            "Connecting starts a new chat.", "muted", True))
        col.addWidget(button("Connections", "key", self.connections, "light"))
        col.addWidget(label("API Usage", "title"))
        self.usage_label = label(parent.usage.summary_text(), "muted", True)
        self.usage_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        col.addWidget(self.usage_label)
        col.addWidget(label("Kept in memory for this application session. Unavailable means the "
                            "provider omitted the value.", "muted", True))
        col.addWidget(label("Provider and model options", "title"))
        col.addWidget(button("Provider settings", "key", self.provider_settings, "light"))
        if parent.provider:
            col.addWidget(label(parent.state.value + " · " + parent.verification(), wrap=True))
            col.addWidget(button("Browse and refresh models", "", self.browse_models, "light"))
        col.addWidget(label("Model selection", "title"))
        self.strategy = QComboBox()
        self.strategy.addItems(MODES)
        self.strategy.setCurrentText(prefs.strategy)
        col.addWidget(self.strategy)
        col.addWidget(label("Choose Auto in chat to apply this preference. New providers remember manual picks per profile. "
                            "Quality uses reasoning and context as estimates. Speed uses previous response times.",
                            wrap=True))
        col.addWidget(label("Maximum USD per million tokens", "title"))
        self.budget = QLineEdit()
        self.budget.setPlaceholderText("No price ceiling")
        if prefs.budget is not None:
            self.budget.setText(str(prefs.budget))
        col.addWidget(self.budget)
        col.addWidget(label("Caps each listed text rate. A ceiling excludes unknown prices. "
                            "Image costs and provider fees may differ. This is not a spending guarantee.", wrap=True))
        col.addWidget(label("Automatic fallback", "title"))
        self.fallback = QComboBox()
        self.fallback.addItems(["Off · suggest only", "One alternative", "Up to two alternatives"])
        self.fallback.setCurrentIndex(prefs.fallback)
        col.addWidget(self.fallback)
        col.addWidget(label("Only after a rejected Auto request. Alternatives must have zero advertised rates "
                            "on the same connection. Partial answers are never resent.", wrap=True))
        self.stream = QCheckBox("Stream responses where supported")
        self.stream.setChecked(prefs.streaming)
        col.addWidget(self.stream)
        self.stream_sdk = QCheckBox("Also stream OpenAI, Claude and Gemini")
        self.stream_sdk.setChecked(prefs.stream_sdk)
        col.addWidget(self.stream_sdk)
        self.remember = QCheckBox("Remember picks for OpenAI, Claude and Gemini")
        self.remember.setChecked(prefs.remember)
        col.addWidget(self.remember)
        col.addWidget(label("Streaming uses direct HTTP. Turn it off if your endpoint rejects streaming.", wrap=True))
        col.addStretch()
        shortcuts, col = panel(margin=18)
        add_tab(shortcuts, "Shortcuts")
        col.addWidget(label("Global shortcuts", "title"))
        col.addWidget(label("Click a field and press your shortcut. Release to set it. "
                            "Esc cancels. Backspace clears.", "muted", True))
        form = QFormLayout()
        self.fields = []
        self.mode_fields = []
        for index, title in enumerate(ACTIONS):
            value = prefs.keys[index] if index < len(prefs.keys) else ""
            field = ShortcutRecorder(title, value)
            field.changed.connect(self.validate_fields)
            field.invalid.connect(self.recording_error)
            (self.fields if index < len(DEFAULTS) else self.mode_fields).append(field)
            form.addRow(title, field)
        col.addLayout(form)
        col.addWidget(button("Restore defaults", "", self.defaults, "light"))
        if MAC:
            col.addWidget(label("⌘ Command   ⌥ Option   ⌃ Control   ⇧ Shift", "muted", True))
        col.addStretch()
        about, col = panel(margin=18)
        add_tab(about, "About")
        col.addWidget(label(prefs.about(), "muted", True))
        col.addWidget(label("Provider connections", "title"))
        for provider in REGISTRY:
            col.addWidget(label(provider + ("   /   SDK" if has_sdk(provider) else "   /   Direct HTTPS" if REGISTRY[provider].root.startswith("https:") else "   /   Direct API")))
        if MAC:
            col.addWidget(label("Screen Recording permission is required for screenshots. "
                                "Global shortcuts use native hotkey registration and may use a "
                                "listen-only Input Monitoring event tap. If prompted or if shortcuts "
                                "do not respond, allow Input Monitoring and Screen Recording in "
                                "System Settings → Privacy & Security, then return to UP Assist.", "muted", True))
        col.addStretch()
        diagnostics, col = panel(margin=18, gap=10)
        add_tab(diagnostics, "Diagnostics")
        col.addWidget(label("Technical diagnostics", "title"))
        col.addWidget(label("Safe request metadata for bug reports. API keys, authorization headers, "
                            "conversation contents, screenshots, base64 image data and internal "
                            "reasoning are never included.", "muted", True))
        self.diag_view = QPlainTextEdit()
        self.diag_view.setObjectName("diagnostics")
        self.diag_view.setReadOnly(True)
        self.diag_view.setMinimumHeight(250)
        self.diag_view.setAccessibleName("Technical diagnostics")
        self.reports = QComboBox()
        self.reports.setAccessibleName("Recent requests")
        self.reports.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        records = list(reversed(parent.diagnostics))
        if parent.last_diag and parent.last_diag not in records:
            records.insert(0, parent.last_diag)
        for pinned in (parent.last_failure, parent.last_success):
            if pinned and pinned not in records:
                records.append(pinned)
        for record in records:
            self.reports.addItem(f"{record.timestamp}  {record.provider}  {record.outcome}", record.report())
        col.addWidget(self.reports)
        self.reports.currentIndexChanged.connect(
            lambda: self.diag_view.setPlainText(self.reports.currentData()))
        self.diag_view.setPlainText(self.reports.currentData() or "No requests recorded yet.")
        col.addWidget(self.diag_view)
        col.addWidget(button("Copy Diagnostics", "copy", self.copy_diagnostics, "light"))
        col.addStretch()
        page, col = panel(margin=18, gap=10)
        add_tab(page, "Window && Overlay")
        self.window_options(col, parent)
        if parent.job:
            tabs.setCurrentIndex(tabs.count() - 1)
            tabs.setTabEnabled(0, False)
        self.message = label("", "error", True)
        outer.addWidget(self.message)
        row, layout = panel(row=True)
        layout.addStretch()
        layout.addWidget(button("Cancel", "", self.reject))
        self.save_button = button("Save settings", "", self.save, "primary")
        layout.addWidget(self.save_button)
        outer.addWidget(row)
        self.resize(min(625, parent.screen().availableGeometry().width() - 32),
                    min(720, parent.screen().availableGeometry().height() - 90))
        self.setSizeGripEnabled(True)
        paint_icons(self, prefs.dark)

    def window_options(self, col, main):
        prefs = main.prefs
        col.addWidget(label("Startup mode", "title"))
        self.start_mode = QComboBox()
        self.start_mode.addItems([REMEMBER, *VIEWS])
        self.start_mode.setCurrentText(prefs.startup_mode)
        self.start_mode.setAccessibleName("Startup mode")
        col.addWidget(self.start_mode)
        self.login_start = QCheckBox("Start with " + ("macOS" if MAC else "Windows"))
        col.addWidget(self.login_start)
        try:
            self.registered = startup.registered()
            self.login_start.setChecked(self.registered)
            self.login_start.setEnabled(bool(startup.executable()))
        except OSError:
            self.registered = False
            self.login_start.setEnabled(False)
        if not self.login_start.isEnabled():
            col.addWidget(label("Login startup requires an installed app and access to login settings.", wrap=True))
        row, line = panel(row=True)
        self.percent = label("", "title")
        line.addWidget(self.percent, 1)
        line.addWidget(button("Reset to 100%", "", lambda: self.opacity.setValue(100), "light"))
        col.addWidget(row)
        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(30, 100)
        self.opacity.setAccessibleName("Overlay opacity")
        self.opacity.valueChanged.connect(self.preview)
        self.opacity.setValue(prefs.opacity)
        self.rejected.connect(lambda: self.preview(prefs.opacity))
        col.addWidget(self.opacity)
        col.addWidget(label("Open Overlay Mode for a live preview. Desktop and Mini stay at 100%.", wrap=True))
        self.click = QCheckBox("Enable click-through for this overlay")
        self.click.setEnabled(main.views.mode == "Overlay" and main.views.available()
                              and bool(main.views.recovery_key()))
        col.addWidget(self.click)
        col.addWidget(label("Requires Overlay Mode, the tray or menu bar and a registered Show shortcut. "
                            "Choose Open UP Assist or press Show (" + shortcut_label(prefs.keys[3]) +
                            ") to regain control. Opening Settings turns it off.", wrap=True))
        self.reset_positions = button("Reset window positions", "", self.queue_reset, "light")
        self.reset_positions.setCheckable(True)
        col.addWidget(self.reset_positions)
        col.addStretch()

    def queue_reset(self, checked):
        self.reset_positions.setText("Positions will reset on save" if checked else "Reset window positions")

    def preview(self, value):
        self.percent.setText(f"Overlay opacity   {value}%")
        if self.parent().views.mode == "Overlay":
            self.parent().setWindowOpacity(value / 100)

    def connection_window(self):
        self.reject()
        if self.parent().views.mode == "Mini":
            self.parent().views.switch("Overlay")

    def provider_settings(self):
        self.connection_window()
        self.parent().connect_page(advanced=True)

    def browse_models(self):
        self.reject()
        self.parent().browse_models()

    def connections(self):
        self.connection_window()
        self.parent().connect_page()

    def defaults(self):
        for field in self.mode_fields:
            field.assign("")
        for field, value in zip(self.fields, DEFAULTS):
            field.assign(value)
        self.validate_fields()

    def recording_error(self, message):
        self.message.setText(message)
        self.save_button.setEnabled(False)

    def validate_fields(self):
        try:
            keys = normalize([field.combo for field in self.fields + self.mode_fields])
            if not any(keys[5:]):
                keys = keys[:5]
        except ValueError as error:
            self.recording_error(str(error))
            return None
        self.message.clear()
        self.save_button.setEnabled(True)
        return keys

    def copy_diagnostics(self):
        QApplication.clipboard().setText(self.diag_view.toPlainText())
        self.message.setObjectName("muted")
        self.message.style().polish(self.message)
        self.message.setText("Diagnostics copied.")

    def save(self):
        main = self.parent()
        prefs = main.prefs
        keys = self.validate_fields()
        if keys is None:
            return
        try:
            rate = float(self.budget.text()) if self.budget.text().strip() else None
            if rate is not None and not 0 <= rate <= 100000:
                raise ValueError
        except ValueError:
            self.message.setText("Use a rate between 0 and 100000 or leave the field blank.")
            return
        limit = limit_name(self.limit.currentData() or self.limit.currentText())
        try:
            main.shortcuts.start(keys)
        except Exception as error:
            self.message.setText(str(error) if isinstance(error, Problem) else "Shortcut registration failed.")
            return
        previous = prefs.keys, prefs.dark, prefs.pin, prefs.response_limit
        old_window = prefs.startup_mode, prefs.opacity
        prefs.startup_mode = self.start_mode.currentText()
        prefs.opacity = self.opacity.value()
        old_ai = (prefs.strategy, prefs.fallback, prefs.budget, prefs.streaming, prefs.stream_sdk, prefs.remember)
        prefs.strategy = self.strategy.currentText()
        prefs.fallback = self.fallback.currentIndex()
        prefs.budget = rate
        prefs.streaming = self.stream.isChecked()
        prefs.stream_sdk = self.stream_sdk.isChecked()
        prefs.remember = self.remember.isChecked()
        prefs.keys = keys
        prefs.dark = self.dark.isChecked()
        prefs.pin = self.top.isChecked()
        prefs.response_limit = limit
        changed = False
        try:
            if self.login_start.isChecked() != self.registered:
                startup.set_registered(self.login_start.isChecked())
                changed = True
            prefs.save()
        except OSError:
            prefs.startup_mode, prefs.opacity = old_window
            prefs.keys, prefs.dark, prefs.pin, prefs.response_limit = previous
            prefs.strategy, prefs.fallback, prefs.budget, prefs.streaming, prefs.stream_sdk, prefs.remember = old_ai
            try:
                main.shortcuts.start(prefs.keys)
                if changed:
                    startup.set_registered(self.registered)
            except Exception:
                self.message.setText("Could not restore all settings. Check shortcuts and login startup.")
                return
            self.message.setText("Could not save settings. Check login startup. Previous shortcuts restored.")
            return
        self.accept()
        main.apply_settings(save=False)
        if not main.job:
            main.model_changed()
        if self.reset_positions.isChecked():
            main.views.reset()
        if self.click.isChecked():
            main.views.set_passthrough(True)
            if not main.views.passthrough:
                main.notice("Click-through unavailable. Check the tray and Show shortcut.", True)
