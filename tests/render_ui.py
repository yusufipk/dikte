"""Capture native Qt client areas with isolated settings and sample data.

Run with python -m tests.render_ui --output DIRECTORY. CI explicitly selects
xcb, cocoa or windows before importing the test package; the default local
test backend remains offscreen. No audio, API request or input is generated.
Window decorations, menus, native file dialogs and compositor effects are
excluded. The content comes from tests.ui_samples.
"""

import argparse
import contextlib
import datetime
import html
import json
import math
import platform
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PyQt6.QtCore import QCoreApplication, QEvent, QT_VERSION_STR, Qt, QTimer
from PyQt6.QtGui import QFontInfo, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QScrollArea

from tests import ui_samples as samples
from tests.support import make_wav, tone
from tests.test_ui import Settings
from dikte import answer_window, api, assistant, audio, config as cfg, dictionary, ggml, i18n
from dikte import meeting, overlay, phone_ui, profiles_ui, settings_ui, theme, widgets
from dikte.home_ui import HomeWindow
from dikte.i18n import t
from dikte.setup_ui import SetupDialog, refusal

# Sizes are (width, height). A height of None grows a settings page until
# nothing on it is left to scroll; a size of None is the dialog's own.
HOME = (720, 640)       # the size the home window first opens at
NARROW = (440, 580)     # as narrow as it gets
DESKTOP = (1440, 900)
SETTINGS = (940, 740)   # the size the settings window first opens at
RECORDED = 12           # seconds on a dictation's clock
MEETING_LENGTH = 754    # and on a meeting's


def settle():
    for _ in range(5):
        QApplication.processEvents()


def show_all_of(settings, width, height):
    """Make the settings window as tall as the page it shows."""
    for _ in range(4):
        hidden = settings.tabs.currentWidget().verticalScrollBar().maximum()
        if not hidden:
            return
        height += hidden
        settings.resize(width, height)
        settle()


def paint_menu(pixmap, widget, menu):
    """An open menu where it drops down over the window: a popup is a window
    of its own and in no picture of this one."""
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    menu.ensurePolished()
    menu.resize(menu.sizeHint())
    menu.setActiveAction(menu.actions()[0])
    painter = QPainter(pixmap)
    painter.drawPixmap(widget.mapFromGlobal(menu.spot()), menu.grab())
    painter.end()


def capture(widget, path, size, menu=None):
    # Native styles and fonts still render; monitor size does not constrain
    # wide-window cases, and the runner's other windows cannot cover them.
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    if size is None:
        widget.adjustSize()
        size = (widget.width(), widget.height())
    width, height = size
    widget.resize(width, height or DESKTOP[1])
    widget.show()
    settle()
    if height is None:
        show_all_of(widget, width, DESKTOP[1])
    pixmap = widget.grab()
    if menu is not None:
        paint_menu(pixmap, widget, menu)
    if pixmap.isNull() or not pixmap.save(str(path), "PNG"):
        raise RuntimeError(f"Could not capture {path.name}")
    font = QFontInfo(widget.font())
    result = {
        "file": path.name, "requested_size": [width, height],
        "logical_size": [widget.width(), widget.height()],
        "pixel_size": [pixmap.width(), pixmap.height()],
        "device_pixel_ratio": pixmap.devicePixelRatio(),
        "font": font.family(), "font_points": font.pointSizeF(),
        "horizontal_overflow": [],
    }
    for area in widget.findChildren(QScrollArea):
        if area.isVisible() and area.horizontalScrollBar().maximum() > 0:
            result["horizontal_overflow"].append(area.horizontalScrollBar().maximum())
    widget.hide()
    print(f"Captured {path.name}: {result['logical_size']}, {font.family()}", flush=True)
    return result


# --- the application, filled in ---------------------------------------------


def wave(phase):
    """The indicator's levels while somebody talks."""
    return [0.12 + 0.6 * abs(math.sin(0.9 * bar + phase) * math.sin(0.23 * bar + phase))
            for bar in range(overlay.BARS)]


