"""The two windows, on Qt's offscreen platform.

Not a look at the pixels: what these hold onto is the round trip through the
settings window. Every tab loads a setting into a widget and writes it back on
save, so a setting added to one half and not the other is silently reset the
next time anybody presses Save. That is the failure this catches.
"""

import json
import os
import sys
import time
import unittest
from typing import ClassVar
from unittest import mock

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QHideEvent, QShowEvent, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QLabel,
                             QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                             QSpinBox, QVBoxLayout, QWidget)

from dikte import audio
from dikte import cleanup
from dikte import config as cfg
from dikte import ggml
from dikte import hardware
from dikte import hotkey
from dikte import hub
from dikte import i18n
from dikte import ipc
from dikte import overlay as overlay_module
from dikte import paste
from dikte import profiles
from dikte import profiles_ui
from dikte import settings_ui
from dikte import theme
from dikte import update
from dikte import widgets
from dikte.i18n import t
from tests.support import DikteTest, only_these_tools

# The harness below replaces this method on the class so that opening a window
# in a test never calls anybody; taken here, before any test runs, so the two
# tests about what it does when called still have the real one.
REAL_LOAD_HOSTED_MODELS = settings_ui.SettingsWindow._load_hosted_models
REAL_REFRESH_PROCESSING_DEVICES = (
    settings_ui.SettingsWindow._refresh_processing_devices
)
REAL_LOAD_TRANSCRIBE_MODELS = settings_ui.SettingsWindow._load_transcribe_models

# One application for the whole run; Qt allows no second one.
_app = QApplication.instance() or QApplication([])


# A valid non-default value for every setting the window shows. Anything the
# window does not touch is left out: the round trip cannot lose what it never
# reads.
CHANGED = {
    "ui_language": "tr",
    "language": "tr",
    "auto_paste": False,
    "paste_shortcut": "ctrl+shift+v",
    "restore_clipboard": True,
    "overlay_corner": "top-right",
    "overlay_screen": "DP-1",
    "overlay_follows_pointer": True,
    "overlay_lengths": False,
    "max_seconds": 120,
    "skip_silent": False,
    "silence_db": -42.0,
    "filter_hallucinations": False,
    "audio_cues": True,
    "mute_output_while_recording": True,
    "keep_audio": True,
    "start_in_tray": False,
    "openai_api_key": "sk-test-key",
    "groq_api_key": "gsk-test-key",
    "openrouter_api_key": "sk-or-test-key",
    "gemini_api_key": "AIza-test-key",
    "deepseek_api_key": "sk-deepseek-test-key",
    "requesty_api_key": "rqsty-test-key",
    "transcribe_provider": "openrouter",
    "transcribe_model": "whisper-1",
    "groq_transcribe_model": "whisper-large-v3",
    "openrouter_transcribe_model": "openai/whisper-1",
    "requesty_transcribe_model": "openai/whisper-1",
    "gemini_transcribe_model": "gemini-3.1-flash-lite",
    "cleanup_enabled": False,
    "cleanup_provider": "local",
    "cleanup_model": "some/other-model",
    "cleanup_claude_model": "opus",
    "cleanup_codex_model": "gpt-5",
    "cleanup_gemini_model": "gemini-2.5-flash",
    "cleanup_deepseek_model": "deepseek-v4-pro",
    "cleanup_agy_model": "gemini-3.1-pro-low",
    "cleanup_requesty_model": "gpt-5.4-mini",
    "cleanup_reasoning": "high",
    "local_model": "ggml-small.bin",
    "local_gpu": False,
    "local_device": "cpu",
    "local_preload": False,
    "local_threads": 1,
    "local_llm_model": "gemma-3-4b-it-Q4_K_M.gguf",
    "local_llm_repo": "ggml-org/gemma-4-E2B-it-GGUF",
    "local_llm_gpu": False,
    "local_llm_preload": True,
    "local_llm_reasoning": "low",
    "local_idle_unload": False,
    "local_idle_minutes": 45,
    "cleanup_prompt": "Only fix the punctuation.",
    "file_cleanup_prompt": "Keep the stamps where they are.",
    "transcribe_prompt": "Paraşüt, OpenFrame",
    "dictionary_learning": True,
    "profile_style": False,
    "profile_by_app": False,
    "translation_enabled": False,
    "style_learning": True,
    "profile_override": "Email",
    "profile_default": {"style": {"brevity": "concise"}, "learned": {},
                        "instruction": "Keep it short.", "translate_to": ""},
    "profiles": [{"style": {"formality": "formal"}, "learned": {},
                  "instruction": "", "translate_to": "de", "name": "Email",
                  "apps": ["thunderbird"]}],
    "assistant_provider": "codex",
    "assistant_model": "opus",
    "assistant_permission_mode": "manual",
    "assistant_codex_model": "gpt-5",
    "assistant_codex_sandbox": "read-only",
    "assistant_openrouter_model": "some/agent-model",
    "assistant_agy_model": "gemini-3.1-pro-low",
    "assistant_requesty_model": "deepseek-v4-flash",
    "assistant_reasoning": "high",
    "assistant_dir": "/tmp",
    "assistant_timeout": 600,
    "assistant_session_minutes": 90,
    "assistant_paste": False,
    "assistant_cleanup": True,
    "assistant_prompt": "Answer in one sentence.",
    "assistant_shortcut": "Meta+A",
    "meeting_self_name": "Yusuf",
    "meeting_other_name": "Ayşe",
    "meeting_participants": "Mehmet",
    "meeting_provider": "codex",
    "meeting_model": "some/meeting-model",
    "meeting_claude_model": "claude-sonnet-5",
    "meeting_codex_model": "gpt-5.4",
    "meeting_reasoning": "medium",
    "meeting_language": "tr",
    "meeting_cleanup": False,
    "meeting_max_seconds": 7200,
    "meeting_keep_audio": True,
    "meeting_shortcut": "Meta+M",
    "meeting_prompt": "Write it as bullet points.",
    "file_timestamps": True,
    "file_cleanup": False,
    "shortcut": "Ctrl+Alt+Space",
    "cancel_shortcut": "Meta+Shift+Space",
    "pause_shortcut": "Meta+P",
    "evdev_hotkey": True,
    "history_limit": 50,
    "update_check": False,
}


