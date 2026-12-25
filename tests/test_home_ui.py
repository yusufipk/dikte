"""Native workspace navigation, capture boundaries and persisted results."""

import datetime
import itertools
import os
import time
from types import SimpleNamespace
from unittest import mock

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt
from PyQt6.QtGui import QFocusEvent, QFont, QFontMetrics
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QLabel, QLineEdit, QMessageBox, QPushButton,
    QStyleOptionViewItem,
)

from dikte import config as cfg, home_ui, i18n, meeting, theme, widgets
from dikte.app import Dikte
from tests import test_ui
from tests.support import DikteTest

MINUTES = "## Summary\n\nThe release date stays."
TRANSCRIPT = "[00:04] Ada: Shall we start?\n[00:11] Team: Yes, go ahead."


class HomeFixture(DikteTest):
    """A home window over a settings window and a stand-in controller."""

    GRAPHICS = ""

    def setUp(self):
        super().setUp()
        self.fixture = test_ui.Settings("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conf = self.fixture.config(transcribe_provider="openai", openai_api_key="test",
                                        cleanup_enabled=False)
        self.settings = self.fixture.window(self.conf)
        self.controller = SimpleNamespace(
            conf=self.conf, state="idle", ask_state="idle", meeting_state="idle",
            meeting_message="", home_messages={}, recording=False, paused=False,
            paste_override={}, open_settings=mock.Mock(), reset_conversation=mock.Mock(),
            _recorded_seconds=lambda: 65, meeting_elapsed=SimpleNamespace(elapsed=lambda: 90000),
        )
        for name in ("start", "stop", "start_ask", "stop_ask", "_toggle_pause", "_cancel",
                     "_start_over", "cancel_ask", "_toggle_meeting", "cancel_meeting",
                     "stop_transcription"):
            setattr(self.controller, name, mock.Mock())
        # Which way to set up comes first follows from the graphics card, so
        # the tests say which one there is instead of asking this computer.
        card = mock.patch.object(home_ui.ggml, "accelerator", return_value=self.GRAPHICS)
        card.start()
        self.addCleanup(card.stop)
        self.window = home_ui.HomeWindow(self.controller, self.settings)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.window.show()
        QApplication.processEvents()

    def settle(self, times=5):
        """Layouts that fit themselves after others have, run to the end."""
        for _ in range(times):
            QApplication.processEvents()

    def save_meeting(self, title="Release planning", base="20261111-140000"):
        cfg.MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
        row = {"base": base, "ts": "2026-11-11 14:00:00", "duration": 2220,
               "title": title, "status": "done"}
        cfg.save_meeting(row)
        cfg.meeting_paths(base)[0].write_text(meeting.build_document(
            title, row["ts"], row["duration"], MINUTES, TRANSCRIPT), encoding="utf-8")
        return row


class Home(HomeFixture):
    def test_empty_gateway_model_is_not_called_a_custom_server_default(self):
        conf = self.fixture.config(cleanup_provider="groq", cleanup_groq_model="", cleanup_enabled=True)
        location = home_ui.processing_locations(conf)
        self.assertNotIn("Custom server default model", location)
        conf["cleanup_custom_preset"] = "other"
        self.assertIn("Custom server default model", home_ui.processing_locations(conf))

    def test_daily_tasks_are_reachable_outside_configuration(self):
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "An entry"})
        self.save_meeting()
        for mode in ("dictation", "file", "meeting", "ask", "history"):
            self.window.show_mode(mode)
            QApplication.processEvents()
            self.assertEqual(self.window.pages.currentWidget(), self.window.mode_pages[mode])
        self.window.show_mode("meeting")
        self.assertTrue(self.settings.minutes_view.isVisible())
        self.window.show_mode("history")
        self.assertTrue(self.settings.history.isVisible())
        self.assertEqual(self.settings.tabs.count(), 8)
        self.assertFalse(self.settings.tabs.tabBar().isVisible())

    def test_native_chrome_and_capture_geometry(self):
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertEqual(self.window.capture_button.width(), self.window.capture_button.height())
        self.assertGreaterEqual(self.window.capture_button.height(), 100)

    def test_theme_preview_discard_and_save_keep_runtime_separate(self):
        self.assertEqual(self.conf["theme"], "nord")
        self.settings.theme_choice.setCurrentIndex(self.settings.theme_choice.findData("light"))
        self.assertEqual(self.conf["theme"], "nord")
        self.assertIn("#FFFFFF", self.settings.styleSheet())
        self.assertNotEqual(self.window.styleSheet(), self.settings.styleSheet())
        self.settings._discard_changes()
        self.assertEqual(self.settings.theme_choice.currentData(), "nord")
        self.settings.theme_choice.setCurrentIndex(self.settings.theme_choice.findData("dracula"))
        self.settings._save()
        self.assertEqual(cfg.Config()["theme"], "dracula")
        self.assertEqual(self.window._theme_name, "dracula")
        self.assertIn("#282A36", self.window.styleSheet())

    def test_theme_colors_are_per_overlay_and_unknown_name_falls_back(self):
        from dikte import overlay, theme
        dark = overlay.Overlay(theme_name="dark")
        light = overlay.Overlay(theme_name="light")
        self.addCleanup(dark.deleteLater)
        self.addCleanup(light.deleteLater)
        self.assertEqual(light.colors["base"].name(), "#ffffff")
        self.assertEqual(dark.colors["base"].name(), "#101010")
        dark.set_theme("dracula")
        self.assertEqual(light.colors["base"].name(), "#ffffff")
        self.assertEqual(theme.stylesheet("unknown"), theme.stylesheet("nord"))

    def test_wide_meeting_page_keeps_actions_compact(self):
        self.window.resize(900, 700)
        self.window.show_mode("meeting")
        QApplication.processEvents()
        self.assertLess(self.window.meeting_button.width(), 300)
        self.assertLessEqual(self.settings.minutes_view.width(), 680)

    def test_wide_windows_center_every_task_and_settings_page(self):
        """Dictation puts its recent entries beside it, and the list pages use
        the width for a list beside a reader, centred too. Settings pages are
        centred in their pane, every one of them starting at the same x."""
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "An entry"})
        cfg.append_history({"ts": "2026-11-08 11:00:00", "text": "The latest"})
        self.save_meeting()
        self.window.refresh_results()
        self.window.resize(1900, 1000)
        sides = {"dictation": self.window.recent_panel, "ask": self.window.ask_pane}
        for mode, area in self.window.mode_pages.items():
            self.window.show_mode(mode)
            QApplication.processEvents()
            with self.subTest(mode=mode):
                if mode == "file":
                    # One column at every width, the transcript under the file.
                    self.assertGreater(area.widget().width(), 1000)
                    self.assertFalse(self.settings.file_split.wide)
                elif mode in sides:
                    self.assertGreater(area.widget().width(), 1000)
                    self.assertFalse(sides[mode].isHidden())
                elif mode == "history":
                    # The list, and the reading pane taking the rest.
                    self.assertFalse(self.window.history_reader.isHidden())
                    self.assertGreater(self.settings.history.width()
                                       + self.window.history_reader.width(), 1000)
                else:
                    self.assertGreater(area.widget().width(), 1000)
                    self.assertTrue(self.settings.minutes_split.wide)
                self.assertAlmostEqual(area.widget().geometry().center().x(),
                                       area.viewport().rect().center().x(), delta=1)
        self.settings.resize(1900, 1000)
        self.settings.show()
        starts = set()
        for index in range(self.settings.tabs.count()):
            self.settings.tabs.setCurrentIndex(index)
            QApplication.processEvents()
            area = self.settings.tabs.widget(index)
            with self.subTest(settings=index):
                # Centred in the pane, so a capped page leaves no empty third.
                self.assertAlmostEqual(area.widget().geometry().center().x(),
                                       area.viewport().rect().center().x(), delta=1)
                self.assertLess(area.widget().width(), area.viewport().width())
                starts.add((area.widget().x(), area.widget().width()))
        self.assertEqual(len(starts), 1)

    def test_meeting_and_assistant_actions_share_one_row(self):
        self.save_meeting()
        cfg.append_history({"ts": "2026-11-08 10:00:00", "mode": "ask", "question": "First",
                            "text": "One"})
        self.window.refresh_results()
        self.window.resize(620, 760)
        for mode, labels in (
            # Open the folder and Delete are in the More menu beside Copy.
            ("meeting", ("Copy", "More")),
            ("ask", (self.window.ask_button.text(), "New")),
        ):
            self.window.show_mode(mode)
            QApplication.processEvents()
            page = self.window.mode_pages[mode]
            buttons = {b.text() or b.toolTip(): b for b in page.findChildren(QAbstractButton)
                       if b.isVisible()}
            positions = [buttons[label].mapTo(page, buttons[label].rect().center()).y()
                         for label in labels]
            with self.subTest(mode=mode):
                self.assertLessEqual(max(positions) - min(positions), 1)

    def test_empty_state_does_not_invent_a_transcript(self):
        self.assertEqual(self.window.latest_text.toPlainText(), "")
        self.assertFalse(self.window.copy_button.isEnabled())
        self.assertFalse(self.window.open_button.isEnabled())

    def test_a_translation_says_so_and_offers_the_original(self):
        cfg.append_history({"ts": "2026-10-17 10:00:00", "raw": "book it for Thursday",
                            "text": "Buch es für Donnerstag.", "profile": "Email",
                            "translate_to": "de", "translated": True})
        self.window.refresh_results()
        self.assertIn("Email", self.window.latest_time.text())
        self.assertIn("into German", self.window.latest_time.text())
        self.assertFalse(self.window.original_button.isHidden())
        self.window.original_button.click()
        self.assertEqual(QApplication.clipboard().text(), "book it for Thursday")
        self.window.show_mode("history")
        self.settings.history.item(0).setSelected(True)
        self.assertTrue(self.settings.history_original.isEnabled())

    def test_an_ordinary_result_has_no_original_button(self):
        cfg.append_history({"raw": "uh, hi", "text": "Hi."})
        self.window.refresh_results()
        self.assertTrue(self.window.original_button.isHidden())

    def test_history_is_one_list_the_width_of_the_page(self):
        """No reader beside or under the list: the list takes the page, the
        search runs over its whole width, and nothing is clipped, in English
        and Turkish at the owner's window size and at a narrow one."""
        from PyQt6.QtWidgets import QPlainTextEdit
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "One two three"})
        for language in ("en", "tr"):
            for width in (850, 460):
                with self.subTest(language=language, width=width):
                    i18n.set_language(language)
                    settings = self.fixture.window(self.conf)
                    window = home_ui.HomeWindow(self.controller, settings)
                    self.addCleanup(window.deleteLater)
                    self.addCleanup(window.close)
                    window.resize(width, 860)
                    window.show()
                    window.show_mode("history")
                    QApplication.processEvents()
                    page = window.mode_pages["history"]
                    self.assertFalse([box for box in page.findChildren(QPlainTextEdit)
                                      if box.isVisible()])
                    content = page.widget().width()
                    self.assertGreaterEqual(settings.history.width(), content - 2)
                    self.assertGreaterEqual(settings.history_search.width(),
                                            settings.history.width() - 2)
                    self.assertGreater(settings.history.height(), 500 if width == 850 else 250)
                    self.assertFalse(page.horizontalScrollBar().isVisible())

    def test_clearing_history_removes_the_latest_preview(self):
        cfg.append_history({"text": "Remove this preview"})
        self.window.refresh_results()
        self.window.show_mode("history")
        with mock.patch.object(self.settings, "_confirm", return_value=True):
            self.settings._clear_history()
        self.window.show_mode("dictation")
        self.assertEqual(self.window.latest_text.toPlainText(), "")
        self.assertFalse(self.window.copy_button.isEnabled())

    def test_missing_local_model_opens_setup_without_recording(self):
        self.conf["transcribe_provider"] = "local"
        self.window.refresh()
        # The question is over the setup tiles; the state title is empty.
        self.assertEqual(self.window.capture_status.text(), "")
        self.assertEqual(self.window.capture_status.accessibleName(), "Set up transcription")
        self.assertEqual(self.window.welcome.text(), "Where should your speech become text?")
        # What it is for stands under the question, with the key it will be.
        self.assertIn("to dictate in any program", self.window.welcome_hint.accessibleName())
        # The ways to set up, and no microphone that cannot work yet, nor
        # anything left over from a setup that is not there.
        self.assertFalse(self.window.setup_tile.isHidden())
        self.assertEqual([tile.title.text() for tile in self.window.setup_tiles],
                         ["Cloud service", "On this computer"])
        self.assertTrue(self.window.capture_row.isHidden())
        self.assertFalse(self.window.capture_button.isEnabled())
        self.assertTrue(self.window.latest_card.isHidden())
        self.assertTrue(self.window.footer.isHidden())
        self.window._capture()
        self.controller.start.assert_not_called()
        self.controller.open_settings.assert_called_once()
        self.assertEqual(self.settings.tabs.currentIndex(), self.settings.api_tab_index)
        self.assertEqual(self.controller.paste_override, {})

    def test_button_capture_never_automatically_pastes(self):
        def start():
            self.assertIs(self.controller.paste_override["dictation"], False)
            self.controller.state = "recording"
            self.controller.recording = True
        self.controller.start.side_effect = start
        self.window._capture()
        self.controller.start.assert_called_once()
        self.assertFalse(self.controller.paste_override["dictation"])
        self.assertIn("1:05", self.window.capture_status.text())
        self.assertTrue(self.window.pause_button.isVisible())
        self.window._capture()
        self.controller.stop.assert_called_once()

    def test_failed_capture_does_not_leak_a_paste_override(self):
        self.window._capture()
        self.assertEqual(self.controller.paste_override, {})

    def test_busy_capture_can_queue_but_does_not_steal_assistant_microphone(self):
        self.controller.state = "busy"
        self.window.refresh()
        self.assertTrue(self.window.again_button.isEnabled())
        self.controller.ask_state = "recording"
        self.controller.recording = True
        self.window.refresh()
        self.assertFalse(self.window.again_button.isEnabled())
        self.window._capture()
        self.controller.start.assert_not_called()

    def test_pause_cancel_and_failures_are_visible(self):
        self.controller.state = "recording"
        self.controller.recording = True
        self.controller.paused = True
        self.window.refresh()
        self.assertIn("Paused", self.window.capture_status.text())
        self.window._pause()
        self.controller._toggle_pause.assert_called_once()
        self.window._cancel_capture()
        self.controller._cancel.assert_called_once()
        self.controller.home_messages["dictation"] = "Microphone permission denied"
        self.window.refresh()
        self.assertIn("permission denied", self.window.capture_error.text())

    def test_real_latest_dictation_is_separate_from_assistant_answer(self):
        cfg.append_history({"ts": "2026-09-09 12:00:00", "text": "Actual transcript"})
        cfg.append_history({"mode": "ask", "text": "Actual answer"})
        self.window.refresh_results()
        self.assertEqual(self.window.latest_text.toPlainText(), "Actual transcript")
        self.assertIn("Actual answer", self.window.ask_thread.text())
        cursor = self.window.latest_text.textCursor()
        cursor.setPosition(3)
        self.window.latest_text.setTextCursor(cursor)
        self.window.refresh()
        self.window.refresh_results()
        self.assertEqual(self.window.latest_text.textCursor().position(), 3)
        cfg.clear_history()
        self.window.refresh_results()
        self.assertEqual(self.window.latest_text.toPlainText(), "")

    def test_processing_summary_uses_full_models_and_actual_acceleration(self):
        self.conf["transcribe_provider"] = "local"
        self.conf["local_model"] = "ggml-large-v3-turbo-q5_0.bin"
        self.conf["cleanup_enabled"] = True
        self.conf["cleanup_provider"] = "local"
        self.conf["local_llm_model"] = "gemma-3-4b-it-Q4_K_M.gguf"
        self.conf["local_gpu"] = True
        with mock.patch.object(home_ui.ggml, "state", return_value={
            "whisper": {"running": True, "backend": "CPU"},
            "llama": {"running": True, "backend": "Vulkan"},
        }):
            text = home_ui.processing_locations(self.conf)
        self.assertIn("ggml-large-v3-turbo-q5_0.bin (Local CPU)", text)
        self.assertIn("gemma-3-4b-it-Q4_K_M.gguf (Local GPU)", text)
        self.assertNotIn("API", text)
        with mock.patch.object(home_ui.ggml, "state", return_value={}):
            text = home_ui.processing_locations(self.conf)
        self.assertNotIn("GPU", text)
        self.assertIn("(Local)", text)
        self.assertIn(self.conf["meeting_model"], home_ui.processing_locations(self.conf, "meeting"))
        self.conf["assistant_cleanup"] = True
        self.conf["cleanup_provider"] = "gemini"
        self.conf["assistant_provider"] = "codex"
        text = home_ui.processing_locations(self.conf, "ask")
        self.assertIn(self.conf["cleanup_gemini_model"] + " (API)", text)
        self.assertIn("Codex default model (CLI)", text)

    def test_timestamped_file_summary_uses_the_timestamp_model(self):
        self.conf["transcribe_provider"] = "openrouter"
        self.conf["openrouter_transcribe_model"] = "google/gemini-audio"
        self.conf["openrouter_file_model"] = "openai/whisper-1"
        text = home_ui.processing_locations(self.conf, "file", file_timestamps=True)
        self.assertIn("openai/whisper-1 (API)", text)
        self.assertNotIn("google/gemini-audio", text)

    def test_meeting_summary_shows_the_minutes_provider_and_its_model(self):
        self.conf["meeting_provider"] = "claude"
        self.conf["meeting_claude_model"] = "opus"
        parts = home_ui.processing_parts(self.conf, "meeting")
        self.assertEqual(parts["minutes"], "opus (CLI)")
        self.conf["meeting_provider"] = "codex"
        parts = home_ui.processing_parts(self.conf, "meeting")
        self.assertEqual(parts["minutes"], "Codex default model (CLI)")

    def test_meeting_summary_uses_segment_model_even_without_file_timestamps(self):
        self.conf["transcribe_provider"] = "openai"
        self.conf["transcribe_model"] = "gpt-4o-transcribe"
        text = home_ui.processing_locations(self.conf, "meeting", file_timestamps=False)
        self.assertIn("whisper-1 (API)", text)
        self.assertNotIn("gpt-4o-transcribe", text)
        self.conf["transcribe_provider"] = "openrouter"
        self.conf["openrouter_file_model"] = "mistralai/voxtral-small-24b-2507"
        text = home_ui.processing_locations(self.conf, "meeting", file_timestamps=False)
        self.assertIn("mistralai/voxtral-small-24b-2507 (API)", text)

    def test_unsupported_meeting_is_disabled(self):
        self.enterContext(mock.patch.object(home_ui.audio, "sound", return_value=SimpleNamespace(meetings=False)))
        self.window.show_mode("meeting")
        self.assertFalse(self.window.meeting_button.isEnabled())
        self.assertIn("not supported", self.window.meeting_hint.text())
        self.window._meeting()
        self.controller._toggle_meeting.assert_not_called()

    def test_the_requesty_agent_is_available_on_its_own_key(self):
        self.conf["assistant_provider"] = "requesty"
        self.conf["openrouter_api_key"] = "sk-or-test"
        self.conf["requesty_api_key"] = ""
        with mock.patch.dict("os.environ", {"PATH": os.environ.get("PATH", "")}, clear=True):
            self.assertFalse(self.window._assistant_available())
            self.conf["requesty_api_key"] = "rqsty-test"
            self.assertTrue(self.window._assistant_available())

    def test_assistant_scope_uses_actual_shortcut_and_permissions(self):
        self.conf["assistant_provider"] = "codex"
        self.conf["assistant_shortcut"] = "Ctrl+Alt+A"
        self.conf["assistant_dir"] = self.root
        self.conf["assistant_codex_sandbox"] = "danger-full-access"
        self.window.show_mode("ask")
        self.assertIn("Ctrl+Alt+A", self.window.ask_scope.text())
        self.assertIn(self.root, self.window.ask_scope.text())
        self.assertIn("Unrestricted access", self.window.ask_scope.text())
        self.assertEqual(self.window.ask_button.text(), "Set up assistant")
        self.window._ask()
        self.controller.start_ask.assert_not_called()
        self.controller.open_settings.assert_called_once()

    def test_failed_settings_save_keeps_runtime_config_and_form_edits(self):
        before = dict(self.conf.data)
        self.settings.auto_paste.setChecked(not self.conf["auto_paste"])
        self.assertEqual(self.settings.dirty_label.text(), "Unsaved changes")
        with mock.patch.object(self.conf, "save", side_effect=OSError("disk full")), mock.patch.object(QMessageBox, "warning"):
            self.settings._save()
        self.assertEqual(self.conf.data, before)
        self.assertNotEqual(self.settings.auto_paste.isChecked(), self.conf["auto_paste"])
        self.settings.file_path = "/tmp/chosen.wav"
        self.settings._discard_changes()
        self.assertEqual(self.settings.dirty_label.text(), "")
        self.assertEqual(self.settings.file_path, "/tmp/chosen.wav")

    def test_small_window_keeps_navigation_and_footer_accessible(self):
        self.window.resize(460, 460)
        QApplication.processEvents()
        for mode in ("dictation", "file", "meeting", "ask", "history"):
            self.window.show_mode(mode)
            QApplication.processEvents()
            if self.window.footer.isVisible():
                self.assertTrue(self.window.rect().contains(self.window.footer.geometry()))
            self.assertTrue(self.window.rect().contains(self.window.mode_buttons["dictation"].geometry().topLeft()))

    def test_apply_merges_unrelated_cli_changes_and_keeps_user_edits(self):
        self.settings.auto_paste.setChecked(False)
        self.conf["shortcut"] = "Ctrl+Shift+F9"
        self.conf["groq_transcribe_model"] = "external-model"
        self.settings.refresh_configuration()
        self.assertFalse(self.settings.auto_paste.isChecked())
        self.settings._save()
        self.assertFalse(self.conf["auto_paste"])
        self.assertEqual(self.conf["shortcut"], "Ctrl+Shift+F9")
        self.assertEqual(self.conf["groq_transcribe_model"], "external-model")
        self.assertEqual(self.settings._shortcut_rows["toggle"][0].currentText(), "Ctrl+Shift+F9")
        self.assertEqual(self.settings.dirty_label.text(), "")

    def test_abandoned_retry_keeps_the_previous_text_timings_and_export_name(self):
        tab = self.settings
        tab._use_file(str(self.path("ilk.mov")))
        tab.file_wrap.setChecked(True)
        cues = [(0.2, 1.2, "İlk")]
        with mock.patch.object(tab.transcriber, "start") as start:
            tab._run_file()
            self.assertEqual(start.call_args.kwargs, {"autosave": True, "wrap": True})
            tab.transcriber.finished.emit("[00:00] İlk", cues)
            tab._run_file()
            tab.transcriber.progress.emit(i18n.t("Stopped."))
            tab._use_file(str(self.path("ikinci.mov")))
            tab._run_file()
            tab.transcriber.failed.emit("offline")
            tab._run_file()
            tab.transcriber.finished.emit("", [])
        self.assertEqual(tab.file_output.toPlainText(), "[00:00] İlk")
        self.assertEqual(tab.file_segments, cues)
        self.assertTrue(tab.file_save_srt.isEnabled())
        with mock.patch("dikte.settings_ui.QFileDialog.getSaveFileName",
                        return_value=("", "")) as save:
            tab._save_subtitles()
        self.assertEqual(save.call_args.args[2], str(self.path("ilk.srt")))

    def test_clean_form_refreshes_from_cli_without_changing_file_result(self):
        self.settings.file_output.setPlainText("Existing file result")
        self.conf["shortcut"] = "Ctrl+Alt+F9"
        self.settings.refresh_configuration()
        self.assertEqual(self.settings._shortcut_rows["toggle"][0].currentText(), "Ctrl+Alt+F9")
        self.assertEqual(self.settings.file_output.toPlainText(), "Existing file result")
        self.assertEqual(self.settings.dirty_label.text(), "")

    def test_cached_provider_model_edits_remain_dirty_after_switching_back(self):
        self.settings._select_data(self.settings.transcribe_provider, "custom")
        self.settings._select_data(self.settings._preset_widgets["transcribe"]["preset"], "groq")
        self.settings.transcribe_model.setCurrentText("my-groq-model")
        self.settings._select_data(self.settings.transcribe_provider, "openai")
        self.assertEqual(self.settings.dirty_label.text(), "Unsaved changes")
        self.settings._save()
        self.assertEqual(self.conf["groq_transcribe_model"], "my-groq-model")

    def test_cli_selected_new_source_is_resolved_when_settings_reopens(self):
        self.conf["mic_target"] = "new-usb"
        self.settings.refresh_configuration()
        with mock.patch.object(home_ui.audio, "list_sources", return_value=[("new-usb", "New USB microphone")]), mock.patch.object(home_ui.audio, "list_monitors", return_value=[]):
            self.settings.refresh_sources()
        self.assertEqual(self.settings.mic.currentData(), "new-usb")
        self.assertEqual(self.settings.mic.currentText(), "New USB microphone")
        self.settings._save()
        self.assertEqual(self.conf["mic_target"], "new-usb")

    def test_language_rebuild_preserves_file_result_and_active_mode(self):
        from dikte.meeting import MeetingPipeline
        controller = Dikte.__new__(Dikte)
        controller.__dict__.update(vars(self.controller))
        controller.meetings = MeetingPipeline(self.conf)
        controller._make_settings()
        old_settings = controller.settings_window
        old_home = home_ui.HomeWindow(controller, old_settings)
        controller.home_window = old_home
        old_home.show_mode("file")
        old_home.show()
        old_settings.file_path = "/tmp/chosen.wav"
        old_settings.file_label.setText("chosen.wav")
        old_settings.file_output.setPlainText("Retained transcript")
        old_settings.file_segments = [{"text": "Retained transcript", "start": 0, "end": 2}]
        i18n.set_language("tr")
        controller._reopen_settings()
        self.addCleanup(controller.settings_window.deleteLater)
        self.addCleanup(controller.settings_window.close)
        self.addCleanup(controller.home_window.deleteLater)
        self.addCleanup(controller.home_window.close)
        self.assertEqual(controller.home_window.mode, "file")
        self.assertEqual(controller.settings_window.file_path, "/tmp/chosen.wav")
        self.assertEqual(controller.settings_window.file_output.toPlainText(), "Retained transcript")
        self.assertTrue(controller.settings_window.file_save_srt.isEnabled())
        self.assertEqual(controller.home_window.mode_buttons["file"].text(), "Dosya")

    def test_disconnected_configured_source_survives_an_unrelated_apply(self):
        self.conf["mic_target"] = "disconnected-usb"
        self.settings.refresh_configuration()
        self.assertEqual(self.settings.mic.currentData(), "disconnected-usb")
        self.settings.auto_paste.setChecked(False)
        self.settings._save()
        self.assertEqual(self.conf["mic_target"], "disconnected-usb")

    def test_source_refresh_keeps_selection_and_discovers_hotplugged_devices(self):
        self.settings.mic.addItem("Old microphone", "old")
        self.settings.mic.setCurrentIndex(self.settings.mic.findData("old"))
        with mock.patch.object(home_ui.audio, "list_sources", return_value=[("usb", "USB microphone")]), mock.patch.object(home_ui.audio, "list_monitors", return_value=[("loop", "Loopback")]):
            self.settings.refresh_sources()
        self.assertEqual(self.settings.mic.currentData(), "old")
        self.assertGreaterEqual(self.settings.mic.findData("usb"), 0)
        self.assertGreaterEqual(self.settings.meeting_mic.findData("usb"), 0)
        self.assertGreaterEqual(self.settings.meeting_system.findData("loop"), 0)

    def test_missing_assistant_directory_displays_the_actual_fallback(self):
        self.conf["assistant_provider"] = "codex"
        self.conf["assistant_dir"] = "/does/not/exist/dikte-test"
        self.window.show_mode("ask")
        self.assertNotIn(self.conf["assistant_dir"], self.window.ask_scope.text())
        self.assertIn(home_ui.assistant.working_dir(self.conf), self.window.ask_scope.text())

    def test_turkish_task_labels_and_runtime_status(self):
        i18n.set_language("tr")
        self.window.refresh()
        # Idle, no title on screen, but the state still has its name.
        self.assertEqual(self.window.capture_status.text(), "")
        self.assertEqual(self.window.capture_status.accessibleName(), "Konuşmaya hazır")
        self.assertIn("Dikte:", self.window.footer.toolTip())
        self.assertIn("Temizleme:", self.window.footer.toolTip())

    def test_completed_run_refreshes_workspace_without_changing_controller_state(self):
        controller = Dikte.__new__(Dikte)
        controller.home_messages = {}
        controller.home_window = self.window
        controller._waiters = {}
        cfg.append_history({"text": "Finished"})
        # Where the text went, not only that there is one.
        for pasted, words in ((True, "The text was pasted."),
                              (False, "The text was copied to the clipboard.")):
            controller._last_paste = pasted
            controller._settle("dictation", {"ok": True, "text": "Finished"})
            self.assertEqual(self.window.latest_text.toPlainText(), "Finished")
            self.assertEqual(controller.home_messages["dictation"], words)