def fill(conf):
    """A history, meetings and a dictionary in the harness's own folders."""
    recording = make_wav(cfg.RECORDINGS_DIR / "kayit.wav", tone(0.2))
    timeout = t("No answer for {seconds} s.", seconds=60)
    for row in samples.history(timeout, recording):
        cfg.append_history(row)
    cfg.MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
    for row in samples.MEETINGS:
        cfg.save_meeting(row)
    row = samples.MEETINGS[-1]
    # The one that failed keeps its recording, which is what it is tried from.
    make_wav(cfg.meeting_paths(samples.MEETINGS[2]["base"])[1], tone(0.2))
    cfg.meeting_paths(row["base"])[0].write_text(meeting.build_document(
        row["title"], row["ts"], row["duration"], samples.MINUTES, samples.MEETING_TRANSCRIPT),
        encoding="utf-8")
    dictionary.write(dictionary.save(conf, samples.DICTIONARY, []))
    assistant.SESSION_FILE.write_text(json.dumps(
        {"provider": "claude", "session": "sample", "ts": time.time() - 150}), encoding="utf-8")


def install_local_models():
    """Both engines and a model for each, as far as Settings can tell."""
    for program, model in ((ggml.WHISPER, ggml.whisper_model_path(ggml.SUGGESTED_WHISPER)),
                           (ggml.LLAMA, ggml.llm_model_path(samples.LLM_MODEL))):
        folder = ggml.BIN_DIR / program.name
        folder.mkdir(parents=True)
        binary = folder / program.binary
        for path in (binary, model):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"sample")
        binary.chmod(0o755)
        (folder / "installed.json").write_text(json.dumps(
            {"tag": "v1.9.3" if program is ggml.WHISPER else "b7210", "binary": str(binary)}),
            encoding="utf-8")


def list_models(box, repo=""):
    """Answer a model box's request from the samples, after the call that
    made it has returned, as the real answer does."""
    found = samples.WHISPER_MODELS if box.program is ggml.WHISPER else samples.LLM_MODELS
    QTimer.singleShot(0, lambda: box._on_listed([("models", found, repo)], ""))


@contextlib.contextmanager
def application(name, filled=True, prepare=None, **values):
    """The home and settings windows in one theme over a stand-in controller,
    connected to OpenRouter and Claude Code unless `values` says otherwise."""
    harness = Settings("runTest")
    # Keep the actual platform's application branches as well as Qt's style;
    # on Linux, the desktop Dikte is made for first.
    harness.platform = sys.platform
    harness.desktop = "KDE"
    harness.tools = ("claude", "kdotool", "kwriteconfig6", "xprop")
    harness.setUp()
    try:
        conf = harness.config(**{
            "theme": name, "ui_language": "tr", "transcribe_provider": "openrouter",
            "openrouter_api_key": "screenshot-only",
            "openrouter_transcribe_model": "openai/whisper-1",
            "selection_assist": True, "assistant_shortcut": "Ctrl+Alt+A",
            "assistant_dir": "~/Projeler/tarif-defteri", "file_timestamps": filled,
            "meeting_self_name": "Selin", "meeting_other_name": "Ekip",
            "meeting_participants": "Deniz\nMert", "profiles": samples.PROFILES if filled else [],
            **values})
        i18n.set_language("tr")
        for target, attribute, value in (
            (datetime, "datetime", samples.Clock),
            (audio, "list_sources", lambda: samples.MICROPHONES),
            (audio, "list_monitors", lambda: samples.OUTPUTS),
            (ggml, "_MEMORY", 12 * ggml.GB), (ggml, "accelerator", lambda: "Vulkan"),
            (assistant, "working_dir", lambda _conf: "/home/selin/Projeler/tarif-defteri"),
            (settings_ui.hotkey, "shortcut_status", lambda desktop_id: next(
                (conf[spec.setting] for spec in settings_ui.hotkey.SHORTCUTS.values()
                 if spec.desktop_id == desktop_id), "")),
            (settings_ui.LocalModelBox, "_fetch_models", list_models),
            (settings_ui.LocalModelBox, "_fill_repos", lambda box, current: None),
        ):
            harness.patch_attr(target, attribute, value)
        if filled:
            fill(conf)
        if prepare:
            prepare()
        meetings = meeting.MeetingPipeline(conf)
        settings = settings_ui.SettingsWindow(conf, meetings)
        # The default folder is the harness's, not one a user would have.
        settings.local_models_dir.setPlaceholderText("~/.local/share/dikte/models")
        indicator = overlay.Overlay(theme_name=name)
        controller = SimpleNamespace(
            conf=conf, state="idle", ask_state="idle", meeting_state="idle",
            recording=False, paused=False, home_messages={}, meeting_message="",
            paste_override={}, overlay=indicator, ask_overlay=indicator,
            meeting_elapsed=SimpleNamespace(elapsed=lambda: MEETING_LENGTH * 1000),
            _recorded_seconds=lambda: RECORDED, open_settings=settings.show,
            discarded=lambda: False, restore_discarded=mock.Mock(),
            discarded_meeting=lambda: False, restore_meeting=mock.Mock(),
        )
        for method in ("reset_conversation", "_toggle_pause", "_cancel", "_start_over", "cancel_ask", "stop_transcription",
                       "cancel_meeting", "_toggle_meeting", "start", "stop", "start_ask", "stop_ask"):
            setattr(controller, method, mock.Mock())
        home = HomeWindow(controller, settings)
        home._timer.stop()
        for widget in (settings, indicator, home):
            harness.addCleanup(widget.deleteLater)
            harness.addCleanup(widget.close)
        yield SimpleNamespace(theme=name, conf=conf, settings=settings, home=home,
                              controller=controller, indicator=indicator)
    finally:
        harness.doCleanups()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# --- the screens --------------------------------------------------------------