class Settings(DikteTest):
    # What a Mac shows instead, where the combination on offer is a different
    # one. Everything else about the window is the same on both.
    changed = CHANGED
    platform = "linux"
    # A session with no shortcut registry, which is what most Linux desktops
    # are. The subclasses below stand on the other two. Pinned rather than
    # inherited from whatever the machine running the suite is logged into,
    # since half the shortcut tab is built from the answer.
    desktop = "i3"
    tools: ClassVar[tuple] = ()

    def setUp(self):
        super().setUp()
        # The round-trip fixture uses six CPU threads, independent of the
        # test runner's CPU allocation. Hardware limits have separate tests.
        self.enterContext(mock.patch.object(hardware, "cpu_threads", return_value=16))
        # No pactl, no model lists over the network, and no modal dialogue
        # waiting for somebody to press OK.
        self.enterContext(mock.patch.object(sys, "platform", self.platform))
        self.enterContext(only_these_tools(*self.tools))
        self.enterContext(mock.patch.dict(
            os.environ, {"XDG_CURRENT_DESKTOP": self.desktop}))
        self.enterContext(mock.patch.object(QMessageBox, "information"))
        self.enterContext(mock.patch.object(QMessageBox, "exec"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_models"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_transcribe_models"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_codex_models"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_agy_models"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_hosted_models"))
        self.enterContext(mock.patch.object(
            settings_ui.SettingsWindow, "_refresh_processing_devices"
        ))
        # The local model boxes fetch their own list the moment they are shown,
        # from a thread, which is nobody's test failing but a real request.
        self.enterContext(mock.patch.object(settings_ui.LocalModelBox,
                                            "_fetch_models"))
        self.enterContext(mock.patch.object(settings_ui.hotkey, "APPLICATIONS_DIR",
                                            self.path("applications")))
        self.enterContext(mock.patch.object(settings_ui.hotkey, "SHORTCUTS_FILE",
                                            self.path("kglobalshortcutsrc")))

    def window(self, conf):
        window = settings_ui.SettingsWindow(conf)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    @staticmethod
    def wheel():
        """One notch of a mouse wheel, rolled downwards."""
        return QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0),
                           QPoint(0, -120), Qt.MouseButton.NoButton,
                           Qt.KeyboardModifier.NoModifier,
                           Qt.ScrollPhase.NoScrollPhase, False)

    def test_the_phone_code_is_the_saved_settings_and_says_what_is_unsaved(self):
        window = self.window(self.config())
        with mock.patch.object(settings_ui.phone_ui, "PhoneDialog") as dialog:
            window.phone_button.click()
        dialog.assert_called_once_with(window.conf, unsaved=False, parent=window)
        window._dirty_pages = {"shortcuts"}
        with mock.patch.object(settings_ui.phone_ui, "PhoneDialog") as dialog:
            window.phone_button.click()
        self.assertFalse(dialog.call_args.kwargs["unsaved"])
        window._dirty_pages = {"shortcuts", "api"}
        with mock.patch.object(settings_ui.phone_ui, "PhoneDialog") as dialog:
            window.phone_button.click()
        self.assertTrue(dialog.call_args.kwargs["unsaved"])

    def test_settings_is_not_tied_to_the_home_windows_desktop(self):
        """A parentless dialog is transient for the whole application under
        X11, and KWin then pulls the user to the home window's desktop."""
        window = self.window(cfg.Config())
        expected = (Qt.WindowType.Dialog if self.platform in ("darwin", "win32")
                    else Qt.WindowType.Window)
        self.assertEqual(window.windowType(), expected)

    def test_the_selection_key_is_greyed_out_while_the_feature_is_off(self):
        window = self.window(cfg.Config())
        box = window._shortcut_rows["assist"][0]
        self.assertFalse(box.isEnabled())
        window.selection_assist.setChecked(True)
        self.assertTrue(box.isEnabled())
        window.selection_assist.setChecked(False)
        self.assertFalse(box.isEnabled())
        conf = cfg.Config()
        conf["selection_assist"] = True
        self.assertTrue(self.window(conf)._shortcut_rows["assist"][0].isEnabled())

    def test_the_lengths_are_no_setting_where_a_click_takes_the_focus(self):
        for offered in (True, False):
            with self.subTest(offered=offered), mock.patch.object(
                    overlay_module, "can_offer_lengths", return_value=offered):
                window = self.window(self.config(overlay_lengths=True))
                self.assertEqual(window.overlay_lengths.parentWidget().isHidden(), not offered)
                window.overlay_lengths.setChecked(False)
                self.assertEqual(window.profiles_editor.indicator_link.isHidden(), not offered)

    def test_the_text_lengths_say_when_nothing_would_use_them(self):
        self.assertTrue(self.window(cfg.Config()).overlay_lengths.isChecked())
        window = self.window(self.config(overlay_lengths=False))
        row, link = window.lengths_row, window.lengths_link

        def unused(window):
            """Says that cleanup is off, with the way to it, or else what they
            are and how long one lasts."""
            says = window.lengths_note.text() == "Cleanup is off, so the choices do not appear."
            self.assertEqual(says, not window.lengths_link.isHidden())
            self.assertFalse(window.lengths_row.isHidden())
            if not says:
                self.assertIn("pick", window.lengths_note.text())
            return says

        self.assertFalse(window.overlay_lengths.isChecked())
        self.assertTrue(row.isHidden())
        self.assertEqual(window.overlay_lengths.toolTip(),
                         "Short, Normal or Full, and Casual, Neutral or Formal. While "
                         "recording, the window behind the indicator cannot be clicked.")
        window.cleanup_enabled.setChecked(False)
        self.assertTrue(row.isHidden())   # nobody asked for them
        window.overlay_lengths.setChecked(True)
        self.assertTrue(unused(window))
        link.click()
        self.assertEqual(window.current_page(), "api")
        target = window.profiles_editor.target
        target.setCurrentIndex(target.findData("de"))
        self.assertFalse(unused(window))
        window.profiles_editor.translation.setChecked(False)
        self.assertTrue(unused(window))
        window.cleanup_enabled.setChecked(True)
        self.assertFalse(unused(window))
        window.overlay_lengths.setChecked(False)
        self.assertTrue(row.isHidden())
        conf = self.config(overlay_lengths=True, cleanup_enabled=False)
        self.assertTrue(unused(self.window(conf)))
        # A translating profile counts only where something can pick it.
        for rules, by_hand, picked in (({}, "", False), ({}, "English", True),
                                       ({"apps": ["slack"]}, "", True),
                                       ({"apps": ["slack"]}, "Plain", False)):
            with self.subTest(rules=rules, by_hand=by_hand), \
                    mock.patch.object(settings_ui.profiles_ui.ProfilesEditor,
                                      "matching_available", return_value=True):
                conf = self.config(
                    overlay_lengths=True, cleanup_enabled=False, profile_override=by_hand,
                    profiles=[{"name": "English", "translate_to": "en", **rules},
                              {"name": "Plain"}])
                self.assertEqual(unused(self.window(conf)), not picked)

    def test_the_line_under_the_lengths_says_how_long_a_pick_lasts(self):
        window = self.window(self.config(profile_default={"translate_to": "de"}))
        note = window.lengths_note.text
        self.assertEqual(note(), "Your pick is saved to the profile.")
        window.profiles_editor.use_style.setChecked(False)
        self.assertEqual(note(), "A pick lasts for that dictation only.")
        window.profiles_editor.use_style.setChecked(True)
        window.cleanup_enabled.setChecked(False)   # still there for the translation
        self.assertEqual(note(), "A pick lasts for that dictation only.")

    def pick(self, window, ident, **style):
        """What the application does with a pick while Settings is open."""
        self.assertTrue(profiles.keep(window.conf, ident, style))
        window.adopt_picks(ident, style)
        window.conf.save()

    def test_a_pick_reaches_a_settings_window_that_is_open(self):
        window = self.window(self.config(profiles=[{"id": "aa", "name": "Chat"}]))
        editor = window.profiles_editor
        editor.select(0)
        self.pick(window, "", brevity="concise", formality="formal")
        self.assertEqual(editor.style_boxes["brevity"].currentData(), "concise")
        self.assertEqual(editor.style_boxes["formality"].currentData(), "formal")
        self.pick(window, "aa", formality="casual")   # not the one on screen
        self.assertEqual(editor.style_boxes["formality"].currentData(), "formal")
        self.assertFalse(window.apply_button.isEnabled())   # nobody edited anything
        editor.select(1)
        self.assertEqual(editor.style_boxes["formality"].currentData(), "casual")

    def test_saving_an_open_settings_window_keeps_a_pick(self):
        window = self.window(self.config(profiles=[{"id": "aa", "name": "Chat"}]))
        editor = window.profiles_editor
        editor.select(0)
        editor.instruction.setText("Write numbers as digits")
        editor.instruction.textEdited.emit("Write numbers as digits")
        window.max_seconds.setValue(window.max_seconds.value() + 1)
        self.pick(window, "", brevity="concise")
        self.pick(window, "aa", formality="casual")
        self.assertTrue(window.apply_button.isEnabled())
        window._save(quiet=True)
        stored = cfg.Config()
        default, chat = profiles.default_profile(stored), profiles.named_profiles(stored)[0]
        self.assertEqual((default["style"], default["instruction"]),
                         ({"brevity": "concise"}, "Write numbers as digits"))
        self.assertEqual(chat["style"], {"formality": "casual"})
        # And one taken off again on the page goes.
        self.pick(window, "", formality="formal")
        editor.style_boxes["brevity"].setCurrentIndex(0)
        window._save(quiet=True)
        self.assertEqual(profiles.default_profile(cfg.Config())["style"], {"formality": "formal"})

    def test_a_pick_does_not_make_a_save_undo_what_came_from_outside(self):
        chat = {"name": "Chat", "apps": ["slack"]}   # not the way Settings stores it
        window = self.window(self.config(profile_default={"style": {"sentences": "short"}},
                                         profiles=[chat]))
        window.max_seconds.setValue(window.max_seconds.value() + 1)   # so nothing is reloaded
        window.conf["profiles"] = [chat, {"id": "bb", "name": "Mail"}]   # dikte config set
        window.refresh_configuration()
        self.pick(window, "", brevity="concise")
        window._save(quiet=True)
        stored = cfg.Config()
        self.assertEqual([p["name"] for p in profiles.named_profiles(stored)], ["Chat", "Mail"])
        self.assertEqual(profiles.default_profile(stored)["style"],
                         {"sentences": "short", "brevity": "concise"})

    def test_a_learned_preference_goes_with_the_pick_that_replaces_it(self):
        window = self.window(self.config(style_learning=True, profile_default={
            "learned": {"brevity": "concise"}}))
        editor = window.profiles_editor
        editor.select(0)
        self.assertFalse(editor.learned.isHidden())
        editor.style_learning.setChecked(False)   # not saved yet
        self.pick(window, "", brevity="")
        self.assertTrue(editor.learned.isHidden())
        window._save(quiet=True)
        self.assertEqual(profiles.default_profile(cfg.Config())["learned"], {})

    def test_the_profiles_page_leads_to_the_text_lengths(self):
        self.addCleanup(i18n.set_language, i18n.language())
        for language in ("en", "tr"):
            i18n.set_language(language)
            window = self.window(self.config(ui_language=language, overlay_lengths=False))
            link = window.profiles_editor.indicator_link
            box = window.profiles_editor.style_boxes["brevity"]
            window.show_page("profiles")
            window.show()
            for width, beside in ((720, True), (520, False)):
                with self.subTest(language=language, width=width):
                    window.resize(width, 760)
                    for _ in range(3):
                        _app.processEvents()
                    place = QRect(link.mapTo(window, QPoint(0, 0)), link.size())
                    other = QRect(box.mapTo(window, QPoint(0, 0)), box.size())
                    self.assertFalse(place.intersects(other))
                    self.assertEqual(place.left() > other.right(), beside)
                    if beside:
                        self.assertLessEqual(abs(place.center().y() - other.center().y()), 1)
                    self.assertGreaterEqual(link.width(), link.sizeHint().width())
                    view = window.profiles_editor.editor_scroll.viewport()
                    self.assertLessEqual(link.mapTo(view, QPoint(link.width(), 0)).x(),
                                         view.width())
            link.click()
            self.assertEqual(window.current_page(), "general")
            self.assertIs(window.focusWidget(), window.overlay_lengths)
            # Ringed for a moment, to be found among the others.
            _app.processEvents()
            ring, = window.findChildren(widgets.Spotlight)
            ring._tick()
            self.assertTrue(ring.isVisible())
            box = window.overlay_lengths
            place = QRect(box.mapTo(ring.parentWidget(), QPoint(0, 0)), box.sizeHint())
            self.assertTrue(ring.geometry().contains(place))
            ring.grab()
            window._go_enable_cleanup()
            self.assertFalse(ring.isVisible())
            _app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            ring, = window.findChildren(widgets.Spotlight)
            self.assertIs(ring.target, window.cleanup_enabled)
            for _ in range(ring.TICKS):
                ring._tick()
            self.assertFalse(ring.isVisible())
            window._go_to("general", window.overlay_lengths)
            # It leads to the setting and does not change it.
            self.assertFalse(window.overlay_lengths.isChecked())
            # Nothing left to lead to once that is on.
            self.assertFalse(link.isHidden())
            window.overlay_lengths.setChecked(True)
            self.assertTrue(link.isHidden())
            window.close()

    def test_the_line_under_the_text_lengths_takes_its_own_room(self):
        """The page grows by it, whether it comes while the page is on screen
        or before that, and the rows above it are not pressed together."""
        for shown in (True, False):
            with self.subTest(shown=shown):
                window = self.window(self.config(overlay_lengths=False))
                window.show_page("general")
                window.resize(720, 760)
                window.show()
                _app.processEvents()
                page = window.tabs.currentWidget().widget()
                before = page.height(), window.follow_pointer.mapTo(page, QPoint(0, 0)).y()
                if not shown:
                    window.show_page("api")
                    _app.processEvents()
                    window.hide()
                    window.show_page("general")
                window.overlay_lengths.setChecked(True)
                window.show()
                for _ in range(5):
                    _app.processEvents()
                self.assertEqual(window.follow_pointer.mapTo(page, QPoint(0, 0)).y(), before[1])
                self.assertGreaterEqual(page.height(), before[0] + window.lengths_row.height())
                height = page.height()
                window.cleanup_enabled.setChecked(False)
                for _ in range(5):
                    _app.processEvents()
                self.assertEqual(page.height(), height)   # the link makes it no taller
                window.close()

    def test_the_text_lengths_fit_the_smallest_window(self):
        """The page does not scroll sideways, so what runs over is lost."""
        self.addCleanup(i18n.set_language, i18n.language())
        for language in ("en", "tr"):
            for cleanup in (True, False):
                with self.subTest(language=language, cleanup=cleanup):
                    i18n.set_language(language)
                    window = self.window(self.config(
                        ui_language=language, overlay_lengths=True, cleanup_enabled=cleanup))
                    window.show_page("general")
                    window.resize(520, 700)
                    window.show()
                    _app.processEvents()
                    view = window.tabs.currentWidget().viewport()
                    shown = [window.overlay_lengths, window.lengths_note]
                    if not cleanup:
                        shown.append(window.lengths_link)
                    for widget in shown:
                        end = widget.mapTo(view, QPoint(widget.width(), 0)).x()
                        self.assertLessEqual(end, view.width())
                    self.assertGreaterEqual(window.overlay_lengths.width(),
                                            window.overlay_lengths.sizeHint().width())
                    window.close()

    def test_the_footer_buttons_keep_their_words(self):
        """The remark beside them gives way, whole, and not their labels."""
        self.addCleanup(i18n.set_language, i18n.language())
        for language, width, fits in (("tr", 720, True), ("tr", 520, False),
                                      ("en", 720, True), ("en", 520, False)):
            with self.subTest(language=language, width=width):
                i18n.set_language(language)
                window = self.window(self.config(ui_language=language))
                window.resize(width, 700)
                window.show()
                window.overlay_lengths.setChecked(False)
                if not fits:
                    # Too long with any font a machine may have.
                    window.dirty_label.setText(window.dirty_label.text() * 3)
                _app.processEvents()
                for button in (window.apply_button, window.discard_button):
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())
                label = window.dirty_label
                self.assertTrue(label.text())
                picture = label.grab().toImage()
                blank = picture.pixelColor(0, 0)
                drawn = any(picture.pixelColor(x, y) != blank
                            for x in range(picture.width())
                            for y in range(picture.height()))
                self.assertEqual(drawn, fits)
                window.close()

    def test_a_selection_key_can_be_removed_with_the_feature_off(self):
        window = self.window(cfg.Config())
        row = window._shortcut_rows["assist"][0].parentWidget()
        for button in row.findChildren(settings_ui.QPushButton):
            with self.subTest(button=button.text()):
                self.assertEqual(button.isEnabled(), button.text() == "Remove")

    def test_settings_keeps_configuration_and_exposes_separate_task_pages(self):
        window = self.window(cfg.Config())
        tabs = window.findChildren(settings_ui.QTabWidget)[0]
        self.assertEqual(tabs.count(), 7)
        self.assertEqual(set(window.task_pages), {"file", "minutes", "history"})
        self.assertEqual(window.windowTitle(), "Dikte Settings")

    def test_no_tab_can_stretch_the_window_past_a_small_screen(self):
        # A tab that keeps its full height hands that height to the window as a
        # minimum, and a tall one then carries Save off the bottom of a laptop
        # screen with no way to drag it back. Each tab scrolls instead.
        window = self.window(cfg.Config())
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            self.assertLess(window.minimumSizeHint().height(), 500,
                            window.tabs.tabText(index))

    def test_the_window_cannot_be_dragged_down_to_a_stub(self):
        # A tab that scrolls asks for no height of its own, which leaves nothing
        # to stop the window being pulled down to a tab bar and half a button.
        window = self.window(cfg.Config())
        window.resize(1, 1)
        self.assertGreaterEqual(window.width(), 500)
        self.assertGreaterEqual(window.height(), 360)

    def test_the_wheel_passes_over_a_box_it_was_not_aimed_at(self):
        # Every tab scrolls now, and a combo box reads the wheel as a change of
        # value: rolling down the page with the pointer over the language box
        # would pick another language on the way past, and Save would write it
        # down. The box takes the wheel once it has been clicked into.
        window = self.window(cfg.Config())
        # Shown and activated, because a box in a window nobody is looking at
        # can be given the focus but never has it.
        window.show()
        window.activateWindow()
        QApplication.processEvents()
        box = window.ui_language
        # Not the wheel focus a combo box has by default: Qt hands the focus
        # over before it delivers the wheel, which would make "has the focus"
        # true for the very roll being refused.
        self.assertEqual(box.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        before = box.currentIndex()
        rolled = self.wheel()
        QApplication.sendEvent(box, rolled)
        self.assertEqual(box.currentIndex(), before)
        # Refused, not swallowed. An unaccepted wheel event is the one Qt
        # carries on up to the scroll area, so the page moves instead.
        self.assertFalse(rolled.isAccepted())
        box.setFocus()
        QApplication.sendEvent(box, self.wheel())
        self.assertNotEqual(box.currentIndex(), before)

    def test_the_wheel_uses_remembered_focus_in_an_inactive_window(self):
        # Keep the window hidden so no desktop activation policy can give it
        # keyboard focus. Its remembered focus still selects the wheel target.
        for widget_type in (QComboBox, QSpinBox):
            with self.subTest(widget=widget_type.__name__):
                window = QWidget()
                self.addCleanup(window.deleteLater)
                box = widget_type(window)
                other = QComboBox(window)
                if isinstance(box, QComboBox):
                    box.addItems(["first", "second", "third"])
                    box.setCurrentIndex(1)
                    value = box.currentIndex
                else:
                    box.setValue(5)
                    value = box.value
                box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                guard = settings_ui.WheelGuard(window)
                box.installEventFilter(guard)
                box.setFocus()
                self.assertFalse(window.isActiveWindow())
                self.assertFalse(box.hasFocus())
                self.assertIs(window.focusWidget(), box)
                before = value()
                QApplication.sendEvent(box, self.wheel())
                self.assertNotEqual(value(), before)
                other.setFocus()
                self.assertIs(window.focusWidget(), other)
                before = value()
                rolled = self.wheel()
                QApplication.sendEvent(box, rolled)
                self.assertEqual(value(), before)
                self.assertFalse(rolled.isAccepted())

    def test_the_wheel_is_refused_when_another_widget_has_focus(self):
        window = self.window(cfg.Config())
        box = window.ui_language
        other = window.corner
        other.setFocus()
        before = box.currentIndex()
        rolled = self.wheel()
        QApplication.sendEvent(box, rolled)
        self.assertEqual(box.currentIndex(), before)
        self.assertFalse(rolled.isAccepted())

    def test_a_wrapped_label_keeps_the_room_its_lines_need(self):
        # The program path shares a row with a button, and a row is measured
        # before its width is known: the label has to claim the second line back
        # itself, and give it up again when the window is widened.
        label = settings_ui.WrappedLabel()
        # Shown, because a hidden widget is told about its new size only once
        # somebody looks at it, and the height is worked out from that size.
        label.show()
        self.addCleanup(label.deleteLater)
        line = label.fontMetrics().height()
        label.resize(120, line)
        label.setText("Installed on the system: /opt/homebrew/bin/whisper-server")
        self.assertGreater(label.minimumHeight(), line)
        label.resize(2000, line)
        self.assertLessEqual(label.minimumHeight(), line)

    def test_a_label_written_before_the_layout_places_it_claims_nothing(self):
        # The publisher note is written while the settings window is still
        # being built, when the label is a handful of pixels wide. Wrapped
        # against that width the sentence became a hundred lines, and the
        # minimum taken from it did not stay a minimum: QLabel folds it into
        # its own cached size hints and clears that cache only when the text
        # changes. The group box stood thousands of pixels tall, with the
        # model box and everything under it off the bottom of the window,
        # until another publisher was picked.
        label = settings_ui.WrappedLabel()
        self.addCleanup(label.deleteLater)
        line = label.fontMetrics().height()
        label.resize(8, line)
        label.setText("Google Gemma 4, the small one. The default: nothing "
                      "else this size follows an instruction as closely, and "
                      "cleanup is all instruction.")
        self.assertEqual(label.minimumHeight(), 0)
        # Placed and shown, which is the first width worth measuring against.
        # The room the wrapping needs is claimed then, and it is the lines the
        # sentence takes at this width rather than at the last one. Counted
        # off the font rather than written down here, because how many lines
        # 400 pixels hold is a different answer on every machine.
        label.resize(400, line)
        label.show()
        wrap = Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere
        needed = label.fontMetrics().boundingRect(
            QRect(0, 0, 400, 0), wrap, label.text()).height()
        self.assertGreater(needed, line)      # or the sentence never wrapped
        self.assertEqual(label.minimumHeight(), needed)
        # And the label's own hints are the wrapping at this width too, not
        # the hundred lines the eight pixel one asked for.
        self.assertLessEqual(label.sizeHint().height(), 3 * needed)

    def test_saving_without_touching_anything_changes_nothing(self):
        """Every widget has to load what is stored, or Save writes its default
        over it. This says so for the whole table at once."""
        conf = cfg.Config()
        before = dict(conf.data)
        self.window(conf)._save()
        self.assertEqual(conf.data, before)

    def test_a_setting_of_your_own_survives_the_round_trip(self):
        self.write_config(self.changed)
        conf = cfg.Config()
        self.window(conf)._save()
        stored = self.read_config_file()
        for key, value in self.changed.items():
            with self.subTest(key=key):
                self.assertEqual(stored[key], value)

    def test_the_dictionary_and_the_profiles_save_through_the_window(self):
        from dikte import dictionary
        conf = cfg.Config()
        window = self.window(conf)
        # From the settled form, as the device tests below do: the snapshot the
        # constructor takes is not what this harness compares against.
        window._saved_form = window._form_values()
        window.dictionary_editor.search.setText("anything")
        window._show_dirty()
        self.assertEqual(window.dirty_label.text(), "")
        window.dictionary_editor.add_entry("kube control", "kubectl")
        self.assertEqual(window.dirty_label.text(), t("Unsaved changes"))
        window.profiles_editor.add_profile("Chat")
        window._save()
        stored = self.read_config_file()
        self.assertEqual(stored["transcribe_prompt"], "kubectl")
        self.assertEqual(stored["profiles"][0]["name"], "Chat")
        self.assertEqual([(r["term"], r["spelling"])
                          for r in dictionary.records(cfg.Config())],
                         [("kube control", "kubectl")])
        self.assertEqual(window.dirty_label.text(), "")

    def test_looking_around_a_fresh_window_is_not_an_edit(self):
        """Showing a tab raises its page among its siblings, which reorders
        what findChildren returns; the boxes are compared one to one all the
        same. Searching the dictionary and picking a profile edit nothing."""
        conf = self.config(profiles=[{"name": "Chat", "apps": ["slack"]}])
        window = self.window(conf)
        tabs = window.tabs
        for index in range(tabs.count()):
            tabs.setCurrentIndex(index)
        tabs.setCurrentWidget(window.profiles_editor.parentWidget().parentWidget())
        window.profiles_editor.select(1)
        self.assertEqual(window.dirty_label.text(), "")
        tabs.setCurrentIndex(tabs.indexOf(tabs.currentWidget()) - 1)
        window.show_page("editing")
        window.dictionary_editor.search.setText("kube")
        self.assertEqual(window.dirty_label.text(), "")
        # An edit still is one, and taking it back again is not.
        window.auto_paste.toggle()
        self.assertEqual(window.dirty_label.text(), t("Unsaved changes"))
        window.auto_paste.toggle()
        self.assertEqual(window.dirty_label.text(), "")

    def test_only_a_save_that_changed_the_language_says_so(self):
        # The owner answers language_changed by replacing the window, so a
        # save that left the language alone must keep quiet.
        i18n = settings_ui.i18n
        self.addCleanup(i18n.set_language, i18n.language())
        window = self.window(cfg.Config())
        heard = []
        window.language_changed.connect(lambda: heard.append(True))
        window._save()
        self.assertEqual(heard, [])
        other = "en" if i18n.language() == "tr" else "tr"
        window._select_data(window.ui_language, other)
        window._save()
        self.assertEqual(heard, [True])

    def test_the_model_box_on_screen_belongs_to_whoever_cleans_up(self):
        """An OpenRouter id and a Claude alias are not the same field."""
        window = self.window(cfg.Config())
        boxes = {"openrouter": window.cleanup_model_row,
                 "custom": window.cleanup_custom_box,
                 "claude": window.cleanup_claude_model,
                 "codex": window.cleanup_codex_model}
        for provider, box in boxes.items():
            with self.subTest(provider=provider):
                window._select_data(window.cleanup_provider, provider)
                shown = [name for name, other in boxes.items()
                         if not other.isHidden()]
                self.assertEqual(shown, [provider])
                self.assertFalse(box.isHidden())

    def test_editable_boxes_live_in_forms_that_grow_the_field_column(self):
        window = self.window(cfg.Config())

        def contains(layout, target):
            for index in range(layout.count()):
                item = layout.itemAt(index)
                widget = item.widget()
                if widget is target or (widget is not None and
                                        widget.isAncestorOf(target)):
                    return True
                child = item.layout()
                if child is not None and contains(child, target):
                    return True
            return False

        forms = window.findChildren(settings_ui.QFormLayout)
        boxes = [
            window.paste_shortcut,
            window.transcribe_model,
            window.file_model,
            window.backup_model,
            window.cleanup_model,
            window.cleanup_agy_model,
            window.cleanup_claude_model,
            window.cleanup_codex_model,
            window.assistant_model,
            window.assistant_agy_model,
            window.assistant_codex_model,
            window.assistant_openrouter_model,
            window.meeting_model,
            window.meeting_claude_model,
            window.meeting_codex_model,
            window._preset_model("cleanup"),
            window._preset_model("assistant"),
            *(box for box, _status, _missing in
              window._shortcut_rows.values()),
        ]
        for box in boxes:
            form = next((candidate for candidate in forms
                         if contains(candidate, box)), None)
            with self.subTest(box=box.objectName() or box.currentText()):
                self.assertIsNotNone(form)
                self.assertEqual(
                    form.fieldGrowthPolicy(),
                    settings_ui.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow,
                )

        self.assertEqual(
            window.local_llm.layout().fieldGrowthPolicy(),
            settings_ui.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow,
        )

    def test_codex_answering_refills_its_model_boxes(self):
        """The live model list preserves each box's selection."""
        conf = self.config(cleanup_codex_model="my-own-model")
        window = self.window(conf)
        window._on_codex_models_loaded(["gpt-6", "gpt-6-mini"])
        for combo in (window.cleanup_codex_model, window.assistant_codex_model,
                      window.meeting_codex_model):
            with self.subTest(combo=combo.objectName() or "combo"):
                offered = [combo.itemText(i) for i in range(combo.count())]
                self.assertEqual(offered[1:], ["gpt-6", "gpt-6-mini"])
        self.assertEqual(window.cleanup_codex_model.currentText(),
                         "my-own-model")

    def test_minutes_provider_switches_model_fields_and_preserves_their_values(self):
        conf = self.config(cleanup_provider="agy", ui_language="tr")
        window = self.window(conf)
        providers = [window.meeting_provider.itemData(index)
                     for index in range(window.meeting_provider.count())]
        self.assertEqual(providers, ["openrouter", "custom", "local", "claude", "codex"])
        for provider in providers:
            with self.subTest(provider=provider):
                window._select_data(window.meeting_provider, provider)
                shown = [name for name, box in window._meeting_models.items()
                         if not box.isHidden()]
                self.assertEqual(shown, [provider] if provider in window._meeting_models else [])
                self.assertEqual(window.meeting_advanced.isHidden(), provider == "local")
        window.meeting_claude_model.setCurrentText("opus")
        self.assertEqual(window.meeting_codex_model.currentText(), t("Codex's own default"))
        window._save()
        saved = cfg.Config()
        self.assertEqual(saved["meeting_provider"], "codex")
        self.assertEqual(saved["meeting_codex_model"], "")
        self.assertEqual(saved["meeting_claude_model"], "opus")
        self.assertEqual(saved["cleanup_provider"], "agy")

    def test_minutes_on_this_machine_show_the_local_model_rows(self):
        """Cleanup elsewhere, minutes on this machine: the model they run on
        still has to be choosable."""
        window = self.window(self.config(cleanup_provider="claude"))
        self.assertFalse(window.cleanup_form.isRowVisible(window.local_llm))
        window._select_data(window.meeting_provider, "local")
        self.assertTrue(window.cleanup_form.isRowVisible(window.local_llm))
        self.assertTrue(window.cleanup_advanced_form.isRowVisible(window.local_llm_reasoning))
        window._select_data(window.meeting_provider, "custom")
        self.assertTrue(window.cleanup_form.isRowVisible(window.cleanup_custom_box))
        self.assertFalse(window.cleanup_form.isRowVisible(window.local_llm))

    def test_custom_presets_keep_their_models_and_share_keys(self):
        window = self.window(self.config())
        for role in ("cleanup", "assistant"):
            window._select_data(getattr(window, f"{role}_provider"), "custom")
            widgets = window._preset_widgets[role]
            self.assertFalse(getattr(window, f"{role}_custom_box").isHidden())
            for name in cfg.PRESETS:
                window._select_data(widgets["preset"], name)
                self.assertEqual(widgets["url"].isReadOnly(), name != "other")
                window._preset_model(role).setCurrentText(f"{role}-{name}")
            for name in cfg.PRESETS:
                window._select_data(widgets["preset"], name)
                self.assertEqual(window._preset_model(role).currentText(), f"{role}-{name}")
        for role in ("cleanup", "assistant"):
            window._select_data(window._preset_widgets[role]["preset"], "requesty")
        widgets = window._preset_widgets["cleanup"]
        widgets["key"].setText("test-only")
        widgets["key"].editingFinished.emit()
        self.assertEqual(window._preset_widgets["assistant"]["key"].text(), "test-only")
        window._save()
        stored = self.read_config_file()
        self.assertEqual(stored["requesty_api_key"], "test-only")
        self.assertEqual(stored["assistant_requesty_model"], "assistant-requesty")

    def test_empty_preset_models_save_defaults_only_for_gateways(self):
        window = self.window(self.config(transcribe_provider="custom"))
        for role in ("transcribe", "cleanup", "assistant"):
            widgets = window._preset_widgets[role]
            for name, who in cfg.PRESETS.items():
                if role == "transcribe" and not who.transcription:
                    continue
                with self.subTest(role=role, preset=name):
                    window._select_data(widgets["preset"], name)
                    combo = window._preset_model(role)
                    self.assertEqual(combo.lineEdit().placeholderText() == "Server default", name == "other")
                    self.assertEqual("server's default" in combo.toolTip(), name == "other")
                    combo.setCurrentText("   ")
                    window._save()
                    setting = cfg.model_setting(role, name)
                    self.assertEqual(window.conf[setting], "" if name == "other" else cfg.DEFAULTS[setting])

    def test_unknown_speech_preset_falls_back_to_other(self):
        window = self.window(self.config(transcribe_provider="custom", transcribe_custom_preset="deepseek"))
        combo = window._preset_widgets["transcribe"]["preset"]
        self.assertEqual(combo.currentData(), "other")
        window._select_data(combo, "unknown-preset")
        self.assertEqual(combo.currentData(), "other")
        window._save()
        self.assertEqual(window.conf.custom_preset("transcribe"), "other")

    def test_requesty_speech_hides_fetch_without_affecting_other_presets(self):
        window = self.window(self.config(transcribe_provider="requesty"))
        self.assertTrue(window.refresh_transcribe_models.isHidden())
        window._select_data(window._preset_widgets["transcribe"]["preset"], "groq")
        self.assertFalse(window.refresh_transcribe_models.isHidden())
        window._select_data(window.transcribe_provider, "openai")
        self.assertFalse(window.refresh_transcribe_models.isHidden())

    def test_selected_gateway_catalog_is_fetched_once_at_open(self):
        window = self.window(self.config(transcribe_provider="groq", cleanup_provider="groq",
                                         groq_api_key="gateway-key", requesty_api_key="unused-key"))
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(settings_ui.threading, "Thread") as thread, \
                mock.patch.object(settings_ui.api, "preset_models", return_value=[]) as fetch:
            REAL_LOAD_HOSTED_MODELS(window)
            self.assertEqual(thread.call_count, 1)
            thread.call_args.kwargs["target"]()
        self.assertEqual(fetch.call_args.args[0], "groq")

    def test_preset_catalogs_refill_only_the_matching_chat_boxes(self):
        window = self.window(self.config(cleanup_model="keep-me"))
        for name in cfg.PRESETS:
            for role in ("cleanup", "assistant"):
                window._select_data(window._preset_widgets[role]["preset"], name)
                window._preset_model(role).setCurrentText("typed-model")
            window._on_hosted_models_loaded(name, ["first", "second"])
            for role in ("cleanup", "assistant"):
                combo = window._preset_model(role)
                self.assertEqual([combo.itemText(i) for i in range(combo.count())],
                                 ["first", "second"])
                self.assertEqual(combo.currentText(), "typed-model")
        self.assertEqual(window.cleanup_model.currentText(), "keep-me")

    def test_agy_answering_refills_both_of_its_boxes(self):
        """The same arrangement as Codex: both boxes, nothing chosen is lost."""
        conf = self.config(cleanup_agy_model="my-own-model")
        window = self.window(conf)
        window._on_agy_models_loaded(["gemini-4-flash-low", "gemini-4-pro-low"])
        for combo in (window.cleanup_agy_model, window.assistant_agy_model):
            with self.subTest(combo=combo.objectName() or "combo"):
                offered = [combo.itemText(i) for i in range(combo.count())]
                self.assertEqual(offered[1:],
                                 ["gemini-4-flash-low", "gemini-4-pro-low"])
        self.assertEqual(window.cleanup_agy_model.currentText(), "my-own-model")

    def test_openrouter_s_list_arriving_at_open_refills_cleanup_and_meetings(self):
        conf = self.config(cleanup_model="my/own-model")
        window = self.window(conf)
        window._on_hosted_models_loaded("openrouter", ["a/one", "b/two"])
        for combo in (window.cleanup_model, window.meeting_model):
            with self.subTest(combo=combo.objectName() or "combo"):
                offered = [combo.itemText(i) for i in range(combo.count())]
                self.assertEqual(offered, ["a/one", "b/two"])
        self.assertEqual(window.cleanup_model.currentText(), "my/own-model")
        combo = window.assistant_openrouter_model
        self.assertEqual([combo.itemText(i) for i in range(combo.count())],
                         settings_ui.ASSISTANT_OR_MODELS)

    def test_no_key_no_call_home_at_open(self):
        """Opening Settings is not consent to be talked about to two vendors."""
        window = self.window(self.config())
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(settings_ui.threading, "Thread") as thread:
            REAL_LOAD_HOSTED_MODELS(window)
        thread.assert_not_called()

    def test_unused_gateway_keys_are_not_fetched_at_open(self):
        window = self.window(self.config(openrouter_api_key="sk-or-x",
                                         gemini_api_key="AIza-x",
                                         deepseek_api_key="sk-deepseek-x",
                                         opencode_api_key="opencode-x",
                                         requesty_api_key="rqsty-x"))
        with mock.patch.object(settings_ui.threading, "Thread") as thread:
            REAL_LOAD_HOSTED_MODELS(window)
        self.assertEqual(thread.call_count, 1)

    def test_the_update_line_names_the_version_that_is_running(self):
        window = self.window(cfg.Config())
        self.assertIn(settings_ui.__version__, window.update_status.text())
        # Nothing to open until a check has found something to open.
        self.assertTrue(window.update_page.isHidden())

    def test_a_newer_release_puts_the_page_button_on_screen(self):
        window = self.window(cfg.Config())
        told = []
        window.update_found.connect(told.append)
        release = update.Release("9.9.9", "https://example.invalid/9.9.9", "")
        window._on_update_checked(release, "")
        self.assertIn("9.9.9", window.update_status.text())
        self.assertFalse(window.update_page.isHidden())
        self.assertEqual(window._release_url, release.url)
        # And the tray hears about it from here rather than waiting a day.
        self.assertEqual(told, [release])

    def test_a_check_that_failed_says_why_and_hands_the_button_back(self):
        window = self.window(cfg.Config())
        window.update_now.setEnabled(False)
        window._on_update_checked(None, "api.github.com answered HTTP 403.")
        self.assertIn("403", window.update_status.text())
        self.assertTrue(window.update_now.isEnabled())

    def test_the_settings_the_window_does_not_show_are_left_alone(self):
        """A tab nobody wrote must not reset what the command line set."""
        self.write_config({"silence_db": -42.0, "speech_margin_db": 15.0,
                           "openrouter_base_url": "http://localhost:1234/v1"})
        conf = cfg.Config()
        self.window(conf)._save()
        stored = self.read_config_file()
        self.assertEqual(stored["speech_margin_db"], 15.0)
        self.assertEqual(stored["openrouter_base_url"], "http://localhost:1234/v1")

    def test_every_global_shortcut_has_a_row_of_its_own(self):
        window = self.window(cfg.Config())
        self.assertEqual(set(window._shortcut_rows), set(hotkey.SHORTCUTS))

    def shortcut_tab_text(self, window):
        """Everything the shortcut tab says, as one string. The explanations
        are one short line on screen and the rest in a tooltip (an (i)
        button's), so both."""
        return "\n".join(
            widget.text() + "\n" + widget.toolTip() for widget in
            window.findChildren(settings_ui.QLabel)
            + window.findChildren(settings_ui.QLineEdit)
            + window.findChildren(settings_ui.QAbstractButton)
        )

    def test_the_shortcut_tab_talks_about_this_session_and_no_other(self):
        """A desktop with no registry is told the truth: nothing is installed
        anywhere, Dikte is listening, and here is the command to bind if the
        desktop should own the keys instead. It used to be promised a KWin that
        was not running."""
        window = self.window(cfg.Config())
        text = self.shortcut_tab_text(window)
        self.assertIn("i3 keeps no shortcut registry", text)
        self.assertNotIn("KWin", text)
        self.assertIn(ipc.command_for("toggle"), text)
        # Not a choice to offer where it is the only mechanism there is.
        self.assertTrue(window.evdev_enabled.isHidden())
        self.assertFalse([button for button in
                          window.findChildren(settings_ui.QPushButton)
                          if "install" in button.text().lower()])

    def test_emptying_a_shortcut_turns_it_off_but_not_the_toggle(self):
        """The application is unusable without the toggle, so that one box
        falls back. The rest stay empty, which is how they are switched off.

        Which combination it falls back to is the platform's and is pinned in
        test_hotkey; MacSettings runs this too, and there the answer is not
        Ctrl+Space.
        """
        conf = cfg.Config()
        window = self.window(conf)
        for box, _status, _missing in window._shortcut_rows.values():
            box.setCurrentText("")
        window._save()
        self.assertTrue(conf["shortcut"])
        self.assertEqual(conf["shortcut"], hotkey.default_combo("toggle"))
        self.assertEqual(conf["cancel_shortcut"], "")
        self.assertEqual(conf["pause_shortcut"], "")
        self.assertEqual(conf["assistant_shortcut"], "")
        self.assertEqual(conf["meeting_shortcut"], "")

    def test_installing_the_discard_key_writes_its_own_entry(self):
        conf = cfg.Config()
        window = self.window(conf)
        window._shortcut_rows["cancel"][0].setCurrentText("Meta+Shift+Space")
        with mock.patch.object(settings_ui.hotkey, "install_shortcut",
                               return_value=(True, "saved")) as install:
            window._install_shortcut("cancel")
        combo, command = install.call_args.args
        self.assertEqual(combo, "Meta+Shift+Space")
        self.assertTrue(command.endswith(" cancel"))
        self.assertEqual(install.call_args.kwargs["desktop_id"],
                         hotkey.CANCEL_DESKTOP_ID)
        self.assertEqual(conf["cancel_shortcut"], "Meta+Shift+Space")

    def test_a_refused_key_is_not_stored_by_install_or_by_a_later_save(self):
        conf = cfg.Config()
        conf["cancel_shortcut"] = "Meta+X"
        window = self.window(conf)
        window._shortcut_rows["cancel"][0].setCurrentText("Ctrl+Space")
        with mock.patch.object(settings_ui.hotkey, "install_shortcut",
                               return_value=(False, "taken")):
            window._install_shortcut("cancel")
        self.assertEqual(conf["cancel_shortcut"], "Meta+X")
        window._save()
        self.assertEqual(conf["cancel_shortcut"], "Meta+X")

    def test_a_name_from_another_program_is_shown_as_plain_text(self):
        window = self.window(cfg.Config())
        window._shortcut_rows["cancel"][0].setCurrentText("Ctrl+Space")
        message = 'used by: <a href="https://example.org">free the key</a>'
        shown = []
        with mock.patch.object(settings_ui.hotkey, "install_shortcut",
                               return_value=(False, message)), \
                mock.patch.object(QMessageBox, "exec", lambda box: shown.append(
                    (box.text(), box.textFormat()))):
            window._install_shortcut("cancel")
        self.assertEqual(shown, [(message, Qt.TextFormat.PlainText)])

    def test_a_prompt_left_at_its_default_is_stored_as_empty(self):
        """So that switching the interface language switches the prompt too."""
        conf = cfg.Config()
        self.window(conf)._save()
        self.assertEqual(conf["cleanup_prompt"], "")
        self.assertEqual(conf["meeting_prompt"], "")
        self.assertEqual(conf["assistant_prompt"], "")

    def test_each_provider_keeps_its_own_transcription_model(self):
        self.write_config({"transcribe_provider": "openai",
                           "transcribe_model": "gpt-4o-transcribe",
                           "groq_transcribe_model": "whisper-large-v3",
                           "openrouter_transcribe_model": "openai/whisper-1"})
        conf = cfg.Config()
        window = self.window(conf)
        for provider in ("custom", "openrouter"):
            window.transcribe_provider.setCurrentIndex(
                window.transcribe_provider.findData(provider))
        window._save()
        self.assertEqual(conf["transcribe_provider"], "openrouter")
        self.assertEqual(conf["transcribe_model"], "gpt-4o-transcribe")
        self.assertEqual(conf["groq_transcribe_model"], "whisper-large-v3")

    def test_mai_clean_follows_the_dictation_model_and_keeps_its_preference(self):
        conf = self.config(transcribe_provider="openrouter",
                           openrouter_transcribe_model="microsoft/mai-transcribe-2.5")
        window = self.window(conf)
        def visible():
            return window.stt_form.isRowVisible(window.mai_clean)

        self.assertTrue(visible())
        self.assertFalse(window.mai_clean.isChecked())
        window.mai_clean.setChecked(True)
        window.transcribe_model.setCurrentText("openai/whisper-1")
        self.assertFalse(visible())
        window.transcribe_model.setCurrentText("microsoft/mai-transcribe-2")
        self.assertTrue(visible())
        window._select_data(window.transcribe_provider, "local")
        self.assertFalse(visible())
        window._select_data(window.transcribe_provider, "openrouter")
        self.assertTrue(visible())
        window._save()
        self.assertTrue(self.window(cfg.Config()).mai_clean.isChecked())

    def test_the_file_model_is_saved_and_only_shown_for_openrouter(self):
        self.write_config({"transcribe_provider": "openrouter",
                           "openrouter_file_model": "openai/whisper-large-v3"})
        conf = cfg.Config()
        window = self.window(conf)
        self.assertEqual(window.file_model.currentText(), "openai/whisper-large-v3")
        self.assertTrue(window.stt_form.isRowVisible(window.file_model_row))
        window.file_model.setCurrentText(" deepgram/nova-3 ")
        window._save()
        self.assertEqual(conf["openrouter_file_model"], "deepgram/nova-3")
        window.transcribe_provider.setCurrentIndex(
            window.transcribe_provider.findData("openai"))
        self.assertFalse(window.stt_form.isRowVisible(window.file_model_row))

    def test_the_backup_model_is_saved_and_only_shown_for_openrouter(self):
        self.write_config({"transcribe_provider": "openrouter",
                           "openrouter_backup_model": "deepgram/nova-3"})
        conf = cfg.Config()
        window = self.window(conf)
        self.assertEqual(window.backup_model.currentText(), "deepgram/nova-3")
        self.assertTrue(window.stt_form.isRowVisible(window.backup_model_row))
        window.backup_model.setCurrentText(" openai/whisper-1 ")
        window._save()
        self.assertEqual(conf["openrouter_backup_model"], "openai/whisper-1")
        window.backup_model.setCurrentText(window.backup_model_none)
        window._save()
        self.assertEqual(conf["openrouter_backup_model"], "")
        window.transcribe_provider.setCurrentIndex(
            window.transcribe_provider.findData("openai"))
        self.assertFalse(window.stt_form.isRowVisible(window.backup_model_row))

    def test_custom_speech_presets_offer_fetch_and_only_audio_endpoints(self):
        window = self.window(cfg.Config())
        window._select_data(window.transcribe_provider, "custom")
        combo = window._preset_widgets["transcribe"]["preset"]
        self.assertEqual([combo.itemData(i) for i in range(combo.count())],
                         [name for name, who in cfg.PRESETS.items() if who.transcription])
        self.assertFalse(window.refresh_transcribe_models.isHidden())
        self.assertFalse(window.stt_form.isRowVisible(window.file_model_row))

    def test_the_provider_box_offers_every_provider_config_knows(self):
        window = self.window(cfg.Config())
        offered = [window.transcribe_provider.itemData(i)
                   for i in range(window.transcribe_provider.count())]
        self.assertEqual(offered, ["local"] + list(cfg.TRANSCRIBERS))

    def test_the_cleanup_box_offers_everyone_cleanup_py_dispatches_to(self):
        window = self.window(cfg.Config())
        offered = [window.cleanup_provider.itemData(i)
                   for i in range(window.cleanup_provider.count())]
        self.assertEqual(sorted(offered), sorted(cleanup.PROVIDERS))

    def test_the_answer_to_a_test_lands_under_the_key_it_was_asked_about(self):
        """One signal serves all three buttons, so it carries which one asked."""
        window = self.window(cfg.Config())
        window._on_test_done("openrouter", True, "it works")
        button, answer = window._testers["openrouter"]
        self.assertEqual(answer.text(), "✓ it works")
        self.assertTrue(button.isEnabled())
        self.assertEqual(window._testers["openai"][1].text(), "")

    def test_a_stored_key_is_not_sent_to_an_address_typed_later(self):
        window = self.window(self.config(cleanup_provider="custom", custom_api_key="for-the-old-one",
                                         custom_base_url="https://old.invalid/v1"))
        rows = window._preset_widgets["cleanup"]
        rows["key"].setText("")
        rows["url"].setText("https://new.invalid/v1")
        for environment, sent in (({}, ""), ({"CUSTOM_API_KEY": "from-outside"}, "from-outside")):
            with mock.patch.dict(os.environ, environment), \
                    mock.patch.object(window, "_test_key") as test, \
                    mock.patch.object(settings_ui, "key_check") as check:
                window._test_preset("cleanup")
                test.call_args.args[1]()
            check.assert_called_once_with("other", sent, "https://new.invalid/v1")
            with mock.patch.dict(os.environ, environment), \
                    mock.patch.object(settings_ui.threading, "Thread") as thread, \
                    mock.patch.object(settings_ui.api, "preset_models", return_value=[]) as models:
                window._load_preset_models("cleanup")
                thread.call_args.kwargs["target"]()
            self.assertEqual(models.call_args.args, ("other", sent, "https://new.invalid/v1"))

    def test_what_a_server_or_a_model_wrote_is_never_drawn_as_markup(self):
        picture = '<img src="//host.invalid/share/x.png">'
        window = self.window(self.config())
        window._on_minutes_finished("20260731-090000", picture)
        self.assertEqual(window.minutes_status.textFormat(), Qt.TextFormat.PlainText)
        name = window._preset_widgets["cleanup"]["preset"].currentData()
        with mock.patch.object(QMessageBox, "warning") as warning:
            window._on_preset_models_loaded("cleanup", name, [], picture)
        self.assertNotIn("<img", warning.call_args.args[2])
        self.assertIn("&lt;img", warning.call_args.args[2])
        notice = widgets.Notice("Saved.", picture)
        file = widgets.FileName(picture)
        for part in (notice, notice.label, file):
            self.addCleanup(part.deleteLater)
            self.assertNotIn("<img", part.toolTip())
        self.assertEqual(widgets.plain_tip("a & b\nc"), "a & b\nc")
        self.assertIn("&amp;lt;", widgets.plain_tip("a &lt; b"))
        # Every line that can carry an answer, an error or a name.
        lines = [window.update_status, window.file_status, window.local_whisper.program_label]
        lines += [answer for _button, answer, *_rest in window._testers.values()]
        for line in lines:
            line = getattr(line, "line", line)
            if isinstance(line, QLabel):
                self.assertEqual(line.textFormat(), Qt.TextFormat.PlainText, line.objectName())

    def test_minutes_show_the_words_of_a_picture_and_open_nothing(self):
        window = self.window(self.config())
        window._set_minutes_text(
            "# Plan\n\nBefore ![a chart](file://host.invalid/share/x.png) after, "
            "![][far] and [a page](https://example.com).\n\n* ![second](//host.invalid/y.png)\n\n"
            "[far]: file://host.invalid/share/z.png\n", markdown=True)
        shown = window.minutes_view.toHtml()
        self.assertNotIn("<img", shown)
        self.assertNotIn("host.invalid", shown)
        self.assertIn("https://example.com", shown)
        text = window.minutes_view.toPlainText()
        self.assertIn("Before a chart after,", text)
        window._set_minutes_text("A ![one](h/1.png)![one](h/1.png) b", markdown=True)
        self.assertIn("A oneone b", window.minutes_view.toPlainText())
        # The title of a link is a tooltip, and a tooltip is drawn as markup.
        window._set_minutes_text(
            "[Plan](https://example.com '<img src=\"//host.invalid/x.png\">')", markdown=True)
        shown = window.minutes_view.toHtml()
        self.assertIn("https://example.com", shown)
        self.assertNotIn("title=", shown)
        self.assertNotIn("host.invalid", shown)
        self.assertIn("second", text)
        self.assertNotIn("\ufffc", text)

    def test_the_preset_test_button_asks_the_preset_shown(self):
        window = self.window(self.config(cleanup_provider="custom",
                                         cleanup_custom_preset="deepseek"))
        rows = window._preset_widgets["cleanup"]
        rows["key"].setText("ds-typed")
        with mock.patch.object(settings_ui, "key_check", return_value="fine") as check, \
                mock.patch.object(settings_ui.threading, "Thread") as thread:
            window._test_preset("cleanup")
            thread.call_args.kwargs["target"]()
        self.assertEqual(check.call_args.args[:2], ("deepseek", "ds-typed"))
        window._on_test_done("preset:cleanup", True, "fine")
        self.assertEqual(window._testers["preset:cleanup"][1].text(), "✓ fine")
        # Another preset clears an answer that was about the previous one.
        window._select_data(rows["preset"], "opencode")
        self.assertEqual(window._testers["preset:cleanup"][1].text(), "")

    def test_a_key_lands_in_the_field_of_its_own_preset(self):
        window = self.window(self.config(transcribe_provider="groq", groq_api_key="gsk-mine"))
        self.assertEqual(window._preset_widgets["transcribe"]["key"].text(), "gsk-mine")
        self.assertEqual(window.openai_key.text(), "")

    def test_saving_applies_the_lowered_history_limit_at_once(self):
        for index in range(10):
            cfg.append_history({"ts": "now", "text": str(index)})
        self.write_config({"history_limit": 3})
        self.window(cfg.Config())._save()
        self.assertEqual(len(cfg.read_history()), 3)

    def test_a_failed_dictation_can_be_retried_from_the_history(self):
        cfg.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        kept = cfg.RECORDINGS_DIR / "20261006-101010.wav"
        kept.write_bytes(b"RIFF")
        failed = {"ts": "then", "duration": 2.0, "failed": True,
                  "error": "server down", "audio": str(kept), "text": ""}
        cfg.append_history({"ts": "earlier", "text": "fine"})
        cfg.append_history(failed)
        window = self.window(cfg.Config())
        asked = []
        window.retry_requested.connect(asked.append)
        self.assertIn("server down", window.history.item(0).text())
        window.history.item(1).setSelected(True)
        self.assertFalse(window.history_retry.isEnabled())
        window.history.item(0).setSelected(True)
        self.assertTrue(window.history_retry.isEnabled())
        window.history_retry.trigger()
        self.assertEqual(asked, [failed])
        self.assertFalse(window.history_retry.isEnabled())

    def test_a_failed_row_whose_recording_is_gone_offers_no_retry(self):
        cfg.append_history({"ts": "then", "failed": True, "error": "down",
                            "audio": str(cfg.RECORDINGS_DIR / "gone.wav")})
        window = self.window(cfg.Config())
        window.history.item(0).setSelected(True)
        self.assertFalse(window.history_retry.isEnabled())

    def test_saving_tells_whoever_is_listening(self):
        conf = cfg.Config()
        window = self.window(conf)
        applied = []
        window.applied.connect(lambda: applied.append(True))
        window._save()
        self.assertEqual(applied, [True])

    def test_the_window_is_readable_in_turkish_too(self):
        self.write_config({"ui_language": "tr"})
        window = self.window(cfg.Config())
        self.assertEqual(window.windowTitle(), "Dikte Ayarları")

    def test_the_audio_file_switches_are_kept_without_the_save_button(self):
        """They are ticked to transcribe one file, not to fill in a form."""
        self.write_config({"file_timestamps": False, "file_cleanup": True})
        window = self.window(cfg.Config())
        window.file_timestamps.setChecked(True)
        window.file_cleanup.setChecked(False)
        stored = self.read_config_file()
        self.assertTrue(stored["file_timestamps"])
        self.assertFalse(stored["file_cleanup"])

    def test_the_line_break_switch_loads_and_is_kept(self):
        self.write_config({"file_wrap_lines": True})
        window = self.window(cfg.Config())
        self.assertTrue(window.file_wrap.isChecked())
        window.file_wrap.setChecked(False)
        self.assertFalse(self.read_config_file()["file_wrap_lines"])

    def test_timestamps_are_greyed_out_for_a_provider_that_has_none(self):
        """Unticked on screen, and the stored choice kept for the next provider."""
        self.write_config({"transcribe_provider": "gemini", "file_timestamps": True,
                           "file_cleanup": True})
        window = self.window(cfg.Config())
        self.assertFalse(window.file_timestamps.isEnabled())
        self.assertFalse(window.file_timestamps.isChecked())
        self.assertIn("Google AI Studio", window.file_timestamps.toolTip())
        window.file_cleanup.setChecked(False)
        window._save()
        self.assertTrue(self.read_config_file()["file_timestamps"])

        self.write_config({"transcribe_provider": "openai", "file_timestamps": True})
        window = self.window(cfg.Config())
        self.assertTrue(window.file_timestamps.isEnabled())
        self.assertTrue(window.file_timestamps.isChecked())

    def test_picking_google_ai_studio_says_what_it_cannot_do(self):
        window = self.window(cfg.Config())
        window._select_data(window.transcribe_provider, "custom")
        window._select_data(window._preset_widgets["transcribe"]["preset"], "gemini")
        self.assertIn("timestamps", window.transcribe_status.text())
        self.assertEqual(window.transcribe_model.currentText(),
                         "gemini-3.5-flash-lite")
        self.assertFalse(window.refresh_transcribe_models.isHidden())
        window.transcribe_provider.setCurrentIndex(
            window.transcribe_provider.findData("openai"))
        self.assertEqual(window.transcribe_status.text(), "")

    def test_the_timestamp_warning_outlives_a_fetch_of_the_model_list(self):
        window = self.window(cfg.Config())
        window._select_data(window.transcribe_provider, "custom")
        window._select_data(window._preset_widgets["transcribe"]["preset"], "gemini")
        window._on_preset_models_loaded("transcribe", "gemini", ["gemini-3.5-flash"], "")
        self.assertIn("1 models loaded.", window.transcribe_status.text())
        self.assertIn("timestamps", window.transcribe_status.text())
        window._on_preset_models_loaded("transcribe", "gemini", [], "denied")
        self.assertIn("denied", window.transcribe_status.text())
        self.assertIn("timestamps", window.transcribe_status.text())
        window.transcribe_provider.setCurrentIndex(
            window.transcribe_provider.findData("openai"))
        window._on_transcribe_models_loaded(["whisper-1"], "")
        self.assertEqual(window.transcribe_status.text(), "1 models loaded.")

    def test_a_list_that_lands_after_the_provider_changed_is_dropped(self):
        window = self.window(cfg.Config())
        window._select_data(window.transcribe_provider, "custom")
        window._select_data(window._preset_widgets["transcribe"]["preset"], "gemini")
        with mock.patch.object(settings_ui.threading, "Thread"):
            REAL_LOAD_TRANSCRIBE_MODELS(window)
        window.transcribe_provider.setCurrentIndex(
            window.transcribe_provider.findData("openai"))
        window._on_preset_models_loaded("transcribe", "gemini", ["gemini-3.5-flash"], "")
        self.assertEqual(window.transcribe_status.text(), "")
        self.assertEqual(window.transcribe_model.findText("gemini-3.5-flash"), -1)
        self.assertTrue(window.refresh_transcribe_models.isEnabled())

    def test_the_gemini_key_is_shared_by_presets_in_both_jobs(self):
        window = self.window(self.config(transcribe_provider="gemini", cleanup_provider="gemini",
                                         gemini_api_key="AIza-mine"))
        for role in ("transcribe", "cleanup"):
            self.assertEqual(window._preset_widgets[role]["key"].text(), "AIza-mine")
        widgets = window._preset_widgets["transcribe"]
        widgets["key"].setText("AIza-new")
        widgets["key"].editingFinished.emit()
        self.assertEqual(window._preset_widgets["cleanup"]["key"].text(), "AIza-new")
        window._save()
        self.assertEqual(self.read_config_file()["gemini_api_key"], "AIza-new")

    def test_loading_the_audio_file_tab_is_not_taken_for_a_change(self):
        self.write_config({"file_timestamps": True, "file_cleanup": False})
        conf = cfg.Config()
        with mock.patch.object(conf, "save") as save:
            window = self.window(conf)
        save.assert_not_called()
        self.assertTrue(window.file_timestamps.isChecked())
        self.assertFalse(window.file_cleanup.isChecked())

    def test_the_run_button_comes_back_when_the_stop_lands(self):
        """In whichever language, since the worker says so through t() too."""
        for language in ("auto", "tr"):
            with self.subTest(language=language):
                self.write_config({"ui_language": language})
                window = self.window(cfg.Config())
                window.file_run.setEnabled(False)
                window._on_file_progress(settings_ui.t("Stopped."))
                self.assertTrue(window.file_run.isEnabled())

    def test_stop_leaves_nothing_to_press_twice(self):
        window = self.window(cfg.Config())
        with mock.patch.object(window.transcriber, "stop") as stop:
            window.file_stop.setEnabled(True)
            window._stop_file()
        stop.assert_called_once_with()
        self.assertFalse(window.file_stop.isEnabled())


class MacSettings(Settings):
    """The same window and the same round trip, standing on a Mac.

    Nothing here is about macOS: it is the rest of the window, checked on the
    platform where three of its widgets are gone and one offers other keys.
    """

    platform = "darwin"
    changed: ClassVar[dict] = {**CHANGED, "paste_shortcut": "cmd+shift+v"}

    def test_there_is_no_install_button_where_nothing_is_installed(self):
        window = self.window(cfg.Config())
        # The feature pages' links to the Shortcuts page are not installers.
        labels = [button.text() for button in
                  window.findChildren(settings_ui.QPushButton)
                  if button.objectName() != "link"]
        self.assertFalse([text for text in labels if "shortcut" in text.lower()])

    def test_the_listener_is_not_offered_as_a_choice(self):
        """It is the whole mechanism there; turning it off would leave nothing."""
        window = self.window(cfg.Config())
        self.assertTrue(window.evdev_enabled.isHidden())

    def test_the_shortcut_tab_talks_about_this_session_and_no_other(self):
        """Carbon holds the keys here, so there is no command to bind and no
        /dev/input to be let into."""
        window = self.window(cfg.Config())
        text = self.shortcut_tab_text(window)
        self.assertIn("Dikte asks macOS for these combinations", text)
        self.assertNotIn("KWin", text)
        self.assertNotIn(ipc.command_for("toggle"), text)

    def test_the_paste_keys_on_offer_are_the_ones_a_mac_uses(self):
        window = self.window(cfg.Config())
        offered = [window.paste_shortcut.itemText(index)
                   for index in range(window.paste_shortcut.count())]
        # Shown the way the keyboard says them; the same keys underneath.
        self.assertEqual(offered, ["Cmd+V", "Cmd+Shift+V", "Cmd+Alt+Shift+V"])
        self.assertEqual([key.lower() for key in offered], paste.MACOS.shortcuts)


class KdeSettings(Settings):
    """The same window on the one desktop that keeps a registry and may make you
    wait for it. Nothing here is about KDE: it is the rest of the window,
    checked on the platform where Install, Remove and the listener's own
    checkbox are all on screen."""

    desktop = "KDE"
    tools: ClassVar[tuple] = ("kwriteconfig6",)

    def test_the_shortcut_tab_talks_about_this_session_and_no_other(self):
        window = self.window(cfg.Config())
        text = self.shortcut_tab_text(window)
        self.assertIn("Installed shortcuts normally work right away.", text)
        self.assertIn("the message after 'Install' says so", text)
        self.assertNotIn("after you log in again", text)
        self.assertIn("Install as a KDE shortcut", text)
        self.assertNotIn("keeps no shortcut registry", text)
        self.assertNotIn(ipc.command_for("toggle"), text)
        # Here it is a choice: a possible wait for the next login, or the key press
        # reaching the focused application as well.
        self.assertFalse(window.evdev_enabled.isHidden())

    def test_a_key_the_session_refuses_is_not_offered_to_install_anyway(self):
        self.path("kglobalshortcutsrc").write_text(
            "[kwin]\nOverview=Meta+W,Meta+W,Toggle Overview\n", encoding="utf-8")
        answers = {"action": [["kwin", "Overview", "KWin", "Toggle Overview"]],
                   "isGlobalShortcutAvailable": [False], "shortcut": [[]]}
        window = self.window(cfg.Config())
        window._shortcut_rows["cancel"][0].setCurrentText("Meta+W")
        shown = []
        with mock.patch.object(settings_ui.hotkey, "_kglobalaccel_call",
                               lambda method, _args: (True, answers[method])), \
                mock.patch.object(QMessageBox, "question") as question, \
                mock.patch.object(QMessageBox, "exec",
                                  lambda box: shown.append(box.text())):
            window._install_shortcut("cancel")
        question.assert_not_called()
        self.assertEqual(len(shown), 1)
        self.assertIn("KWin → Toggle Overview", shown[0])


class FakeAppKit:
    """The Objective-C runtime, answering rather than being asked.

    Stands in for what mac_window._appkit() loads, so what the indicator's
    window would have been sent can be read off `told` on any machine. The
    selectors come back as the names they were registered under, which is what
    lets the tests below name the message they mean.
    """

    def __init__(self, window=4242, panel=True, mask=0xe):
        self.objc = self
        self.window, self.panel, self.mask = window, panel, mask
        self.told = {}

    def objc_getClass(self, name):
        return 1 if name == b"NSPanel" else 0

    def selector(self, name):
        return name.decode()

    def shared(self, _class_name, _selector):
        return 1

    def ask(self, _to, selector):
        return self.window if selector == "window" else 0

    def ask_unsigned(self, _to, _selector):
        return self.mask

    def ask_of_class(self, _to, _selector, _klass):
        return self.panel

    def tell_bool(self, _to, selector, value):
        self.told[selector] = value

    tell_unsigned = tell_bool


class MacIndicatorWindow(DikteTest):
    """Which of the three AppKit settings the indicator's window is sent.

    The nonactivating bit is the one worth a test of its own: it is legal on an
    NSPanel and nowhere else, and sending it to a plain NSWindow raises an
    Objective-C exception, which through ctypes is not something Python can
    catch. It takes the whole process down. `_is_panel` is the only thing
    standing between the two, so what it answers has to decide what is sent.
    """

    def setUp(self):
        super().setUp()
        from dikte import mac_window
        self.mac_window = mac_window
        self.patch_attr(mac_window.QGuiApplication, "platformName",
                        staticmethod(lambda: "cocoa"))

    def told(self, **kwargs):
        """What keep_on_screen sends an indicator, against this AppKit."""
        appkit = FakeAppKit(**kwargs)
        self.patch_attr(self.mac_window, "_appkit", lambda: appkit)
        widget = overlay_module.Overlay()
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        self.answered = self.mac_window.keep_on_screen(widget)
        return appkit.told

    def test_a_window_that_is_not_a_panel_is_never_sent_the_style_mask(self):
        """The message that would kill the process. The other two still go."""
        told = self.told(panel=False)
        self.assertTrue(self.answered)
        self.assertNotIn("setStyleMask:", told)
        self.assertIs(told["setHidesOnDeactivate:"], False)
        self.assertEqual(told["setCollectionBehavior:"],
                         self.mac_window.BEHAVIOUR)

    def test_a_panel_without_the_bit_is_sent_the_mask_with_it_added(self):
        told = self.told(panel=True, mask=0xe)
        self.assertEqual(told["setStyleMask:"],
                         0xe | self.mac_window.NONACTIVATING_PANEL)

    def test_a_panel_that_already_has_the_bit_is_left_alone(self):
        """Every dictation runs this again, and a mask Cocoa did not need is a
        window it rebuilds underneath the indicator."""
        told = self.told(panel=True,
                         mask=0xe | self.mac_window.NONACTIVATING_PANEL)
        self.assertNotIn("setStyleMask:", told)

    def test_a_window_the_view_does_not_have_yet_is_not_messaged(self):
        self.assertEqual(self.told(window=0), {})
        self.assertFalse(self.answered)

    def test_nothing_is_sent_anywhere_but_cocoa(self):
        """Every other platform hands out a winId that means something else
        entirely, and messaging it crashes the run."""
        self.patch_attr(self.mac_window.QGuiApplication, "platformName",
                        staticmethod(lambda: "offscreen"))
        self.assertEqual(self.told(), {})
        self.assertFalse(self.answered)

    def test_reduce_motion_reads_workspace_and_handles_failure(self):
        appkit = FakeAppKit()
        appkit.ask_bool = mock.Mock(return_value=True)
        with mock.patch.object(self.mac_window, "_appkit", return_value=appkit):
            self.assertTrue(self.mac_window.reduce_motion())
        appkit.ask_bool.assert_called_once_with(1, "accessibilityDisplayShouldReduceMotion")
        with mock.patch.object(self.mac_window, "_appkit", side_effect=OSError):
            self.assertFalse(self.mac_window.reduce_motion())


class GivingTheFrontBack(DikteTest):
    """Opening the microphone brings Dikte to the front, and the window the
    user was dictating into goes inactive with the caret in it. Nothing can be
    asked of the capture session, so the front is put back afterwards.

    The watch is driven by hand here: what matters is what it decides, not how
    long Qt takes to tick.
    """

    def setUp(self):
        super().setUp()
        from dikte import app as dikte_module
        from dikte import mac_window
        self.dikte = dikte_module
        self.activated = []
        self.patch_attr(mac_window, "activate", self.activate)
        self.ticks = []
        outer = self

        class FakeTimer:
            """Records what it was asked to do and hands over the tick."""

            def __init__(self, _parent):
                self.interval = None
                self.running = False
                outer.ticks.append(self)

            def setInterval(self, milliseconds):
                self.interval = milliseconds

            def start(self):
                self.running = True

            def stop(self):
                self.running = False

            @property
            def timeout(self):
                return self

            def connect(self, slot):
                self.tick = slot

        self.patch_attr(dikte_module, "QTimer", FakeTimer)

        class BareDikte:
            """As much of the application as this one method touches."""

            app = None
            _front_watch = None
            _the_front = dikte_module.Dikte._the_front
            _give_the_front_back = dikte_module.Dikte._give_the_front_back
            _stop_watching_the_front = dikte_module.Dikte._stop_watching_the_front

        self.bare = BareDikte

    def activate(self, pid):
        self.activated.append(pid)
        return True

    def watching(self, was_in_front, dikte_in_front, on=None):
        from dikte import mac_window
        self.patch_attr(mac_window, "is_frontmost", lambda: dikte_in_front)
        dikte = on if on is not None else self.bare()
        dikte._give_the_front_back(was_in_front)
        return self.ticks[-1] if self.ticks else None

    def test_the_front_goes_back_to_whoever_had_it(self):
        watch = self.watching(4242, dikte_in_front=True)
        watch.tick()
        self.assertEqual(self.activated, [4242])
        self.assertTrue(watch.running)    # accepted is not the same as landed
        self.patch_attr(self.mac_window_module(), "is_frontmost", lambda: False)
        watch.tick()
        self.assertFalse(watch.running)

    def test_an_accepted_restore_is_not_sent_again_while_it_is_landing(self):
        watch = self.watching(4242, dikte_in_front=True)
        watch.tick()
        watch.tick()
        self.assertEqual(self.activated, [4242])
        self.assertTrue(watch.running)

    def test_an_accepted_restore_that_never_lands_still_times_out(self):
        watch = self.watching(4242, dikte_in_front=True)
        watch.tick()
        with mock.patch.object(self.dikte.time, "monotonic",
                               return_value=self.dikte.time.monotonic() + 60):
            watch.tick()
        self.assertFalse(watch.running)
        self.assertEqual(self.activated, [4242])

    def test_a_restore_the_system_refused_is_retried(self):
        from dikte import mac_window
        self.patch_attr(mac_window, "activate",
                        lambda pid: self.activated.append(pid) or False)
        watch = self.watching(4242, dikte_in_front=True)
        watch.tick()
        watch.tick()
        self.assertEqual(self.activated, [4242, 4242])
        self.assertTrue(watch.running)

    def test_a_front_that_was_never_taken_is_left_where_it_is(self):
        """The microphone does not always take it, and pulling an application
        forward that is already there is one flicker for nothing."""
        watch = self.watching(4242, dikte_in_front=False)
        watch.tick()
        self.assertEqual(self.activated, [])
        self.assertTrue(watch.running)    # still waiting for the moment

    def test_it_gives_up_rather_than_watching_for_ever(self):
        watch = self.watching(4242, dikte_in_front=False)
        with mock.patch.object(self.dikte.time, "monotonic",
                               return_value=self.dikte.time.monotonic() + 60):
            watch.tick()
        self.assertFalse(watch.running)
        self.assertEqual(self.activated, [])

    def test_a_dictation_started_in_dikte_itself_watches_nothing(self):
        """Settings is a window of ours, and the front is already where it
        belongs."""
        self.assertIsNone(self.watching(os.getpid(), dikte_in_front=True))

    def test_a_second_recording_calls_off_the_watch_the_first_one_left(self):
        """The older watch remembers where the older recording started, and by
        now that is the wrong window to be pulling forward."""
        dikte = self.bare()
        first = self.watching(4242, dikte_in_front=False, on=dikte)
        second = self.watching(1111, dikte_in_front=False, on=dikte)
        self.assertFalse(first.running)
        self.assertTrue(second.running)
        second.tick()                      # and the survivor is the new one
        self.patch_attr(self.mac_window_module(), "is_frontmost", lambda: True)
        second.tick()
        self.assertEqual(self.activated, [1111])

    def test_a_recording_nobody_needs_watching_for_still_calls_off_the_old_one(self):
        """Starting the next one from Dikte's own window is not a reason to
        leave the last one's watch running."""
        dikte = self.bare()
        first = self.watching(4242, dikte_in_front=False, on=dikte)
        self.watching(os.getpid(), dikte_in_front=False, on=dikte)
        self.assertFalse(first.running)
        self.assertIsNone(dikte._front_watch)

    def test_nobody_in_front_is_nobody_to_go_back_to(self):
        self.assertIsNone(self.watching(None, dikte_in_front=True))

    def mac_window_module(self):
        from dikte import mac_window
        return mac_window


class EveryRecordingProtectsTheFront(DikteTest):
    """Three ways in, dictation, agent and meeting, and all three open the same
    avfoundation capture, so all three take the front the same way. What is
    checked here is the order: the front has to be noted before the microphone
    is opened, and the watch armed after, or there is nothing to go back to.
    """

    def setUp(self):
        super().setUp()
        from dikte import app as dikte_module
        self.dikte = dikte_module
        self.order = []

    def app(self, **attributes):
        """A Dikte that records the order it does things in, and nothing else.

        The methods under test are called unbound against it, so the stand-ins
        go on the object rather than on the class.
        """
        dikte = mock.Mock(**attributes)
        dikte._run_id = 0
        dikte.conf = self.config(**{"mic_target": "", "max_seconds": 60,
                      "meeting_mic_target": "", "meeting_system_target": "",
                      "meeting_max_seconds": 60, "transcribe_provider": "local"})
        dikte._the_front.side_effect = lambda: self.order.append("noted") or 4242
        dikte._give_the_front_back.side_effect = (
            lambda pid: self.order.append(f"watching {pid}"))
        dikte._begin_recording = (
            lambda owner: self.dikte.Dikte._begin_recording(dikte, owner))
        dikte.recorder.start.side_effect = (
            lambda *_a: self.order.append("microphone"))
        dikte.meeting_recorder.start.side_effect = (
            lambda *_a: self.order.append("microphone"))
        # Nothing muted, so a cue plays at once.
        dikte._muted, dikte._unmuting, dikte._meeting_pending = False, 0, False
        dikte.output_mute.holding.return_value = False
        dikte._cue = lambda name: self.dikte.Dikte._cue(dikte, name)
        dikte._play = lambda name, run: self.dikte.Dikte._play(dikte, name, run)
        dikte._start_meeting_now = (
            lambda: self.dikte.Dikte._start_meeting_now(dikte))
        return dikte

    def test_a_dictation_notes_the_front_before_the_indicator_is_even_shown(self):
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        dikte.overlay.show_recording.side_effect = (
            lambda *_a: self.order.append("indicator"))
        self.dikte.Dikte.start(dikte)
        self.assertEqual(self.order,
                         ["noted", "indicator", "microphone", "watching 4242"])

    def test_the_agent_does_the_same(self):
        dikte = self.app(ask_state=self.dikte.IDLE, recording=False)
        self.dikte.Dikte.start_ask(dikte)
        self.assertEqual(self.order, ["noted", "microphone", "watching 4242"])

    def test_a_meeting_does_the_same(self):
        """The one most worth protecting: the user is in a call."""
        dikte = self.app(meeting_state=self.dikte.M_IDLE)
        dikte.meeting_recorder.active = True
        self.dikte.Dikte.start_meeting(dikte)
        self.assertEqual(self.order, ["noted", "microphone", "watching 4242"])

    def test_a_meeting_whose_microphone_never_opened_watches_nothing(self):
        dikte = self.app(meeting_state=self.dikte.M_IDLE)
        dikte.meeting_recorder.active = False
        self.dikte.Dikte.start_meeting(dikte)
        self.assertEqual(self.order, ["noted", "microphone"])

    def test_a_meeting_on_a_provider_with_no_timestamps_is_never_recorded(self):
        """Said before the hour of recording, not after it."""
        dikte = self.app(meeting_state=self.dikte.M_IDLE)
        dikte.conf["transcribe_provider"] = "gemini"
        self.dikte.Dikte.start_meeting(dikte)
        self.assertEqual(self.order, [])
        dikte.meeting_recorder.start.assert_not_called()
        message = dikte._on_meeting_error.call_args.args[0]
        self.assertIn("Google AI Studio", message)
        self.assertIn("timestamps", message)

    def test_a_refused_meeting_leaves_a_running_dictation_alone(self):
        """The meeting shortcut pressed mid-dictation must not end it."""
        dikte = self.app(meeting_state=self.dikte.M_IDLE)
        dikte.conf["transcribe_provider"] = "gemini"
        dikte._on_meeting_error = mock.Mock(
            side_effect=lambda message: self.dikte.Dikte._on_meeting_error(
                dikte, message))
        for name in ("_on_error", "_report", "_set_state"):
            setattr(dikte, name, getattr(self.dikte.Dikte, name).__get__(dikte))
        dikte._transcripts_pending = False
        dikte.state, dikte.recording = self.dikte.RECORDING, True
        self.dikte.Dikte.start_meeting(dikte)
        self.assertEqual(dikte.state, self.dikte.RECORDING)
        settled = [call.args[0] for call in dikte._settle.call_args_list]
        self.assertNotIn(self.dikte.DICTATION, settled)
        self.assertIn(self.dikte.MEETING, settled)
        dikte.overlay.show_error.assert_not_called()
        dikte.tray.showMessage.assert_called_once()
        dikte.cues.play.assert_not_called()

    def refused_meeting(self, state, ask_state):
        dikte = self.app(meeting_state=self.dikte.M_IDLE, state=state,
                         ask_state=ask_state, recording=self.dikte.RECORDING in (
                             state, ask_state))
        dikte.conf["transcribe_provider"] = "gemini"
        self.dikte.Dikte._on_meeting_error(dikte, "refused")
        return dikte

    def test_a_refused_meeting_is_heard_when_no_microphone_is_open(self):
        for state in (self.dikte.IDLE, self.dikte.BUSY):
            with self.subTest(state=state):
                dikte = self.refused_meeting(state, self.dikte.IDLE)
                dikte.cues.play.assert_called_once_with("failed")

    def test_a_refused_meeting_keeps_its_cue_out_of_a_question(self):
        dikte = self.refused_meeting(self.dikte.IDLE, self.dikte.RECORDING)
        dikte.cues.play.assert_not_called()
        dikte._report.assert_called_once_with("refused", dikte.overlay)


class TheStartCueWaitsForSound(DikteTest):
    """The capture program takes about a second to open a Windows microphone.
    A cue on the key press tells the user to speak into that second, and the
    first words go nowhere; it has to wait for the first block of sound."""

    def setUp(self):
        super().setUp()
        from dikte import app as dikte_module
        self.dikte = dikte_module

    def app(self, **attributes):
        dikte = mock.Mock(**attributes)
        dikte._run_id = 0
        dikte.paused = False
        dikte.conf = self.config(mic_target="", max_seconds=60)
        dikte._begin_recording = (
            lambda owner: self.dikte.Dikte._begin_recording(dikte, owner))
        # Nothing muted, so a cue plays at once.
        dikte._muted, dikte._unmuting, dikte._meeting_pending = False, 0, False
        dikte._cue = lambda name: self.dikte.Dikte._cue(dikte, name)
        dikte._play = lambda name, run: self.dikte.Dikte._play(dikte, name, run)
        return dikte

    def test_pressing_the_key_plays_nothing_yet(self):
        for start, state in (("start", "state"), ("start_ask", "ask_state")):
            with self.subTest(start=start):
                dikte = self.app(**{state: self.dikte.IDLE}, recording=False)
                getattr(self.dikte.Dikte, start)(dikte)
                dikte.cues.play.assert_not_called()

    def test_the_first_sound_plays_it_once(self):
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        self.dikte.Dikte.start(dikte)
        dikte.recording = True
        self.dikte.Dikte._on_level(dikte, 0.2)
        self.dikte.Dikte._on_level(dikte, 0.4)
        dikte.cues.play.assert_called_once_with("start")
        self.assertEqual(dikte._paused_ms, 0)

    def test_the_clock_starts_with_the_sound(self):
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        self.dikte.Dikte.start(dikte)
        dikte.elapsed.reset_mock()
        dikte.recording = True
        self.dikte.Dikte._on_level(dikte, 0.2)
        dikte.elapsed.restart.assert_called_once_with()

    def test_sound_arriving_after_the_stop_plays_nothing(self):
        """A block read just before the stop can land after it."""
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        self.dikte.Dikte.start(dikte)
        dikte.recording = False
        self.dikte.Dikte._on_level(dikte, 0.2)
        dikte.cues.play.assert_not_called()

    def test_sound_that_lands_after_a_pause_waits_for_the_resume(self):
        """A block already on its way when the pause came must not restart the
        clock under the pause, nor play the cue then."""
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        self.dikte.Dikte.start(dikte)
        dikte.recording, dikte.paused = True, True
        self.dikte.Dikte._on_level(dikte, 0.2)
        dikte.cues.play.assert_not_called()
        self.assertFalse(dikte._heard)
        dikte.paused = False
        self.dikte.Dikte._on_level(dikte, 0.2)
        dikte.cues.play.assert_called_once_with("start")

    def test_sound_that_lands_after_the_stop_is_held_plays_nothing(self):
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        self.dikte.Dikte.start(dikte)
        dikte.recording, dikte._stop_held_since = True, 1.0
        self.dikte.Dikte._on_level(dikte, 0.2)
        dikte.cues.play.assert_not_called()

    def test_record_seconds_counts_from_the_first_sound(self):
        """`dikte record --seconds 5` records five seconds of sound, not five
        seconds of which the first was the microphone opening."""
        dikte = self.app(state=self.dikte.RECORDING, _run_id=3, _heard=True)
        dikte._run_id = 3
        dikte._recorded_seconds.return_value = 3.8
        with mock.patch.object(self.dikte.QTimer, "singleShot") as later:
            self.dikte.Dikte._auto_stop(dikte, 3, 5.0)
        dikte.stop.assert_not_called()
        self.assertEqual(later.call_args[0][0], 1200)

        dikte._recorded_seconds.return_value = 5.0
        self.dikte.Dikte._auto_stop(dikte, 3, 5.0)
        dikte.stop.assert_called_once_with()

    def test_record_seconds_waits_for_a_microphone_still_opening(self):
        """`--seconds 1` on a device that takes two seconds to open."""
        dikte = self.app(state=self.dikte.RECORDING, _heard=False)
        dikte.elapsed.elapsed.return_value = 1000
        with mock.patch.object(self.dikte.QTimer, "singleShot") as later:
            self.dikte.Dikte._auto_stop(dikte, 0, 1.0)
        dikte.stop.assert_not_called()
        # The re-armed call is for the same run.
        later.call_args[0][1]()
        dikte._auto_stop.assert_called_once_with(0, 1.0)
        dikte._heard, dikte._recorded_seconds.return_value = True, 1.0
        self.dikte.Dikte._auto_stop(dikte, 0, 1.0)
        dikte.stop.assert_called_once_with()

    def test_record_seconds_gives_up_on_a_microphone_that_never_opens(self):
        dikte = self.app(state=self.dikte.RECORDING, _heard=False)
        dikte.elapsed.elapsed.return_value = int(
            (1.0 + self.dikte.MIC_OPEN_GRACE) * 1000)
        self.dikte.Dikte._auto_stop(dikte, 0, 1.0)
        dikte.stop.assert_called_once_with()

    def test_record_seconds_leaves_a_later_run_alone(self):
        dikte = self.app(state=self.dikte.RECORDING, _heard=True)
        dikte._run_id = 3
        with mock.patch.object(self.dikte.QTimer, "singleShot") as later:
            self.dikte.Dikte._auto_stop(dikte, 2, 5.0)
        dikte.stop.assert_not_called()
        later.assert_not_called()

    def test_record_seconds_stops_a_paused_recording_on_time(self):
        dikte = self.app(state=self.dikte.RECORDING, _heard=True)
        dikte.paused = True
        dikte._recorded_seconds.return_value = 1.0
        self.dikte.Dikte._auto_stop(dikte, 0, 5.0)
        dikte.stop.assert_called_once_with()

    def test_every_recording_waits_again(self):
        dikte = self.app(state=self.dikte.IDLE, recording=False)
        for _ in range(2):
            self.dikte.Dikte.start(dikte)
            dikte.recording = True
            self.dikte.Dikte._on_level(dikte, 0.2)
            dikte.recording = False
        self.assertEqual(dikte.cues.play.call_args_list,
                         [mock.call("start"), mock.call("start")])


class Overlay(DikteTest):
    def overlay(self, **kwargs):
        widget = overlay_module.Overlay(**kwargs)
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        return widget

    def test_it_never_takes_focus(self):
        """It appears while you are typing; stealing the keyboard would be rude."""
        from PyQt6.QtCore import Qt
        flags = self.overlay().windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)

    def test_it_lets_a_click_through_to_whatever_is_under_it(self):
        """A visible indicator must not intercept clicks beneath it."""
        from PyQt6.QtCore import Qt
        flags = self.overlay().windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowTransparentForInput)

    def test_the_one_that_takes_clicks_unmaps_when_dismissed(self):
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        self.assertTrue(widget.isVisible())
        widget.dismiss()
        widget._presence_anim.setCurrentTime(widget._presence_anim.duration())
        self.assertFalse(widget.isVisible())
        widget.show_busy("Asking Claude…")
        self.assertTrue(widget.isVisible())

    def test_recording_then_working_then_done(self):
        widget = self.overlay()
        widget.show_recording()
        self.assertTrue(widget.showing)
        widget.push_level(0.5)
        widget.set_seconds(3)
        widget.show_busy("Transcribing…")
        widget.show_done("Pasted")
        widget._conceal()
        self.assertFalse(widget.showing)
        widget._presence_anim.setCurrentTime(widget._presence_anim.duration())
        self.assertFalse(widget.isVisible())

    def test_presence_reverses_without_a_jump_and_conceals_immediately(self):
        widget = self.overlay(dismissable=True)
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.QGuiApplication, "platformName",
                                  return_value="offscreen"):
            widget.show_busy("Working")
            widget._presence_anim.setCurrentTime(160)
            widget.dismiss()
            self.assertEqual(widget.state, "hidden")
            self.assertFalse(widget.showing)
            self.assertFalse(widget._takes_clicks)
            self.assertTrue(widget.windowHandle().flags()
                            & Qt.WindowType.WindowTransparentForInput)
            event = mock.Mock()
            widget.mousePressEvent(event)
            event.ignore.assert_called_once()
            self.assertTrue(widget.isVisible())
            widget._presence_anim.setCurrentTime(60)
            halfway = widget.presence
            widget.show_busy("Again")
            self.assertEqual(widget.presence, halfway)
            self.assertEqual(widget._presence_anim.startValue(), halfway)
            widget._presence_anim.setCurrentTime(160)
            widget.dismiss()
            widget._presence_anim.setCurrentTime(120)
            self.assertFalse(widget.isVisible())
            self.assertFalse(widget._anim.isActive())
            self.assertFalse(widget._opening_timer.isActive())
            self.assertFalse(widget._hide_timer.isActive())

    def test_reduced_motion_and_xcb_hide_at_once(self):
        widget = self.overlay()
        with mock.patch.object(overlay_module, "reduce_motion", return_value=True):
            widget.show_busy("Working")
            self.assertEqual(widget.presence, 1)
            self.assertEqual(widget._anim.interval(), 33)
            widget.show_busy("A much longer message " * 5)
            self.assertFalse(widget._shrinking)
            self.assertIsNone(widget._old_picture)
            widget.dismiss()
            self.assertFalse(widget.isVisible())
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.QGuiApplication, "platformName",
                                  return_value="xcb"):
            widget.show_busy("Working")
            self.assertEqual(widget.presence, 1)
            widget.show_busy("A much longer progress message " * 5)
            self.assertTrue(widget._shrinking)
            self.assertIsNotNone(widget._old_picture)
            widget.dismiss()
            self.assertFalse(widget.isVisible())

    def test_immediate_dismiss_finishes_an_in_progress_fade(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.QGuiApplication, "platformName",
                                  return_value="offscreen"):
            widget = self.overlay()
            widget.show_busy("Working")
            widget._presence_anim.setCurrentTime(160)
            widget.dismiss()
            self.assertTrue(widget.isVisible())
            widget.dismiss(immediate=True)
            self.assertFalse(widget.isVisible())
            self.assertEqual(widget._presence_anim.state().value, 0)

    def test_real_qt_motion_preference_is_read(self):
        try:
            from PyQt6.QtGui import QAccessibilityHints
        except ImportError:
            self.skipTest("QAccessibilityHints is not available in this PyQt6")
        if not hasattr(QAccessibilityHints, "motionPreference") or not hasattr(Qt, "MotionPreference"):
            self.skipTest("motion preferences are not available in this PyQt6")
        with mock.patch.object(overlay_module.sys, "platform", "linux"), \
                mock.patch.object(QAccessibilityHints, "motionPreference",
                                  return_value=Qt.MotionPreference.ReducedMotion):
            self.assertTrue(overlay_module.reduce_motion())
        with mock.patch.object(overlay_module.sys, "platform", "linux"), \
                mock.patch.object(QAccessibilityHints, "motionPreference",
                                  return_value=Qt.MotionPreference.NoPreference):
            self.assertFalse(overlay_module.reduce_motion())

    def test_older_qt_uses_the_style_animation_hint(self):
        style = mock.Mock()
        with mock.patch.object(overlay_module.sys, "platform", "linux"), \
                mock.patch.object(overlay_module.QGuiApplication, "styleHints", return_value=object()), \
                mock.patch.object(QApplication, "style", return_value=style):
            style.styleHint.return_value = 0
            self.assertTrue(overlay_module.reduce_motion())
            style.styleHint.return_value = 200
            self.assertFalse(overlay_module.reduce_motion())

    def test_width_grows_from_its_previous_painted_width(self):
        widget = self.overlay()
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False):
            widget.show_busy("Short")
            widget._presence_anim.setCurrentTime(160)
            old = widget.width()
            widget.show_busy("A much longer progress message " * 5)
            self.assertGreater(widget.width(), old)
            self.assertEqual(widget._across(), old)
            widget._drawing_in.setCurrentTime(overlay_module.DRAW_IN_MS // 2)
            self.assertGreater(widget._across(), old)
            self.assertLess(widget._across(), widget.width())
            image = widget.grab().toImage()
            self.assertEqual(image.pixelColor(int(widget._across()) + 5, 24).alpha(), 0)
            widget._drawing_in.setCurrentTime(overlay_module.DRAW_IN_MS)
            self.assertEqual(widget._across(), widget.width())

    def test_state_crossfade_finishes_at_the_plain_new_picture(self):
        widget = self.overlay()
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False):
            widget.show_busy("Working")
            widget._presence_anim.setCurrentTime(160)
            old = widget.grab().toImage()
            widget.show_done("Done")
            widget._drawing_in.setCurrentTime(overlay_module.DRAW_IN_MS)
            self.assertIsNotNone(widget._old_picture)
            widget._state_anim.setCurrentTime(70)
            middle = widget.grab().toImage()
            self.assertNotEqual(middle, old)
            widget._state_anim.setCurrentTime(180)
            finished = widget.grab().toImage()
            self.assertNotEqual(middle, finished)
            self.assertIsNone(widget._old_picture)
        with mock.patch.object(overlay_module, "reduce_motion", return_value=True):
            direct = self.overlay()
            direct.show_done("Done")
            self.assertEqual(finished, direct.grab().toImage())

    def test_crossfade_pixels_are_the_weighted_sum(self):
        widget = self.overlay()
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False):
            widget.show_busy("MMMM")
            widget._presence_anim.setCurrentTime(160)
            old = widget.grab().toImage()
            widget.show_busy("IIII")
            self.assertEqual(old, widget.grab().toImage())
            widget._state_anim.setCurrentTime(70)
            middle = widget.grab().toImage()
            widget._state_anim.setCurrentTime(140)
            new = widget.grab().toImage()
        point = max(((x, y) for x in range(46, 100) for y in range(8, 40)),
                    key=lambda p: sum(abs(a - b) for a, b in zip(
                        old.pixelColor(*p).getRgb(), new.pixelColor(*p).getRgb())))
        a, b, actual = (image.pixelColor(*point).getRgb() for image in (old, new, middle))
        self.assertNotEqual(a, b)
        for before, after, got in zip(a, b, actual):
            self.assertLessEqual(abs(got - round(before * 0.125 + after * 0.875)), 2,
                                 (point, a, b, actual))

    def test_crossfade_preserves_translucent_background(self):
        from PyQt6.QtGui import QColor
        widget = self.overlay()
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False):
            widget.show_busy("Working")
            widget._presence_anim.setCurrentTime(160)
            widget.colors["base"] = QColor(200, 0, 0, 128)
            old = widget.grab().toImage().pixelColor(120, 30)
            widget._remember_picture()
            widget.colors["base"] = QColor(0, 0, 200, 64)
            widget._transition()
            widget._state_anim.setCurrentTime(70)
            mid = widget.grab().toImage().pixelColor(120, 30)
            widget._state_anim.setCurrentTime(140)
            new = widget.grab().toImage().pixelColor(120, 30)
        alpha = old.alpha() * 0.125 + new.alpha() * 0.875
        self.assertLessEqual(abs(mid.alpha() - round(alpha)), 2)
        for before, after, got in zip(old.getRgb()[:3], new.getRgb()[:3], mid.getRgb()[:3]):
            expected = (before * old.alpha() * 0.125 + after * new.alpha() * 0.875) / alpha
            self.assertLessEqual(abs(got - round(expected)), 4)

    def test_static_indicator_starts_following_when_settings_change(self):
        widget = self.overlay()
        widget.show_warning("Warning")
        self.assertFalse(widget._anim.isActive())
        widget.follow_pointer = True
        self.assertTrue(widget._anim.isActive())

    def test_stack_waits_for_lower_window_to_finish_fading(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.QGuiApplication, "platformName",
                                  return_value="offscreen"):
            lower = self.overlay()
            upper = self.overlay(below=lower)
            lower.show_busy("Lower")
            lower._presence_anim.setCurrentTime(160)
            upper.show_busy("Upper")
            stacked = upper.pos()
            lower.dismiss()
            self.assertFalse(lower.showing)
            upper._last_tick -= 0.034
            upper._tick()
            self.assertEqual(upper.pos(), stacked)
            lower._presence_anim.setCurrentTime(120)
            upper._last_tick -= 0.034
            upper._tick()
            self.assertNotEqual(upper.pos(), stacked)

    def test_stack_moves_on_the_next_tick_after_immediate_hide(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=True):
            lower = self.overlay()
            upper = self.overlay(below=lower)
            lower.show_busy("Lower")
            upper.show_busy("Upper")
            stacked = upper.pos()
            lower.dismiss()
            self.assertFalse(lower.isVisible())
            upper._last_tick -= 0.034
            upper._tick()
            self.assertNotEqual(upper.pos(), stacked)

    def test_a_new_recording_and_meeting_clear_wave_history(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False):
            widget = self.overlay()
            for start in (widget.show_recording, widget.show_meeting):
                widget._wave_history = [0.9] * 4
                widget._wave_history2 = [0.8] * 4
                widget._wave_offset = 4
                widget._wave_time = 0.02
                start()
                self.assertEqual((widget._wave_history, widget._wave_history2), ([], []))
                self.assertEqual((widget._wave_offset, widget._wave_time), (0, 0))
                widget.push_level(0.7)
                self.assertEqual(widget._smooth_levels(widget.levels), [0.0] * overlay_module.BARS)
                widget._wave_offset = 100
                self.assertEqual(widget._smooth_levels(widget.levels)[0], 0.0)

    def test_a_long_stall_discards_old_wave_samples(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.time, "monotonic", return_value=10.0) as clock:
            widget = self.overlay()
            widget.show_meeting()
            widget.levels = [0.3] * overlay_module.BARS
            widget.levels2 = [0.5] * overlay_module.BARS
            widget._wave_history = [0.9] * 4
            widget._wave_history2 = [0.8] * 4
            widget._wave_offset = 4
            clock.return_value = 11.0
            widget._tick()
            self.assertEqual((widget._wave_history, widget._wave_history2), ([], []))
            self.assertEqual(widget._wave_offset, 0)
            self.assertEqual(widget._smooth_levels(widget.levels), widget.levels)
            self.assertEqual(widget._smooth_levels(widget.levels2), widget.levels2)
            widget.grab()

    def test_waveform_follows_elapsed_time_and_timer_follows_state(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.time, "monotonic", return_value=10.0) as clock:
            widget = self.overlay()
            widget.show_recording()
            self.assertEqual(widget._anim.interval(), 16)
            widget.push_level(0.8)
            clock.return_value = 10.0165
            widget._tick()
            halfway = widget._smooth_levels(widget.levels)
            self.assertGreater(halfway[-1], 0)
            clock.return_value = 10.033
            widget._tick()
            after_two = list(widget.levels)
            other = self.overlay()
            clock.return_value = 10.0
            other.show_recording()
            other.push_level(0.8)
            clock.return_value = 10.033
            other._tick()
            self.assertEqual(after_two, other.levels)
            widget.show_busy("Working")
            self.assertEqual(widget._anim.interval(), 33)
            widget.show_warning("Warning")
            self.assertFalse(widget._anim.isActive())
            widget.dismiss()
            self.assertFalse(widget._anim.isActive())
            widget.follow_pointer = True
            widget.set_paused(True)
            self.assertFalse(widget._anim.isActive())

    def test_pushed_samples_move_without_a_bar_jump(self):
        with mock.patch.object(overlay_module, "reduce_motion", return_value=False), \
                mock.patch.object(overlay_module.time, "monotonic", return_value=0.0) as clock:
            widget = self.overlay()
            widget.show_recording()
            widget.levels = [i / 100 for i in range(overlay_module.BARS)]
            drawn = [widget._smooth_levels(widget.levels)[10]]
            for frame in range(1, 13):
                clock.return_value = frame * 0.016
                if frame % 4 == 0:
                    widget.push_level(0.22)
                widget._tick()
                drawn.append(widget._smooth_levels(widget.levels)[10])
            self.assertLess(max(abs(b - a) for a, b in zip(drawn, drawn[1:])), 0.009)
            speed = (drawn[-1] - drawn[0]) / 0.01 / (12 * 0.016)
            self.assertGreater(speed, 30)
            self.assertLess(speed, 50)
    def test_a_recording_gives_the_microphone_a_moment(self):
        """Where the first block of sound arrives at once, nothing says
        opening: the ribbon comes up as the recording it is about to be."""
        widget = self.overlay()
        widget.show_recording()
        self.assertFalse(widget.opening)
        self.assertTrue(widget._opening_timer.isActive())
        self.assertEqual(widget.accessibleName(), "Recording")
        widget.push_level(0.5)
        self.assertFalse(widget._opening_timer.isActive())
        widget._still_opening()   # a timeout already on its way changes nothing
        self.assertFalse(widget.opening)
        self.assertEqual(widget.width(), overlay_module.MIN_WIDTH)

    def test_no_sound_after_that_moment_says_it_is_opening(self):
        """Shown on the key press, but nothing is heard until the microphone
        has opened: the ribbon must not pulse over words that are being lost."""
        widget = self.overlay()
        widget.show_recording()
        widget._opening_timer.timeout.emit()
        self.assertTrue(widget.opening)
        self.assertEqual(widget.accessibleName(), "Opening the microphone…")
        widget.grab()   # paints the opening ribbon
        widget.push_level(0.5)
        self.assertFalse(widget.opening)
        self.assertEqual(widget.accessibleName(), "Recording")
        widget.grab()

    def test_the_opening_ribbon_is_wide_enough_for_its_words(self):
        widget = self.overlay()
        widget.show_recording()
        widget._still_opening()
        opening = widget.width()
        widget.push_level(0.5)
        widget._drawing_in.setCurrentTime(overlay_module.DRAW_IN_MS)
        self.assertGreaterEqual(opening, widget.width())
        self.assertEqual(widget.width(), overlay_module.MIN_WIDTH)

    def test_a_question_opens_the_same_way(self):
        widget = self.overlay()
        widget.show_recording(asking=True)
        widget._still_opening()
        self.assertEqual(widget.accessibleName(), "Opening the microphone…")
        widget.push_level(0.5)
        self.assertEqual(widget.accessibleName(), "Recording a command")

    def test_every_recording_waits_for_its_own_sound(self):
        widget = self.overlay()
        widget.show_recording()
        widget.push_level(0.5)
        widget.show_busy("Transcribing…")
        widget.show_recording()
        self.assertFalse(widget.heard)
        widget._still_opening()
        self.assertTrue(widget.opening)

    def test_a_recording_stopped_before_any_sound_moves_on(self):
        """The next state has its own words; neither the timeout nor a block
        that lands late may put the opening back over them."""
        widget = self.overlay()
        widget.show_recording()
        widget.show_busy("Transcribing…")
        widget._still_opening()
        self.assertFalse(widget.opening)
        self.assertEqual(widget.accessibleName(), "Working. Transcribing…")
        widget.show_recording()
        widget._still_opening()
        widget.show_busy("Transcribing…")
        widget.push_level(0.5)
        self.assertEqual(widget.accessibleName(), "Working. Transcribing…")
        widget.grab()

    def test_a_meeting_does_not_wait_on_push_level(self):
        """Its levels arrive through push_levels, which never ends an opening."""
        widget = self.overlay()
        widget.show_recording()
        widget.show_meeting()
        self.assertFalse(widget._opening_timer.isActive())
        widget._still_opening()
        self.assertFalse(widget.opening)

    def test_a_held_recording_says_so_and_stops_moving(self):
        """Everything about the ribbon says a recording is running; a pause the
        ribbon did not show would leave all of it saying the opposite."""
        widget = self.overlay()
        widget.show_recording()
        widget.push_level(0.8)
        widget.set_paused(True)
        levels = list(widget.levels)
        widget._tick()
        self.assertEqual(widget.levels, levels)
        widget.set_paused(False)
        widget._last_tick -= 0.034
        widget._tick()
        self.assertNotEqual(widget.levels, levels)

    def test_a_new_recording_is_never_the_last_one_still_held(self):
        widget = self.overlay()
        widget.show_recording()
        widget.set_paused(True)
        widget.show_recording()
        self.assertFalse(widget.paused)

    def test_a_meeting_shows_both_sides(self):
        widget = self.overlay()
        widget.show_meeting()
        widget.push_levels(0.4, 0.7)
        self.assertTrue(widget.showing)

    def test_every_corner_is_understood(self):
        for corner in ("top-left", "top-right", "bottom-left", "bottom-right"):
            with self.subTest(corner=corner):
                widget = self.overlay(corner=corner)
                widget.show_recording()
                widget._reposition()

    def test_a_named_screen_is_used_instead_of_the_pointer_screen(self):
        screen = mock.Mock()
        screen.name.return_value = "DP-1"
        screen.availableGeometry.return_value = settings_ui.QRect(1920, 0, 1920, 1080)
        widget = self.overlay(screen_name="DP-1")
        with mock.patch.object(QApplication, "screens", return_value=[screen]), \
                mock.patch.object(QApplication, "screenAt") as screen_at:
            widget._reposition()
        screen_at.assert_not_called()
        self.assertEqual(widget.pos(), QPoint(1948, 1003))

    def _screen(self, name, area):
        screen = mock.Mock()
        screen.name.return_value = name
        screen.availableGeometry.return_value = area
        return screen

    def _kwin(self, *answer):
        kwin = mock.Mock()
        kwin.isValid.return_value = True
        kwin.call.return_value.arguments.return_value = list(answer)
        return kwin

    def test_the_compositor_says_which_screen_the_pointer_is_on(self):
        """Wayland tells a client where the pointer is only while it is over one
        of that client's own windows, so QCursor.pos() comes back at the origin
        and every indicator lands on whichever screen holds it. KWin knows."""
        screens = [self._screen("DP-1", settings_ui.QRect(0, 0, 1920, 1080)),
                   self._screen("DP-2", settings_ui.QRect(1920, 0, 1920, 1080))]
        widget = self.overlay()
        with mock.patch.object(overlay_module, "_kwin", self._kwin("DP-2")), \
                mock.patch.object(QApplication, "screens", return_value=screens), \
                mock.patch.object(QApplication, "screenAt") as screen_at:
            widget._reposition()
        screen_at.assert_not_called()
        self.assertEqual(widget.pos(), QPoint(1948, 1003))

    def test_the_pointer_decides_when_the_compositor_will_not_say(self):
        """Every desktop but Plasma, and Plasma while KWin is being replaced."""
        screens = [self._screen("DP-1", settings_ui.QRect(0, 0, 1920, 1080))]
        widget = self.overlay()
        with mock.patch.object(overlay_module, "_kwin", self._kwin()), \
                mock.patch.object(QApplication, "screens", return_value=screens), \
                mock.patch.object(QApplication, "screenAt",
                                  return_value=screens[0]) as screen_at:
            widget._reposition()
        screen_at.assert_called()
        self.assertEqual(widget.pos(), QPoint(28, 1003))

    def _two_screens(self):
        return [self._screen("DP-1", settings_ui.QRect(0, 0, 1920, 1080)),
                self._screen("DP-2", settings_ui.QRect(1920, 0, 1920, 1080))]

    def _ticks_on(self, widget, screens, kwin):
        """Run the ribbon long enough for one look at where the pointer is."""
        with mock.patch.object(overlay_module, "_kwin", kwin), \
                mock.patch.object(QApplication, "screens", return_value=screens), \
                mock.patch.object(QApplication, "screenAt", return_value=screens[0]):
            for _ in range(overlay_module.FOLLOW_EVERY):
                widget._last_tick -= 0.034
                widget._tick()

    def test_it_can_be_told_to_keep_up_with_the_pointer(self):
        """The screen it started on is not always the screen you end up on."""
        screens = self._two_screens()
        kwin = self._kwin("DP-2")
        widget = self.overlay(follow_pointer=True)
        with mock.patch.object(overlay_module, "_kwin", kwin), \
                mock.patch.object(QApplication, "screens", return_value=screens):
            widget.show_recording()
        self.assertEqual(widget.pos(), QPoint(1948, 1003))
        kwin.call.return_value.arguments.return_value = ["DP-1"]
        self._ticks_on(widget, screens, kwin)
        self.assertEqual(widget.pos(), QPoint(28, 1003))

    def test_it_stays_where_it_appeared_unless_it_was_told_otherwise(self):
        """Left off, because an indicator that jumps desks mid-sentence is one
        more thing moving while you are trying to talk."""
        screens = self._two_screens()
        kwin = self._kwin("DP-2")
        widget = self.overlay()
        with mock.patch.object(overlay_module, "_kwin", kwin), \
                mock.patch.object(QApplication, "screens", return_value=screens):
            widget.show_recording()
        kwin.call.return_value.arguments.return_value = ["DP-1"]
        self._ticks_on(widget, screens, kwin)
        self.assertEqual(widget.pos(), QPoint(1948, 1003))

    def test_a_named_screen_is_never_left_for_the_pointer(self):
        """Naming one is the whole answer; following it would undo the naming."""
        screens = self._two_screens()
        kwin = self._kwin("DP-2")
        widget = self.overlay(screen_name="DP-1", follow_pointer=True)
        with mock.patch.object(QApplication, "screens", return_value=screens):
            widget.show_recording()
        self._ticks_on(widget, screens, kwin)
        kwin.call.assert_not_called()
        self.assertEqual(widget.pos(), QPoint(28, 1003))

    def test_the_one_on_top_goes_where_the_one_underneath_is(self):
        """Asking for itself would put the pair on two monitors, with this one
        raised over a ribbon that is not underneath it."""
        screens = self._two_screens()
        kwin = self._kwin("DP-2")
        first = self.overlay()
        with mock.patch.object(overlay_module, "_kwin", kwin), \
                mock.patch.object(QApplication, "screens", return_value=screens):
            first.show_recording()
            kwin.call.return_value.arguments.return_value = ["DP-1"]
            second = self.overlay(below=first)
            second.show_busy("Asking Claude…")
        self.assertEqual(first.pos(), QPoint(1948, 1003))
        self.assertEqual(second.pos(), QPoint(1948, 945))

    def test_the_compositor_is_asked_only_now_and_then(self):
        """Every tick would be thirty conversations a second about a hand
        moving a mouse."""
        screens = self._two_screens()
        kwin = self._kwin("DP-2")
        widget = self.overlay(follow_pointer=True)
        with mock.patch.object(overlay_module, "_kwin", kwin), \
                mock.patch.object(QApplication, "screens", return_value=screens):
            widget.show_recording()
        kwin.call.reset_mock()
        self._ticks_on(widget, screens, kwin)
        self.assertEqual(kwin.call.call_count, 1)

    def test_a_warning_and_an_error_both_show(self):
        widget = self.overlay()
        widget.show_warning("cleanup failed")
        widget.show_error("no microphone")

    def test_one_indicator_can_stack_above_another(self):
        first = self.overlay()
        first.show_recording()
        second = self.overlay(below=first)
        second.show_busy("Asking Claude…")
        self.assertTrue(second.showing)

    def test_a_job_in_progress_can_be_waved_away(self):
        """Ten minutes of work should not have to be watched for ten minutes."""
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        widget.dismiss()
        self.assertFalse(widget.showing)

    def test_progress_stays_away_once_it_was_waved_off(self):
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        widget.muted = True
        widget.dismiss()
        widget.show_busy("Reading a web page…")
        self.assertFalse(widget.showing)

    def test_the_outcome_shows_even_so(self):
        """Waving it away asks not to be watched, not to be kept in the dark."""
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        widget.muted = True
        widget.dismiss()
        widget.show_done("Pasted")
        self.assertTrue(widget.showing)

    def test_a_new_run_starts_visible_whatever_the_last_one_did(self):
        widget = self.overlay(dismissable=True)
        widget.muted = True
        widget.show_recording()
        self.assertTrue(widget.showing)
        self.assertFalse(widget.muted)


