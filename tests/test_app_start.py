"""The login start, and where a window opened from the tray comes up."""

import unittest
from unittest import mock

from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QWidget

from dikte import app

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


class ADictationRecording:
    """The controller, built without a tray or a microphone, recording a
    dictation for the editor."""

    def setUp(self):
        super().setUp()
        target = self.target = app.Dikte.__new__(app.Dikte)
        target.conf = {"mic_target": "", "max_seconds": 300,
                       "mute_output_while_recording": False}
        target.meeting_state = app.M_IDLE
        target._muted, target._unmuting, target._held_cue = False, 0, None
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

    def land_the_unmute(self):
        """What OutputMute does on the GUI thread once the speakers are back."""
        self.target.output_mute.restore.call_args.kwargs["then"]()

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
        self.assertEqual(self.order.mock_calls[-1], mock.call.restore(
            then=self.target._unmuted))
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
            mock.call.restore(then=self.target._unmuted), mock.call.mute()])

    def test_quitting_mid_recording_unmutes_and_waits(self):
        self.start()
        self.target.evdev = mock.Mock()
        with mock.patch.object(app.ggml, "stop_all"):
            self.target.shutdown()
        self.target.output_mute.restore.assert_called_once()
        self.target.output_mute.wait.assert_called_once_with(timeout=5)

    def test_no_mute_while_a_meeting_is_being_recorded(self):
        """The person in the call would stop hearing the other side."""
        self.target.meeting_state = app.M_RECORDING
        self.start()
        self.target.output_mute.mute.assert_not_called()

    def test_a_meeting_gives_back_what_a_dictation_muted(self):
        self.start()
        self.meeting_starts()
        self.assertEqual(self.order.mock_calls, [
            mock.call.mute(), mock.call.restore(then=self.target._unmuted)])
        # Asked for before the meeting opens its capture; see meeting_starts.
        self.target.meeting_recorder.start.assert_called_once()

    def test_a_meeting_is_never_muted(self):
        """A meeting records what the speakers play, on purpose."""
        self.meeting_starts()
        self.target.stop_meeting()
        self.target.output_mute.mute.assert_not_called()
        self.target.output_mute.restore.assert_not_called()

    def meeting_starts(self):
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
        with mock.patch.object(app.api, "gives_times", return_value=True), \
                mock.patch.object(app.meeting, "new_base", return_value="m"), \
                mock.patch.object(app.cfg, "meeting_paths",
                                  return_value=("m.json", "m.wav")):
            target.start_meeting()


if __name__ == "__main__":
    unittest.main()