#
# Each of these puts the application into one state after another and yields
# (name, widget, size) for the picture to take of it, and where a menu is
# open in it, that menu as well.


def home_screens(app):
    home, settings, controller = app.home, app.settings, app.controller
    messages = controller.home_messages

    home.show_mode("dictation")
    yield "dictation", home, (620, 560)
    yield "dictation-wide", home, (1900, 1000)
    home._fill_profile_menu()
    yield "dictation-profile-menu", home, HOME, home.profile_menu
    app.indicator.levels = wave(0.4)
    controller.state, controller.recording = "recording", True
    home.refresh()
    home._feed_meters()
    yield "dictation-recording", home, HOME
    yield "dictation-recording-narrow", home, NARROW
    yield "dictation-recording-menu", home, HOME, home.cancel_button.menu()
    app.indicator.levels, home._voice_heard = [0.0] * overlay.BARS, False
    home._voice_since = time.monotonic() - 9
    home._feed_meters()
    yield "dictation-silent", home, HOME
    yield "dictation-silent-narrow", home, NARROW
    app.indicator.levels = wave(0.4)
    home._feed_meters()
    controller.paused = True
    yield "dictation-paused", home, HOME
    controller.state, controller.recording, controller.paused = "busy", False, False
    messages["dictation_stage"] = t("Transcribing…")
    home._busy_since = time.monotonic() - 3
    yield "dictation-busy", home, HOME
    yield "dictation-busy-narrow", home, NARROW
    controller.state = "idle"
    stopped = dict(samples.failed("11-12 10:44:50", t("Stopped."),
                                  str(cfg.RECORDINGS_DIR / "kayit.wav")), stopped=True)
    cfg.append_history(stopped)
    messages.clear()
    messages["dictation"] = t("Stopped. The recording is kept in the history.")
    messages["dictation_stopped"] = stopped
    yield "dictation-stopped", home, HOME
    yield "dictation-stopped-narrow", home, NARROW
    home.show_mode("history")
    settings.history.setCurrentRow(0)
    yield "history-stopped", home, HOME
    settings.history.setCurrentRow(-1)
    home.show_mode("dictation")
    cfg.delete_history([stopped])
    messages.clear()
    warning = t("{service} is rate limiting you (HTTP 429). Try again in a moment.",
                service="OpenRouter")
    messages["dictation"] = t("Completed with a warning: {error}", error=warning)
    messages["dictation_outcome"] = t("The text was pasted without cleanup.")
    yield "dictation-warning", home, HOME
    messages.clear()
    messages["dictation"] = t("Recording discarded.")
    controller.discarded = lambda: True
    yield "dictation-discarded", home, HOME
    controller.discarded = lambda: False
    timeout = t("No answer for {seconds} s.", seconds=60)
    failure = samples.failed("11-12 10:44:50", timeout, str(cfg.RECORDINGS_DIR / "kayit.wav"))
    cfg.append_history(failure)
    messages["dictation"] = t("Failed: {error}", error=timeout)
    yield "dictation-error", home, HOME
    yield "dictation-error-narrow", home, NARROW
    cfg.delete_history([failure])
    messages.clear()

    home.show_mode("file")
    settings._use_file(str(Path.home() / "Ses kayıtları" / samples.FILE_NAME))
    settings._on_file_measured(settings.file_path, samples.FILE_SECONDS)
    yield "file-chosen", home, HOME
    home.show()
    QApplication.setActiveWindow(home)
    settings.file_run.setFocus(Qt.FocusReason.TabFocusReason)
    yield "file-chosen-focus", home, HOME
    with mock.patch.object(settings.transcriber, "start"):
        settings._run_file()
    settings._on_file_progress(t("Transcribing chunk {index}/{count}…", index=2, count=5))
    settings._on_file_step(1, 5)
    yield "file-busy", home, HOME
    yield "file-busy-narrow", home, NARROW
    settings._on_file_failed(t("No answer for {seconds} s.", seconds=60))
    yield "file-failed", home, HOME
    yield "file-failed-narrow", home, NARROW
    settings._on_file_failed(str(api.explain(api.ApiError("", 401), "OpenRouter")))
    yield "file-refused-narrow", home, NARROW
    settings._on_file_progress(t("Saved: {path}", path="podcast-bölüm-12.txt, podcast-bölüm-12.srt"))
    settings._on_file_finished(samples.FILE_TRANSCRIPT, [(0.0, 5.0, "")])
    yield "file", home, (620, 640)
    yield "file-wide", home, DESKTOP

    home.show_mode("meeting")
    settings.minutes_list.setCurrentRow(0)
    yield "meeting", home, (680, 760)
    yield "meeting-wide", home, DESKTOP
    home._open_minutes()
    yield "meeting-opened", home.findChildren(QDialog)[-1], (680, 560)
    settings.minutes_list.setCurrentRow(1)
    yield "meeting-failed", home, HOME
    yield "meeting-failed-wide", home, DESKTOP
    left = cfg.meeting_paths(settings._selected_meeting()["base"])[0]
    left.write_text(samples.FILE_TRANSCRIPT, encoding="utf-8")
    settings._show_minutes()
    yield "meeting-failed-transcript", home, HOME
    left.unlink()
    settings._show_minutes()
    settings.minutes_list.setCurrentItem(None)
    controller.meeting_state, controller.recording = "recording", True
    app.indicator.levels, app.indicator.levels2 = wave(0.4), wave(1.7)
    home.refresh()
    home._feed_meters()
    yield "meeting-recording", home, HOME
    yield "meeting-recording-wide", home, DESKTOP
    home._heard_at["mine"] = time.monotonic() - 9
    app.indicator.levels = [0.0] * overlay.BARS
    home._feed_meters()
    yield "meeting-silent", home, HOME
    yield "meeting-silent-narrow", home, NARROW
    app.indicator.levels = wave(0.4)
    controller.meeting_state, controller.recording = "working", False
    controller.meeting_message = t("Writing the meeting up…")
    home._meeting_since = time.monotonic() - 12
    with mock.patch.object(meeting.MeetingPipeline, "busy", True):
        yield "meeting-busy", home, HOME
        yield "meeting-busy-wide", home, DESKTOP
        settings.minutes_list.setCurrentRow(1)
        yield "meeting-busy-reading", home, HOME
        settings.minutes_list.setCurrentRow(0)
    controller.meeting_state = "idle"
    home.refresh()
    settings.minutes_list.setCurrentRow(0)
    controller.discarded_meeting = lambda: True
    yield "meeting-discarded", home, HOME
    controller.discarded_meeting = lambda: False

    home.show_mode("ask")
    yield "ask", home, (680, 640)
    yield "ask-wide", home, DESKTOP
    controller.ask_state, controller.recording = "recording", True
    home.refresh()
    home._feed_meters()
    yield "ask-recording", home, HOME
    yield "ask-recording-narrow", home, NARROW
    controller.ask_state, controller.recording = "busy", False
    messages["ask_question"] = "Bu değişikliği anlatan kısa bir sürüm notu yazar mısın?"
    messages["ask_stage"] = t(assistant.CLAUDE_TOOLS["Read"])
    home._ask_since = time.monotonic() - 8
    yield "ask-busy", home, HOME
    controller.ask_state = "idle"
    messages.clear()

    home.show_mode("history")
    yield "history", home, HOME
    settings.history.setCurrentRow(5)
    yield "history-selected", home, HOME
    home._select_in_history(lambda row: row.get("text") == samples.LONG_DICTATION)
    yield "history-wide", home, DESKTOP
    home._open_selected()
    yield "history-opened", home.findChildren(QDialog)[-1], (680, 560)
    settings.history_search.setText("sunum")
    yield "history-search", home, HOME
    settings.history_search.setText("fatura")
    yield "history-search-empty", home, HOME

    for kind, can_apply, text in (("answer", False, samples.ANSWER),
                                  ("answer-edit", True, samples.REWRITE)):
        window = answer_window.AnswerWindow(
            "Bunu daha kısa yaz." if can_apply else "Burada benden ne isteniyor?", text,
            selected=samples.SELECTION, can_apply=can_apply, apply_fn=lambda _text: None,
            agent=assistant.display_name(app.conf), theme_name=app.theme, parent=home)
        yield kind, window, (window.width(), window.height())


