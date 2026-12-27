"""Dikte: press Ctrl+Space, talk, press again to transcribe, clean up and paste.

This is the application: the tray icon, the state machine, and the socket the
terminal talks to. Every verb it answers is in cli.py, which is also what runs
`dikte --help`; the only argument handled here is --gui, which is how the
command line says "there is no instance to talk to, so be one".

Nothing runs this file directly; __main__.py is what the launchers start.
"""

import collections
import contextlib
import ctypes
import ctypes.util
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

# A Wayland client cannot place a window in a screen corner, so the indicator
# is drawn through XWayland.
if os.environ.get("XDG_SESSION_TYPE") == "wayland" and os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

# An application started from the Finder is given none of the shell's PATH, so
# Homebrew's ffmpeg is invisible to it. Put the two places brew installs to in
# front, before anything goes looking for a program.
if sys.platform == "darwin":
    os.environ["PATH"] = os.pathsep.join(
        part for part in ("/opt/homebrew/bin", "/usr/local/bin",
                          os.environ.get("PATH", "")) if part
    )

from PyQt6.QtCore import (QObject, QTimer, QElapsedTimer, QSocketNotifier,  # noqa: E402
                          Qt, QUrl, pyqtSignal)
from PyQt6.QtGui import (QAction, QCursor, QDesktopServices, QIcon,  # noqa: E402
                         QKeySequence)
from PyQt6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon  # noqa: E402

from . import api  # noqa: E402
from . import assistant  # noqa: E402
from . import audio  # noqa: E402
from . import cli  # noqa: E402
from . import config as cfg  # noqa: E402
from . import cues  # noqa: E402
from . import frontapp  # noqa: E402
from . import ggml  # noqa: E402
from . import hotkey  # noqa: E402
from . import hub  # noqa: E402
from . import i18n  # noqa: E402
from . import integrate  # noqa: E402
from . import ipc  # noqa: E402
from . import mac_window  # noqa: E402
from . import meeting  # noqa: E402
from . import paste  # noqa: E402
from . import profiles  # noqa: E402
from . import selection  # noqa: E402
from . import trayicon  # noqa: E402
from . import update  # noqa: E402
from .i18n import t  # noqa: E402
from .meeting import MeetingPipeline  # noqa: E402
from . import answer_window  # noqa: E402
from .answer_window import AnswerWindow  # noqa: E402
from .overlay import LIVE, Overlay, active_screen, can_offer_lengths  # noqa: E402
from .settings_ui import SettingsWindow  # noqa: E402
from .home_ui import HomeWindow  # noqa: E402
from .worker import Pipeline  # noqa: E402

SERVER_NAME = ipc.SERVER_NAME
IDLE, RECORDING, BUSY = "idle", "recording", "busy"
# Dictation and a command for the agent are two runs of the same machinery, kept
# apart so that neither waits on the other: an agent can spend a minute thinking,
# and having dictation blocked for that minute is the whole problem. They share
# only the microphone, which is one device and so can serve one of them at a time.
DICTATION, ASK = "dictation", "ask"
# A meeting runs alongside dictation rather than through it: writing up an hour
# of audio takes minutes, and dictation should not be held hostage to it.
MEETING = "meeting"
M_IDLE, M_RECORDING, M_WORKING = "idle", "recording", "working"

# The KDE shortcut answers a key press by launching a whole Python process, so
# its toggle lands well after the built-in listener has handled the same press.
# Anything arriving inside this window is that echo, not a second press.
ECHO_MS = 2000
HOLD_DELAY_MS = 250

# How long the indicator stays up at the start of a meeting. Long enough to see
# both halves of the waveform move, which is the one check that matters, and
# short enough not to sit in the corner for the rest of the hour.
PEEK_MS = 12000

# How long the start cue is given before the speakers are muted under it; see
# Dikte._play. A recording whose cue never came, a microphone that has yet to
# hand anything over, is muted this many seconds in all the same.
START_CUE_MS = 400
MUTE_ANYWAY_SECONDS = 2

# When the releases page is looked at, and how often it is thought about after
# that. The delay is there so that a check never shares the first seconds of a
# start with the model being loaded and the desktop drawing the tray; the
# interval is not the interval between checks, which update.py holds at a day,
# but how often that clock is read, so that a machine left running for a week
# still asks once a day rather than once a boot.
UPDATE_DELAY_MS = 20000
UPDATE_POLL_MS = 3 * 3600 * 1000


class UpdateCheck(QObject):
    """One look at the releases page, off the interface thread.

    An object of its own because the application is not one: a plain thread
    cannot touch a widget, and a signal is the only way back onto the thread
    that may.
    """

    # The newer release, or None when there is nothing to say, and the reason
    # nothing could be found out instead.
    done = pyqtSignal(object, str)

    def start(self):
        def work():
            try:
                self.done.emit(update.check(), "")
            except hub.HubError as exc:
                self.done.emit(None, str(exc))

        threading.Thread(target=work, daemon=True).start()


class _ProfileLookup:
    """The profile for one recording, worked out beside it.

    result() is asked for on the dictation thread, never on this one: it may
    wait for the lookup, and the main thread is what draws the indicator."""

    # Longer than the worst case frontapp can spend, each call capped at its
    # TIMEOUT of 0.5 s: four calls under KDE, five under GNOME (List, three
    # Details, GetTitle). Waited on the dictation thread, where it holds up
    # nothing on screen.
    WAIT = 3.0

    def __init__(self, conf, front):
        self._conf = conf
        self._front = front
        self._choice = None
        self._thread = None
        # Once result() has answered, a lookup finishing late changes nothing:
        # the dictation has already gone ahead under that answer.
        self._lock = threading.Lock()
        self._settled = False
        self.length = ""   # picked on the indicator; see pick()
        self.formality = None
        self.unkept = {}   # of that, what is not in the profile yet
        try:
            detect = profiles.wants_detection(conf)
        except Exception:
            detect = False
        if detect:
            self._thread = threading.Thread(target=self._look, daemon=True)
            self._thread.start()
        else:
            self._choose("", looked=False)

    def _choose(self, program, looked=True, title=""):
        try:
            choice = profiles.choose(self._conf, program, looked, title)
        except Exception as exc:  # a profile is never worth a dictation
            print(f"dikte: could not choose a profile: {exc}", file=sys.stderr)
            return
        with self._lock:
            if not self._settled:
                self._choice = choice

    def _look(self):
        # The title, for a browser, only when some profile lists a site. It
        # goes into the choice and no further: the Choice keeps the keyword
        # that matched, never the title.
        if profiles.wants_titles(self._conf):
            program, title = frontapp.front(self._front, profiles.is_browser)
        else:
            program, title = frontapp.program_name(self._front), ""
        self._choose(program, title=title)

    def pick(self, length=None, formality=None):
        """What was picked on the indicator while this was recorded. Held here
        because this is what goes with the job however it ends."""
        with self._lock:
            if length is not None:
                self.length = length
                self.unkept["brevity"] = profiles.LENGTHS[length]
            if formality == "" and self._choice is None:
                # Clicked off before the profile's own was even marked: a
                # click taken back, and not a pick of none.
                self.formality = None
                self.unkept.pop("formality", None)
            elif formality is not None:
                self.formality = self.unkept["formality"] = formality

    def take_unkept(self):
        with self._lock:
            style, self.unkept = self.unkept, {}
            return style

    def _picked(self):
        return profiles.with_formality(
            profiles.with_length(self._choice, self.length), self.formality)

    def peek(self):
        """The Choice as it stands, or None while it is still being looked up."""
        with self._lock:
            return self._picked()

    def result(self):
        looked = self._thread is not None
        if looked:
            self._thread.join(self.WAIT)
            self._thread = None
        with self._lock:
            missing = self._choice is None
        fallback = None
        if missing:
            # Still asking, or the choice failed: the Default profile, said so
            # in the history like any other program that could not be found
            # out. None only when even that cannot be worked out.
            try:
                fallback = profiles.choose(self._conf, "", looked)
            except Exception as exc:  # a profile is never worth a dictation
                print(f"dikte: could not choose a profile: {exc}",
                      file=sys.stderr)
        with self._lock:
            # Unless the answer landed in the moment since the wait ended.
            if self._choice is None:
                self._choice = fallback
            self._settled = True
            return self._picked()


# How long `record --seconds` waits past its seconds for a microphone that
# has not delivered any sound yet before it gives up on the recording.
MIC_OPEN_GRACE = 5.0