class Round4(HomeFixture):
    """What the home window says before and after a run, and the first run."""


    def test_the_capture_line_says_where_the_text_goes(self):
        self.conf["shortcut"] = "ctrl+space"
        self.conf["auto_paste"] = True
        self.window.refresh()
        self.assertEqual(self.window.capture_hint.text(),
                         "Ctrl + Space to start, again to stop and paste")
        self.assertEqual(self.window.capture_action.text(), "Record")
        self.conf["auto_paste"] = False
        self.window.refresh()
        self.assertEqual(self.window.capture_hint.text(),
                         "Ctrl + Space to start, again to stop and copy")

    def test_the_invitation_takes_the_shortcut_line(self):
        """Right after setup the invitation is the line under the button,
        not a second line beneath it."""
        self.conf["shortcut"] = "ctrl+space"
        self.window._invite = True
        self.window.refresh()
        self.assertEqual(self.window.capture_hint.text(),
                         "All set. Press Ctrl + Space in any program and start talking.")
        self.assertEqual(self.window.capture_error.text(), "")

    def test_a_button_recording_says_that_stopping_copies(self):
        def start():
            self.controller.state = "recording"
            self.controller.recording = True
        self.controller.start.side_effect = start
        self.window._capture()
        self.assertEqual(self.window.capture_button.accessibleName(), "Stop, copy to the clipboard")
        self.assertEqual(self.window.capture_action.text(), "Stop, copy to the clipboard")
        self.assertEqual(self.window.capture_button.toolTip(), "Stopping here copies the text.")

    def test_a_failure_offers_its_own_retry(self):
        kept = cfg.RECORDINGS_DIR / "kept.wav"
        cfg.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(b"RIFF0000WAVE")
        cfg.append_history({"ts": "2026-11-08 10:00:00", "failed": True, "error": "Timed out",
                            "audio": str(kept), "text": "", "raw": ""})
        self.window.refresh_results()
        self.controller.home_messages["dictation"] = "Failed: Timed out\nThe recording was kept: x"
        self.window.refresh()
        self.assertIn("Timed out", self.window.capture_error.notice.text())
        self.assertEqual(self.window.capture_retry.text(), "Try again")
        asked = []
        self.settings.retry_requested.connect(asked.append)
        self.window._retry_failure()
        self.assertEqual(asked[0]["error"], "Timed out")

    def test_a_failed_row_is_titled_by_what_failed(self):
        cfg.append_history({"ts": "2026-11-08 10:00:00", "failed": True, "error": "Timed out"})
        self.window.refresh_results()
        item = self.window.recent_list.item(0)
        from dikte import widgets
        self.assertEqual(item.data(widgets.BODY_ROLE), "Transcription failed")
        self.assertIn("Timed out", item.data(widgets.META_ROLE))

    def test_the_conversation_keeps_its_earlier_turns(self):
        self.conf["assistant_session_minutes"] = 30
        for ts, question, answer in (("2026-11-08 08:00:00", "Old", "Gone"),
                                     ("2026-11-08 10:00:00", "First", "One"),
                                     ("2026-11-08 10:10:00", "Second", "Two")):
            cfg.append_history({"ts": ts, "mode": "ask", "question": question, "text": answer})
        cfg.append_history({"ts": "2026-11-08 10:11:00", "mode": "ask", "assist": "edit",
                            "question": "Selected", "text": "Not a turn"})
        self.window.refresh_results()
        text = self.window.ask_thread.text()
        self.assertEqual(text, "First\n\nOne\n\nSecond\n\nTwo")
        self.window._new_conversation()
        self.controller.reset_conversation.assert_called_once()
        self.assertEqual(self.window.ask_thread.text(), "")

    def test_the_question_shows_while_the_answer_is_on_its_way(self):
        self.controller.ask_state = "busy"
        self.controller.home_messages["ask_question"] = "What is next?"
        self.window.refresh()
        self.assertIn("What is next?", self.window.ask_thread.text())

    def test_meters_and_a_pinned_row_while_a_meeting_records(self):
        self.controller.meeting_state = "recording"
        self.controller.overlay = SimpleNamespace(levels=[0.5] * 22, levels2=[0.0] * 22)
        self.window.show_mode("meeting")
        self.window._feed_meters()
        # The heading says that it records; the row, like any other, when.
        self.assertEqual(self.window.meeting_status.text(), "Recording now  1:30")
        row = self.settings.minutes_list.item(0)
        self.assertEqual(row.text(), "New meeting")
        self.assertRegex(row.data(widgets.META_ROLE), r"^(Today|Yesterday) \d\d:\d\d$")
        # The live row comes in picked, and the reader shows it live.
        self.assertIs(self.settings.minutes_list.currentItem(),
                      self.settings.minutes_list.item(0))
        self.assertIs(self.settings.minutes_reader.currentWidget(), self.window.meeting_live)
        self.window._heard_at["theirs"] -= 60
        self.window.refresh()
        self.assertIn("system audio", self.window.meeting_silence.text())
        self.controller.meeting_state = "idle"
        self.window.refresh()
        self.assertEqual(self.settings.minutes_list.count(), 0)

    def test_state_titles_are_named_without_their_clock(self):
        self.controller.state = "recording"
        self.controller.recording = True
        self.window.refresh()
        self.assertEqual(self.window.capture_status.accessibleName(), "Recording now")
        self.assertIn("1:05", self.window.capture_status.text())



