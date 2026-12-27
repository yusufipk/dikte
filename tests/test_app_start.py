"""The login start, and where a window opened from the tray comes up."""

import unittest
from unittest import mock

from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QWidget

from dikte import app
from tests.support import DikteTest, only_these_tools

_app = QApplication.instance() or QApplication([])


class LoginStart(unittest.TestCase):
    def test_the_flag_goes_straight_to_the_application(self):
        with mock.patch.object(app.sys, "argv", ["dikte", "--autostart"]), \
                mock.patch.object(app, "run_app", return_value=0) as run, \
                mock.patch.object(app.cli, "run") as cli:
            app.main()
        run.assert_called_once_with(["autostart"])
        cli.assert_not_called()

    def test_a_running_dikte_is_left_alone(self):
        """A second login start must not open the window the first one kept
        closed: it asks nothing of the instance that holds the lock."""
        lock = mock.Mock()
        lock.tryLock.return_value = False
        with mock.patch.object(app.ipc, "instance_lock", return_value=lock), \
                mock.patch.object(app, "_hand_over") as hand_over, \
                mock.patch.object(app.ipc, "send") as send:
            self.assertEqual(app.run_app(["autostart"]), 0)
        hand_over.assert_not_called()
        send.assert_not_called()

    def test_an_instance_without_the_lock_is_left_alone_too(self):
        with mock.patch.object(app.ipc, "instance_lock", return_value=None), \
                mock.patch.object(app.ipc, "already_serving", return_value=True), \
                mock.patch.object(app.ipc, "send") as send:
            self.assertEqual(app.run_app(["autostart"]), 0)
        send.assert_not_called()

    def test_a_click_still_hands_the_running_one_the_attention(self):
        lock = mock.Mock()
        lock.tryLock.return_value = False
        with mock.patch.object(app.ipc, "instance_lock", return_value=lock), \
                mock.patch.object(app, "_hand_over") as hand_over:
            app.run_app(["home"])
        hand_over.assert_called_once_with("home")


class FakeScreen:
    def __init__(self, name, area):
        self._name, self._area = name, area

    def name(self):
        return self._name

    def availableGeometry(self):
        return QRect(self._area)


class Present(unittest.TestCase):
    def setUp(self):
        self.window = QWidget()
        self.window.resize(400, 300)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.left = FakeScreen("DP-1", QRect(0, 0, 1920, 1080))
        self.right = FakeScreen("DP-2", QRect(1920, 0, 2560, 1440))

    def present(self, active, current):
        with mock.patch.object(app, "active_screen", return_value=active), \
                mock.patch.object(self.window, "screen", return_value=current):
            app._present(self.window)

    def test_it_comes_up_in_the_middle_of_the_screen_being_worked_on(self):
        self.present(active=self.right, current=self.left)
        self.assertTrue(self.window.isVisible())
        centre = self.window.frameGeometry().center()
        self.assertTrue(QRect(1920, 0, 2560, 1440).contains(centre))
        self.assertLess(abs(centre.x() - (1920 + 1280)), 5)

    def test_a_window_already_on_that_screen_stays_where_it_was_put(self):
        self.window.move(100, 120)
        self.present(active=self.left, current=self.left)
        self.assertEqual(self.window.pos().x(), 100)
        self.assertEqual(self.window.pos().y(), 120)

    def test_an_open_window_left_behind_is_mapped_again(self):
        """Hidden and shown, which is what brings a window left on another
        virtual desktop over to the current one."""
        self.window.show()
        with mock.patch.object(self.window, "isActiveWindow", return_value=False), \
                mock.patch.object(self.window, "hide", wraps=self.window.hide) as hide:
            self.present(active=self.left, current=self.left)
        hide.assert_called_once()
        self.assertTrue(self.window.isVisible())

    def test_a_minimised_window_comes_back_up(self):
        self.window.showMinimized()
        self.present(active=self.left, current=self.left)
        self.assertFalse(self.window.isMinimized())

    def test_mac_space_policy_is_applied_before_restore_and_show(self):
        window = mock.Mock()
        window.isVisible.return_value = False
        window.isMinimized.return_value = True
        window.windowState.return_value = app.Qt.WindowState.WindowMinimized
        calls = []
        window.setWindowState.side_effect = lambda state: calls.append('restore')
        window.show.side_effect = lambda: calls.append('show')
        with mock.patch.object(app.sys, 'platform', 'darwin'), \
                mock.patch.object(app, 'active_screen', return_value=None), \
                mock.patch.object(app.mac_window, 'move_to_active_space',
                                  side_effect=lambda widget: calls.append('policy')):
            app._present(window)
        self.assertEqual(calls, ['policy', 'restore', 'show'])

    def test_the_active_window_is_not_blinked(self):
        self.window.show()
        with mock.patch.object(self.window, "isActiveWindow", return_value=True), \
                mock.patch.object(self.window, "hide") as hide:
            self.present(active=self.left, current=self.left)
        hide.assert_not_called()


