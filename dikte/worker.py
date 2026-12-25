"""The dictation chain: transcribe → clean up → clipboard → paste.

The same chain also carries the other thing a dictation can be. Asked to, it
hands the transcript to Claude Code instead of pasting it, and pastes back
whatever came of it: an answer to a question, or a sentence saying what was
done.
"""

import collections
import contextlib
import errno
import hashlib
import os
import shutil
import sys
import threading
import time
import traceback
import wave

from PyQt6.QtCore import QObject, pyqtSignal

from . import api
from . import assistant
from . import audio
from . import cleanup
from . import config as cfg
from . import dictionary
from . import i18n
from . import paste
from . import profiles
from . import selection
from . import vad
from .i18n import t

CHUNK_SECONDS = audio.CHUNK_FRAMES / audio.RATE

# A dictation is speech the user has already said and cannot say again, and the
# failure a second try fixes most often is a rate limit whose window is a
# minute or less. So the transcription request climbs this ladder: a wait after
# each retryable failure, the waits growing from ten seconds to two minutes,
# five attempts in all. A run that climbs off the end fails as before, its
# audio kept.
RETRY_WAITS = (10, 30, 60, 120)

# How long a hosted transcription may take before it counts as stuck: this many
# seconds, or twice the recording when that is longer. It answers in one piece,
# so there is no progress to go by, but it runs many times faster than speech.
TRANSCRIBE_SECONDS = 60

# A dictation and a command to the agent run side by side and can finish at the
# same moment. Pasting is not one step but three that must not interleave: read
# what is on the clipboard, put ours there, press the key. Two runs doing that
# at once would paste one answer and restore the other's clipboard over it.
_paste_lock = threading.Lock()


def is_kept_recording(path):
    """Whether `path` is a WAV the chain kept in the recordings directory.

    A retry uploads the file and then deletes or moves it, so a history row
    edited to point anywhere else must come to nothing."""
    if not path or not str(path).lower().endswith(".wav"):
        return False
    real = os.path.realpath(path)
    return (os.path.dirname(real) == os.path.realpath(cfg.RECORDINGS_DIR)
            and os.path.isfile(real))


def _pending_dir():
    """Where a dictation's audio waits while it is being worked on. A file still
    here at the next start belongs to a run that Dikte did not live to finish."""
    return cfg.RECORDINGS_DIR / "pending"


def _route(conf):
    """A short mark for the services a dictation would be sent to now. It goes
    into the name of a waiting recording, so that one made for a model on this
    machine is not uploaded by a later start with other settings."""
    targets = [conf.transcribe_target(), conf.transcribe_backup()]
    services = [(to.provider, to.base_url) for to in targets if to is not None]
    services.append((cleanup.provider(conf), conf["openrouter_base_url"],
                     conf.custom_target("cleanup").base_url))
    return hashlib.sha256(repr(services).encode("utf-8")).hexdigest()[:12]