class Round6(HomeFixture):
    """Live states that say what is true, and the profile the next dictation
    uses."""

    def record(self, from_button):
        self.controller.paste_override = {"dictation": False} if from_button else {}
        self.controller.state = "recording"
        self.controller.recording = True
        self.window.refresh()

    def test_the_hint_says_how_the_shortcut_stops_this_recording(self):
        self.conf["shortcut"] = "ctrl+space"
        self.conf["auto_paste"] = True
        self.record(from_button=False)
        self.assertEqual(self.window.capture_hint.text(), "Ctrl + Space to stop and paste where you are writing")
        self.record(from_button=True)
        self.assertEqual(self.window.capture_hint.text(), "Ctrl + Space to stop and copy")

    def test_caption_and_name_are_one_word_and_the_outcome_is_the_tooltip(self):
        for from_button in (True, False):
            self.record(from_button)
            button = self.window.capture_button
            self.assertEqual(self.window.capture_action.text(), button.accessibleName())
            self.assertEqual(button.accessibleName(), "Stop, copy to the clipboard")
            self.assertEqual(button.toolTip(), "Stopping here copies the text.")

    def test_while_transcribing_the_hint_keeps_its_place(self):
        self.controller.state = "busy"
        self.window.refresh()
        hint = self.window.capture_hint
        self.assertTrue(hint.isHidden())
        self.assertTrue(hint.sizePolicy().retainSizeWhenHidden())
        # The ring says it; the room of the word and the hint stays.
        action = self.window.capture_action
        self.assertTrue(action.isHidden())
        self.assertTrue(action.sizePolicy().retainSizeWhenHidden())

    def test_paused_the_meter_holds_still_in_the_paused_colour(self):
        self.controller.overlay = SimpleNamespace(levels=[0.5] * 22, levels2=[])
        self.record(from_button=True)
        self.window._feed_meters()
        self.assertEqual(self.window.capture_meter.role, "rec")
        self.controller.paused = True
        self.window.refresh()
        before = list(self.window.capture_meter.levels)
        self.controller.overlay.levels = [0.9] * 22
        self.window._feed_meters()
        self.assertEqual(self.window.capture_meter.levels, before)
        self.assertEqual(self.window.capture_meter.role, "warn")

    def test_a_failure_stands_over_the_button_and_moves_nothing(self):
        def settled():
            self.window.refresh()
            for _ in range(5):
                QApplication.processEvents()
            return [part.mapTo(self.window, part.rect().topLeft()).y() for part in
                    (self.window.capture_button, self.window.capture_hint)]
        before = settled()
        self.controller.home_messages["dictation"] = "Failed: Timed out"
        self.assertEqual(settled(), before)
        self.assertEqual(self.window.capture_button.width(), 112)
        # How to start another one is still said.
        self.assertFalse(self.window.capture_hint.isHidden())
        notice = self.window.capture_error.notice
        self.assertFalse(notice.isHidden())
        bottom = notice.mapTo(self.window, notice.rect().bottomLeft()).y()
        self.assertGreaterEqual(before[0] - bottom, 16)
        self.controller.home_messages["dictation"] = ""
        self.window.refresh()
        self.assertEqual(self.window.capture_button.width(), 112)
        self.assertFalse(self.window.capture_hint.isHidden())
        # A dictation that went well leaves a plain line, not a notice.
        self.controller.home_messages["dictation"] = "Transcript ready"
        self.window.refresh()
        self.assertEqual(self.window.capture_button.width(), 112)

    def test_the_profile_chip_shows_and_switches_the_next_profile(self):
        self.conf["profiles"] = [{"name": "Mail", "translate_to": "de"}]
        self.conf["translation_enabled"] = True
        self.window.resize(900, 700)
        self.settings.profiles_editor.load(self.conf)
        self.settings._saved_form = self.settings._form_values()
        self.window.refresh()
        chip = self.window.profile_chip
        self.assertFalse(chip.isHidden())
        self.assertEqual(chip.text(), "Profile: Default")
        self.window._fill_profile_menu()
        mail = next(action for action in self.window.profile_menu.actions()
                    if action.text() == "Mail")
        mail.trigger()
        self.assertEqual(self.conf["profile_override"], "Mail")
        self.assertEqual(chip.text(), "Profile: Mail \u2192 German")
        # Kept, not waiting for Apply.
        self.assertFalse(self.settings.apply_button.isEnabled())
        self.assertEqual(self.settings.profiles_editor.active_profile()["name"], "Mail")
        self.window._use_profile("")
        self.assertEqual(self.conf["profile_override"], "")
        self.assertEqual(chip.text(), "Profile: Default")

    def test_a_long_profile_name_leaves_discard_its_room(self):
        self.conf["profiles"] = [{"name": "Weekly newsletter for the whole team " * 3}]
        self.conf["profile_override"] = self.conf["profiles"][0]["name"]
        self.controller.state, self.controller.recording = "recording", True
        for width in (440, 640, 900, 1440):
            self.window.resize(width, 700)
            self.window.refresh()
            self.settle()
            self.window._place_profile_chip()
            self.settle()
            chip, again = self.window.profile_chip, self.window.cancel_button
            self.assertTrue(chip.isVisible() and again.isVisible())
            spots = [QRect(part.mapTo(self.window, QPoint(0, 0)), part.size())
                     for part in (chip, again)]
            self.assertFalse(spots[0].intersects(spots[1]), (width, spots))

    def test_no_profiles_no_chip(self):
        self.window.refresh()
        self.assertTrue(self.window.profile_chip.isHidden())

    def test_the_new_conversation_button_says_so(self):
        self.assertEqual(self.window.ask_new.text(), "New")
        self.assertEqual(self.window.ask_new.accessibleName(), "Start a new conversation")

class Round8(HomeFixture):
    def chip(self):
        self.window.refresh()
        return self.window.footer.chips[0].full

    def test_the_footer_chip_names_the_speech_model_not_the_provider(self):
        self.conf["transcribe_model"] = "openai/whisper-1"
        self.assertEqual(self.chip(), "Speech: Whisper 1")
        tip = self.window.footer.toolTip()
        self.assertIn("Provider: OpenAI", tip)
        self.assertIn("openai/whisper-1", tip)

    def test_the_footer_chip_names_a_custom_or_local_model(self):
        self.conf["transcribe_provider"] = "custom"
        self.conf["custom_base_url"] = "http://127.0.0.1:9/v1"
        self.conf["custom_transcribe_model"] = "Systran/faster-whisper-large-v3"
        self.assertEqual(self.chip(), "Speech: Faster Whisper Large v3")
        self.conf["custom_transcribe_model"] = ""
        self.assertEqual(self.chip(), "Speech: Server default")
        self.assertEqual(home_ui.model_name("ggml-large-v3-turbo-q5_0.bin", "local"),
                         "Whisper Large v3 Turbo")
        self.assertEqual(home_ui.model_name("", "local"), "")

    def test_the_footer_chip_names_a_gateway_preset_and_where_it_runs(self):
        self.conf["transcribe_provider"] = "custom"
        self.conf["transcribe_custom_preset"] = "groq"
        self.conf["groq_transcribe_model"] = "whisper-large-v3-turbo"
        self.assertEqual(self.chip(), "Speech: Whisper Large v3 Turbo")
        self.assertIn("Provider: Groq", self.window.footer.toolTip())
        # A gateway has no server default; an empty box is a model to choose.
        self.conf["groq_transcribe_model"] = ""
        self.assertEqual(self.chip(), "Speech: Model not selected")

    def test_the_assistant_model_of_a_custom_server(self):
        self.conf["assistant_provider"] = "custom"
        self.conf["assistant_custom_preset"] = "other"
        self.conf["assistant_custom_model"] = ""
        self.assertEqual(home_ui.assistant_model(self.conf), "Custom server default model")
        self.conf["assistant_custom_preset"] = "opencode"
        self.conf["assistant_opencode_model"] = "glm-5.3"
        self.assertEqual(home_ui.assistant_model(self.conf), "glm-5.3")
        self.conf["assistant_opencode_model"] = ""
        self.assertEqual(home_ui.assistant_model(self.conf), "")
        self.assertIn("Model not selected", home_ui.processing_locations(self.conf, "ask"))

    def test_history_names_the_gateway_an_older_row_was_asked(self):
        from dikte import settings_ui
        self.assertEqual(settings_ui.agent_name("requesty"), "Requesty")
        self.assertEqual(settings_ui.agent_name("custom"), "Custom server")
        self.assertEqual(settings_ui.agent_name(None), "Claude")
        self.assertEqual(settings_ui.agent_name("", ""), "")

    def test_the_dictation_title_and_meter_share_the_button_axis(self):
        self.window.resize(850, 860)
        axis = lambda widget: widget.mapTo(self.window, widget.rect().center()).x()
        for state in ("idle", "recording", "busy"):
            self.controller.state = state
            self.controller.recording = state != "idle"
            self.window.refresh()
            QApplication.processEvents()
            button = axis(self.window.capture_button)
            title = self.window.capture_status
            if state == "idle":
                # Idle has no title at all, and takes no room for one.
                self.assertTrue(title.isHidden())
                continue
            self.assertEqual(title.alignment() & Qt.AlignmentFlag.AlignHCenter,
                             Qt.AlignmentFlag.AlignHCenter)
            margins = title.contentsMargins()
            self.assertEqual(margins.left(), margins.right())
            self.assertLessEqual(abs(axis(title) - button), 1, state)
            if state == "recording":
                self.assertLessEqual(abs(axis(self.window.capture_meter) - button), 1)

    def test_reading_boxes_wrap_and_never_scroll_sideways(self):
        for editor in (self.window.latest_text, self.settings.minutes_view,
                       self.settings.file_output):
            self.assertEqual(editor.horizontalScrollBarPolicy(),
                             Qt.ScrollBarPolicy.ScrollBarAlwaysOff)


class Setup(HomeFixture):

    def test_the_cloud_route_saves_the_service_and_its_key(self):
        from dikte import setup_ui
        self.conf["openai_api_key"] = ""
        self.conf["cleanup_provider"] = "openrouter"
        self.conf["cleanup_enabled"] = True
        self.settings._discard_changes()
        with mock.patch.dict("os.environ", {"PATH": os.environ.get("PATH", "")}, clear=True):
            dialog = setup_ui.SetupDialog(self.settings, "cloud")
            self.addCleanup(dialog.deleteLater)
            dialog.service.setCurrentIndex(dialog.service.findData("groq"))
            self.assertFalse(dialog.go.isEnabled())
            dialog.key.setText("gsk-test")
            self.assertTrue(dialog.go.isEnabled())
            done = []
            dialog.finished_setup.connect(lambda: done.append(True))
            dialog._save_cloud()
        stored = cfg.Config()
        # Groq is a Custom server preset now, and saved as one.
        self.assertEqual((stored["transcribe_provider"], stored.custom_preset("transcribe")),
                         ("custom", "groq"))
        self.assertEqual(stored["groq_api_key"], "gsk-test")
        self.assertTrue(stored.transcribe_ready())
        # No OpenRouter key to clean up with, so cleanup is left off rather
        # than failing on every dictation.
        self.assertFalse(stored["cleanup_enabled"])
        self.assertEqual(done, [True])

    def test_without_a_key_its_field_leads_to_where_one_is_made(self):
        from dikte import setup_ui
        self.conf["openai_api_key"] = ""
        self.settings._discard_changes()
        with mock.patch.dict("os.environ", {"PATH": os.environ.get("PATH", "")}, clear=True):
            dialog = setup_ui.SetupDialog(self.settings, "cloud")
            self.addCleanup(dialog.deleteLater)
            dialog.service.setCurrentIndex(dialog.service.findData("openai"))
            dialog.key.clear()
            dialog._sync()
            self.assertTrue(dialog.test.isHidden())
            self.assertFalse(dialog.get_key.isHidden())
            dialog.key.setText("sk-test")
            self.assertFalse(dialog.test.isHidden())
            self.assertTrue(dialog.get_key.isHidden())
            dialog.key.clear()
            self.assertFalse(dialog.go.isEnabled())
            with mock.patch.object(dialog, "_environment_key", return_value="sk-env"):
                dialog._sync()
            self.assertFalse(dialog.test.isHidden())
            self.assertTrue(dialog.test.isEnabled())
            self.assertTrue(dialog.go.isEnabled())
            # One the service has turned down is not saved, wherever it is from.
            dialog._refused.add(("openai", "sk-env"))
            with mock.patch.object(dialog, "_environment_key", return_value="sk-env"):
                dialog._sync()
            self.assertFalse(dialog.go.isEnabled())

    def test_a_key_that_cleans_up_too_turns_cleanup_on_with_it(self):
        from dikte import setup_ui
        dialog = setup_ui.SetupDialog(self.settings, "cloud")
        self.addCleanup(dialog.deleteLater)
        dialog.key.setText("sk-or-test")
        dialog._save_cloud()
        stored = cfg.Config()
        self.assertEqual((stored["transcribe_provider"], stored["cleanup_provider"],
                          stored["cleanup_enabled"]), ("openrouter", "openrouter", True))

    def test_a_gateway_key_that_cleans_up_too_sets_both_presets(self):
        from dikte import setup_ui
        self.conf["openrouter_api_key"] = ""
        self.settings._discard_changes()
        with mock.patch.dict("os.environ", {"PATH": os.environ.get("PATH", "")}, clear=True):
            dialog = setup_ui.SetupDialog(self.settings, "cloud")
            self.addCleanup(dialog.deleteLater)
            dialog.service.setCurrentIndex(dialog.service.findData("gemini"))
            self.assertEqual(dialog.service.currentText(), "Google AI Studio")
            dialog.key.setText("AIza-test")
            dialog._save_cloud()
        stored = cfg.Config()
        self.assertEqual((stored["transcribe_provider"], stored.custom_preset("transcribe"),
                          stored["cleanup_provider"], stored.custom_preset("cleanup"),
                          stored["cleanup_enabled"]),
                         ("custom", "gemini", "custom", "gemini", True))
        self.assertEqual(stored["gemini_api_key"], "AIza-test")

    def test_a_stored_gateway_key_is_offered_again(self):
        from dikte import setup_ui
        self.conf["requesty_api_key"] = "rq-stored"
        self.settings._discard_changes()
        dialog = setup_ui.SetupDialog(self.settings, "cloud")
        self.addCleanup(dialog.deleteLater)
        dialog.service.setCurrentIndex(dialog.service.findData("requesty"))
        self.assertEqual(dialog.key.text(), "rq-stored")

    def test_every_offered_service_has_a_key_page_and_a_tester(self):
        from dikte import setup_ui, settings_ui
        for name in setup_ui.CLOUD:
            with self.subTest(service=name):
                self.assertIn(name, setup_ui.KEY_PAGES)
                self.assertTrue(name in cfg.TRANSCRIBERS or cfg.PRESETS[name].transcription)
        with mock.patch.object(settings_ui.api, "preset_models", return_value=["a", "b"]) as fetch:
            self.assertIn("2", settings_ui.key_check("groq", "gsk", "https://x"))
        self.assertEqual(fetch.call_args.args[0], "groq")
        self.assertTrue(fetch.call_args.kwargs["test_key"])


class LocalSetup(HomeFixture):
    """The focused local setup: one recommended model in words, and an honest
    line about whether anything still leaves the computer."""

    def dialog(self):
        from dikte import setup_ui
        dialog = setup_ui.SetupDialog(self.settings, "local")
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_a_model_file_is_named_the_way_people_call_it(self):
        from dikte import setup_ui
        self.assertEqual(setup_ui.friendly_model("ggml-large-v3-turbo-q5_0.bin"),
                         "Whisper Large v3 Turbo")
        self.assertEqual(setup_ui.friendly_model("ggml-base.en.bin"), "Whisper Base (English)")
        self.assertEqual(setup_ui.friendly_model("ggml-small.bin"), "Whisper Small")

    def test_sizes_are_rounded_the_way_people_say_them(self):
        from dikte import setup_ui
        self.assertEqual(setup_ui.rough_size(574_041_195), "550 MB")
        self.assertEqual(setup_ui.rough_size(950_950_000), "0.9 GB")
        self.assertEqual(setup_ui.rough_size(3_095_033_483), "2.9 GB")

    def test_the_memory_estimate_is_more_than_the_file(self):
        from dikte import setup_ui
        size = 574_000_000
        self.assertGreater(setup_ui.memory_need(size), size)

    def test_cloud_cleanup_is_said_and_can_be_turned_off(self):
        self.settings.cleanup_enabled.setChecked(True)
        self.settings.cleanup_provider.setCurrentIndex(
            self.settings.cleanup_provider.findData("openrouter"))
        self.settings._key_fields["openrouter"].setText("sk-or-test")
        dialog = self.dialog()
        self.assertIn("OpenRouter", dialog.privacy.text())
        self.assertFalse(dialog.cleanup_keep.isHidden())
        self.assertTrue(dialog.cleanup_keep.isChecked())
        self.assertEqual(dialog.cleanup_keep.text(), "Clean up with OpenRouter")
        dialog.cleanup_keep.setChecked(False)
        self.assertEqual(dialog.privacy.text(), "Nothing leaves this computer.")

    def test_nothing_leaves_when_cleanup_is_off(self):
        self.settings.cleanup_enabled.setChecked(False)
        dialog = self.dialog()
        self.assertEqual(dialog.privacy.text(), "Nothing leaves this computer.")
        self.assertTrue(dialog.cleanup_keep.isHidden())

    def test_the_dialog_has_one_button_that_downloads(self):
        dialog = self.dialog()
        dialog.advanced.set_expanded(True)
        dialog.box._show_program()
        dialog.box._refresh_buttons()
        QApplication.processEvents()
        for button in (dialog.box.install_button, dialog.box.download_button):
            self.assertTrue(button.isHidden())

    def test_a_download_says_how_much_and_leaves_only_cancel(self):
        dialog = self.dialog()
        self.assertFalse(dialog.go.isHidden())
        dialog.box._downloading = True
        dialog._sync()
        dialog._show_progress("model", 247_000_000, 574_000_000)
        self.assertEqual(dialog.local_status.text(),
                         "Downloading the model… 43%  ·  240 MB of 550 MB")
        self.assertTrue(dialog.go.isHidden())
        dialog.box._downloading = False
        dialog._sync()
        self.assertFalse(dialog.go.isHidden())

    def test_the_expert_box_is_folded_away(self):
        dialog = self.dialog()
        self.assertFalse(dialog.advanced.expanded())
        self.assertTrue(dialog.box.isHidden() or not dialog.box.isVisibleTo(dialog))


class Indicator(DikteTest):
    def test_a_failed_cleanup_says_what_happened_to_the_words(self):
        from dikte import app
        self.assertEqual(app._warning_line("hi", "hi", "rate limited", True),
                         "Cleanup failed. Pasted the raw text.")
        self.assertEqual(app._warning_line("hi", "hi", "rate limited", False),
                         "Cleanup failed. Copied the raw text.")
        both = "rate limited\nCopied, but pasting failed: no focus"
        self.assertEqual(app._warning_line("hi", "hi", both, True),
                         "Cleanup failed. Copied the raw text.")
        self.assertIn("Completed with a warning",
                      app._warning_line("hi", "Hi.", "Copied, but pasting failed: x", True))

    def test_the_overlay_names_its_state_on_transitions(self):
        from dikte import overlay
        indicator = overlay.Overlay()
        self.addCleanup(indicator.deleteLater)
        indicator.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        indicator.show_recording()
        self.assertEqual(indicator.accessibleName(), "Recording")
        indicator.set_paused(True)
        self.assertEqual(indicator.accessibleName(), "Paused")
        indicator.show_error("No connection")
        self.assertEqual(indicator.accessibleName(), "Failed. No connection")
        indicator._anim.stop()
        indicator._hide_timer.stop()