class Dikte:
    # Whether the indicator is still waiting for the profile lookup to say
    # which length this recording starts at. See _offer_lengths.
    _lengths_pending = False
    # The lookup of the dictation that had the last pick. See _keep_later.
    _last_picked = None

    def __init__(self, app):
        self.app = app
        self.conf = cfg.Config()
        # run_app hands the one-instance lock over after construction; a Dikte
        # built without one (the tests) restarts without touching a lock.
        self.instance_lock = None
        self._registry_shortcuts = True   # settled by _apply_settings below
        self.state = IDLE
        self.ask_state = IDLE
        # Which of the two the microphone is currently serving, or None.
        self.recorder_owner = None
        # A recording that is running but taking nothing in. Not a state of its
        # own: everything that can be done to a recording can be done to a
        # paused one, and a fourth state would have to say so four times over.
        self.paused = False
        # Paused time, which is time the recording does not have: the clock on
        # screen and the limit both go by what was actually captured.
        self._paused_ms = 0
        self._paused_at = 0
        self.meeting_state = M_IDLE
        self.meeting_base = ""
        self.meeting_message = ""
        # Whether this recording muted the speakers, how many unmutes have yet
        # to land, the cues waiting for them, and whether a meeting is too.
        self._muted = False
        self._unmuting = 0
        self._held_cues = []
        # The run whose start cue is still sounding, which its mute waits for.
        self._start_cue_run = None
        self._meeting_pending = False
        self._stop_held_since = None
        self._restarting = False
        self.settings_window = None
        self.home_window = None
        self.home_messages = {}
        # The single-instance server, handed over once run_app has opened it, so
        # that a restart can stop answering before the replacement starts.
        self.server = None
        self._quitting = False
        # A request that asked to be told how its run ended waits in here until
        # the run gets there, keyed by which of the three it was waiting on.
        self._waiters = {}
        # Whether the next run pastes, when the request said so instead of
        # leaving it to the setting.
        self.paste_override = {}
        # Which recording is the current one, so a timer set for the run that
        # started it cannot stop the one that came after.
        self._run_id = 0
        # Whether the current recording has had its first block of sound. See
        # _on_level.
        self._heard = False
        # Dictations handed to the pipeline and not yet out of it. More than
        # one is normal: the microphone is free while a transcript is being
        # cleaned up, so the next dictation can already be spoken, and it then
        # queues up behind the one still going.
        self._transcripts_pending = 0
        # Which of those are retries from the history, in queue order. The
        # pipeline finishes runs in the order they were queued, so the front of
        # this queue says whether the run that just settled was one. A retry
        # answers nobody waiting on a dictation of their own.
        self._queued_retries = collections.deque()
        # The application that was in front when the recording started, which
        # is where the transcript is meant to go, and the timer watching for
        # the moment it has to be put back there. macOS only; see
        # _give_the_front_back.
        self.front_before = None
        self._front_watch = None
        # The writing profile the current dictation was started under, chosen
        # from the program in front at the same moment as the above.
        self.profile_before = None
        # A question about the selection rides on the agent's run: the same
        # microphone turn and the same pipeline, plus the selection read at the
        # key press and the window its answer is shown in.
        self.assist_grab = None
        self.answer_window = None
        # Where answer windows' Apply and Copy threads report, by token. It
        # outlives every window, so a window can be deleted the moment it is
        # replaced, and a late failure still has somewhere to be said.
        self.answer_bridge = answer_window.shared_bridge()
        self.answer_bridge.apply_finished.connect(self._on_answer_applied)

        self.overlay = Overlay(self.conf["overlay_corner"],
                               screen_name=self.conf["overlay_screen"],
                               follow_pointer=self.conf["overlay_follows_pointer"],
                               theme_name=self.conf["theme"])
        # The agent's indicator sits on top of the dictation one when both are
        # up, and drops into the corner when it is alone there.
        self.ask_overlay = Overlay(self.conf["overlay_corner"], below=self.overlay,
                                   dismissable=True,
                                   screen_name=self.conf["overlay_screen"],
                                   follow_pointer=self.conf["overlay_follows_pointer"],
                               theme_name=self.conf["theme"])
        self.overlay.length_picked.connect(self._on_length_picked)
        self.overlay.formality_picked.connect(self._on_formality_picked)
        self.recorder = audio.Recorder()
        self.output_mute = audio.OutputMute()
        # An unmute like any other: cues and a meeting wait for it, and a
        # failure is said.
        self._unmuting += 1
        self.output_mute.recover(then=self._unmuted)
        self.cues = cues.AudioCues()
        self.pipeline = Pipeline(self.conf)
        self.ask_pipeline = Pipeline(self.conf)
        self.meeting_recorder = audio.MeetingRecorder()
        self._mic_prompt = None
        self.meetings = MeetingPipeline(self.conf)
        self.evdev = hotkey.listener()
        # Before anything of ours is started: a server from a Dikte that was
        # killed outright is still holding a model in memory.
        ggml.sweep()
        # The first dictation with no microphone picked would otherwise pay for
        # the ffmpeg device listing on the key press itself, seconds of nothing
        # happening at the least explicable moment. Warmed the way the models
        # are, off the main thread; the listing caches itself.
        if sys.platform == "win32" and not self.conf["mic_target"]:
            threading.Thread(target=audio.list_sources, daemon=True).start()

        self.recorder.level.connect(self._on_level)
        self.recorder.stopped.connect(self._on_recorded)
        self.recorder.died.connect(self._on_recorder_died)
        self.recorder.failed.connect(self._on_recorder_error)
        self.pipeline.stage.connect(self._on_stage)
        self.pipeline.finished.connect(self._on_finished)
        self.pipeline.failed.connect(self._on_pipeline_failed)
        self.ask_pipeline.stage.connect(self._on_ask_stage)
        self.ask_pipeline.finished.connect(self._on_ask_finished)
        self.ask_pipeline.failed.connect(self._on_ask_error)
        self.ask_pipeline.cancelled.connect(self._on_ask_cancelled)
        self.ask_pipeline.answered.connect(self._on_assist_answered)
        self.ask_pipeline.heard.connect(self._on_ask_heard)
        self.meeting_recorder.levels.connect(self._on_meeting_levels)
        self.meeting_recorder.stopped.connect(self._on_meeting_recorded)
        self.meeting_recorder.died.connect(self._on_meeting_died)
        self.meeting_recorder.warned.connect(self._on_meeting_warning)
        self.meeting_recorder.microphone_change.connect(self._offer_microphone)
        self.meeting_recorder.failed.connect(self._on_meeting_error)
        self.meetings.progress.connect(self._on_meeting_progress)
        self.meetings.finished.connect(self._on_meeting_finished)
        self.meetings.failed.connect(self._on_meeting_failed)
        self._listener_settings = None
        self.evdev.failed.connect(self._on_listener_error)
        self._held_runs = {}
        self._pending_holds = {}
        self._hold_events = {}

        self.elapsed = QElapsedTimer()
        self.meeting_elapsed = QElapsedTimer()
        self.last_toggle = {}   # action name -> QElapsedTimer, see _repeated
        self.last_evdev = {}
        self.ticker = QTimer()
        self.ticker.setInterval(100)
        self.ticker.timeout.connect(self._tick)
        self.meeting_ticker = QTimer()
        self.meeting_ticker.setInterval(500)
        self.meeting_ticker.timeout.connect(self._meeting_tick)

        # What the last check found, read from disk rather than asked for, so
        # that a tray built in the next line already knows to say so.
        self.update_release = update.pending()
        self.updates = UpdateCheck()
        self.updates.done.connect(self._on_update_checked)
        self.update_ticker = QTimer()
        self.update_ticker.setInterval(UPDATE_POLL_MS)
        self.update_ticker.timeout.connect(self._look_for_update)
        self.update_ticker.start()
        QTimer.singleShot(UPDATE_DELAY_MS, self._look_for_update)

        self.tray = QSystemTrayIcon()
        # The tray object lives for the process lifetime, while its menu is
        # rebuilt when settings change. Connect once here so a rebuild cannot
        # make one click dispatch the same action more than once.
        self.tray.activated.connect(self._tray_clicked)
        self._apply_settings()
        self.tray.show()

    # ---- tray ----------------------------------------------------------

    def _build_tray(self):
        # Keep menu and actions on self: PyQt does not take ownership when they
        # are only passed to addAction(), and garbage collection eats them.
        self.menu = QMenu()
        self.toggle_action = QAction(t("Start recording"), self.menu)
        self.toggle_action.triggered.connect(self._toggle)
        self.menu.addAction(self.toggle_action)

        # Named in _refresh_tray as well, since it says one of two things.
        self.pause_action = QAction(t("Pause the recording"), self.menu)
        self.pause_action.triggered.connect(self._toggle_pause)
        self.pause_action.setEnabled(False)
        self.menu.addAction(self.pause_action)

        # Named in _refresh_tray, which is where the chosen provider is known.
        self.ask_action = QAction("", self.menu)
        self.ask_action.triggered.connect(self._toggle_ask)
        self.menu.addAction(self.ask_action)

        self.reset_action = QAction(t("Start a new conversation"), self.menu)
        self.reset_action.triggered.connect(self.reset_conversation)
        self.menu.addAction(self.reset_action)

        self.ask_cancel_action = QAction("", self.menu)
        self.ask_cancel_action.triggered.connect(self.cancel_ask)
        self.ask_cancel_action.setEnabled(False)
        self.menu.addAction(self.ask_cancel_action)

        self.cancel_action = QAction(t("Discard the recording"), self.menu)
        # The inner method, so that a menu click is never mistaken for the KDE
        # shortcut echoing the built-in listener's press.
        self.cancel_action.triggered.connect(self._cancel)
        self.cancel_action.setEnabled(False)
        self.menu.addAction(self.cancel_action)
        self.menu.addSeparator()

        self.meeting_action = QAction(t("Record a meeting"), self.menu)
        self.meeting_action.triggered.connect(self._toggle_meeting)
        self.menu.addAction(self.meeting_action)

        self.meeting_cancel_action = QAction(t("Discard the meeting"), self.menu)
        self.meeting_cancel_action.triggered.connect(self.cancel_meeting)
        self.meeting_cancel_action.setEnabled(False)
        self.menu.addAction(self.meeting_cancel_action)
        self.menu.addSeparator()

        # Named in _refresh_update, and hidden until a check has found one.
        self.update_action = QAction("", self.menu)
        self.update_action.triggered.connect(self.open_release_page)
        self.menu.addAction(self.update_action)

        # Named in _refresh_tray, which is where the loaded models are known.
        self.unload_action = QAction("", self.menu)
        self.unload_action.triggered.connect(self.unload_models)
        self.menu.addAction(self.unload_action)

        self.home_action = QAction(t("Open Dikte"), self.menu)
        self.home_action.triggered.connect(self.open_home)
        self.menu.addAction(self.home_action)

        self.settings_action = QAction(t("Settings…"), self.menu)
        self.settings_action.triggered.connect(self.open_settings)
        self.menu.addAction(self.settings_action)

        self.restart_action = QAction(t("Restart"), self.menu)
        self.restart_action.triggered.connect(self.restart)
        self.menu.addAction(self.restart_action)
        self.menu.addSeparator()

        self.quit_action = QAction(t("Quit"), self.menu)
        self.quit_action.triggered.connect(self.app.quit)
        self.menu.addAction(self.quit_action)

        if _uses_native_tray_context_menu():
            self.tray.setContextMenu(self.menu)
        else:
            # On macOS the native menu opens on the same press that emits
            # Trigger, so one click both showed the menu and ran its action.
            self.tray.setContextMenu(None)
        # A model unloads itself in the background, so what the unload row says
        # goes stale between state changes. Refreshed as the menu opens, which
        # is the only moment anybody reads it.
        self.menu.aboutToShow.connect(self._refresh_tray)
        self.tray.setToolTip(t("Dikte: ready"))
        self._refresh_update()
        self._set_icon("audio-input-microphone")

    def _tray_clicked(self, reason):
        if (sys.platform == "darwin"
                and reason == QSystemTrayIcon.ActivationReason.Context):
            self.menu.popup(QCursor.pos())
            return
        if reason != QSystemTrayIcon.ActivationReason.Trigger:
            return
        # The icon ends whatever is being recorded rather than only a dictation.
        # The two shortcuts are each tied to their own mode, on purpose, but the
        # icon is one button: having it refuse to stop a recording it can see is
        # just a button that does nothing.
        if self.ask_state == RECORDING:
            self._toggle_ask()
        else:
            self._toggle()

    def _set_icon(self, name):
        # The theme first, so a Linux desktop keeps its own icons, then the ones
        # drawn in trayicon.py. macOS has no theme at all and would otherwise be
        # handed a null icon, which in a menu bar is an item you cannot see.
        icon = QIcon.fromTheme(name)
        if icon.isNull():
            icon = trayicon.icon(name)
        if icon.isNull():
            icon = QIcon.fromTheme("audio-input-microphone")
        self.tray.setIcon(icon)

    # ---- state ----------------------------------------------------------

    @property
    def recording(self):
        """True while the microphone is serving either of the two.

        Read off the states rather than off recorder_owner, which outlives the
        recording: it is still set between stop() and the audio arriving, and
        the microphone is free in that gap.
        """
        return RECORDING in (self.state, self.ask_state)

    def _set_state(self, state):
        self.state = state
        self._refresh_tray()

    def _set_ask_state(self, state):
        self.ask_state = state
        self._refresh_tray()

    def _set_meeting_state(self, state):
        self.meeting_state = state
        if state != M_RECORDING and self._mic_prompt is not None:
            self._offer_microphone(None)
        if state != M_WORKING:
            self.meeting_message = ""
        self._refresh_tray()

    def _refresh_tray(self):
        labels = {
            IDLE: ("Start recording", "audio-input-microphone", "Dikte: ready"),
            RECORDING: ("Stop and transcribe", "media-record", "Dikte: recording"),
            BUSY: ("Working…", "view-refresh", "Dikte: working"),
        }
        label, icon, tip = labels[self.state]
        if self.state == BUSY:
            # Still working, but the microphone is free again: the menu offers
            # the next dictation rather than a wait.
            label = "Start recording"
        agent = assistant.display_name(self.conf)

        self.toggle_action.setText(t(label))
        # Blocked only while something is holding the microphone: a transcript
        # still being cleaned up queues the next dictation behind it, and the
        # agent thinking never blocked it at all.
        self.toggle_action.setEnabled(
            self.state == RECORDING or not self.recording
        )
        asked = i18n.name(agent, "dative")
        self.ask_action.setText(
            t("Stop and ask {name}", name=asked) if self.ask_state == RECORDING
            else t("Ask {name}", name=asked)
        )
        self.ask_action.setEnabled(
            self.ask_state == RECORDING
            or (self.ask_state == IDLE and not self.recording)
        )
        self.reset_action.setEnabled(self.ask_state != BUSY)
        self.pause_action.setText(t("Resume the recording") if self.paused
                                  else t("Pause the recording"))
        self.pause_action.setEnabled(self.recording)
        self.cancel_action.setEnabled(self.recording)
        # A command to the agent is the one job long enough to be worth calling
        # off once it is already running.
        self.ask_cancel_action.setText(
            t("Stop {name}", name=i18n.name(agent, "accusative"))
        )
        self.ask_cancel_action.setEnabled(self.ask_state == BUSY)

        # A local model holds its memory whether or not anything is using it, so
        # the menu says which of the two are loaded and offers to give it back.
        # Hidden on a machine that runs neither: there is nothing to unload and
        # nothing to report.
        loaded = [server for server in (ggml.whisper, ggml.llm) if server.running]
        self.unload_action.setVisible(
            self.conf["transcribe_provider"] == "local" or self.conf.uses_local_llm()
        )
        self.unload_action.setText(
            t("Unload the models") if len(loaded) > 1
            else t("Unload the model") if loaded
            else t("No model loaded")
        )
        self.unload_action.setEnabled(bool(loaded))

        # The agent speaks through the icon only when dictation has nothing to
        # say, since dictation is the one being waited on in front of a screen.
        if self.state == IDLE and self.ask_state != IDLE:
            if self.ask_state == RECORDING:
                icon, tip = "media-record", "Dikte: recording for Claude"
            else:
                icon, tip = "view-refresh", "Dikte: talking to Claude"

        # Whichever of the two is holding the microphone, a recording dot that
        # keeps burning while nothing goes in is the icon telling the opposite
        # of what is happening.
        if self.paused and self.recording:
            icon, tip = "media-playback-pause", "Dikte: paused"

        meeting_labels = {
            M_IDLE: "Record a meeting",
            M_RECORDING: "End the meeting and write it up",
            M_WORKING: "Writing the meeting up…",
        }
        self.meeting_action.setText(t(meeting_labels[self.meeting_state]))
        self.meeting_action.setEnabled(self.meeting_state != M_WORKING)
        self.meeting_cancel_action.setEnabled(self.meeting_state == M_RECORDING)

        # A meeting speaks last: it runs for an hour and then works for minutes,
        # so it would otherwise own the icon for most of the day.
        if self.state == IDLE and self.ask_state == IDLE and self.meeting_state != M_IDLE:
            if self.meeting_state == M_RECORDING:
                icon, tip = "media-record", t("Dikte: in a meeting")
            else:
                icon = "view-refresh"
                tip = self.meeting_message or t("Dikte: writing the meeting up")
            self._set_icon(icon)
            self.tray.setToolTip(tip)
            return
        self._set_icon(icon)
        self.tray.setToolTip(t(tip))

    # ---- actions ---------------------------------------------------------

    def toggle(self):
        """A toggle from outside this process: the KDE shortcut, or the CLI."""
        self._external("toggle", self._toggle)

    def toggle_ask(self):
        self._external("ask", self._toggle_ask)

    def toggle_meeting(self):
        self._external("meeting", self._toggle_meeting)

    def toggle_assist(self):
        self._external("assist", self._toggle_assist)

    def toggle_pause(self):
        self._external("pause", self._toggle_pause)

    def cancel(self):
        self._external("cancel", self._cancel)

    def start_over(self):
        self._external("start-over", self._start_over)

    def _external(self, name, handler):
        # The built-in listener sees the key press the instant it happens, so a
        # toggle arriving right behind one is the desktop's own shortcut catching
        # up on that same press. Its lateness is also the proof we were waiting for
        # that the shortcut is live, which leaves the listener with nothing to
        # do but double every press.
        # Where nothing was installed there is no shortcut to catch up, and
        # retiring the listener would leave the keys with nowhere to arrive.
        timer = self.last_evdev.get(name)
        # The snapshot from _apply_settings: which desktop this is cannot
        # change under a running process, and asking hotkey again here costs a
        # PATH scan on every key press.
        if (self._registry_shortcuts and self.evdev.running
                and timer is not None and timer.elapsed() < ECHO_MS):
            if not self.held_dictation and not self._pending_holds:
                self._retire_listener()
            return
        if self._registry_shortcuts and name == "toggle":
            for slot, combo in hotkey.dictation_shortcuts(self.conf).items():
                hold_event = self._hold_events.get(slot)
                if hold_event is None or hotkey.shortcut_mode(
                        self.conf, slot) == "toggle":
                    continue
                if hold_event.elapsed() >= ECHO_MS and slot != self.held_dictation:
                    continue
                spec = hotkey.shortcut_spec(slot)
                installed = hotkey.shortcut_status(spec.desktop_id)
                if installed and (hotkey.shortcut_identity(installed)
                                  == hotkey.shortcut_identity(combo)):
                    return
        handler()

    @property
    def held_dictation(self):
        if self.state == RECORDING:
            for name, (run, mode) in self._held_runs.items():
                if run == self._run_id and mode is not None:
                    return name
        return None

    def _interrupt_dictation(self, name):
        self._pending_holds.pop(name, None)
        if name == self.held_dictation:
            self._cancel()
        self._held_runs.pop(name, None)

    def _remember_hold(self, name):
        if self._registry_shortcuts:
            timer = self._hold_events[name] = QElapsedTimer()
            timer.start()

    def _release_dictation(self, name, duration):
        self._pending_holds.pop(name, None)
        run, mode = self._held_runs.pop(name, (None, None))
        self._remember_hold(name)
        if run == self._run_id and (mode != "hybrid" or duration >= 1):
            self.stop()

    def _press_dictation(self, name, mode):
        if self.state == RECORDING:
            combo = hotkey.dictation_shortcuts(self.conf).get(name)
            if hotkey.is_fn_shortcut(combo):
                self._held_runs[name] = self._run_id, None
            else:
                self.stop()
        else:
            self.start()
            if self.state == RECORDING:
                self._held_runs[name] = self._run_id, mode

    def _on_evdev(self, name):
        if name in self._held_runs or name in self._pending_holds:
            return
        mode = hotkey.shortcut_mode(self.conf, name)
        if mode != "toggle":
            self._remember_hold(name)
        if mode == "hold":
            pending = self._pending_holds[name] = (self._run_id, self.recording)

            def held():
                if self._pending_holds.get(name) is not pending:
                    return
                del self._pending_holds[name]
                if pending == (self._run_id, self.recording):
                    self._press_dictation(name, mode)

            QTimer.singleShot(HOLD_DELAY_MS, Qt.TimerType.PreciseTimer, held)
            return
        if mode == "hybrid":
            self._press_dictation(name, mode)
            return
        if name in hotkey.DICTATION_SLOTS:
            name = "toggle"
        timer = self.last_evdev.get(name)
        if timer is None:
            timer = self.last_evdev[name] = QElapsedTimer()
        timer.restart()
        handlers = {"meeting": self._toggle_meeting, "ask": self._toggle_ask,
                    "cancel": self._cancel, "pause": self._toggle_pause,
                    "assist": self._toggle_assist}
        handlers.get(name, self._toggle)()

    def _retire_listener(self):
        self.conf["evdev_hotkey"] = False
        try:
            self.conf.save()
        except OSError as exc:
            self.conf["evdev_hotkey"] = True
            self.tray.showMessage("Dikte", str(exc),
                                  QSystemTrayIcon.MessageIcon.Warning, 8000)
            return
        self._apply_listener()
        if self.evdev.running:
            return
        self.tray.showMessage(
            "Dikte",
            t("The {desktop} shortcut is live now, so the built-in listener has "
              "been turned off. It was doubling every key press.",
              desktop=hotkey.desktop_name()),
            QSystemTrayIcon.MessageIcon.Information, 8000,
        )

    # ---- requests off the socket ------------------------------------------
    #
    # Every request is answered, and a request can ask to be answered late: not
    # when the recording starts but when the transcript is there. That is what
    # makes a terminal, or something driving one, able to use this at all rather
    # than only able to press its buttons.

    def handle(self, request, reply):
        cmd = str(request.get("cmd") or "home").strip()
        if cmd in ("toggle", "start", "stop", "record"):
            self._dictation_request(cmd, request, reply)
        elif cmd == "ask":
            self._ask_request(request, reply)
        elif cmd in ("meeting", "meeting-start", "meeting-stop"):
            self._meeting_request(cmd, request, reply)
        elif cmd == "status":
            reply(self.status())
        else:
            handler = {
                "cancel": self.cancel,
                "start-over": self.start_over,
                "pause": self.toggle_pause,
                "ask-cancel": self.cancel_ask,
                "ask-reset": self.reset_conversation,
                "assist": self.toggle_assist,
                "meeting-cancel": self.cancel_meeting,
                "settings": self.open_settings,
                "home": self.open_home,
                "reload": self.reload_settings,
                "restart": self.restart,
                "quit": self.app.quit,
            }.get(cmd)
            if handler is None:
                reply({"ok": False, "error": f"unknown command: {cmd}"})
                return
            if cmd in ("restart", "quit"):
                # Answer while there is still something to answer with.
                reply({"ok": True})
                QTimer.singleShot(120, handler)
                return
            handler()
            reply({"ok": True})

    def _dictation_request(self, cmd, request, reply):
        before = self.state
        if cmd == "toggle":
            self.toggle()
        elif cmd == "stop":
            self.stop()
        else:
            self.start()
            seconds = float(request.get("seconds") or 0)
            if seconds > 0 and self.state == RECORDING:
                run = self._run_id
                QTimer.singleShot(int(seconds * 1000),
                                  lambda: self._auto_stop(run, seconds))
        # Armed only when the request actually moved this run along: a request
        # that no-opped (the microphone held by the other one, or nothing to
        # stop) must not leave a preference behind for some later, unrelated
        # run to pick up. A stop that lands keeps changing the run it ends,
        # so the stop half of a `start --paste` still does not undo the start.
        if "paste" in request and self.state != before:
            self.paste_override[DICTATION] = request["paste"]
        self._answer(DICTATION, before, self.state, request, reply)

    def _ask_request(self, request, reply):
        before = self.ask_state
        self.toggle_ask()
        # A stop held for the selection's preview, whether this request held
        # it or found it held, is a stop that landed: the run it ends is on
        # its way, and a waiter is told how it went.
        moved = self.ask_state != before or (
            before == RECORDING == self.ask_state
            and getattr(self, "_stop_held_since", None) is not None)
        if "paste" in request and moved:
            self.paste_override[ASK] = request["paste"]
        self._answer(ASK, before, self.ask_state, request, reply, moved)

    def _meeting_request(self, cmd, request, reply):
        before = self.meeting_state
        if cmd == "meeting":
            self.toggle_meeting()
        elif cmd == "meeting-start":
            self.start_meeting()
        else:
            self.stop_meeting()
        # One that waits for the speakers to come back is on its way.
        moved = self.meeting_state != before or self._meeting_pending
        self._answer(MEETING, before, self.meeting_state, request, reply, moved)

    def _answer(self, kind, before, after, request, reply, moved=None):
        """Reply now, or once the run this request set going is over."""
        if moved is None:
            moved = after != before
        if not request.get("wait"):
            reply({"ok": True, "state": after})
        elif not moved:
            # Nothing moved: the microphone is held by the other one, or this
            # one is still working, or there was nothing to stop. Say so rather
            # than wait for a run that was never started.
            reply({"ok": False, "state": after,
                   "error": f"nothing was started; {kind} is {after}"})
        else:
            self._waiters.setdefault(kind, []).append(reply)

    def _settle(self, kind, payload):
        """Tell whoever was waiting on this run how it ended."""
        self._home_settled(kind, payload)
        for reply in self._waiters.pop(kind, []):
            reply(payload)

    def _home_settled(self, kind, payload):
        if not hasattr(self, "home_messages"):
            self.home_messages = {}
        self.home_messages.pop(kind + "_stage", None)
        if payload.get("cancelled"):
            message = t("Stopped.")
        elif payload.get("error"):
            message = t("Failed: {error}", error=payload["error"])
        elif payload.get("warning"):
            message = t("Completed with a warning: {error}", error=payload["warning"])
        else:
            message = t("Transcript ready") if kind == DICTATION else ""
        self.home_messages[kind] = message
        window = getattr(self, "home_window", None)
        if window is not None:
            window.refresh_results()
            window.refresh()

    def _auto_stop(self, run, seconds):
        """The end of a `record --seconds`, if that recording is still the one.

        Armed at the key press, but the clock starts at the first block of
        sound (see _on_level), so a recording that started late is given the
        rest of its seconds, and one shorter than the microphone takes to open
        waits for it. A microphone that never opens is given up on
        MIC_OPEN_GRACE seconds later. A paused recording stops on time, as it
        always has: a script waiting on the reply is not held by the pause.
        """
        if self._run_id != run or self.state != RECORDING:
            return
        if self.paused:
            self.stop()
            return
        if not self._heard:
            # Before the first block self.elapsed still counts from the key press.
            if self.elapsed.elapsed() / 1000.0 < seconds + MIC_OPEN_GRACE:
                QTimer.singleShot(100, lambda: self._auto_stop(run, seconds))
                return
            self.stop()
            return
        left = seconds - self._recorded_seconds()
        if left > 0.05:
            QTimer.singleShot(int(left * 1000),
                              lambda: self._auto_stop(run, seconds))
            return
        self.stop()

    def status(self):
        return {
            "ok": True,
            "running": True,
            "dictation": self.state,
            "paused": self.paused,
            "ask": self.ask_state,
            "meeting": self.meeting_state,
            "meeting_base": self.meetings.running_base,
            "meeting_message": self.meeting_message,
            "agent": assistant.display_name(self.conf),
            "provider": assistant.provider(self.conf),
            "listener": self.evdev.running,
            # Whether each model on this machine is loaded, and what it ended up
            # running on. Only this process knows: the servers are its children,
            # and the command line has no way to ask them anything.
            "local": self._local_state(),
            # Asked here rather than by the command line, because on macOS
            # there is no registry to read: a combination is held by this
            # process and by nothing else, so this is the only process that
            # can say whether it is.
            "shortcuts": {
                name: (hotkey.listener_shortcut(name)
                       if hotkey.shortcut_mode(self.conf, name) != "toggle"
                       else hotkey.shortcut_status(hotkey.shortcut_spec(name).desktop_id))
                for name in hotkey.configured_shortcuts(self.conf)
            },
        }

    def _local_state(self):
        """ggml.state(), with a mark for the servers this setup actually uses.

        A server that is neither wanted nor loaded is not worth a line anywhere;
        one that is wanted and not loaded is exactly the line worth reading.
        """
        local = ggml.state()
        local["whisper"]["used"] = self.conf["transcribe_provider"] == "local"
        local["llama"]["used"] = self.conf.uses_local_llm()
        return local

    def reload_settings(self):
        """Read the config file back after something outside changed it."""
        self.conf.load()
        if self.settings_window is not None:
            self.settings_window.refresh_configuration()
        self._apply_settings()

    def _toggle(self):
        # Two /dev/input nodes can carry the same keyboard, and a menu click can
        # land on top of a key press; swallow the immediate repeat.
        if self._repeated("toggle"):
            return
        if self.state == RECORDING:
            self.stop()
        else:
            # BUSY does not block: the microphone is free while the last
            # dictation is being cleaned up, and the next one starts now and
            # waits its turn in the pipeline.
            self.start()

    def _toggle_ask(self):
        if self._repeated("ask"):
            return
        if self.ask_state == RECORDING:
            self.stop_ask()
        elif self.ask_state == IDLE:
            self.start_ask()

    def _toggle_assist(self):
        """The selection shortcut: start a question, or stop the one recording.

        Does nothing at all while the feature is off, whatever the desktop
        still has bound to the key.
        """
        if not self.conf["selection_assist"] or self._repeated("assist"):
            return
        if self.ask_state == RECORDING:
            self.stop_ask()
        elif self.ask_state == IDLE:
            self.start_assist()

    def _repeated(self, name):
        # Per action, the way last_evdev already is: the window is meant to
        # swallow a duplicate delivery of the same press, not a pause landing
        # right after the toggle that started the recording.
        timer = self.last_toggle.get(name)
        if timer is None:
            timer = self.last_toggle[name] = QElapsedTimer()
        if timer.isValid() and timer.elapsed() < 400:
            return True
        timer.restart()
        return False

    def _the_front(self):
        """The application a recording is about to start from, or None.

        Asked before the indicator goes up rather than alongside the
        microphone: putting a window on screen can take the front as well, and
        once it has, the only answer left to the question is Dikte.
        """
        return mac_window.frontmost_pid() if sys.platform == "darwin" else None

    def _the_profile(self, front):
        """The writing profile for a dictation about to start, as a lookup
        whose result() is the snapshot.

        Started at the same moment as _the_front. The looking itself runs on
        a thread of its own, since on Linux it is up to three subprocesses and
        the microphone must not wait for them: the first words would be lost.
        Letting it finish after the indicator is up is safe, because the
        indicator never takes the focus (it is a tool window that accepts
        none), and on macOS the answer is read from the process id taken
        before it appeared. Only looked for at all when the answer could
        change the profile.
        """
        return _ProfileLookup(self.conf, front)

    def start(self, *, again=None):
        """Record a dictation for the window in front, or with `again`, for
        the (front, profile) of the recording a start over replaced."""
        # Only a held microphone blocks: a previous dictation still being
        # transcribed or cleaned up is the pipeline's business, not the
        # recorder's.
        if self.state == RECORDING or self.recording:
            return
        if isinstance(getattr(self, "home_messages", None), dict):
            self.home_messages[DICTATION] = ""
            self.home_messages.pop("dictation_stage", None)
        if again is None:
            self.front_before = self._the_front()
            self.profile_before = self._the_profile(self.front_before)
        else:
            self.front_before, self.profile_before = again
        self._offer_lengths()
        self.overlay.show_recording()
        self._begin_recording(DICTATION)
        # A recorder that could not start has already said so, synchronously,
        # and the error handler put everything back; setting RECORDING on top
        # of that would strand the state machine with no signal ever coming.
        # The same guard start_meeting has always had.
        if not self.recorder.active:
            return
        self._set_state(RECORDING)

    def _offer_lengths(self):
        """Tell the indicator which lengths, and which formality beside them,
        to offer for this dictation.

        Nothing while the setting is off, where a click would take the focus,
        or when no model is going to rewrite the text. While the profile is
        still being looked up none is marked unless one was picked, and _tick
        asks again. Never at the cost of the
        recording: what goes wrong here only leaves the lengths out.
        """
        offer, tidied, formality = None, True, ""
        self._lengths_pending = False
        try:
            if self.conf["overlay_lengths"] and can_offer_lengths():
                choice = self.profile_before.peek()
                tidying = bool(self.conf["cleanup_enabled"])
                tidied = tidying and not self.conf["cleanup_prompt"].strip()
                if choice is None:
                    if tidying:
                        offer = self.profile_before.length
                        formality = self.profile_before.formality or ""
                    self._lengths_pending = True
                elif tidying or choice.translate_to:
                    offer = profiles.length_of(choice, tidying)
                    formality = profiles.formality_of(choice, tidying)
            self.overlay.offer_lengths(offer, tidied, formality)
        except Exception as exc:
            print(f"dikte: could not offer the text lengths: {exc}", file=sys.stderr)
            self.overlay.length = None   # nor the ones of the recording before

    def _expect_cleanup(self):
        """Tell an indicator that is about to draw in which line comes after
        the transcription. It only decides a width, so nothing that goes wrong
        here may reach the recording being stopped."""
        try:
            choice = self.profile_before.peek() if self.conf["overlay_lengths"] else None
            if choice is not None and profiles.picks(choice):
                self.overlay.expect(Pipeline._cleanup_stage(choice))
        except Exception as exc:
            print(f"dikte: could not size the indicator ahead: {exc}", file=sys.stderr)

    def _on_length_picked(self, length):
        """A click on the indicator. The lookup is None once the recording has
        been handed on, and a click that late changes nothing."""
        if self.profile_before is not None:
            self._last_picked = self.profile_before
            self.profile_before.pick(length=length)
            self._keep_picks(self.profile_before)

    def _on_formality_picked(self, formality):
        if self.profile_before is not None:
            self._last_picked = self.profile_before
            self.profile_before.pick(formality=formality)
            self._keep_picks(self.profile_before)

    def _keep_picks(self, lookup):
        """Write what was picked since the last time into the profile the
        dictation is under, which is what brings it back for the next one.
        Nothing yet while that profile is still being looked up; _tick and
        _keep_later() ask again.

        Not where the profile's style is not applied, with the style switched
        off or cleanup off: it would change a preference that is not in use,
        and the pick stays with its own dictation. Nothing that goes wrong
        here may reach the recording."""
        try:
            choice = lookup.peek()
            if choice is None:
                return
            style = lookup.take_unkept()
            if (not style or not self.conf["cleanup_enabled"]
                    or not self.conf["profile_style"]
                    or not profiles.keep(self.conf, choice.id, style)):
                return
            try:
                self.conf.save()
            finally:
                if self.settings_window is not None:
                    self.settings_window.adopt_picks(choice.id, style)
        except Exception as exc:
            print(f"dikte: could not keep what was picked: {exc}", file=sys.stderr)

    def _keep_later(self, lookup, tries=20):
        """The same for a recording that was over before its profile was known:
        the lookup gives up well before these tries do. Not once a later
        dictation has had a pick of its own, which is the one to remember."""
        if self._last_picked is not lookup:
            return
        if lookup.peek() is None and tries:
            QTimer.singleShot(250, lambda: self._keep_later(lookup, tries - 1))
        else:
            self._keep_picks(lookup)

    def start_ask(self):
        if self.ask_state != IDLE or self.recording:
            return
        if isinstance(getattr(self, "home_messages", None), dict):
            self.home_messages[ASK] = ""
            self.home_messages.pop("ask_stage", None)
            self.home_messages.pop("ask_question", None)
        self.front_before = self._the_front()
        self.ask_overlay.show_recording(asking=True)
        self._begin_recording(ASK)
        if not self.recorder.active:
            return
        self._set_ask_state(RECORDING)

    def start_assist(self):
        """Read the selection, then record what to do with it."""
        if (not self.conf["selection_assist"] or self.ask_state != IDLE
                or self.recording):
            return
        if isinstance(getattr(self, "home_messages", None), dict):
            self.home_messages[ASK] = ""
            self.home_messages.pop("ask_stage", None)
            self.home_messages.pop("ask_question", None)
        self.front_before = self._the_front()
        # Before the indicator goes up, while the window holding the selection
        # still has the keyboard: on macOS and Windows the copy is a key press.
        # A provider that is never sent selected text gets none read at all.
        self.assist_grab = (selection.Grab(focus=self.front_before)
                            if assistant.can_run_tool_free(self.conf)
                            else selection.NoGrab())
        self.ask_overlay.show_recording(asking=True)
        self._begin_recording(ASK)
        if not self.recorder.active:
            self._drop_grab()
            return
        self._set_ask_state(RECORDING)
        self._watch_grab(self.assist_grab)

    def _watch_grab(self, grab):
        """Say under the ribbon what was read, as soon as it has been.

        The read is over in half a second, long before the instruction is,
        so a selection that was not meant (an old PRIMARY, the current line
        an editor copies when nothing is selected) can still be cancelled
        before anything is sent.
        """
        timer = getattr(self, "_grab_timer", None)
        if timer is not None:
            timer.stop()
        timer = self._grab_timer = QTimer()
        timer.setInterval(50)
        self._stop_held_since = None
        noted = []

        def look():
            if self.assist_grab is not grab or self.ask_state != RECORDING:
                timer.stop()
                return
            if not noted:
                read = grab.peek()
                if read is not None:
                    noted.append(read)
                    self.ask_overlay.set_note(_grab_note(grab, read))
                    # Never counted as shown, nor a stop let through, in the
                    # tick that put the note up: it has not been painted yet.
                    return
            elif (noted[0].text and grab.reads and not grab.shown.is_set()
                    and self._note_on_screen()):
                grab.shown_at = time.monotonic()
                grab.shown.set()
                return
            if getattr(self, "_stop_held_since", None) is not None:
                self._release_held_stop(grab)

        timer.timeout.connect(look)
        timer.start()
        look()

    def _note_on_screen(self):
        """Whether the indicator is up and drawing a recording, which is the
        only state its note is painted in. An error shown in its place, say,
        would leave the note set but unseen."""
        indicator = self.ask_overlay
        return bool(getattr(indicator, "showing", False)) and indicator.state in LIVE

    def _preview_pending(self):
        """Whether the selection has yet to be on screen long enough to send.

        Only a selection that has been shown is sent (see Grab.result): one
        still being read, or up for less than ASSIST_PREVIEW_SECONDS, keeps a
        stop waiting.
        """
        grab = getattr(self, "assist_grab", None)
        if grab is None or not getattr(grab, "reads", False):
            return False
        read = grab.peek()
        if read is None:
            return True
        if not read.text:
            return False
        return (grab.shown_at is None
                or time.monotonic() - grab.shown_at < ASSIST_PREVIEW_SECONDS)

    def _hold_stop(self):
        """A stop that waits for the preview: it sounds and the ribbon holds
        at once, and what is said meanwhile is not recorded. A cancel still
        throws the whole run away."""
        self._stop_held_since = time.monotonic()
        self._unmute()
        self._cue("stop")
        self._set_paused(True)

    def _release_held_stop(self, grab):
        """Let a held stop through once the preview has been up long enough.

        A read still unfinished, or not yet on screen, after
        ASSIST_HOLD_SECONDS is given up on, so nothing it reads is sent. A
        preview that made it on screen before then always gets its full
        ASSIST_PREVIEW_SECONDS.
        """
        read = grab.peek()
        held_out = time.monotonic() - self._stop_held_since >= ASSIST_HOLD_SECONDS
        if read is None or grab.shown_at is None:
            # Not read, or read but never on screen: waited for until the cap,
            # then given up on, and Grab.result sends none of it.
            if not held_out and (read is None or read.text):
                return
            grab.cancel()
        elif self._preview_pending():
            return
        self._stop_ask_now(cue=False)

    def _drop_grab(self):
        """A question that will not run: stop its copy if it has not happened."""
        grab, self.assist_grab = getattr(self, "assist_grab", None), None
        if grab is not None:
            grab.cancel()

    def _begin_recording(self, owner):
        """One microphone, so one of the two holds it at a time."""
        self.recorder_owner = owner
        self._stop_held_since = None
        self._run_id += 1
        self._heard = False
        self._clear_pause()
        self.elapsed.restart()
        self.ticker.start()
        self.recorder.start(self.conf["mic_target"], self.conf["max_seconds"])
        # With a start cue to be heard first, the mute waits for it; see
        # _on_level.
        if self.recorder.active and not self.cues.enabled:
            self._mute_for(self._run_id)
        self._give_the_front_back(self.front_before)

    def _mute_for(self, run):
        """Mute the speakers for this recording, if asked to and it still runs.

        Held through a pause, which is still a recording. Never while a meeting
        is being recorded: it records what the speakers play on purpose, and
        the person in the call would stop hearing the other side, nor while
        one waits for the speakers to come back. Not once the recording is
        stopping either, a stop held for the selection's preview included: a
        start cue's timer can still be pending then. And not under a start cue
        still sounding, whose timer comes back here.
        """
        if (run != self._run_id or not self.recorder.active
                or self._stop_held_since is not None or self._muted
                or self._meeting_pending or run == self._start_cue_run
                or not self.conf["mute_output_while_recording"]
                or self.meeting_state == M_RECORDING):
            return
        self._muted = True
        self.output_mute.mute()

    def _unmute(self, then=None):
        """Give back the speakers this recording muted. A cue asked for before
        that has landed waits for it, or it would play into silence.

        With `then`, it is called with whether the speakers came back, even
        when nothing was muted: after an unmute still on its way, if any.
        """
        if not self._muted and then is None:
            return
        self._muted = False
        self._unmuting += 1
        self.output_mute.restore(then=lambda ok: self._unmuted(ok, then))

    def _unmuted(self, ok, then=None):
        self._unmuting -= 1
        if not self._unmuting:
            held, self._held_cues = self._held_cues, []
            for name, run in held:
                # An earlier run's cues would play into the recording now on,
                # and the start of a recording that is over has nothing to say.
                stale = run != self._run_id
                if not (stale and self.recording) and not (
                        name == "start" and (stale or not self.recording)):
                    self._play(name, run)
        if then is not None:
            then(ok)
        elif not ok:
            self._say_still_muted()

    def _say_still_muted(self):
        self.tray.showMessage(
            "Dikte",
            t("The speakers could not be unmuted. Turn the sound back on "
              "in the system's sound settings."),
            QSystemTrayIcon.MessageIcon.Warning, 8000)

    def _cue(self, name):
        """Play a cue now, or once the speakers are back if they are on their
        way, in the order they were asked for."""
        if self._unmuting:
            self._held_cues.append((name, self._run_id))
        else:
            self._play(name, self._run_id)

    def _play(self, name, run):
        self.cues.play(name)
        # With a start cue to be heard first, the mute waits for it: the system
        # plays it after play() has returned, and a mute meanwhile cuts it off.
        if name == "start" and self.cues.enabled:
            self._start_cue_run = run
            QTimer.singleShot(START_CUE_MS, lambda: self._start_cue_over(run))

    def _start_cue_over(self, run):
        if self._start_cue_run == run:
            self._start_cue_run = None
        self._mute_for(run)

    def _give_the_front_back(self, was_in_front):
        """Hand the front back to whoever had it when the recording started.

        On macOS a recording goes through ffmpeg's avfoundation input, and
        opening a capture session there brings the process that did it to the
        front. ffmpeg is a child of Dikte with no bundle of its own, so the
        system credits the move to Dikte: the window the user was typing in
        loses the front, its caret stops, its title bar greys out, and the
        Cmd+V at the end of the dictation has nowhere to land. Measured with a
        TextEdit document in front:

            press the shortcut          front = TextEdit
            recorder.start returns      front = TextEdit
            89 ms later                 front = Dikte

        Nothing about the capture session can be asked not to do this. It is
        not a window of ours and no flag reaches it. Starting ffmpeg in its own
        session, and clearing __CFBundleIdentifier from its environment, were
        both tried and both measured to make no difference. So it is undone
        instead. The move lands a moment after the process starts rather than
        during the call, hence the short watch rather than one attempt: it
        gives up as soon as it has put the front back, and in any case after a
        second and a half, which is longer than the microphone has ever taken
        to open.

        Silent off macOS, and silent when the recording started from Dikte
        itself: there is nothing to give back.
        """
        # One watch at a time. A second recording started before the first
        # watch had finished would otherwise leave two of them running, and the
        # older one would put the front back where the older recording
        # started, which by then is the wrong window.
        if self._front_watch is not None:
            self._front_watch.stop()
            self._front_watch = None
        if not was_in_front or was_in_front == os.getpid():
            return
        deadline = time.monotonic() + 1.5
        watch = QTimer(self.app)
        # Ten milliseconds because the front is already gone by the time this
        # notices, and every tick it waits is a tick of the user's window drawn
        # inactive: at forty the title bar visibly blinks, at ten it does not.
        # Two messages to AppKit per tick, for at most a second and a half.
        watch.setInterval(10)
        # activateWithOptions: answers whether macOS accepted the request, not
        # whether the other application is already back in front.  Keep the
        # watch alive until that asynchronous handoff is observable; on Intel
        # Macs it can take hundreds of milliseconds after the call returned.
        restore_requested = False

        def look():
            nonlocal restore_requested
            if time.monotonic() > deadline:
                self._stop_watching_the_front()
                return
            if mac_window.is_frontmost():
                if not restore_requested:
                    restore_requested = mac_window.activate(was_in_front)
            elif restore_requested:
                # The request has landed.  Stop only now, rather than as soon
                # as AppKit accepted it, so a delayed or failed handoff stays
                # under observation until the deadline guard above.
                self._stop_watching_the_front()

        watch.timeout.connect(look)
        self._front_watch = watch
        watch.start()

    def _stop_watching_the_front(self):
        if self._front_watch is not None:
            self._front_watch.stop()
            self._front_watch = None

    def stop(self):
        if self.state != RECORDING:
            return
        self._unmute()
        self._cue("stop")
        self.ticker.stop()
        self._clear_pause()
        self._set_state(BUSY)
        self._expect_cleanup()
        self.overlay.show_busy(t("Waiting for the one before it…")
                               if self._transcripts_pending
                               else t("Transcribing…"))
        self.recorder.stop()

    def stop_ask(self):
        if self.ask_state != RECORDING:
            return
        if getattr(self, "_stop_held_since", None) is not None:
            return   # already stopping; see _release_held_stop
        if self._preview_pending():
            self._hold_stop()
            return
        self._stop_ask_now()

    def _stop_ask_now(self, cue=True):
        self._stop_held_since = None
        self._unmute()
        if cue:
            self._cue("stop")
        self.ticker.stop()
        self._clear_pause()
        self._set_ask_state(BUSY)
        self.ask_overlay.show_busy(t("Transcribing…"))
        self.recorder.stop()

    def _toggle_pause(self):
        """Hold the recording where it is, or take it up again.

        A pause is not a stop: the microphone stays ours and what has been said
        so far stays in the buffer. What is said while it is held is dropped, so
        the phone call in the middle of a dictation never reaches the model and
        the sentence around it is still one sentence.
        """
        if not self.recording or self._repeated("pause"):
            return
        # A stop held for the selection's preview stays paused until it ends.
        if getattr(self, "_stop_held_since", None) is not None:
            return
        self._set_paused(not self.paused)

    def _set_paused(self, paused):
        if paused == self.paused:
            return
        self.paused = paused
        if self.paused:
            self._paused_at = self.elapsed.elapsed()
        else:
            self._paused_ms += self.elapsed.elapsed() - self._paused_at
        self.recorder.pause(self.paused)
        self._recording_overlay().set_paused(self.paused)
        self._refresh_tray()

    def _clear_pause(self):
        """Every recording starts and ends taking sound in."""
        self.paused = False
        self._paused_ms = 0
        self._paused_at = 0

    def _recorded_seconds(self):
        """Wall clock less whatever was held: the length of what will be
        transcribed, which is what the limit has to be measured against too."""
        # A held recording is as long now as it was when it was held.
        now = self._paused_at if self.paused else self.elapsed.elapsed()
        return max(0.0, (now - self._paused_ms) / 1000.0)

    def _cancel(self, cue=True):
        """Throw away whichever recording is running."""
        self._pending_holds = {}
        if not self.recording:
            return
        asking = self.ask_state == RECORDING
        self._stop_held_since = None
        self.ticker.stop()
        self._clear_pause()
        self.recorder.cancel()
        self._unmute()
        if cue:
            self._cue("failed")
        # The preference dies with the run it was given for.
        self.paste_override.pop(ASK if asking else DICTATION, None)
        if asking:
            self._drop_grab()
        self.recorder_owner = None
        # What goes over the socket is read by a program as often as by a
        # person, so it stays in one language; only what a run itself said
        # travels through translated.
        dropped = {"ok": False, "cancelled": True, "error": "cancelled"}
        if asking:
            self.ask_overlay.dismiss()
            self._set_ask_state(IDLE)
            self._settle(ASK, dropped)
        else:
            self.overlay.dismiss()
            # An earlier dictation may still be in the pipeline; only the
            # recording was thrown away.
            self._set_state(BUSY if self._transcripts_pending else IDLE)
            self._settle(DICTATION, dropped)

    def _start_over(self):
        """Throw the dictation being recorded away, as a cancel does, and
        record a new one at once for the same window, profile and paste.

        The cancel is silent: its two beeps followed by the start beep, which
        waits for the microphone to open, would read as a failure and then
        a start, or with a quick microphone run into one pattern. The start
        beep alone says what it always says: speak now.
        """
        if self.state != RECORDING:
            return
        front, profile = self.front_before, self.profile_before
        paste = self.paste_override.get(DICTATION)
        self._cancel(cue=False)
        if self.recording:
            return
        # On the next turn of the event loop rather than here: level blocks the
        # old recording queued before it was cancelled are delivered first,
        # while nothing is recording, instead of reading as the new run's first
        # sound and playing its cue before the microphone is open.
        QTimer.singleShot(0, lambda: self._record_again(front, profile, paste))

    def _record_again(self, front, profile, paste):
        """The second half of _start_over, unless something started meanwhile."""
        if self.recording or self.state != IDLE:
            return
        if paste is not None:
            self.paste_override[DICTATION] = paste
        self.start(again=(front, profile))
        if self.state != RECORDING:
            self.paste_override.pop(DICTATION, None)

    def cancel_ask(self):
        """Call off the agent, whether it is still recording or already working."""
        if self.ask_state == RECORDING:
            self._cancel()
        elif self.ask_state == BUSY:
            self.ask_overlay.show_busy(t("Stopping…"))
            self.ask_pipeline.cancel()

    def reset_conversation(self):
        """Drop the thread Claude has been following, so the next command starts
        a conversation of its own."""
        assistant.clear_session()
        self.ask_overlay.show_done(
            t("{name} starts fresh next time.",
              name=assistant.display_name(self.conf)), 2500
        )

    def _recording_overlay(self):
        return self.ask_overlay if self.recorder_owner == ASK else self.overlay

    def _on_level(self, level):
        if (not self._heard and self.recording and not self.paused
                and getattr(self, "_stop_held_since", None) is None):
            # The first block of sound, which is when the microphone starts
            # hearing: ffmpeg takes about a second to open a Windows device. The
            # cue says to speak, so it waits for this rather than the key press,
            # and the clock starts here so it counts what is being recorded.
            # Nothing was taken in before this, so no pause before it counts.
            # A block that was already on its way when the recording was
            # paused or its stop held does not count: the clock would restart
            # under a pause, and the cue would follow the stop cue.
            # On a system whose cue comes out of the speakers, the microphone
            # now hears it; that is the price of a cue that means "speak now".
            self._heard = True
            self.elapsed.restart()
            self._paused_ms = 0
            # A microphone slow to open is heard after _tick has muted the
            # speakers, which come back for the cue.
            if self.cues.enabled:
                self._unmute()
            self._cue("start")
        self._recording_overlay().push_level(level)

    def _tick(self):
        seconds = self._recorded_seconds()
        self._recording_overlay().set_seconds(seconds)
        # Not while a start cue may still be waiting for the speakers.
        if seconds >= MUTE_ANYWAY_SECONDS and not self._unmuting:
            self._mute_for(self._run_id)
        if self._lengths_pending and self.state == RECORDING:
            self._offer_lengths()
        if self.state == RECORDING and getattr(self.profile_before, "unkept", None):
            self._keep_picks(self.profile_before)
        if seconds >= self.conf["max_seconds"]:
            (self.stop_ask if self.recorder_owner == ASK else self.stop)()

    # ---- meetings ---------------------------------------------------------

    def _toggle_meeting(self):
        if self._meeting_pending:
            self.cancel_meeting()
        elif self.meeting_state == M_IDLE:
            self.start_meeting()
        elif self.meeting_state == M_RECORDING:
            self.stop_meeting()

    def start_meeting(self):
        if self.meeting_state != M_IDLE:
            return
        # A meeting transcript is built out of segment times. Said now rather
        # than after an hour of recording that nothing can write up.
        target = self.conf.transcribe_target()
        if not api.gives_times(target.provider, target.preset):
            self._on_meeting_error(str(api.no_times(target.service)))
            return
        # A dictation already running gives the speakers back, and the capture
        # waits until they are: the meeting is about to record them. See
        # _mute_for. So does one after an unmute that failed, tried again here.
        if self._muted or self._unmuting or self.output_mute.holding():
            if not self._meeting_pending:
                self._meeting_pending = True
                self._unmute(then=self._start_meeting_unmuted)
            return
        self._start_meeting_now()

    def _start_meeting_unmuted(self, ok):
        if self._meeting_pending and self._unmuting:
            return      # called off and asked for again: the last unmute decides
        pending, self._meeting_pending = self._meeting_pending, False
        if not pending or self.meeting_state != M_IDLE:
            # Called off meanwhile: a dictation still on is muted again.
            if not ok:
                self._say_still_muted()
            self._mute_for(self._run_id)
            return
        if not ok:
            self._on_meeting_error(t(
                "The speakers could not be unmuted, so the meeting was not "
                "recorded."))
            return
        self._start_meeting_now()

    def _start_meeting_now(self):
        base = meeting.new_base()
        _, wav_path = cfg.meeting_paths(base)
        # A meeting opens the same capture as a dictation does, and takes the
        # front the same way: whoever is being recorded is in a call, and
        # having their window go inactive mid-sentence is worse here than
        # anywhere else. Kept as a local rather than on self: a dictation may
        # already be waiting on its own note for where to paste.
        was_in_front = self._the_front()
        self.meeting_recorder.start(
            str(wav_path),
            self.conf["meeting_mic_target"] or self.conf["mic_target"],
            self.conf["meeting_system_target"],
            self.conf["meeting_max_seconds"],
        )
        if not self.meeting_recorder.active:
            return  # start() has already said what went wrong
        self._give_the_front_back(was_in_front)
        self.meeting_base = base
        self.meeting_elapsed.restart()
        self.meeting_ticker.start()
        self.overlay.show_meeting()
        QTimer.singleShot(PEEK_MS, self._conceal_meeting_overlay)
        self._set_meeting_state(M_RECORDING)

    def stop_meeting(self):
        if self._meeting_pending:
            self.cancel_meeting()   # nothing recorded yet to write up
            return
        if self.meeting_state != M_RECORDING:
            return
        self.meeting_ticker.stop()
        self._set_meeting_state(M_WORKING)
        self.overlay.show_busy(t("Ending the meeting…"))
        self.meeting_recorder.stop()

    def cancel_meeting(self):
        if self._meeting_pending:
            # Not started yet: _start_meeting_unmuted finds it called off.
            self._meeting_pending = False
            self._settle(MEETING, {"ok": False, "cancelled": True, "error": "cancelled"})
            return
        if self.meeting_state != M_RECORDING:
            return
        self.meeting_ticker.stop()
        self.meeting_recorder.cancel()
        if self.overlay.state == "meeting":
            self.overlay.dismiss()
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, {"ok": False, "cancelled": True, "error": "cancelled"})
        self._mute_for(self._run_id)

    def _conceal_meeting_overlay(self):
        if self.overlay.state == "meeting":
            self.overlay.dismiss()

    def _on_meeting_levels(self, mine, theirs):
        self.overlay.push_levels(mine, theirs)

    def _meeting_tick(self):
        seconds = self.meeting_elapsed.elapsed() / 1000.0
        if self.overlay.state == "meeting":
            self.overlay.set_seconds(seconds)
        if self.state == IDLE:
            self.tray.setToolTip(
                t("Dikte: in a meeting ({time})", time=_clock(seconds))
            )
        if seconds >= self.conf["meeting_max_seconds"]:
            self.stop_meeting()

    def _on_meeting_recorded(self, path, duration):
        # The capture is over, its tail written: a dictation that outlived the
        # meeting is muted again.
        self._mute_for(self._run_id)
        entry = meeting.new_entry(self.meeting_base, duration)
        if self.meeting_recorder.gaps:
            entry["gaps"] = self.meeting_recorder.gaps
        try:
            cfg.save_meeting(entry)
        except OSError as exc:
            self._on_meeting_failed(entry["base"], str(exc))
            return
        # On the way out there is no time to write anything up; the recording is
        # on disk and listed, and the Minutes tab can pick it up next time.
        if self._quitting:
            return
        if not self.meetings.run(entry):
            self._set_meeting_state(M_IDLE)
            self._settle(MEETING, {
                "ok": False, "base": entry["base"],
                "error": "recording saved, but the previous meeting is still "
                         "being written up",
            })
            self.tray.showMessage(
                "Dikte",
                t("Recording saved. The previous meeting is still being written "
                  "up, so start this one from Settings → Minutes when it is done."),
                QSystemTrayIcon.MessageIcon.Information, 10000,
            )
            return
        self.overlay.show_done(t("Meeting recorded, writing it up…"), 4000)

    def _on_meeting_progress(self, base, message):
        if self.meeting_state != M_IDLE and base != self.meeting_base:
            return  # an older meeting's (see _minutes_over)
        self.meeting_message = message
        if self.state == IDLE and self.meeting_state == M_WORKING:
            self.tray.setToolTip(message)

    def _minutes_over(self, base, payload):
        """A run that wrote minutes has ended. It may be an older meeting's,
        written up from its own row while another one is recorded: that one
        keeps its state, whoever waits for it and what its page says."""
        if self.meeting_state != M_IDLE and base != self.meeting_base:
            window = getattr(self, "home_window", None)
            if window is not None:
                window.refresh_results()
                window.refresh()
            return
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, payload)

    def _on_meeting_finished(self, base, title):
        doc_path, _ = cfg.meeting_paths(base)
        self._minutes_over(base, {"ok": True, "base": base, "title": title,
                                  "path": str(doc_path)})
        self.overlay.show_done(t("Meeting written up: {title}", title=title), 5000)
        self.tray.showMessage(
            t("Dikte: the meeting is written up"), f"{title}\n{doc_path}",
            QSystemTrayIcon.MessageIcon.Information, 10000,
        )

    def _on_meeting_failed(self, base, error):
        self._minutes_over(base, {"ok": False, "base": base, "error": error})
        first_line = error.strip().splitlines()[0]
        self.overlay.show_error(t("Meeting failed: {error}", error=first_line))
        self.tray.showMessage(
            t("Dikte: the meeting could not be written up"),
            t("{error}\n\nThe recording has been kept. Meeting → Minutes can "
              "try again.", error=error),
            QSystemTrayIcon.MessageIcon.Warning, 12000,
        )

    def _on_meeting_error(self, message):
        """The recorder itself could not run."""
        self.meeting_ticker.stop()
        if self.overlay.state == "meeting":
            self.overlay.dismiss()
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, {"ok": False, "error": message})
        self._mute_for(self._run_id)
        # Not _on_error: that one ends a dictation, and the meeting shortcut
        # can be pressed in the middle of one, whose recorder keeps running.
        # No cue while the microphone is open for either recording, or it is
        # taken down with the words, and no overlay error over a dictation's
        # own indicator.
        if not self.recording:
            self._cue("failed")
        if self.state == IDLE:
            self._report(message, self.overlay)
        else:
            self.tray.showMessage("Dikte", message,
                                  QSystemTrayIcon.MessageIcon.Warning, 8000)

    def _offer_microphone(self, proposal):
        if self._mic_prompt is not None:
            self._mic_prompt.close()
            self._mic_prompt = None
        if proposal is None or self.meeting_state != M_RECORDING:
            return
        # Keep Stop and Cancel available while the other channel records.
        box = QMessageBox()
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setWindowTitle("Dikte")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(t("Microphone disconnected. Record with {name} instead? "
                      "Otherwise Dikte will wait for the original microphone.",
                      name=proposal.name))
        buttons = QMessageBox.StandardButton
        box.setStandardButtons(buttons.Yes | buttons.No)
        box.setDefaultButton(buttons.No)
        # The user may be typing: without the focus or a letter to press Yes
        # with, the text cannot answer this.
        box.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        for button in box.buttons():
            button.setShortcut(QKeySequence())
        box.finished.connect(lambda result: proposal.approved.set()
                             if result == buttons.Yes else None)
        self._mic_prompt = box
        box.show()

    def _on_meeting_warning(self, message):
        """It was recorded and it is being written up, but read this first."""
        self.tray.showMessage("Dikte", message,
                              QSystemTrayIcon.MessageIcon.Warning, 12000)

    def _on_meeting_died(self):
        if self.meeting_state != M_RECORDING:
            return
        # With nothing to keep, stopping gives the reason.
        if self.meeting_recorder.has_sound():
            self.tray.showMessage(
                "Dikte",
                t("The recording stopped on its own; the sound device may have gone "
                  "away. Keeping what was captured."),
                QSystemTrayIcon.MessageIcon.Warning, 10000,
            )
        self.stop_meeting()

    def _on_recorded(self, wav_path, duration, rms_values):
        owner, self.recorder_owner = self.recorder_owner, None
        wants_paste = self.paste_override.pop(owner, None)
        if owner != ASK:
            # What the indicator says the raw text did, should cleanup fail.
            self._last_paste = (self.conf["auto_paste"] if wants_paste is None
                                else bool(wants_paste))
        focus, self.front_before = self.front_before, None
        # Handed over unresolved: the pipeline asks for the result on its own
        # thread, so a slow lookup never stalls this one.
        profile = getattr(self, "profile_before", None)
        self.profile_before = None
        if owner == ASK:
            grab, self.assist_grab = getattr(self, "assist_grab", None), None
            extra = {"assist": grab} if grab is not None else {}
            self.ask_pipeline.run(wav_path, duration, rms_values, ask=True,
                                  paste=wants_paste, focus=focus, **extra)
        else:
            self._transcripts_pending += 1
            self._queued_retries.append(False)
            self.pipeline.run(wav_path, duration, rms_values,
                              paste=wants_paste, focus=focus, profile=profile)
            if getattr(profile, "unkept", None):
                self._keep_later(profile)

    def recover_dictations(self):
        """Finish what the last Dikte was closed in the middle of. The text goes
        to the clipboard and the history; its window is long gone."""
        rows = self.pipeline.recover()
        if self.conf.transcribe_ready():
            for row in rows:
                self.retry_dictation(row)

    def retry_dictation(self, row):
        """Send a failed dictation's kept recording through the chain again.

        Asked for from the history, so the result goes to the clipboard and
        nowhere else: the window in front is Dikte's own, and pasting into it
        is nobody's intention.
        """
        self._transcripts_pending += 1
        self._queued_retries.append(True)
        # Under the profile it was first spoken under, looked up by name: the
        # program it was spoken into is not in front now.
        try:
            profile = profiles.again(self.conf, row)
        except Exception:
            profile = None
        # A retry only copies, so its outcome must not say it pasted.
        self._last_paste = False
        queued = self.pipeline.run(row.get("audio") or "",
                                   float(row.get("duration") or 0),
                                   paste=False, retry=row, profile=profile)
        if queued is False:
            self._transcripts_pending -= 1
            self._queued_retries.pop()
            return
        if self.state != RECORDING:
            self._set_state(BUSY)

    def _on_ask_heard(self, question):
        """What the spoken command came out as, for the home window to show
        above the answer it is waiting for."""
        if isinstance(getattr(self, "home_messages", None), dict):
            self.home_messages["ask_question"] = question

    def _on_ask_stage(self, message):
        if isinstance(getattr(self, "home_messages", None), dict):
            self.home_messages["ask_stage"] = message
        self.ask_overlay.show_busy(message)

    def _on_stage(self, message):
        if isinstance(getattr(self, "home_messages", None), dict):
            self.home_messages["dictation_stage"] = message
        # The corner belongs to the recording when one is on: the previous
        # run's progress must not wipe the waveform mid-sentence.
        if self.state != RECORDING:
            self.overlay.show_busy(message)

    def _transcript_settled(self, payload):
        """One run out of the pipeline; where dictation stands now.

        A request that asked to wait is answered once the queue is empty: with
        runs finishing in the order they were spoken, the one it stopped is the
        last of them, and an earlier run's result would be the wrong answer.
        """
        self._transcripts_pending -= 1
        queue = getattr(self, "_queued_retries", None)
        retried = queue.popleft() if queue else False
        if self.state != RECORDING:
            self._set_state(BUSY if self._transcripts_pending else IDLE)
        # A failed run is now a row in the history, and a retried one has
        # changed its row; a list on screen would otherwise still offer the
        # retry. A hidden one is read afresh when it is next shown.
        window = getattr(self, "settings_window", None)
        if window is not None and window.history.isVisible():
            window._load_history()
        if retried:
            self._home_settled(DICTATION, payload)
        elif not self._transcripts_pending - sum(queue or ()):
            self._settle(DICTATION, payload)

    def _on_finished(self, _raw, text, warning, speech_language):
        if warning:
            # The text was still pasted, but cleanup did not run. Say so loudly:
            # a rejected key otherwise looks exactly like working dictation.
            if self.state != RECORDING:
                self.overlay.show_warning(_warning_line(
                    _raw, text, warning, getattr(self, "_last_paste", self.conf["auto_paste"])))
            self.tray.showMessage(
                t("Dikte: completed with a warning"), warning,
                QSystemTrayIcon.MessageIcon.Warning, 10000,
            )
        elif self.state != RECORDING:
            # While a new recording is on, the flash is skipped: the text
            # arriving where the cursor is says everything it would have.
            self.overlay.show_done(
                t("Transcript ready: {preview}", preview=_preview(text))
            )
        self._cue("done")
        self._transcript_settled({"ok": True, "text": text, "raw": _raw,
                                  "warning": warning,
                                  "speech_language": speech_language})

    def _on_ask_finished(self, _raw, text, warning, speech_language):
        agent = assistant.display_name(self.conf)
        if warning:
            # A tool the agent was not allowed to touch otherwise looks exactly
            # like a job that worked: the reply reads perfectly normal.
            self.ask_overlay.show_warning(
                t("{name} answered, but: {error}",
                  name=agent, error=warning.splitlines()[0])
            )
            self.tray.showMessage(
                t("Dikte: {name} could not do all of it", name=agent),
                f"{warning}\n\n{text}", QSystemTrayIcon.MessageIcon.Warning, 10000,
            )
        else:
            # Longer than a dictation's flash: this one is an answer, and it is
            # worth being able to read the start of it in the corner.
            self.ask_overlay.show_done(
                t("{name}: {preview}", name=agent, preview=_preview(text)), 6000
            )
        self._cue("done")
        self._set_ask_state(IDLE)
        self._settle(ASK, {"ok": True, "answer": text, "question": _raw,
                           "warning": warning, "agent": agent,
                           "speech_language": speech_language})

    def _on_assist_answered(self, payload):
        """A question about the selection came back: show it, paste nothing."""
        agent = assistant.display_name(self.conf)
        warning = payload.get("warning") or ""
        if warning:
            self.ask_overlay.show_warning(
                t("{name} answered, but: {error}",
                  name=agent, error=warning.splitlines()[0]))
        else:
            self.ask_overlay.dismiss()
        self._cue("done")
        self._set_ask_state(IDLE)
        self._show_answer(payload, agent)
        self._settle(ASK, {"ok": True, "answer": payload.get("text", ""),
                           "question": payload.get("instruction", ""),
                           "kind": payload.get("kind", ""),
                           "warning": warning, "agent": agent,
                           "speech_language": payload.get("speech_language", "")})

    def _show_answer(self, payload, agent):
        old = getattr(self, "answer_window", None)
        if old is not None:
            # Its threads hold the bridge and a token, not the window, so it
            # can go now; whatever they report later reaches only the app.
            old.close()
            old.deleteLater()
        focus = payload.get("focus")
        selected = payload.get("selection") or ""
        # Apply is for an edit of something that was selected, on a desktop
        # that can press the paste for it. An answer is never offered it.
        can_apply = (payload.get("kind") == selection.EDIT and bool(selected)
                     and len(selected) <= selection.MAX_CHARS
                     and paste.paste_ready())
        # A provider that is never sent a selection says so, rather than
        # leave the user wondering why the answer ignored it.
        note = ("" if payload.get("reads_selection", True)
                else t("This assistant does not read the selection."))
        if payload.get("selection_dropped"):
            note = t("The selection was not shown in time, so it was not sent.")
        window = AnswerWindow(
            payload.get("instruction", ""), payload.get("text", ""),
            selected=selected, can_apply=can_apply, agent=agent, note=note,
            theme_name=self.conf["theme"],
            apply_fn=lambda text: selection.apply(text, self.conf, focus=focus),
            bridge=self.answer_bridge,
        )
        self.answer_window = window
        _present(window, activate=False)

    def _on_answer_applied(self, _token, error):
        """An Apply finished, for the current window or one long replaced."""
        if not error:
            return
        if self.ask_state == RECORDING:
            # The corner belongs to the question being recorded, and its note
            # has to stay on screen; the failure goes to the tray instead.
            self.tray.showMessage("Dikte", error,
                                  QSystemTrayIcon.MessageIcon.Warning, 8000)
        else:
            self._report(error, self.ask_overlay)

    def _on_ask_cancelled(self):
        self._cue("failed")
        self.ask_overlay.show_done(t("Stopped."), 2000)
        self._set_ask_state(IDLE)
        self._settle(ASK, {"ok": False, "cancelled": True, "error": "stopped"})

    def _on_recorder_error(self, message):
        """The microphone itself could not run, so it belongs to whoever asked."""
        owner, self.recorder_owner = self.recorder_owner, None
        self._unmute()
        self.paste_override.pop(owner, None)
        self._stop_held_since = None
        if owner == ASK:
            self._drop_grab()
        self.ticker.stop()
        (self._on_ask_error if owner == ASK else self._on_error)(message)

    def _on_pipeline_failed(self, message):
        """A run the pipeline gave up on; whatever queued behind it still runs."""
        self._cue("failed")
        if self.state == RECORDING:
            # The corner belongs to the new recording; the failure still has to
            # be seen somewhere.
            self.tray.showMessage("Dikte", message,
                                  QSystemTrayIcon.MessageIcon.Warning, 8000)
        else:
            self._report(message, self.overlay)
        self._transcript_settled({"ok": False, "error": message})

    def _on_recorder_died(self):
        """The capture quit under a live recording: keep what it caught.

        Ended the way a key press would end it, so the captured half is
        transcribed rather than thrown away, and said out loud, because the
        user is still talking at a microphone nobody is reading.
        """
        owner = self.recorder_owner
        self.tray.showMessage(
            "Dikte",
            t("The recording stopped on its own; transcribing what was captured."),
            QSystemTrayIcon.MessageIcon.Warning, 8000,
        )
        if owner == ASK and self.ask_state == RECORDING:
            # Nothing is being recorded to hold for a preview, so a selection
            # not yet up for its full time is not sent, the same as one never
            # shown: the user had no time to cancel it.
            grab = getattr(self, "assist_grab", None)
            if grab is not None and grab.peek() is None:
                # Possibly not even pressed yet: the copy must not go on to
                # press in whatever window has the focus by then.
                grab.cancel()
            if grab is not None and self._preview_pending():
                grab.shown.clear()
            self._stop_ask_now()
        elif self.state == RECORDING:
            self.stop()

    def _on_listener_error(self, message):
        """The key listener failed, a settings reload say. A recording on keeps
        its state, so the tray and the command line can still stop it and the
        speakers it muted come back."""
        if self.recording:
            self.tray.showMessage("Dikte", message,
                                  QSystemTrayIcon.MessageIcon.Warning, 8000)
        else:
            self._on_error(message)

    def _on_error(self, message):
        """The recorder or the key listener failed; no run reached the pipeline."""
        self._cue("failed")
        self._report(message, self.overlay)
        self._set_state(BUSY if self._transcripts_pending else IDLE)
        self._settle(DICTATION, {"ok": False, "error": message})

    def _on_ask_error(self, message):
        self._cue("failed")
        self._report(message, self.ask_overlay)
        self._set_ask_state(IDLE)
        self._settle(ASK, {"ok": False, "error": message})

    def _report(self, message, overlay):
        first_line = message.strip().splitlines()[0]
        overlay.show_error(first_line)
        if len(message) > len(first_line):
            self.tray.showMessage("Dikte", message, QSystemTrayIcon.MessageIcon.Warning, 8000)

    # ---- updates ----------------------------------------------------------

    def _look_for_update(self):
        """The timer. update.py decides whether this is a request or a memory."""
        if not self.conf["update_check"]:
            return
        self.updates.start()

    def _on_update_checked(self, release, error):
        if error:
            # Nobody asked for this, so nobody is waiting to be told it failed.
            # A machine that is offline, or a GitHub that is rate-limiting the
            # address, is not a thing to interrupt a dictation about.
            print(f"dikte: update check: {error}", file=sys.stderr)
            return
        if release is None:
            return
        self._found_update(release)
        # Once per version. A check that runs every day must not be a
        # notification every day for an update somebody has decided to skip.
        if update.announced() != release.version:
            update.mark_announced(release.version)
            self.tray.showMessage(
                "Dikte",
                t("Dikte {version} is out. The tray menu has the release page.",
                  version=release.version),
                QSystemTrayIcon.MessageIcon.Information, 8000,
            )

    def _found_update(self, release):
        self.update_release = release
        self._refresh_update()

    def _refresh_update(self):
        release = self.update_release
        self.update_action.setVisible(release is not None)
        if release is not None:
            self.update_action.setText(
                t("Dikte {version} is out…", version=release.version))

    def open_release_page(self):
        release = self.update_release
        QDesktopServices.openUrl(
            QUrl(release.url if release is not None else update.RELEASES_PAGE))

    def unload_models(self):
        """Give the memory back now rather than when the idle window closes."""
        held = [server for server in (ggml.whisper, ggml.llm)
                if not server.unload()]
        self._refresh_tray()
        if held:
            self.tray.showMessage(
                "Dikte",
                t("A model is loading or answering right now. Try again in a "
                  "moment."),
                QSystemTrayIcon.MessageIcon.Information, 5000)

    # ---- settings ---------------------------------------------------------

    def open_home(self):
        if self.settings_window is None:
            self._make_settings()
        if getattr(self, "home_window", None) is None:
            self.home_window = HomeWindow(self, self.settings_window)
        _present(self.home_window)

    def open_settings(self):
        if self.settings_window is None:
            self._make_settings()
        else:
            self.settings_window.refresh_configuration()
            self.settings_window.refresh_sources()
        _present(self.settings_window)

    def _make_settings(self):
        """Build the window without showing it, so a caller that knows where
        it belongs can place it first."""
        self.settings_window = SettingsWindow(self.conf, self.meetings)
        self.settings_window.applied.connect(self._apply_settings)
        self.settings_window.language_changed.connect(self._reopen_settings)
        self.settings_window.update_found.connect(self._found_update)
        self.settings_window.retry_requested.connect(self.retry_dictation)
        self.settings_window.finished.connect(self._settings_closed)

    def _settings_closed(self, *_):
        # Task pages share this controller and may still be processing a file.
        # Closing the configuration dialog keeps both its edits and jobs alive.
        pass

    def _reopen_settings(self):
        """Replace the settings window, so a language change reaches it too.

        A save switches the language everywhere strings are made at the moment
        they are shown: the tray is rebuilt, the indicator and the message box
        translate as they speak. The settings window is the one place written
        once, at construction, so the window that took the new language is the
        one place still showing the old one. A fresh window comes up where the
        old one stood, on the same tab.
        """
        old = self.settings_window
        if old is None or old._work_in_flight():
            return
        home = getattr(self, "home_window", None)
        home_visible = home is not None and home.isVisible()
        home_mode = home.mode if home is not None else "dictation"
        home_geometry = home.geometry() if home is not None else None
        if home is not None:
            home.close()
            self.home_window = None
        tab = old.tabs.currentIndex()
        geometry = old.geometry()
        # Replaced rather than merely closed: left connected, _settings_closed
        # would drop the reference to the new window a moment after it is made.
        old.finished.disconnect(self._settings_closed)
        old.close()
        # No deleteLater: a daemon thread of the old window's may still be
        # running, and a closure holding self is what keeps the object alive
        # until the thread is done. Dropping the reference is how the ordinary
        # close path lets a window go, and it is enough here too.
        self.settings_window = None
        self._make_settings()
        # Placed and turned to the old tab before it is shown, so the new
        # window does not come up at the default size and jump.
        self.settings_window.setGeometry(geometry)
        self.settings_window.tabs.setCurrentIndex(tab)
        self.settings_window.file_path = old.file_path
        self.settings_window.file_result_source = old.file_result_source
        self.settings_window.file_label.setText(old.file_label.text())
        self.settings_window.file_output.setPlainText(old.file_output.toPlainText())
        self.settings_window.file_segments = getattr(old, "file_segments", [])
        self.settings_window._set_srt(bool(self.settings_window.file_segments))
        self.settings_window._file_say(old.file_status.text())
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()
        for signal, callback in (
            (self.meetings.progress, old._on_minutes_progress),
            (self.meetings.finished, old._on_minutes_finished),
            (self.meetings.failed, old._on_minutes_failed),
        ):
            signal.disconnect(callback)
        if home is not None:
            self.home_window = HomeWindow(self, self.settings_window)
            self.home_window.setGeometry(home_geometry)
            self.home_window.show_mode(home_mode)
            if home_visible:
                self.home_window.show()
            home.deleteLater()

    def _apply_local(self):
        """Pass the local settings on, and hold the models ready if asked to.

        Loading a model takes a second or two for whisper and longer for an LLM.
        Doing it while Dikte starts rather than on the first dictation is the
        whole reason a server is kept alive instead of running the program once
        per recording; the checkboxes are there for the machine whose memory is
        wanted elsewhere.
        """
        self.conf.apply_local()
        wanted = []
        if self.conf["transcribe_provider"] == "local":
            if self.conf["local_preload"] and self.conf.local_whisper_ready():
                wanted.append((ggml.whisper, "whisper"))
        else:
            ggml.whisper.stop()      # give the memory back when it is not in use
        if self.conf.uses_local_llm():
            if self.conf["local_llm_preload"] and self.conf.local_llm_ready():
                wanted.append((ggml.llm, "llama"))
        else:
            ggml.llm.stop()

        def warm():
            for server, name in wanted:
                try:
                    server.serve()
                except ggml.LocalError as exc:
                    # Not worth an indicator: the first dictation raises the
                    # same thing where the user can act on it.
                    print(f"dikte: {name}: {exc}", file=sys.stderr)

        if wanted:
            threading.Thread(target=warm, daemon=True).start()

    def _apply_settings(self):
        self.cues.set_enabled(self.conf["audio_cues"])
        for indicator in (self.overlay, self.ask_overlay):
            indicator.set_theme(self.conf["theme"])
            indicator.corner = self.conf["overlay_corner"]
            indicator.screen_name = self.conf["overlay_screen"]
            indicator.follow_pointer = self.conf["overlay_follows_pointer"]
        self._apply_local()
        if getattr(self, "home_window", None) is not None:
            self.home_window.refresh()
        self._build_tray()
        self._refresh_tray()
        # Taken once here for _external: the answer cannot change under a
        # running process, and re-deriving it there is a PATH scan per press.
        self._registry_shortcuts = hotkey.installs_shortcuts()
        self._apply_listener()

    def _apply_listener(self):
        bindings = self._bindings()
        modes = {name: mode for name, combo in bindings.items()
                 if combo and (mode := hotkey.shortcut_mode(self.conf, name)) != "toggle"}
        # Where the desktop has no shortcut registry of its own, the listener is
        # not the fallback the setting offers to turn on: it is the only way the
        # keys arrive at all, so it runs whatever the setting says.
        if self._registry_shortcuts and not self.conf["evdev_hotkey"]:
            bindings = {name: bindings[name] for name in modes}
        settings = bindings, modes
        if self._listener_settings == settings:
            if self._pending_holds or self.held_dictation:
                return
            if self.evdev.running and all(
                    hotkey.listener_shortcut(name) == combo
                    for name, combo in bindings.items() if combo):
                return
        if self.held_dictation:
            self._cancel()
        self._held_runs.clear()
        self._pending_holds.clear()
        self.last_evdev.clear()
        if self._listener_settings is not None:
            self.evdev.stop()
        for signal, handler in ((self.evdev.triggered, self._on_evdev),
                                (self.evdev.released, self._release_dictation),
                                (self.evdev.interrupted, self._interrupt_dictation)):
            if self._listener_settings is not None:
                signal.disconnect()

            def deliver(*args, handle=handler):
                if self._listener_settings is settings:
                    handle(*args)

            signal.connect(deliver)
        self._listener_settings = settings
        if modes:
            self.evdev.start(bindings, held=set(modes))
        elif bindings:
            self.evdev.start(bindings)

    def _bindings(self):
        """{name: combination} for the listener to hold."""
        bindings = hotkey.configured_shortcuts(self.conf)
        # Switched off, the selection key is not listened for at all.
        if not self.conf["selection_assist"]:
            bindings.pop("assist", None)
        return bindings

    def restart(self):
        """Replace this process with a fresh one, picking up code and settings."""
        if self.settings_window is not None:
            self.settings_window.close()
        self._restarting = True
        self.shutdown()
        # Stop answering before the replacement is started, not just afterwards.
        # execv leaves nothing behind to answer, but a Windows restart is two
        # processes for a moment, and removeServer does nothing about a name
        # another process is holding. The new one then either opens a second
        # server on a name the old one is still answering on, so that a command
        # arriving in that moment reaches the process that is going away, or
        # fails to open one at all and says so to a console nobody is watching.
        # Closing first leaves neither.
        if self.server is not None:
            self.server.close()
        QLocalServer.removeServer(SERVER_NAME)
        # The lock too, or the replacement would take this restart for a
        # double start and hand the attention back to a process on its way out.
        if self.instance_lock is not None:
            self.instance_lock.unlock()
        ipc.respawn(["--gui"])
        # respawn returns where the replacement starts separately: detached on
        # Windows, or through LaunchServices for a macOS application bundle.
        QApplication.instance().quit()

    def shutdown(self):
        self._quitting = True
        self.pipeline.close()
        # Waiters first, while the connections still work: a `--wait` left
        # unanswered reads to the terminal as an instance too old to answer,
        # which points the user at a version problem that does not exist.
        # In one language, like every other error that goes over the socket:
        # a script reads these as often as a person does.
        for kind in (DICTATION, ASK, MEETING):
            self._settle(kind, {"ok": False,
                                "error": "the instance is shutting down"})
        self._listener_settings = None
        self._pending_holds = {}
        self.evdev.stop()
        if self.recording:
            self.recorder.cancel()
        # Waited for, but no longer than one command may take: a daemon thread
        # does not outlive the process, and the marker covers one cut short.
        # Asked for even when this recording muted nothing: an earlier one's
        # output may still be held.
        self.output_mute.restore(quitting=True)
        self.output_mute.wait(timeout=5)
        # A restart's new process sees to it instead.
        if self.output_mute.holding(untold=True) and not self._restarting:
            self.output_mute.told()
            self.tray.showMessage(
                "Dikte",
                t("An output muted for a recording is still muted. Start Dikte "
                  "again, or turn it back on in the system's sound settings."),
                QSystemTrayIcon.MessageIcon.Warning, 8000)
        # A meeting in progress is closed properly rather than thrown away: the
        # WAV ends up valid and listed, ready to be written up after the restart.
        if self.meeting_state == M_RECORDING:
            self.meeting_ticker.stop()
            self.meeting_recorder.stop()
        self.overlay.dismiss()
        self.ask_overlay.dismiss()
        # Also on the restart path, which replaces the process without ever
        # reaching atexit and would otherwise leave the models in memory.
        ggml.stop_all()
        self.tray.hide()


