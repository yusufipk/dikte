"""The login start, and where a window opened from the tray comes up."""

import collections
import unittest
from unittest import mock

from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QWidget

from dikte import app, config as cfg
from tests.support import DikteTest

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


class DiscardedMeeting(DikteTest):
    """A meeting thrown away by hand keeps its file until it cannot be taken
    back any more."""

    def setUp(self):
        super().setUp()
        self.later = []
        patch = mock.patch.object(app.QTimer, "singleShot",
                                  side_effect=lambda ms, fn: self.later.append((ms, fn)))
        patch.start()
        self.addCleanup(patch.stop)
        self.target = app.Dikte.__new__(app.Dikte)
        self.target._discarded_meeting = None
        for name in ("meeting_ticker", "meeting_recorder", "overlay", "meetings", "tray", "cues",
                     "_settle", "_refresh_tray"):
            setattr(self.target, name, mock.Mock())
        self.target._quitting = False
        self.target.meeting_base = "20261111-140000"
        self.target.meeting_state = app.M_RECORDING
        self.wav = cfg.meeting_paths(self.target.meeting_base)[1]
        self.wav.parent.mkdir(parents=True, exist_ok=True)
        self.wav.write_bytes(b"sound")
        self.target.meeting_recorder.cancel.return_value = 1800.0

    def files(self):
        return sorted(path.name for path in cfg.MEETINGS_DIR.glob("*.wav"))

    def test_it_can_be_taken_back_and_is_then_written_up(self):
        self.target.cancel_meeting()
        self.target.meeting_recorder.cancel.assert_called_once_with(keep=True)
        self.assertEqual(self.target.meeting_state, app.M_IDLE)
        self.assertTrue(self.target.discarded_meeting())
        self.assertEqual(self.files(), ["20261111-140000.discarded.wav"])
        self.target.restore_meeting()
        self.assertFalse(self.target.discarded_meeting())
        self.assertEqual(self.files(), ["20261111-140000.wav"])
        self.assertEqual(self.target.meeting_state, app.M_WORKING)
        entry = self.target.meetings.run.call_args.args[0]
        self.assertEqual((entry["base"], entry["duration"]), ("20261111-140000", 1800.0))
        # The timer of the discard has nothing left to delete.
        self.later[0][1]()
        self.assertEqual(self.files(), ["20261111-140000.wav"])

    def test_its_file_goes_after_a_while(self):
        self.target.cancel_meeting()
        ms, forget = self.later[0]
        self.assertEqual(ms, app.MEETING_UNDO_FOR * 1000)
        forget()
        self.assertFalse(self.target.discarded_meeting())
        self.assertEqual(self.files(), [])
        self.target.restore_meeting()
        self.target.meetings.run.assert_not_called()

    def test_one_with_nothing_in_it_is_gone_at_once(self):
        self.target.meeting_recorder.cancel.return_value = 0
        self.target.cancel_meeting()
        self.assertFalse(self.target.discarded_meeting())

    def test_the_tray_takes_it_back_too(self):
        self.target._discard_or_restore_meeting()
        self.assertTrue(self.target.discarded_meeting())
        self.target._discard_or_restore_meeting()
        self.assertEqual(self.files(), ["20261111-140000.wav"])

    def test_what_a_crash_left_behind_is_deleted(self):
        self.target.cancel_meeting()
        kept = cfg.MEETINGS_DIR / "20261110-090000.wav"
        kept.write_bytes(b"sound")
        app.meeting.drop_discarded()
        self.assertEqual(self.files(), [kept.name])


