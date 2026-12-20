"""Connection form and searchable catalog in the existing desktop theme."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QLineEdit, QListWidget,
                               QListWidgetItem, QScrollArea, QSizePolicy, QVBoxLayout)
from .catalog import FREE
from . import TAGLINE
from .design import art, Selector, button, label, panel, paint_icons
from .registry import (REGISTRY, CUSTOM, ZEN, GO, OLLAMA, QWEN, ROUTER, SDK_PROVIDERS,
                       Profile, identifier)
from .status import Problem


def populate(window, selected=None):
    box = window.choice
    query = window.search.text().strip().casefold()
    if query:
        window.advanced = True
    box.blockSignals(True)
    box.clear()
    box.addItem("Detect automatically", "")
    profiles = window.prefs.profiles
    # The original SDK providers keep their positions on the basic connection card.
    if not window.advanced:
        for key in SDK_PROVIDERS:
            box.addItem(key, key)
    saved = set(window.prefs.configured) | set(profiles)
    if window.prefs.saved_provider:
        saved.add(window.prefs.saved_provider)
    groups = {"Configured Providers": [], "Cloud AI": [], "Local AI": [], "Custom Providers": []}
    for key in [*profiles, *REGISTRY]:
        profile = profiles.get(key) or Profile(key)
        if (not window.advanced and key in SDK_PROVIDERS) or query not in profile.title.casefold():
            continue
        category = ("Configured Providers" if key in saved else "Custom Providers" if key == CUSTOM
                    else "Local AI" if REGISTRY[profile.service].local else "Cloud AI")
        groups[category].append((profile.title, key))
    for title, rows in groups.items():
        if rows:
            box.addItem(title, None)
            box.model().item(box.count()-1).setEnabled(False)
            for display, identity in rows:
                box.addItem(display, identity)
    box.setCurrentIndex(max(0, box.findData(selected or "")))
    box.blockSignals(False)
    update_fields(window)


def update_fields(w):
    selected = w.choice.currentData()
    advanced = w.advanced or bool(selected and selected not in SDK_PROVIDERS)
    for widget in (w.search, w.test_btn, w.reveal):
        widget.setVisible(advanced)
    w.note.setVisible(not advanced)
    previous = getattr(w, "_form_provider", None)
    if previous and previous != selected:
        w.secret.clear()
        w.secret.setEchoMode(QLineEdit.Password)
        w.reveal.setText("Show")
    w._form_provider = selected
    saved = w.prefs.profiles.get(selected)
    service = saved.service if saved else selected
    spec = REGISTRY.get(service)
    w.extra.setVisible(bool(advanced and spec and not saved and spec.root))
    w.extra.setChecked(False)
    w.profile_name.clear()
    w.endpoint.clear()
    w.manual.setText(w.prefs.preferred.get(selected, "") if spec and (not spec.listing or service == CUSTOM) else "")
    w.manual_only.setChecked(False)
    w.manual_only.setVisible(service == CUSTOM)
    w.manual.setVisible(bool(advanced and spec))
    w.manual.setPlaceholderText("Model ID (required)" if spec and not spec.listing else
                                "Model ID (optional)")
    w.secret.setPlaceholderText("Optional local server token" if spec and spec.local else "Paste your API key")
    w.coding.setChecked(False)
    w.coding.setVisible(service == GO)
    w.policy.setText({
        GO: "Go is for coding-agent traffic. UP Assist is not a validated client. Console may bill overages if Use balance is enabled.",
        ZEN: "Workspace billing applies. Free-tier chat requires OpenCode.",
        ROUTER: "OpenRouter routes messages and images to an upstream provider. Backup routing is disabled.",
        OLLAMA: "Installed models only. Large models can exceed available memory.",
        QWEN: "Enter your Singapore or Beijing workspace base URL ending in /compatible-mode/v1.",
        CUSTOM: "Enter the base URL including the API version. Only loopback may use HTTP.",
    }.get(service, ""))
    w.policy.setVisible(bool(w.policy.text()))
    w.test_btn.setEnabled(bool(not spec or spec.listing))
    w.test_btn.setToolTip("Retrieve models without saving credentials or generating text." if not spec or spec.listing
                         else "Manual setup has no verified listing endpoint.")
    w.connect_btn.setText("Connect")
    w.target.setText(saved.spec.root if saved else spec.root if spec else "")
    w.target.setVisible(advanced and bool(w.target.text()))
    profile_fields(w)
    if hasattr(w, "editor"):
        w.key_changed()


def profile_fields(w):
    selected = w.choice.currentData()
    spec = REGISTRY.get(selected)
    extra = bool(spec and (not spec.root or w.extra.isChecked()))
    w.profile_name.setVisible(extra)
    w.endpoint.setVisible(extra and (spec.local or not spec.root))
    w.endpoint.setPlaceholderText((spec.root if spec else "") or "API base URL")


def selected_profile(w, detected):
    selected = w.choice.currentData() or detected
    if selected in w.prefs.profiles:
        return w.prefs.profiles[selected]
    if selected not in REGISTRY:
        raise Problem("Choose the provider that issued this key.")
    if not w.profile_name.isHidden():
        name = w.profile_name.text().strip()
        if not name:
            raise Problem("Give this configuration a unique profile name.")
        profile = Profile(selected, name, "" if w.endpoint.isHidden() else w.endpoint.text().strip())
        if any(p.title.casefold() == profile.title.casefold() and p.identity != profile.identity
               for p in w.prefs.profiles.values()):
            raise Problem("This profile name belongs to another endpoint. Choose a different name.")
        if len(w.prefs.profiles) >= 64 and profile.identity not in w.prefs.profiles:
            raise Problem("Profile limit reached. Remove an unused configuration.")
        return profile
    return Profile(selected)


def build(w):
    scroll = QScrollArea()
    scroll.setFrameShape(QScrollArea.NoFrame)
    scroll.setWidgetResizable(True)
    page, col = panel(margin=(16, 6, 16, 4), gap=4)
    scroll.setWidget(page)
    col.addStretch()
    card, form = panel("card", margin=(28, 23, 28, 20), gap=9)
    card.setMaximumWidth(466)
    card.setMinimumWidth(375)
    card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    form.addWidget(label("Connect your AI", "heading"))
    from .system import STORE
    form.addWidget(label(TAGLINE))
    form.addSpacing(9)
    form.addWidget(label("Provider", "title"))
    w.search = QLineEdit()
    w.search.setPlaceholderText("Search providers or profiles")
    form.addWidget(w.search)
    w.choice = Selector()
    w.choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    w.choice.setMaxVisibleItems(12)
    form.addWidget(w.choice)
    w.target = label("", wrap=True)
    w.target.setTextInteractionFlags(Qt.TextSelectableByMouse)
    form.addWidget(w.target)
    w.extra = QCheckBox("Create a separate profile")
    w.profile_name, w.endpoint = QLineEdit(), QLineEdit()
    w.profile_name.setPlaceholderText("Profile name")
    w.policy = label("", wrap=True)
    w.coding = QCheckBox("Use only for eligible coding requests")
    for field in (w.extra, w.profile_name, w.endpoint, w.policy, w.coding):
        form.addWidget(field)
    form.addWidget(label("API key", "title"))
    row, line = panel(row=True, gap=4)
    w.secret = QLineEdit()
    w.secret.setEchoMode(QLineEdit.Password)
    w.secret.textChanged.connect(w.key_changed)
    w.secret.returnPressed.connect(w.connect_key)
    line.addWidget(w.secret, 1)

    def toggle():
        hidden = w.secret.echoMode() == QLineEdit.Password
        w.secret.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)
        w.reveal.setText("Hide" if hidden else "Show")

    w.reveal = button("Show", "", toggle, "light")
    line.addWidget(w.reveal)
    form.addWidget(row)
    w.manual = QLineEdit()
    w.manual_only = QCheckBox("Skip listing and use an unverified ID")
    # Only new controls need an explicit outline on a light card with a dark Windows theme.
    for control in (w.extra, w.manual_only, w.coding):
        control.setStyleSheet("QCheckBox::indicator:unchecked {border:1px solid #858aaa;border-radius:4px;}"
                              "QCheckBox::indicator:checked {background:#5056dc;border-radius:4px;}")
    w.manual_only.toggled.connect(lambda: w.key_changed())
    form.addWidget(w.manual)
    form.addWidget(w.manual_only)
    w.hint = label("", wrap=True)
    form.addWidget(w.hint)
    row, actions = panel(row=True, gap=5)
    w.test_btn = button("Test Connection", "", lambda: w.connect_key(test=True), "light")
    w.connect_btn = button("Connect", "next", w.connect_key, "primary")
    actions.addWidget(w.test_btn)
    actions.addWidget(w.connect_btn, 1)
    form.addWidget(row)
    manage, actions = panel(row=True, gap=2)
    w.remove = button("Remove saved key", "", w.remove_key)
    w.disconnect_btn = button("Disconnect", "", w.disconnect_provider)
    actions.addWidget(w.remove)
    actions.addWidget(w.disconnect_btn)
    form.addWidget(manage)
    w.note, line = panel("tint", True, 12, 10)
    w.note.setMinimumHeight(92)
    lock = label("")
    lock.setPixmap(art("lock", "#8287dc", 21))
    line.addWidget(lock)
    line.addWidget(label(f"Key storage uses {STORE}. Connect checks model access with the selected provider. "
                         "Billing and credits are not verified.", wrap=True), 1)
    form.addWidget(w.note)
    center, strip = panel(row=True, gap=0)
    strip.addStretch(1)
    strip.addWidget(card, 5)
    strip.addStretch(1)
    col.addWidget(center)
    w.back = button("Open workspace", "", w.workspace)
    col.addWidget(w.back, 0, Qt.AlignHCenter)
    col.addStretch()
    w.form_card = card
    w.advanced = False
    w.choice.currentIndexChanged.connect(lambda: update_fields(w))
    w.extra.toggled.connect(lambda: profile_fields(w))
    w.extra.toggled.connect(lambda: w.secret.clear())
    w.manual_only.toggled.connect(w.test_btn.setDisabled)
    w.endpoint.textEdited.connect(lambda: w.secret.clear())
    w.profile_name.textEdited.connect(lambda: w.secret.clear())
    w.search.textChanged.connect(lambda: populate(w))
    populate(w)
    return scroll


class Models(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.setWindowTitle("Models")
        self.resize(510, min(650, main.screen().availableGeometry().height()-60))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(label("Models", "heading"))
        model = next(iter(main.ranked(bool(main.image), 0)), None)
        layout.addWidget(label("Recommended model · " + (model.name if model else "None eligible"), "title", True))
        layout.addWidget(label(main.profile().destination + " · " + main.verification(), wrap=True))
        self.query = QLineEdit()
        self.query.setPlaceholderText("Search model IDs")
        self.filter = Selector()
        self.filter.addItems(["All models", "Vision", "Text only", "Verified", "Streaming", "Reasoning", FREE])
        self.list = QListWidget()
        self.details = label("", wrap=True)
        for widget in (self.query, self.filter, self.list, self.details):
            layout.addWidget(widget)
        bar, row = panel(row=True, gap=4)
        row.addWidget(button("Refresh Models", "", self.refresh, "light"))
        row.addStretch()
        self.use = button("Select model", "", self.choose, "primary")
        row.addWidget(self.use)
        layout.addWidget(bar)
        self.query.textChanged.connect(self.fill)
        self.filter.currentIndexChanged.connect(self.fill)
        self.list.currentRowChanged.connect(self.describe)
        self.list.itemDoubleClicked.connect(self.choose)
        self.fill()
        paint_icons(self, main.prefs.dark)

    def fill(self):
        self.list.clear()
        for i, model in enumerate(self.parent().catalog):
            include = (True, model.vision, model.vision is False, model.verified,
                       model.streaming or model.stream_verified, model.reasoning, model.free)
            if self.query.text().casefold() in model.name.casefold() and include[self.filter.currentIndex()]:
                item = QListWidgetItem(model.name + "   /   " + model.state)
                item.setData(Qt.UserRole, i)
                self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.describe()

    def describe(self):
        item = self.list.currentItem()
        model = self.parent().catalog[item.data(Qt.UserRole)] if item else None
        self.details.setText(model.description() if model else "No matching models.")
        self.use.setEnabled(bool(model and model.usable))

    def choose(self):
        if self.use.isEnabled():
            self.parent().models.setCurrentIndex(self.list.currentItem().data(Qt.UserRole) + 1)
            self.accept()

    def refresh(self):
        self.accept()
        self.parent().refresh_models()