def empty_screens(app):
    for mode, *_ in HomeWindow.MODES:
        app.home.show_mode(mode)
        yield f"{mode}-empty", app.home, HOME
        yield f"{mode}-empty-wide", app.home, DESKTOP
    app.home.show_mode("ask")
    app.conf["assistant_permission_mode"] = "bypassPermissions"
    yield "ask-unrestricted", app.home, HOME
    yield "ask-unrestricted-narrow", app.home, NARROW
    app.conf["assistant_permission_mode"] = "auto"
    app.controller.ask_state, app.controller.recording = "recording", True
    app.home._voice_since = time.monotonic() - 9
    yield "ask-recording-empty-narrow", app.home, NARROW
    app.controller.ask_state, app.controller.recording = "idle", False
    app.home._set_up()
    yield "dictation-invite", app.home, HOME
    with mock.patch.object(settings_ui.hotkey, "shortcut_status", return_value=""):
        app.settings.shortcuts_changed.emit()
        yield "dictation-invite-install", app.home, HOME
    app.settings.shortcuts_changed.emit()
    with mock.patch.object(settings_ui, "_JUST_INSTALLED", {"toggle"}), \
            mock.patch.object(settings_ui.hotkey, "shortcut_needs_restart", return_value=True):
        app.settings.shortcuts_changed.emit()
        yield "dictation-invite-login", app.home, HOME
        yield "dictation-invite-login-narrow", app.home, NARROW
    app.settings.shortcuts_changed.emit()
    app.settings.show_page("editing")
    yield "settings-editing-empty", app.settings, (940, None)
    app.settings.show_page("api")
    app.conf["openrouter_api_key"] = ""
    app.settings._discard_changes()
    yield "settings-api-no-key", app.settings, SETTINGS
    app.settings.show_page("meeting")
    yield "settings-meeting-no-key", app.settings, (940, None)
    app.settings.show_page("api")
    app.conf["openrouter_api_key"] = "screenshot-only"
    app.settings._discard_changes()
    app.settings._keys_refused.add("openrouter")
    app.settings._on_test_done("openrouter", False, refusal("openrouter", api.ApiError("", 401)))
    yield "settings-api-refused", app.settings, SETTINGS
    app.settings.show_page("profiles")
    yield "settings-profiles-empty", app.settings, (940, None)