# How long a selection's preview is up before a stop may send it, and the
# most a stop is held back waiting for that.
ASSIST_PREVIEW_SECONDS = 1.0
ASSIST_HOLD_SECONDS = 3.0


def _grab_note(grab, read):
    """The line under a selection question's ribbon: what goes with it."""
    if not grab.reads:
        return t("This assistant does not read the selection.")
    if read is selection.LEFT_ALONE:
        return t("The clipboard was left alone, so no selection was read.")
    if not read.text:
        return t("Nothing selected")
    return t("Selected ({count} characters): {preview}", count=len(read.text),
             preview=answer_window.one_line(read.text, 40))


def _warning_line(raw, text, warning, pasted):
    """The indicator's line for a dictation that finished with a warning.

    A cleanup that failed is the common case, and the warning itself is the
    service's error; what the user needs in the corner is what happened to
    their words. Translation and paste failures already say that themselves.
    """
    first = warning.splitlines()[0] if warning else ""
    own = (t("Translation failed, so the original transcript was copied and not "
             "pasted: {error}", error="").split(":")[0],
           t("Copied, but pasting failed: {error}", error="").split(":")[0])
    if text == raw and first and not any(first.startswith(part) for part in own):
        # A paste that failed as well leaves the text on the clipboard only.
        pasted = pasted and not any(line.startswith(own[1])
                                    for line in warning.splitlines())
        return (t("Cleanup failed. Pasted the raw text.") if pasted
                else t("Cleanup failed. Copied the raw text."))
    return t("Completed with a warning: {error}", error=first)