class OwnerRound(HomeFixture):
    """No title that only repeats the tab, and History as a list that copies."""

    def test_no_tab_repeats_its_name_as_a_title_while_idle(self):
        self.window.resize(850, 860)
        for mode in ("dictation", "file", "meeting", "ask", "history"):
            self.window.show_mode(mode)
            QApplication.processEvents()
            page = self.window.mode_pages[mode]
            titles = [label.text() for label in page.findChildren(home_ui.QLabel)
                      if label.objectName() == "heading" and label.isVisible()]
            with self.subTest(mode=mode):
                self.assertEqual(titles, [])

    def test_a_state_keeps_its_title_and_the_button_stays_put(self):
        self.window.resize(850, 860)
        QApplication.processEvents()
        button = self.window.capture_button
        before = button.mapTo(self.window, button.rect().topLeft())
        self.controller.state = "recording"
        self.controller.recording = True
        self.window.refresh()
        QApplication.processEvents()
        self.assertTrue(self.window.capture_status.isVisible())
        self.assertIn("1:05", self.window.capture_status.text())
        self.assertEqual(button.mapTo(self.window, button.rect().topLeft()), before)
        self.controller.ask_state = "recording"
        self.window.show_mode("ask")
        self.window.refresh()
        QApplication.processEvents()
        self.assertTrue(self.window.ask_status.isVisible())
        self.assertIn("1:05", self.window.ask_status.text())

    def test_the_assistant_rows_breathe(self):
        from dikte import widgets
        self.window.resize(850, 860)
        self.window.show_mode("ask")
        QApplication.processEvents()
        ask, new = self.window.ask_action, self.window.ask_new
        self.assertGreaterEqual(self.window.ask_button.width(), widgets.PRIMARY_MIN)
        gap = new.mapTo(self.window, new.rect().topLeft()).x() - \
            ask.mapTo(self.window, ask.rect().topRight()).x()
        self.assertGreaterEqual(gap, widgets.BUTTON_GAP)
        chips = self.window.ask_scope
        under = ask.mapTo(self.window, ask.rect().topLeft()).y() - \
            chips.mapTo(self.window, chips.rect().bottomLeft()).y()
        self.assertGreaterEqual(under, 12)

    def rows(self):
        kept = cfg.RECORDINGS_DIR / "kept.wav"
        cfg.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(b"RIFF0000WAVE")
        cfg.append_history({"ts": "2026-11-08 09:00:00", "failed": True, "error": "Gone",
                            "text": "", "raw": ""})
        cfg.append_history({"ts": "2026-11-08 09:30:00", "failed": True, "error": "Timed out",
                            "audio": str(kept), "text": "", "raw": ""})
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "Plain words"})
        self.window.refresh_results()
        self.window.show_mode("history")
        QApplication.processEvents()
        return self.settings.history

    def glyphs(self, history, number):
        delegate = history.itemDelegate()
        return [name for name, _tip, _call in
                delegate.actions_for(history.model().index(number, 0))]

    def test_each_row_offers_what_it_is_for(self):
        history = self.rows()
        self.assertEqual(self.glyphs(history, 0), ["copy", "more"])
        self.assertEqual(self.glyphs(history, 1), ["retry", "more"])
        self.assertEqual(self.glyphs(history, 2), ["mic", "more"])

    def test_copying_a_row_copies_it_and_says_so(self):
        from dikte import widgets
        history = self.rows()
        QApplication.clipboard().clear()
        delegate = history.itemDelegate()
        index = history.model().index(0, 0)
        delegate.actions_for(index)[0][2](0)
        self.assertEqual(QApplication.clipboard().text(), "Plain words")
        self.assertTrue(history.item(0).isSelected())
        self.assertEqual(delegate.flash(index), "Copied")
        self.assertEqual(self.glyphs(history, 0)[0], "check")
        self.settings._copied_timer.timeout.emit()
        self.assertEqual(delegate.flash(index), "")
        self.assertIsInstance(delegate, widgets.RowDelegate)

    def test_keys_and_a_double_click_copy_the_selection(self):
        from PyQt6.QtGui import QKeySequence
        from PyQt6.QtTest import QTest
        history = self.rows()
        history.setCurrentRow(0)
        history.setFocus()
        for press in (lambda: QTest.keySequence(history, QKeySequence.StandardKey.Copy),
                      lambda: QTest.keyClick(history, Qt.Key.Key_Return),
                      lambda: history.itemDoubleClicked.emit(history.item(0))):
            QApplication.clipboard().clear()
            press()
            QApplication.processEvents()
            self.assertEqual(QApplication.clipboard().text(), "Plain words")
        # A failure has nothing to copy.
        history.setCurrentRow(1)
        QApplication.clipboard().setText("kept")
        self.settings._copy_history()
        self.assertEqual(QApplication.clipboard().text(), "kept")

    def test_open_and_retry_stay_reachable(self):
        history = self.rows()
        history.setCurrentRow(0)
        with mock.patch.object(self.window, "_open_text") as opened:
            self.settings.history_open.trigger()
        # The window it opens in is titled by when it was said.
        row = history.item(0).data(Qt.ItemDataRole.UserRole)
        brief = home_ui.history_brief(row)
        opened.assert_called_once_with("Plain words", title=brief, about=self.window._dated(row))
        self.assertTrue(self.window._dated(row).startswith(widgets.day_time(row["ts"])))
        self.settings.history_open.trigger()
        window = self.window.findChildren(home_ui.QDialog)[-1]
        self.addCleanup(window.deleteLater)
        said = window.layout().itemAt(0).widget()
        self.assertEqual((said.objectName(), said.text()), ("meta", self.window._dated(row)))
        asked = []
        self.settings.retry_requested.connect(asked.append)
        history.itemDelegate().actions_for(history.model().index(1, 0))[0][2](1)
        self.assertEqual(asked[0]["error"], "Timed out")
        history.setCurrentRow(2)
        self.assertTrue(self.settings.history_record.isVisible())
        self.assertFalse(self.settings.history_copy.isVisible())

    def test_show_in_history_selects_the_row_in_the_list(self):
        history = self.rows()
        self.window.show_mode("dictation")
        self.settings.history_search.setText("nothing like it")
        self.window._show_failure()
        self.assertEqual(self.window.mode, "history")
        self.assertEqual(self.settings.history_search.text(), "")
        self.assertEqual(history.currentRow(), 1)
        self.assertEqual([item.text() for item in history.selectedItems()],
                         [history.item(1).text()])


class LatestEdits(HomeFixture):
    """The latest text is a scratch copy: edited, copied, reverted, never
    written back, and never overwritten while it holds edits."""

    def setUp(self):
        super().setUp()
        cfg.append_history({"ts": "2026-11-30 10:00:00", "text": "Meet at the harbour at nine"})
        self.window.refresh_results()
        self.box = self.window.latest_text

    def edit(self, text):
        self.box.setFocus()
        cursor = self.box.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(text)
        self.box.setTextCursor(cursor)

    def test_the_box_takes_edits_and_copy_copies_them(self):
        self.assertFalse(self.box.isReadOnly())
        self.edit(" sharp")
        self.window.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), "Meet at the harbour at nine sharp")
        self.assertEqual(self.window.copy_button.text(), "Copied")
        # The history keeps what was transcribed.
        self.assertEqual(cfg.read_history(10)[-1]["text"], "Meet at the harbour at nine")

    def test_enter_copies_the_whole_text_and_shift_enter_breaks_the_line(self):
        QApplication.clipboard().setText("")
        self.edit(".")
        QTest.keyClick(self.box, Qt.Key.Key_Return)
        self.assertEqual(QApplication.clipboard().text(), "Meet at the harbour at nine.")
        self.assertEqual(self.box.toPlainText(), "Meet at the harbour at nine.")
        self.assertEqual(self.window.copy_button.text(), "Copied")
        QApplication.clipboard().setText("")
        QTest.keyClick(self.box, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.box.toPlainText(), "Meet at the harbour at nine.\n")
        self.assertEqual(QApplication.clipboard().text(), "")

    def test_revert_is_there_only_while_there_are_edits(self):
        self.assertTrue(self.window.revert_button.isHidden())
        self.edit("!")
        self.assertFalse(self.window.revert_button.isHidden())
        self.window.revert_button.click()
        self.assertEqual(self.box.toPlainText(), "Meet at the harbour at nine")
        self.assertTrue(self.window.revert_button.isHidden())

    def test_a_new_dictation_waits_while_the_box_holds_edits(self):
        self.edit(" sharp")
        cfg.append_history({"ts": "2026-11-30 10:05:00", "text": "Bring the blue folder"})
        self.window.refresh_results()
        self.assertEqual(self.box.toPlainText(), "Meet at the harbour at nine sharp")
        self.assertFalse(self.window.latest_pending.isHidden())
        self.window.latest_pending_show.click()
        self.assertEqual(self.box.toPlainText(), "Bring the blue folder")
        self.assertTrue(self.window.latest_pending.isHidden())
        self.assertTrue(self.window.revert_button.isHidden())

    def test_without_edits_a_new_dictation_replaces_the_text(self):
        cfg.append_history({"ts": "2026-11-30 10:05:00", "text": "Bring the blue folder"})
        self.window.refresh_results()
        self.assertEqual(self.box.toPlainText(), "Bring the blue folder")
        self.assertTrue(self.window.latest_pending.isHidden())

    def test_nothing_to_edit_before_the_first_transcript(self):
        cfg.clear_history()
        self.window.refresh_results()
        self.assertTrue(self.box.isReadOnly())
        self.assertFalse(self.window.copy_button.isEnabled())


class HistoryReader(HomeFixture):
    def setUp(self):
        super().setUp()
        cfg.append_history({"ts": "2026-11-29 09:00:00", "text": "Older entry about the garden"})
        cfg.append_history({"ts": "2026-11-30 09:00:00", "text": "Newest entry about the boat"})

    def test_a_wide_window_reads_the_selected_entry_beside_the_list(self):
        self.window.resize(1900, 1000)
        self.window.show_mode("history")
        QApplication.processEvents()
        reader = self.window.history_reader
        self.assertTrue(reader.isVisible())
        # Not an empty pane: the newest entry until another is picked.
        self.assertEqual(self.window.history_text.toPlainText(), "Newest entry about the boat")
        self.settings.history.setCurrentRow(1)
        self.assertEqual(self.window.history_text.toPlainText(), "Older entry about the garden")
        self.assertTrue(self.window.history_text.isReadOnly())
        self.window.history_reader_copy.click()
        self.assertEqual(QApplication.clipboard().text(), "Older entry about the garden")
        # Side by side, sharing their top and bottom edges.
        page = self.window.mode_pages["history"].widget()
        listed = self.settings.task_pages["history"].geometry()
        pane = reader.geometry()
        self.assertEqual(listed.top(), pane.top())
        self.assertEqual(listed.bottom(), pane.bottom())
        self.assertGreater(pane.width(), page.width() // 3)

    def test_the_pane_follows_a_newer_entry_until_one_is_picked_by_hand(self):
        self.window.resize(1900, 1000)
        self.window.show_mode("history")
        QApplication.processEvents()
        cfg.append_history({"ts": "2026-11-30 10:00:00", "text": "A later thought"})
        self.settings._load_history()
        self.window.refresh_results()
        self.assertEqual(self.window.history_text.toPlainText(), "A later thought")
        self.settings.history.setCurrentRow(2)
        cfg.append_history({"ts": "2026-11-30 11:00:00", "text": "Later still"})
        self.settings._load_history()
        self.window.refresh_results()
        self.assertEqual(self.window.history_text.toPlainText(), "Older entry about the garden")

    def test_a_deleted_entry_does_not_come_back_with_an_empty_search(self):
        self.window.resize(1900, 1000)
        self.window.show_mode("history")
        QApplication.processEvents()
        self.settings.history.setCurrentRow(1)
        self.settings.history_search.setText("nothing has this")
        QApplication.processEvents()
        # Still there to be read while a search hides its row.
        self.assertEqual(self.window.history_text.toPlainText(), "Older entry about the garden")
        self.settings.history_search.clear()
        self.settings.history.setCurrentRow(1)
        self.settings._delete_history()
        self.settings.history.clearSelection()
        self.settings.history_search.setText("nothing has this")
        QApplication.processEvents()
        self.window._fill_reader()
        self.assertNotIn("garden", self.window.history_text.toPlainText())

    def test_a_narrow_window_keeps_the_list_alone(self):
        self.window.resize(620, 700)
        self.window.show_mode("history")
        QApplication.processEvents()
        self.assertFalse(self.window.history_reader.isVisible())
        self.assertTrue(self.settings.history.isVisible())


class StartOverButton(HomeFixture):
    def test_it_is_there_only_while_a_dictation_records(self):
        self.window.refresh()
        self.assertTrue(self.window.right_slot.isHidden())
        self.controller.state = "recording"
        self.controller.recording = True
        self.window.refresh()
        self.assertTrue(self.window.cancel_button.isVisible())
        self.window.start_over_action.trigger()
        self.controller._start_over.assert_called_once_with()
        self.controller._cancel.assert_not_called()

    def test_the_record_button_stays_on_the_axis(self):
        self.controller.state = "recording"
        self.controller.recording = True
        self.window.refresh()
        QApplication.processEvents()
        row = self.window._capture_buttons
        centre = self.window.capture_button.geometry().center().x()
        self.assertAlmostEqual(centre, row.rect().center().x(), delta=2)


class LiveCapture(HomeFixture):
    def test_the_disc_says_whether_it_records(self):
        button = self.window.capture_button
        for state, paused, role in (("idle", False, ""), ("recording", False, "rec"),
                                    ("recording", True, "warn"), ("busy", False, "busy")):
            self.controller.state, self.controller.paused = state, paused
            self.controller.recording = state == "recording"
            self.window.refresh()
            self.assertEqual(button.property("live") or "", role)

    def test_a_narrow_window_keeps_the_tabs_names_whole(self):
        window = self.window
        window.show()
        window.resize(440, 560)
        for button, name in zip(window.mode_buttons.values(),
                                ("Dictation", "File", "Meeting", "Assistant", "History")):
            button.setText(name)
        window._center_navigation()
        self.settle(8)
        for button in window.mode_buttons.values():
            bold = QFont(button.font())
            bold.setWeight(QFont.Weight.DemiBold)
            with self.subTest(tab=button.text()):
                # Its border and padding, 5 px on each side.
                self.assertGreaterEqual(button.width() - 10,
                                        QFontMetrics(bold).horizontalAdvance(button.text()))

    def test_the_state_stays_on_the_chips_line(self):
        self.conf["profiles"] = [{"name": "Mail", "apps": ["kmail"]}]
        self.conf["profile_by_app"] = True
        window = self.window
        window.resize(720, 620)
        lines = []
        for state in ("recording", "busy"):
            self.controller.state, self.controller.recording = state, state == "recording"
            window.refresh()
            self.settle(8)
            title = window.capture_status
            lines.append(title.mapTo(window, title.rect().center()).y())
            chip = window.profile_chip
            self.assertTrue(chip.isVisible())
            self.assertAlmostEqual(lines[-1], chip.mapTo(window, chip.rect().center()).y(), delta=1)
        self.assertEqual(*lines)

    def test_the_latest_text_is_not_listed_beside_itself(self):
        for hour in range(8, 12):
            cfg.append_history({"ts": f"2026-11-08 {hour:02}:00:00", "text": f"Text {hour}"})
        self.window.refresh_results()
        listed = [self.window.recent_list.item(row).text()
                  for row in range(self.window.recent_list.count())]
        self.assertEqual(listed, ["Text 10", "Text 9", "Text 8"])


class CaptureArea(HomeFixture):
    """The record button is where it was pressed, whatever the page says."""

    def test_the_button_keeps_its_place_and_size_in_every_state(self):
        self.conf["profiles"] = [{"name": "Mail"}]
        self.window.resize(640, 580)
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "A few words. " * 20})
        self.window.refresh_results()

        def place():
            self.window.refresh()
            self.settle()
            button = self.window.capture_button
            corner = button.mapTo(self.window, button.rect().topLeft())
            return corner.x(), corner.y(), button.width(), button.height()

        idle = place()
        self.assertEqual(idle[2:], (112, 112))
        self.controller.state, self.controller.recording = "recording", True
        self.assertEqual(place(), idle)
        self.controller.state, self.controller.recording = "busy", False
        self.assertEqual(place(), idle)
        self.controller.state = "idle"
        self.controller.home_messages["dictation"] = "Failed: Timed out"
        self.assertEqual(place(), idle)

    def test_the_first_window_shows_the_whole_page(self):
        """A long text scrolls in its box; the page itself does not."""
        self.window.resize(640, 580)
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "A few words. " * 60})
        self.window.refresh_results()
        self.window.refresh()
        self.settle()
        bar = self.window.mode_pages["dictation"].verticalScrollBar()
        self.assertEqual(bar.maximum(), 0)

    def test_transcribing_offers_a_new_recording(self):
        self.controller.state = "busy"
        self.window.refresh()
        again = self.window.again_button
        self.assertTrue(again.isVisible())
        self.assertEqual(again.text(), "Record new")
        again.click()
        self.controller.start.assert_called_once()
        self.controller.state = "idle"
        self.window.refresh()
        self.assertTrue(again.isHidden() or not again.isVisible())

    def test_a_long_profile_name_is_cut_before_the_state(self):
        name = "Answers to customers of the web shop in German"
        self.conf["profiles"] = [{"name": name}]
        self.conf["profile_override"] = name
        self.window.resize(640, 580)
        self.controller.state = "busy"
        self.window.refresh()
        self.settle()
        chip, status = self.window.profile_chip, self.window.capture_status
        self.assertTrue(chip.text().endswith("\u2026"))
        self.assertIn(name, chip.toolTip())
        words = status.fontMetrics().horizontalAdvance(status.text())
        end = status.mapTo(self.window, status.rect().center()).x() + words // 2
        self.assertLess(end, chip.mapTo(self.window, chip.rect().topLeft()).x())


