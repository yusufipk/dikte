"""The first-run setup: one service and its key, or one model on this computer.

Settings holds every option there is, which is the wrong first screen for
somebody who only wants to talk and see text. This dialog asks for the one
thing transcription cannot run without and leaves the rest at its defaults.
It writes through the Settings window's own form and its Apply, so what it
saves is exactly what Settings would have saved, and the full form stays one
link away.
"""

import threading

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from . import api, ggml, theme, widgets
from . import config as cfg
from .i18n import percent, t

# The services offered here, OpenRouter first: its one key also writes meeting
# minutes and cleans transcripts up, so it is the one that needs nothing else.
# OpenRouter and OpenAI are providers of their own; the rest are presets of
# the Custom server provider and are saved as one.
CLOUD = ("openrouter", "openai", "groq", "gemini", "requesty")
# Where each service hands out its keys.
KEY_PAGES = {
    "openrouter": "https://openrouter.ai/settings/keys",
    "openai": "https://platform.openai.com/api-keys",
    "groq": "https://console.groq.com/keys",
    "gemini": "https://aistudio.google.com/apikey",
    "requesty": "https://app.requesty.ai/api-keys",
}
# The services whose key can clean the transcript up as well, so choosing one
# of them turns cleanup on with nothing more to set up.
CLEANS = ("openrouter", "gemini", "requesty")


def service_name(name):
    """What a named provider or a Custom server preset is called on screen."""
    if name in cfg.PRESETS:
        return t(cfg.PRESETS[name].service)
    return t(cfg.TRANSCRIBERS[name].service)


# The model's own name; its file is left to the tooltip and to Advanced.
friendly_model = ggml.model_title
rough_size = ggml.rough_size


def memory_need(size):
    """About how much memory a whisper model of `size` bytes takes once
    loaded: the weights and the working buffers around them. An estimate
    fitted to whisper.cpp's published figures (75 MB of tiny needs about
    270 MB, 2.9 GB of large about 3.9 GB), not a measurement."""
    return int(size * 1.2 + 250 * 1024 * 1024)


def refusal(provider, exc):
    """What a failed key test says: its first line is shown, the rest waits
    in the tooltip. The key is right here, so a refused one is not sent to
    Settings the way api.explain() words it for a dictation."""
    if exc.status in (401, 403):
        return (t("{service} rejected this key. Check the key.", service=service_name(provider))
                + f"\nHTTP {exc.status}")
    return str(exc)