class MicrophoneChange(DikteTest):
    def test_a_replacement_needs_an_explicit_yes(self):
        from dikte import app, wasapi
        controller = mock.Mock(meeting_state=app.M_RECORDING, _mic_prompt=None)
        offer = app.Dikte._offer_microphone.__get__(controller)
        buttons = QMessageBox.StandardButton
        for answer in (buttons.No, buttons.Yes):
            proposal = wasapi.Replacement(mock.Mock(id="other"))
            proposal.name = "Desk microphone"
            offer(proposal)
            box = controller._mic_prompt
            self.assertIn(proposal.name, box.text())
            self.assertEqual(box.defaultButton(), box.button(buttons.No))
            # Stop and Cancel in the home window have to stay clickable.
            self.assertTrue(box.isVisible())
            self.assertFalse(box.isModal())
            self.assertFalse(proposal.approved.is_set())
            box.button(answer).click()
            self.assertEqual(proposal.approved.is_set(), answer == buttons.Yes)
        offer(None)
        self.assertIsNone(controller._mic_prompt)

    def test_keeping_what_was_captured_is_said_only_if_there_is_any(self):
        from dikte import app
        for kept in (True, False):
            controller = mock.Mock(meeting_state=app.M_RECORDING)
            controller.meeting_recorder.has_sound.return_value = kept
            app.Dikte._on_meeting_died(controller)
            self.assertEqual(controller.tray.showMessage.called, kept)
            controller.stop_meeting.assert_called_once()

    def test_typing_does_not_answer_the_offer(self):
        from dikte import app, wasapi
        controller = mock.Mock(meeting_state=app.M_RECORDING, _mic_prompt=None)
        proposal = wasapi.Replacement(mock.Mock(id="other"))
        proposal.name = "Desk microphone"
        app.Dikte._offer_microphone(controller, proposal)
        box = controller._mic_prompt
        self.addCleanup(box.close)
        self.assertTrue(box.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        for key in (Qt.Key.Key_Y, Qt.Key.Key_N):
            QTest.keyClick(box, key)
            QTest.qWait(200)  # Qt presses the button of a letter for 100 ms
            self.assertTrue(box.isVisible())
        self.assertFalse(proposal.approved.is_set())


class MeetingSources(DikteTest):
    """What the Meeting tab says about the far side, per sound system.

    The box that picks it is empty on a system that cannot record it, and an
    empty box with nothing next to it reads as a list that has not loaded yet.
    """

    def notes(self, meetings):
        with mock.patch.object(audio, "sound",
                               return_value=audio.PULSE._replace(
                                   meetings=meetings)), \
                only_these_tools(), \
                mock.patch.object(settings_ui.SettingsWindow, "_load_models"), \
                mock.patch.object(settings_ui.SettingsWindow,
                                  "_load_transcribe_models"), \
                mock.patch.object(settings_ui.SettingsWindow,
                                  "_load_codex_models"), \
                mock.patch.object(settings_ui.SettingsWindow,
                                  "_load_agy_models"), \
                mock.patch.object(settings_ui.SettingsWindow,
                                  "_load_hosted_models"):
            window = settings_ui.SettingsWindow(cfg.Config())
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        # One line on screen, the rest in the tooltip of its (i).
        return " ".join(label.text() + " " + label.toolTip()
                        for label in window.findChildren(settings_ui.QLabel))

    def test_a_system_that_cannot_record_the_far_side_says_so(self):
        self.assertIn("nothing that records what the speakers",
                      self.notes(meetings=False))

    def test_a_system_that_can_says_nothing_of_the_sort(self):
        self.assertNotIn("nothing that records what the speakers",
                         self.notes(meetings=True))


if __name__ == "__main__":
    unittest.main()


class StartAtLogin(DikteTest):
    """The one box whose truth is the system's login entry, not the config."""

    def setUp(self):
        super().setUp()
        self.entry = False
        for name in ("_load_transcribe_models", "_load_models",
                     "_load_codex_models", "_load_agy_models",
                     "_load_hosted_models", "_refresh_processing_devices"):
            self.enterContext(mock.patch.object(settings_ui.SettingsWindow, name))
        self.enterContext(mock.patch.object(settings_ui.LocalModelBox, "_fetch_models"))
        self.enterContext(mock.patch.object(audio, "list_sources", return_value=[]))
        self.enterContext(mock.patch.object(QMessageBox, "information"))
        self.warning = self.patch_attr(QMessageBox, "warning", mock.Mock())
        self.patch_attr(settings_ui.integrate, "starts_at_login", lambda: self.entry)
        self.set = self.patch_attr(settings_ui.integrate, "set_start_at_login",
                                   mock.Mock(side_effect=self._set))

    def _set(self, on):
        self.entry = on

    def window(self, packaged=True):
        self.patch_attr(settings_ui.integrate, "packaged", lambda: packaged)
        window = settings_ui.SettingsWindow(cfg.Config())
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_a_checkout_has_no_box_and_never_writes(self):
        window = self.window(packaged=False)
        self.assertTrue(window.start_at_login.isHidden())
        window._save()
        self.set.assert_not_called()

    def test_saving_something_else_leaves_the_entry_alone(self):
        self.entry = True
        window = self.window()
        self.assertFalse(window.start_at_login.isHidden())
        self.assertTrue(window.start_at_login.isChecked())
        window.start_in_tray.setChecked(True)
        window._save()
        self.set.assert_not_called()

    def test_a_moved_box_is_written_once(self):
        window = self.window()
        window.start_at_login.setChecked(True)
        self.assertTrue(window.apply_button.isEnabled())
        window._save()
        window._save()
        self.set.assert_called_once_with(True)

    def test_a_refusal_is_said_and_the_rest_is_still_saved(self):
        self.set.side_effect = PermissionError("denied")
        window = self.window()
        window.start_at_login.setChecked(True)
        window.start_in_tray.setChecked(True)
        window._save()
        self.assertIn("denied", self.warning.call_args.args[2])
        self.assertFalse(window.start_at_login.isChecked())
        self.assertTrue(cfg.Config()["start_in_tray"])


class LocalModels(DikteTest):
    """The download boxes, without a network and without either program."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(settings_ui.LocalModelBox, "_fetch_models"))
        # A machine Dikte is actually installed on would otherwise answer the
        # "nothing can transcribe" question from its real binary and model.
        self.patch_attr(ggml, "BIN_DIR", self.path("bin"))
        self.patch_attr(ggml, "MODELS_DIR", self.path("models"))
        # And one with ffmpeg on it would run a real device listing while the
        # window is built, whose reader threads then collide with the tests
        # that stand in for threading.Thread.
        self.enterContext(mock.patch.object(audio, "list_sources",
                                            return_value=[]))
        # And one with Codex on it would ask it for its model list.
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_codex_models"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_agy_models"))
        self.enterContext(mock.patch.object(settings_ui.SettingsWindow,
                                            "_load_hosted_models"))
        self.enterContext(mock.patch.object(
            settings_ui.SettingsWindow, "_refresh_processing_devices"
        ))

    def window(self, conf):
        window = settings_ui.SettingsWindow(conf)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_it_opens_where_the_missing_model_is_fixed(self):
        # Nothing can transcribe on a fresh install, which is why this window
        # was opened at all.
        window = self.window(cfg.Config())
        self.assertEqual(window.tabs.currentIndex(), window.api_tab_index)

    def test_it_opens_where_it_was_left_when_everything_works(self):
        conf = self.config(transcribe_provider="openai", openai_api_key="sk-test")
        self.assertEqual(self.window(conf).tabs.currentIndex(), 0)

    def test_a_model_that_is_not_here_yet_survives_a_save(self):
        # The box is filled from what is on this disk, so a model that was
        # deleted from underneath is not in the list. Dropping it on save would
        # quietly empty the setting instead of asking for the download again.
        conf = self.config(local_model="ggml-large-v3-turbo-q5_0.bin")
        with mock.patch.object(QMessageBox, "information"):
            self.window(conf)._save()
        self.assertEqual(conf["local_model"], "ggml-large-v3-turbo-q5_0.bin")

    def state(self, **values):
        base = {"running": True, "pid": 3, "port": 4321, "model": "ggml-small.bin",
                "gpu_wanted": True, "backend": "CUDA", "device": "RTX 4070",
                "layers": "", "available": ["CUDA", "CPU"]}
        base.update(values)
        return base

    def shown(self, **values):
        """The line the window writes under the local model boxes."""
        window = self.window(self.config(transcribe_provider="local"))
        with mock.patch.object(ggml, "state",
                               return_value={"whisper": self.state(**values),
                                             "llama": self.state(running=False)}):
            window._show_local_state()
        return window.local_state.text(), window.local_llm_state.text()

    def test_a_loaded_model_says_which_card_it_is_on(self):
        whisper, llm = self.shown()
        self.assertIn("graphics card", whisper)
        self.assertIn("RTX 4070", whisper)
        # The other box is about the other model, and that one is not loaded.
        self.assertIn("Not loaded", llm)

    def test_a_card_asked_for_and_missing_is_not_left_to_be_guessed_at(self):
        whisper, _ = self.shown(backend="CPU", device="CPU", available=["CPU"])
        self.assertIn("processor", whisper)
        self.assertIn("only the CPU backend was loaded", whisper)

    def test_a_download_is_not_assumed_to_lack_gpu_support(self):
        whisper, _ = self.shown(backend="CPU", device="CPU", available=["CPU"],
                                downloaded=True)
        self.assertIn("only the CPU backend was loaded", whisper)
        self.assertIn("driver errors", whisper)
        self.assertNotIn("installing one", whisper)

    def test_a_system_build_is_not_told_to_install_itself(self):
        whisper, _ = self.shown(backend="CPU", device="CPU", available=["CPU"],
                                downloaded=False)
        self.assertIn("only the CPU backend was loaded", whisper)
        self.assertNotIn("Dikte downloaded", whisper)

    def test_a_build_that_could_have_used_one_says_the_other_thing(self):
        whisper, _ = self.shown(backend="CPU", device="CPU",
                                available=["CUDA", "CPU"])
        self.assertIn("could not be used", whisper)
        self.assertNotIn("no graphics backend", whisper)

    def test_a_processor_nobody_argued_about_is_stated_plainly(self):
        whisper, _ = self.shown(backend="CPU", device="CPU", gpu_wanted=False,
                                available=["CPU"])
        self.assertEqual(whisper, "Loaded on the processor (CPU).")

    def test_a_server_that_said_nothing_is_not_answered_for(self):
        """A whisper built by hand on a Mac prints no backend line at all."""
        whisper, _ = self.shown(backend="", device="", available=[])
        self.assertIn("did not say", whisper)

    def test_the_line_stops_being_written_while_the_window_is_away(self):
        # The events rather than show() and hide(): showing the window for real
        # would send the same event down to the download boxes, which answer it
        # by asking Hugging Face what models there are.
        window = self.window(self.config(transcribe_provider="local"))
        window.showEvent(QShowEvent())
        self.assertTrue(window._local_state_timer.isActive())
        window.hideEvent(QHideEvent())
        self.assertFalse(window._local_state_timer.isActive())

    def test_nothing_is_fetched_for_a_window_nobody_opened(self):
        # DikteTest closes the network, so a request would fail the test. The
        # lists are asked for when the box is shown, not when it is built.
        window = self.window(cfg.Config())
        self.assertTrue(window.local_whisper._pending)

    def test_a_model_bigger_than_two_gigabytes_counts_up_rather_than_down(self):
        # Qt's int is C++'s 32-bit one, and a 2.3 GB model is more than fits in
        # it: the count came out the far side negative, at "-1%".
        box = self.window(cfg.Config()).local_llm
        box._report("model", 1_048_576, 2_489_757_856)
        _app.processEvents()
        self.assertIn("2.3 GB", box.status.text())
        self.assertNotIn("-", box.status.text())

    def test_each_download_reports_into_its_own_label(self):
        """The two can run at once; the tag, not a flag read later, says
        which label the bytes belong to."""
        box = self.window(cfg.Config()).local_llm
        box._report("program", 10, 100)
        box._report("model", 20, 100)
        _app.processEvents()
        self.assertIn("10", box.program_label.text())
        self.assertIn("20", box.status.text())

    def test_a_download_says_something_before_the_first_byte(self):
        # Opening the connection takes ten or twenty seconds, and the byte
        # counts only start after it. The line underneath still read "has not
        # been downloaded yet" beside a button that now said Stop, so a
        # download that had started looked like a click that had not landed.
        box = self.window(cfg.Config()).local_llm
        box.load("", "ggml-org/SmolLM3-3B-GGUF")
        box.repo.blockSignals(True)
        box.repo.setCurrentText("ggml-org/SmolLM3-3B-GGUF")
        box.repo.blockSignals(False)
        box._on_listed([("models", [self._item("SmolLM3-Q4_K_M.gguf")],
                         "ggml-org/SmolLM3-3B-GGUF")], "")
        with mock.patch.object(settings_ui.threading, "Thread"):
            box._download()
        self.assertIn("Starting", box.status.text())
        # And the same again for the stop, which is read between blocks and so
        # not read at all while the connection is still being opened.
        with mock.patch.object(settings_ui.threading, "Thread"):
            box._download()
        self.assertTrue(box._stop)
        self.assertIn("Stopping", box.status.text())

    def test_a_long_model_name_is_not_cut_in_half(self):
        # The list under a combo box takes the box's width and elides what does
        # not fit, in the middle: "ggml-org/Qwen....7B-Base-GGUF".
        box = self.window(cfg.Config()).local_llm
        box.repo.addItem("ggml-org/a-model-with-a-name-that-runs-on-and-on-GGUF")
        box._fit_popup(box.repo)
        view = box.repo.view()
        self.assertEqual(view.textElideMode(), settings_ui.Qt.TextElideMode.ElideNone)
        widest = max(box.repo.fontMetrics().horizontalAdvance(box.repo.itemText(row))
                     for row in range(box.repo.count()))
        self.assertGreaterEqual(view.minimumWidth(), widest)

    @staticmethod
    def _item(name, size=1 << 20):
        return hub.Item(name, f"https://example.invalid/{name}", size, "")

    @staticmethod
    def _rows(box):
        """Every row's text, headings included."""
        return [box.model.itemText(row) for row in range(box.model.count())]

    @staticmethod
    def _repos(box):
        return [box.repo.itemText(row) for row in range(box.repo.count())]

    @staticmethod
    def _roomy():
        """Stand on a machine with room for every suggestion.

        The order the publishers come in follows the memory, so a test that
        reads it has to say which machine it is standing on. A build runner
        with 7 GB in it puts the two Gemma 4 rows last and is right to.
        """
        return mock.patch.object(ggml, "total_memory", return_value=64 << 30)

    @staticmethod
    def _offered(box):
        """The model names in the box, headings and duplicates left out."""
        names = []
        for row in range(box.model.count()):
            name = box.model.itemData(row)
            if name and name not in names:
                names.append(name)
        return names

    def test_a_row_with_nothing_to_fetch_does_not_offer_a_download(self):
        # The model the settings name is not in the list any more, so its row
        # was rebuilt from the name alone and carries no file to fetch. The
        # button stayed lit and the press did nothing at all.
        box = self.window(self.config(local_llm_model="gone.gguf")).local_llm
        box.load("gone.gguf", "ggml-org/SmolLM3-3B-GGUF")
        self.assertEqual(box.selected(), "gone.gguf")
        self.assertFalse(box.download_button.isEnabled())
        self.assertIn("gone.gguf", box.status.text())
        self.assertIn("publisher", box.status.text())

    def test_a_model_without_its_program_does_not_say_it_is_ready(self):
        # The model runs on the program above it, and "Ready" over a missing
        # one is what had people asking why nothing transcribed.
        box = self.window(cfg.Config()).local_whisper
        path = ggml.whisper_model_path("ggml-small.bin")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not really a model")
        box.load("ggml-small.bin")
        self.assertFalse(ggml.program_path(ggml.WHISPER))
        self.assertNotIn("Ready", box.status.text())
        self.assertIn("program", box.status.text())

    def test_a_program_set_in_the_settings_is_not_called_downloaded(self):
        mine = self.path("my-whisper-server")
        mine.write_text("#!/bin/sh\n")
        mine.chmod(0o755)
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        # As on a machine there is a download for; on a Mac there is none.
        self.patch_attr(ggml, "install_command", lambda program: "")
        box = self.window(self.config(local_binary=str(mine))).local_whisper
        self.assertIn("Using custom build:", box.program_label.text())
        self.assertIn(str(mine.resolve()), box.program_label.text())
        # A managed build may still be downloaded without changing this draft.
        self.assertTrue(box.install_button.isVisibleTo(box))

    def test_a_model_over_a_program_set_by_hand_is_ready(self):
        # The program is there, it is just named by the settings rather than
        # downloaded, and the status line looked past it.
        mine = self.path("my-whisper-server")
        mine.write_text("#!/bin/sh\n")
        mine.chmod(0o755)
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        path = ggml.whisper_model_path("ggml-small.bin")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not really a model")
        box = self.window(self.config(local_binary=str(mine))).local_whisper
        box.load("ggml-small.bin")
        self.assertIn("Ready", box.status.text())

    def test_changing_the_publisher_changes_the_model(self):
        # The model chosen under the old publisher is not published by the new
        # one. Carried over, it was added back as "not downloaded" and selected
        # again, and the box looked as though the change had not taken.
        box = self.window(self.config(local_llm_model="gemma-3-4b-it-Q4_K_M.gguf",
                                      local_llm_repo="ggml-org/gemma-3-4b-it-GGUF")).local_llm
        box.load("gemma-3-4b-it-Q4_K_M.gguf", "ggml-org/gemma-3-4b-it-GGUF")
        box.repo.blockSignals(True)
        box.repo.setCurrentText("ggml-org/SmolLM3-3B-GGUF")
        box.repo.blockSignals(False)
        box._on_listed([("models", [self._item("SmolLM3-Q4_K_M.gguf")],
                         "ggml-org/SmolLM3-3B-GGUF")], "")
        self.assertEqual(box.selected(), "SmolLM3-Q4_K_M.gguf")
        self.assertEqual(self._offered(box), ["SmolLM3-Q4_K_M.gguf"])

    def test_a_list_for_a_publisher_that_is_no_longer_chosen_is_dropped(self):
        # Every change starts its own request, and they do not come back in the
        # order they went out.
        box = self.window(cfg.Config()).local_llm
        box.load("", "ggml-org/SmolLM3-3B-GGUF")
        box.repo.blockSignals(True)
        box.repo.setCurrentText("ggml-org/SmolLM3-3B-GGUF")
        box.repo.blockSignals(False)
        box._on_listed([("models", [self._item("SmolLM3-Q4_K_M.gguf")],
                         "ggml-org/SmolLM3-3B-GGUF")], "")
        box._on_listed([("models", [self._item("gemma-3-4b-it-Q4_K_M.gguf")],
                         "ggml-org/gemma-3-4b-it-GGUF")], "")
        self.assertEqual(box.selected(), "SmolLM3-Q4_K_M.gguf")

    def test_the_publisher_box_is_not_asked_on_every_keystroke(self):
        box = self.window(cfg.Config()).local_llm
        with mock.patch.object(box, "_fetch_models") as fetch:
            for text in ("g", "gg", "ggm", "ggml-org/SmolLM3-3B-GGUF"):
                box.repo.setCurrentText(text)
            fetch.assert_not_called()
            box._later.setInterval(0)
            box._later.start()
            _app.processEvents()
            time.sleep(0.05)
            _app.processEvents()
        self.assertEqual(fetch.call_count, 1)

    def test_reloading_settings_keeps_the_fetched_model_choices(self):
        repo = "ggml-org/SmolLM3-3B-GGUF"
        box = self.window(self.config(local_llm_repo=repo)).local_llm
        box._on_listed([("models", [self._item("first.gguf"), self._item("second.gguf")], repo)], "")
        box.load("first.gguf", repo)
        self.assertGreaterEqual(box.model.findData("second.gguf"), 0)
        self.assertEqual(box.selected(), "first.gguf")

    def test_reload_before_repository_debounce_does_not_reuse_previous_catalog(self):
        first_repo = "ggml-org/SmolLM3-3B-GGUF"
        second_repo = "ggml-org/gemma-3-4b-it-GGUF"
        box = self.window(self.config(local_llm_repo=first_repo)).local_llm
        box._on_listed([("models", [self._item("first.gguf"), self._item("second.gguf")], first_repo)], "")
        box.repo.setCurrentText(second_repo)
        box.load("first.gguf", second_repo)
        self.assertLess(box.model.findData("second.gguf"), 0)
        self.assertTrue(box._pending)
        self.assertFalse(box._answered)
    def test_the_models_are_grouped_by_the_model_rather_than_by_size(self):
        # Sorted by size alone, the turbo files land between the two medium
        # ones, half a screen from the model they are a copy of.
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "total_memory", return_value=8 << 30), \
                mock.patch.object(ggml, "accelerator", return_value=""):
            box._on_listed([("models", [
                self._item("ggml-medium-q5_0.bin", 539 << 20),
                self._item("ggml-large-v3-turbo-q5_0.bin", 574 << 20),
                self._item("ggml-medium-q8_0.bin", 823 << 20),
                self._item("ggml-large-v3-turbo.bin", 1624 << 20),
            ], "")], "")
        rows = self._rows(box)
        # The two medium files under one heading, the two turbo ones under
        # theirs, and the model rather than the file deciding the order.
        self.assertEqual(rows[rows.index("medium"):],
                         ["medium",
                          "ggml-medium-q5_0.bin  (539.0 MB, 5-bit)",
                          "ggml-medium-q8_0.bin  (823.0 MB, 8-bit)",
                          "large-v3-turbo",
                          "ggml-large-v3-turbo-q5_0.bin  "
                          "(574.0 MB, 5-bit, recommended)",
                          "ggml-large-v3-turbo.bin  (1.6 GB, 16-bit)"])
        # A heading is not a model, and nothing can be saved from one.
        self.assertIsNone(box.model.itemData(rows.index("medium")))

    def test_the_row_for_this_machine_is_on_top_and_says_so(self):
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "total_memory", return_value=8 << 30), \
                mock.patch.object(ggml, "accelerator", return_value=""):
            box._on_listed([("models", [
                self._item("ggml-tiny.bin", 77 << 20),
                self._item("ggml-large-v3-turbo-q5_0.bin", 574 << 20),
            ], "")], "")
        self.assertEqual(box.selected(), "ggml-large-v3-turbo-q5_0.bin")
        self.assertEqual(box.model.itemData(1), "ggml-large-v3-turbo-q5_0.bin")
        self.assertIn(t("recommended"), box.model.itemText(1))

    def test_a_model_the_memory_cannot_hold_says_so_on_its_row(self):
        box = self.window(cfg.Config()).local_llm
        box.repo.blockSignals(True)
        box.repo.setCurrentText("ggml-org/x-GGUF")
        box.repo.blockSignals(False)
        with mock.patch.object(ggml, "total_memory", return_value=8 << 30):
            box._on_listed([("models", [
                self._item("small-Q4_0.gguf", 1 << 30),
                self._item("huge-Q8_0.gguf", 12 << 30),
            ], "ggml-org/x-GGUF")], "")
        rows = {box.model.itemData(row): box.model.itemText(row)
                for row in range(box.model.count())}
        self.assertNotIn(t("too big for this machine"), rows["small-Q4_0.gguf"])
        self.assertIn(t("too big for this machine"), rows["huge-Q8_0.gguf"])

    def test_a_recommended_row_is_not_listed_twice_after_a_download(self):
        # It has a row of its own on top as well as one in its group, and
        # reading the rows back the way a finished download does was doubling
        # it in the list every time.
        box = self.window(cfg.Config()).local_whisper
        with self._roomy():
            box._on_listed([("models", [
                self._item("ggml-tiny.bin", 77 << 20),
                self._item("ggml-large-v3-turbo-q5_0.bin", 574 << 20),
            ], "")], "")
            before = self._offered(box)
            box._fill_models_from_current()
        self.assertEqual(self._offered(box), before)
        names = [box.model.itemData(row) for row in range(box.model.count())]
        self.assertEqual(len([n for n in names if n]), len(before) + 1)

    def test_a_processor_build_is_not_recommended_the_accurate_model(self):
        # The Vulkan loader is on the machine but what was installed is the
        # processor build, so there is no card in play whatever the loader
        # says, and a 1 GB model on a processor is a wait somebody is sitting
        # through with a sentence half typed.
        binary = self.path("bin/whisper/v1.9.3/whisper-server")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.path("bin/whisper/installed.json").write_text(json.dumps(
            {"tag": "v1.9.3", "binary": str(binary), "backend": "processor"}))
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "total_memory", return_value=32 << 30), \
                mock.patch.object(ggml, "accelerator", return_value="Vulkan"):
            self.assertEqual(box._suggested(), ggml.SUGGESTED_WHISPER)

    def test_a_build_without_a_graphics_backend_is_not_recommended_it_either(self):
        # Upstream's Windows BLAS build is not a fallback, so nothing records
        # it as the processor build, but its directory has no graphics backend.
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "total_memory", return_value=32 << 30), \
                mock.patch.object(ggml, "accelerator", return_value="Vulkan"), \
                mock.patch.object(ggml, "vulkan_missing", return_value=False), \
                mock.patch.object(ggml, "processor_only", return_value=True):
            self.assertEqual(box._suggested(), ggml.SUGGESTED_WHISPER)
        with mock.patch.object(ggml, "total_memory", return_value=32 << 30), \
                mock.patch.object(ggml, "accelerator", return_value="Vulkan"), \
                mock.patch.object(ggml, "vulkan_missing", return_value=False), \
                mock.patch.object(ggml, "processor_only", return_value=False):
            self.assertEqual(box._suggested(), ggml.ACCURATE_WHISPER)

    def test_a_publisher_with_nothing_to_offer_says_why(self):
        # Half of what ggml-org publishes is split across files or past the
        # size cap, and an empty box read as though the click had not landed.
        box = self.window(cfg.Config()).local_llm
        box.repo.blockSignals(True)
        box.repo.setCurrentText("ggml-org/gpt-oss-120b-GGUF")
        box.repo.blockSignals(False)
        box._on_listed([("models", [], "ggml-org/gpt-oss-120b-GGUF")], "")
        self.assertIn("ggml-org/gpt-oss-120b-GGUF", box.status.text())
        self.assertIn("publisher", box.status.text())

    def test_an_empty_box_nobody_has_asked_yet_is_not_a_publisher_fault(self):
        box = self.window(cfg.Config()).local_llm
        box.load("", "ggml-org/SmolLM3-3B-GGUF")
        self.assertNotIn("publisher", box.status.text())

    def test_only_the_suggested_publishers_are_offered_to_start_with(self):
        # Forty repository ids is not a choice anybody can make.
        box = self.window(cfg.Config()).local_llm
        with self._roomy():
            box._on_listed([("repos", [ggml.SUGGESTED_LLM[0],
                                       "ggml-org/something-else-GGUF"], "")], "")
            self.assertEqual(self._repos(box), list(ggml.SUGGESTED_LLM))

    def test_a_suggestion_missing_from_the_listing_is_still_offered(self):
        # The listing is the forty repositories touched most recently, and a
        # publisher that has not been updated in a season falls off it while
        # still being the one to point at.
        box = self.window(cfg.Config()).local_llm
        box._on_listed([("repos", ["ggml-org/something-else-GGUF"], "")], "")
        self.assertIn(ggml.SUGGESTED_LLM[0], self._repos(box))

    def test_the_switch_brings_the_rest_and_keeps_them_apart(self):
        box = self.window(cfg.Config()).local_llm
        with self._roomy():
            box._on_listed([("repos", [ggml.SUGGESTED_LLM[0],
                                       "ggml-org/something-else-GGUF"], "")], "")
            box.every_repo.setChecked(True)
            rows = self._repos(box)
        self.assertEqual(rows[:len(ggml.SUGGESTED_LLM)],
                         list(ggml.SUGGESTED_LLM))
        # A separator rather than a heading: the box is typed into as well as
        # chosen from, and a heading would land in the field as a repository.
        self.assertEqual(rows[len(ggml.SUGGESTED_LLM)], "")
        self.assertEqual(rows[-1], "ggml-org/something-else-GGUF")

    def test_a_publisher_typed_in_is_not_dropped_by_the_next_fetch(self):
        box = self.window(cfg.Config()).local_llm
        box.repo.blockSignals(True)
        box.repo.setCurrentText("ggml-org/something-else-GGUF")
        box.repo.blockSignals(False)
        box._on_listed([("repos", [ggml.SUGGESTED_LLM[0],
                                   "ggml-org/something-else-GGUF"], "")], "")
        self.assertFalse(box.every_repo.isChecked())
        self.assertIn("ggml-org/something-else-GGUF", self._repos(box))
        self.assertEqual(box.repository(), "ggml-org/something-else-GGUF")

    def test_the_chosen_publisher_is_said_in_words(self):
        # A repository id names the publisher, the parameter count and the
        # shape of the weights, and none of that says whether to click it.
        box = self.window(cfg.Config()).local_llm
        box.repo.setCurrentText(ggml.SUGGESTED_LLM[0])
        self.assertTrue(box.repo_note.text())
        box.repo.setCurrentText("ggml-org/nobody-wrote-a-note-GGUF")
        self.assertEqual(box.repo_note.text(), "")

    def test_program_status_describes_the_custom_executable_not_the_download(self):
        custom = self.path("custom-server")
        custom.write_text("")
        custom.chmod(0o755)
        conf = self.config(local_binary=str(custom), local_llm_binary=str(custom))
        with mock.patch.object(ggml, "installed_program", return_value="/managed/server"), \
                mock.patch.object(ggml.shutil, "which", return_value=None), \
                mock.patch.object(ggml, "installed_version", return_value="v-new"):
            window = self.window(conf)
            for box in (window.local_whisper, window.local_llm):
                self.assertIn(str(custom.resolve()), box.program_label.text())
                self.assertNotIn("Downloaded:", box.program_label.text())
                box._on_installed("/managed/server", "")
                self.assertIn(str(custom.resolve()), box.program_label.text())
            with mock.patch.object(QMessageBox, "information"):
                window._save()
        self.assertEqual(conf["local_binary"], str(custom))
        self.assertEqual(conf["local_llm_binary"], str(custom))

    def test_automatic_program_selection_is_a_draft_until_save(self):
        conf = self.config(local_binary="/custom/a", local_llm_binary="/custom/llm")
        with mock.patch.object(ggml.shutil, "which", return_value="/system/server"), \
                mock.patch.object(ggml, "installed_program", return_value="/managed/b"):
            window = self.window(conf)
            for box in (window.local_whisper, window.local_llm):
                buttons = [b for b in box.findChildren(settings_ui.QPushButton)
                           if b.text() == "Use automatic selection"]
                self.assertEqual(len(buttons), 1)
                self.assertFalse(buttons[0].isHidden())
                buttons[0].click()
                self.assertIn("/system/server", box.program_label.text())
                self.assertNotIn("Downloaded:", box.program_label.text())
                self.assertTrue(buttons[0].isHidden())
            self.assertEqual(conf["local_binary"], "/custom/a")
            self.assertEqual(conf["local_llm_binary"], "/custom/llm")
            with mock.patch.object(QMessageBox, "information"):
                window._save()
        self.assertEqual(self.read_config_file()["local_binary"], "")
        self.assertEqual(self.read_config_file()["local_llm_binary"], "")

    def test_failed_redownload_keeps_effective_status_and_refreshes_devices(self):
        custom = self.path("custom-server")
        custom.write_text("")
        custom.chmod(0o755)
        window = self.window(self.config(local_binary=str(custom)))
        refreshed = mock.Mock()
        window.local_whisper.program_changed.connect(refreshed)
        box = window.local_whisper
        box.install_button.setEnabled(False)
        box._on_installed("", "Network failed")
        self.assertIn("Network failed", box.program_label.text())
        self.assertIn(str(custom.resolve()), box.program_label.text())
        self.assertTrue(box.install_button.isEnabled())
        self.assertFalse(box.automatic_button.isHidden())
        refreshed.assert_called_once_with()

    def test_unverified_graphics_selection_explains_why_inventory_is_not_a_choice(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice("Detected GPU", 12 << 30, False, identifier, None)
        window = self.window(self.config(local_device=identifier))
        original_environment = dict(os.environ)
        base_environment = dict(os.environ)
        base_environment.pop("GGML_VK_VISIBLE_DEVICES", None)
        for managed, environment, reason in (
                (False, {}, "custom or unmanaged program"),
                (True, {"GGML_VK_VISIBLE_DEVICES": "0"}, "GGML_VK_VISIBLE_DEVICES"),
                (True, {}, "mapping could not be verified")):
            with self.subTest(reason=reason), \
                    mock.patch.object(ggml, "managed_vulkan_in_use", return_value=managed), \
                    mock.patch.object(ggml, "accelerator", return_value="Vulkan"), \
                    mock.patch.dict(
                        os.environ, base_environment | environment, clear=True
                    ):
                window._set_processing_devices((device,), ())
                text = window.local_whisper.machine_label.text()
                self.assertIn("Detected GPU", text)
                self.assertIn(reason, text)
                self.assertIn("Automatic may still use a graphics card", text)
                self.assertEqual(window.local_device.currentData(), identifier)
                self.assertIn("unavailable", window.local_device.currentText())
        self.assertEqual(dict(os.environ), original_environment)
        window._set_processing_devices((), ())
        self.assertNotIn("Detected GPU", window.local_whisper.machine_label.text())
        self.assertIn("Graphics card unavailable", window.local_whisper.machine_label.text())

    def test_a_build_without_a_graphics_backend_disables_the_device_choice(self):
        """Upstream's Windows BLAS archive and the Linux processor build carry
        no graphics backend, so a device box there would do nothing."""
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice("Detected GPU", 12 << 30, False, identifier, 0)
        window = self.window(self.config(local_device="auto"))
        with mock.patch.object(ggml, "processor_only", return_value=True):
            window._set_processing_devices((device,), ())
        text = window.local_whisper.machine_label.text()
        self.assertFalse(window.local_device.isEnabled())
        self.assertIn("no graphics card support", text)
        self.assertNotIn("Automatic may still use a graphics card", text)
        # The choice is kept for a later download that can use it.
        self.assertEqual(window.local_device.currentData(), "auto")
        with mock.patch.object(ggml, "processor_only", return_value=False):
            window._set_processing_devices((device,), (device,))
        self.assertTrue(window.local_device.isEnabled())
        self.assertNotIn("no graphics card support",
                         window.local_whisper.machine_label.text())
        self.assertGreaterEqual(window.local_device.findData(identifier), 0)

    def test_a_vulkan_fallback_says_it_runs_on_the_processor_once(self):
        """The Program line already names the fallback, so the device box
        is disabled without repeating it under This machine."""
        window = self.window(self.config(local_device="auto"))
        with mock.patch.object(ggml, "processor_only", return_value=True), \
                mock.patch.object(ggml, "vulkan_missing", return_value=True):
            window._set_processing_devices((), ())
        self.assertFalse(window.local_device.isEnabled())
        self.assertNotIn("no graphics card support",
                         window.local_whisper.machine_label.text())

    def test_disabled_inputs_look_disabled_in_every_theme(self):
        for name, colors in theme.PALETTES.items():
            style = theme.stylesheet(name)
            rule = style.split("QComboBox:disabled", 1)[1].split("}", 1)[0]
            with self.subTest(theme=name):
                self.assertIn(colors["disabled_bg"], rule)
                self.assertIn(colors["disabled_text"], rule)
                for widget in ("QLineEdit:disabled", "QSpinBox:disabled"):
                    self.assertIn(widget, style)

    def test_a_saved_card_on_a_processor_build_can_still_be_changed(self):
        """A card chosen on the Vulkan build fails to start on a processor
        fallback, so the box must not lock that choice in."""
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        window = self.window(self.config(local_device=identifier))
        with mock.patch.object(ggml, "processor_only", return_value=True):
            window._set_processing_devices((), ())
            self.assertTrue(window.local_device.isEnabled())
            window.local_device.setCurrentIndex(window.local_device.findData("cpu"))
            self.assertFalse(window.local_device.isEnabled())

    def test_processing_device_tooltip_names_metal(self):
        window = self.window(cfg.Config())
        tooltip = window.local_device.toolTip()
        self.assertIn("Metal", tooltip)
        self.assertIn("CUDA", tooltip)
        self.assertIn("Vulkan", tooltip)

    def test_an_unknown_macos_graphics_interface_does_not_claim_cpu_or_metal(self):
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(ggml, "accelerator", return_value=""), \
                mock.patch.object(ggml, "total_memory", return_value=0):
            box = self.window(cfg.Config()).local_whisper
            box._show_machine()
        text = box.machine_label.text()
        self.assertIn("reported after whisper.cpp starts", text)
        self.assertNotIn("processor", text.lower())
        self.assertNotIn("Metal", text)

    def test_a_homebrew_program_shows_its_formula_version(self):
        path = "/opt/homebrew/opt/whisper.cpp/bin/whisper-server"
        with mock.patch.object(ggml, "program_path", return_value=path), \
                mock.patch.object(ggml, "system_program", return_value=True), \
                mock.patch.object(ggml, "homebrew_version", return_value="1.9.4"):
            box = self.window(cfg.Config()).local_whisper
        self.assertIn("whisper.cpp 1.9.4", box.program_label.text())
        self.assertIn(path, box.program_label.text())

    def test_explicit_managed_copy_is_labeled_downloaded_even_with_a_system_copy(self):
        binary = self.path("managed-server")
        binary.write_text("")
        binary.chmod(0o755)
        with mock.patch.object(ggml, "installed_program", return_value=str(binary)), \
                mock.patch.object(ggml, "system_program", return_value=True), \
                mock.patch.object(ggml, "installed_version", return_value="v-new"):
            box = self.window(self.config(local_binary=str(binary))).local_whisper
            self.assertIn("Downloaded: whisper.cpp, version v-new", box.program_label.text())

    def test_redownload_then_automatic_reprobes_the_draft_and_rejects_old_results(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice("Detected GPU", 12 << 30, False, identifier, 0)
        custom = self.path("custom-a")
        binary = self.path("bin/whisper/b/whisper-server")
        replacement = self.path("bin/whisper/c/whisper-server")
        for path in (custom, binary, replacement):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
            path.chmod(0o755)
        record = self.path("bin/whisper/installed.json")
        record.write_text(json.dumps({"binary": str(binary), "tag": "b", "backend": "vulkan"}))
        workers = []

        class DeferredThread:
            def __init__(self, target, daemon=False):
                workers.append(target)

            def start(self):
                pass

        conf = self.config(local_binary=str(custom), local_device=identifier)
        with mock.patch.object(settings_ui.SettingsWindow, "_refresh_processing_devices",
                               REAL_REFRESH_PROCESSING_DEVICES), \
                mock.patch.object(settings_ui.threading, "Thread", DeferredThread), \
                mock.patch.object(ggml.shutil, "which", return_value=None), \
                mock.patch.object(hardware, "graphics_devices", return_value=(device,)), \
                mock.patch.object(ggml, "managed_vulkan_devices", side_effect=lambda selected, devices:
                                  devices if ggml.managed_vulkan_in_use(selected) else ()) as probe:
            window = self.window(conf)
            box = window.local_whisper
            workers.pop()()
            self.assertIn("custom or unmanaged program", box.machine_label.text())
            record.write_text(json.dumps({"binary": str(replacement), "tag": "c", "backend": "vulkan"}))
            box._on_installed(str(replacement), "")
            old_worker = workers.pop()
            self.assertIn(str(custom.resolve()), box.program_label.text())
            self.assertEqual(conf["local_binary"], str(custom))
            box.automatic_button.click()
            self.assertIn("version c", box.program_label.text())
            workers.pop()()
            self.assertEqual(probe.call_args.args[0], str(replacement))
            self.assertEqual(window.local_device.currentData(), identifier)
            self.assertNotIn("unavailable", window.local_device.currentText())
            old_worker()
            self.assertEqual(probe.call_args.args[0], str(custom.resolve()))
            self.assertNotIn("unavailable", window.local_device.currentText())
            box._on_installed("", "Retry failed")
            workers.pop()()
            self.assertIn("version c", box.program_label.text())
            self.assertIn("Retry failed", box.program_label.text())
            self.assertNotIn("unavailable", window.local_device.currentText())
            self.assertEqual(conf["local_binary"], str(custom))
            with mock.patch.object(QMessageBox, "information"):
                window._save()
        self.assertEqual(self.read_config_file()["local_binary"], "")
        self.assertEqual(self.read_config_file()["local_device"], identifier)

    def test_missing_custom_program_does_not_claim_the_managed_copy_is_usable(self):
        with mock.patch.object(ggml, "installed_program", return_value="/managed/server"), \
                mock.patch.object(ggml.shutil, "which", return_value=None):
            box = self.window(self.config(local_binary="/missing/custom")).local_whisper
            self.assertIn("/missing/custom", box.program_label.text())
            self.assertIn("unavailable", box.program_label.text())
            self.assertNotIn("Downloaded:", box.program_label.text())
            self.assertEqual(box.install_button.text(), "Download again")
            self.assertFalse(box.automatic_button.isHidden())

    def test_changing_the_draft_invalidates_previous_device_verification_immediately(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice("Detected GPU", 12 << 30, False, identifier, 0)
        with mock.patch.object(settings_ui.SettingsWindow, "_refresh_processing_devices",
                               REAL_REFRESH_PROCESSING_DEVICES), \
                mock.patch.object(settings_ui.threading, "Thread"):
            window = self.window(self.config(local_binary="/custom/a", local_device=identifier))
            window._set_processing_devices((device,), (device,))
            self.assertNotIn("unavailable", window.local_device.currentText())
            window.local_whisper.automatic_button.click()
            self.assertEqual(window.local_device.currentData(), identifier)
            self.assertIn("unavailable", window.local_device.currentText())

    def test_discarding_a_program_draft_rejects_its_device_probe(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "Detected GPU", 12 << 30, False, identifier, 0
        )
        workers = []

        class DeferredThread:
            def __init__(self, target, daemon=False):
                workers.append(target)

            def start(self):
                pass

        conf = self.config(local_binary="/custom/a", local_device=identifier)
        with mock.patch.object(
                settings_ui.SettingsWindow, "_refresh_processing_devices",
                REAL_REFRESH_PROCESSING_DEVICES
        ), mock.patch.object(
                settings_ui.threading, "Thread", DeferredThread
        ), mock.patch.object(
                hardware, "graphics_devices", return_value=(device,)
        ), mock.patch.object(
                ggml, "program_path",
                side_effect=lambda program, custom="": custom or "/managed/b"
        ), mock.patch.object(
                ggml, "managed_vulkan_devices",
                side_effect=lambda binary, devices: (
                    devices if binary == "/managed/b" else ()
                )
        ):
            window = self.window(conf)
            workers.pop(0)()
            self.assertIn("unavailable", window.local_device.currentText())
            window.local_whisper.automatic_button.click()
            window._discard_changes()
            self.assertEqual(window.local_whisper.custom_binary, "/custom/a")
            workers.pop(0)()  # Automatic's now-stale managed probe.
            self.assertIn("unavailable", window.local_device.currentText())
            workers.pop(0)()  # The restored custom program's probe.
            self.assertIn("unavailable", window.local_device.currentText())

    def test_clean_cli_reload_reprobes_the_new_program(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "Detected GPU", 12 << 30, False, identifier, 0
        )
        workers = []

        class DeferredThread:
            def __init__(self, target, daemon=False):
                workers.append(target)

            def start(self):
                pass

        conf = self.config(local_binary="/custom/a", local_device=identifier)
        with mock.patch.object(
                settings_ui.SettingsWindow, "_refresh_processing_devices",
                REAL_REFRESH_PROCESSING_DEVICES
        ), mock.patch.object(
                settings_ui.threading, "Thread", DeferredThread
        ), mock.patch.object(
                hardware, "graphics_devices", return_value=(device,)
        ), mock.patch.object(
                ggml, "program_path",
                side_effect=lambda program, custom="": custom or "/managed/b"
        ), mock.patch.object(
                ggml, "managed_vulkan_devices",
                side_effect=lambda binary, devices: (
                    devices if binary == "/managed/b" else ()
                )
        ):
            window = self.window(conf)
            # Model-list setup can finish after the constructor snapshot; this
            # test starts from the settled, clean form that receives CLI reloads.
            window._saved_form = window._form_values()
            conf["local_binary"] = ""
            window.refresh_configuration()
            self.assertEqual(window.local_whisper.custom_binary, "")
            self.assertEqual(len(workers), 2)
            workers.pop(0)()  # The pre-reload custom probe is stale.
            self.assertIn("unavailable", window.local_device.currentText())
            workers.pop(0)()
            self.assertNotIn("unavailable", window.local_device.currentText())
            self.assertEqual(window.dirty_label.text(), "")

    def test_saving_a_device_edit_keeps_its_legacy_pair_during_cli_reload(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "Detected GPU", 12 << 30, False, identifier, 0
        )
        conf = self.config(local_device="auto", local_gpu=True)
        window = self.window(conf)
        window._set_processing_devices((device,), (device,))
        window.local_device.setCurrentIndex(
            window.local_device.findData(identifier)
        )
        # A CLI update landed while this form retained an intentional edit.
        conf["local_device"] = "cpu"
        conf["local_gpu"] = False
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        saved = self.read_config_file()
        self.assertEqual(
            (saved["local_device"], saved["local_gpu"]),
            (identifier, True),
        )

    def test_downloaded_program_label_names_the_engine(self):
        window = self.window(cfg.Config())
        for box, name in ((window.local_whisper, "whisper.cpp"),
                          (window.local_llm, "llama.cpp")):
            for cpu_fallback in (False, True):
                with self.subTest(engine=name, cpu_fallback=cpu_fallback), \
                        mock.patch.object(ggml, "program_path", return_value="/managed/server"), \
                        mock.patch.object(ggml, "installed_program", return_value="/managed/server"), \
                        mock.patch.object(ggml, "system_program", return_value=False), \
                        mock.patch.object(ggml, "vulkan_missing", return_value=cpu_fallback), \
                        mock.patch.object(ggml, "installed_version", return_value="v1.9.3"):
                    box._show_program()
                    expected = f"Downloaded: {name}, version v1.9.3."
                    if cpu_fallback:
                        expected += " There was no Vulkan build, so this one runs on the processor."
                    self.assertEqual(box.program_label.text(), expected)

    def test_the_box_says_what_this_machine_will_run_on(self):
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "accelerator", return_value="Vulkan"), \
                mock.patch.object(ggml, "total_memory", return_value=32 << 30):
            box._show_machine()
        self.assertIn("Vulkan", box.machine_label.text())
        self.assertIn("32.0 GB", box.machine_label.text())

    def test_the_machine_summary_separates_selection_from_availability(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "AMD Radeon RX 6750 XT", 12 << 30, False, identifier, 0,
        )
        expected = {
            "cpu": ("Selected: Processor (CPU)",
                    "Graphics: AMD Radeon RX 6750 XT (12.0 GB dedicated)",
                    "Memory: 32.0 GB system"),
            "auto": ("Selected: Automatic",
                     "Graphics: AMD Radeon RX 6750 XT (12.0 GB dedicated)",
                     "Memory: 32.0 GB system"),
            identifier: ("Selected: AMD Radeon RX 6750 XT",
                         "Memory: 12.0 GB dedicated graphics; 32.0 GB system"),
        }
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "total_memory", return_value=32 << 30):
            for selection, phrases in expected.items():
                with self.subTest(selection=selection):
                    box._show_machine(selection, (device,))
                    text = box.machine_label.text()
                    for phrase in phrases:
                        self.assertIn(phrase, text)

    def test_machine_summary_puts_each_hardware_fact_on_its_own_line(self):
        device = hardware.GraphicsDevice("AMD Radeon RX 6750 XT", 12 << 30, False)
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(ggml, "total_memory", return_value=32 << 30):
            box._show_machine("auto", (device,))
        lines = box.machine_label.text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("Selected: Automatic"))
        self.assertTrue(lines[1].startswith("Graphics: AMD Radeon RX 6750 XT"))
        self.assertTrue(lines[2].startswith("Memory: 32.0 GB system"))

    def test_automatic_cpu_threads_are_in_collapsed_advanced_options(self):
        conf = self.config()
        window = self.window(conf)
        self.assertEqual(window.local_threads.value(), 0)
        self.assertFalse(window.local_threads.isVisibleTo(window.local_options))
        self.assertTrue(window.local_device.isVisibleTo(window.local_options))
        self.assertTrue(window.local_preload.isVisibleTo(window.local_options))
        window.local_advanced_toggle.click()
        self.assertTrue(window.local_threads.isVisibleTo(window.local_options))
        self.assertEqual(conf["local_threads"], 0)
        window.local_advanced_toggle.click()
        self.assertFalse(window.local_threads.isVisibleTo(window.local_options))
        self.assertEqual(window.local_threads.value(), 0)
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        self.assertEqual(self.read_config_file()["local_threads"], 0)

    def test_advanced_threads_share_the_processing_device_field_column(self):
        window = self.window(self.config())
        window.tabs.setCurrentIndex(window.api_tab_index)
        window.local_advanced_toggle.setChecked(True)
        window.show()
        QApplication.processEvents()
        device_x = window.local_device.mapTo(window.local_options, QPoint()).x()
        threads_x = window.local_threads.mapTo(window.local_options, QPoint()).x()
        self.assertEqual(threads_x, device_x)
        self.assertGreaterEqual(
            window.local_advanced_toggle.width(), window.local_device.width()
        )

    def test_saved_manual_threads_are_revealed_without_changing_them(self):
        conf = self.config(local_threads=2)
        with mock.patch.object(hardware, "cpu_threads", return_value=8):
            window = self.window(conf)
        self.assertTrue(window.local_threads.isVisibleTo(window.local_options))
        self.assertTrue(window.local_advanced_toggle.isChecked())
        self.assertEqual(window.local_threads.value(), 2)
        window.local_advanced_toggle.click()
        self.assertEqual(conf["local_threads"], 2)
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        self.assertEqual(self.read_config_file()["local_threads"], 2)

    def test_thread_limit_uses_the_cpus_available_to_the_process(self):
        with mock.patch.object(os, "sched_getaffinity", return_value=set(range(6)),
                               create=True), \
                mock.patch.object(os, "cpu_count", return_value=32):
            window = self.window(self.config(local_threads=0))
        self.assertEqual(window.local_threads.maximum(), 6)
        self.assertEqual(window.local_threads.minimum(), 0)
        self.assertEqual(window.local_threads.text(), "Automatic")
        window.local_threads.setValue(30)
        self.assertEqual(window.local_threads.value(), 6)

    def test_thread_limit_adapts_to_small_and_large_machines(self):
        for count in (2, 8, 16, 96):
            with self.subTest(logical_cpus=count), \
                    mock.patch.object(os, "sched_getaffinity",
                                      return_value=set(range(count)), create=True):
                window = self.window(self.config(local_threads=0))
                self.assertEqual(window.local_threads.maximum(), count)
                self.assertEqual(window.local_threads.text(), "Automatic")

    def test_an_untouched_oversized_thread_preference_is_not_destroyed(self):
        conf = self.config(local_threads=30)
        with mock.patch.object(hardware, "cpu_threads", return_value=8):
            window = self.window(conf)
        self.assertEqual(window.local_threads.value(), 8)
        self.assertEqual(conf["local_threads"], 30)
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        self.assertEqual(conf["local_threads"], 30)
        self.assertEqual(self.read_config_file()["local_threads"], 30)

    def test_a_value_larger_than_qt_can_hold_opens_at_the_runtime_cap(self):
        stored = 2 ** 40
        conf = self.config(local_threads=stored)
        with mock.patch.object(hardware, "cpu_threads", return_value=8):
            window = self.window(conf)
        self.assertEqual(window.local_threads.value(), 8)
        self.assertEqual(conf["local_threads"], stored)
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        self.assertEqual(self.read_config_file()["local_threads"], stored)

    def test_editing_a_bounded_thread_preference_saves_the_new_value(self):
        conf = self.config(local_threads=30)
        with mock.patch.object(hardware, "cpu_threads", return_value=8):
            window = self.window(conf)
        window.local_threads.setValue(7)
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        self.assertEqual(conf["local_threads"], 7)
        self.assertEqual(self.read_config_file()["local_threads"], 7)

    def test_the_processing_device_loads_cpu_without_a_checkbox(self):
        window = self.window(self.config(local_device="cpu", local_gpu=False))
        self.assertIsInstance(window.local_device, settings_ui.QComboBox)
        self.assertEqual(window.local_device.currentData(), "cpu")

    def test_processing_device_discovery_does_not_run_on_the_ui_thread(self):
        workers = []

        class DeferredThread:
            def __init__(self, target, daemon=False):
                workers.append((target, daemon))

            def start(self):
                pass

        with mock.patch.object(
                settings_ui.SettingsWindow, "_refresh_processing_devices",
                REAL_REFRESH_PROCESSING_DEVICES
        ), mock.patch.object(
                settings_ui.threading, "Thread", DeferredThread
        ), mock.patch.object(hardware, "graphics_devices") as inventory, \
                mock.patch.object(ggml, "managed_vulkan_devices") as backend:
            window = self.window(cfg.Config())
        inventory.assert_not_called()
        backend.assert_not_called()
        self.assertTrue(workers)
        self.assertTrue(workers[0][1])
        self.assertEqual(
            [window.local_device.itemData(row)
             for row in range(window.local_device.count())],
            ["auto", "cpu"],
        )

    def test_installing_the_managed_program_refreshes_device_choices(self):
        refresh = mock.Mock()
        with mock.patch.object(
                settings_ui.SettingsWindow, "_refresh_processing_devices", refresh
        ):
            window = self.window(cfg.Config())
            refresh.reset_mock()
            window.local_whisper.changed.emit()
            refresh.assert_not_called()
            window.local_whisper._on_installed("", "")
        refresh.assert_called_once_with()

    def test_an_old_device_probe_cannot_overwrite_a_newer_result(self):
        old = hardware.GraphicsDevice(
            "Old GPU", 4 << 30, False, "vulkan:old", 0
        )
        new = hardware.GraphicsDevice(
            "New GPU", 12 << 30, False, "vulkan:new", 0
        )
        workers = []

        class DeferredThread:
            def __init__(self, target, daemon=False):
                workers.append(target)

            def start(self):
                pass

        with mock.patch.object(
                settings_ui.SettingsWindow, "_refresh_processing_devices",
                REAL_REFRESH_PROCESSING_DEVICES
        ), mock.patch.object(
                settings_ui.threading, "Thread", DeferredThread
        ), mock.patch.object(
                hardware, "graphics_devices", side_effect=((new,), (old,))
        ), mock.patch.object(
                ggml, "managed_vulkan_devices", side_effect=((new,), (old,))
        ):
            window = self.window(cfg.Config())
            workers.clear()
            window._refresh_processing_devices()
            window._refresh_processing_devices()
            self.assertEqual(len(workers), 2)
            workers[1]()
            workers[0]()
        labels = [
            window.local_device.itemText(row)
            for row in range(window.local_device.count())
        ]
        self.assertTrue(any("New GPU" in label for label in labels))
        self.assertFalse(any("Old GPU" in label for label in labels))

    def test_saving_the_processing_device_keeps_the_legacy_gpu_setting_compatible(self):
        conf = self.config(local_device="auto", local_gpu=True)
        window = self.window(conf)
        window.local_device.setCurrentIndex(
            window.local_device.findData("cpu")
        )
        with mock.patch.object(QMessageBox, "information"):
            window._save()
        self.assertEqual(conf["local_device"], "cpu")
        self.assertFalse(conf["local_gpu"])

    def test_changing_the_processing_device_updates_the_summary_immediately(self):
        window = self.window(self.config(local_device="cpu", local_gpu=False))
        self.assertIn("Selected: Processor (CPU)",
                      window.local_whisper.machine_label.text())
        window.local_device.setCurrentIndex(0)
        self.assertIn("Selected: Automatic",
                      window.local_whisper.machine_label.text())

    def test_a_saved_card_that_is_gone_stays_selected_as_unavailable(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        window = self.window(self.config(local_device=identifier, local_gpu=True))
        self.assertEqual(window.local_device.currentData(), identifier)
        self.assertIn("unavailable", window.local_device.currentText())
        self.assertIn("Graphics card unavailable",
                      window.local_whisper.machine_label.text())

    def test_background_device_result_replaces_the_unavailable_placeholder(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "AMD Radeon RX 6750 XT", 12 << 30, False, identifier, 0
        )
        with mock.patch.object(settings_ui.threading, "Thread"):
            window = self.window(self.config(
                local_device=identifier, local_gpu=True
            ))
        window._set_processing_devices((device,), (device,))
        self.assertEqual(window.local_device.currentData(), identifier)
        self.assertNotIn("unavailable", window.local_device.currentText())
        self.assertEqual(window.local_device.currentText(), "AMD Radeon RX 6750 XT")
        self.assertIn("12.0 GB dedicated graphics",
                      window.local_whisper.machine_label.text())

    def test_an_unmapped_raw_card_is_not_reported_as_selected(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "Present but unmappable GPU", 12 << 30, False, identifier, None
        )
        with mock.patch.object(settings_ui.threading, "Thread"):
            window = self.window(self.config(
                local_device=identifier, local_gpu=True
            ))
        window._set_processing_devices((device,), ())
        self.assertIn("unavailable", window.local_device.currentText())
        self.assertIn("Selected: Graphics card unavailable",
                      window.local_whisper.machine_label.text())
        self.assertNotIn("Selected: Present but unmappable GPU",
                         window.local_whisper.machine_label.text())

    def test_the_automatic_device_is_described_as_what_it_does(self):
        window = self.window(self.config())
        self.assertEqual(window.local_device.itemText(0), "Automatic")
        window._set_processing_devices((), ())
        self.assertEqual(window.local_device.itemText(0), "Automatic")
        self.assertIn("prefers a dedicated graphics card",
                      window.local_device.toolTip())

    def test_a_managed_vulkan_card_is_an_explicit_processing_choice(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "AMD Radeon RX 6750 XT", 12 << 30, False, identifier, 0,
        )
        binary = self.path("bin/whisper/v1.9.3/whisper-server")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.path("bin/whisper/installed.json").write_text(json.dumps({
            "tag": "v1.9.3", "binary": str(binary), "backend": "vulkan",
        }))
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        workers = []

        class DeferredThread:
            def __init__(self, target, daemon=False):
                workers.append(target)

            def start(self):
                pass

        with mock.patch.object(
                settings_ui.SettingsWindow, "_refresh_processing_devices",
                REAL_REFRESH_PROCESSING_DEVICES
        ), mock.patch.object(
                settings_ui.threading, "Thread", DeferredThread
        ), mock.patch.object(
                hardware, "graphics_devices", return_value=(device,)
        ), mock.patch.object(
                ggml, "managed_vulkan_devices", return_value=(device,)
        ) as backend_probe:
            window = self.window(self.config(local_device=identifier,
                                             local_gpu=True))
            backend_probe.assert_not_called()
            self.assertTrue(workers)
            workers[-1]()
        backend_probe.assert_called_once_with(str(binary), (device,))
        self.assertEqual(window.local_device.currentData(), identifier)
        self.assertEqual(window.local_device.currentText(), "AMD Radeon RX 6750 XT")
        self.assertNotIn("12.0 GB", window.local_device.currentText())
        self.assertIn("12.0 GB dedicated graphics",
                      window.local_whisper.machine_label.text())

    def test_an_integrated_gpu_is_labelled_as_shared_memory(self):
        device = hardware.GraphicsDevice(
            "Intel UHD Graphics", 8 << 30, True, "vulkan:intel", 0,
        )
        self.assertIn("Intel UHD Graphics (8.0 GB shared)",
                      settings_ui._graphics_device_label(device))

    def test_a_machine_with_no_card_is_told_it_is_on_the_processor(self):
        box = self.window(cfg.Config()).local_whisper
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(ggml, "accelerator", return_value=""), \
                mock.patch.object(ggml, "total_memory", return_value=8 << 30):
            box._show_machine()
        self.assertIn("processor", box.machine_label.text().lower())

    def test_a_processor_build_where_the_vulkan_one_belongs_says_so(self):
        # The Vulkan whisper-server is published by hand, and until it is
        # there the download lands upstream's processor build. Said nowhere,
        # an idle graphics card looks exactly like one that is being used.
        binary = self.path("bin/whisper/v1.9.3/whisper-server")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.path("bin/whisper/installed.json").write_text(json.dumps(
            {"tag": "v1.9.3", "binary": str(binary), "backend": "processor"}))
        # A whisper-server on this machine's PATH would win over the download.
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        label = self.window(cfg.Config()).local_whisper.program_label.text()
        self.assertIn("v1.9.3", label)
        self.assertIn("Vulkan", label)

    def test_an_ordinary_install_is_reported_without_a_word_about_vulkan(self):
        binary = self.path("bin/whisper/v1.9.3/whisper-server")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.path("bin/whisper/installed.json").write_text(json.dumps(
            {"tag": "v1.9.3", "binary": str(binary)}))
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        label = self.window(cfg.Config()).local_whisper.program_label.text()
        self.assertIn("v1.9.3", label)
        self.assertNotIn("Vulkan", label)

    def test_a_downloaded_program_can_still_be_asked_for_again(self):
        # The button used to disappear the moment anything landed, which left
        # no way to pick up a newer whisper.cpp, or the Vulkan build on a
        # machine whose driver was installed after Dikte was.
        binary = self.path("bin/whisper/v1.9.3/whisper-server")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.path("bin/whisper/installed.json").write_text(json.dumps(
            {"tag": "v1.9.3", "binary": str(binary)}))
        self.patch_attr(ggml.shutil, "which", lambda name: None)
        # As on a machine there is a download for; on a Mac there is none.
        self.patch_attr(ggml, "install_command", lambda program: "")
        box = self.window(cfg.Config()).local_whisper
        self.assertTrue(box.install_button.isVisibleTo(box))
        self.assertEqual(box.install_button.text(), t("Download again"))

    def test_a_system_copy_is_not_offered_for_download(self):
        # Nothing Dikte downloads would be run while one is on the PATH.
        self.patch_attr(ggml.shutil, "which", lambda name: "/usr/bin/" + name)
        box = self.window(cfg.Config()).local_whisper
        self.assertFalse(box.install_button.isVisibleTo(box))

    def test_a_mac_offers_the_command_where_there_is_no_download(self):
        self.patch_attr(sys, "platform", "darwin")
        path = ggml.whisper_model_path("ggml-small.bin")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not really a model")
        box = self.window(self.config(local_model="ggml-small.bin")).local_whisper
        self.assertFalse(box.install_button.isVisibleTo(box))
        self.assertTrue(box.command_button.isVisibleTo(box))
        self.assertIn("brew install whisper.cpp", box.program_label.text())
        self.assertNotIn("Download", box.status.text())
        QApplication.clipboard().clear()
        box.command_button.click()
        self.assertEqual(QApplication.clipboard().text(), "brew install whisper.cpp")

    def test_the_command_goes_once_the_program_is_found(self):
        self.patch_attr(sys, "platform", "darwin")
        box = self.window(cfg.Config()).local_whisper
        self.assertTrue(box.command_button.isVisibleTo(box))
        self.patch_attr(ggml, "_macos_homebrew_program",
                        lambda program: "/opt/homebrew/opt/whisper.cpp/bin/whisper-server")
        box.load("")
        self.assertFalse(box.command_button.isVisibleTo(box))
        self.assertFalse(box.install_button.isVisibleTo(box))
        self.assertNotIn("brew install", box.program_label.text())

    def test_the_command_goes_on_reopening_with_unsaved_edits_too(self):
        self.patch_attr(sys, "platform", "darwin")
        window = self.window(cfg.Config())
        window.cleanup_enabled.toggle()
        self.assertNotEqual(window._form_values(), window._saved_form)
        edited = window._form_values()
        self.patch_attr(ggml, "_macos_homebrew_program",
                        lambda program: "/opt/homebrew/opt/whisper.cpp/bin/whisper-server")
        window.refresh_configuration()
        box = window.local_whisper
        self.assertFalse(box.command_button.isVisibleTo(box))
        self.assertNotIn("brew install", box.program_label.text())
        self.assertEqual(window._form_values(), edited)

    def test_a_custom_build_on_a_mac_offers_no_download_either(self):
        self.patch_attr(sys, "platform", "darwin")
        own = self.path("whisper-server")
        own.write_text("#!/bin/sh\n", encoding="utf-8")
        own.chmod(0o755)
        box = self.window(self.config(local_binary=str(own))).local_whisper
        self.assertIn("Using custom build", box.program_label.text())
        self.assertFalse(box.install_button.isVisibleTo(box))
        self.assertFalse(box.command_button.isVisibleTo(box))
        self.assertTrue(box.automatic_button.isVisibleTo(box))

    def test_a_broken_custom_path_on_a_mac_leads_to_the_copy_that_is_there(self):
        self.patch_attr(sys, "platform", "darwin")
        self.patch_attr(ggml, "_macos_homebrew_program",
                        lambda program: "/opt/homebrew/opt/whisper.cpp/bin/whisper-server")
        box = self.window(self.config(local_binary="/nowhere/server")).local_whisper
        self.assertIn("/nowhere/server", box.program_label.text())
        self.assertNotIn("brew install", box.program_label.text())
        self.assertFalse(box.command_button.isVisibleTo(box))
        self.assertFalse(box.install_button.isVisibleTo(box))
        self.assertTrue(box.automatic_button.isVisibleTo(box))

    def test_a_missing_program_with_a_download_keeps_its_button(self):
        for platform, name in (("linux", "local_whisper"), ("win32", "local_whisper"),
                               ("linux", "local_llm"), ("darwin", "local_llm")):
            with self.subTest(platform=platform, box=name):
                box = getattr(self.window(cfg.Config()), name)
                with mock.patch.object(sys, "platform", platform):
                    box._show_program()
                self.assertTrue(box.install_button.isVisibleTo(box))
                self.assertFalse(box.command_button.isVisibleTo(box))
                self.assertEqual(box.program_label.text(), "Not installed.")

    def test_only_the_chosen_transcriber_is_on_screen(self):
        window = self.window(self.config(transcribe_provider="openai"))
        self.assertTrue(window.stt_form.isRowVisible(window.transcribe_model_row))
        self.assertFalse(window.stt_form.isRowVisible(window.local_whisper))
        window._select_data(window.transcribe_provider, "local")
        self.assertFalse(window.stt_form.isRowVisible(window.transcribe_model_row))
        self.assertTrue(window.stt_form.isRowVisible(window.local_whisper))

    def test_only_the_chosen_cleaner_is_on_screen(self):
        window = self.window(cfg.Config())
        self.assertTrue(window.cleanup_form.isRowVisible(window.cleanup_model_row))
        self.assertFalse(window.cleanup_form.isRowVisible(window.local_llm))
        window._select_data(window.cleanup_provider, "local")
        self.assertTrue(window.cleanup_form.isRowVisible(window.local_llm))
        self.assertFalse(window.cleanup_form.isRowVisible(window.cleanup_model_row))
        # Its own thinking box, because the two default to opposite things.
        self.assertFalse(window.cleanup_form.isRowVisible(window.cleanup_reasoning))

    def test_the_idle_unload_is_offered_to_whoever_runs_a_model_here(self):
        for transcriber, cleaner in (("local", "openrouter"),
                                     ("openai", "local"),
                                     ("local", "local")):
            with self.subTest(transcriber=transcriber, cleaner=cleaner):
                window = self.window(self.config(transcribe_provider=transcriber,
                                                 cleanup_provider=cleaner))
                self.assertTrue(window.local_box.isVisibleTo(window))

    def test_a_machine_that_runs_neither_is_not_asked_about_memory(self):
        window = self.window(self.config(transcribe_provider="openai",
                                         cleanup_provider="openrouter"))
        self.assertFalse(window.local_box.isVisibleTo(window))

    def test_the_minutes_follow_the_checkbox(self):
        window = self.window(self.config(local_idle_unload=False))
        self.assertFalse(window.local_idle_minutes.isEnabled())
        window.local_idle_unload.setChecked(True)
        self.assertTrue(window.local_idle_minutes.isEnabled())

    def test_each_cleaner_brings_its_own_model_row_and_no_other(self):
        window = self.window(cfg.Config())
        rows = {"openrouter": window.cleanup_model_row,
                "custom": window.cleanup_custom_box,
                "claude": window.cleanup_claude_model,
                "codex": window.cleanup_codex_model,
                "agy": window.cleanup_agy_model}
        for chosen, row in rows.items():
            with self.subTest(provider=chosen):
                window._select_data(window.cleanup_provider, chosen)
                for name, other in rows.items():
                    self.assertEqual(window.cleanup_form.isRowVisible(other),
                                     name == chosen)

    def test_each_agent_brings_its_own_box_and_no_other(self):
        window = self.window(cfg.Config())
        boxes = {"claude": window.claude_box, "codex": window.codex_box,
                 "agy": window.agy_box, "openrouter": window.openrouter_box,
                 "custom": window.assistant_custom_box}
        for chosen, box in boxes.items():
            with self.subTest(provider=chosen):
                window._select_data(window.assistant_provider, chosen)
                for name, other in boxes.items():
                    # isHidden rather than isVisible: the window itself is never
                    # shown in a test, so nothing in it is ever visible.
                    self.assertEqual(other.isHidden(), name != chosen)


class Round6(Settings):
    """Layout that holds when a part of a page changes, and controls a
    keyboard can reach."""

    def test_a_status_line_that_shows_itself_stays_in_its_form(self):
        """A spanning row that started out empty is not pinned hidden: once
        it has something to say it is laid out in its row, not drawn loose
        over the card's border."""
        window = self.window(self.config(assistant_provider="claude"))
        form = window.assistant_how_form
        row, _role = form.getWidgetPosition(window.assistant_found)
        self.assertTrue(window.assistant_found.text())
        self.assertTrue(form.isRowVisible(row))
        window._select_data(window.assistant_provider, "openrouter")
        self.assertFalse(form.isRowVisible(row))
        # A chat provider's "runs no commands here" is its tooltip, not a line.
        self.assertIn("no local command execution", window.assistant_provider.toolTip())

    def test_one_label_column_per_page(self):
        window = self.window(self.config())
        page = window.tabs.widget(window.page_index["general"]).widget()
        widths = {label.width() if label.isVisible() else label.minimumWidth()
                  for form in page.findChildren(settings_ui.QFormLayout)
                  for row in range(form.rowCount())
                  for item in [form.itemAt(row, settings_ui.QFormLayout.ItemRole.LabelRole)]
                  if item is not None and isinstance(item.widget(), settings_ui.QLabel)
                  for label in [item.widget()]}
        self.assertEqual(len(widths), 1)

    def test_numbers_and_short_choices_share_one_width(self):
        window = self.window(self.config())
        self.assertEqual(window.max_seconds.width(), widgets.SELECT_WIDTH)
        self.assertEqual(window.max_seconds.width(), window.theme_choice.width())

    def test_the_assistant_page_links_to_shortcuts_once(self):
        window = self.window(self.config())
        page = window.tabs.widget(window.page_index["assistant"])
        links = [button for button in page.findChildren(settings_ui.QPushButton)
                 if button.text() == "Change in Shortcuts"]
        self.assertEqual(len(links), 1)

    def test_the_info_button_is_reachable_and_opens_on_enter(self):
        window = self.window(self.config())
        info = window.prompt_info
        self.assertIsInstance(info, settings_ui.QToolButton)
        self.assertEqual(info.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.assertEqual(info.accessibleName(), "More about Cleanup instructions")
        self.assertIn("cleanup model", info.accessibleDescription())
        with mock.patch.object(info, "reveal") as reveal:
            from PyQt6.QtGui import QKeyEvent
            info.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return,
                                         Qt.KeyboardModifier.NoModifier))
            reveal.assert_called_once()

    def test_a_disclosure_has_its_parents_lay_out_again(self):
        window = self.window(self.config())
        disclosure = next(d for d in window.findChildren(widgets.Disclosure)
                          if d.button.text() == "Advanced")
        with mock.patch.object(widgets, "relayout") as relayout:
            disclosure.set_expanded(not disclosure.expanded())
        relayout.assert_called_once_with(disclosure)

    def test_a_failed_entry_offers_its_fixes_and_no_copy(self):
        cfg.append_history({"ts": "2026-11-08 10:00:00", "failed": True,
                            "error": "Timed out", "text": "", "raw": ""})
        window = self.window(self.config())
        window._load_history()
        window.history.setCurrentRow(0)
        self.assertTrue(window.history_record.isVisible())
        self.assertTrue(window.history_check.isVisible())
        self.assertFalse(window.history_copy.isVisible())
        self.assertFalse(window.history_open.isVisible())
        self.assertEqual(window.history.item(0).data(widgets.KIND_ROLE), "failed")

    def test_the_live_meeting_row_comes_in_picked(self):
        window = self.window(self.config())
        panel = QWidget()
        window.set_live_panel(panel)
        window.set_live_meeting("Recording now", "00:05")
        self.assertIs(window.minutes_reader.currentWidget(), panel)
        window.set_live_meeting("")
        self.assertIs(window.minutes_reader.currentWidget(), window.minutes_view)

    def test_dictionary_rows_are_words_with_their_spelling(self):
        from dikte import dictionary
        editor = profiles_ui.DictionaryEditor()
        self.addCleanup(editor.deleteLater)
        editor.load(self.config())
        editor._entries.append(dictionary.entry("teo", "Teo", dictionary.MANUAL))
        editor._show()
        item = editor.list.item(0)
        self.assertEqual(item.data(widgets.META_ROLE), "teo → Teo")
        self.assertIsNone(item.data(widgets.LETTER_ROLE))
        delegate = editor.list.itemDelegate()
        self.assertFalse(delegate.badges)
        self.assertLessEqual(editor.list.sizeHintForRow(0), 44)
        for index in range(12):
            editor._entries.append(dictionary.entry(f"w{index}", "", dictionary.MANUAL))
        editor._show()
        editor._fit()
        five = editor.list.height()
        editor.set_max_rows(12)
        self.assertGreater(editor.list.height(), five)

    def test_the_entry_dialog_puts_cancel_before_save(self):
        dialog = profiles_ui.EntryDialog(None, "teo", "Teo")
        self.addCleanup(dialog.deleteLater)
        row = dialog.button_row
        buttons = [row.itemAt(i).widget() for i in range(row.count())
                   if row.itemAt(i).widget() is not None]
        self.assertEqual(buttons[-2:], [dialog.cancel_button, dialog.save_button])
        self.assertEqual(dialog.save_button.objectName(), "primary")

    def test_a_long_file_name_keeps_its_extension(self):
        name = widgets.FileName("a-very-long-interview-recording-name-03.m4a")
        self.addCleanup(name.deleteLater)
        name.resize(120, 20)
        name._render()
        shown = settings_ui.QLabel.text(name)
        self.assertTrue(shown.endswith(".m4a"))
        self.assertIn("…", shown)
        self.assertEqual(name.text(), "a-very-long-interview-recording-name-03.m4a")
        self.assertEqual(name.toolTip(), name.text())

    def test_type_sizes_follow_the_body_font(self):
        small, large = theme.stylesheet("nord", 10), theme.stylesheet("nord", 14)
        self.assertIn("QLabel#section { font-weight: 600; font-size: 12pt; }", small)
        self.assertIn("QLabel#section { font-weight: 600; font-size: 16pt; }", large)
        self.assertIn("QLabel#meta { color", large)
        self.assertNotIn("{+", small)