class FirstRun(HomeFixture):
    def setUp(self):
        super().setUp()
        self.conf["transcribe_provider"] = "local"

    def test_the_two_ways_sit_side_by_side_and_stack_when_narrow(self):
        self.window.resize(700, 600)
        self.window.refresh()
        self.settle()
        first, second = self.window.setup_tiles
        self.assertEqual(first.geometry().top(), second.geometry().top())
        self.assertEqual(first.size(), second.size())
        self.window.resize(480, 600)
        self.settle()
        self.assertGreater(second.geometry().top(), first.geometry().bottom())

    def test_a_wide_window_is_as_wide_as_the_other_tabs(self):
        self.window.resize(1440, 900)
        self.window.refresh()
        self.settle()
        self.assertTrue(self.window.recent_panel.isHidden())
        main = self.window._dictation_main
        self.assertEqual(main.width(), widgets.PAGE_MAX)
        self.assertAlmostEqual(main.geometry().center().x(),
                               main.parentWidget().rect().center().x(), delta=1)

    def test_the_question_stands_in_the_middle(self):
        for size in ((640, 700), (1440, 900)):
            with self.subTest(size=size):
                self.window.resize(*size)
                self.window.refresh()
                self.settle(8)
                page = self.window._dictation_page
                shown = [item.widget() for item in map(
                    self.window._dictation_layout.itemAt,
                    range(self.window._dictation_layout.count()))
                    if item.widget() and item.widget().isVisible()]
                top = min(widget.geometry().top() for widget in shown)
                bottom = max(widget.geometry().bottom() for widget in shown)
                self.assertAlmostEqual(top, page.height() - bottom, delta=30)

    def test_the_invitation_says_what_the_key_waits_for(self):
        for state, words, offered in (
                ("live", "in any program and start talking.", False),
                ("login", "works after you log in again", True),
                ("missing", "is not installed yet", True)):
            with self.subTest(state=state), \
                    mock.patch.object(self.settings, "shortcut_state", return_value=state), \
                    mock.patch.object(self.window, "_keys", return_value=["Ctrl", "Space"]):
                self.window._set_up()
                self.assertIn(words, self.window.capture_hint.accessibleName())
                self.assertEqual(self.window.setup_shortcut.isHidden(), not offered)

    def test_a_key_that_does_not_work_yet_is_said_after_the_first_recording_too(self):
        window = self.window
        with mock.patch.object(self.settings, "shortcut_state", return_value="missing"), \
                mock.patch.object(window, "_keys", return_value=["Ctrl", "Space"]):
            window._set_up()
            self.controller.state, self.controller.recording = "recording", True
            window.refresh()
            # It cannot stop this recording, so nothing says that it would.
            self.assertFalse(window.capture_hint.isVisible())
            self.assertTrue(window.setup_shortcut.isHidden())
            self.controller.state, self.controller.recording = "idle", False
            self.controller.home_messages["dictation"] = "Transcript ready"
            window.refresh()
            self.assertIn("is not installed yet", window.capture_hint.text())
            self.assertFalse(window.setup_shortcut.isHidden())
            with mock.patch.object(self.settings, "_install_shortcut") as install:
                window.setup_shortcut.click()
            install.assert_called_once_with("toggle")

    def test_a_key_that_waits_for_the_login_can_work_now(self):
        window = self.window
        with mock.patch.object(self.settings, "shortcut_state", return_value="login"), \
                mock.patch.object(window, "_keys", return_value=["Ctrl", "Space"]), \
                mock.patch.object(self.settings, "work_now") as now:
            window._refresh_setup_hint()
            self.assertEqual(window.setup_shortcut.text(), "Use the shortcut now")
            window.setup_shortcut.click()
        now.assert_called_once_with()

    def test_a_key_taken_off_on_purpose_is_not_asked_for(self):
        with mock.patch.object(self.window, "_keys", return_value=[]):
            self.window._refresh_setup_hint()
            self.assertTrue(self.window.setup_shortcut.isHidden())


class FirstRunWithAGraphicsCard(HomeFixture):
    GRAPHICS = "Vulkan"

    def test_this_computer_comes_first(self):
        self.assertEqual([tile.title.text() for tile in self.window.setup_tiles],
                         ["On this computer", "Cloud service"])


class EmptyLists(HomeFixture):
    """A list with nothing in it says so, over the whole page."""

    def test_no_history_hides_the_reader_and_the_search(self):
        self.window.resize(1440, 900)
        self.window.show_mode("history")
        self.settle()
        self.assertTrue(self.settings.history_empty.isVisible())
        self.assertEqual(self.settings.history_empty.label.text(), "Nothing here yet.")
        self.assertTrue(self.window.history_reader.isHidden())
        # The way out of an empty list: the first dictation.
        button = self.settings.history_empty.button
        self.assertEqual(button.text(), "Start dictating")
        button.click()
        self.assertEqual(self.window.mode, "dictation")
        self.controller.start.assert_called_once()

    def test_a_search_that_finds_nothing_can_be_cleared(self):
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "An entry"})
        self.window.resize(1440, 900)
        self.window.show_mode("history")
        self.settle()
        self.assertFalse(self.window.history_reader.isHidden())
        field = self.settings.history_search.width()
        self.settings.history_search.setText("invoice")
        self.settle()
        self.assertEqual(self.settings.history_empty.label.text(),
                         "No results for \u201cinvoice\u201d.")
        # Neither the search field nor the reader moves away under a search.
        self.assertFalse(self.window.history_reader.isHidden())
        self.assertEqual(self.settings.history_search.width(), field)
        self.settings.history_empty.button.click()
        self.settle()
        self.assertEqual(self.settings.history_search.text(), "")
        self.assertTrue(self.settings.history.isVisible())
        self.assertFalse(self.window.history_reader.isHidden())

    def test_no_meetings(self):
        self.window.show_mode("meeting")
        self.settle()
        self.assertTrue(self.settings.minutes_empty.isVisible())
        self.assertFalse(self.settings.minutes_view.isVisible())
        # One button, and it stands where the list will be.
        self.assertFalse(self.window.meeting_button.isVisible())
        button = self.settings.minutes_empty.button
        self.assertEqual((button.text(), button.objectName()), ("Record a meeting", "primary"))
        button.click()
        self.controller._toggle_meeting.assert_called_once_with()


class Minutes(HomeFixture):
    def test_the_way_to_a_window_is_there_while_the_reader_is_small(self):
        self.save_meeting()
        self.window.show_mode("meeting")
        for width, offered in ((640, True), (1440, False), (640, True)):
            with self.subTest(width=width):
                self.window.resize(width, 800)
                self.settle(8)
                self.settings.minutes_list.setCurrentRow(0)
                self.settle()
                self.assertEqual(self.window.minutes_open.isHidden(), not offered)

    def open(self):
        self.save_meeting()
        self.window.show_mode("meeting")
        self.settle()

    def test_a_key_is_asked_for_only_where_the_minutes_need_it(self):
        with mock.patch.object(type(self.conf), "openrouter_key", return_value=""):
            for provider, asked in (("openrouter", True), ("local", False), ("claude", False)):
                self.conf["meeting_provider"] = provider
                self.window._refresh_meeting()
                with self.subTest(provider=provider):
                    self.assertEqual("OpenRouter" in self.window.meeting_hint.text(), asked)

    def test_the_newest_meeting_is_open(self):
        self.open()
        self.assertIn("The release date stays.", self.settings.minutes_view.toPlainText())

    def test_the_marker_is_neither_shown_nor_copied(self):
        self.open()
        self.assertNotIn("dikte:transcript", self.settings.minutes_view.toPlainText())
        self.settings.minutes_copy.click()
        copied = QApplication.clipboard().text()
        self.assertIn("Shall we start?", copied)
        self.assertNotIn("dikte:transcript", copied)

    def test_each_turn_is_a_paragraph_with_its_name_bold(self):
        self.open()
        lines = self.settings.minutes_view.toPlainText().splitlines()
        self.assertIn("[00:04] Ada: Shall we start?", lines)
        self.assertIn("[00:11] Team: Yes, go ahead.", lines)
        cursor = self.settings.minutes_view.document().find("Ada:")
        self.assertGreater(cursor.charFormat().fontWeight(), QFont.Weight.Normal)

    def test_a_live_meeting_has_both_meters_and_no_minutes_buttons(self):
        self.save_meeting()
        self.window.resize(640, 580)
        self.controller.meeting_state = "recording"
        self.window.show_mode("meeting")
        self.settle()
        self.assertTrue(self.settings.minutes_bar.isHidden())
        panel = self.window.meeting_live
        for meter in (self.window.mic_meter, self.window.system_meter):
            self.assertTrue(meter.isVisible())
            bottom = meter.mapTo(panel, meter.rect().bottomLeft()).y()
            self.assertLess(bottom, panel.height())


    def failed(self, error="Out of credit (HTTP 402)", audio=True):
        base = "20261110-140000"
        cfg.MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
        cfg.save_meeting({"base": base, "ts": "2026-11-10 14:00:00", "duration": 1080,
                          "title": "", "status": "failed", "error": error})
        if audio:
            cfg.meeting_paths(base)[1].write_bytes(b"RIFF0000WAVE")
        self.window.show_mode("meeting")
        self.settle()

    def buttons(self):
        page = self.window.mode_pages["meeting"]
        return [button for button in page.findChildren(QPushButton) if button.isVisible()]

    def test_a_failed_meeting_says_why_and_offers_what_can_solve_it(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed()
        notice = self.settings.minutes_trouble.notice
        self.assertTrue(notice.isVisible())
        self.assertIn("Out of credit", notice.text())
        self.assertNotIn("HTTP", notice.text())
        self.assertIn("HTTP 402", notice.toolTip())
        self.assertIn("kept", notice.text())
        # One strip, as elsewhere: the cause, the recording and the buttons.
        block = self.settings.minutes_trouble
        self.assertEqual(notice.objectName(), "noticeDanger")
        for button in (block.retry, block.settings, block.more):
            self.assertTrue(button.isVisible())
            self.assertTrue(notice.isAncestorOf(button))
        self.assertFalse(self.settings.minutes_bar.isVisible())
        self.assertFalse(self.settings.minutes_copy.isVisible())
        self.assertFalse(self.window.meeting_error.isVisible())

    def test_minutes_can_be_called_off_while_another_meeting_is_read(self):
        self.save_meeting()
        self.settings.meetings = SimpleNamespace(running_base="", busy=True, stopping=False,
                                                 stop=mock.Mock(return_value=True))
        self.controller.meeting_state = "working"
        self.window.show_mode("meeting")
        self.window.refresh()
        self.settle()
        self.assertFalse(self.window.meeting_stop.isVisible())
        self.settings.minutes_list.setCurrentRow(1)
        for width in (440, 720, 1440):
            with self.subTest(width=width):
                self.window.resize(width, 640)
                self.window.refresh()
                self.settle(8)
                self.assertTrue(self.window.meeting_stop.isVisible())
                words = self.window.meeting_hint
                self.assertGreaterEqual(words.width(), words.sizeHint().width())
        self.window.meeting_stop.click()
        self.settings.meetings.stop.assert_called_once_with()
        self.controller.meeting_state = "idle"
        self.window.refresh()
        self.assertFalse(self.window.meeting_stop.isVisible())
        self.assertNotIn("record again", self.window.meeting_hint.text())

    def test_a_failed_meeting_with_a_transcript_offers_the_same_over_it(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed("Bad key (HTTP 401)")
        cfg.meeting_paths("20261110-140000")[0].write_text("**Me:** Hello.", encoding="utf-8")
        self.settings._show_minutes()
        self.settle()
        settings = self.settings
        self.assertIs(settings.minutes_reader.currentWidget(), settings.minutes_view)
        for button in (settings.minutes_again, settings.minutes_settings):
            self.assertTrue(button.isVisible())
            self.assertTrue(settings.minutes_notice.isAncestorOf(button))
        self.assertFalse(settings.minutes_retry.isVisible())
        self.assertTrue(settings.minutes_copy.isVisible())

    def test_a_refused_key_offers_the_settings_after_another_try(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed("Bad key (HTTP 401)")
        block = self.settings.minutes_trouble
        self.assertTrue(block.settings.isVisible())
        self.assertLess(block.retry.x(), block.settings.x())

    def test_another_failure_is_tried_again(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed("No answer for 60 s.")
        self.assertIn("Try again", [button.text() for button in self.buttons()])
        self.assertNotIn("Open model settings", [button.text() for button in self.buttons()])

    def test_a_credit_failure_leads_to_the_minutes_model_and_a_key_failure_to_the_key(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed()
        self.settings.minutes_trouble.settings.click()
        self.assertEqual(self.settings.current_page(), "meeting")
        self.failed("Bad key (HTTP 401)")
        self.settings._load_minutes()
        self.assertEqual(self.settings.show_minutes_model(), "api")

    def test_a_failed_meeting_with_no_recording_has_nothing_to_retry(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed(audio=False)
        self.assertIn("The recording is gone.", self.settings.minutes_trouble.notice.text())
        self.assertNotIn("Try again", [button.text() for button in self.buttons()])
        self.assertEqual(self.window.meeting_button.objectName(), "primary")

    def test_minutes_being_written_show_progress_and_a_row(self):
        self.save_meeting()
        self.controller.meeting_state = "working"
        self.window.show_mode("meeting")
        self.window.refresh()
        self.settle()
        self.assertTrue(self.window.meeting_progress.isVisible())
        # The button says there why it waits, and the row what is going on.
        self.assertEqual(self.window.meeting_hint.text(),
                         "You can record again once the minutes are done.")
        self.assertTrue(self.window.meeting_hint.isVisible())
        self.assertIn("writing the minutes",
                      self.settings.minutes_list.item(0).data(widgets.META_ROLE))
        # Where the minutes will be, over the bar; the title goes on counting.
        self.assertRegex(self.window.meeting_stage.text(), r"\d s$")
        # As many as the list shows, the one being written included.
        self.assertEqual(self.window.meeting_status.text(), "2 meetings")
        self.settings.minutes_list.setCurrentRow(1)
        self.window.refresh()
        self.assertRegex(self.window.meeting_status.text(), r"\d s$")
        self.settings.minutes_list.setCurrentRow(0)
        row = self.settings.minutes_list.item(0)
        self.assertEqual(row.data(widgets.BODY_ROLE), "New meeting")
        self.assertIs(self.settings.minutes_reader.currentWidget(),
                      self.settings.minutes_working)
        self.controller.meeting_state = "idle"
        self.window.refresh()
        self.settle()
        self.assertFalse(self.window.meeting_progress.isVisible())
        self.assertEqual(self.settings.minutes_list.count(), 1)
        self.assertIs(self.settings.minutes_reader.currentWidget(),
                      self.settings.minutes_view)

    def test_a_meeting_without_a_title_is_named_by_its_time(self):
        self.settings.meetings = SimpleNamespace(running_base="", busy=False)
        self.failed()
        row = self.settings.minutes_list.item(0)
        self.assertRegex(row.data(widgets.BODY_ROLE), r"14:00 meeting$")
        self.assertNotIn("14:00", row.data(widgets.META_ROLE))

    def test_writing_the_minutes_can_be_called_off(self):
        self.save_meeting()
        run = self.settings.meetings = SimpleNamespace(
            running_base="", busy=False, stopping=False, stop=mock.Mock(return_value=True))
        self.controller.meeting_state = "working"
        self.window.show_mode("meeting")
        self.settle()
        button = self.settings.minutes_working.button
        # The recorder is still closing its file: nothing to stop yet.
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isEnabled())
        run.busy = True
        self.window.refresh()
        button.click()
        run.stop.assert_called_once_with()
        run.stopping = True
        self.window.refresh()
        self.assertFalse(button.isEnabled())
        self.assertIn("Stopping", self.window.meeting_stage.text())

    def test_the_list_starts_at_the_same_height_while_minutes_are_written(self):
        self.save_meeting()
        self.window.show_mode("meeting")
        tops = []
        for state in ("idle", "working"):
            self.controller.meeting_state = state
            self.window.refresh()
            self.window.meeting_hint.hide()  # nothing to set up first
            self.settle(8)
            listing = self.settings.minutes_list
            tops.append(listing.mapTo(self.window, listing.rect().topLeft()).y())
        self.assertEqual(*tops)

    def test_the_list_opens_with_whole_meetings(self):
        """Three of them, and two where the minutes need the height."""
        for day in range(1, 6):
            self.save_meeting(base=f"2026110{day}-140000")
        self.window.show_mode("meeting")
        listing = self.settings.minutes_list
        for height, rows in ((640, 3), (580, 2)):
            with self.subTest(height=height):
                self.window.resize(640, height)
                self.settle(8)
                last, cut = (listing.visualItemRect(listing.item(row))
                             for row in (rows - 1, rows))
                seen = listing.viewport().height()
                self.assertAlmostEqual(seen, last.bottom(), delta=3)
                self.assertLess(seen, cut.top() + 3)
                self.assertGreater(listing.verticalScrollBar().maximum(), 0)

    def test_a_notice_over_the_list_cuts_no_meeting_in_half(self):
        for day in range(1, 6):
            self.save_meeting(base=f"2026110{day}-140000")
        self.controller.discarded_meeting = lambda: True
        self.window.show_mode("meeting")
        listing = self.settings.minutes_list
        for height in range(580, 700, 12):
            with self.subTest(height=height):
                self.window.resize(720, height)
                self.settle(8)
                seen = listing.viewport().height()
                bottoms = [listing.visualItemRect(listing.item(row)).bottom() for row in range(5)]
                self.assertLessEqual(min(abs(seen - bottom) for bottom in bottoms), 4)

    def test_the_meeting_going_on_leaves_the_height_to_its_meters(self):
        for day in range(1, 6):
            self.save_meeting(base=f"2026110{day}-140000")
        self.window.resize(640, 640)
        self.window.show_mode("meeting")
        self.settle(8)
        listing = self.settings.minutes_list
        before = listing.height()
        self.controller.meeting_state = "recording"
        self.window.refresh()
        self.settle(8)
        # Its own row and the one after it, both whole.
        self.assertLess(listing.height(), before - 50)
        second = listing.visualItemRect(listing.item(1))
        self.assertGreaterEqual(listing.viewport().height(), second.bottom() - 3)
        # Reading another one meanwhile brings the list back, and the button
        # that ends the recording to the title, where it is in sight.
        window = self.window
        self.assertFalse(window.meeting_button.isVisible())
        listing.setCurrentRow(1)
        self.settle(8)
        self.assertTrue(window.meeting_button.isVisible())
        self.assertFalse(window.meeting_finish.isVisible())
        self.assertAlmostEqual(listing.height(), before, delta=2)

    def test_a_meeting_is_ended_under_its_meters(self):
        window = self.window
        # No line under the title that asks for a key.
        self.conf["openrouter_api_key"] = "test"
        self.save_meeting()
        window.show_mode("meeting")
        window.resize(720, 640)
        window.refresh()
        self.settle(8)
        listing = self.settings.minutes_list
        top = listing.mapTo(window, QPoint(0, 0)).y()
        self.controller.meeting_state = "recording"
        for width in (440, 720, 1440):
            with self.subTest(width=width):
                window.resize(width, 640)
                window.refresh()
                self.settle(8)
                keep, drop = window.meeting_finish, window.meeting_cancel
                self.assertTrue(keep.isVisible() and drop.isVisible())
                self.assertFalse(window.meeting_button.isVisible())
                self.assertEqual(keep.objectName(), "primary")
                below = window.system_meter.mapTo(window, QPoint(0, window.system_meter.height()))
                self.assertGreater(keep.mapTo(window, QPoint(0, 0)).y(), below.y())
                self.assertGreater(drop.geometry().left(), keep.geometry().right())
                self.assertEqual(drop.height(), keep.height())
                self.assertLessEqual(drop.geometry().right(), window.meeting_live.width())
                # The title's line is as high without a button on it.
                self.assertEqual(listing.mapTo(window, QPoint(0, 0)).y(), top)
        # A font too large for both puts the way to keep it first.
        with mock.patch.object(window.meeting_cancel, "width", return_value=2000):
            window._arrange_meeting_ends()
        self.settle(8)
        self.assertGreater(drop.geometry().top(), keep.geometry().bottom())
        self.controller._toggle_meeting = mock.Mock()
        keep.click()
        self.controller._toggle_meeting.assert_called_once_with()

    def test_a_discarded_meeting_can_be_taken_back(self):
        window = self.window
        self.save_meeting()
        window.show_mode("meeting")
        self.controller.meeting_state = "recording"
        window.refresh()
        self.settle()
        self.assertTrue(window.meeting_live.isAncestorOf(window.meeting_cancel))
        self.assertTrue(window.meeting_cancel.isVisible())
        self.controller.meeting_state = "idle"
        self.controller.discarded_meeting = lambda: True
        self.controller.restore_meeting = mock.Mock()
        window.refresh()
        self.assertEqual(window.meeting_error.text(), "Recording discarded.")
        self.assertTrue(window.meeting_undo.isVisible())
        window.meeting_undo.click()
        self.controller.restore_meeting.assert_called_once_with()
        self.controller.discarded_meeting = lambda: False
        window.refresh()
        self.assertFalse(window.meeting_error.isVisible())


class LatestCard(HomeFixture):
    """In one column the card ends where the cards of the other tabs do."""

    def bottom_gap(self):
        card = self.window.latest_card
        return self.window.height() - card.mapTo(self.window, card.rect().bottomLeft()).y() - 1

    def test_the_card_goes_down_to_the_margin_and_is_never_blank(self):
        window = self.window
        for size in ((640, 580), (720, 900)):
            with self.subTest(size=size):
                window._set_result({}, {})
                window.resize(*size)
                self.settle(8)
                self.assertTrue(window.latest_empty.isVisible())
                self.assertFalse(window.latest_text.isVisible())
                empty = self.bottom_gap()
                window._set_result({"text": "Words.", "ts": "2026-11-08 10:00:00"}, {})
                self.settle(8)
                self.assertFalse(window.latest_empty.isVisible())
                self.assertTrue(window.latest_text.isVisible())
                self.assertEqual(self.bottom_gap(), empty)
                self.assertLessEqual(empty, home_ui.MARGIN + 2)


    def test_the_texts_before_it_fill_the_room_a_short_one_leaves(self):
        window = self.window
        for number in range(12):
            cfg.append_history({"ts": f"2026-11-08 09:{number:02}:00", "text": f"Text {number}."})
        cfg.append_history({"ts": "2026-11-08 09:30:00", "text": "An answer.", "mode": "ask"})
        cfg.append_history({"ts": "2026-11-08 09:31:00", "text": "", "failed": True})
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "Words."})
        window.resize(720, 640)
        window.refresh_results()
        self.settle(8)
        listing = window.earlier_list
        disc = window.capture_button.mapTo(window, QPoint(0, 0))
        shown = [listing.item(row).text() for row in range(listing.count())
                 if not listing.isRowHidden(row)]
        self.assertTrue(listing.isVisible())
        self.assertGreaterEqual(len(shown), 2)
        self.assertEqual(shown, [f"Text {11 - row}." for row in range(len(shown))])
        # Whole rows, inside the card, which still ends at the margin.
        self.assertEqual(listing.height(), len(shown) * listing.sizeHintForRow(0))
        self.assertLessEqual(window.earlier.geometry().bottom(), window.latest_card.height() - 8)
        self.assertLessEqual(self.bottom_gap(), home_ui.MARGIN + 2)
        # Reached with the keyboard, a row says so until it is left.
        listing.setFocus(Qt.FocusReason.TabFocusReason)
        QApplication.sendEvent(listing, QFocusEvent(QEvent.Type.FocusIn,
                                                    Qt.FocusReason.TabFocusReason))
        self.assertTrue(listing.item(0).isSelected())
        QApplication.sendEvent(listing, QFocusEvent(QEvent.Type.FocusOut))
        self.assertFalse(listing.item(0).isSelected())
        window._open_recent(listing.item(1))
        self.assertEqual(window.mode, "history")
        self.assertEqual(self.settings._selected_rows()[0]["text"], "Text 10.")
        # A long text takes the room, and nothing moves over it.
        window.show_mode("dictation")
        window._set_result({"text": "Words. " * 400, "ts": "2026-11-08 11:00:00"}, {})
        self.settle(8)
        self.assertFalse(listing.isVisible())
        self.assertEqual(window.capture_button.mapTo(window, QPoint(0, 0)), disc)
        window.resize(1440, 900)
        window._set_result({"text": "Words.", "ts": "2026-11-08 11:01:00"}, {})
        self.settle(8)
        self.assertTrue(window.recent_panel.isVisible())
        self.assertFalse(listing.isVisible())


class CaptureStrip(HomeFixture):
    def test_a_notice_never_touches_the_profile_chip_or_the_button(self):
        self.conf["profiles"] = [{"name": "Mail"}]
        self.controller.home_messages["dictation"] = "Failed: No answer for 60 s."
        self.window.refresh()
        self.assertTrue(self.window.profile_chip.isVisible())
        for width in (560, 620, 640, 800, 1440):
            with self.subTest(width=width):
                self.window.resize(width, 580)
                self.settle(8)
                notice, chip = self.window.capture_error.notice, self.window.profile_chip
                self.assertTrue(notice.isVisible())
                top = notice.mapTo(self.window, notice.rect().topLeft()).y()
                if self.window._chip_corner.isHidden():
                    self.assertGreaterEqual(
                        top, chip.mapTo(self.window, chip.rect().bottomLeft()).y())
                button = self.window.capture_button
                self.assertGreaterEqual(button.mapTo(self.window, button.rect().topLeft()).y(),
                                        top + notice.height())


class HistoryRows(HomeFixture):
    """A row's text leaves the room of its actions free whether they are
    drawn or not, so nothing in it moves under the pointer."""

    def test_a_row_keeps_its_height_under_the_mouse(self):
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "A few words. " * 40})
        self.window.resize(640, 580)
        self.window.show_mode("history")
        self.settle()
        listing = self.settings.history
        delegate = listing.itemDelegate()
        index = listing.model().index(0, 0)
        width = listing.viewport().width()
        room = delegate.action_rects(listing.visualItemRect(listing.item(0)),
                                     delegate.actions_for(index))
        self.assertTrue(room)
        # The buttons stand under the text, not beside it: 5 px of each is the
        # room around its glyph.
        self.assertGreater(delegate._text_width(width, index), min(r.left() for r in room))
        _body, meta = delegate._fonts(QStyleOptionViewItem())
        words = (listing.visualItemRect(listing.item(0)).bottom() - delegate.PAD_V
                 - QFontMetrics(meta).height() - 3)
        # One more where a font's height is rounded the other way (Windows).
        self.assertGreaterEqual(min(r.top() for r in room) + 6, words)
        before = listing.visualItemRect(listing.item(0)).height()
        listing.setCurrentRow(0)
        self.settle()
        self.assertEqual(listing.visualItemRect(listing.item(0)).height(), before)


class PageEdges(HomeFixture):
    """The Dictation tab starts and ends where the tab bar over it does."""

    def edges(self, *parts):
        first, last = parts[0], parts[-1]
        return (first.mapTo(self.window, first.rect().topLeft()).x(),
                last.mapTo(self.window, last.rect().topRight()).x())

    def test_the_card_and_the_notice_share_the_tab_bars_edges(self):
        cfg.append_history({"ts": "2026-11-08 09:00:00", "text": "An earlier one."})
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "A few words."})
        self.window.refresh_results()
        window = self.window
        for width in (640, 720, 1440):
            for state, message in (("idle", ""), ("recording", ""), ("busy", ""),
                                   ("idle", "Failed: Timed out")):
                with self.subTest(width=width, state=state, message=message):
                    window.resize(width, 760)
                    self.controller.state = state
                    self.controller.recording = state == "recording"
                    self.controller.home_messages["dictation"] = message
                    window.refresh()
                    self.settle(8)
                    tabs = self.edges(window.segments, window.settings_button)
                    beside = window.recent_panel.isVisible()
                    self.assertEqual(beside, width == 1440)
                    right = window.recent_card if beside else window.latest_card
                    self.assertEqual(self.edges(window.latest_card, right), tabs)
                    if message:
                        notice = window.capture_error.notice
                        self.assertTrue(notice.isVisible())
                        self.assertEqual(self.edges(notice), self.edges(window.latest_card))

    def test_beside_recent_the_profile_chip_is_in_the_corner(self):
        self.conf["profiles"] = [{"name": "Mail"}]
        cfg.append_history({"ts": "2026-11-08 09:00:00", "text": "An earlier one."})
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "A few words."})
        self.window.refresh_results()
        for width, corner in ((1440, True), (640, False), (1440, True)):
            self.window.resize(width, 900)
            self.window.refresh()
            self.settle(8)
            chip = self.window.profile_chip
            self.assertTrue(chip.isVisible())
            self.assertEqual(chip.parentWidget() is self.window._chip_corner, corner)