class SetupDialog(QDialog):
    """`route` is "cloud" or "local". `finished_setup` fires once transcription
    is set up and saved."""

    finished_setup = pyqtSignal()
    _checked = pyqtSignal(bool, str)

    def __init__(self, settings, route="cloud", parent=None, open_full=None):
        super().__init__(parent)
        # How much taller _fit has made the dialog, to give back.
        self._grown = 0
        self.settings = settings
        # How the full Settings window is opened, so it comes up the way the
        # application always opens it.
        self._open_settings = open_full
        self.conf = settings.conf
        self.route = route
        # The keys a service turned down, each with the service.
        self._refused = set()
        self._testing = False
        self.setWindowTitle(t("Set up transcription"))
        theme.apply(self, self.conf["theme"])
        column = QVBoxLayout(self)
        column.setContentsMargins(*[widgets.DIALOG_PAD] * 4)
        column.setSpacing(12)
        heading = QLabel(t("Connect a transcription service") if route == "cloud"
                         else t("Transcribe on this computer"))
        heading.setObjectName("editortitle")
        column.addWidget(heading)
        if route == "cloud":
            self._cloud(column)
        else:
            self._local(column)
        self.full = QPushButton(t("All model settings"))
        self.full.setObjectName("link")
        self.full.setCursor(Qt.CursorShape.PointingHandCursor)
        self.full.setAutoDefault(False)
        self.full.clicked.connect(self._open_full)
        cancel = QPushButton(t("Cancel"))
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.go = QPushButton(t("Save and start") if route == "cloud"
                              else t("Download and use"))
        self.go.setObjectName("primary")
        self.go.setAutoDefault(False)
        self.go.clicked.connect(self._save_cloud if route == "cloud" else self._local_next)
        column.addSpacing(6)
        column.addLayout(widgets.dialog_buttons(cancel, self.go, link=self.full))
        self._checked.connect(self._on_checked)
        self.setMinimumWidth(520)
        # After every widget exists: filling the key in calls _sync, which
        # reads the button above.
        if route == "cloud":
            self._service_changed()
        self._sync()

    # ---- a service and its key ------------------------------------------

    def _cloud(self, column):
        # A grid, so that both fields end where the column after them starts.
        grid = QGridLayout()
        grid.setVerticalSpacing(10)
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(1, 1)
        self.service = QComboBox()
        for name in CLOUD:
            self.service.addItem(service_name(name), name)
        self.service.setItemData(0, t("One key also writes meeting minutes and cleans "
                                      "transcripts up."), Qt.ItemDataRole.ToolTipRole)
        self.service.currentIndexChanged.connect(self._service_changed)
        get_key = QPushButton(t("Get a key"))
        get_key.setObjectName("link")
        get_key.setCursor(Qt.CursorShape.PointingHandCursor)
        get_key.setAutoDefault(False)
        get_key.setToolTip(t("Opens the service's key page in your browser."))
        get_key.clicked.connect(self._get_key)
        grid.addWidget(QLabel(t("Service")), 0, 0)
        grid.addWidget(self.service, 0, 1, 1, 2)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText(t("Paste your key"))
        self.key.setAccessibleName(t("Key"))
        self.key.textChanged.connect(self._key_typed)
        self.test = QPushButton(t("Test"))
        self.test.setAutoDefault(False)
        self.test.clicked.connect(self._test)
        grid.addWidget(QLabel(t("Key")), 1, 0)
        grid.addWidget(self.key, 1, 1)
        # Test, or while there is no key to try, where to get one.
        self.get_key = get_key
        grid.addWidget(self.test, 1, 2)
        grid.addWidget(get_key, 1, 2)
        for button in (self.test, get_key):
            policy = button.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            button.setSizePolicy(policy)
        self.answer = widgets.StatusLine()
        # In a refusal: Test has the place where the first key is offered.
        self.another_key = QPushButton(t("Get a key"))
        self.another_key.setObjectName("link")
        self.another_key.setCursor(Qt.CursorShape.PointingHandCursor)
        self.another_key.setAutoDefault(False)
        self.another_key.setToolTip(get_key.toolTip())
        self.another_key.clicked.connect(self._get_key)
        self.answer.notice.add_action(self.another_key)
        grid.addWidget(self.answer, 2, 1, 1, 2)
        column.addLayout(grid)

    def provider(self):
        return self.service.currentData() if self.route == "cloud" else "local"

    def _stored_key(self, name):
        """The key Settings already holds for a service or preset, as typed."""
        settings = self.settings
        if name in cfg.PRESETS:
            # A job showing that preset holds the key as typed now.
            for role, shown in settings._preset_shown.items():
                if shown == name:
                    return settings._preset_widgets[role]["key"].text()
            return settings._custom_values.get(cfg.PRESETS[name].key, "")
        field = settings._key_fields.get(name)
        return field.text() if field is not None else ""

    def _service_changed(self, *_):
        # A key already in Settings for this service is offered again rather
        # than asked for twice.
        self.key.setText(self._stored_key(self.provider()))
        self._sync()   # the text may be the same, the service is not
        self._answer()

    def _key_typed(self, *_):
        # What was said of the last key says nothing of this one.
        self._sync()
        if self.answer.text():
            self._answer()

    def _get_key(self):
        QDesktopServices.openUrl(QUrl(KEY_PAGES[self.provider()]))

    def _test(self):
        provider = self.provider()
        typed = self.key.text().strip()
        key = typed or self._environment_key()
        base = (self.conf.get(f"{provider}_base_url", cfg.PRESETS[provider].base_url)
                if provider in cfg.PRESETS else self.conf[cfg.TRANSCRIBERS[provider].url])
        self._testing = True
        self._sync()
        self._tested, self._tested_key = provider, typed
        self._answer(t("Trying…"))
        from .settings_ui import key_check

        def work():
            try:
                answer = key_check(provider, key, base)
                self._refused.discard((provider, key))
                self._checked.emit(True, answer)
            except api.ApiError as exc:
                if exc.status in (401, 403):
                    self._refused.add((provider, key))
                self._checked.emit(False, refusal(provider, exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_checked(self, ok, message):
        self._testing = False
        self._sync()
        if getattr(self, "_tested", None) != self.provider():
            return  # the answer is about a service no longer picked
        if getattr(self, "_tested_key", None) not in (None, self.key.text().strip()):
            return  # or about a key no longer in the field
        if ok:
            self._answer(message)
        else:
            said = message.splitlines()[0]
            key = self.key.text().strip() or self._environment_key()
            refused = (self.provider(), key) in self._refused
            self.another_key.setVisible(refused)
            self._answer("", widgets.first_sentence(said) if refused else said, message, "danger")
            # Straight to what has to change: pasting replaces the key.
            self.key.setFocus()
            self.key.selectAll()

    def _answer(self, *what):
        self._refit()
        self.answer.set(*what)

    def _refit(self):
        """Before what the dialog says changes: note its own height, and fit
        it once the change is laid out. Not on screen yet, it takes the
        height it needs when it is shown."""
        if not self.isVisible():
            return
        self._own = self.height() - self._grown
        # A bound method: Qt drops the call if the dialog is deleted first.
        QTimer.singleShot(0, self._fit)

    def _fit(self):
        """As tall as what it says now: Qt gives a dialog on screen no more
        height for a wrapped line that appears in it, and the line is cut.
        What was added goes again with the line."""
        layout = self.layout()
        layout.activate()
        needed = (layout.totalHeightForWidth(self.width()) if layout.hasHeightForWidth()
                  else layout.totalSizeHint().height())
        height = max(self._own, needed)
        self._grown = height - self._own
        if height != self.height():
            self.resize(self.width(), height)

    def _save_cloud(self):
        provider, key = self.provider(), self.key.text().strip()
        settings = self.settings
        if provider in cfg.PRESETS:
            settings.transcribe_provider.setCurrentIndex(
                settings.transcribe_provider.findData("custom"))
            self._use_preset("transcribe", provider, key)
        else:
            settings.transcribe_provider.setCurrentIndex(
                settings.transcribe_provider.findData(provider))
            settings._key_fields[provider].setText(key)
        self._sensible_cleanup(provider)
        self._finish()

    # ---- a model on this computer ---------------------------------------

    def _local(self, column):
        from .settings_ui import LocalModelBox
        # The full box does the work (the engine, the model, the downloads),
        # folded under Advanced: what this dialog shows is the one model it
        # recommends and one button that fetches everything it needs.
        self.box = LocalModelBox(ggml.WHISPER, t("On this machine"), ggml.whisper_models,
                                 ggml.whisper_model_path, offers=False)
        self.box.custom_binary = self.settings.local_whisper.custom_binary
        # One button here does both downloads, so the box has none: its rows
        # say what is missing. Fetching one of the two is for Settings.
        self.box.program_label.setObjectName("muted")
        self.box.load(self.conf["local_model"] or ggml.SUGGESTED_WHISPER)
        self.box.changed.connect(self._local_progress)
        self.box.program_changed.connect(self._local_progress)
        self.box._progress.connect(self._show_progress)
        self.box._finished.connect(self._download_ended)
        self.box._installed.connect(self._download_ended)

        summary = QHBoxLayout()
        summary.setSpacing(14)
        summary.addWidget(widgets.Badge("chip", "accent", 40), 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.model_name = QLabel()
        self.model_name.setTextFormat(Qt.TextFormat.PlainText)
        self.model_name.setObjectName("tiletitle")
        top.addWidget(self.model_name)
        self.recommended = QLabel(t("Recommended"))
        self.recommended.setObjectName("badgeText")
        self.recommended.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.recommended.setToolTip(t("The model this computer runs best."))
        top.addWidget(self.recommended)
        top.addStretch(1)
        text.addLayout(top)
        self.model_facts = QLabel()
        self.model_facts.setObjectName("muted")
        text.addWidget(self.model_facts)
        text.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        summary.addLayout(text, 1)
        column.addLayout(summary)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.hide()
        column.addWidget(self.progress)
        self.local_status = widgets.StatusLine()
        column.addWidget(self.local_status)

        # Whether anything still leaves the computer: transcription is local
        # now, but cleanup may go on sending the text to a service.
        self.privacy = QLabel()
        self.privacy.setObjectName("muted")
        self.privacy.setWordWrap(True)
        column.addWidget(self.privacy)
        # Said as what stays on, ticked: unticking it is what keeps the text
        # on this computer as well.
        self.cleanup_keep = QCheckBox()
        self.cleanup_keep.setChecked(True)
        self.cleanup_keep.setToolTip(t(
            "Cleanup can be set up on this computer later, in Settings."))
        self.cleanup_keep.toggled.connect(self._show_privacy)
        column.addWidget(self.cleanup_keep)

        advanced = QWidget()
        inside = QVBoxLayout(advanced)
        inside.setContentsMargins(0, 4, 0, 0)
        inside.addWidget(self.box)
        self.advanced = widgets.Disclosure(t("Advanced"), advanced)
        column.addWidget(self.advanced)
        self._chain = False
        self._step = ""
        self._chose_best = False
        # Folded away, the box is never shown and would never ask for its
        # list; the summary above needs it now.
        if self.box._pending:
            self.box._pending = False
            self.box._fetch_models(self.box.repository())
        self._show_model()
        self._show_privacy()

    def _cleaner(self):
        """The service cleanup would still send text to, or ""."""
        settings = self.settings
        if not settings.cleanup_enabled.isChecked():
            return ""
        cleaner = self._cleanup_service()
        if cleaner == "local" or self._cleanup_keyless():
            # No key: _sensible_cleanup turns it off on the way out.
            return ""
        if settings.cleanup_provider.currentData() == "custom" and cleaner != "other":
            return service_name(cleaner)
        return settings.cleanup_provider.currentText()

    def _cleanup_service(self):
        """Which service cleans up: a named provider, or the Custom server
        preset when that is the provider."""
        settings = self.settings
        cleaner = settings.cleanup_provider.currentData() or ""
        if cleaner == "custom":
            return settings._preset_widgets["cleanup"]["preset"].currentData() or "other"
        return cleaner

    def _cleanup_keyless(self):
        """Whether cleanup points at a service it has no key (or, for a server
        of your own, no address) for."""
        settings = self.settings
        cleaner = settings.cleanup_provider.currentData() or ""
        if cleaner == "custom":
            rows = settings._preset_widgets["cleanup"]
            name = rows["preset"].currentData() or "other"
            if name == "other":
                return not rows["url"].text().strip()
            return not (rows["key"].text().strip()
                        or self.conf.api_key(cfg.PRESETS[name].key))
        field = settings._key_fields.get(cleaner)
        return field is not None and not (field.text().strip()
                                          or self.conf.api_key(f"{cleaner}_api_key"))

    def _use_preset(self, role, name, key=None):
        """Point a job's Custom server rows at preset `name`, with `key` if
        one is given; the other jobs on that preset share it."""
        settings = self.settings
        rows = settings._preset_widgets[role]
        if rows["preset"].findData(name) < 0:
            return
        settings._select_data(rows["preset"], name)
        if key is not None:
            rows["key"].setText(key)
            settings._share_preset_key(role)

    def _show_privacy(self, *_):
        cleaner = self._cleaner()
        self.cleanup_keep.setVisible(bool(cleaner))
        self.cleanup_keep.setText(t("Clean up with {service}", service=cleaner))
        if cleaner and self.cleanup_keep.isChecked():
            self.privacy.setText(t("Cleanup still sends the text to {service}.",
                                   service=cleaner))
        else:
            self.privacy.setText(t("Nothing leaves this computer."))

    def _show_model(self):
        """The chosen model in words: its name, its size and the memory it
        needs. The file behind it is the tooltip."""
        name = self.box.selected()
        item = self.box._current_item()
        self.model_name.setText(friendly_model(name) if name else t("Speech model"))
        self.model_name.setToolTip(widgets.plain_tip(name))
        items = self.box._current_items()
        best = ggml.recommended(items, self.box._suggested()) if items else ""
        if best and not self.conf["local_model"] and not self._chose_best:
            # Nobody picked a model yet: the one offered is the one this
            # machine should take, once the list says which that is.
            self._chose_best = True
            index = self.box.model.findData(ggml.whisper_model_path(best).name)
            if index >= 0 and index != self.box.model.currentIndex():
                self.box.model.setCurrentIndex(index)
                return
            name, item = self.box.selected(), self.box._current_item()
        self.recommended.setVisible(
            bool(name and best) and name == ggml.whisper_model_path(best).name)
        if ggml.have_model(ggml.whisper_model_path(name)) if name else False:
            facts = t("Downloaded")
        elif item is not None and item.size:
            facts = t("Download {size}", size=rough_size(item.size))
        else:
            facts = ""
        if item is not None and item.size:
            need = t("needs about {size} of memory", size=rough_size(memory_need(item.size)))
            facts = widgets.meta_line(facts, need)
        self.model_facts.setText(facts)
        self.model_facts.setVisible(bool(facts))
        self.model_facts.setToolTip(t("The memory figure is an estimate."))

    def _show_progress(self, job, done, total):
        if self.progress.isHidden():
            self._refit()
        self.progress.show()
        self.progress.setRange(0, 1000 if total else 0)
        if total:
            self.progress.setValue(int(done * 1000 / total))
        what = t("Downloading the speech engine…") if job == "program" \
            else t("Downloading the model…")
        share = (" " + widgets.meta_line(percent(done * 100 // total), t(
            "{done} of {total}", done=rough_size(done), total=rough_size(total))) if total else "")
        self.local_status.set(what + share)

    def _download_ended(self, _name, error):
        self._refit()
        self.progress.hide()
        if error:
            self.local_status.set("", error.splitlines()[0], error, "danger")
        else:
            self.local_status.set()

    def _local_ready(self):
        name = self.box.selected()
        return bool(name and self.box._program_path()
                    and ggml.have_model(ggml.whisper_model_path(name)))

    def _local_next(self):
        """One press for the whole way: the program, then the model, then use
        it. Each download reports back through the box (_local_progress)."""
        box = self.box
        if self._local_ready():
            self._save_local()
            return
        self._chain = True
        if not box._program_path():
            self._step = "program"
            box._install_program()
        elif box._current_item() is not None:
            self._step = "model"
            box._download()
        else:
            self._chain = False
        self._sync()

    def _local_progress(self):
        box = self.box
        self._show_model()
        if self._chain and not box._downloading and box.install_button.isEnabled():
            if self._local_ready():
                self._chain = False
                self._save_local()
                return
            if (self._step == "program" and box._program_path()
                    and box._current_item() is not None):
                self._step = "model"
                box._download()
                self._sync()
                return
            # A step ended without getting any further: it failed or was
            # stopped, and the box says why. Going round again would only
            # fail again.
            self._chain = False
        self._sync()

    def _save_local(self):
        settings = self.settings
        settings.transcribe_provider.setCurrentIndex(
            settings.transcribe_provider.findData("local"))
        settings.local_whisper.custom_binary = self.box.custom_binary
        settings.local_whisper.load(self.box.selected())
        self._sensible_cleanup("local")
        if not self.cleanup_keep.isHidden() and not self.cleanup_keep.isChecked():
            settings.cleanup_enabled.setChecked(False)
        self._finish()

    # ---- both -------------------------------------------------------------

    def _sensible_cleanup(self, provider):
        """Cleanup set up along the way or left alone, never left pointing at
        a service with no key: that would turn every dictation into a warning.
        The full form changes it later."""
        settings = self.settings
        cleaner = self._cleanup_service()
        keyless = self._cleanup_keyless()
        if provider in CLEANS and (keyless or cleaner == provider):
            # A different cleaner that already has its key is the user's
            # choice and stays; otherwise the service just connected cleans
            # up too, since it can.
            if provider in cfg.PRESETS:
                settings.cleanup_provider.setCurrentIndex(
                    settings.cleanup_provider.findData("custom"))
                self._use_preset("cleanup", provider)
            else:
                settings.cleanup_provider.setCurrentIndex(
                    settings.cleanup_provider.findData(provider))
            settings.cleanup_enabled.setChecked(True)
            return
        if keyless:
            settings.cleanup_enabled.setChecked(False)

    def _finish(self):
        self.settings._save(quiet=True)
        if self.conf.transcribe_ready():
            self.finished_setup.emit()
            self.accept()
        else:
            self._sync()

    def _environment_key(self):
        """The key an empty field stands for, if the environment has one."""
        name = self.provider()
        return cfg.key_from_environment(
            (cfg.PRESETS if name in cfg.PRESETS else cfg.TRANSCRIBERS)[name].key)

    def _sync(self, *_):
        if self.route == "cloud":
            key = self.key.text().strip() or self._environment_key()
            known = bool(key)
            # A key the service has just turned down would only fail again.
            self.go.setEnabled(known and (self.provider(), key) not in self._refused)
            self.test.setEnabled(not self._testing and known)
            self.test.setVisible(known)
            self.get_key.setHidden(known)
        else:
            busy = self.box._downloading or not self.box.install_button.isEnabled()
            # While something comes in, Cancel is the only thing to press.
            self.go.setVisible(not busy)
            self.go.setText(t("Use this model") if self._local_ready()
                            else t("Download and use"))

    def busy(self):
        """A download, an install or a key test still running for this dialog."""
        if getattr(self, "_testing", False):
            return True
        box = getattr(self, "box", None)
        return bool(box is not None and (box._downloading
                                         or not box.install_button.isEnabled()))

    def done(self, result):
        """Every way out (Cancel, Escape, the window's close, All model
        settings) stops a model download rather than leaving it half done."""
        box = getattr(self, "box", None)
        if box is not None and box._downloading:
            box._stop = True
        super().done(result)

    def _open_full(self):
        self.reject()
        self.settings.show_page("api")
        if self._open_settings is not None:
            self._open_settings()
        else:
            self.settings.show()
            self.settings.raise_()