def _preview(text):
    line = text.replace("\n", " ")
    return line[:48] + ("…" if len(line) > 48 else "")


def _uses_native_tray_context_menu(platform_name=None):
    """Whether Qt should attach its automatic menu to the status item."""
    return (platform_name or sys.platform) != "darwin"


def _clock(seconds):
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:{minutes:02d}:{secs:02d}" if hours
            else f"{minutes}:{secs:02d}")


def _present(window, activate=True):
    """Show a window where the user is now, raised and, unless told not to,
    focused.

    A window that was shown once keeps its position when it is shown again,
    and one left open stays on the virtual desktop it was left on, so opening
    Dikte from the tray would bring it up on the other monitor or pull the
    user over to another desktop. One that is open but not the active window
    is taken down first, which the window manager answers by mapping it again
    on the current desktop, and one on another screen is centred on this one.
    A Wayland compositor places windows itself and ignores the move, which is
    why the application runs through XWayland there (see the top of the file).
    """
    if window.isVisible() and not window.isActiveWindow():
        window.hide()
    if sys.platform == "darwin":
        mac_window.move_to_active_space(window)
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
    screen = active_screen()
    here = window.screen()
    if screen is not None and (here is None or here.name() != screen.name()):
        area = screen.availableGeometry()
        frame = window.frameGeometry()
        frame.moveCenter(area.center())
        # Kept inside the screen, so a window taller than the room left
        # still has its titlebar where it can be grabbed.
        window.move(max(frame.left(), area.left()), max(frame.top(), area.top()))
    window.show()
    window.raise_()
    if activate:
        window.activateWindow()