class ColumnsGrid(DikteTest):
    """Sections paired in rows: side by side they share a top and a height."""

    def sections(self, *rows):
        made = []
        for title, rows_in in zip("ABCD", rows):
            box, form = widgets.section(title)
            for index in range(rows_in):
                form.addRow(f"{title}{index}", QLineEdit())
            made.append(box)
        return made

    def test_pairs_share_a_row_and_stack_in_the_given_order(self):
        a, b, c, d = self.sections(6, 2, 1, 3)
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.addCleanup(area.deleteLater)
        columns = widgets.Columns([(a, b), (c, d)], order=[a, c, b, d])
        area.setWidget(columns)
        area.resize(1200, 900)
        area.show()
        self.addCleanup(area.hide)
        for _ in range(5):
            QApplication.processEvents()
        self.assertTrue(columns.wide)
        for left, right in ((a, b), (c, d)):
            self.assertEqual(left.y(), right.y())
            self.assertEqual(left.frame.height(), right.frame.height())
        # The shorter card keeps its rows at the top.
        self.assertLess(b.form.geometry().bottom(), b.frame.height() - 30)
        area.resize(500, 900)
        for _ in range(5):
            QApplication.processEvents()
        self.assertFalse(columns.wide)
        tops = [box.y() for box in (a, c, b, d)]
        self.assertEqual(tops, sorted(tops))
        self.assertEqual(len({box.x() for box in (a, b, c, d)}), 1)