class SmallerThings(HomeFixture):
    def test_the_footer_of_every_dialog_ends_with_the_primary(self):
        from dikte import profiles_ui, setup_ui
        for dialog in (setup_ui.SetupDialog(self.settings, "cloud"),
                       setup_ui.SetupDialog(self.settings, "local"),
                       profiles_ui.EntryDialog(self.settings, "recipe", "Recipe")):
            self.addCleanup(dialog.deleteLater)
            dialog.show()
            self.settle()
            footer = [button for button in dialog.findChildren(QPushButton)
                      if button.isVisible()
                      and button.text() in ("Cancel", "Close")]
            primary = [button for button in dialog.findChildren(QPushButton)
                       if button.isVisible() and button.objectName() == "primary"]
            self.assertEqual((len(footer), len(primary)), (1, 1))
            self.assertLess(footer[0].mapTo(dialog, footer[0].rect().topLeft()).x(),
                            primary[0].mapTo(dialog, primary[0].rect().topLeft()).x())

    def test_the_folder_chip_says_the_folder_and_its_tooltip_the_path(self):
        from dikte import assistant
        self.conf["assistant_provider"] = "claude"
        with mock.patch.object(assistant, "working_dir",
                               return_value="/home/ada/projects/recipes"):
            self.window.refresh()
        chips = {chip.full: chip.toolTip() for chip in self.window.ask_scope.chips}
        self.assertIn("recipes", chips)
        self.assertIn("/home/ada/projects/recipes", chips["recipes"])

    def test_a_refused_key_is_said_whole_and_ready_to_be_replaced(self):
        from dikte import api, setup_ui
        dialog = setup_ui.SetupDialog(self.settings, "cloud")
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        dialog.key.setText("sk-or-wrong")
        self.settle()
        before = dialog.height()
        dialog._tested = dialog.provider()
        dialog._on_checked(False, setup_ui.refusal("openrouter", api.ApiError("no", 401)))
        self.settle()
        notice = dialog.answer.notice
        self.assertEqual(notice.text(), "OpenRouter rejected this key. Check the key.")
        self.assertIn("HTTP 401", notice.toolTip())
        self.assertGreaterEqual(notice.label.height(),
                                notice.label.heightForWidth(notice.label.width()))
        self.assertEqual(len(dialog.key.selectedText()), len("sk-or-wrong"))
        self.assertGreater(dialog.height(), before)
        dialog._answer()
        self.settle()
        self.assertEqual(dialog.height(), before)

    def test_another_failure_keeps_its_own_words(self):
        from dikte import api, setup_ui
        self.assertEqual(setup_ui.refusal("openrouter", api.ApiError("Out of credit", 402)),
                         "Out of credit")


class Outcomes(HomeFixture):
    """What the strip under the button says once a dictation is over."""

    def end(self, message, outcome=""):
        self.controller.home_messages.update(dictation=message, dictation_outcome=outcome)
        self.window.refresh()
        self.settle()

    def test_an_uncleaned_text_is_an_outcome_first_and_a_cause_second(self):
        cfg.append_history({"ts": "2026-11-08 09:00:00", "failed": True, "error": "Timed out"})
        cfg.append_history({"ts": "2026-11-08 10:00:00", "text": "Raw words", "raw": "Raw words"})
        self.window.refresh_results()
        self.end("Completed with a warning: OpenRouter is rate limiting you (HTTP 429). "
                 "Try again in a moment.", "The text was pasted without cleanup.")
        notice = self.window.capture_error.notice
        self.assertEqual(notice.text(), "The text was pasted without cleanup. "
                                        "OpenRouter is rate limiting you.")
        self.assertEqual(notice.objectName(), "notice")
        self.assertIn("HTTP 429", notice.toolTip())
        self.assertTrue(self.window.capture_retry.isHidden())
        self.assertEqual(self.window.capture_details.text(), "Show in history")
        self.window.capture_details.click()
        self.assertEqual(self.window.mode, "history")
        self.assertEqual(self.settings.history.currentRow(), 0)

    def test_an_account_problem_leads_to_the_settings_that_solve_it(self):
        self.end("Completed with a warning: Out of credit (HTTP 402)",
                 "The text was pasted without cleanup.")
        self.assertEqual(self.window.capture_details.text(), "Open settings")
        self.assertEqual(self.window._account_page, "editing")
        self.end("Failed: Bad key (HTTP 401)")
        self.assertEqual(self.window._account_page, "api")
        self.end("Failed: No answer for 60 s.")
        self.assertEqual(self.window._account_page, "")
        self.assertEqual(self.window.capture_details.text(), "Show in history")

    def test_a_discarded_recording_can_be_taken_back(self):
        self.controller.discarded = lambda: True
        self.controller.restore_discarded = mock.Mock()
        self.end("Recording discarded.")
        notice = self.window.capture_error.notice
        self.assertTrue(notice.isVisible())
        self.assertEqual((notice.objectName(), notice.text()),
                         ("noticeInfo", "Recording discarded."))
        self.assertTrue(self.window.capture_details.isHidden())
        self.window.capture_undo.click()
        self.controller.restore_discarded.assert_called_once_with()
        self.controller.discarded = lambda: False
        self.window.refresh()
        self.assertTrue(self.window.capture_undo.isHidden())

    def test_starting_over_takes_a_second_press_beside_discard(self):
        self.controller.state, self.controller.recording = "recording", True
        self.window.refresh()
        self.settle()
        restart = self.window.start_over_action
        self.assertEqual(self.window.cancel_button.menu().actions(), [restart])
        self.assertEqual(restart.text(), "Start over")
        self.assertIn("Discard", restart.toolTip())
        self.window.cancel_button.click()
        self.controller._cancel.assert_called_once()
        self.controller._start_over.assert_not_called()

        def middle(widget):
            return widget.mapTo(self.window, widget.rect().center())
        stop = middle(self.window.capture_button)
        self.assertEqual(self.window.pause_button.size(), self.window.cancel_button.size())
        # Each says what it does, not only in a tooltip.
        self.assertEqual((self.window.pause_button.text(), self.window.cancel_button.text()),
                         ("Pause", "Discard"))
        self.assertAlmostEqual(stop.x() - middle(self.window.pause_button).x(),
                               middle(self.window.cancel_button).x() - stop.x(), delta=2)


class HistoryDays(HomeFixture):
    def test_the_day_stands_over_the_first_row_of_each(self):
        today = datetime.datetime.now().replace(hour=0, minute=1)
        yesterday = today - datetime.timedelta(days=1)
        for when, text in ((yesterday, "old bread"), (yesterday, "old milk"),
                           (today, "new bread"), (today, "new milk")):
            cfg.append_history({"ts": when.strftime("%Y-%m-%d %H:%M:%S"), "text": text})
        self.window.show_mode("history")
        history = self.settings.history

        def days():
            return [history.item(row).data(widgets.DAY_ROLE) for row in range(history.count())]
        self.assertEqual(days(), ["Today", "", "Yesterday", ""])
        self.assertEqual(history.item(0).data(widgets.META_ROLE), "00:01")
        self.assertTrue(history.item(1).data(widgets.LAST_ROLE))
        # Over the first the search lets through.
        self.settings.history_search.setText("bread")
        self.assertEqual([day for row, day in enumerate(days())
                          if not history.item(row).isHidden()], ["Today", "Yesterday"])

    def test_the_text_of_a_row_has_the_whole_width(self):
        cfg.append_history({"ts": "2026-11-12 10:00:00", "text": "word " * 60})
        self.window.show_mode("history")
        self.settle()
        history = self.settings.history
        delegate, index = history.itemDelegate(), history.model().index(0, 0)
        width = history.viewport().width()
        self.assertEqual(delegate._text_width(width, index),
                         width - 2 * delegate.PAD_H - delegate._lead())
        # Its buttons are level with the line under the text.
        rect = history.visualRect(index)
        for spot in delegate.action_rects(rect, [None, None]):
            self.assertGreater(spot.center().y(), rect.center().y() + 8)
            self.assertLess(spot.bottom(), rect.bottom())