def main():
    argv = sys.argv[1:]
    # The login entries pass --autostart and nothing else. It is the one start
    # that may stay in the tray, which is why it is told apart from a click
    # on the menu entry, and it never goes through the command line's verbs.
    if "--autostart" in argv:
        return run_app(["autostart"])
    # Anything typed at a terminal is the command line's business, including
    # --help and the verbs that only need a message sent. It comes back here
    # with --gui when it turns out there is no instance to send one to.
    if "--gui" not in argv:
        return cli.run(argv)
    return run_app([arg for arg in argv if arg != "--gui"])


def install_signal_handlers(app):
    """Quit properly on the signals a session sends, rather than dying where we stand.

    Qt spends its time blocked inside C, and a Python signal handler only runs
    between bytecodes, so on its own it would not run until the next event
    arrived, which for an idle tray icon may be never. set_wakeup_fd writes the
    signal number to a socket instead, and a notifier turns that into an event
    Qt does deliver.

    Worth the trouble because of what shutdown() does: a logout sends SIGTERM,
    and without this a whisper.cpp or llama.cpp server outlives the session
    holding its model in memory. SIGKILL cannot be caught at all, which is what
    ggml.sweep() is for.

    Returns the objects it made; they have to stay alive to keep working.
    """
    reader, writer = socket.socketpair()
    reader.setblocking(False)
    writer.setblocking(False)
    signal.set_wakeup_fd(writer.fileno())
    notifier = QSocketNotifier(reader.fileno(), QSocketNotifier.Type.Read)

    def woken():
        with contextlib.suppress(OSError):
            reader.recv(64)
        app.quit()          # aboutToQuit runs shutdown()

    notifier.activated.connect(woken)
    # SIGHUP does not exist on Windows, and neither does a session to hang up.
    signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        signals.append(signal.SIGHUP)
    for sig in signals:
        # A handler that does nothing, so that the default action, stopping the
        # process where it stands, is replaced by the wakeup above.
        signal.signal(sig, lambda *_: None)
    return reader, writer, notifier


