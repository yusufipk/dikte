"""The two windows, on Qt's offscreen platform.

Not a look at the pixels: what these hold onto is the round trip through the
settings window. Every tab loads a setting into a widget and writes it back on
save, so a setting added to one half and not the other is silently reset the
next time anybody presses Save. That is the failure this catches.
"""

import datetime
import json
import os
import re
import sys
import time
import unittest
from typing import ClassVar
from unittest import mock

from PyQt6.QtCore import QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QHideEvent, QShowEvent, QValidator, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QLabel,
                             QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                             QSpinBox, QVBoxLayout, QWidget)

from dikte import api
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
REAL_LOAD_MODELS = settings_ui.SettingsWindow._load_models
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
    "max_seconds": 120,
    "skip_silent": False,
    "silence_db": -42.0,
    "filter_hallucinations": False,
    "audio_cues": True,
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

    def test_a_selection_key_can_be_removed_with_the_feature_off(self):
        window = self.window(cfg.Config())
        row = window._shortcut_rows["assist"][0].parentWidget()
        for button in row.findChildren(settings_ui.QPushButton):
            with self.subTest(button=button.text()):
                self.assertEqual(button.isEnabled(), button.text() == "Remove")

    def test_settings_keeps_configuration_and_exposes_separate_task_pages(self):
        window = self.window(cfg.Config())
        tabs = window.findChildren(settings_ui.QTabWidget)[0]
        self.assertEqual([page for page, *_ in settings_ui.PAGES],
                         ["general", "recording", "shortcuts", "api", "editing", "profiles",
                          "assistant", "meeting"])
        self.assertEqual(tabs.count(), 8)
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

    def test_model_lists_arriving_are_not_an_edit(self):
        window = self.window(self.config(cleanup_agy_model="my-own-model"))
        window._on_codex_models_loaded(["gpt-6", "gpt-6-mini"])
        window._on_agy_models_loaded(["gemini-4-neon"])
        self.assertEqual(window._form_values(), window._saved_form)
        self.assertFalse(window.apply_button.isEnabled())
        window.assistant_codex_model.setCurrentText("gpt-6-mini")
        self.assertTrue(window.apply_button.isEnabled())

    def test_a_source_list_read_again_keeps_its_words(self):
        window = self.window(self.config(ui_language="tr"))
        first = window.meeting_system.itemText(0)
        with mock.patch.object(settings_ui.audio, "list_sources", return_value=[]), \
                mock.patch.object(settings_ui.audio, "list_monitors", return_value=[]):
            window.refresh_sources()
        self.assertEqual(window.meeting_system.itemText(0), first)

    def test_a_choice_kept_on_its_own_can_be_changed_back(self):
        """Saved outside Apply, a setting is still the form's to change."""
        conf = self.config(profiles=[{"name": "Work"}], file_speakers=False)
        window = self.window(conf)
        window.work_now()
        self.assertTrue(conf["evdev_hotkey"])
        window.evdev_enabled.setChecked(False)
        window.use_profile_now("Work")
        self.assertEqual(conf["profile_override"], "Work")
        window.profiles_editor.use_profile("")
        window.file_speakers.setChecked(True)
        window._remember_file_choices()
        window.file_speakers.setChecked(False)
        window._save(quiet=True)
        self.assertEqual((conf["evdev_hotkey"], conf["profile_override"], conf["file_speakers"]),
                         (False, "", False))

    def test_a_site_being_typed_can_be_applied(self):
        conf = self.config(profiles=[{"name": "Work"}])
        window = self.window(conf)
        window.profiles_editor.select(1)
        self.assertFalse(window.apply_button.isEnabled())
        window.profiles_editor.site_edit.setText("Gmail")
        self.assertTrue(window.apply_button.isEnabled())
        window._save(quiet=True)
        self.assertEqual(conf["profiles"][0]["sites"], ["Gmail"])
        self.assertFalse(window.apply_button.isEnabled())

    def test_apply_takes_in_what_is_still_being_typed(self):
        """On a Mac a click on Apply does not leave the field."""
        conf = self.config(cleanup_provider="custom", assistant_provider="custom",
                           transcribe_provider="custom")
        for role in ("transcribe", "cleanup", "assistant"):
            with self.subTest(role=role):
                window = self.window(conf)
                rows = window._preset_widgets[role]
                rows["url"].setText(f"https://{role}.invalid/v1")
                rows["key"].setText(f"{role}-key")
                window.max_seconds.setValue(300)
                QTest.keyClicks(window.max_seconds, "90")
                window._save(quiet=True)
                self.assertEqual(conf["custom_base_url"], f"https://{role}.invalid/v1")
                self.assertEqual(conf["custom_api_key"], f"{role}-key")
                self.assertEqual(conf["max_seconds"], window.max_seconds.maximum())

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

    def test_a_missing_key_is_said_where_it_is_needed(self):
        window = self.window(self.config(
            openrouter_api_key="", transcribe_provider="openrouter", cleanup_enabled=True,
            cleanup_provider="openrouter", meeting_provider="openrouter",
            assistant_provider="claude"))
        need, notes = window._key_needs["openrouter"], window._key_notes
        # Under its field in the words of the job there, and elsewhere as a
        # line with the way to that field.
        self.assertEqual((need.isHidden(), need.text()),
                         (False, "Dictation does not work without a key."))
        self.assertFalse(notes["cleanup"].isHidden())
        self.assertFalse(notes["minutes"].isHidden())
        self.assertTrue(notes["assistant"].isHidden())
        row = [name for name, *_ in settings_ui.PAGES].index("api")
        self.assertIn("a key is missing", window.nav.item(row).toolTip())
        window.show_page("meeting")
        notes["minutes"].link.click()
        self.assertEqual(window.current_page(), "api")
        window.openrouter_key.setText("sk-or-new")
        self.assertTrue(need.isHidden())
        self.assertTrue(all(note.isHidden() for note in notes.values()))
        self.assertNotIn("a key is missing", window.nav.item(row).toolTip())

    def test_a_key_dictation_does_not_need_is_asked_for_by_the_job_that_does(self):
        window = self.window(self.config(
            openrouter_api_key="", transcribe_provider="local", cleanup_enabled=True,
            cleanup_provider="openrouter", meeting_provider="openrouter"))
        need, notes = window._key_needs["openrouter"], window._key_notes
        self.assertEqual(need.text(), "Texts are not cleaned up without a key.")
        self.assertTrue(notes["cleanup"].isHidden())
        self.assertFalse(notes["minutes"].isHidden())
        row = [name for name, *_ in settings_ui.PAGES].index("api")
        self.assertNotIn("a key is missing", window.nav.item(row).toolTip())
        # Off, cleanup asks for nothing; the environment's key is one as well.
        window.cleanup_enabled.setChecked(False)
        self.assertTrue(need.isHidden())
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-env"}):
            window._show_missing_keys()
            self.assertTrue(notes["minutes"].isHidden())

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
        window._key_fields["openrouter"].setText("typed")
        window._on_test_done("openrouter", True, "it works")
        button, answer = window._testers["openrouter"]
        self.assertEqual(answer.text(), "it works")
        self.assertFalse(answer.sign.isHidden())
        self.assertTrue(answer.notice.isHidden())
        self.assertTrue(button.isEnabled())
        self.assertEqual(window._testers["openai"][1].text(), "")

    def test_a_refused_key_offers_another_until_it_changes(self):
        window = self.window(self.config(openrouter_api_key="old"))
        answer, another = window._testers["openrouter"][1], window._key_ways["openrouter"]
        for status, refused in ((401, True), (403, True), (500, False)):
            with self.subTest(status=status), \
                    mock.patch.object(api, "openrouter_key_status",
                                      side_effect=api.ApiError("no", status)), \
                    mock.patch.object(settings_ui.threading, "Thread") as thread:
                window._key_fields["openrouter"].setText(f"typed {status}")
                window._test_openrouter()
                thread.call_args.kwargs["target"]()
                self.assertEqual(answer.notice.objectName(), "noticeDanger")
                self.assertFalse(answer.notice.isHidden())
                self.assertTrue(answer.line.isHidden())
                self.assertEqual(another.isHidden(), not refused)
                window._key_fields["openrouter"].setText("another")
                self.assertEqual(answer.text(), "")
                self.assertTrue(another.isHidden())

    def test_asking_about_a_selection_says_that_it_needs_a_key(self):
        window = self.window(self.config(selection_assist=False))
        summary = window._shortcut_summaries["assist"]
        self.assertEqual((summary.text(), summary.objectName()), ("Not assigned", "muted"))
        window.selection_assist.setChecked(True)
        self.assertEqual((summary.text(), summary.objectName()),
                         ("Does not work without a shortcut.", "warning"))
        self.assertEqual(summary.link.text(), "Assign shortcut")
        window._shortcut_rows["assist"][0].setCurrentText("Ctrl+Alt+S")
        self.assertEqual((summary.text(), summary.objectName()), ("Ctrl+Alt+S", ""))
        # The other two can be started with a button, so there it is no fault.
        self.assertEqual(window._shortcut_summaries["meeting"].text(), "Not assigned")

    def test_an_answer_about_a_key_that_was_replaced_is_dropped(self):
        window = self.window(self.config(openrouter_api_key="old"))
        with mock.patch.object(api, "openrouter_key_status", return_value="works"), \
                mock.patch.object(settings_ui.threading, "Thread") as thread:
            window._test_openrouter()
            window._key_fields["openrouter"].setText("new")
            thread.call_args.kwargs["target"]()
        self.assertEqual(window._testers["openrouter"][1].text(), "")
        self.assertTrue(window._testers["openrouter"][0].isEnabled())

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
        self.assertEqual(window._testers["preset:cleanup"][1].text(), "fine")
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
                window._use_file("/recordings/talk.wav")
                window.file_run.setEnabled(False)
                window._on_file_progress(settings_ui.t("Stopped."))
                self.assertTrue(window.file_run.isEnabled())

    def test_file_buttons_wait_for_something_to_act_on(self):
        window = self.window(cfg.Config())
        for button in (window.file_run, window.file_copy, window.file_save):
            self.assertFalse(button.isEnabled())
        window._use_file("/recordings/talk.wav")
        self.assertTrue(window.file_run.isEnabled())
        with mock.patch.object(window.transcriber, "start"):
            window._run_file()
        self.assertFalse(window.file_pick.isEnabled())
        self.assertFalse(window.file_options.isEnabled())
        self.assertFalse(window.file_progress.isHidden())
        window._on_file_step(1, 4)
        self.assertEqual((window.file_progress.value(), window.file_progress.maximum()), (1, 4))
        window._on_file_finished("Hello.", None)
        self.assertTrue(window.file_progress.isHidden())
        for button in (window.file_run, window.file_pick, window.file_copy, window.file_save):
            self.assertTrue(button.isEnabled())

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
    """The same window on the one desktop that keeps a registry and makes you
    wait for it. Nothing here is about KDE: it is the rest of the window,
    checked on the platform where Install, Remove and the listener's own
    checkbox are all on screen."""

    desktop = "KDE"
    tools: ClassVar[tuple] = ("kwriteconfig6",)

    def setUp(self):
        super().setUp()
        # Apply hands the keys to the desktop as well; nothing is written to one.
        self.install = self.enterContext(mock.patch.object(
            settings_ui.hotkey, "install_shortcut", return_value=(True, "")))
        self.remove = self.enterContext(mock.patch.object(settings_ui.hotkey, "remove_shortcut"))
        self.enterContext(mock.patch.object(settings_ui, "_JUST_INSTALLED", set()))

    def shown(self, window, which):
        """Which of a row's state, Install and clearing cross are there."""
        state, install, clear, _now, _tick = window._shortcut_buttons[which]
        return [not state.isHidden(), not install.isHidden(), clear.isVisible()]

    def test_a_shortcut_row_offers_the_one_thing_left_to_do(self):
        window = self.window(cfg.Config())
        box, status, _missing = window._shortcut_rows["pause"]
        with mock.patch.object(settings_ui.hotkey, "shortcut_status", return_value=""):
            box.setCurrentText("")
            window._refresh_shortcut_status("pause")
            self.assertEqual(self.shown(window, "pause"), [False, False, False])
            # Typed: installing it is Apply's work.
            box.setCurrentText("Ctrl+Alt+P")
            window._refresh_shortcut_status("pause")
            self.assertEqual(self.shown(window, "pause"), [False, False, True])
            # Saved, and the desktop does not know it.
            window.conf["pause_shortcut"] = "Ctrl+Alt+P"
            window._refresh_shortcut_status("pause")
            self.assertEqual(self.shown(window, "pause"), [False, True, True])
        # Written the other way round, it is the same key.
        with mock.patch.object(settings_ui.hotkey, "shortcut_status", return_value="Alt+Ctrl+P"):
            window._refresh_shortcut_status("pause")
            self.assertEqual(self.shown(window, "pause"), [True, False, True])
            self.assertEqual(status.text(), "")
            state, *_others, tick = window._shortcut_buttons["pause"]
            self.assertEqual(state.text(), "Installed")
            self.assertFalse(tick.isHidden())
        with mock.patch.object(settings_ui.hotkey, "shortcut_status", return_value="Ctrl+Alt+O"):
            window._refresh_shortcut_status("pause")
            self.assertEqual(self.shown(window, "pause"), [False, True, True])
            self.assertIn("Ctrl+Alt+O", status.text())

    def test_a_cleared_key_does_not_read_as_installed(self):
        window = self.window(cfg.Config())
        box = window._shortcut_rows["toggle"][0]
        with mock.patch.object(settings_ui.hotkey, "shortcut_status",
                               return_value=box.currentText()):
            window._refresh_shortcut_status("toggle")
            self.assertEqual(self.shown(window, "toggle"), [True, False, True])
            box.setCurrentText("")
            window._refresh_shortcut_status("toggle")
            self.assertEqual(self.shown(window, "toggle"), [False, False, False])
            self.assertTrue(window._shortcut_buttons["toggle"][4].isHidden())

    def test_a_selection_key_set_earlier_can_be_cleared_with_the_feature_off(self):
        window = self.window(self.config(selection_assist_shortcut="Ctrl+Alt+S"))
        box = window._shortcut_rows["assist"][0]
        self.assertFalse(window.selection_assist.isChecked())
        self.assertTrue(box.isEnabled())
        self.assertFalse(window._shortcut_buttons["assist"][1].isEnabled())
        window._shortcut_buttons["assist"][2].trigger()
        self.assertEqual(box.currentText(), "")

    def test_apply_installs_what_was_typed_and_takes_back_what_was_cleared(self):
        window = self.window(self.config(pause_shortcut="Ctrl+Alt+P"))
        told = []
        window.shortcuts_changed.connect(lambda: told.append(True))
        ids = settings_ui.hotkey.SHORTCUTS
        with mock.patch.object(settings_ui.hotkey, "conflicting_shortcuts", return_value=[]), \
                mock.patch.object(settings_ui.hotkey, "shortcut_status", side_effect=lambda which: (
                    "Ctrl+Alt+P" if which == ids["pause"].desktop_id else "")):
            window._shortcut_rows["cancel"][0].setCurrentText("Ctrl+Alt+X")
            window._shortcut_buttons["pause"][2].trigger()
            self.install.assert_not_called()
            self.remove.assert_not_called()
            window.apply_button.click()
        self.assertEqual(self.install.call_args.args[0], "Ctrl+Alt+X")
        self.assertEqual(self.install.call_args.kwargs["desktop_id"], ids["cancel"].desktop_id)
        self.remove.assert_called_once_with(ids["pause"].desktop_id)
        self.assertEqual((window.conf["cancel_shortcut"], window.conf["pause_shortcut"]),
                         ("Ctrl+Alt+X", ""))
        self.assertTrue(told)

    def test_an_edit_elsewhere_leaves_the_desktops_shortcuts_alone(self):
        window = self.window(self.config(pause_shortcut="Ctrl+Alt+P"))
        window.audio_cues.toggle()
        window.apply_button.click()
        self.install.assert_not_called()
        self.remove.assert_not_called()

    def test_a_key_another_program_has_is_asked_about_and_can_be_kept_back(self):
        window = self.window(self.config(pause_shortcut="Ctrl+Alt+P"))
        box = window._shortcut_rows["pause"][0]
        with mock.patch.object(settings_ui.hotkey, "conflicting_shortcuts",
                               return_value=["Spectacle"]), \
                mock.patch.object(QMessageBox, "question",
                                  return_value=QMessageBox.StandardButton.No) as asked:
            box.setCurrentText("Ctrl+Alt+S")
            window.apply_button.click()
        asked.assert_called_once()
        self.install.assert_not_called()
        self.assertEqual(window.conf["pause_shortcut"], "Ctrl+Alt+P")
        self.assertEqual(box.currentText(), "Ctrl+Alt+P")

    def test_keys_pressed_in_the_box_are_written_down(self):
        window = self.window(cfg.Config())
        window.show_page("shortcuts")
        window.show()
        box = window._shortcut_rows["pause"][0]
        QTest.keyClick(box.lineEdit(), Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier
                       | Qt.KeyboardModifier.AltModifier)
        self.assertEqual(box.currentText(), "Ctrl+Alt+P")
        # Typing works as ever.
        box.setCurrentText("")
        QTest.keyClicks(box.lineEdit(), "f9")
        self.assertEqual(box.currentText(), "f9")

    def test_an_installed_shortcut_says_it_waits_for_the_next_login(self):
        window = self.window(cfg.Config())
        box, status, _missing = window._shortcut_rows["pause"]
        told = []
        window.shortcuts_changed.connect(lambda: told.append(True))
        with mock.patch.object(settings_ui, "_JUST_INSTALLED", set()), \
                mock.patch.object(settings_ui.hotkey, "conflicting_shortcuts", return_value=[]), \
                mock.patch.object(settings_ui.hotkey, "install_shortcut",
                                  return_value=(True, "")), \
                mock.patch.object(settings_ui.hotkey, "shortcut_needs_restart",
                                  return_value=True), \
                mock.patch.object(settings_ui.hotkey, "shortcut_status",
                                  return_value="Ctrl+Alt+P"), \
                mock.patch.object(QMessageBox, "information") as modal:
            box.setCurrentText("Ctrl+Alt+P")
            window._install_shortcut("pause")
            self.assertEqual(window.shortcut_state("pause"), "login")
            # What it waits for in a line, and the way round the wait where
            # Install was; no tick yet.
            state, install, _clear, now, tick = window._shortcut_buttons["pause"]
            self.assertEqual((status.text(), status.objectName()),
                             ("Works after you log in again.", "warning"))
            self.assertEqual([part.isHidden() for part in (now, state, tick, install)],
                             [False, True, True, True])
            # Saved by the install itself: nothing is left for Apply.
            self.assertFalse(window.apply_button.isEnabled())
            self.assertEqual(told, [True])
            applied = []
            window.applied.connect(lambda: applied.append(True))
            window.audio_cues.toggle()  # an edit of another page, not applied yet
            now.click()
            self.assertTrue(cfg.Config()["evdev_hotkey"])
            self.assertTrue(window.evdev_enabled.isChecked())
            self.assertEqual(applied, [True])
            self.assertEqual((state.text(), status.text()), ("Installed", ""))
            self.assertEqual([part.isHidden() for part in (now, state, tick)],
                             [True, False, False])
            self.assertEqual(window._dirty_pages, {"recording"})
            self.assertNotEqual(cfg.Config()["audio_cues"], window.audio_cues.isChecked())
        modal.assert_not_called()

    def test_the_shortcut_tab_talks_about_this_session_and_no_other(self):
        window = self.window(cfg.Config())
        text = self.shortcut_tab_text(window)
        self.assertIn("KWin only reads shortcut settings at startup", text)
        self.assertIn("Install as a KDE shortcut", text)
        self.assertNotIn("keeps no shortcut registry", text)
        self.assertNotIn(ipc.command_for("toggle"), text)
        # Here it is a choice: the wait for the next login, or the key press
        # reaching the focused application as well.
        self.assertFalse(window.evdev_enabled.isHidden())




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

    def test_the_sign_that_hides_it_says_the_work_goes_on(self):
        widget = self.overlay(dismissable=True)
        self.addCleanup(widget.dismiss)
        widget.show_recording(asking=True)
        self.assertEqual(widget.toolTip(), "")
        widget.show_busy("Asking Claude…")
        self.assertEqual(widget.toolTip(), "Hide; the work goes on")
        widget.show_done("Done")
        self.assertEqual(widget.toolTip(), "")

    def test_the_one_that_takes_clicks_unmaps_when_dismissed(self):
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        self.assertTrue(widget.isVisible())
        widget.dismiss()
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
        self.assertFalse(widget.isVisible())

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
        # Flat, whatever came in before the pause.
        shots = []
        for level in (0.0, 0.8):
            widget.levels = [level] * len(levels)
            shots.append(widget.grab().toImage())
        self.assertEqual(*shots)
        widget.levels = list(levels)
        widget.set_paused(False)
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

    def test_a_failure_with_a_reason_has_a_line_for_each(self):
        widget = self.overlay()
        widget.show_error("no microphone")
        plain = widget.height()
        widget.show_error("No answer for 60 s. " * 20, title="Dictation failed",
                          remedy="Try again from the history.")
        self.assertEqual(widget.message, "Dictation failed")
        self.assertGreater(widget.height(), plain)
        self.assertLessEqual(widget.width(), overlay_module.MAX_WIDTH)
        widget.grab()
        # The next outcome starts over.
        widget.show_done("Pasted")
        self.assertEqual((widget.height(), widget.reason, widget.remedy), (plain, "", ""))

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
        window = self.window(self.config(local_binary=str(mine)))
        box = window.local_whisper
        self.assertIn("Using custom build:", box.program_label.text())
        self.assertIn(str(mine.resolve()), box.program_label.text())
        # A managed build may still be downloaded without changing this draft.
        window.local_advanced.set_expanded(True)
        self.assertTrue(box.install_button.isVisibleTo(window.local_advanced))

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
        # Nothing to say and nothing left to download.
        self.assertEqual(box.status.text(), "")
        self.assertTrue(box.download_button.isHidden())
        self.assertFalse(box.delete_button.isHidden())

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
                          widgets.meta_line("Whisper Medium", "540 MB"),
                          widgets.meta_line("Whisper Medium", "820 MB"),
                          "large-v3-turbo",
                          widgets.meta_line("Whisper Large v3 Turbo", "570 MB",
                                            "recommended"),
                          widgets.meta_line("Whisper Large v3 Turbo", "1.6 GB")])
        # The file and its bits are details, in the row's tooltip.
        self.assertEqual(box.model.itemData(rows.index("medium") + 1,
                                            Qt.ItemDataRole.ToolTipRole),
                         widgets.meta_line("ggml-medium-q5_0.bin", "5-bit"))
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
        # Each program's row is there while its provider is this machine.
        conf = self.config(local_binary="/custom/a", local_llm_binary="/custom/llm",
                           transcribe_provider="local", cleanup_provider="local")
        with mock.patch.object(ggml.shutil, "which", return_value="/system/server"), \
                mock.patch.object(ggml, "installed_program", return_value="/managed/b"):
            window = self.window(conf)
            for box in (window.local_whisper, window.local_llm):
                button = box.automatic_button
                self.assertEqual(button.text(), "Use automatic selection")
                self.assertFalse(button.isHidden())
                button.click()
                self.assertIn("/system/server", box.program_label.text())
                self.assertNotIn("Downloaded:", box.program_label.text())
                self.assertTrue(button.isHidden())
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
        self.assertIn("graphics card", box.machine_label.text())
        # What it is reached through is a detail.
        self.assertNotIn("Vulkan", box.machine_label.text())
        self.assertIn("Vulkan", box.machine_label.toolTip())
        self.assertIn("32 GB", box.machine_label.text())

    def test_the_machine_summary_separates_selection_from_availability(self):
        identifier = "vulkan:00112233445566778899aabbccddeeff"
        device = hardware.GraphicsDevice(
            "AMD Radeon RX 6750 XT", 12 << 30, False, identifier, 0,
        )
        expected = {
            "cpu": ("Selected: Processor (CPU)",
                    "Graphics: AMD Radeon RX 6750 XT (12 GB dedicated)",
                    "Memory: 32 GB system"),
            "auto": ("Selected: Automatic",
                     "Graphics: AMD Radeon RX 6750 XT (12 GB dedicated)",
                     "Memory: 32 GB system"),
            identifier: ("Selected: AMD Radeon RX 6750 XT",
                         "Memory: 12 GB dedicated graphics; 32 GB system"),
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
        self.assertTrue(lines[2].startswith("Memory: 32 GB system"))

    def test_automatic_cpu_threads_are_in_collapsed_advanced_options(self):
        conf = self.config()
        window = self.window(conf)
        self.assertEqual(window.local_threads.value(), 0)
        self.assertFalse(window.local_threads.isVisibleTo(window.local_options))
        self.assertFalse(window.local_device.isVisibleTo(window.local_options))
        self.assertTrue(window.local_preload.isVisibleTo(window.local_options))
        window.local_advanced_toggle.click()
        self.assertTrue(window.local_threads.isVisibleTo(window.local_options))
        self.assertTrue(window.local_device.isVisibleTo(window.local_options))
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
        self.assertIn("12 GB dedicated graphics",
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
        self.assertNotIn("12 GB", window.local_device.currentText())
        self.assertIn("12 GB dedicated graphics",
                      window.local_whisper.machine_label.text())

    def test_an_integrated_gpu_is_labelled_as_shared_memory(self):
        device = hardware.GraphicsDevice(
            "Intel UHD Graphics", 8 << 30, True, "vulkan:intel", 0,
        )
        self.assertIn("Intel UHD Graphics (8 GB shared)",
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
        window = self.window(cfg.Config())
        box = window.local_whisper
        # A thing that works is under Advanced, not among the choices.
        self.assertFalse(box.install_button.isVisibleTo(window))
        window.local_advanced.set_expanded(True)
        self.assertTrue(box.install_button.isVisibleTo(window.local_advanced))
        self.assertEqual(box.install_button.text(), t("Download again"))

    def test_a_system_copy_is_not_offered_for_download(self):
        # Nothing Dikte downloads would be run while one is on the PATH.
        self.patch_attr(ggml.shutil, "which", lambda name: "/usr/bin/" + name)
        box = self.window(cfg.Config()).local_whisper
        self.assertFalse(box.install_button.isVisibleTo(box))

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

    def test_the_other_models_follow_the_form(self):
        window = self.window(self.config(cleanup_enabled=True, cleanup_provider="openrouter",
                                         cleanup_model="google/gemini-3.5-flash-lite"))
        self.assertEqual(window._models_used["cleanup"].full,
                         "Gemini 3.5 Flash Lite  \u00b7  OpenRouter")
        window.cleanup_model.setCurrentText("openai/gpt-6-mini")
        self.assertEqual(window._models_used["cleanup"].full, "GPT-6 Mini  \u00b7  OpenRouter")
        window.cleanup_enabled.setChecked(False)
        self.assertEqual(window._models_used["cleanup"].full, "Off")

    def test_change_opens_the_page_the_model_is_chosen_on(self):
        window = self.window(self.config())
        links = {link.accessibleName(): link for link in
                 window.models_used.findChildren(settings_ui.QPushButton)}
        for name, page in (("Cleanup", "editing"), ("Minutes", "meeting"),
                           ("Assistant", "assistant")):
            window.show_page("api")
            links[f"Change: {name}"].click()
            self.assertEqual(window.current_page(), page)

    def test_a_transcript_saved_elsewhere_names_that_folder(self):
        window = self.window(self.config())
        window.file_result_source = str(self.path("Podcast") / "episode.m4a")
        window.file_output.setPlainText("Hello")
        other = self.path("Notes")
        other.mkdir()
        with mock.patch.object(settings_ui.QFileDialog, "getSaveFileName",
                               return_value=(str(other / "episode.txt"), "")):
            window._save_transcript()
        self.assertEqual(window.file_saved.text(), "Saved in Notes.")

    def test_written_files_are_said_with_their_folder(self):
        window = self.window(self.config())
        folder = self.path("Podcast")
        folder.mkdir()
        window._use_file(str(folder / "episode.m4a"))
        with mock.patch.object(window.transcriber, "start"):
            window._run_file()
        self.assertEqual(window.file_run.objectName(), "primary")
        window._on_file_progress("Saved: episode.txt, episode.srt")
        window._on_file_finished("Hello", [(0.0, 1.0, "Hello")])
        self.assertEqual(window.file_saved.text(), "The text was saved next to the file.")
        self.assertIn("Podcast", window.file_saved.toolTip())
        self.assertIn("episode.srt", window.file_saved.toolTip())
        self.assertFalse(window.file_saved.isHidden())
        # Transcribing it once more is no longer what the page is about.
        self.assertNotEqual(window.file_run.objectName(), "primary")
        self.assertTrue(window.file_save_txt.isEnabled())
        self.assertTrue(window.file_save_srt.isEnabled())
        with mock.patch.object(settings_ui.QDesktopServices, "openUrl") as opened:
            window.file_saved.findChild(settings_ui.QPushButton).click()
        # Qt writes a path with "/" on Windows too.
        self.assertEqual(os.path.normpath(opened.call_args.args[0].toLocalFile()), str(folder))

    def test_a_new_run_starts_without_the_last_ones_notice(self):
        window = self.window(self.config())
        window._use_file("/nowhere/episode.m4a")
        window.file_failed("The server is busy")
        self.assertFalse(window.file_error.isHidden())
        with mock.patch.object(window.transcriber, "start"):
            window._run_file()
        self.assertTrue(window.file_error.isHidden())
        # Text without subtitles is saved, and says that they are missing.
        window._on_file_progress(
            "Saved: episode.txt No timestamped lines to turn into subtitles.")
        self.assertIn("next to the file", window.file_saved.text())
        self.assertIn("No timestamped lines", window.file_saved.text())

    def test_a_part_that_was_not_written_is_not_called_saved(self):
        window = self.window(self.config())
        window._file_source = "/nowhere/episode.m4a"
        window._on_file_progress("Saved: episode.txt. Could not autosave .srt: disk full")
        self.assertTrue(window.file_saved.isHidden())
        self.assertIn("disk full", window.file_status.text())

    def test_a_status_line_that_shows_itself_stays_in_its_form(self):
        """A spanning row that started out empty is not pinned hidden: once
        it has something to say it is laid out in its row, not drawn loose
        over the card's border."""
        window = self.window(self.config(assistant_provider="claude"))
        found = window.assistant_found
        self.assertTrue(found.text())
        self.assertFalse(found.isHidden())
        with mock.patch.object(settings_ui.shutil, "which", return_value="/usr/bin/claude"):
            window._refresh_assistant_status()
        self.assertEqual(found.text(), "Claude Code is installed.")
        self.assertFalse(found.sign.isHidden())
        self.assertEqual(found.line.toolTip(), "/usr/bin/claude")
        # Right under the box it is about, in the same column.
        self.assertIs(found.parentWidget(), window.assistant_provider.parentWidget())
        window._select_data(window.assistant_provider, "openrouter")
        self.assertTrue(found.isHidden())
        # A chat provider's "runs no commands here" is its tooltip, not a line.
        self.assertIn("no local command execution", window.assistant_provider.toolTip())

    def test_a_key_waiting_for_install_is_not_an_edit(self):
        """A combination that is saved and only missing from the desktop is
        Install's to finish: Apply has nothing to say about it."""
        window = self.window(self.config(pause_shortcut="Ctrl+Alt+P"))
        box = window._shortcut_rows["pause"][0]
        with mock.patch.object(settings_ui.hotkey, "installs_shortcuts", return_value=True), \
                mock.patch.object(settings_ui.hotkey, "shortcut_status", return_value=""):
            window._refresh_shortcut_status("pause")
            self.assertEqual(window._shortcut_rows["pause"][1].objectName(), "warning")
            self.assertFalse(window.apply_button.isEnabled())
            window.audio_cues.toggle()
            self.assertTrue(window.apply_button.isEnabled())
            window.audio_cues.toggle()
            self.assertFalse(window.apply_button.isEnabled())
            # A new one is an edit like any other.
            box.setCurrentText("Ctrl+Alt+O")
            self.assertTrue(window.apply_button.isEnabled())

    def test_a_key_taken_away_is_an_edit(self):
        window = self.window(self.config(shortcut="Ctrl+Space"))
        with mock.patch.object(settings_ui.hotkey, "installs_shortcuts", return_value=True), \
                mock.patch.object(settings_ui.hotkey, "shortcut_status", return_value=""):
            window._shortcut_rows["toggle"][0].setCurrentText("")
            self.assertTrue(window.apply_button.isEnabled())

    def test_every_page_name_fits_the_sidebar(self):
        for language in ("en", "tr"):
            with self.subTest(language=language):
                window = self.window(self.config(language=language))
                window.resize(940, 700)
                window.show()
                for _ in range(3):
                    _app.processEvents()
                self.assertLessEqual(window.nav.sizeHintForColumn(0),
                                     window.nav.viewport().width())
                window.close()

    def test_one_label_column_for_every_page(self):
        window = self.window(self.config())
        widths = {label.minimumWidth()
                  for name in window.page_index
                  for form in window.tabs.widget(window.page_index[name]).widget().findChildren(
                      settings_ui.QFormLayout)
                  for row in range(form.rowCount())
                  for item in [form.itemAt(row, settings_ui.QFormLayout.ItemRole.LabelRole)]
                  if item is not None and isinstance(item.widget(), settings_ui.QLabel)
                  for label in [item.widget()]}
        self.assertEqual(len(widths), 1)

    def test_every_field_ends_at_one_edge_but_the_numbers(self):
        window = self.window(self.config())
        window.resize(820, 800)
        window.show()

        def right(box):
            return box.mapTo(window, box.rect().topRight()).x()
        for page, boxes in (("general", (window.ui_language, window.theme_choice)),
                            ("recording", (window.mic, window.language, window.corner))):
            window.show_page(page)
            for _ in range(5):
                _app.processEvents()
            self.assertEqual(len({right(box) for box in boxes}), 1)
        numbers = {box.width() for box in window.tabs.findChildren(QSpinBox)}
        self.assertEqual(len(numbers), 1)
        self.assertLess(numbers.pop(), window.mic.width())

    def test_the_shortcut_boxes_end_at_one_edge(self):
        window = self.window(self.config(pause_shortcut="Ctrl+Alt+P"))
        window.resize(720, 640)
        window.show_page("shortcuts")
        window.show()
        for _ in range(5):
            _app.processEvents()
        self.assertEqual(len({box.mapTo(window, box.rect().topRight()).x()
                              for box, _status, _missing in window._shortcut_rows.values()}), 1)

    def test_opening_the_window_wide_leaves_the_instructions_folded(self):
        window = self.window(self.config())
        window.resize(1440, 900)
        window.show_page("editing")
        window.show()
        for _ in range(5):
            _app.processEvents()
        disclosure = window.prompt_stack.currentWidget().disclosure
        self.assertFalse(disclosure.expanded())
        disclosure.set_expanded(True)
        for width in (820, 1440):
            window.resize(width, 900)
            for _ in range(5):
                _app.processEvents()
            self.assertTrue(disclosure.expanded())

    def test_the_models_on_this_computer_stand_beside_speech_to_text(self):
        window = self.window(self.config(transcribe_provider="openrouter",
                                         cleanup_provider="openrouter"))
        self.assertEqual(len(window._model_columns.rows), 1)
        window._select_data(window.transcribe_provider, "local")
        self.assertEqual(window._model_columns.rows[0], (window._stt_box, window.local_box))
        self.assertFalse(window.local_box.isHidden())
        window._select_data(window.transcribe_provider, "openrouter")
        self.assertEqual(len(window._model_columns.rows), 1)
        self.assertTrue(window.local_box.isHidden())

    def test_the_model_list_is_fetched_from_either_page_that_uses_it(self):
        window = self.window(self.config(openrouter_api_key="sk-or-test"))
        for button, line, other in (
                (window.meeting_refresh, window.meeting_models_label, window.models_label),
                (window.refresh_models, window.models_label, window.meeting_models_label)):
            line.set()
            other.set()
            with mock.patch.object(settings_ui.SettingsWindow, "_load_models",
                                   REAL_LOAD_MODELS), \
                    mock.patch.object(settings_ui.threading, "Thread"):
                button.click()
            self.assertFalse(window.refresh_models.isEnabled())
            self.assertFalse(window.meeting_refresh.isEnabled())
            window._on_models_loaded(["a/one", "b/two"], "")
            self.assertTrue(button.isEnabled())
            # What came of it is said beside the button that asked.
            self.assertIn("2", line.text())
            self.assertEqual(other.text(), "")
        self.assertGreaterEqual(window.meeting_model.findText("b/two"), 0)
        window._select_data(window.meeting_provider, "claude")
        self.assertTrue(window.meeting_refresh.isHidden()
                        or window.meeting_model_row.isHidden())

    def test_the_graphics_card_is_under_advanced_for_both_local_models(self):
        window = self.window(self.config(transcribe_provider="local", cleanup_provider="local"))
        for disclosure, option in ((window.local_advanced, window.local_device),
                                   (window.cleanup_advanced, window.local_llm_gpu)):
            self.assertTrue(disclosure.content.isAncestorOf(option))
            self.assertTrue(option.isVisibleTo(disclosure.content))
        window._select_data(window.cleanup_provider, "openrouter")
        self.assertFalse(window.local_llm_gpu.isVisibleTo(window.cleanup_advanced.content))

    def test_the_unsaved_line_is_whole_beside_the_buttons_of_a_small_window(self):
        window = self.window(self.config())
        window.resize(720, 640)
        window.show()
        i18n.set_language("tr")
        self.addCleanup(i18n.set_language, "en")
        window.audio_cues.toggle()
        for _ in range(5):
            _app.processEvents()
        label = window.dirty_label
        self.assertEqual(label.text(), "Kaydedilmemiş değişiklik var")
        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        longest = max(label.text().split(), key=len)
        self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(longest))

    def test_a_link_to_shortcuts_says_whether_a_key_is_set(self):
        """One link for each of its two keys, in the same words everywhere."""
        window = self.window(self.config(assistant_shortcut="Ctrl+Alt+A"))
        page = window.tabs.widget(window.page_index["assistant"])
        links = {button.text() for button in page.findChildren(settings_ui.QPushButton)
                 if button.toolTip() == "Opens the Shortcuts page."}
        self.assertEqual(links, {"Change", "Assign shortcut"})
        window._shortcut_rows["ask"][0].setCurrentText("")
        self.assertEqual(window._shortcut_summaries["ask"].link.text(), "Assign shortcut")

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
        self.assertEqual((item.data(widgets.BODY_ROLE), item.data(widgets.META_ROLE)),
                         ("Teo", "teo"))
        self.assertEqual(item.toolTip(), "teo → Teo")
        self.assertFalse(editor.heads.isHidden())
        self.assertIsNone(item.data(widgets.LETTER_ROLE))
        delegate = editor.list.itemDelegate()
        self.assertFalse(delegate.badges)
        self.assertLessEqual(editor.list.sizeHintForRow(0), 44)
        edge, row = 2 * editor.list.frameWidth(), editor.list.sizeHintForRow(0)
        for index in range(9):
            editor._entries.append(dictionary.entry(f"w{index}", "", dictionary.MANUAL))
        editor._show()
        editor._fit()
        # As tall as its rows, and past ten of them half a row more.
        self.assertEqual(editor.list.count(), editor.MAX_ROWS)
        self.assertEqual(editor.list.height(), edge + 10 * row)
        for index in range(9, 15):
            editor._entries.append(dictionary.entry(f"w{index}", "", dictionary.MANUAL))
        editor._show()
        editor._fit()
        self.assertEqual(editor.list.height(), edge + 10 * row + row // 2)

    def test_the_dictionary_grows_with_the_window(self):
        from dikte import dictionary
        editor = profiles_ui.DictionaryEditor()
        editor.load(self.config())
        editor._entries = [dictionary.entry(f"w{index}", "", dictionary.MANUAL)
                           for index in range(30)]
        editor._show()
        area = QScrollArea()
        self.addCleanup(area.deleteLater)
        area.setWidgetResizable(True)
        area.setWidget(editor)
        area.resize(700, 300)
        area.show()
        heights = []
        for height in (300, 600, 1400):
            area.resize(700, height)
            for _ in range(5):
                QApplication.processEvents()
            heights.append(editor.list.height())
        row, edge = editor.list.sizeHintForRow(0), 2 * editor.list.frameWidth()
        self.assertEqual(heights[0], edge + 5 * row + row // 2)
        self.assertEqual(heights[2], edge + 10 * row + row // 2)
        self.assertTrue(heights[0] < heights[1] <= heights[2])
        # The last row half in sight lies under the fade.
        self.assertTrue(editor.fades.edges[1].isVisible())

    def test_the_entry_dialog_puts_cancel_before_save(self):
        dialog = profiles_ui.EntryDialog(None, "teo", "Teo")
        self.addCleanup(dialog.deleteLater)
        row = dialog.button_row
        buttons = [row.itemAt(i).widget() for i in range(row.count())
                   if row.itemAt(i).widget() is not None]
        self.assertEqual(buttons[-2:], [dialog.cancel_button, dialog.save_button])
        self.assertEqual(dialog.save_button.objectName(), "primary")

    def test_the_entry_dialog_uses_the_words_of_the_list(self):
        def dialog(*record):
            made = profiles_ui.EntryDialog(None, *record)
            self.addCleanup(made.deleteLater)
            return made
        # The word as it should be written first, then what is heard for it.
        edited = dialog("klod kod", "Claude Code")
        self.assertEqual((edited.word.text(), edited.heard.text()), ("Claude Code", "klod kod"))
        self.assertEqual(edited.record(), ("klod kod", "Claude Code"))
        edited.heard.setText("klot kod")
        self.assertEqual(edited.record(), ("klot kod", "Claude Code"))
        edited.heard.clear()
        self.assertEqual(edited.record(), ("Claude Code", ""))
        plain = dialog("Kubernetes", "")
        self.assertEqual((plain.word.text(), plain.heard.text()), ("Kubernetes", ""))
        # Opened and saved, a record stays exactly as it was stored.
        self.assertEqual(dialog("PR", "PR").record(), ("PR", "PR"))
        blank = dialog()
        blank.word.setText("  ")
        blank.heard.setText("klod")
        self.assertEqual(blank.record(), ("klod", ""))

    def test_a_length_of_time_is_said_in_minutes(self):
        box = widgets.DurationBox()
        self.addCleanup(box.deleteLater)
        box.setRange(10, 3600)
        for seconds, words in ((300, "5 min"), (90, "1 min 30 s"), (45, "45 s")):
            box.setValue(seconds)
            self.assertEqual(box.text(), words)
            self.assertEqual(box.valueFromText(words), seconds)
        for start, steps, end in ((300, 1, 360), (300, -1, 240), (90, 1, 120), (90, -1, 60),
                                  (60, -1, 45), (45, 1, 60), (15, -1, 10), (3600, 1, 3600)):
            box.setValue(start)
            box.stepBy(steps)
            self.assertEqual(box.value(), end, (start, steps))
        # A bare number is minutes, as the box shows it; more than fits waits.
        self.assertEqual(box.valueFromText("7"), 420)
        acceptable = QValidator.State.Acceptable
        self.assertEqual(box.validate("7", 1)[0], acceptable)
        for unfinished in ("", "400", "5 x"):
            self.assertNotEqual(box.validate(unfinished, 0)[0], acceptable)
        i18n.set_language("tr")
        self.addCleanup(i18n.set_language, "en")
        box.setValue(90)
        self.assertEqual(box.text(), "1 dk 30 sn")
        self.assertEqual(box.valueFromText("2 dk 5 sn"), 125)
        self.assertEqual(box.valueFromText("1 dk 30"), 90)
        self.assertEqual(box.valueFromText("1,5 dakika"), 90)

    def test_a_length_of_time_typed_another_way_is_read_as_meant(self):
        box = widgets.DurationBox()
        self.addCleanup(box.deleteLater)
        box.setRange(10, 3600)
        box.setValue(300)
        for typed, seconds in (("1 min 30", 90), ("1.5", 90), ("1.5 min", 90), ("0.5", 30),
                               ("2 minutes", 120), ("30 sec", 30), ("5 30", 330)):
            self.assertEqual(box.validate(typed, 0)[0], QValidator.State.Acceptable, typed)
            self.assertEqual(box.valueFromText(typed), seconds, typed)
        for typed in ("1 min 2 min", "30 s 1 min", "1 min 30 s 5", "9" * 5000):
            self.assertEqual(box.validate(typed, 0)[0], QValidator.State.Intermediate, typed[:20])
            self.assertEqual(box.valueFromText(typed), 300, typed[:20])

    def test_a_length_that_cannot_be_read_leaves_the_one_before(self):
        box = widgets.DurationBox()
        self.addCleanup(box.deleteLater)
        box.setRange(15, 3600)
        def type_in(words):
            """A key at a time; QTest has no key for a Turkish capital."""
            box.lineEdit().selectAll()
            for letter in words:
                box.lineEdit().insert(letter)

        for typed, seconds in (("30 SAN\u0130YE", 30), ("2 DAK\u0130KA", 120), ("45 sc", 300),
                               ("1:30", 300), ("words", 300), ("90", 3600), ("5 s", 15),
                               ("7", 420)):
            with self.subTest(typed=typed):
                box.setValue(300)
                type_in(typed)
                box.interpretText()
                self.assertEqual(box.value(), seconds)
                self.assertEqual(box.text(), box.textFromValue(seconds))
        # An arrow goes on from what is typed, not from its first digits.
        for typed, seconds in (("30 x", 360), ("90", 3600), ("7", 480)):
            box.setValue(300)
            type_in(typed)
            box.stepBy(1)
            self.assertEqual(box.value(), seconds, typed)
        box.setValue(300)
        # The same by leaving the field with Enter, twice in a row.
        for typed, seconds in (("8", 480), ("8 x", 480)):
            type_in(typed)
            QTest.keyClick(box, Qt.Key.Key_Return)
            self.assertEqual(box.value(), seconds, typed)

    def test_text_from_elsewhere_is_never_markup_in_a_tooltip(self):
        name = '<img src="//host/x.png">talk.m4a'
        notice = widgets.Notice("Saved.", name)
        chip = widgets.Chip("x", name)
        file = widgets.FileName(name)
        for part in (notice, notice.label, chip, file):
            self.addCleanup(part.deleteLater)
            self.assertNotIn("<img", part.toolTip())
            self.assertIn("&lt;img", part.toolTip())
        self.assertEqual(widgets.plain_tip("a & b\nc"), "a & b\nc")
        self.assertEqual(widgets.plain_tip(None), "")

    def test_a_stack_of_sections_is_never_a_window_of_its_own(self):
        parts = [settings_ui.QLabel(word) for word in ("one", "two", "three")]
        columns = widgets.Columns([(parts[0], parts[1:])])
        self.addCleanup(columns.deleteLater)
        for stack in columns._stacks:
            self.assertIs(stack.parentWidget(), columns)
        for wide in (True, False, True):
            columns._arrange(wide)
        self.assertEqual(columns._stacks[0].layout().count(), 2)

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

    def test_a_page_is_one_column_and_the_footer_ends_where_it_does(self):
        window = self.window(self.config())
        window.show()
        for width in (940, 1440):
            window.resize(width, 740)
            for page, *_ in settings_ui.PAGES:
                window.show_page(page)
                for _ in range(5):
                    _app.processEvents()
                body = window.tabs.currentWidget().widget()
                margins = body.layout().contentsMargins()
                inside = body.rect().marginsRemoved(margins)
                with self.subTest(page=page, width=width):
                    self.assertLessEqual(inside.width(), 760)
                    left = body.mapTo(window, inside.topLeft()).x()
                    right = body.mapTo(window, inside.topRight()).x()
                    button = window.apply_button
                    self.assertAlmostEqual(
                        button.mapTo(window, button.rect().topRight()).x(), right, delta=1)
                    bar = window.footer_bar.parentWidget()
                    words = window.footer_bar.contentsRect().left() + bar.mapTo(
                        window, bar.rect().topLeft()).x()
                    self.assertAlmostEqual(words, left, delta=1)

    def test_change_leads_to_the_model_box_of_that_job(self):
        window = self.window(self.config(cleanup_enabled=True, cleanup_provider="openrouter",
                                         assistant_provider="claude"))
        window.show()
        self.assertIs(window._model_boxes["cleanup"], window.cleanup_model)
        models = window.tabs.widget(window.page_index["api"])
        changes = [button for button in models.findChildren(settings_ui.QPushButton)
                   if button.text() == "Change"]
        jobs = ("cleanup", "minutes", "assistant")
        self.assertEqual(len(changes), len(jobs))
        for button, job, page in zip(changes, jobs, ("editing", "meeting", "assistant")):
            with self.subTest(job=job):
                button.click()
                _app.processEvents()
                self.assertEqual(window.current_page(), page)
                self.assertTrue(window._model_boxes[job].isVisible())
                self.assertIs(window.focusWidget(), window._model_boxes[job])
        window.cleanup_enabled.setChecked(False)
        self.assertIs(window._model_boxes["cleanup"], window.cleanup_enabled)

    def test_a_key_is_tested_only_when_there_is_one(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("OPENAI_API_KEY", None)
            window = self.window(self.config(openai_api_key=""))
            button = window._testers["openai"][0]
            self.assertFalse(button.isEnabled())
            window._key_fields["openai"].setText("typed")
            self.assertTrue(button.isEnabled())
            window._testing.add("openai")
            window._sync_test("openai")
            self.assertFalse(button.isEnabled())
            window._key_fields["openai"].clear()
            window._on_test_done("openai", True, "fine")
            self.assertFalse(button.isEnabled())
            os.environ["OPENAI_API_KEY"] = "from the environment"
            window._sync_test("openai")
            self.assertTrue(button.isEnabled())

    def test_the_place_of_the_test_leads_to_a_key_while_there_is_none(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("OPENAI_API_KEY", None)
            window = self.window(self.config(openai_api_key=""))
            test, get = window._testers["openai"][0], window._key_links["openai"]
            self.assertEqual((test.isHidden(), get.isHidden()), (True, False))
            with mock.patch.object(settings_ui.QDesktopServices, "openUrl") as opened:
                get.click()
            self.assertEqual(opened.call_args[0][0].toString(), settings_ui.KEY_PAGES["openai"])
            window._key_fields["openai"].setText("typed")
            self.assertEqual((test.isHidden(), get.isHidden()), (False, True))

    def test_an_assistant_without_limits_says_so_only_while_chosen(self):
        window = self.window(self.config())
        for box in (window.assistant_permission, window.assistant_codex_sandbox):
            line = box.parentWidget().findChild(widgets.StatusLine)
            free = next(value for value in settings_ui.UNRESTRICTED if box.findData(value) >= 0)
            box.setCurrentIndex(box.findData(free))
            self.assertEqual(box.currentText(), "Unrestricted access")
            self.assertIn("without asking", line.text())
            box.setCurrentIndex(1 if box.currentIndex() != 1 else 0)
            self.assertEqual(line.text(), "")


class SearchMarks(DikteTest):
    def test_a_search_finds_what_it_marks(self):
        for needle, text, words in (
                ("istanbul", "Yarın İSTANBUL'da", ["İSTANBUL"]),
                ("ISPARTA", "ısparta gülü", ["ısparta"]),
                ("an", "Ankara'dan", ["An", "an"]),
                ("fatura", "Selam", []), ("", "Selam", [])):
            with self.subTest(needle=needle):
                self.assertEqual([text[a:b] for a, b in widgets.found(needle, text)], words)


class Words(DikteTest):
    """How a model, a length and a time are said."""

    def test_a_hosted_model_is_called_by_its_name(self):
        for model, name in (("google/gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite"),
                            ("openai/whisper-1", "Whisper 1"), ("sonnet", "Claude Sonnet"),
                            ("gpt-4o-transcribe", "GPT-4o Transcribe"),
                            ("whisper-large-v3-turbo", "Whisper Large v3 Turbo"),
                            ("Codex's own default", "Codex's own default"), ("", ""), (None, "")):
            with self.subTest(model=model):
                self.assertEqual(widgets.model_label(model), name)

    def test_a_length_is_written_one_way_everywhere(self):
        self.assertEqual([widgets.clock(seconds) for seconds in (0, 12, 65, 754, 3723)],
                         ["0:00", "0:12", "1:05", "12:34", "1:02:03"])

    def test_an_older_time_keeps_its_clock(self):
        now = datetime.datetime(2026, 11, 12, 11, 0)
        for stamp, words in (("2026-11-12 10:44:00", "10:44"),
                             ("2026-11-11 14:32:00", "Yesterday 14:32"),
                             ("2026-11-03 14:32:00", "3 Nov 14:32"),
                             ("2025-11-03 14:32:00", "3 Nov 2025 14:32"), ("soon", "soon")):
            with self.subTest(stamp=stamp):
                self.assertEqual(widgets.short_time(stamp, now), words)
        self.assertEqual(widgets.day_time("2026-11-12 10:44:00", now), "Today 10:44")


class ThemeIcons(DikteTest):
    def test_the_arrows_and_the_tick_are_drawn_in_each_themes_colours(self):
        for name in theme.PALETTES:
            colors, sheet = theme.palette(name), theme.stylesheet(name, 10)
            for icon, role in (("chevron-down", "muted"), ("chevron-up", "muted"),
                               ("check", "accent_text"), ("tick", "text"),
                               ("chevron-down-off", "disabled_text")):
                with self.subTest(theme=name, icon=icon):
                    path = re.search(rf'url\("([^"]*/{icon}[^"/]*\.svg)"\)', sheet).group(1)
                    with open(path, encoding="utf-8") as file:
                        self.assertIn(colors[role].lower(), file.read().lower())


class FieldParts(DikteTest):
    def shown(self, widget, width, height=60):
        self.addCleanup(widget.deleteLater)
        widget.resize(width, height)
        widget.show()
        self.addCleanup(widget.hide)
        for _ in range(5):
            QApplication.processEvents()
        return widget

    def test_buttons_go_under_a_field_they_would_squeeze(self):
        field, add, read = QLineEdit(), QPushButton("Add"), QPushButton("From tab")
        row = self.shown(widgets.FieldRow(field, add, read), 600)
        self.assertFalse(row.under())
        self.assertEqual(add.geometry().center().y() // 4, field.geometry().center().y() // 4)
        row.resize(260, 90)
        for _ in range(5):
            QApplication.processEvents()
        self.assertTrue(row.under())
        self.assertGreater(add.y(), field.geometry().bottom())
        self.assertGreater(field.width(), 240)

    def test_the_cross_in_a_search_box_is_there_while_it_can_clear_something(self):
        field = QLineEdit()
        self.addCleanup(field.deleteLater)
        cross = widgets.clearable(field, "Clear search")
        self.assertFalse(cross.isVisible())
        field.setText("words")
        self.assertTrue(cross.isVisible())
        cross.trigger()
        self.assertEqual(field.text(), "")
        self.assertFalse(cross.isVisible())

    def test_a_tall_drop_zone_centres_what_it_holds(self):
        button = QPushButton("Choose file")
        zone = self.shown(widgets.DropZone("Drop a file here", button), 300, 500)
        zone.set_tall(True)
        for _ in range(5):
            QApplication.processEvents()
        self.assertGreater(button.y(), zone.title.geometry().bottom())
        for part in (zone.badge, button):
            self.assertAlmostEqual(part.geometry().center().x(), zone.rect().center().x(), delta=1)
        # A target of one size, not one that swallows the column.
        self.assertEqual(zone.height(), zone.TALL)
        # With a file in it, one row: the badge, the name and the button.
        zone.set_loaded(True)
        for _ in range(5):
            QApplication.processEvents()
        self.assertLess(zone.sizeHint().height(), 80)
        self.assertAlmostEqual(button.geometry().center().y(),
                               zone.badge.geometry().center().y(), delta=2)
        self.assertGreater(button.x(), zone.title.geometry().right())
        zone.set_loaded(False)
        self.assertEqual(zone.minimumHeight(), zone.TALL)
        zone.set_tall(False)
        self.assertEqual(zone.minimumHeight(), 0)
        self.assertLessEqual(zone.maximumHeight(), 180)


    def test_a_page_keeps_its_width_when_the_scroll_bar_comes(self):
        inside = QWidget()
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(inside)
        theme.apply(area)
        widgets.SteadyBar(area)
        self.shown(area, 400, 300)
        widths = []
        for height in (100, 900, 100):
            inside.setMinimumHeight(height)
            for _ in range(5):
                QApplication.processEvents()
            self.assertEqual(area.verticalScrollBar().isVisible(), height > 300)
            widths.append(inside.width())
        self.assertEqual(widths, widths[:1] * 3)

    def test_a_paused_meter_is_flat_whatever_came_before(self):
        meter = self.shown(widgets.LevelMeter(), 300, 26)
        shots = {}
        for role in ("rec", "warn"):
            meter.set_role(role)
            shots[role] = []
            for level in (0.0, 0.8):
                meter.set_levels([level] * 22)
                shots[role].append(meter.grab().toImage())
        self.assertNotEqual(*shots["rec"])
        self.assertEqual(*shots["warn"])

    def test_a_model_box_shows_the_name_and_keeps_the_id(self):
        box = QComboBox()
        box.setEditable(True)
        box.addItems(["google/gemini-3.5-flash-lite", "my-own"])
        names = widgets.ModelNames(box)
        self.shown(box, 300)
        self.assertEqual(names.name(), "Gemini 3.5 Flash Lite")
        self.assertEqual(box.currentText(), "google/gemini-3.5-flash-lite")
        # Typing works on what is sent.
        QTest.keyClick(box.lineEdit(), Qt.Key.Key_End)
        self.assertEqual(names.name(), "")
        QTest.keyClicks(box.lineEdit(), "-2")
        self.assertEqual(box.currentText(), "google/gemini-3.5-flash-lite-2")
        box.setCurrentIndex(0)
        box.activated.emit(0)
        self.assertEqual(names.name(), "Gemini 3.5 Flash Lite")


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

    def test_the_sections_can_be_paired_another_way(self):
        a, b, c = self.sections(4, 1, 1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.addCleanup(area.deleteLater)
        columns = widgets.Columns([(a, [b, c])])
        area.setWidget(columns)
        area.resize(1200, 900)
        area.show()
        self.addCleanup(area.hide)

        def left_top(box):
            for _ in range(5):
                QApplication.processEvents()
            spot = box.mapTo(columns, QPoint(0, 0))
            return spot.x(), spot.y()
        self.assertEqual(left_top(b)[0], left_top(c)[0])
        columns.set_rows([(a, b), (c,)])
        self.assertTrue(columns.wide)
        self.assertEqual(left_top(a)[1], left_top(b)[1])
        self.assertEqual(left_top(c)[0], left_top(a)[0])
        self.assertTrue(all(box.isVisible() for box in (a, b, c)))

    def test_one_column_may_part_what_two_columns_stack(self):
        a, b, c, d = self.sections(4, 1, 1, 2)
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.addCleanup(area.deleteLater)
        columns = widgets.Columns([(a, [b, c]), (d,)], order=[a, b, d, c])
        area.setWidget(columns)
        area.show()
        self.addCleanup(area.hide)

        def top(box):
            return box.mapTo(columns, QPoint(0, 0)).y()
        for width in (500, 1200, 500, 1200):
            with self.subTest(width=width):
                area.resize(width, 900)
                for _ in range(8):
                    QApplication.processEvents()
                self.assertEqual(columns.wide, width == 1200)
                order = (b, c, d) if columns.wide else (a, b, d, c)
                self.assertEqual([top(box) for box in order], sorted(top(box) for box in order))
                self.assertTrue(all(box.isVisible() for box in (a, b, c, d)))
                self.assertEqual(top(a) == top(b), columns.wide)


class ClosedCombo(DikteTest):
    def test_a_text_in_parts_loses_whole_parts(self):
        metrics = QLabel().fontMetrics()
        text = widgets.meta_line("Whisper Large v3 Turbo", "downloaded", "recommended")
        whole = metrics.horizontalAdvance(text)
        fitted = widgets.ElidedCombo.fitted
        self.assertEqual(fitted(text, metrics, whole + 2), text)
        self.assertEqual(fitted(text, metrics, whole - 4),
                         widgets.meta_line("Whisper Large v3 Turbo", "downloaded"))
        name = metrics.horizontalAdvance("Whisper Large v3 Turbo")
        self.assertEqual(fitted(text, metrics, name + 2), "Whisper Large v3 Turbo")
        self.assertTrue(fitted(text, metrics, name - 10).endswith("\u2026"))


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


class PressedKeys(unittest.TestCase):
    """What a combination pressed in a shortcut box is written down as."""

    def test_the_words_dikte_stores(self):
        held, key = Qt.KeyboardModifier, Qt.Key
        control, alt = held.ControlModifier, held.AltModifier
        for pressed, modifiers, mac, words in (
                (key.Key_Space, control | alt, False, "Ctrl+Alt+Space"),
                (key.Key_P, held.MetaModifier | held.ShiftModifier, False, "Meta+Shift+P"),
                (key.Key_F9, held.NoModifier, False, "F9"),
                (key.Key_P, control | alt, True, "Cmd+Option+P"),
                # Typing, or a combination that is not finished.
                (key.Key_P, held.NoModifier, False, ""),
                (key.Key_P, held.ShiftModifier, False, ""),
                (key.Key_Control, control, False, "")):
            with self.subTest(words=words, mac=mac):
                self.assertEqual(widgets.KeyRecorder.words(pressed, modifiers, mac), words)