def setup_screens(app):
    app.home.show_mode("dictation")
    yield "setup", app.home, HOME
    yield "setup-wide", app.home, DESKTOP
    yield "setup-narrow", app.home, NARROW
    dialog = SetupDialog(app.settings, "cloud", app.home)
    yield "setup-cloud", dialog, None
    # What happens to an open dialog happens to it while it is on screen, so
    # that it is caught at the size it really takes.
    dialog.show()
    dialog.key.setText("screenshot-only")
    dialog._tested = dialog.provider()
    dialog._refused.add((dialog.provider(), "screenshot-only"))
    dialog._on_checked(False, refusal(dialog.provider(), api.ApiError("", 401)))
    settle()
    yield "setup-cloud-error", dialog, (dialog.width(), dialog.height())
    dialog = SetupDialog(app.settings, "local", app.home)
    settle()
    yield "setup-local", dialog, None
    dialog.show()
    dialog.box._downloading = True
    dialog._sync()
    dialog._show_progress("model", 247_000_000, 574_000_000)
    settle()
    yield "setup-local-busy", dialog, (dialog.width(), dialog.height())
    dialog.show()
    dialog.box._downloading = False
    dialog._download_ended("", "")
    dialog._sync()
    dialog.advanced.set_expanded(True)
    settle()
    yield "setup-local-advanced", dialog, (dialog.width(), dialog.height())