class Discarded(unittest.TestCase):
    """A dictation thrown away by hand can be taken back for a moment."""

    def setUp(self):
        StartOver.setUp(self)
        self.later = []
        patch = mock.patch.object(app.QTimer, "singleShot",
                                  side_effect=lambda ms, fn: self.later.append((ms, fn)))
        patch.start()
        self.addCleanup(patch.stop)
        self.target.home = self.target._home = mock.Mock()
        self.target.recorder.cancel.return_value = (b"\0\0" * 100, 90.0, [0.2])
        self.target._on_recorded = mock.Mock()

    def cancel(self, seconds):
        with mock.patch.object(app.Dikte, "_recorded_seconds", return_value=seconds):
            self.target._cancel()

    def test_a_long_one_is_kept_and_then_transcribed_for_copying(self):
        self.cancel(90)
        self.target.recorder.cancel.assert_called_once_with(keep=True)
        self.assertTrue(self.target.discarded())
        self.assertEqual(self.target.state, app.IDLE)
        with mock.patch.object(app.audio, "write_wav", return_value="/x/take.wav") as write:
            self.target.restore_discarded()
        write.assert_called_once_with(b"\0\0" * 100)
        self.target._on_recorded.assert_called_once_with("/x/take.wav", 90.0, [0.2])
        self.assertEqual(self.target.state, app.BUSY)
        # The window it was dictated for is no longer in front.
        self.assertIs(self.target.paste_override[app.DICTATION], False)
        self.assertEqual(self.target.profile_before, "profile lookup")
        self.assertFalse(self.target.discarded())

    def test_a_short_one_is_gone(self):
        self.cancel(app.UNDO_FROM - 1)
        self.target.recorder.cancel.assert_called_once_with()
        self.assertFalse(self.target.discarded())
        self.target.restore_discarded()
        self.target._on_recorded.assert_not_called()

    def test_one_that_no_sound_came_into_is_gone(self):
        self.target.recorder.cancel.return_value = (b"", 0.0, [])
        self.cancel(90)
        self.assertFalse(self.target.discarded())

    def test_a_microphone_that_does_not_open_leaves_it_to_be_taken_back(self):
        self.cancel(90)
        self.target.recorder.active = False
        self.target._begin_recording(app.DICTATION)
        self.assertTrue(self.target.discarded())

    def test_it_is_forgotten_after_a_while_and_by_the_next_recording(self):
        self.cancel(90)
        ms, forget = self.later[-1]
        self.assertEqual(ms, app.UNDO_FOR * 1000)
        forget()
        self.assertFalse(self.target.discarded())
        self.target.state = app.RECORDING
        self.cancel(90)
        self.assertTrue(self.target.discarded())
        self.target._begin_recording(app.DICTATION)
        self.assertFalse(self.target.discarded())