def _stay_out_of_the_dock():
    """Ask macOS to treat this as a menu bar application, not a windowed one.

    LSUIElement in the bundle says the same thing, but it is read for the
    process LaunchServices started, and that is the launcher script rather than
    the Python it runs: the interpreter is a child, and the child inherits the
    registration without inheriting the policy. Said here it holds however Dikte
    was started, including straight from a terminal.

    Accessory rather than Prohibited: a prohibited application cannot put
    anything in the menu bar, which is the whole interface.
    """
    if sys.platform != "darwin":
        return
    NS_ACCESSORY = 1               # NSApplicationActivationPolicyAccessory
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        # objc_msgSend is a trampoline with no signature of its own, and on
        # arm64 the arguments have to be in the registers the real method
        # expects, so each call gets a prototype of its own. Built from the
        # address: handing CFUNCTYPE the imported function object would make a
        # callback into it rather than a call through it, and the crash lands
        # inside the Objective-C runtime with nothing to read.
        send = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        shared = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        )(send)
        policy = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long,
        )(send)

        application = shared(objc.objc_getClass(b"NSApplication"),
                             objc.sel_registerName(b"sharedApplication"))
        if application:
            policy(application, objc.sel_registerName(b"setActivationPolicy:"),
                   NS_ACCESSORY)
    except (OSError, AttributeError, TypeError):
        # A Dock icon is a blemish, not a failure: everything still works.
        pass