def settings_screens(app):
    settings = app.settings
    for page, *_ in settings_ui.PAGES:
        settings.show_page(page)
        yield f"settings-{page}", settings, SETTINGS
        yield f"settings-{page}-narrow", settings, (720, 640)
        yield f"settings-{page}-full", settings, (940, None)
        yield f"settings-{page}-wide", settings, (DESKTOP[0], None)
        folded = [part for part in settings.tabs.currentWidget().findChildren(widgets.Disclosure)
                  if not part.expanded()]
        for part in folded:
            part.set_expanded(True)
        if folded:
            yield f"settings-{page}-expanded", settings, (940, None)
        for part in folded:
            part.set_expanded(False)

    settings.show_page("shortcuts")
    # A key the settings name and the desktop does not know, and one installed
    # a moment ago.
    pause = settings_ui.hotkey.SHORTCUTS["pause"]
    registered = settings_ui.hotkey.shortcut_status
    app.conf[pause.setting] = "Ctrl+Alt+P"
    settings._discard_changes()
    with mock.patch.object(settings_ui, "_JUST_INSTALLED", {"toggle"}), \
            mock.patch.object(settings_ui.hotkey, "shortcut_needs_restart", return_value=True), \
            mock.patch.object(settings_ui.hotkey, "shortcut_status", lambda desktop_id: (
                "" if desktop_id == pause.desktop_id else registered(desktop_id))):
        for which in ("toggle", "pause"):
            settings._refresh_shortcut_status(which)
        yield "settings-shortcuts-install", settings, SETTINGS
    app.conf[pause.setting] = ""
    settings._discard_changes()
    settings.show_page("editing")
    settings.dictionary_editor.list.setCurrentRow(2)
    yield "settings-editing-picked", settings, SETTINGS
    settings.dictionary_editor.list.setCurrentRow(-1)
    for word in samples.MORE_WORDS:
        settings.dictionary_editor.add_entry(word)
    yield "settings-editing-many", settings, SETTINGS
    yield "settings-editing-many-narrow", settings, (640, 560)
    yield "settings-editing-many-wide", settings, DESKTOP
    settings._discard_changes()
    settings.show_page("profiles")
    settings.profiles_editor.select(1)
    settings.resize(720, 640)
    settings.show()
    settle()
    settings.profiles_editor._show_editor()
    yield "settings-profiles-picked", settings, (720, 640)
    yield "settings-profiles-edit", settings, (940, None)
    yield "settings-profiles-edit-wide", settings, (DESKTOP[0], None)
    # A style and a target language that the two switches leave unused.
    for switch in (settings.profiles_editor.use_style, settings.profiles_editor.translation):
        switch.toggle()
    settings.profiles_editor.select(2)
    yield "settings-profiles-off", settings, (940, None)
    for switch in (settings.profiles_editor.use_style, settings.profiles_editor.translation):
        switch.toggle()
    record = samples.DICTIONARY[1]
    yield "dictionary-entry", profiles_ui.EntryDialog(
        settings.dictionary_editor, record["term"], record["spelling"]), None
    yield "phone", phone_ui.PhoneDialog(app.conf, parent=settings), None
    settings.show_page("recording")
    settings.audio_cues.toggle()
    yield "settings-unsaved", settings, SETTINGS
    yield "settings-unsaved-wide", settings, DESKTOP
    settings.audio_cues.toggle()
    settings.show_page("assistant")
    choice = settings.assistant_permission
    choice.setCurrentIndex(choice.findData("bypassPermissions"))
    yield "settings-assistant-unrestricted", settings, SETTINGS


def local_screens(app):
    app.settings.show_page("api")
    yield "settings-api-local", app.settings, (940, None)
    yield "settings-api-local-wide", app.settings, (DESKTOP[0], None)
    app.settings.local_advanced.set_expanded(True)
    yield "settings-api-local-expanded", app.settings, (940, None)
    app.settings.local_advanced.set_expanded(False)
    app.settings.show_page("editing")
    yield "settings-editing-local", app.settings, (940, None)
    yield "settings-editing-local-wide", app.settings, (DESKTOP[0], None)