class StopTranscribing(unittest.TestCase):
    """Calling off the dictation that is being written out."""

    ROW = {"failed": True, "stopped": True, "audio": "/kept.wav"}

    def setUp(self):
        target = self.target = app.Dikte.__new__(app.Dikte)
        target.state, target.ask_state = app.BUSY, app.IDLE
        target.settings_window = target.home_window = None
        target.home_messages, target._waiters = {}, {}
        target._transcripts_pending = 1
        target._queued_retries = collections.deque([False])
        target._refresh_tray = mock.Mock()
        for name in ("cues", "overlay", "tray", "pipeline"):
            setattr(target, name, mock.Mock())
        target.pipeline.abandon.return_value = True
        target.pipeline.stopped_row = self.ROW

    def test_it_says_that_it_stops_until_it_has(self):
        self.target.stop_transcription()
        self.target._on_stage("Cleaning up…")   # sent before the stop
        self.assertEqual(self.target.home_messages["dictation_stage"], "Stopping…")
        self.target.overlay.show_busy.assert_called_once_with("Stopping…")
        waiting = []
        self.target._waiters[app.DICTATION] = [waiting.append]
        self.target._on_dictation_stopped()
        self.assertEqual(self.target.state, app.IDLE)
        self.assertTrue(waiting[0]["cancelled"])
        self.assertEqual(self.target.home_messages[app.DICTATION],
                         "Stopped. The recording is kept in the history.")
        self.assertIs(self.target.home_messages["dictation_stopped"], self.ROW)
        # The next run's steps are shown again.
        self.target._on_stage("Transcribing…")
        self.assertEqual(self.target.home_messages["dictation_stage"], "Transcribing…")

    def test_one_that_could_not_be_kept_is_not_called_kept(self):
        self.target.pipeline.stopped_row = None
        self.target._on_dictation_stopped()
        self.assertEqual(self.target.home_messages[app.DICTATION], "Stopped.")
        self.assertNotIn("dictation_stopped", self.target.home_messages)

    def test_a_text_already_on_its_way_out_is_left_alone(self):
        self.target.pipeline.abandon.return_value = False
        self.target.stop_transcription()
        self.assertEqual(self.target.home_messages, {})
        self.target.overlay.show_busy.assert_not_called()

    def test_a_recording_started_meanwhile_goes_on(self):
        self.target.stop_transcription()
        self.target.state = app.RECORDING
        self.target.overlay.reset_mock()
        self.target._on_dictation_stopped()
        self.assertEqual(self.target.state, app.RECORDING)
        self.assertEqual(self.target.overlay.mock_calls, [])

    def test_the_one_queued_behind_it_keeps_the_page_busy(self):
        self.target._transcripts_pending = 2
        self.target._queued_retries.append(False)
        self.target._on_dictation_stopped()
        self.assertEqual(self.target.state, app.BUSY)
        self.assertNotIn(app.DICTATION, self.target.home_messages)

    def test_the_run_before_it_does_not_end_the_stopping(self):
        self.target._transcripts_pending = 2
        self.target._queued_retries.append(False)
        self.target.conf, self.target._last_paste = {"auto_paste": True}, True
        self.target.stop_transcription()
        # Its result was already on the way when the stop was pressed.
        self.target._on_finished("one", "One.", "", "en")
        self.assertTrue(self.target.stopping)
        self.target._on_stage("Cleaning up…")
        self.assertEqual(self.target.home_messages["dictation_stage"], "Stopping…")
        self.target._on_dictation_stopped()
        self.assertFalse(self.target.stopping)

    def test_a_recording_is_not_a_transcription(self):
        self.target.state = app.RECORDING
        self.target.stop_transcription()
        self.target.pipeline.abandon.assert_not_called()


class StoppedMinutes(unittest.TestCase):
    def test_the_page_is_free_again_and_whoever_waits_is_told(self):
        target = app.Dikte.__new__(app.Dikte)
        target.meeting_state, target.meeting_message = app.M_WORKING, "Writing the minutes…"
        target.meeting_base = "20260801-100000"
        target._refresh_tray, answers = mock.Mock(), []
        target._waiters = {app.MEETING: [answers.append]}
        target._on_meeting_stopped("20260801-100000")
        self.assertEqual((target.meeting_state, target.meeting_message), (app.M_IDLE, ""))
        self.assertEqual(answers, [{"ok": False, "cancelled": True,
                                    "base": "20260801-100000", "error": "stopped"}])
        self.assertEqual(target.home_messages[app.MEETING], "Stopped.")   # no failure

    def test_an_older_meetings_minutes_leave_the_one_being_recorded_alone(self):
        for state in (app.M_RECORDING, app.M_WORKING):
            for end in (lambda t: t._on_meeting_stopped("20260731-090000"),
                        lambda t: t._on_meeting_finished("20260731-090000", "Planning"),
                        lambda t: t._on_meeting_failed("20260731-090000", "no credit")):
                target = app.Dikte.__new__(app.Dikte)
                target.meeting_state, target.meeting_base = state, "20260801-100000"
                target.home_messages, answers = {app.MEETING: ""}, []
                target._waiters = {app.MEETING: [answers.append]}
                for name in ("_refresh_tray", "overlay", "tray", "home_window"):
                    setattr(target, name, mock.Mock())
                end(target)
                self.assertEqual(target.meeting_state, state)
                self.assertEqual((answers, target.home_messages), ([], {app.MEETING: ""}))
                target.home_window.refresh_results.assert_called_once_with()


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


if __name__ == "__main__":
    unittest.main()