class AssistantLayout(HomeFixture):
    def test_the_empty_assistant_gives_examples_it_can_do(self):
        self.window.show_mode("ask")
        self.settle()
        words = [example.text() for example in self.window.ask_examples]
        self.assertIn("folder", words[2])
        self.assertTrue(all(example.isVisible() for example in self.window.ask_examples))
        # Only answering, it is not asked to read files.
        self.window.conf["assistant_provider"] = "openrouter"
        self.window.refresh()
        self.assertNotIn("folder", self.window.ask_examples[2].text())
        self.window.resize(440, 400)
        self.window.refresh()
        self.assertEqual([example.isVisible() for example in self.window.ask_examples],
                         [True, False, False])

    def test_the_facts_fit_the_narrowest_window(self):
        self.window.resize(440, 580)
        self.window.show_mode("ask")
        self.settle()
        row = self.window.ask_scope
        self.assertLessEqual(row.minimumSizeHint().width(), 440 - 2 * home_ui.MARGIN)
        for chip in row.chips:
            self.assertTrue(chip.property("opens"))

    def test_the_recording_buttons_fit_the_narrowest_empty_card(self):
        self.controller.ask_state, self.controller.recording = "recording", True
        self.window.resize(440, 580)
        self.window.show_mode("ask")
        self.window.refresh()
        self.settle()
        page = self.window.mode_pages["ask"]
        self.assertEqual(self.window.ask_pane.objectName(), "card")
        self.assertLessEqual(page.widget().minimumSizeHint().width(), page.viewport().width())
        for button in (self.window.ask_pause, self.window.ask_cancel):
            # The padding has the pixel that macOS's wider letters are over.
            self.assertGreaterEqual(button.width() + 1, button.sizeHint().width())

    def test_an_unrestricted_assistant_is_never_shown_as_guarded(self):
        self.conf["assistant_provider"] = "codex"
        self.window.show_mode("ask")
        i18n.set_language("tr")
        self.addCleanup(i18n.set_language, "en")
        for sandbox, glyph, words in (("danger-full-access", "warning", "Sınırsız izin"),
                                      ("read-only", "shield", "Salt okuma")):
            self.conf["assistant_codex_sandbox"] = sandbox
            self.window.resize(440, 580)
            self.settle()
            self.window.refresh()
            chip = self.window.ask_scope.chips[1]
            self.assertEqual(self.window.ask_scope._spec[0][1][0], glyph)
            self.assertEqual(chip.full, words)
            self.assertEqual(chip.text(), words)  # nothing cut off
            self.assertEqual(chip.property("risk"), glyph == "warning")

    def test_an_empty_conversation_is_a_card_like_every_empty_tab(self):
        self.window.show_mode("ask")
        for width in (640, 1440):
            self.window.resize(width, 700)
            self.settle()
            self.assertEqual(self.window.ask_pane.objectName(), "card")
        cfg.append_history({"ts": datetime.datetime.now().isoformat(sep=" ", timespec="seconds"),
                            "text": "Done.", "mode": "ask", "question": "Do it."})
        self.window.refresh_results()
        self.window.refresh()
        self.assertEqual(self.window.ask_pane.objectName(), "pane")
        self.window.resize(640, 700)
        self.settle()
        self.assertEqual(self.window.ask_pane.objectName(), "")

    def test_with_nothing_asked_the_button_stands_under_the_invitation(self):
        for width in (640, 1440):
            with self.subTest(width=width):
                self.window.resize(width, 800)
                self.window.show_mode("ask")
                self.settle()
                window = self.window
                self.assertTrue(window.ask_empty.isVisible())
                self.assertFalse(window.ask_thread.isVisible())
                self.assertFalse(window.ask_new.isVisible())
                bottom = window.ask_empty.mapTo(
                    window, window.ask_empty.rect().bottomLeft()).y()
                top = window.ask_button.mapTo(window, window.ask_button.rect().topLeft()).y()
                self.assertLess(0 <= top - bottom and top - bottom, 60)
                self.assertLess(top, window.height() * 0.65)

    def test_what_it_runs_with_leads_to_where_it_is_chosen(self):
        window = self.window
        self.conf["assistant_provider"] = "claude"
        window.show_mode("ask")
        window.refresh()
        # Who answers comes first at every width, with the same parts after it.
        narrow = [chip.toolTip() for chip in window.ask_scope.chips]
        self.assertIn("Claude", narrow[0])
        window.resize(1440, 800)
        self.settle()
        chips = window.ask_scope.chips
        self.assertEqual([chip.toolTip() for chip in chips], narrow)
        self.assertIn("Claude", chips[0].text())
        for chip, page in zip(chips, ("assistant", "assistant", "shortcuts", "assistant")):
            self.settings.show_page("general")
            chip.click()
            self.assertEqual(self.settings.current_page(), page)

    def test_a_long_answer_keeps_all_of_its_lines(self):
        thread = self.window.ask_thread
        self.window.resize(1440, 800)
        self.window.show_mode("ask")
        thread.setVisible(True)
        text = "A sentence that goes on for a while. " * 12
        thread.set_thread([("A question", text, "10:00")])
        self.settle(8)
        label = next(part for part in thread.findChildren(QLabel) if part.text() == text)
        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        self.assertLessEqual(label.contentsRect().width(), widgets.READING_MAX)

    def test_the_next_question_is_asked_under_the_newest_answer(self):
        cfg.append_history({"ts": "2026-11-08 10:00:00", "mode": "ask", "question": "First",
                            "text": "One"})
        self.window.refresh_results()
        self.window.show_mode("ask")
        self.settle()

        def top(widget):
            return widget.mapTo(self.window, widget.rect().topLeft()).y()
        self.assertGreaterEqual(top(self.window.ask_button),
                                top(self.window.ask_thread) + self.window.ask_thread.height())
        self.controller.ask_state = "busy"
        # Said once, under the question, by the one who is doing it.
        for stage, words in (("Reading files…", "Claude is reading files"),
                             ("Transcribing…", "Transcribing")):
            self.controller.home_messages["ask_stage"] = stage
            self.window.refresh()
            self.assertRegex(self.window.ask_thread.status(), rf"^{words}, \d+ s$")
            self.assertEqual(self.window.ask_status.text(), "")


class BusyCapture(HomeFixture):
    """The page while the last recording is written out."""

    def setUp(self):
        super().setUp()
        self.window.capture_button.setFocus()
        self.controller.state = "busy"
        self.window.refresh()
        self.settle()

    def test_the_disc_is_progress_and_no_button(self):
        disc = self.window.capture_button
        self.assertTrue(disc.busy)
        self.assertRegex(disc.elapsed, r"^\d+ s$")
        self.assertEqual(disc.accessibleName(), "Transcribing")
        # Where the keyboard is stays put, and a press starts nothing.
        self.assertTrue(disc.isEnabled())
        QTest.mouseClick(disc, Qt.MouseButton.LeftButton)
        QTest.keyClick(disc, Qt.Key.Key_Space)
        self.controller.start.assert_not_called()
        self.controller.stop.assert_not_called()

    def test_a_new_recording_and_a_way_out_stand_beside_it(self):
        self.assertTrue(self.window.again_button.isVisible())
        self.assertFalse(self.window.cancel_button.isVisible())
        stop = self.window.stop_button
        self.assertTrue(stop.isVisible())
        stop.click()
        self.controller.stop_transcription.assert_called_once_with()
        self.controller.stopping = True
        self.window.refresh()
        self.assertFalse(stop.isEnabled())

    def test_nothing_beside_the_disc_moves_from_recording_to_busy(self):
        def spots():
            self.settle()
            return [slot.geometry() for slot in (self.window.left_slot, self.window.right_slot)]
        busy = spots()
        self.controller.state, self.controller.recording = "recording", True
        self.window.refresh()
        self.assertEqual(spots(), busy)


class StoppedDictation(HomeFixture):
    """What is left after a transcription was called off."""

    def setUp(self):
        super().setUp()
        audio = cfg.RECORDINGS_DIR / "kept.wav"
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(b"sound")
        self.row = {"ts": "2026-11-08 10:00:00", "failed": True, "stopped": True,
                    "error": "Stopped.", "text": "", "audio": str(audio)}
        cfg.append_history(self.row)
        cfg.append_history({"ts": "2026-11-08 11:00:00", "text": "A later one"})
        self.controller.home_messages.update(
            dictation="Stopped. The recording is kept in the history.",
            dictation_stopped=self.row)
        self.window.refresh_results()
        self.window.refresh()
        self.settle()

    def test_the_notice_is_no_error_and_leads_to_its_own_row(self):
        self.assertIn("kept in the history", self.window.capture_error.text())
        self.assertEqual(self.window.capture_retry.text(), "Try again")
        self.window.capture_details.click()
        self.assertEqual(self.window.mode, "history")
        self.assertEqual([row["ts"] for row in self.settings._selected_rows()],
                         ["2026-11-08 10:00:00"])

    def test_trying_again_takes_the_stopped_recording(self):
        asked = []
        self.settings.retry_requested.connect(asked.append)
        self.window.capture_retry.click()
        self.assertEqual([row["audio"] for row in asked], [self.row["audio"]])
        self.controller.start.assert_not_called()

    def test_its_row_is_titled_and_drawn_as_stopped(self):
        self.window.show_mode("history")
        self.settle()
        rows = [self.settings.history.item(n) for n in range(self.settings.history.count())]
        row = next(item for item in rows
                   if (item.data(Qt.ItemDataRole.UserRole) or {}).get("stopped"))
        self.assertEqual(row.data(widgets.BODY_ROLE), "Dictation stopped")
        self.assertEqual(row.data(widgets.KIND_ROLE), "stopped")
        self.assertNotIn("Failed", row.text())


class RoomInTheWindow(HomeFixture):
    def test_the_first_size_and_a_small_one(self):
        cfg.append_history({"ts": "2026-11-08 11:00:00", "text": "Words. " * 60})
        self.window.refresh_results()
        self.controller.state, self.controller.recording = "recording", True
        self.window.resize(720, 640)
        self.window.refresh()
        self.settle()
        self.assertTrue(self.window.latest_card.isVisible())
        # Where not even two lines of it fit, the card makes way while a
        # dictation runs, and is back after it.
        self.window.resize(460, 440)
        self.settle(10)
        self.assertFalse(self.window.latest_card.isVisible())
        self.controller.state, self.controller.recording = "idle", False
        self.window.refresh()
        self.settle()
        self.assertTrue(self.window.latest_card.isVisible())

    def test_the_cards_of_an_empty_tab_end_where_the_tab_bar_does(self):
        window, settings = self.window, self.settings
        cards = {"dictation": window.latest_card, "file": settings.file_split.first,
                 "meeting": settings.minutes_empty.card, "ask": window.ask_pane,
                 "history": settings.history_empty.card}

        def edges(widget):
            left = widget.mapTo(window, QPoint(0, 0)).x()
            return left, left + widget.width()
        for mode, card in cards.items():
            window.show_mode(mode)
            for width in (560, 720, 1440, 1900):
                with self.subTest(mode=mode, width=width):
                    window.resize(width, 900)
                    self.settle(10)
                    self.assertTrue(card.isVisible())
                    left, right = edges(card)
                    self.assertAlmostEqual(left, edges(window.segments)[0], delta=1)
                    self.assertAlmostEqual(right, edges(window.settings_button)[1], delta=1)
                    if mode != "file":
                        # Down to the margin, with no bare half under it.
                        bottom = card.mapTo(window, QPoint(0, card.height())).y()
                        self.assertAlmostEqual(bottom, window.height() - home_ui.MARGIN, delta=2)

    def test_the_chips_of_the_assistant_stay_under_the_tab_bar(self):
        window = self.window
        window.show_mode("ask")
        window.resize(1440, 900)
        window.refresh()
        self.settle(10)
        empty = window.ask_scope.mapTo(window, QPoint(0, 0))
        self.assertLess(empty.y(), 90)
        cfg.append_history({"ts": "2026-11-08 10:00:00", "mode": "ask", "question": "First",
                            "text": "One"})
        window.refresh_results()
        window.refresh()
        self.settle(10)
        self.assertTrue(window.ask_thread.isVisible())
        self.assertEqual(window.ask_scope.mapTo(window, QPoint(0, 0)).y(), empty.y())

    def test_chips_are_whole_where_there_is_room_and_the_folder_gives_way_first(self):
        self.conf["assistant_provider"] = "claude"
        self.conf["assistant_shortcut"] = "Ctrl+Alt+Shift+A"
        folder = cfg.HISTORY_FILE.parent / "a-folder-with-a-name"
        folder.mkdir(parents=True, exist_ok=True)
        self.conf["assistant_dir"] = str(folder)
        self.window.show_mode("ask")
        self.window.resize(1440, 800)
        self.window.refresh()
        self.settle()
        row = self.window.ask_scope
        row.setMaximumWidth(2000)  # its page stops it before that
        row.resize(2000, row.height())
        for chip in row.chips:
            self.assertEqual(chip.text(), chip.full)
        _model, permission, shortcut, last = row.chips
        whole = sum(chip.sizeHint().width() + widgets.CHIP_GAP for chip in row.chips)
        row.resize(whole - 60, row.height())
        self.assertFalse(shortcut.isHidden())
        self.assertNotEqual(last.text(), last.full)
        self.assertEqual(permission.text(), permission.full)
        # Then the shortcut goes: the page its chip opens has a tab of its own.
        row.resize(420, row.height())
        self.assertTrue(shortcut.isHidden())
        self.assertFalse(last.isHidden())
        self.assertEqual(permission.text(), permission.full)

    def test_a_meeting_shows_a_steady_dot_while_it_records(self):
        self.window.show_mode("meeting")
        self.assertFalse(self.window.meeting_dot.isVisible())
        self.controller.meeting_state = "recording"
        self.window.refresh()
        self.settle()
        self.assertTrue(self.window.meeting_dot.isVisible())
        self.assertEqual(self.settings.minutes_list.item(0).data(widgets.KIND_ROLE), "live")


class SilentMicrophone(HomeFixture):
    """A recording that brings no sound says so in its title."""

    def record(self, kind, levels):
        indicator = SimpleNamespace(levels=levels, levels2=())
        self.controller.overlay = self.controller.ask_overlay = indicator
        setattr(self.controller, kind, "recording")
        self.controller.recording = True
        self.window.refresh()
        self.window._feed_meters()
        self.window._voice_since -= home_ui.SILENT_SECONDS + 1
        self.window.refresh()

    def test_silence_from_the_start_is_said_until_something_is_heard(self):
        for kind, mode in (("state", "dictation"), ("ask_state", "ask")):
            with self.subTest(mode=mode):
                self.window.show_mode(mode)
                title = self.window.capture_status if mode == "dictation" else self.window.ask_status
                self.record(kind, [0.0] * 30)
                self.assertEqual(title.text(), "No sound  1:05")
                self.assertEqual(title.property("role"), "warn")
                self.controller.overlay.levels = [0.5] * 30
                self.window._feed_meters()
                # Quiet again: a pause for thought, not a dead microphone.
                self.controller.overlay.levels = [0.0] * 30
                self.window._feed_meters()
                self.window.refresh()
                self.assertEqual(title.text(), "Recording now  1:05")
                self.assertEqual(title.property("role"), "")
                setattr(self.controller, kind, "idle")
                self.controller.recording = False
                self.window.refresh()

    def test_silence_puts_the_way_to_another_microphone_in_the_meters_place(self):
        window, settings = self.window, self.settings
        for width in (640, 1440):
            for kind, mode, meter, source, button in (
                    ("state", "dictation", window.capture_meter, window.capture_source,
                     window.capture_button),
                    ("ask_state", "ask", window.ask_meter, window.ask_source, window.ask_button)):
                with self.subTest(mode=mode, width=width):
                    window.resize(width, 700)
                    window.show_mode(mode)
                    self.controller.overlay = self.controller.ask_overlay = SimpleNamespace(
                        levels=[0.5] * 30, levels2=())
                    setattr(self.controller, kind, "recording")
                    self.controller.recording = True
                    window.refresh()
                    self.settle()
                    self.assertTrue(meter.isVisible())
                    self.assertFalse(source.isVisible())
                    place = button.mapTo(window, QPoint(0, 0))
                    self.record(kind, [0.0] * 30)
                    self.settle()
                    self.assertFalse(meter.isVisible())
                    self.assertTrue(source.isVisible())
                    self.assertEqual(button.mapTo(window, QPoint(0, 0)), place)
                    self.controller.open_settings.reset_mock()
                    with mock.patch.object(settings.mic, "setFocus") as focus:
                        source.click()
                    self.assertEqual(settings.current_page(), "recording")
                    focus.assert_called_once()
                    self.controller.open_settings.assert_called_once_with()
                    setattr(self.controller, kind, "idle")
                    self.controller.recording = False
                    window.refresh()
                    self.assertFalse(source.isVisible())

    def test_a_silent_side_of_a_meeting_leads_to_its_own_source(self):
        window, settings = self.window, self.settings
        self.controller.overlay = SimpleNamespace(levels=[0.5] * 22, levels2=[0.5] * 22)
        window.show_mode("meeting")
        self.controller.meeting_state = "recording"
        window.refresh()
        window._feed_meters()
        self.assertEqual(window.meeting_silence.text(), "")
        now = time.monotonic()
        for quiet, box in ((("mine",), settings.meeting_mic),
                           (("theirs",), settings.meeting_system),
                           (("mine", "theirs"), settings.meeting_mic)):
            with self.subTest(quiet=quiet):
                # Silent for the meters too, whose timer runs meanwhile.
                self.controller.overlay.levels = [0.0 if "mine" in quiet else 0.5] * 22
                self.controller.overlay.levels2 = [0.0 if "theirs" in quiet else 0.5] * 22
                window._heard_at = {side: now - 60 if side in quiet else now
                                    for side in ("mine", "theirs")}
                window.refresh()
                self.assertTrue(window.meeting_silence.text())
                self.settle()
                self.assertLess(window.meeting_silence.mapTo(window, QPoint(0, 0)).y(),
                                window.mic_meter.mapTo(window, QPoint(0, 0)).y())
                for side, title in window.meeting_sides.items():
                    self.assertEqual(title.objectName() == "warning", side in quiet)
                with mock.patch.object(box, "setFocus") as focus:
                    window.meeting_source.click()
                self.assertEqual(settings.current_page(), "meeting")
                focus.assert_called_once()

    def test_the_next_recording_starts_out_as_heard(self):
        self.record("state", [0.0] * 30)
        self.controller.state = "idle"
        self.window.refresh()
        self.controller.state = "recording"
        self.window.refresh()
        self.assertEqual(self.window.capture_status.text(), "Recording now  1:05")

    def test_the_assistant_shows_the_same_dot_as_a_meeting(self):
        self.window.show_mode("ask")
        self.assertFalse(self.window.ask_dot.isVisible())
        self.record("ask_state", [0.5] * 30)
        self.assertTrue(self.window.ask_dot.isVisible())
        self.controller.paused = True
        self.window.refresh()
        self.assertFalse(self.window.ask_dot.isVisible())