def _hand_over(command):
    """Give the running instance the attention this start was asking for.

    A start carrying a verb forwards only that verb; a bare double start asks
    for the daily workspace as the sign of life the click was looking for.
    Retried for a moment, because the copy that won the lock may not be
    listening yet.
    """
    verb = command or "home"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if ipc.send(verb) is not None:
            return
        time.sleep(0.2)
    print("dikte: another copy holds the lock but never answered")


def run_app(args):
    command = args[0] if args else ""

    # One Dikte per user. The lock closes the simultaneous-start window two
    # probes would both fall through; the probe still runs behind it, because
    # an instance from before the lock existed holds only the socket. Both
    # sit before the QApplication, so a second copy costs a moment and not a
    # second tray icon. The lock lives in this frame, which app.exec() below
    # keeps alive for exactly the process's lifetime.
    lock = ipc.instance_lock()
    # A login start finding Dikte already up has nothing to ask of it: the
    # tray is there, and a window it did not ask for is the thing to avoid.
    if lock is not None and not lock.tryLock(0):
        if command != "autostart":
            _hand_over(command)
        return 0
    if ipc.already_serving():
        if command == "autostart":
            return 0
        print("dikte: already running; handing it the attention")
        if command:
            ipc.send(command)
        else:
            ipc.send("home")
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("Dikte")
    app.setDesktopFileName("dikte")
    # Wayland goes from that name to the .desktop file and takes the icon from
    # there, and macOS takes it from the bundle, but an X11 window has only what
    # it carries itself, and a settings window with no icon is a blank square in
    # every task bar and alt-tab list.
    if sys.platform != "darwin":
        app.setWindowIcon(trayicon.app_icon())
    app.setQuitOnLastWindowClosed(False)
    _stay_out_of_the_dock()
    # A downloaded build ran no installer, so it writes its own menu entry,
    # login item and icon. Here rather than in main() because drawing that icon
    # needs the QApplication above, and quiet because there is nothing to say
    # on every start after the first.
    integrate.ensure()
    # Before Dikte is built, because building it is what may start a server, and
    # a signal arriving in the middle of that would otherwise take the default
    # action and leave the server behind. A signal this early lands in the
    # socket and is delivered as soon as the event loop starts. Held in a name
    # so that the notifier and its socket outlive this function.
    signal_plumbing = install_signal_handlers(app)  # noqa: F841

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("dikte: no system tray found, running anyway")

    dikte = Dikte(app)
    # Handed over so that restart() can let go of it before the replacement
    # tries to take it.
    dikte.instance_lock = lock

    server = QLocalServer()
    # Qt puts the socket in /tmp, so keep it to this user: commands like
    # "quit" should not be reachable by anyone else on the machine.
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(SERVER_NAME)
    if not server.listen(SERVER_NAME):
        print(f"dikte: could not open the IPC socket: {server.errorString()}")
    dikte.server = server

    def on_connection():
        conn = server.nextPendingConnection()
        if conn is None:
            return

        def reply(payload):
            """One JSON object back, and the connection is done.

            A request that waited for its run may find the terminal gone by the
            time the answer is ready, which is a closed socket and not an error.
            """
            if conn.state() != QLocalSocket.LocalSocketState.ConnectedState:
                return
            conn.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            conn.flush()
            conn.disconnectFromServer()

        def read():
            payload = bytes(conn.readAll()).decode("utf-8", "replace").strip()
            try:
                request = json.loads(payload)
                if not isinstance(request, dict):
                    raise ValueError
            except (json.JSONDecodeError, ValueError):
                request = {"cmd": payload}   # a bare verb, as older versions sent
            dikte.handle(request, reply)

        conn.readyRead.connect(read)

    server.newConnection.connect(on_connection)
    app.aboutToQuit.connect(dikte.shutdown)
    # Outside Linux a restart overlaps with the process it replaces, which may
    # still have the recording open.
    QTimer.singleShot(0 if sys.platform.startswith("linux") else 2000,
                      dikte.recover_dictations)

    # Explicit home requests and first setup open the daily workspace. A
    # configured --gui background start stays quiet for restart, and a login
    # start stays quiet unless the settings ask for the window.
    if command == "settings":
        dikte.open_settings()
    elif (command == "home" or not dikte.conf.transcribe_ready()
          or command == "autostart" and not dikte.conf["start_in_tray"]):
        dikte.open_home()
    elif command == "toggle":
        QTimer.singleShot(0, dikte.toggle)
    elif command == "ask":
        QTimer.singleShot(0, dikte.toggle_ask)
    elif command == "meeting":
        QTimer.singleShot(0, dikte.toggle_meeting)
    elif command == "assist":
        QTimer.singleShot(0, dikte.toggle_assist)

    return app.exec()