def overlay_screens(app):
    """The recording bar at its own size, each picture on a still frame."""
    asking = overlay.Overlay(dismissable=True, theme_name=app.theme)

    def still(name, bar):
        bar._anim.stop()
        bar._hide_timer.stop()
        bar._opening_timer.stop()
        return name, bar, (bar.width(), bar.height())

    def live(name, bar):
        bar.heard = True
        bar.levels, bar.levels2 = wave(0.4), wave(1.7)
        bar.set_seconds(MEETING_LENGTH if bar.state == "meeting" else RECORDED)
        return still(name, bar)

    bar = app.indicator
    try:
        bar.show_recording()
        bar._set_opening(True)
        yield still("overlay-opening", bar)
        bar.show_recording()
        yield live("overlay", bar)
        bar.set_paused(True)
        yield live("overlay-paused", bar)
        bar.show_meeting()
        yield live("overlay-meeting", bar)
        bar.show_busy(t("Cleaning up…"))
        yield still("overlay-busy", bar)
        bar.show_done(t("Pasted: {preview}", preview=samples.DICTATION[:48] + "…"))
        yield still("overlay-done", bar)
        bar.show_warning(t("Cleanup failed. Pasted the raw text."))
        yield still("overlay-warning", bar)
        bar.show_error(t("No answer for {seconds} s.", seconds=60), title=t("Transcription failed"),
                       remedy=t("Try again in the Dikte window."))
        yield still("overlay-error", bar)
        asking.show_recording(asking=True)
        asking.set_note(t("Selected ({count} characters): {preview}", count=len(samples.SELECTION),
                          preview=answer_window.one_line(samples.SELECTION, 40)))
        yield live("overlay-asking", asking)
        asking.show_busy(t("Asking {name}…", name=i18n.name("Claude", "dative")))
        yield still("overlay-asking-busy", asking)
    finally:
        asking.close()
        asking.deleteLater()


def capture_theme(name, output):
    first_run = {"transcribe_provider": "local", "openrouter_api_key": ""}
    local = {"transcribe_provider": "local", "cleanup_provider": "local",
             "local_llm_model": samples.LLM_MODEL}
    images = []
    for options, groups in (
        ({}, (home_screens, settings_screens, overlay_screens)),
        ({"filled": False}, (empty_screens,)),
        ({"filled": False, **first_run}, (setup_screens,)),
        ({"prepare": install_local_models, **local}, (local_screens,)),
    ):
        with application(name, **options) as app:
            for screens in groups:
                for case, widget, size, *menu in screens(app):
                    images.append(capture(widget, output / f"{name}-{case}.png", size, *menu))
    return images


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expect-platform")
    args = parser.parse_args()
    app = QApplication.instance()
    backend = app.platformName()
    if args.expect_platform and backend != args.expect_platform:
        parser.error(f"Expected {args.expect_platform}, got {backend}")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "system": platform.system(), "python": platform.python_version(),
        "qt": QT_VERSION_STR, "qpa_backend": backend,
        "qt_style": app.style().objectName(), "language": "tr",
        "scope": "Native Qt client-area renders with sample data and isolated settings. No real recording, API call, window decorations, native file dialogs or compositor validation.",
        "images": [],
    }
    for name in theme.NAMES:
        manifest["images"].extend(capture_theme(name, output))
        (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    title = f"Dikte: {manifest['system']} / {backend} / Qt {QT_VERSION_STR}"
    cards = "".join(
        f'<figure><a href="{entry["file"]}"><img loading="lazy" src="{entry["file"]}"></a><figcaption>{html.escape(entry["file"])}</figcaption></figure>'
        for entry in manifest["images"]
    )
    (output / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>' + html.escape(title) + '</title>'
        '<style>body{font:16px system-ui;background:#eee;color:#222;margin:24px}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:20px}figure{margin:0}img{width:100%;height:340px;object-fit:contain;object-position:top}figcaption{padding:8px}</style>'
        '<h1>' + html.escape(title) + '</h1><p>' + html.escape(manifest["scope"]) + '</p><main>' + cards + '</main>',
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
