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


class StartOver(unittest.TestCase):
    """A dictation thrown away and recorded again, for the same window."""

    def setUp(self):
        target = self.target = app.Dikte.__new__(app.Dikte)
        target.conf = {"mic_target": "", "max_seconds": 300}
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
        for name in ("ticker", "elapsed", "recorder", "cues", "overlay", "ask_overlay"):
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