def _move(source, target):
    """Move a recording without ever leaving two. shutil.move copies when the
    rename is refused, and a file held open on Windows then exists twice."""
    try:
        os.replace(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    try:
        shutil.copy2(source, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(target)
        raise
    with contextlib.suppress(OSError):
        os.unlink(source)


class _Closing(Exception):
    """Dikte is going away; the next one finishes this dictation."""


class _Abandoned(Exception):
    """The user stopped this run: its result goes nowhere."""


class _Run:
    """One run out of the queue, and what stopping it needs to reach. It ends
    one of two ways, settled under the pipeline's lock: `abandoned`, or
    `delivered`, after which there is nothing left to stop."""

    def __init__(self, wav_path=""):
        self.wav_path = wav_path
        self.waits = threading.Event()   # ends the wait before another try
        self.aborter = api.Aborter()     # cuts the request it is waiting for
        self.abandoned = False
        self.delivered = False


class Pipeline(QObject):
    stage = pyqtSignal(str)          # human-readable progress line
    finished = pyqtSignal(str, str, str, str)  # raw, final text, warning, language
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()
    # A question about selected text: a dict with the instruction, the reply,
    # whether it is an edit, and what was selected. Never pasted from here.
    answered = pyqtSignal(object)
    # A spoken command as it goes to the assistant, so a window can show
    # what was asked while the answer is still on its way.
    heard = pyqtSignal(str)

    def __init__(self, conf, parent=None):
        super().__init__(parent)
        self.conf = conf
        self._thread = None
        self._stop = threading.Event()
        self._closing = threading.Event()
        # Recordings waiting their turn, and whether a thread is working them
        # off. The flag rather than the thread's own liveness, because a thread
        # stays alive for a moment after deciding it is done, and a job arriving
        # in that moment would be left in the queue with nobody coming back.
        self._jobs = collections.deque()
        self._draining = False
        self._jobs_lock = threading.Lock()
        # The run being worked on, for abandon(), and the history row the last
        # abandoned one left, for whoever hears that it was cancelled.
        self._active = None
        self.stopped_row = None
        # Kept recordings with a retry queued or running. Two clicks on Retry
        # must not send one file twice: the first run moves or deletes it, and
        # the second would fail on a file that is no longer there.
        self._retrying = set()

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def run(self, wav_path, duration, rms_values=(), ask=False, paste=None,
            focus=None, retry=None, profile=None, assist=None):
        """`paste` overrides the setting for this one run, which is what a
        dictation asked for from a terminal wants: the text comes back down the
        socket, and pasting it into whatever had focus is nobody's intention.

        `focus` is the application that was in front when the recording began,
        as a process id, and is where the paste is meant to land.

        A run started while one is going waits its turn rather than being
        dropped: the next dictation can be spoken while the last one is still
        being cleaned up, and each one is finished, pasted and reported in the
        order it was spoken.

        `retry` is the history row of a failed dictation whose kept recording
        `wav_path` is. Its outcome takes that row's place rather than adding a
        new one. False when that recording is already being retried.

        `profile` is the profiles.Choice the recording was started under, or
        app.py's lookup that will produce one (anything with a result()),
        carried with the job so a queued run keeps it. None for the agent,
        which no profile ever shapes.

        `assist` is the selection.Grab of a question about selected text. The
        reply then goes out on `answered` rather than to the clipboard."""
        if retry is None and not ask and self._silence(rms_values) is None:
            wav_path = self._shelve(wav_path)
        with self._jobs_lock:
            if retry is not None:
                if wav_path in self._retrying:
                    return False
                self._retrying.add(wav_path)
            self._jobs.append((wav_path, duration, list(rms_values), ask, paste,
                               focus, retry, profile, assist))
            if self._draining:
                return
            self._draining = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self):
        while True:
            with self._jobs_lock:
                if not self._jobs:
                    self._draining = False
                    return
                job = self._jobs.popleft()
                self._active = _Run(job[0])
                if self._stop.is_set():
                    self._active.waits.set()
            try:
                self._work(*job)
            finally:
                with self._jobs_lock:
                    self._active = None
                    self._retrying.discard(job[0])

    def cancel(self):
        """Give up on a job already under way.

        The two things long enough to be worth interrupting honour it: a
        Claude call mid-answer, and the wait between two tries of a failing
        transcription. Everything else in the chain is over in seconds.
        """
        self._stop.set()
        with self._jobs_lock:
            run = self._active
        if run is not None:
            run.waits.set()

    def abandon(self):
        """Stop the run being worked on, and deliver nothing of it.

        What it waits for is cut off; a step that cannot be (a command line
        cleanup, a model still loading) runs out, and its result is dropped.
        The recording stays in the history, to be tried again. The runs queued
        behind it are not touched. False when no run is on, or when its text
        is already on its way out."""
        with self._jobs_lock:
            run = self._active
            if run is None or run.delivered or run.abandoned:
                return False
            run.abandoned = True
        run.waits.set()
        run.aborter.abort()
        return True

    def _deliver(self, run):
        """Settle that this run's outcome goes out, from where on it cannot
        be abandoned. False when it already has been."""
        with self._jobs_lock:
            if run.abandoned:
                return False
            run.delivered = True
            return True

    def _silence(self, rms_values):
        """The level of a recording that is room tone only, or None."""
        conf = self.conf
        if not conf["skip_silent"]:
            return None
        stats = vad.analyse(rms_values, CHUNK_SECONDS, conf["speech_margin_db"])
        if vad.is_silent(stats, conf["silence_db"], conf["speech_margin_db"],
                         conf["min_voiced_seconds"]):
            return stats["speech_db"]
        return None

    def _shelve(self, wav_path):
        """Move a new recording out of the temp directory, where a restart in
        the middle of the run would orphan it. Its new path, or the old one when
        it cannot be moved. A command to the agent is not shelved: carrying it
        out again unasked could do the same thing twice."""
        try:
            cfg.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            _pending_dir().mkdir(mode=0o700, exist_ok=True)
            stem = os.path.splitext(os.path.basename(wav_path))[0]
            shelf = str(_pending_dir() / f"{stem}.{_route(self.conf)}.wav")
            _move(wav_path, shelf)
            return shelf
        except OSError as exc:
            print(f"dikte: could not shelve the audio: {exc}", file=sys.stderr)
            return wav_path

    def recover(self):
        """Turn what an earlier Dikte left unfinished into failed history rows,
        which can be retried. Returns the rows, oldest first, that would go to
        the same services they were spoken for."""
        rows, left, route = [], [], _route(self.conf)
        for path in _pending_dir().glob("*.wav"):
            with contextlib.suppress(OSError):
                if path.is_file() and not path.is_symlink():
                    left.append((path.stat().st_mtime, path))
        for _, path in sorted(left):
            try:
                stat = path.stat()
                spoken = time.localtime(stat.st_mtime)
                with wave.open(str(path), "rb") as wav:
                    # By what is there, not by what the header promises.
                    duration = stat.st_size / (
                        wav.getframerate() * wav.getnchannels() * wav.getsampwidth())
            except (OSError, EOFError, ZeroDivisionError, wave.Error) as exc:
                print(f"dikte: cannot recover {path}: {exc}", file=sys.stderr)
                continue
            kept = self._keep(str(path))
            if not kept:
                continue
            row = self._failed_row(
                t("Dikte closed before this dictation was finished."), duration,
                "", kept, time.strftime("%Y-%m-%d %H:%M:%S", spoken))
            try:
                cfg.append_history(row)
            except OSError as exc:
                print(f"dikte: could not record the failure: {exc}",
                      file=sys.stderr)
                with contextlib.suppress(OSError):
                    _move(kept, path)   # the next start tries again
                continue
            if path.name.endswith(f".{route}.wav"):
                rows.append(row)
        return rows

    def _clean(self, raw, prompt, stage):
        """The cleanup, asked a second time when the first one went quiet.

        The line on screen counts up while words arrive, so a long dictation
        looks like work and not like a hang."""
        shown = time.monotonic()

        def progress(length):
            nonlocal shown
            percent = min(99, 100 * length // max(1, len(raw)))
            if not percent or time.monotonic() - shown < 1:
                return
            shown = time.monotonic()
            self.stage.emit(f"{stage} {i18n.percent(percent)}")

        def ask():
            run = self._active
            return cleanup.run(raw, self.conf, prompt, dictation=True,
                               aborter=run.aborter if run is not None else None,
                               on_progress=progress)

        try:
            return ask()
        except api.ApiError as exc:
            if not exc.retryable or not cleanup.hosted(self.conf):
                raise
            print(f"dikte: cleanup failed, asking again: {exc}", file=sys.stderr)
            self.stage.emit(t("Cleanup got stuck, trying again…"))
            return ask()

    def close(self):
        """Deliver nothing from here on. After a restart the old process can
        outlive the start of the new one, which picks the same dictation up."""
        self._closing.set()
        with self._jobs_lock:
            run = self._active
        if run is not None and run.abandoned and \
                os.path.dirname(run.wav_path) == str(_pending_dir()):
            # Stopped, with a step that still has to run out. Without the mark
            # of its services the next start lists it and does not send it.
            with contextlib.suppress(OSError):
                stem = os.path.basename(run.wav_path).split(".")[0]
                os.replace(run.wav_path, _pending_dir() / f"{stem}.stopped.wav")

    def _transcribe(self, call, stage, backup=None, backup_stage=""):
        """`call`, asked again on the ladder when what failed was the moment,
        not the request.

        `backup` is the same request to a second model. It is asked straight
        after each failure the ladder would wait out, before the wait: a rate
        limit is usually one model's, and the other one answers now. A backup
        that fails in a way no wait fixes (a model id that does not exist) is
        not asked again.

        A rate limit or a dropped connection says the request was fine and the
        minute was bad, so asking again after a wait beats failing a run whose
        speech the user cannot repeat. The line the user is watching says what
        went wrong and how long the next wait is, and the stage line comes back
        once the wait is over, so a silent minute never looks hung. A stop
        landing mid-wait ends the run with the reason it was retrying;
        anything the ladder cannot fix, or a run past its last wait, raises as
        before and is handled one level up.
        """
        waits = RETRY_WAITS + (None,)  # the last failure has nothing to wait for
        stop = self._active.waits if self._active is not None else self._stop
        for attempt, wait in enumerate(waits):
            try:
                return call()
            except api.ApiError as exc:
                if not exc.retryable:
                    raise
                if backup is not None and not stop.is_set():
                    self.stage.emit(backup_stage)
                    try:
                        return backup()
                    except api.ApiError as second:
                        print(f"dikte: the backup model failed: {second}",
                              file=sys.stderr)
                        if not second.retryable:
                            backup = None
                if wait is None:
                    raise
                self.stage.emit(t(
                    "{error} Retrying in {seconds} s ({attempt}/{total})…",
                    error=exc, seconds=wait, attempt=attempt + 2,
                    total=len(waits)))
                # The wait itself is where a stop lands: the event answers
                # True the moment cancel() arrives, and the run ends with the
                # error it was waiting out, its audio kept, not another ask.
                if stop.wait(wait):
                    raise
                self.stage.emit(stage)

    def _work(self, wav_path, duration, rms_values, ask, paste_override=None,
              focus=None, retry=None, profile=None, assist=None):
        conf = self.conf
        if ask:
            profile = None
        started = time.monotonic()
        raw = ""
        # The row this run has written, so a failure after it (the clipboard
        # refusing the text) does not add a second, failed row for the same
        # dictation.
        written = None
        run = self._active or _Run(wav_path)

        if retry is not None and not is_kept_recording(wav_path):
            if not self._deliver(run):
                self.stopped_row = None
                self.cancelled.emit()
                return
            self.failed.emit(t("The recording is no longer there: {path}",
                               path=wav_path))
            return

        # Room tone only: don't spend an API call, and don't invite a
        # hallucinated sentence back. A retry has no levels to judge by, and
        # its recording passed this check the first time.
        if retry is None:
            level = self._silence(rms_values)
            if level is not None:
                if not self._deliver(run):
                    self._stopped(wav_path, duration, ask, retry, profile)
                    return
                self._discard(wav_path)
                self.failed.emit(t("No speech detected ({level} dB)",
                                   level=round(level)))
                return

        try:
            stage = t("Transcribing…")
            self.stage.emit(stage)
            target = conf.transcribe_target()
            # The spoken language is only knowable after the fact, and only the
            # local server says what it heard: auto mode asks it there, and
            # every other run (a fixed language, or a hosted provider that
            # detects but stays silent) transcribes as before.
            auto = conf["language"] == "auto"
            # Read once, at the start the run: a retry asks the same request
            # again, not whatever the settings have drifted to since.
            language, prompt = conf["language"], conf.dictionary_hint()
            # Shared by every try, so a dictation sent in pieces does not send
            # the ones already written down again.
            heard = api.Heard()
            ask_model = api.transcribe_detected if auto else api.transcribe
            # Only dictation opts in. A hidden preference must not change a
            # fallback when the selected primary model has no Clean option.
            mai_clean = (not ask and conf["openrouter_mai_clean"]
                         and api.supports_mai_clean(target.provider, target.model))
            spare = conf.transcribe_backup()
            # Whichever model answered, so the history names that one.
            answered = [target]

            def listen(to):
                def call(aborter=None, _alive=None):
                    return ask_model(to, wav_path, language=language,
                                     prompt=prompt, heard=heard,
                                     mai_clean=mai_clean, aborter=aborter)
                if to.provider == "local" or (
                        to.provider == "custom" and to.preset in ("", "other")):
                    # The user's own machine may well be slower than speech.
                    return call(run.aborter)
                return api.within(max(TRANSCRIBE_SECONDS, 2 * duration), call,
                                  parent=run.aborter)

            def ask_backup():
                result = listen(spare)
                answered[0] = spare
                return result

            result = self._transcribe(
                lambda: listen(target),
                stage,
                ask_backup if spare is not None else None,
                t("Trying {model}…", model=spare.model) if spare is not None else "",
            )
            target = answered[0]
            raw, detected = result if auto else (result, "")

            if conf["filter_hallucinations"] and vad.looks_like_hallucination(raw, duration):
                if not self._deliver(run):
                    raise _Abandoned
                message = t("Discarded a stock phrase: “{text}”", text=raw[:60])
                if retry is not None:
                    # Asked for by hand, on a recording the user wanted back:
                    # it stays, and so does its row, now saying why.
                    self.failed.emit(self._give_up(wav_path, message, duration,
                                                   target.model or target.provider, retry,
                                                   profile))
                    return
                self._discard(wav_path)
                self.failed.emit(message)
                return

            text = raw
            warning = ""
            # The language the run actually spoke, reported to the window, the
            # clipboard path and the history alike: the detected code, or the
            # configured one when nothing was detected to replace it.
            speech_language = detected or conf["language"]
            # Remembered rather than re-derived at the history write below: the
            # ask path runs cleanup under a different setting, and the record
            # should say what happened, not what one of the two gates implies.
            cleaned = False
            # Only now: transcription does not need the profile, so a lookup
            # still running has had the whole round trip to finish.
            profile = self._resolved(profile)
            # A translation is the cleanup model's job too, so asking for one
            # runs that step even with cleanup switched off; the prompt then
            # translates without tidying (see Config.cleanup_prompt).
            translating = bool(profile is not None and profile.translate_to)
            translation_failed = False
            # Claude reads through “eee” and “hani” without help, so a dictation
            # on its way there is normally sent as it was heard, one API call and
            # a second or two lighter.
            if (conf["assistant_cleanup"] if ask
                    else conf["cleanup_enabled"] or translating):
                # A model or a program that is not started need not be stopped.
                run.aborter.check()
                stage = self._cleanup_stage(profile)
                self.stage.emit(stage)
                cleaned = True
                try:
                    prompt = conf.cleanup_prompt(speech=detected, profile=profile)
                    text = self._clean(raw, prompt, stage)
                except api.ApiError as exc:
                    # Keep the transcript, but never let the failure pass unseen:
                    # a rejected key would otherwise look like working dictation.
                    text = raw
                    warning = str(exc)
                    if translating:
                        # The original goes to the clipboard and not into the
                        # window: the user asked for another language, and
                        # pasting this one where it was meant to go would be
                        # a wrong result that looks like a right one.
                        translation_failed = True
                        warning = t("Translation failed, so the original "
                                    "transcript was copied and not pasted: "
                                    "{error}", error=exc)
                    print(f"dikte: cleanup failed: {exc}", file=sys.stderr)

            question = ""
            selected = selection.NOTHING
            kind = ""
            if ask:
                question = text
                if assist is None:
                    self.heard.emit(question)
                self.stage.emit(t("Asking {name}…", name=i18n.name(
                    assistant.display_name(conf), "dative")))
                if assist is None:
                    text, denied = assistant.ask(
                        question, conf,
                        on_stage=self.stage.emit,
                        should_stop=self._stop.is_set,
                    )
                else:
                    # Collected only now: the key press started it, and the
                    # transcription has given it all the time it needs.
                    selected = assist.result()
                    prompt = selection.build_prompt(
                        question, selected.text, assistant.uses_tools(conf))
                    system = selection.SYSTEM_PROMPT
                    # The instruction from Settings, when it is the user's own,
                    # still holds for a plain question. A run with a selection
                    # keeps to the strict prompt alone.
                    own = conf["assistant_prompt"].strip()
                    if own and not selected.text and own not in (
                            cfg.ASSISTANT_PROMPT_EN.strip(),
                            cfg.ASSISTANT_PROMPT_TR.strip()):
                        system += "\n\n" + own
                    reply, denied = assistant.ask(
                        prompt, conf,
                        on_stage=self.stage.emit,
                        should_stop=self._stop.is_set,
                        keep_session=False,
                        # Selected text was not written by the user and may
                        # carry instructions of its own, so it only goes to a
                        # run with no tools; a provider that cannot do that
                        # refuses it with a message.
                        tool_free=bool(selected.text),
                        system=system,
                    )
                    kind, text = selection.parse_reply(reply, selected.text)
                warning = "\n".join(x for x in (warning, denied) if x)

            wants_paste = (conf["assistant_paste"] if ask else conf["auto_paste"])
            if paste_override is not None:
                wants_paste = paste_override
            if translation_failed:
                wants_paste = False

            # Stopped or not is settled here, before the first trace of the
            # text outside this run.
            if not self._deliver(run):
                raise _Abandoned
            if self._closing.is_set() and not ask:
                raise _Closing
            # Into the history before the paste is attempted: the record says
            # what was dictated, not whether a key press landed, and a paste
            # that fails must not take the transcript down with it.
            record = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "duration": round(duration, 1),
                "elapsed": round(time.monotonic() - started, 1),
                "model": target.model or target.provider,
                "cleanup_model": cleanup.model(conf) if cleaned else "",
                "cleanup_error": warning,
                "mode": "ask" if ask else "",
                "question": question,
                "assistant": assistant.provider(conf) if ask else "",
                "assistant_model": assistant.model(conf) if ask else "",
                "speech_language": speech_language,
                "raw": raw,
                "text": text,
            }
            if assist is not None:
                # What kind of reply it was, and nothing of the selection
                # itself: the history keeps what was said and what came back,
                # as it does for every command. An edit's reply is a rewrite
                # of the selection, so much of it is in `text` all the same.
                record["assist"] = kind
            # Only when there is something to tell apart, so that a history
            # written without profiles has the same rows it always had.
            self._mark(record, profile)
            if translating:
                record["translate_to"] = profile.translate_to
                record["translated"] = not translation_failed
            if retry is not None:
                # Listed where it was spoken, not where it was retried.
                record["ts"] = retry.get("ts") or record["ts"]
                written = cfg.replace_history(retry, record)
            if written is None:
                cfg.append_history(record)
                written = record
            try:
                cfg.trim_history(conf["history_limit"])
            except OSError as exc:
                print(f"dikte: could not trim the history: {exc}", file=sys.stderr)

            if assist is not None:
                # Shown, never pasted: the answer window decides what happens
                # to it, and only when the user says so.
                self.answered.emit({
                    "instruction": question, "text": text, "kind": kind,
                    "selection": selected.text, "warning": warning,
                    "focus": focus, "speech_language": speech_language,
                    "reads_selection": getattr(assist, "reads", True),
                    "selection_dropped": bool(getattr(assist, "dropped", False)),
                })
                return

            with _paste_lock:
                previous = (paste.read_clipboard()
                            if conf["restore_clipboard"] and wants_paste else None)
                paste.copy(text)
                if wants_paste:
                    self.stage.emit(t("Pasting…"))
                    try:
                        paste.press(conf["paste_shortcut"], focus=focus)
                    except paste.PasteError as exc:
                        # The transcript is on the clipboard and in the history;
                        # a key press that would not land is a warning, not a
                        # failure, and the old clipboard is NOT put back over
                        # the text the user now has to paste by hand.
                        previous = None
                        warning = "\n".join(x for x in (
                            warning,
                            t("Copied, but pasting failed: {error}", error=exc),
                        ) if x)
                        # The row above was written before the paste, so it
                        # has to be told what the paste then did.
                        record = cfg.amend_history(
                            record, cleanup_error=warning) or record
                        written = record
                if previous is not None:
                    # Let the focused application consume the temporary
                    # transcription before putting every old clipboard type
                    # back.
                    time.sleep(0.35)
                    paste.copy_bytes(previous)

            # Delivered, so a restart from here on has nothing to recover.
            if retry is None:
                self._discard(wav_path)
            self.finished.emit(raw, text, warning, speech_language)
            if (conf["dictionary_learning"] and not ask and retry is None
                    and cleaned and not translating and not warning):
                self._learn(raw, text, speech_language)

        except _Closing:
            pass
        except (_Abandoned, api.Aborted):
            self._stopped(wav_path, duration, ask, retry, profile)
        except assistant.Cancelled:
            self.cancelled.emit()
        except (api.ApiError, paste.PasteError, assistant.AssistantError) as exc:
            if not self._deliver(run):
                # The error the stop landed on, or one nobody waits for now.
                self._stopped(wav_path, duration, ask, retry, profile)
                return
            print(f"dikte: {exc}", file=sys.stderr)
            self.failed.emit(self._failure(wav_path, str(exc), duration, ask,
                                           written, retry, profile))
        except Exception as exc:  # never fail silently
            traceback.print_exc()
            if not self._deliver(run):
                self._stopped(wav_path, duration, ask, retry, profile)
                return
            self.failed.emit(self._failure(
                wav_path, t("Unexpected error: {error}", error=exc), duration,
                ask, written, retry, profile))
        finally:
            # A dictation that did not get its transcript into the history
            # leaves its recording alone: when the move to a new name failed,
            # the file where it is now is the only copy of the speech.
            if ask or written is not None:
                self._discard(wav_path)

    @staticmethod
    def _cleanup_stage(profile):
        """The progress line for the cleanup step, naming the profile and the
        language when there is one to name."""
        if profile is not None and profile.translate_to:
            return t("Translating into {language}…", language=t(
                profiles.language_name(profile.translate_to)))
        if profile is not None and profile.shown:
            return t("Cleaning up ({profile})…",
                     profile=profiles.display_name(profile))
        return t("Cleaning up…")

    @staticmethod
    def _mark(record, profile):
        """Write which profile a row was made under, when that is worth
        saying. The name, not the Choice: a retry looks it up again."""
        if profile is not None and profile.shown:
            record["profile"] = profile.name
            if profile.id:
                record["profile_id"] = profile.id
            # Only when it was asked for: "" then means it could not be found
            # out, which is worth saying, and a skipped lookup is not.
            if profile.looked:
                record["program"] = profile.program
            # The keyword that matched, never the title it matched in.
            if profile.site:
                record["site"] = profile.site

    def _learn(self, raw, text, speech_language):
        """Hand a finished dictation to the dictionary. Never at the cost of
        the dictation itself, which has already been delivered."""
        try:
            dictionary.learn(self.conf, raw, text, speech_language)
        except Exception as exc:  # learning is a bonus, not part of the run
            print(f"dikte: could not learn from the dictation: {exc}",
                  file=sys.stderr)

    def _failure(self, wav_path, message, duration, ask, written, retry,
                 profile=None):
        """The message for a failed run, its audio kept and, for a dictation
        that left no row of its own, a failed row the history can retry."""
        if ask or written is not None:
            return self._keeping(wav_path, message)[0]
        if self._closing.is_set():
            return message   # shutting down is what failed it; see close()
        try:
            target = self.conf.transcribe_target()
            # A custom server left to pick its own model has no id to show.
            model = target.model or target.provider
        except Exception:  # the settings themselves may be what failed
            model = ""
        return self._give_up(wav_path, message, duration, model, retry, profile)

    @staticmethod
    def _resolved(profile):
        """A lookup still working out the program in front, handed over by
        app.py so that the main thread never waits on it, becomes its Choice.
        This thread may wait."""
        return profile.result() if hasattr(profile, "result") else profile

    def _stopped(self, wav_path, duration, ask, retry, profile):
        """The end of an abandoned run: its recording in the history."""
        self.stopped_row = None
        if not ask:
            self._give_up(wav_path, t("Stopped."), duration, "", retry, profile,
                          stopped=True)
        self.cancelled.emit()

    def _give_up(self, wav_path, message, duration, model, retry, profile=None,
                 stopped=False):
        """Keep the audio and record the dictation as failed, or as `stopped`,
        so the history shows it with a way to try again. A retry that failed
        once more updates its own row instead of adding another."""
        profile = self._resolved(profile)
        message, kept = self._keeping(wav_path, message)
        if not kept:
            return message
        record = self._failed_row(
            message, duration, model, kept,
            (retry or {}).get("ts") or time.strftime("%Y-%m-%d %H:%M:%S"))
        if stopped:
            record["stopped"] = True
        # A retry is run under the profile it was first spoken under.
        self._mark(record, profile)
        try:
            if retry is None or cfg.replace_history(retry, record) is None:
                cfg.append_history(record)
                cfg.trim_history(self.conf["history_limit"])
        except OSError as exc:
            print(f"dikte: could not record the failure: {exc}", file=sys.stderr)
        else:
            if stopped:
                self.stopped_row = record
        return message

    @staticmethod
    def _failed_row(message, duration, model, kept, ts):
        return {
            "ts": ts,
            "duration": round(duration, 1),
            "model": model,
            "mode": "",
            "failed": True,
            "error": message.splitlines()[0] if message else "",
            "audio": kept,
            "raw": "",
            "text": "",
        }

    def _keeping(self, wav_path, message):
        """Put the failed run's audio somewhere a retry can find it.

        A dictation that died on the way to the model is speech the user cannot
        say again from memory; deleting it because a server was down turns one
        failure into two. Kept regardless of the keep_audio setting, which is
        about the runs that succeeded. The message and the kept path, '' when
        the move failed.
        """
        kept = self._keep(wav_path)
        if not kept:
            return message, ""
        return (message + "\n" + t("The recording was kept: {path}", path=kept),
                kept)

    def _keep(self, wav_path):
        """Move the WAV into the recordings directory; its new path, or ''."""
        try:
            cfg.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            base = time.strftime("%Y%m%d-%H%M%S")
            # Two runs can finish inside the same second; the first one kept
            # must not be overwritten by the second.
            for suffix in ("",) + tuple(f"-{n}" for n in range(1, 100)):
                target = cfg.RECORDINGS_DIR / f"{base}{suffix}.wav"
                if not target.exists():
                    _move(wav_path, target)
                    return str(target)
            return ""
        except OSError as exc:
            print(f"dikte: could not keep the audio: {exc}", file=sys.stderr)
            return ""

    def _discard(self, wav_path):
        if not os.path.exists(wav_path):
            return
        if self.conf["keep_audio"]:
            # A retried recording is already where kept audio lives.
            if os.path.dirname(os.path.realpath(wav_path)) == \
                    os.path.realpath(cfg.RECORDINGS_DIR):
                return
            if self._keep(wav_path):
                return
            # The move failing is no reason to delete what the user asked to
            # keep: the temporary file stays where it is, named in the log.
            print(f"dikte: the audio stays at {wav_path}", file=sys.stderr)
            return
        try:
            os.unlink(wav_path)
        except OSError:
            pass