class SpanUnlabelled(DikteTest):
    """A row moved to span the form is measured again when it grows."""

    def test_moved_row_is_remeasured_when_it_grows(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        form = QFormLayout(window)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        note = QLabel("Using the built-in instructions.")
        note.setWordWrap(True)
        column.addWidget(note)
        editor = QWidget()
        editor.setMinimumHeight(200)
        editor.hide()
        column.addWidget(editor)
        form.addRow("", holder)
        widgets.align_form([form])
        window.resize(400, 100)
        window.show()
        self.addCleanup(window.hide)
        for _ in range(5):
            QApplication.processEvents()
        # Measured once while closed, the way a page is laid out before anyone
        # opens an "Edit instructions" disclosure in it.
        before = form.heightForWidth(holder.width())
        editor.show()
        for _ in range(5):
            QApplication.processEvents()
        self.assertGreaterEqual(holder.height(), 200)
        self.assertGreater(form.heightForWidth(holder.width()), before)


class SplitFitFirst(DikteTest):
    """Stacked, a fitted first pane grows with what is shown in it later."""

    def test_rows_shown_later_get_room_instead_of_squeezing_the_rest(self):
        first = QWidget()
        column = QVBoxLayout(first)
        zone = widgets.DropZone("Kendi Animemi Yaptım - 1.1 v2.mov", QPushButton("Choose"))
        column.addWidget(zone)
        late = [QCheckBox(f"Option {index}") for index in range(3)]
        for box in late:
            box.hide()
            column.addWidget(box)
        column.addStretch(1)
        split = widgets.Split(first, QPlainTextEdit(), side=330, threshold=820,
                              fit_first=True)
        self.addCleanup(split.deleteLater)
        split.resize(760, 700)
        split.show()
        self.addCleanup(split.hide)
        for _ in range(5):
            QApplication.processEvents()
        self.assertFalse(split.wide)
        wanted = zone.sizeHint().height()
        self.assertEqual(zone.height(), wanted)
        for box in late:
            box.show()
        for _ in range(5):
            QApplication.processEvents()
        self.assertEqual(zone.height(), wanted)
        self.assertGreaterEqual(first.height(), first.sizeHint().height())