class Menus(HomeFixture):
    def test_a_menu_ends_where_its_button_does_and_keeps_clear_of_it(self):
        menu, button = self.window.cancel_button.menu(), self.window.cancel_button
        self.controller.state, self.controller.recording = "recording", True
        self.window.refresh()
        self.settle()
        menu.resize(menu.sizeHint())
        spot = button.mapFromGlobal(menu.spot())
        self.assertEqual(spot.x() + menu.width(), button.width())
        self.assertEqual(spot.y(), button.height() + menu.GAP)

    def test_a_menu_two_buttons_share_opens_at_the_pressed_one(self):
        menu = self.settings.minutes_more.menu()
        twin = self.settings.minutes_trouble.more
        self.assertIs(twin.menu(), menu)
        self.assertIs(menu._button(), self.settings.minutes_more)
        twin.setDown(True)
        self.assertIs(menu._button(), twin)

    def test_a_selected_row_is_clear_of_the_fade(self):
        for number in range(20):
            cfg.append_history({"ts": f"2026-11-08 11:{number:02}:00", "text": "Words. " * 30})
        self.window.show_mode("history")
        self.settle()
        history = self.settings.history
        room = history.viewport().height()
        for row in range(12):
            history.setCurrentRow(row)
            self.settle()
            rect = history.visualItemRect(history.item(row))
            self.assertLessEqual(rect.bottom(), room - widgets.EdgeFades.DEPTH)
        for row in range(11, 0, -1):
            history.setCurrentRow(row)
            self.settle()
            rect = history.visualItemRect(history.item(row))
            self.assertGreaterEqual(rect.top(), widgets.EdgeFades.DEPTH)


class FilePage(HomeFixture):
    def test_the_card_keeps_its_place_once_there_is_a_file(self):
        self.window.show_mode("file")
        card = self.settings.file_split.first
        for size in ((720, 640), (460, 700), (1440, 900)):
            with self.subTest(size=size):
                self.settings.file_output.clear()
                self.settings._file_say("")
                self.window.resize(*size)
                tops = []

                def note():
                    self.settle(10)
                    tops.append(card.mapTo(self.window, QPoint(0, 0)).y())
                    # The card of the text has the rest of the page.
                    text = self.settings.file_transcript
                    self.assertTrue(text.isVisible())
                    self.assertAlmostEqual(
                        text.mapTo(self.window, QPoint(0, text.height())).y(),
                        size[1] - home_ui.MARGIN, delta=2)
                self.settings._use_file("/tmp/talk.m4a")
                note()
                self.assertLess(tops[0], 90)
                with mock.patch.object(self.settings.transcriber, "start"):
                    self.settings._run_file()
                self.settings._on_file_progress("Transcribing chunk 2/5…")
                note()
                self.settings._on_file_failed("No answer for 60 s.")
                note()
                self.settings._on_file_finished("Words from the file.", [])
                note()
                self.assertEqual(max(tops), min(tops))

    def test_the_transcript_is_there_once_there_is_one(self):
        self.window.show_mode("file")
        self.window.resize(1440, 900)
        self.settle(10)
        pane, card = self.settings.file_transcript, self.settings.file_split.first
        self.assertFalse(pane.isVisible())
        self.assertGreaterEqual(self.settings.file_drop.height(), 200)
        high = card.mapTo(self.window, QPoint(0, 0)).y()
        self.assertGreater(high, 150)
        self.settings._use_file("/tmp/talk.m4a")
        self.settle(10)
        # Chosen, the place of the text says so, and offers nothing to copy.
        self.assertTrue(pane.isVisible())
        self.assertTrue(self.settings.file_waiting.isVisible())
        self.assertFalse(self.settings.file_copy.isVisible())
        self.settings.file_output.setPlainText("Words from the file.")
        self.settle(10)
        self.assertTrue(self.settings.file_output.isVisible())
        self.assertTrue(self.settings.file_copy.isVisible())
        self.assertLess(card.mapTo(self.window, QPoint(0, 0)).y(), 90)
        self.assertGreater(pane.height(), card.height())
        self.assertLess(self.settings.file_drop.height(), 100)
        self.settings.file_output.clear()
        self.settle(10)
        self.assertTrue(self.settings.file_waiting.isVisible())

    def test_stop_stands_where_transcribe_stood(self):
        settings = self.settings
        self.window.show_mode("file")
        settings._use_file("/tmp/talk.m4a")
        self.settle(10)
        run = settings.file_run
        began = QRect(run.mapTo(self.window, QPoint(0, 0)), run.size())
        with mock.patch.object(settings.transcriber, "start"):
            settings._run_file()
        self.settle(10)
        stop = settings.file_stop
        self.assertEqual(QRect(stop.mapTo(self.window, QPoint(0, 0)), stop.size()), began)
        # The second half of a double click is not a wish to stop.
        with mock.patch.object(settings.transcriber, "stop") as stopped:
            QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
            stopped.assert_not_called()
            with mock.patch.object(settings._run_started, "elapsed", return_value=5000):
                QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
            stopped.assert_called_once_with()

    def test_the_length_of_a_file_is_the_length_of_the_one_chosen(self):
        settings, length = self.settings, self.settings.file_drop.length
        settings._use_file("/tmp/talk.m4a")
        self.assertTrue(length.isHidden())
        settings._on_file_measured("/tmp/talk.m4a", 2536.4)
        self.assertEqual((length.isHidden(), length.text()), (False, "42:16"))
        settings._use_file("/tmp/other.m4a")
        self.assertTrue(length.isHidden())
        # Told late, about the file before.
        settings._on_file_measured("/tmp/talk.m4a", 2536.4)
        self.assertTrue(length.isHidden())

    def test_a_narrow_strip_puts_its_buttons_under_the_words(self):
        self.controller.home_messages["dictation"] = "Failed: No answer for 60 s."
        for width, under in ((440, True), (720, False)):
            with self.subTest(width=width):
                self.window.resize(width, 640)
                self.window.refresh()
                self.settle(10)
                strip, retry = self.window.capture_error.notice, self.window.capture_retry
                self.assertTrue(retry.isVisible())
                self.assertEqual(strip.stacked(), under)
                words = strip.label.geometry()
                self.assertEqual(retry.geometry().top() > words.bottom(), under)

    def test_the_line_about_the_key_is_whole_in_a_narrow_window(self):
        window = self.window
        window.resize(440, 580)
        with mock.patch.object(self.settings, "shortcut_state", return_value="login"), \
                mock.patch.object(window, "_keys",
                                  return_value=["Ctrl", "Alt", "Shift", "Space"]):
            window._set_up()
            self.settle(10)
            hint, button = window.capture_hint, window.setup_shortcut
            self.assertIn("works after you log in again", hint.accessibleName())
            self.assertGreaterEqual(hint.width(), hint.sizeHint().width())
            self.assertGreater(button.geometry().top(), hint.geometry().bottom())

    def test_a_run_is_read_beside_the_button_that_stops_it(self):
        settings = self.settings
        self.window.show_mode("file")
        settings._use_file("/tmp/talk.m4a")
        with mock.patch.object(settings.transcriber, "start"):
            settings._run_file()
        settings._on_file_progress("Transcribing chunk 2/5…")
        settings._on_file_step(1, 5)
        for width in (460, 720, 1440):
            with self.subTest(width=width):
                self.window.resize(width, 700)
                self.settle(10)
                bar, stop = settings.file_progress, settings.file_stop
                self.assertTrue(bar.isVisible())
                self.assertGreater(bar.mapTo(self.window, QPoint(0, 0)).x(),
                                   stop.mapTo(self.window, QPoint(stop.width(), 0)).x())
                # On one line: the run does not push the card taller.
                self.assertLess(abs(settings.file_status.mapTo(self.window, QPoint(0, 0)).y()
                                    - stop.mapTo(self.window, QPoint(0, 0)).y()), stop.height())
        self.assertEqual(settings.file_status.objectName(), "muted")

    def test_a_failed_run_is_a_strip_that_tries_again(self):
        settings = self.settings
        self.window.show_mode("file")
        settings._use_file("/tmp/talk.m4a")
        settings._on_file_failed("OpenRouter rejected the API key (HTTP 401). Check it.\nmore")
        self.settle()
        self.assertTrue(settings.file_error.isVisible())
        self.assertEqual(settings.file_error.text(),
                         "Transcription failed. OpenRouter rejected the API key.")
        self.assertIn("HTTP 401", settings.file_error.toolTip())
        self.assertFalse(settings.file_status.isVisible())
        # One way to run it again, in the strip, as on the other tabs.
        self.assertTrue(settings.file_retry.isVisible())
        self.assertFalse(settings.file_run.isVisible())
        self.assertTrue(settings.file_connection.isVisible())
        settings.file_connection.click()
        self.assertEqual(settings.current_page(), "api")
        self.controller.open_settings.assert_called_once_with()
        with mock.patch.object(settings.transcriber, "start") as start:
            settings.file_retry.click()
        start.assert_called_once()
        self.assertTrue(settings.file_stop.isVisible())
        settings._on_file_progress("Transcribing chunk 1/5…")
        self.assertFalse(settings.file_error.isVisible())
        settings._on_file_failed("No answer for 60 s.")
        self.assertFalse(settings.file_connection.isVisible())
        settings._use_file("/tmp/other.m4a")
        self.assertFalse(settings.file_error.isVisible())
        self.assertTrue(settings.file_run.isVisible())

    def test_a_text_that_could_not_be_saved_is_not_a_run_to_repeat(self):
        settings = self.settings
        settings._use_file("/tmp/talk.m4a")
        settings.file_output.setPlainText("Words.")
        with mock.patch("dikte.settings_ui.QFileDialog.getSaveFileName",
                        return_value=("/nowhere/at/all/talk.txt", "")):
            settings._save_transcript()
        self.assertIn("Saving failed.", settings.file_error.text())
        self.assertTrue(settings.file_retry.isHidden())
        self.assertFalse(settings.file_run.isHidden())

    def test_there_is_one_thing_to_do_at_a_time(self):
        settings = self.settings
        self.window.show_mode("file")
        self.assertEqual(settings.file_pick.objectName(), "primary")
        self.assertFalse(settings.file_run.isVisible())
        settings._use_file("/tmp/talk.m4a")
        self.assertNotEqual(settings.file_pick.objectName(), "primary")
        self.assertTrue(settings.file_run.isVisible())
        self.assertEqual(settings.file_run.objectName(), "primary")

    def test_the_times_of_a_transcript_are_muted(self):
        editor = self.settings.file_output
        editor.setPlainText("[00:05] Words [00:06] here.\nNo time")
        muted = theme.palette(self.conf["theme"])["muted"]
        first, second = editor.document().begin(), editor.document().begin().next()
        spans = [(part.start, part.length, part.format.foreground().color().name().upper())
                 for part in first.layout().formats()]
        self.assertEqual(spans, [(0, 7, muted.upper())])
        self.assertEqual(second.layout().formats(), [])
        self.assertEqual(editor.toPlainText(), "[00:05] Words [00:06] here.\nNo time")

    def test_subtitle_lines_are_broken_only_where_there_are_times(self):
        settings = self.settings
        for ticked in (True, False):
            self.conf["file_timestamps"] = ticked
            settings._load()
            self.assertEqual(settings.file_wrap.isEnabled(), ticked)
        settings.file_timestamps.setChecked(True)
        self.assertTrue(settings.file_wrap.isEnabled())


class DictionaryPage(HomeFixture):
    def test_words_added_push_down_what_stands_under_the_list(self):
        settings, editor = self.settings, self.settings.dictionary_editor
        settings.resize(940, 740)
        settings.show_page("editing")
        settings.show()
        self.settle(8)
        for size in ((940, 740), (1440, 900), (720, 600)):
            settings.resize(*size)
            for index in range(9):
                editor.add_entry(f"word{size[0]}x{index}")
            self.settle(8)
            with self.subTest(size=size):
                last = editor.list.mapTo(settings, QPoint(0, editor.list.height())).y()
                self.assertGreaterEqual(
                    editor.learning.mapTo(settings, QPoint(0, 0)).y(), last)
                row = editor.list.sizeHintForRow(0)
                self.assertGreaterEqual(editor.list.height(), 5 * row)
                self.assertLessEqual(editor.list.height(), 11 * row)


class RefusedKey(HomeFixture):
    def test_a_refused_key_is_not_saved_until_something_changes(self):
        from dikte import setup_ui
        dialog = setup_ui.SetupDialog(self.settings, "cloud")
        self.addCleanup(dialog.deleteLater)
        with mock.patch.dict(os.environ):
            os.environ.pop("OPENROUTER_API_KEY", None)
            dialog.key.setText("")
            self.assertFalse(dialog.test.isEnabled())
            dialog.key.setText("bad")
            self.assertTrue(dialog.test.isEnabled() and dialog.go.isEnabled())
            dialog._refused.add((dialog.provider(), "bad"))
            dialog._tested = dialog.provider()
            dialog._on_checked(False, "The service rejected this key. Check the key.")
            self.assertFalse(dialog.go.isEnabled())
            # The way to another key stands in the refusal itself.
            self.assertEqual(dialog.answer.notice.text(), "The service rejected this key.")
            self.assertFalse(dialog.another_key.isHidden())
            with mock.patch.object(setup_ui.QDesktopServices, "openUrl") as opened:
                dialog.another_key.click()
            self.assertEqual(opened.call_args[0][0].toString(),
                             setup_ui.KEY_PAGES[dialog.provider()])
            self.assertTrue(dialog.test.isEnabled())
            dialog.key.setText("better")
            self.assertTrue(dialog.go.isEnabled())
            # What was said of the last key says nothing of this one, nor
            # does an answer that comes in late.
            self.assertEqual(dialog.answer.text(), "")
            dialog._tested_key = "bad"
            dialog._on_checked(False, "The service rejected this key. Check the key.")
            self.assertEqual(dialog.answer.text(), "")
            dialog.key.setText("bad")
            self.assertFalse(dialog.go.isEnabled())
            dialog.key.setText("")
            os.environ["OPENROUTER_API_KEY"] = "from the environment"
            dialog._sync()
            self.assertTrue(dialog.test.isEnabled())

    def test_only_a_refusal_counts_against_a_key(self):
        from dikte import api, setup_ui
        for status, refused in ((401, True), (403, True), (500, False), (402, False)):
            dialog = setup_ui.SetupDialog(self.settings, "cloud")
            self.addCleanup(dialog.deleteLater)
            dialog.key.setText("typed")
            with self.subTest(status=status), \
                    mock.patch("dikte.settings_ui.key_check",
                               side_effect=api.ApiError("no", status)), \
                    mock.patch.object(setup_ui.threading, "Thread") as thread:
                dialog._test()
                thread.call_args.kwargs["target"]()
                self.settle()
                self.assertEqual(dialog.go.isEnabled(), not refused)


class AccountProblem(DikteTest):
    def test_what_only_the_account_can_solve(self):
        for text, kind in (("Out of credit (HTTP 402)", "credit"), ("No (HTTP 401).", "key"),
                           ("No (HTTP 403)", "key"), ("Slow down (HTTP 429)", ""),
                           ("No answer for 402 s.", ""), ("", ""), (None, "")):
            with self.subTest(text=text):
                self.assertEqual(widgets.account_problem(text), kind)

    def test_the_first_sentence_keeps_versions_and_addresses_whole(self):
        for text, first in (("One thing. Another.", "One thing."), ("No end", "No end"),
                            ("whisper.cpp 1.9.3 stopped. Start it.", "whisper.cpp 1.9.3 stopped."),
                            ("", "")):
            with self.subTest(text=text):
                self.assertEqual(widgets.first_sentence(text), first)


class Contrast(DikteTest):
    """Text on the fills this window adds stays readable in every theme."""

    @staticmethod
    def ratio(one, other):
        def light(color):
            parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            parts = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
        high, low = sorted((light(one), light(other)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    def test_words_on_fills(self):
        for name in theme.PALETTES:
            colors = theme.palette(name)
            with self.subTest(theme=name):
                selected = widgets.mix(colors["surface"], colors["accent"], 0.14)
                self.assertGreaterEqual(self.ratio(colors["text"], selected), 4.5)
                tag = widgets.mix(colors["surface"], colors["accent"], widgets.PICKED_TAG)
                self.assertGreaterEqual(self.ratio(colors["text"], tag), 4.5)
                self.assertGreaterEqual(self.ratio(colors["accent_text"], colors["accent"]), 4.5)
                self.assertGreaterEqual(self.ratio(colors["muted"], colors["surface"]), 4.5)
                for fill in ("tint", "warn_tint", "danger_tint"):
                    self.assertGreaterEqual(self.ratio(colors["text"], colors[fill]), 4.5)
                # The permission chip of an assistant without limits, and the
                # button of a paused recording.
                self.assertGreaterEqual(self.ratio(colors["warn"], colors["warn_tint"]), 4.5)
                self.assertGreaterEqual(self.ratio(colors["on_warn"], colors["warn_fill"]), 4.5)
                for sound in ("rec", "ask", "them"):
                    for under in ("base", "surface"):
                        self.assertGreaterEqual(self.ratio(colors[sound], colors[under]), 3)

    def test_a_placeholder_is_as_readable_as_any_muted_text(self):
        for name in theme.PALETTES:
            with self.subTest(theme=name):
                self.assertIn("{ placeholder-text-color: " + theme.palette(name)["muted"],
                              theme.stylesheet(name, 10))

    def test_what_a_notice_offers_is_a_button_in_the_text_colour(self):
        for name in theme.PALETTES:
            sheet = theme.stylesheet(name, 10)
            rule = sheet.split("QFrame#noticeDanger QPushButton#link {")[1].split("}")[0]
            self.assertIn("color: " + theme.palette(name)["text"], rule)
            self.assertIn("border: 1px solid", rule)
            self.assertIn("text-decoration: none", rule)

    def test_the_frame_of_a_focused_primary_button_shows(self):
        for name in theme.PALETTES:
            with self.subTest(theme=name):
                colors = theme.palette(name)
                self.assertGreaterEqual(self.ratio(colors["ring"], colors["accent"]), 2)
                for under in ("base", "surface"):
                    self.assertGreaterEqual(self.ratio(colors["ring"], colors[under]), 3)