class Wiring(DikteTest):
    def start_with_shortcuts(self, modes=None, fallback=True):
        self.config(shortcut="Ctrl+Space", shortcut_extras=["", "Ctrl+F8"],
                    shortcut_modes=modes or {}, evdev_hotkey=fallback,
                    selection_assist=False).save()
        listener = mock.Mock(running=True)
        with mock.patch.object(app.hotkey, "listener", return_value=listener), \
                only_these_tools():
            dikte = app.Dikte(_app)
        self.addCleanup(dikte.tray.hide)
        self.addCleanup(dikte.update_ticker.stop)
        return dikte

    def recording_with_shortcuts(self, modes):
        dikte = self.start_with_shortcuts(modes)
        for name in ("recorder", "overlay", "ticker", "cues", "_the_front",
                     "_the_profile", "_give_the_front_back", "_unmute", "_cue",
                     "_offer_lengths", "_expect_cleanup", "_refresh_tray"):
            setattr(dikte, name, mock.Mock())
        return dikte

    def hold_key(self, dikte, slot):
        press = dikte.evdev.triggered.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press(slot)
        if timer.called:
            self.assertEqual(timer.call_args.args[0], 250)
            timer.call_args.args[-1]()

    def test_tapping_fn_in_push_to_talk_never_opens_the_microphone(self):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        dikte.conf["shortcut"] = "Fn"
        dikte.conf["shortcut_extras"] = ["Option+D"]
        with only_these_tools():
            dikte._apply_settings()
        press = dikte.evdev.triggered.connect.call_args.args[0]
        release = dikte.evdev.released.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press("toggle")
            release("toggle", 0.08)
            for call in timer.call_args_list:
                call.args[-1]()
        dikte.recorder.start.assert_not_called()
        dikte.recorder.stop.assert_not_called()
        dikte.overlay.show_recording.assert_not_called()
        dikte.overlay.show_busy.assert_not_called()
        self.assertEqual(dikte.state, app.IDLE)
        press("toggle_2")
        dikte.recorder.start.assert_called_once()

    def test_released_or_interrupted_presses_cannot_arm_the_next_hold(self):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        release = dikte.evdev.released.connect.call_args.args[0]
        interrupt = dikte.evdev.interrupted.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press("toggle")
            release("toggle", 0.08)
            press("toggle")
            interrupt("toggle")
            press("toggle")
            press("toggle")
        first, second, last = timer.call_args_list
        first.args[-1]()
        second.args[-1]()
        dikte.recorder.start.assert_not_called()
        last.args[-1]()
        dikte.recorder.start.assert_called_once()
        release("toggle", 1.2)
        dikte.recorder.stop.assert_called_once_with()

    def test_cancel_while_waiting_for_a_hold_keeps_the_microphone_closed(self):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press("toggle")
            dikte.cancel()
        timer.call_args.args[-1]()
        dikte.recorder.start.assert_not_called()

    def test_tapping_a_second_hold_keeps_the_first_one_armed(self):
        dikte = self.recording_with_shortcuts(
            {"toggle": "hold", "toggle_3": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        release = dikte.evdev.released.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press("toggle")
            press("toggle_3")
            release("toggle_3", 0.08)
        for call in timer.call_args_list:
            call.args[-1]()
        self.assertEqual(dikte.held_dictation, "toggle")
        release("toggle", 0.4)
        dikte.recorder.stop.assert_called_once_with()

    def test_tapping_hold_does_not_stop_a_toggle_recording(self):
        dikte = self.recording_with_shortcuts({"toggle_3": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        release = dikte.evdev.released.connect.call_args.args[0]
        press("toggle")
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press("toggle_3")
            release("toggle_3", 0.12)
            timer.call_args.args[-1]()
        self.assertEqual(dikte.state, app.RECORDING)
        dikte.recorder.stop.assert_not_called()

    def test_hold_stops_once_on_release_despite_repeat(self):
        dikte = self.recording_with_shortcuts({"toggle_3": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        self.hold_key(dikte, "toggle_3")
        press("toggle_3")
        self.assertEqual(dikte.state, app.RECORDING)
        self.assertEqual(dikte.held_dictation, "toggle_3")
        release = dikte.evdev.released.connect.call_args.args[0]
        release("toggle_3", 0.25)
        release("toggle_3", 0.25)
        self.assertIsNone(dikte.held_dictation)
        dikte.recorder.stop.assert_called_once_with()

    def test_hybrid_tap_stays_open_until_another_press(self):
        for duration, recording in ((0.999, True), (1.0, False)):
            dikte = self.recording_with_shortcuts({"toggle": "hybrid"})
            press = dikte.evdev.triggered.connect.call_args.args[0]
            release = dikte.evdev.released.connect.call_args.args[0]
            with mock.patch.object(app.time, "monotonic", return_value=10):
                press("toggle")
                release("toggle", duration)
            self.assertEqual(dikte.state == app.RECORDING, recording)
            self.assertIsNone(dikte.held_dictation)
            if recording:
                press("toggle")
                release("toggle", 0.25)
            dikte.recorder.stop.assert_called_once_with()
            self.assertEqual(dikte.recorder.start.call_count, 1)

    def test_interruption_discards_only_the_run_that_key_started(self):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        self.hold_key(dikte, "toggle")
        interrupt = dikte.evdev.interrupted.connect.call_args.args[0]
        interrupt("toggle")
        dikte.recorder.cancel.assert_called_once_with()
        dikte.recorder.stop.assert_not_called()
        self.hold_key(dikte, "toggle")
        dikte.cancel()
        dikte.start()
        interrupt("toggle")
        self.assertEqual(dikte.state, app.RECORDING)
        self.assertIsNone(dikte.held_dictation)

    def test_only_standalone_fn_release_stops_an_open_recording(self):
        for mode in ("hold", "hybrid"):
            dikte = self.recording_with_shortcuts({"toggle": mode})
            dikte.conf["shortcut"] = "Fn"
            with only_these_tools():
                dikte._apply_settings()
            press = dikte.evdev.triggered.connect.call_args.args[0]
            release = dikte.evdev.released.connect.call_args.args[0]
            interrupt = dikte.evdev.interrupted.connect.call_args.args[0]
            dikte.start()
            self.hold_key(dikte, "toggle")
            interrupt("toggle")
            self.assertEqual(dikte.state, app.RECORDING)
            dikte.recorder.cancel.assert_not_called()
            self.hold_key(dikte, "toggle")
            dikte.recorder.stop.assert_not_called()
            release("toggle", 0.25)
            dikte.recorder.stop.assert_called_once_with()
            self.hold_key(dikte, "toggle")
            interrupt("toggle")
            dikte.recorder.cancel.assert_called_once_with()
            dikte.start()
            self.hold_key(dikte, "toggle")
            press("toggle_3")
            self.assertEqual(dikte.recorder.stop.call_count, 2)
            dikte.start()
            release("toggle", 0.25)
            self.assertEqual(dikte.state, app.RECORDING)

    def test_another_shortcut_stops_once_and_old_release_spares_next_run(self):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        self.hold_key(dikte, "toggle")
        press("toggle_3")
        dikte.recorder.stop.assert_called_once_with()
        dikte.start()
        dikte.evdev.released.connect.call_args.args[0]("toggle", 0.25)
        self.assertEqual(dikte.state, app.RECORDING)
        dikte.recorder.stop.assert_called_once_with()

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_desktop_keeps_held_keys_after_retiring_fallback(self, registry):
        for fallback in (True, False):
            dikte = self.start_with_shortcuts({"toggle_3": "hold"}, fallback)
            if fallback:
                with mock.patch.object(dikte, "_toggle"):
                    dikte.evdev.triggered.connect.call_args.args[0]("toggle")
                    dikte.toggle()
            dikte.evdev.start.assert_called_with(
                {"toggle_3": "Ctrl+F8"}, held={"toggle_3"})
            with mock.patch.dict(app.hotkey._REGISTERED,
                                 {"dikte-toggle-3.desktop": "Ctrl+F8"}), \
                    mock.patch.object(app.hotkey, "shortcut_status",
                                      return_value="Ctrl+F9"):
                shortcuts = dikte.status()["shortcuts"]
            self.assertEqual(shortcuts["toggle_3"], "Ctrl+F8")
            self.assertEqual(shortcuts["toggle"], "Ctrl+F9")

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_a_desktop_echo_cannot_turn_a_short_tap_into_a_toggle(self, registry):
        dikte = self.recording_with_shortcuts({"toggle_3": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        release = dikte.evdev.released.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer, \
                mock.patch.object(app.hotkey, "shortcut_status",
                                  {"dikte-toggle-3.desktop": "Ctrl+F8"}.get):
            press("toggle_3")
            dikte.toggle()
            release("toggle_3", 0.08)
            dikte.toggle()
            timer.call_args.args[-1]()
        dikte.recorder.start.assert_not_called()

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_cancel_and_pause_echo_cannot_rearm_a_short_press(self, registry):
        for action in ("cancel", "pause"):
            with self.subTest(action=action):
                dikte = self.recording_with_shortcuts({"toggle_3": "hold"})
                press = dikte.evdev.triggered.connect.call_args.args[0]
                release = dikte.evdev.released.connect.call_args.args[0]
                with mock.patch.object(app.QTimer, "singleShot") as timer, \
                        mock.patch.object(app.hotkey, "shortcut_status",
                                          {"dikte-toggle-3.desktop": "Ctrl+F8"}.get):
                    press("toggle_3")
                    if action == "cancel":
                        dikte.cancel()
                    else:
                        press("pause")
                        release("toggle_3", 0.08)
                        dikte.toggle_pause()
                    dikte.toggle()
                    timer.call_args_list[0].args[-1]()
                dikte.recorder.start.assert_not_called()

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_stale_desktop_toggle_does_not_end_a_held_run(self, registry):
        dikte = self.recording_with_shortcuts({"toggle_3": "hold"})
        self.hold_key(dikte, "toggle_3")
        with mock.patch.object(app.hotkey, "shortcut_status",
                               {"dikte-toggle-3.desktop": "Ctrl+F8"}.get):
            dikte.toggle()
        dikte.recorder.stop.assert_not_called()
        dikte.evdev.released.connect.call_args.args[0]("toggle_3", 0.25)
        dikte.recorder.stop.assert_called_once_with()

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_pause_echo_during_hold_delay_keeps_the_pending_press(self, registry):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        with mock.patch.object(app.QTimer, "singleShot") as timer:
            press("toggle")
            press("pause")
            dikte.toggle_pause()
        timer.call_args.args[-1]()
        dikte.recorder.start.assert_called_once()
        self.assertEqual(dikte.held_dictation, "toggle")

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_pause_echo_keeps_a_held_recording(self, registry):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        press = dikte.evdev.triggered.connect.call_args.args[0]
        self.hold_key(dikte, "toggle")
        press("pause")
        dikte.toggle_pause()
        dikte.recorder.cancel.assert_not_called()
        self.assertTrue(dikte.paused)
        dikte.evdev.released.connect.call_args.args[0]("toggle", 0.25)
        dikte.recorder.stop.assert_called_once_with()

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_late_desktop_echo_neither_restarts_nor_ends_dictation(self, registry):
        for mode in ("hold", "hybrid"):
            dikte = self.recording_with_shortcuts({"toggle_3": mode})
            self.hold_key(dikte, "toggle_3")
            dikte.evdev.released.connect.call_args.args[0]("toggle_3", 0.25)
            with mock.patch.object(app.hotkey, "shortcut_status",
                                   {"dikte-toggle-3.desktop": "Ctrl+F8"}.get):
                dikte.toggle()
            self.assertEqual(dikte.recorder.start.call_count, 1)
            self.assertEqual(dikte.state == app.RECORDING, mode == "hybrid")

    def test_reapply_retries_only_when_a_shortcut_is_missing(self):
        dikte = self.start_with_shortcuts()
        dikte.conf["shortcut"] = "Fn"
        with only_these_tools():
            dikte._apply_settings()
            registered = dict(dikte.evdev.start.call_args.args[0])
            registered.pop("toggle")
            with mock.patch.object(app.hotkey, "listener_shortcut", registered.get):
                dikte.evdev.start.reset_mock()
                dikte._apply_settings()
                dikte.evdev.start.assert_called_once()
                registered["toggle"] = "Fn"
                dikte._apply_settings()
                dikte.evdev.start.assert_called_once()

    def test_only_a_changed_binding_interrupts_and_drops_queued_events(self):
        dikte = self.recording_with_shortcuts({"toggle": "hold"})
        old_press = dikte.evdev.triggered.connect.call_args.args[0]
        old_release = dikte.evdev.released.connect.call_args.args[0]
        self.hold_key(dikte, "toggle")
        with only_these_tools():
            dikte._apply_settings()
            dikte.evdev.start.assert_called_once()
            dikte.recorder.cancel.assert_not_called()
            dikte.conf["shortcut"] = "Ctrl+F5"
            dikte._apply_settings()
        dikte.recorder.cancel.assert_called_once_with()
        old_press("toggle")
        self.assertEqual(dikte.state, app.IDLE)
        self.hold_key(dikte, "toggle")
        old_release("toggle", 0.25)
        self.assertEqual(dikte.state, app.RECORDING)
        dikte.recorder.stop.assert_not_called()

    @mock.patch.object(app.hotkey, "installs_shortcuts", return_value=True)
    def test_failed_fallback_save_keeps_the_listener(self, registry):
        dikte = self.start_with_shortcuts({"toggle_3": "hold"})
        with mock.patch.object(dikte, "_toggle"), mock.patch.object(dikte, "tray"), \
                mock.patch.object(dikte.conf, "save", side_effect=OSError("full")):
            dikte.evdev.triggered.connect.call_args.args[0]("toggle")
            dikte.toggle()
        self.assertTrue(dikte.conf["evdev_hotkey"])
        dikte.evdev.start.assert_called_once()
        dikte.evdev.stop.assert_not_called()

    def test_listener_keeps_the_first_key_and_skips_removed_keys(self):
        dikte = self.start_with_shortcuts()
        bindings = dikte.evdev.start.call_args.args[0]
        self.assertEqual(bindings["toggle"], "Ctrl+Space")
        self.assertEqual(bindings["toggle_3"], "Ctrl+F8")
        self.assertNotIn("toggle_2", bindings)
        self.assertNotIn("assist", bindings)

    def test_desktop_echo_of_an_extra_key_does_not_toggle_twice(self):
        with mock.patch.object(app.hotkey, "installs_shortcuts",
                               return_value=True):
            dikte = self.start_with_shortcuts()
        press = dikte.evdev.triggered.connect.call_args.args[0]
        with mock.patch.object(dikte, "_toggle") as toggle, \
                mock.patch.object(dikte, "tray"):
            press("toggle_3")
            dikte.toggle()
        toggle.assert_called_once_with()
        dikte.evdev.stop.assert_called_once_with()

    def test_status_reports_only_active_extra_slots(self):
        dikte = self.start_with_shortcuts()
        replies = []
        with mock.patch.object(app.hotkey, "shortcut_status",
                               {"dikte-toggle-3.desktop": "Ctrl+F8"}.get):
            dikte.handle({"cmd": "status"}, replies.append)
        shortcuts = replies[0]["shortcuts"]
        self.assertEqual(shortcuts["toggle_3"], "Ctrl+F8")
        self.assertNotIn("toggle_2", shortcuts)

    def test_a_key_listener_failure_has_a_handler_of_its_own(self):
        """Not _on_error, which would idle a recording; see _on_listener_error."""
        listener = mock.Mock()
        with mock.patch.object(app.hotkey, "listener", return_value=listener), \
                only_these_tools():
            dikte = app.Dikte(_app)
        self.addCleanup(dikte.tray.hide)
        self.addCleanup(dikte.update_ticker.stop)
        listener.failed.connect.assert_called_once_with(dikte._on_listener_error)

    def test_a_recovery_that_failed_at_the_start_is_said(self):
        """Until it lands it counts as an unmute, which a meeting waits for."""
        with mock.patch.object(app.hotkey, "listener", return_value=mock.Mock()), \
                mock.patch.object(app.audio, "OutputMute") as output_mute, \
                only_these_tools():
            dikte = app.Dikte(_app)
        self.addCleanup(dikte.tray.hide)
        self.addCleanup(dikte.update_ticker.stop)
        self.assertEqual(dikte._unmuting, 1)
        with mock.patch.object(dikte, "tray") as tray:
            output_mute.return_value.recover.call_args.kwargs["then"](False)
        self.assertEqual(dikte._unmuting, 0)
        self.assertIn("could not be unmuted", tray.showMessage.call_args.args[1])


class ADictationRecording:
    """The controller, built without a tray or a microphone, recording a
    dictation for the editor."""

    def setUp(self):
        super().setUp()
        target = self.target = app.Dikte.__new__(app.Dikte)
        target.conf = {"mic_target": "", "max_seconds": 300,
                       "mute_output_while_recording": False}
        target.meeting_state = app.M_IDLE
        target._restarting = False
        target._muted, target._unmuting, target._held_cues = False, 0, []
        target._start_cue_run, target._meeting_pending = None, False
        target.state, target.ask_state = app.RECORDING, app.IDLE
        target.paused, target._paused_ms, target._paused_at = False, 0, 0
        target._stop_held_since = None
        target._transcripts_pending = 0
        target._run_id, target._heard = 3, True
        target.recorder_owner = app.DICTATION
        target.paste_override = {app.DICTATION: False}
        target.front_before, target.profile_before = "editor", "profile lookup"
        target.home_messages, target._waiters = {}, {}
        target.last_evdev, target._registry_shortcuts = {}, False
        for name in ("ticker", "elapsed", "recorder", "cues", "overlay", "ask_overlay",
                     "output_mute"):
            setattr(target, name, mock.Mock())
        target.recorder.active = True
        target.output_mute.holding.return_value = False
        target._refresh_tray = mock.Mock()
        target._give_the_front_back = mock.Mock()
        target._the_front = mock.Mock(side_effect=AssertionError("asked the front again"))
        # The new recording starts on the next turn of the event loop; here,
        # at once, unless a test holds it back.
        patch = mock.patch.object(app.QTimer, "singleShot",
                                  side_effect=lambda ms, fn: fn())
        patch.start()
        self.addCleanup(patch.stop)


class StartOver(ADictationRecording, unittest.TestCase):
    """A dictation thrown away and recorded again, for the same window."""

    def test_the_recording_is_thrown_away_and_a_new_one_starts(self):
        waiting = []
        self.target._waiters[app.DICTATION] = [waiting.append]
        self.target._start_over()
        self.target.recorder.cancel.assert_called_once_with()
        self.target.recorder.stop.assert_not_called()
        self.target.recorder.start.assert_called_once_with("", 300)
        self.assertEqual(self.target.state, app.RECORDING)
        self.assertEqual(self.target._run_id, 4)
        # Whoever waited on the old run hears that it was cancelled.
        self.assertTrue(waiting[0]["cancelled"])
        # Meant for the same window, profile and paste as the one it replaced.
        self.assertEqual(self.target.front_before, "editor")
        self.assertEqual(self.target.profile_before, "profile lookup")
        self.assertIs(self.target.paste_override[app.DICTATION], False)
        self.assertEqual(self.target.home_messages[app.DICTATION], "")

    def test_no_cancel_cue_in_front_of_the_start_cue(self):
        """The start cue comes with the microphone's first sound, as always;
        the cancel's two beeps before it would read as a failure."""
        self.target._start_over()
        self.target.cues.play.assert_not_called()

    def test_nothing_to_start_over(self):
        self.target.state = app.IDLE
        self.target._start_over()
        self.target.recorder.cancel.assert_not_called()
        self.target.recorder.start.assert_not_called()

    def test_a_question_to_the_agent_is_not_a_dictation(self):
        self.target.state, self.target.ask_state = app.IDLE, app.RECORDING
        self.target._start_over()
        self.target.recorder.cancel.assert_not_called()

    def test_a_microphone_that_does_not_open_again_leaves_it_idle(self):
        self.target.recorder.active = False
        self.target._start_over()
        self.assertEqual(self.target.state, app.IDLE)
        self.assertNotIn(app.DICTATION, self.target.paste_override)

    def test_the_new_recording_waits_for_the_old_ones_sound_to_drain(self):
        """Level blocks the old run queued must land while nothing records,
        not as the new run's first sound."""
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append(fn)):
            self.target._start_over()
        self.target.recorder.start.assert_not_called()
        self.assertEqual(self.target.state, app.IDLE)
        later[0]()
        self.target.recorder.start.assert_called_once_with("", 300)

    def test_a_recording_started_in_between_is_left_alone(self):
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append(fn)):
            self.target._start_over()
        self.target.state = app.RECORDING
        later[0]()
        self.target.recorder.start.assert_not_called()

    def test_the_socket_verb_sits_beside_cancel(self):
        replies = []
        self.target.app = mock.Mock()
        with mock.patch.object(app.Dikte, "_start_over") as start_over:
            self.target.handle({"cmd": "start-over"}, replies.append)
        start_over.assert_called_once_with()
        self.assertEqual(replies, [{"ok": True}])


class MuteWhileRecording(ADictationRecording, unittest.TestCase):
    """The speakers go quiet for a recording and come back when it ends, and
    no cue is played into them while they are quiet."""

    def setUp(self):
        super().setUp()
        target = self.target
        target.conf["mute_output_while_recording"] = True
        target.state = app.IDLE
        target.tray = mock.Mock()
        target.cues.enabled = False
        # One record of the mute and the cues, in the order they happened.
        self.order = mock.Mock()
        self.order.attach_mock(target.output_mute.mute, "mute")
        self.order.attach_mock(target.output_mute.restore, "restore")
        self.order.attach_mock(target.cues.play, "play")

    def start(self):
        self.target.start(again=("editor", "profile"))

    def land_the_unmute(self, ok=True):
        """What OutputMute does on the GUI thread once the speakers are back."""
        self.target.output_mute.restore.call_args.kwargs["then"](ok)

    def test_off_by_default(self):
        self.assertIs(app.cfg.DEFAULTS["mute_output_while_recording"], False)

    def test_a_dictation_mutes_at_once_when_there_is_no_cue(self):
        self.start()
        self.target.output_mute.mute.assert_called_once_with()

    def test_the_setting_off_mutes_nothing(self):
        self.target.conf["mute_output_while_recording"] = False
        self.start()
        self.target._on_level(0.5)
        self.target.output_mute.mute.assert_not_called()

    def test_a_microphone_that_did_not_open_mutes_nothing(self):
        self.target.recorder.active = False
        self.start()
        self.target.output_mute.mute.assert_not_called()

    def test_the_start_cue_plays_before_the_mute(self):
        self.target.cues.enabled = True
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append((ms, fn))):
            self.start()
            self.target.output_mute.mute.assert_not_called()
            self.target._on_level(0.5)
        self.assertEqual(self.order.mock_calls, [mock.call.play("start")])
        self.assertEqual(later[0][0], app.START_CUE_MS)
        later[0][1]()
        self.assertEqual(self.order.mock_calls,
                         [mock.call.play("start"), mock.call.mute()])

    def test_a_cue_s_mute_that_comes_after_the_recording_is_dropped(self):
        self.target.cues.enabled = True
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append(fn)):
            self.start()
            self.target._on_level(0.5)
        self.target._cancel(cue=False)
        self.target.recorder.active = False
        later[0]()
        self.target.output_mute.mute.assert_not_called()

    def test_a_pause_keeps_it_muted(self):
        self.start()
        self.target.elapsed.elapsed.return_value = 1000
        self.target._set_paused(True)
        self.target._set_paused(False)
        self.target.output_mute.restore.assert_not_called()

    def test_the_stop_cue_waits_for_the_unmute_to_land(self):
        self.start()
        self.target.stop()
        self.assertEqual(self.order.mock_calls[-1], mock.call.restore(then=mock.ANY))
        self.target.cues.play.assert_not_called()
        self.land_the_unmute()
        self.target.cues.play.assert_called_once_with("stop")

    def test_with_nothing_muted_the_stop_cue_plays_at_once(self):
        self.target.conf["mute_output_while_recording"] = False
        self.start()
        self.target.stop()
        self.target.output_mute.restore.assert_not_called()
        self.target.cues.play.assert_called_once_with("stop")

    def test_cancel_unmutes_then_plays_its_cue(self):
        self.start()
        self.target._cancel()
        self.target.cues.play.assert_not_called()
        self.land_the_unmute()
        self.target.cues.play.assert_called_once_with("failed")

    def test_a_recorder_error_unmutes_before_its_cue(self):
        self.start()
        for name in ("_report", "_set_state", "_settle"):
            setattr(self.target, name, mock.Mock())
        self.target._on_recorder_error("the device went away")
        self.target.output_mute.restore.assert_called_once()
        self.target.cues.play.assert_not_called()
        self.land_the_unmute()
        self.target.cues.play.assert_called_once_with("failed")

    def test_a_recorder_that_died_unmutes(self):
        self.start()
        self.target._on_recorder_died()
        self.target.output_mute.restore.assert_called_once()
        self.land_the_unmute()
        self.target.cues.play.assert_called_once_with("stop")

    def test_a_held_stop_for_the_selection_unmutes_before_its_cue(self):
        self.target.ask_state = app.RECORDING
        self.target.recorder_owner = app.ASK
        self.target._muted = True
        self.target.elapsed.elapsed.return_value = 1000
        self.target._hold_stop()
        self.target.output_mute.restore.assert_called_once()
        self.target.cues.play.assert_not_called()
        self.land_the_unmute()
        self.target.cues.play.assert_called_once_with("stop")
        # The stop let through later has nothing left to give back.
        self.target._set_ask_state = mock.Mock()
        self.target._stop_ask_now(cue=False)
        self.target.output_mute.restore.assert_called_once()

    def test_a_question_to_the_agent_unmutes_too(self):
        self.target.ask_state = app.RECORDING
        self.target._muted = True
        self.target._set_ask_state = mock.Mock()
        self.target._stop_ask_now()
        self.target.output_mute.restore.assert_called_once()

    def test_start_over_unmutes_then_mutes_again(self):
        self.target._muted = True
        self.target.state = app.RECORDING
        self.target._start_over()
        self.assertEqual(self.order.mock_calls, [
            mock.call.restore(then=mock.ANY), mock.call.mute()])

    def test_quitting_mid_recording_unmutes_and_waits(self):
        self.start()
        self.target.evdev = mock.Mock()
        self.target.pipeline = mock.Mock()
        with mock.patch.object(app.ggml, "stop_all"):
            self.target.shutdown()
        self.target.output_mute.restore.assert_called_once()
        self.target.output_mute.wait.assert_called_once_with(timeout=5)
        self.target.tray.showMessage.assert_not_called()

    def test_quitting_with_an_output_still_held_says_so(self):
        """Headphones are in, say, and the speakers come back muted."""
        self.target.evdev = mock.Mock()
        self.target.pipeline = mock.Mock()
        self.target.output_mute.holding.return_value = True
        with mock.patch.object(app.ggml, "stop_all"):
            self.target.shutdown()
        self.assertIn("is still muted",
                      self.target.tray.showMessage.call_args.args[1])
        self.target.output_mute.restore.assert_called_once_with(quitting=True)
        self.target.output_mute.holding.assert_called_with(untold=True)
        self.target.output_mute.told.assert_called_once()

    def test_a_restart_leaves_an_output_still_held_to_the_new_process(self):
        self.target.evdev = mock.Mock()
        self.target.pipeline = mock.Mock()
        self.target.settings_window = None
        self.target.server = self.target.instance_lock = None
        self.target.output_mute.holding.return_value = True
        with mock.patch.object(app.ggml, "stop_all"), \
                mock.patch.object(app, "QLocalServer"), \
                mock.patch.object(app, "QApplication"), \
                mock.patch.object(app.ipc, "respawn") as respawn:
            self.target.restart()
        respawn.assert_called_once()
        self.target.output_mute.restore.assert_called_once()
        self.target.tray.showMessage.assert_not_called()
        self.target.output_mute.told.assert_not_called()

    def test_quitting_with_nothing_recording_gives_back_what_is_still_held(self):
        self.target.evdev = mock.Mock()
        self.target.pipeline = mock.Mock()
        with mock.patch.object(app.ggml, "stop_all"):
            self.target.shutdown()
        self.target.output_mute.restore.assert_called_once()

    def test_no_mute_while_a_meeting_is_being_recorded(self):
        """The person in the call would stop hearing the other side."""
        self.target.meeting_state = app.M_RECORDING
        self.start()
        self.target.output_mute.mute.assert_not_called()

    def test_a_meeting_gives_back_what_a_dictation_muted(self):
        self.start()
        self.meeting_starts()
        self.assertEqual(self.order.mock_calls, [
            mock.call.mute(), mock.call.restore(then=mock.ANY)])
        # The capture waits for the speakers to be back; see meeting_starts.
        self.target.meeting_recorder.start.assert_not_called()
        self.land_the_unmute()
        self.target.meeting_recorder.start.assert_called_once()

    def test_a_meeting_is_not_started_on_speakers_that_stayed_muted(self):
        self.start()
        self.meeting_starts()
        self.land_the_unmute(ok=False)
        self.target.meeting_recorder.start.assert_not_called()
        self.assertEqual(self.target.meeting_state, app.M_IDLE)
        self.assertIn("could not be unmuted",
                      self.target.tray.showMessage.call_args.args[1])
        # The dictation goes on, muted as it was.
        self.assertEqual(self.target.output_mute.mute.call_count, 2)
        self.assertTrue(self.target._muted)

    def ask_for_a_meeting(self, cmd):
        replies = []
        self.target._meeting_request(cmd, {"wait": True}, replies.append)
        return replies

    def test_a_waiter_on_a_meeting_that_waits_for_the_speakers_is_kept(self):
        self.start()
        self.meeting_fakes()
        replies = self.ask_for_a_meeting("meeting-start")
        self.assertEqual(replies, [])
        self.land_the_unmute()
        self.assertEqual(self.target.meeting_state, app.M_RECORDING)
        self.assertEqual(replies, [])
        self.target.cancel_meeting()
        self.assertEqual([reply["error"] for reply in replies], ["cancelled"])

    def test_a_meeting_that_waits_for_the_speakers_can_be_called_off(self):
        self.meeting_fakes()
        for call_off in (self.target.cancel_meeting, self.target.stop_meeting,
                         self.target._toggle_meeting):
            with self.subTest(call_off=call_off.__name__):
                self.target.state = app.IDLE
                self.target._muted = False
                self.start()
                replies = self.ask_for_a_meeting("meeting-start")
                call_off()
                self.assertEqual([reply["error"] for reply in replies], ["cancelled"])
                self.target.output_mute.mute.reset_mock()
                self.land_the_unmute()
                self.target.meeting_recorder.start.assert_not_called()
                self.assertEqual(self.target.meeting_state, app.M_IDLE)
                # The dictation goes on, muted as it was.
                self.target.output_mute.mute.assert_called_once_with()

    def test_a_meeting_asked_for_again_waits_for_its_own_unmute(self):
        self.start()
        self.meeting_starts()
        self.target.cancel_meeting()
        self.target._mute_for(self.target._run_id)      # a start cue's timer, say
        self.target.start_meeting()
        first, second = [call.kwargs["then"] for call
                         in self.target.output_mute.restore.call_args_list]
        first(True)
        self.target.meeting_recorder.start.assert_not_called()
        second(True)
        self.target.meeting_recorder.start.assert_called_once()

    def test_a_failed_unmute_is_said_for_a_meeting_called_off_too(self):
        self.start()
        self.meeting_starts()
        self.target.cancel_meeting()
        self.land_the_unmute(ok=False)
        self.assertIn("Turn the sound back on",
                      self.target.tray.showMessage.call_args.args[1])

    def test_a_meeting_after_a_failed_unmute_tries_it_again_first(self):
        self.start()
        self.target.stop()
        self.land_the_unmute(ok=False)
        self.target.state = app.IDLE
        self.target.recorder.active = False
        self.target.output_mute.holding.return_value = True
        self.meeting_starts()
        self.assertEqual(self.target.output_mute.restore.call_count, 2)
        self.target.meeting_recorder.start.assert_not_called()
        self.land_the_unmute()
        self.target.meeting_recorder.start.assert_called_once()

    def test_a_meeting_that_could_not_start_mutes_the_dictation_again(self):
        self.start()
        self.meeting_starts()

        def fails(*_args):
            self.target.meeting_recorder.active = False
            self.target._on_meeting_error("no such device")
        self.target.meeting_recorder.start.side_effect = fails
        self.land_the_unmute()
        self.assertEqual(self.target.output_mute.mute.call_count, 2)

    def test_a_meeting_that_ends_before_the_dictation_mutes_it_again(self):
        self.start()
        self.meeting_starts()
        self.land_the_unmute()
        self.assertEqual(self.target.meeting_state, app.M_RECORDING)
        self.target.stop_meeting()
        # Not over the tail of the meeting, which is still being written.
        self.assertEqual(self.target.output_mute.mute.call_count, 1)
        self.target._quitting = True
        with mock.patch.object(app.meeting, "new_entry", return_value={"base": "m"}), \
                mock.patch.object(app.cfg, "save_meeting"):
            self.target._on_meeting_recorded("m.wav", 60.0)
        self.assertEqual(self.target.output_mute.mute.call_count, 2)
        self.target.stop()
        self.assertEqual(self.target.output_mute.restore.call_count, 2)

    def test_a_restart_before_the_unmute_lands_holds_the_start_cue_too(self):
        """Otherwise it plays into muted speakers, and the old stop cue after it."""
        self.target.cues.enabled = True
        self.start()
        self.target._heard = False
        self.target._on_level(0.5)
        self.target.stop()
        self.target.recorder.active = True
        self.target.state = app.IDLE
        self.start()
        self.target._heard = False
        self.target._on_level(0.5)
        self.assertEqual(self.order.mock_calls, [
            mock.call.play("start"), mock.call.mute(),
            mock.call.restore(then=mock.ANY)])
        self.land_the_unmute()
        # The old run's stop cue would land inside the new recording.
        self.assertEqual(self.order.mock_calls[3:], [
            mock.call.play("start"), mock.call.mute()])

    def test_an_earlier_run_s_cues_are_dropped_while_a_new_one_records(self):
        self.start()
        self.target.stop()
        self.target._transcript_settled = mock.Mock()
        self.target._on_finished("raw", "text", "", "en")
        self.target.state = app.IDLE
        self.start()
        self.land_the_unmute()
        self.target.cues.play.assert_not_called()

    def test_a_recording_whose_start_cue_never_came_is_muted_all_the_same(self):
        """The microphone has handed nothing over, so the cue has not played."""
        self.target.cues.enabled = True
        self.start()
        self.target.elapsed.elapsed.return_value = 1500
        self.target._tick()
        self.target.output_mute.mute.assert_not_called()
        self.target.elapsed.elapsed.return_value = 2500
        self.target._tick()
        self.target.output_mute.mute.assert_called_once_with()

    def test_a_start_cue_that_comes_after_the_fallback_mute_is_heard(self):
        """A microphone that takes longer to open than the mute waits for it."""
        self.target.cues.enabled = True
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append(fn)):
            self.start()
            self.target._heard = False
            self.target.elapsed.elapsed.return_value = 2000
            self.target._tick()
            self.target._on_level(0.5)
            self.assertEqual(self.order.mock_calls, [
                mock.call.mute(), mock.call.restore(then=mock.ANY)])
            self.land_the_unmute()
        self.assertEqual(self.order.mock_calls[2:], [mock.call.play("start")])
        later[0]()
        self.assertEqual(self.order.mock_calls[2:],
                         [mock.call.play("start"), mock.call.mute()])

    def test_the_fallback_mute_does_not_cut_off_a_start_cue_that_was_held(self):
        """An unmute that took over two seconds lets the cue go just before a
        tick that is past the fallback already."""
        self.target.cues.enabled = True
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append(fn)):
            self.start()
            self.target._heard = False
            self.target._unmuting = 1
            self.target._on_level(0.5)
            self.target._unmuted(True)
        self.target.elapsed.elapsed.return_value = 2500
        self.target._tick()
        self.assertEqual(self.order.mock_calls, [mock.call.play("start")])
        later[0]()
        self.assertEqual(self.order.mock_calls,
                         [mock.call.play("start"), mock.call.mute()])

    def test_the_fallback_mute_waits_for_speakers_on_their_way_back(self):
        self.target.cues.enabled = True
        self.start()
        self.target._unmuting = 1
        self.target.elapsed.elapsed.return_value = 2500
        self.target._tick()
        self.target.output_mute.mute.assert_not_called()

    def test_a_silent_recording_s_failure_cue_waits_for_the_unmute(self):
        self.start()
        self.target.stop()
        self.target._report = mock.Mock()
        self.target._transcript_settled = mock.Mock()
        self.target.state = app.IDLE
        self.target._on_pipeline_failed("No speech was heard.")
        self.target.cues.play.assert_not_called()
        self.land_the_unmute()
        self.assertEqual(self.target.cues.play.call_args_list,
                         [mock.call("stop"), mock.call("failed")])

    def test_a_start_cue_s_mute_is_dropped_once_the_stop_is_held_for_the_preview(self):
        self.target.cues.enabled = True
        self.target.state, self.target.ask_state = app.IDLE, app.RECORDING
        self.target.recorder_owner = app.ASK
        self.target._heard = False
        later = []
        with mock.patch.object(app.QTimer, "singleShot",
                               side_effect=lambda ms, fn: later.append(fn)):
            self.target._on_level(0.5)
        self.target.elapsed.elapsed.return_value = 1000
        self.target._hold_stop()
        later[0]()
        self.target.output_mute.mute.assert_not_called()

    def test_a_shortcut_that_fails_on_a_reload_leaves_the_recording_stoppable(self):
        self.start()
        self.target._on_listener_error("Could not register the shortcut.")
        self.assertEqual(self.target.state, app.RECORDING)
        self.target.tray.showMessage.assert_called_once()
        self.target.stop()
        self.target.output_mute.restore.assert_called_once()
        self.land_the_unmute()
        self.assertFalse(self.target._muted)
        self.target.cues.play.assert_called_once_with("stop")
        self.target.tray.showMessage.assert_called_once()   # no failed unmute

    def test_the_listener_failing_with_nothing_recording_is_said_as_before(self):
        self.target.state = app.IDLE
        self.target._on_error = mock.Mock()
        self.target._on_listener_error("Could not register the shortcut.")
        self.target._on_error.assert_called_once_with("Could not register the shortcut.")

    def test_a_restore_that_failed_is_said(self):
        self.start()
        self.target.stop()
        self.land_the_unmute(ok=False)
        self.assertIn("could not be unmuted",
                      self.target.tray.showMessage.call_args.args[1])

    def test_a_meeting_is_never_muted(self):
        """A meeting records what the speakers play, on purpose."""
        self.target.recorder.active = False     # no dictation holds the microphone
        self.meeting_starts()
        self.target.stop_meeting()
        self.target.output_mute.mute.assert_not_called()
        self.target.output_mute.restore.assert_not_called()

    def meeting_starts(self):
        self.meeting_fakes()
        self.target.start_meeting()

    def meeting_fakes(self):
        target = self.target
        conf = target.conf
        target.conf = mock.MagicMock()
        target.conf.__getitem__.side_effect = lambda key: conf.get(key, "")
        target.meeting_recorder = mock.Mock(active=True)
        target.meeting_recorder.start.side_effect = (
            lambda *args: self.assertFalse(target._muted))
        for name in ("meeting_elapsed", "meeting_ticker"):
            setattr(target, name, mock.Mock())
        target._the_front = mock.Mock(return_value=None)
        target._set_meeting_state = (
            lambda state: setattr(target, "meeting_state", state))
        for patch in (mock.patch.object(app.api, "gives_times", return_value=True),
                      mock.patch.object(app.meeting, "new_base", return_value="m"),
                      mock.patch.object(app.cfg, "meeting_paths",
                                        return_value=("m.json", "m.wav"))):
            patch.start()
            self.addCleanup(patch.stop)


class OlderMinutes(unittest.TestCase):
    """The minutes of an older meeting, written up again from its own row."""

    def target(self, state):
        target = app.Dikte.__new__(app.Dikte)
        target.meeting_state, target.meeting_base = state, "20260801-100000"
        target.home_messages, self.answers = {app.MEETING: ""}, []
        target._mic_prompt = None
        target._waiters = {app.MEETING: [self.answers.append]}
        for name in ("_refresh_tray", "overlay", "tray", "home_window"):
            setattr(target, name, mock.Mock())
        return target

    def test_they_leave_the_meeting_being_recorded_alone(self):
        """Its state is what lets it be stopped, saved and ended at the limit."""
        for state in (app.M_RECORDING, app.M_WORKING):
            for end in (lambda t: t._on_meeting_finished("20260731-090000", "Planning"),
                        lambda t: t._on_meeting_failed("20260731-090000", "no credit")):
                target = self.target(state)
                end(target)
                self.assertEqual(target.meeting_state, state)
                self.assertEqual((self.answers, target.home_messages), ([], {app.MEETING: ""}))
                target.home_window.refresh_results.assert_called_once_with()

    def test_their_progress_is_not_said_of_the_meeting_being_recorded(self):
        for state in (app.M_RECORDING, app.M_WORKING):
            target = self.target(state)
            target.state, target.meeting_message = app.IDLE, ""
            target._on_meeting_progress("20260731-090000", "Writing the minutes")
            self.assertEqual(target.meeting_message, "")
            target.tray.setToolTip.assert_not_called()
            target._on_meeting_progress("20260801-100000", "Transcribing")
            self.assertEqual(target.meeting_message, "Transcribing")

    def test_the_meetings_own_end_frees_the_page_and_answers_who_waits(self):
        target = self.target(app.M_WORKING)
        target._on_meeting_failed("20260801-100000", "no credit")
        self.assertEqual(target.meeting_state, app.M_IDLE)
        self.assertEqual(self.answers, [
            {"ok": False, "base": "20260801-100000", "error": "no credit"}])

    def test_without_a_meeting_under_way_the_page_says_how_it_went(self):
        target = self.target(app.M_IDLE)
        target._on_meeting_failed("20260731-090000", "no credit")
        self.assertEqual(target.home_messages[app.MEETING], "Failed: no credit")


if __name__ == "__main__":
    unittest.main()
