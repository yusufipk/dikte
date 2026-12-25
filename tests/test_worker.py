"""The dictation chain end to end, with every outside call faked.

This is the one test that says what a dictation actually does: what gets sent,
what gets pasted, what is written to the history, and what happens to the audio
afterwards. A pull request that reorders any of it shows up here.
"""

import collections
import contextlib
import errno
import io
import os
import threading
import unittest
from unittest import mock

from PyQt6.QtCore import Qt

from dikte import api
from dikte import assistant
from dikte import config as cfg
from dikte import dictionary
from dikte import paste
from dikte import profiles
from dikte import worker
from tests.support import DikteTest, make_wav, posix_only, speech


class ChainBase(DikteTest):
    """One dictation run, every outside call faked; the tests below drive it."""

    def setUp(self):
        super().setUp()
        self.conf = self.config(openai_api_key="sk-test",
                                openrouter_api_key="sk-or-test")
        self.wav = make_wav(self.path("clip.wav"), speech(2.0))
        # The levels a real recording of that length would have handed over.
        self.rms = [0.0005] * 40 + [0.2] * 20

    def run_chain(self, ask=False, paste_override=None, duration=2.0,
                  transcript="uh, book it for Thursday",
                  transcribe_error=None,
                  cleaned="Book it for Thursday.",
                  cleanup_error=None, answer=("Booked.", ""), rms=None,
                  clipboard=b"what was there before", paste_error=None,
                  detected="en", focus=None, retry=None, profile=None):
        pipeline = worker.Pipeline(self.conf)
        done, failures, stages, cancels = [], [], [], []
        pipeline.finished.connect(lambda *args: done.append(args))
        pipeline.failed.connect(failures.append)
        pipeline.stage.connect(stages.append)
        pipeline.cancelled.connect(lambda: cancels.append(True))
        # The waits between retries record themselves instead of running: what
        # the tests pin is the ladder's timing, not the wall clock. The real
        # Event would block on wait() for real, and nothing here cancels.
        sleeps = []
        stop = mock.Mock(spec=threading.Event)
        stop.wait.side_effect = (lambda seconds:
                                 sleeps.append(seconds) or False)
        stop.is_set.return_value = False
        pipeline._stop = stop

        cleanup = (mock.Mock(side_effect=cleanup_error) if cleanup_error
                   else mock.Mock(return_value=cleaned))
        # Auto mode takes the detection path; a fixed language the plain one.
        # Both are mocked so the chain runs either way without a server.
        behavior = {"side_effect": transcribe_error} if transcribe_error \
            else {"return_value": transcript}
        detect_behavior = {"side_effect": transcribe_error} if transcribe_error \
            else {"return_value": (transcript, detected)}
        calls = {}
        # The chain reports its own failures on stderr, which a test run has no
        # use for.
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", **behavior) as tr, \
                mock.patch.object(api, "transcribe_detected",
                                  **detect_behavior) as tdet, \
                mock.patch.object(api, "cleanup", cleanup), \
                mock.patch.object(assistant, "ask", return_value=answer) as ask_call, \
                mock.patch.object(paste, "copy") as copy, \
                mock.patch.object(paste, "copy_bytes") as copy_bytes, \
                mock.patch.object(paste, "press") as press, \
                mock.patch.object(paste, "read_clipboard",
                                  return_value=clipboard) as read_clipboard, \
                mock.patch.object(worker.time, "sleep", lambda seconds: None):
            press.side_effect = paste_error
            calls = {"transcribe": tr, "transcribe_detected": tdet,
                     "cleanup": cleanup, "ask": ask_call,
                     "copy": copy, "copy_bytes": copy_bytes, "press": press,
                     "read_clipboard": read_clipboard}
            pipeline._work(self.wav, duration,
                           self.rms if rms is None else rms, ask, paste_override,
                           focus, retry, profile)
        return {"done": done, "failures": failures, "stages": stages,
                "cancelled": cancels, "sleeps": sleeps, **calls}



class Chain(ChainBase):
    # ---- the ordinary run -------------------------------------------------

    def test_a_dictation_is_transcribed_cleaned_copied_and_pasted(self):
        run = self.run_chain()
        self.assertEqual(run["failures"], [])
        self.assertEqual(run["done"][0],
                         ("uh, book it for Thursday", "Book it for Thursday.",
                          "", "en"))
        run["copy"].assert_called_once_with("Book it for Thursday.")
        run["press"].assert_called_once_with(self.conf["paste_shortcut"],
                                             focus=None)

    def test_the_paste_is_told_where_the_dictation_started(self):
        """Whoever was in front when the recording began is where the keys are
        meant to go, and the press is the only part that can act on it."""
        run = self.run_chain(focus=4242)
        run["press"].assert_called_once_with(self.conf["paste_shortcut"],
                                             focus=4242)

    def test_mai_clean_can_paste_without_a_cleanup_model(self):
        self.conf["transcribe_provider"] = "openrouter"
        self.conf["openrouter_transcribe_model"] = "microsoft/mai-transcribe-2.5"
        self.conf["openrouter_mai_clean"] = True
        self.conf["cleanup_enabled"] = False
        run = self.run_chain(transcript="Book it for Thursday.")
        self.assertTrue(run["transcribe_detected"].call_args.kwargs["mai_clean"])
        run["cleanup"].assert_not_called()
        run["copy"].assert_called_once_with("Book it for Thursday.")
        run["press"].assert_called_once()

    def test_mai_clean_does_not_change_assistant_input(self):
        self.conf["transcribe_provider"] = "openrouter"
        self.conf["openrouter_transcribe_model"] = "microsoft/mai-transcribe-2"
        self.conf["openrouter_mai_clean"] = True
        run = self.run_chain(ask=True)
        self.assertFalse(run["transcribe_detected"].call_args.kwargs["mai_clean"])

    def test_the_stages_are_named_as_they_happen(self):
        run = self.run_chain()
        self.assertEqual(run["stages"][:2], ["Transcribing…", "Cleaning up…"])

    def test_cleanup_switched_off_pastes_what_was_heard(self):
        self.conf["cleanup_enabled"] = False
        run = self.run_chain()
        run["cleanup"].assert_not_called()
        run["copy"].assert_called_once_with("uh, book it for Thursday")

    def test_auto_paste_switched_off_only_copies(self):
        self.conf["auto_paste"] = False
        self.conf["restore_clipboard"] = True
        run = self.run_chain()
        run["copy"].assert_called_once()
        run["press"].assert_not_called()
        run["read_clipboard"].assert_not_called()

    def test_a_run_asked_for_from_a_terminal_pastes_nowhere(self):
        """The text comes back down the socket; the focused window is nobody's."""
        run = self.run_chain(paste_override=False)
        run["press"].assert_not_called()
        run["copy"].assert_called_once()

    def test_the_clipboard_is_put_back_afterwards(self):
        self.conf["restore_clipboard"] = True
        run = self.run_chain()
        run["copy_bytes"].assert_called_once_with(b"what was there before")

    def test_nothing_is_put_back_when_the_setting_is_off(self):
        self.conf["restore_clipboard"] = False
        run = self.run_chain()
        run["copy_bytes"].assert_not_called()

    def test_a_failed_keypress_leaves_the_transcript_on_the_clipboard(self):
        """The press failing is a warning, not a lost dictation: restoring the
        old clipboard over the text would leave nothing to paste by hand."""
        self.conf["restore_clipboard"] = True
        run = self.run_chain(paste_error=paste.PasteError("not trusted"))
        self.assertEqual(run["failures"], [])
        raw, text, warning, _lang = run["done"][0]
        self.assertIn("not trusted", warning)
        run["copy_bytes"].assert_not_called()

    def test_a_failed_keypress_still_reaches_the_history(self):
        self.run_chain(paste_error=paste.PasteError("not trusted"))
        rows = cfg.read_history()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "Book it for Thursday.")
        # The row goes in before the paste is attempted, so the paste failing
        # has to be written back into it: the record tells the whole truth.
        self.assertIn("not trusted", rows[0]["cleanup_error"])

    def test_a_failed_transcription_keeps_the_audio(self):
        """Speech the user cannot repeat from memory must survive the failure."""
        run = self.run_chain(transcribe_error=api.ApiError("server down"))
        self.assertIn("server down", run["failures"][0])
        self.assertIn("kept", run["failures"][0])
        kept = list(cfg.RECORDINGS_DIR.glob("*.wav"))
        self.assertEqual(len(kept), 1)
        self.assertFalse(os.path.exists(self.wav))

    # ---- a failed dictation in the history ----------------------------------

    def test_a_failed_dictation_is_listed_with_its_recording(self):
        """The history shows the failure and where its audio went, so it can
        be tried again from there."""
        self.run_chain(transcribe_error=api.ApiError("server down"))
        row, = cfg.read_history()
        self.assertTrue(row["failed"])
        self.assertEqual(row["error"], "server down")
        self.assertEqual(row["text"], "")
        self.assertEqual(row["duration"], 2.0)
        self.assertEqual(row["audio"],
                         str(next(cfg.RECORDINGS_DIR.glob("*.wav"))))

    def test_a_failed_command_leaves_no_retry_row(self):
        self.run_chain(ask=True, transcribe_error=api.ApiError("server down"))
        self.assertEqual(cfg.read_history(), [])

    def test_a_failure_after_the_row_was_written_adds_no_second_row(self):
        """The clipboard refusing a finished transcript is not a failed
        dictation: the transcript is already in the history."""
        with mock.patch.object(paste, "copy",
                               side_effect=paste.PasteError("no wl-copy")):
            self.conf["language"] = "tr"
            pipeline = worker.Pipeline(self.conf)
            with contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(api, "transcribe", return_value="hello"), \
                    mock.patch.object(api, "cleanup", return_value="Hello."), \
                    mock.patch.object(paste, "read_clipboard", return_value=None):
                pipeline._work(self.wav, 2.0, self.rms, False, None)
        row, = cfg.read_history()
        self.assertEqual(row["text"], "Hello.")
        self.assertNotIn("failed", row)

    def test_a_retry_puts_the_transcript_in_the_failed_rows_place(self):
        self.run_chain(transcribe_error=api.ApiError("server down"))
        failed, = cfg.read_history()
        self.wav = failed["audio"]
        run = self.run_chain(retry=failed, paste_override=False, rms=[])
        self.assertEqual(run["failures"], [])
        row, = cfg.read_history()
        self.assertEqual(row["text"], "Book it for Thursday.")
        self.assertEqual(row["ts"], failed["ts"])
        self.assertNotIn("failed", row)
        run["copy"].assert_called_once_with("Book it for Thursday.")
        run["press"].assert_not_called()
        # Done with, so gone, like any other dictation's recording.
        self.assertEqual(list(cfg.RECORDINGS_DIR.glob("*.wav")), [])

    def test_a_retry_that_fails_again_updates_its_row(self):
        self.run_chain(transcribe_error=api.ApiError("server down"))
        failed, = cfg.read_history()
        self.wav = failed["audio"]
        run = self.run_chain(retry=failed, rms=[],
                             transcribe_error=api.ApiError("still down", 402))
        self.assertIn("still down", run["failures"][0])
        row, = cfg.read_history()
        self.assertEqual(row["error"], "still down")
        self.assertTrue(os.path.isfile(row["audio"]))
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.glob("*.wav"))), 1)

    def test_a_retry_whose_recording_cannot_be_moved_keeps_it(self):
        """The kept file is the only copy of the speech: a retry that fails
        and cannot move it must not delete it on the way out."""
        self.run_chain(transcribe_error=api.ApiError("server down"))
        failed, = cfg.read_history()
        self.wav = failed["audio"]
        with mock.patch.object(worker, "_move", side_effect=OSError("full")):
            self.run_chain(retry=failed, rms=[],
                           transcribe_error=api.ApiError("still down", 402))
        self.assertTrue(os.path.isfile(failed["audio"]))

    def test_a_retried_recording_stays_put_when_audio_is_kept(self):
        self.run_chain(transcribe_error=api.ApiError("server down"))
        failed, = cfg.read_history()
        self.conf["keep_audio"] = True
        self.wav = failed["audio"]
        self.run_chain(retry=failed, rms=[])
        self.assertEqual(list(cfg.RECORDINGS_DIR.glob("*.wav")),
                         [cfg.RECORDINGS_DIR / os.path.basename(failed["audio"])])

    def test_a_retry_whose_recording_is_gone_says_so(self):
        failed = {"ts": "x", "failed": True, "audio": str(self.path("gone.wav"))}
        cfg.append_history(failed)
        self.wav = failed["audio"]
        run = self.run_chain(retry=failed, rms=[])
        self.assertIn("no longer there", run["failures"][0])
        run["transcribe_detected"].assert_not_called()
        self.assertEqual(cfg.read_history(), [failed])

    # ---- the retry ladder ---------------------------------------------------

    def test_a_rate_limited_dictation_is_asked_again_and_survives(self):
        """A 429 is the service having a busy minute, not the run being wrong:
        the request is asked again and the dictation lands as usual."""
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429),
            ("uh, book it for Thursday", "en")])
        self.assertEqual(run["failures"], [])
        self.assertEqual(run["transcribe_detected"].call_count, 2)
        self.assertEqual(run["sleeps"], [10])
        self.assertTrue(any("Retrying in 10 s (2/5)" in s for s in run["stages"]))
        self.assertEqual(run["done"][0],
                         ("uh, book it for Thursday", "Book it for Thursday.",
                          "", "en"))

    def test_every_try_shares_what_was_already_heard(self):
        """A dictation sent in pieces keeps the finished ones across the ladder."""
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429),
            api.ApiError("rate limited", 429),
            ("uh, book it for Thursday", "en")])
        heards = [c.kwargs["heard"]
                  for c in run["transcribe_detected"].call_args_list]
        self.assertEqual(len(heards), 3)
        self.assertIsInstance(heards[0], api.Heard)
        self.assertTrue(all(h is heards[0] for h in heards))

    def test_a_fixed_language_shares_it_too(self):
        self.conf["language"] = "tr"
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429), "uh, book it for Thursday"])
        first, second = run["transcribe"].call_args_list
        self.assertIsInstance(first.kwargs["heard"], api.Heard)
        self.assertIs(first.kwargs["heard"], second.kwargs["heard"])

    def test_the_retry_waits_grow_between_attempts(self):
        """The ladder starts short and grows, and the line the user is watching
        always names the failure and comes back to the stage afterwards."""
        pipeline = worker.Pipeline(self.conf)
        sleeps, stages = [], []
        pipeline.stage.connect(stages.append)
        stop = mock.Mock(spec=threading.Event)
        stop.wait.side_effect = (lambda seconds:
                                 sleeps.append(seconds) or False)
        stop.is_set.return_value = False
        pipeline._stop = stop
        calls = []

        def call():
            calls.append(1)
            if len(calls) < 3:
                raise api.ApiError("rate limited", 429)
            return "transcript"

        self.assertEqual(pipeline._transcribe(call, "Transcribing…"),
                         "transcript")
        self.assertEqual(calls, [1, 1, 1])
        self.assertEqual(sleeps, [10, 30])
        self.assertEqual(stages, [
            "rate limited Retrying in 10 s (2/5)…", "Transcribing…",
            "rate limited Retrying in 30 s (3/5)…", "Transcribing…"])

    def test_the_ladder_gives_up_after_its_last_wait(self):
        """Every rung spent, the run fails as before and the audio is kept."""
        run = self.run_chain(
            transcribe_error=[api.ApiError("rate limited", 429)] * 5)
        self.assertEqual(run["transcribe_detected"].call_count, 5)
        self.assertEqual(run["sleeps"], [10, 30, 60, 120])
        self.assertTrue(any("Retrying in 120 s (5/5)" in s for s in run["stages"]))
        self.assertIn("rate limited", run["failures"][0])
        self.assertIn("kept", run["failures"][0])
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.glob("*.wav"))), 1)

    def test_a_stop_landing_mid_wait_ends_the_run_with_its_reason(self):
        """Cancelling during a wait fails the run with the error it was
        waiting out, audio kept one level up, rather than asking once more."""
        pipeline = worker.Pipeline(self.conf)
        stop = mock.Mock(spec=threading.Event)
        stop.wait.return_value = True  # cancel arrived during the wait
        stop.is_set.return_value = False
        pipeline._stop = stop
        calls = []

        def call():
            calls.append(1)
            raise api.ApiError("rate limited", 429)

        with self.assertRaises(api.ApiError):
            pipeline._transcribe(call, "Transcribing…")
        self.assertEqual(calls, [1])

    # ---- the backup model ---------------------------------------------------

    def backed_up(self):
        self.conf["transcribe_provider"] = "openrouter"
        self.conf["openrouter_backup_model"] = "deepgram/nova-3"

    def test_a_rate_limited_dictation_goes_to_the_backup_model_at_once(self):
        """No wait: the second model is asked the moment the first refuses,
        and the history names the one that answered."""
        self.backed_up()
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429),
            ("uh, book it for Thursday", "en")])
        self.assertEqual(run["failures"], [])
        self.assertEqual(run["sleeps"], [])
        first, second = run["transcribe_detected"].call_args_list
        self.assertEqual(first.args[0].model, "openai/gpt-4o-transcribe")
        self.assertEqual(second.args[0].model, "deepgram/nova-3")
        self.assertIs(first.kwargs["heard"], second.kwargs["heard"])
        self.assertIn("Trying deepgram/nova-3…", run["stages"])
        self.assertEqual(cfg.read_history()[-1]["model"], "deepgram/nova-3")

    def test_both_models_refusing_waits_and_asks_both_again(self):
        self.backed_up()
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429), api.ApiError("busy", 503),
            ("uh, book it for Thursday", "en")])
        self.assertEqual(run["sleeps"], [10])
        self.assertEqual(
            [c.args[0].model for c in run["transcribe_detected"].call_args_list],
            ["openai/gpt-4o-transcribe", "deepgram/nova-3",
             "openai/gpt-4o-transcribe"])
        self.assertEqual(cfg.read_history()[-1]["model"],
                         "openai/gpt-4o-transcribe")

    def test_a_backup_that_cannot_work_is_asked_once(self):
        """A model id that does not exist is as wrong on the next rung."""
        self.backed_up()
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429), api.ApiError("no such model", 404),
            api.ApiError("rate limited", 429),
            ("uh, book it for Thursday", "en")])
        self.assertEqual(
            [c.args[0].model for c in run["transcribe_detected"].call_args_list],
            ["openai/gpt-4o-transcribe", "deepgram/nova-3",
             "openai/gpt-4o-transcribe", "openai/gpt-4o-transcribe"])
        self.assertEqual(run["sleeps"], [10, 30])

    def test_the_last_rung_fails_with_the_first_models_reason(self):
        self.backed_up()
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429), api.ApiError("busy", 503)] * 5)
        self.assertEqual(run["transcribe_detected"].call_count, 10)
        self.assertIn("rate limited", run["failures"][0])

    def test_a_fixed_language_goes_to_the_backup_too(self):
        self.backed_up()
        self.conf["language"] = "tr"
        run = self.run_chain(transcribe_error=[
            api.ApiError("rate limited", 429), "uh, book it for Thursday"])
        self.assertEqual(run["failures"], [])
        self.assertEqual(run["sleeps"], [])
        self.assertEqual(run["transcribe"].call_args_list[1].args[0].model,
                         "deepgram/nova-3")
        self.assertEqual(run["done"][0][0], "uh, book it for Thursday")

    def test_a_stopped_run_does_not_ask_the_backup(self):
        pipeline = worker.Pipeline(self.conf)
        stop = mock.Mock(spec=threading.Event)
        stop.is_set.return_value = True
        stop.wait.return_value = True
        pipeline._stop = stop
        backup = mock.Mock()

        def call():
            raise api.ApiError("rate limited", 429)

        with self.assertRaises(api.ApiError):
            pipeline._transcribe(call, "Transcribing…", backup, "Trying…")
        backup.assert_not_called()

    def test_a_rejected_key_never_reaches_the_backup(self):
        self.backed_up()
        run = self.run_chain(transcribe_error=api.ApiError("no credit", 402))
        self.assertEqual(run["transcribe_detected"].call_count, 1)

    def test_a_failure_the_ladder_cannot_fix_is_not_retried(self):
        """A rejected key is just as wrong the second time: no wait, no retry."""
        run = self.run_chain(transcribe_error=api.ApiError("no credit", 402))
        self.assertEqual(run["transcribe_detected"].call_count, 1)
        self.assertEqual(run["sleeps"], [])

    def test_two_failures_in_one_second_keep_both_recordings(self):
        self.run_chain(transcribe_error=api.ApiError("down"))
        self.wav = make_wav(self.path("clip2.wav"), speech(2.0))
        with mock.patch.object(worker.time, "strftime",
                               return_value="20260820-120000"):
            self.run_chain(transcribe_error=api.ApiError("down"))
            self.wav = make_wav(self.path("clip3.wav"), speech(2.0))
            self.run_chain(transcribe_error=api.ApiError("down"))
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.glob("*.wav"))), 3)

    def test_the_history_row_says_whether_cleanup_actually_ran(self):
        """The ask path cleans under its own setting; the record follows the
        run, not the dictation gate."""
        self.conf["cleanup_enabled"] = False
        self.conf["assistant_cleanup"] = True
        self.run_chain(ask=True)
        row = cfg.read_history()[0]
        self.assertNotEqual(row["cleanup_model"], "")
        cfg.clear_history()
        self.conf["cleanup_enabled"] = True
        self.conf["assistant_cleanup"] = False
        self.run_chain(ask=True)
        self.assertEqual(cfg.read_history()[0]["cleanup_model"], "")

    def test_the_transcription_is_told_the_language_and_the_glossary(self):
        self.conf["language"] = "tr"
        self.conf["transcribe_prompt"] = "Paraşüt"
        run = self.run_chain()
        self.assertEqual(run["transcribe"].call_args.kwargs["language"], "tr")
        self.assertEqual(run["transcribe"].call_args.kwargs["prompt"], "Paraşüt")

    def test_auto_mode_asks_for_the_detected_language_and_records_it(self):
        run = self.run_chain(detected="tr")
        told = run["transcribe_detected"].call_args.kwargs
        self.assertEqual(told["language"], "auto")
        self.assertEqual(cfg.read_history()[0]["speech_language"], "tr")
        self.assertEqual(run["done"][0][3], "tr")
        run["transcribe"].assert_not_called()

    def test_the_detected_language_is_told_to_the_cleanup_prompt(self):
        # The mock stands in for api.cleanup, which the cleanup module calls
        # with (text, key, model, system_prompt, …); the prompt is the fourth.
        self.conf["transcribe_prompt"] = "Paraşüt"
        run = self.run_chain(detected="tr")
        prompt = run["cleanup"].call_args.args[3]
        # Turkish was detected, so the Turkish glossary rule is appended.
        self.assertIn("KONUŞMACININ KULLANDIĞI İSİM VE TERİMLER", prompt)

    def test_a_fixed_language_needs_no_detection(self):
        self.conf["language"] = "en"
        run = self.run_chain()
        run["transcribe"].assert_called_once()
        run["transcribe_detected"].assert_not_called()
        self.assertEqual(cfg.read_history()[0]["speech_language"], "en")

    # ---- silence and stock phrases ----------------------------------------

    def test_room_tone_costs_no_api_call(self):
        run = self.run_chain(rms=[0.00001] * 60)
        run["transcribe_detected"].assert_not_called()
        self.assertIn("No speech", run["failures"][0])

    def test_the_silence_check_can_be_switched_off(self):
        self.conf["skip_silent"] = False
        run = self.run_chain(rms=[0.00001] * 60)
        run["transcribe_detected"].assert_called_once()

    def test_a_stock_phrase_from_a_short_clip_is_thrown_away(self):
        run = self.run_chain(duration=2.0, transcript="Altyazı M.K.")
        self.assertIn("stock phrase", run["failures"][0])
        run["copy"].assert_not_called()

    def test_the_hallucination_filter_can_be_switched_off(self):
        self.conf["filter_hallucinations"] = False
        run = self.run_chain(duration=2.0, transcript="Altyazı M.K.")
        run["copy"].assert_called_once()

    # ---- when something goes wrong ----------------------------------------

    def test_a_failed_cleanup_still_pastes_the_transcript(self):
        run = self.run_chain(cleanup_error=api.ApiError("rate limited"))
        _raw, text, warning, _lang = run["done"][0]
        self.assertEqual(text, "uh, book it for Thursday")
        self.assertIn("rate limited", warning)
        run["copy"].assert_called_once_with("uh, book it for Thursday")

    def test_an_unmarked_answer_from_haiku_keeps_the_dictated_question(self):
        self.conf["cleanup_provider"] = "custom"
        self.conf["custom_base_url"] = "https://example.test/v1"
        self.conf["cleanup_custom_model"] = "claude-haiku-5-5"
        raw = "iki artı iki kaç sadece sonucu yaz"
        reply = {"choices": [{"message": {"content": "4"}}]}
        with mock.patch.object(api, "transcribe_detected", return_value=(raw, "tr")), \
                mock.patch.object(api, "_request", return_value=reply), \
                mock.patch.object(paste, "copy") as copy, \
                contextlib.redirect_stderr(io.StringIO()):
            worker.Pipeline(self.conf)._work(self.wav, 2.0, self.rms, False, False)
        copy.assert_called_once_with(raw)
        row = cfg.read_history()[0]
        self.assertEqual(row["text"], raw)
        self.assertTrue(row["cleanup_error"])

    def test_only_the_assistant_answers_a_spoken_question(self):
        self.conf["assistant_cleanup"] = True
        self.conf["cleanup_model"] = "anthropic/claude-haiku-5.5"
        raw = "what is two plus two"
        reply = {"choices": [{"message": {"content": "4"}}]}
        with mock.patch.object(api, "transcribe_detected", return_value=(raw, "en")), \
                mock.patch.object(api, "_request", return_value=reply), \
                mock.patch.object(assistant, "ask", return_value=("Four.", "")) as ask, \
                mock.patch.object(paste, "copy") as copy, \
                contextlib.redirect_stderr(io.StringIO()):
            worker.Pipeline(self.conf)._work(self.wav, 2.0, self.rms, True, False)
        self.assertEqual(ask.call_args.args[0], raw)
        copy.assert_called_once_with("Four.")

    def test_a_failed_cleanup_is_never_silent(self):
        """A rejected key would otherwise look like dictation that works."""
        run = self.run_chain(cleanup_error=api.ApiError("bad key"))
        self.assertTrue(run["done"][0][2])
        self.assertEqual(cfg.read_history()[0]["cleanup_error"], "bad key")

    def test_a_failed_transcription_ends_the_run(self):
        # This path mocks api.transcribe, so it wants
        # the plain (fixed-language) transcription.
        self.conf["language"] = "tr"
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe",
                               side_effect=api.ApiError("no credit")), \
                mock.patch.object(paste, "copy") as copy:
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("no credit", failures[0])
        copy.assert_not_called()

    def test_a_clipboard_that_will_not_take_it(self):
        # This path mocks api.transcribe, so it wants
        # the plain (fixed-language) transcription.
        self.conf["language"] = "tr"
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(api, "cleanup", return_value="Hello."), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "copy",
                                  side_effect=paste.PasteError("no wl-copy")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("wl-copy", failures[0])

    def test_an_unexpected_error_is_reported_rather_than_swallowed(self):
        # This path mocks api.transcribe, so it wants
        # the plain (fixed-language) transcription.
        self.conf["language"] = "tr"
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", side_effect=ValueError("oh dear")), \
                mock.patch("traceback.print_exc"):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("oh dear", failures[0])

    # ---- handing it to an agent -------------------------------------------

    def test_a_command_goes_to_the_agent_and_the_answer_comes_back(self):
        run = self.run_chain(ask=True)
        run["ask"].assert_called_once()
        self.assertEqual(run["ask"].call_args.args[0], "uh, book it for Thursday")
        run["copy"].assert_called_once_with("Booked.")

    def test_a_command_is_not_cleaned_up_first_by_default(self):
        """The agent reads through the filler words without help."""
        run = self.run_chain(ask=True)
        run["cleanup"].assert_not_called()

    def test_a_command_can_be_cleaned_up_if_you_want(self):
        self.conf["assistant_cleanup"] = True
        run = self.run_chain(ask=True)
        run["cleanup"].assert_called_once()
        self.assertEqual(run["ask"].call_args.args[0], "Book it for Thursday.")

    def test_a_denied_tool_arrives_beside_the_answer(self):
        run = self.run_chain(ask=True, answer=("Booked.", "It could not use: Bash"))
        self.assertIn("Bash", run["done"][0][2])

    def test_the_agent_has_its_own_paste_setting(self):
        self.conf["assistant_paste"] = False
        run = self.run_chain(ask=True)
        run["press"].assert_not_called()

    def test_a_command_that_was_cancelled(self):
        # This path mocks api.transcribe, so it wants
        # the plain (fixed-language) transcription.
        self.conf["language"] = "tr"
        pipeline = worker.Pipeline(self.conf)
        cancels = []
        pipeline.cancelled.connect(lambda: cancels.append(True))
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(assistant, "ask", side_effect=assistant.Cancelled):
            pipeline._work(self.wav, 2.0, self.rms, True, None)
        self.assertEqual(cancels, [True])

    def test_an_agent_that_is_not_installed(self):
        # This path mocks api.transcribe, so it wants
        # the plain (fixed-language) transcription.
        self.conf["language"] = "tr"
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(assistant, "ask",
                                  side_effect=assistant.AssistantError("no claude")):
            pipeline._work(self.wav, 2.0, self.rms, True, None)
        self.assertIn("no claude", failures[0])

    # ---- what is left behind ----------------------------------------------

    def test_the_run_is_written_to_the_history(self):
        self.run_chain()
        row = cfg.read_history()[0]
        self.assertEqual(row["raw"], "uh, book it for Thursday")
        self.assertEqual(row["text"], "Book it for Thursday.")
        self.assertEqual(row["duration"], 2.0)
        self.assertEqual(row["model"], self.conf.transcribe_target().model)
        self.assertEqual(row["mode"], "")

    def test_a_command_is_recorded_as_one(self):
        self.run_chain(ask=True)
        row = cfg.read_history()[0]
        self.assertEqual(row["mode"], "ask")
        self.assertEqual(row["question"], "uh, book it for Thursday")
        self.assertEqual(row["text"], "Booked.")

    def test_the_history_is_kept_to_its_limit(self):
        self.conf["history_limit"] = 2
        for _ in range(4):
            self.wav = make_wav(self.path("clip.wav"), speech(2.0))
            self.run_chain()
        self.assertEqual(len(cfg.read_history()), 2)

    def test_the_recording_is_deleted_when_it_is_done_with(self):
        self.run_chain()
        self.assertFalse(os.path.exists(self.wav))

    def test_the_recording_is_kept_when_the_setting_says_so(self):
        self.conf["keep_audio"] = True
        self.run_chain()
        self.assertFalse(os.path.exists(self.wav))
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.iterdir())), 1)

    def test_the_recording_goes_even_when_the_run_failed(self):
        self.run_chain(rms=[0.00001] * 60)
        self.assertFalse(os.path.exists(self.wav))


class Busy(DikteTest):
    def test_one_recording_is_retried_once_at_a_time(self):
        pipeline = worker.Pipeline(self.config())
        gate = threading.Event()
        pipeline._work = lambda *job: gate.wait(5)
        row = {"failed": True, "audio": "/kept.wav"}
        self.assertIsNone(pipeline.run("/kept.wav", 1.0, retry=row))
        self.assertIs(pipeline.run("/kept.wav", 1.0, retry=row), False)
        gate.set()
        pipeline._thread.join(5)
        self.assertIsNone(pipeline.run("/kept.wav", 1.0, retry=row))
        pipeline._thread.join(5)

    def test_a_second_run_while_one_is_going_waits_its_turn(self):
        """The microphone is free while a transcript is being cleaned up, so
        the next dictation can already have been spoken by then. It has to run
        once the first is done, in the order they were spoken, on one thread."""
        pipeline = worker.Pipeline(self.config())
        order = []
        started, gate = threading.Event(), threading.Event()

        def work(wav_path, *_rest):
            order.append(wav_path)
            started.set()
            if wav_path == "first.wav":
                gate.wait(5)

        with mock.patch.object(pipeline, "_work", side_effect=work):
            pipeline.run("first.wav", 1.0)
            self.assertTrue(started.wait(5))
            pipeline.run("second.wav", 1.0)
            # Held, not dropped and not running beside the first.
            self.assertEqual(order, ["first.wav"])
            gate.set()
            pipeline._thread.join(5)
        self.assertEqual(order, ["first.wav", "second.wav"])

    def test_a_run_arriving_after_the_queue_drained(self):
        """The worker thread ends with the queue; the next run brings one."""
        pipeline = worker.Pipeline(self.config())
        order = []
        with mock.patch.object(pipeline, "_work",
                               side_effect=lambda wav, *rest: order.append(wav)):
            pipeline.run("first.wav", 1.0)
            pipeline._thread.join(5)
            pipeline.run("second.wav", 1.0)
            pipeline._thread.join(5)
        self.assertEqual(order, ["first.wav", "second.wav"])

    def test_the_chunk_length_matches_the_level_meter(self):
        """The silence thresholds are read in seconds, so the two must agree."""
        self.assertAlmostEqual(worker.CHUNK_SECONDS, 1024 / 16000)


class ProfileChain(ChainBase):
    """A dictation under a writing profile: the prompt it gets, what a
    translation does to the paste and the history, and what learning reads."""

    def profiled(self, **values):
        for key, value in values.items():
            self.conf[key] = value
        return profiles.choose(self.conf, "thunderbird", looked=True)

    def test_the_profile_shapes_the_prompt_and_is_named_in_the_history(self):
        choice = self.profiled(profiles=[{"name": "Email", "apps": ["thunderbird"],
                                          "style": {"formality": "formal"}}])
        run = self.run_chain(profile=choice)
        self.assertIn("formal register", run["cleanup"].call_args.args[3])
        self.assertIn("Cleaning up (Email)…", run["stages"])
        row = cfg.read_history()[0]
        self.assertEqual((row["profile"], row["program"]), ("Email", "thunderbird"))

    def test_the_agent_is_never_shaped_by_a_profile(self):
        self.conf["assistant_cleanup"] = True
        choice = self.profiled(profile_default={"style": {"formality": "formal"},
                                                "translate_to": "de"})
        run = self.run_chain(ask=True, profile=choice)
        self.assertNotIn("WRITING STYLE", run["cleanup"].call_args.args[3])
        self.assertNotIn("translate_to", cfg.read_history()[0])

    def test_a_lookup_is_resolved_on_the_dictation_thread(self):
        """app.py hands over the lookup itself; the main thread never waits."""
        choice = self.profiled(profiles=[{"name": "Email", "apps": ["thunderbird"]}])
        lookup = mock.Mock()
        lookup.result.return_value = choice
        self.run_chain(profile=lookup)
        lookup.result.assert_called_once_with()
        self.assertEqual(cfg.read_history()[0]["profile"], "Email")

    def test_the_lookup_is_awaited_after_transcription(self):
        """Transcription needs no profile, so its round trip covers the wait."""
        choice = self.profiled(profiles=[{"name": "Email", "apps": ["thunderbird"]}])
        order = []
        lookup = mock.Mock()
        lookup.result.side_effect = lambda: order.append("profile") or choice
        with mock.patch.object(api, "transcribe_detected",
                               side_effect=lambda *a, **k: order.append("heard")
                               or ("uh, hi", "en")):
            pipeline = worker.Pipeline(self.conf)
            with mock.patch.object(api, "cleanup", return_value="Hi."), \
                    mock.patch.object(paste, "copy"), mock.patch.object(paste, "press"), \
                    contextlib.redirect_stderr(io.StringIO()):
                pipeline._work(self.wav, 2.0, self.rms, False, None, None, None, profile=lookup)
        self.assertEqual(order, ["heard", "profile"])

    def test_a_failure_before_cleanup_still_resolves_the_profile(self):
        choice = self.profiled(profiles=[{"name": "Email", "apps": ["thunderbird"]}])
        lookup = mock.Mock()
        lookup.result.return_value = choice
        self.run_chain(profile=lookup, transcribe_error=api.ApiError("bad key"))
        self.assertEqual(cfg.read_history()[0]["profile"], "Email")

    def test_a_skipped_lookup_names_no_program(self):
        self.conf["profiles"] = [{"name": "Email", "apps": []}]
        self.run_chain(profile=profiles.choose(self.conf, ""))
        row = cfg.read_history()[0]
        self.assertEqual(row["profile"], "")
        self.assertNotIn("program", row)

    def test_without_profiles_the_row_is_the_row_it_always_was(self):
        self.run_chain(profile=profiles.choose(self.conf, "firefox"))
        row = cfg.read_history()[0]
        for key in ("profile", "program", "translate_to", "translated"):
            self.assertNotIn(key, row)

    def test_a_translation_keeps_the_original_beside_it(self):
        choice = self.profiled(profile_default={"translate_to": "de"})
        run = self.run_chain(profile=choice, cleaned="Buch es für Donnerstag.")
        self.assertIn("Translating into German…", run["stages"])
        self.assertIn("German", run["cleanup"].call_args.args[3])
        run["press"].assert_called_once()
        row = cfg.read_history()[0]
        self.assertEqual(row["raw"], "uh, book it for Thursday")
        self.assertEqual(row["text"], "Buch es für Donnerstag.")
        self.assertEqual((row["translate_to"], row["translated"]), ("de", True))

    def test_a_failed_translation_copies_the_original_and_pastes_nothing(self):
        choice = self.profiled(profile_default={"translate_to": "de"})
        run = self.run_chain(profile=choice,
                             cleanup_error=api.ApiError("The model is down."))
        run["copy"].assert_called_once_with("uh, book it for Thursday")
        run["press"].assert_not_called()
        raw, text, warning, _ = run["done"][0]
        self.assertEqual(text, raw)
        self.assertIn("Translation failed", warning)
        self.assertIn("The model is down.", warning)
        row = cfg.read_history()[0]
        self.assertIs(row["translated"], False)

    def test_translation_runs_even_with_cleanup_off(self):
        self.conf["cleanup_enabled"] = False
        choice = self.profiled(profile_default={"translate_to": "fr"})
        run = self.run_chain(profile=choice, cleaned="Réserve-le pour jeudi.")
        self.assertTrue(run["cleanup"].call_args.args[3].startswith(
            "You translate dictation transcripts"))
        run["copy"].assert_called_once_with("Réserve-le pour jeudi.")

    def test_a_queued_recording_keeps_the_profile_it_was_started_with(self):
        pipeline = worker.Pipeline(self.config())
        seen = []
        choice = self.profiled(profile_default={"translate_to": "de"})
        with mock.patch.object(pipeline, "_work",
                               side_effect=lambda *job: seen.append(job[-2])):
            pipeline.run("first.wav", 1.0, profile=choice)
            pipeline._thread.join(5)
        self.assertEqual(seen, [choice])

    def test_a_failed_row_remembers_its_profile_for_the_retry(self):
        choice = self.profiled(profiles=[{"name": "Email", "apps": ["thunderbird"]}])
        self.run_chain(profile=choice, transcribe_error=api.ApiError("bad key"))
        row = cfg.read_history()[0]
        self.assertTrue(row["failed"])
        self.assertEqual((row["profile"], row["program"]), ("Email", "thunderbird"))
        self.assertTrue(row["profile_id"])
        # The retry runs under the same profile, into the same program.
        again = profiles.again(self.conf, row)
        self.assertEqual((again.name, again.program), ("Email", "thunderbird"))


class DictionaryLearningChain(ChainBase):
    """What the dictionary may learn from, and what it may not."""
    said = "we shipped it to OpenFrame today"
    cleaned = "We shipped it to OpenFrame today."

    def three(self, **kwargs):
        for _ in range(3):
            self.run_chain(transcript=self.said, cleaned=self.cleaned, **kwargs)
        return [r["term"] for r in dictionary.records(self.conf)]

    def test_off_by_default(self):
        self.assertEqual(self.three(), [])

    def test_on_it_learns_from_ordinary_dictations(self):
        self.conf["dictionary_learning"] = True
        self.assertEqual(self.three(), ["OpenFrame"])

    def test_never_from_the_agent_a_warning_or_a_translation(self):
        self.conf["dictionary_learning"] = True
        self.conf["assistant_cleanup"] = True
        self.assertEqual(self.three(ask=True), [])
        self.assertEqual(self.three(paste_error=paste.PasteError("no")), [])
        choice = profiles.snapshot(self.conf, None)._replace(translate_to="de")
        self.assertEqual(self.three(profile=choice), [])

    def test_never_from_an_uncleaned_transcript(self):
        self.conf["dictionary_learning"] = True
        self.conf["cleanup_enabled"] = False
        self.assertEqual(self.three(), [])


class RetriesAnswerNoWaiter(DikteTest):
    """A retry started from the history shares the dictation queue, but a
    terminal waiting on its own dictation must be answered with that one."""

    def setUp(self):
        super().setUp()
        from dikte import app as dikte_module

        class Bare:
            """As much of the application as the two methods touch."""

            state = "idle"
            settings_window = None
            _transcripts_pending = 0
            retry_dictation = dikte_module.Dikte.retry_dictation
            recover_dictations = dikte_module.Dikte.recover_dictations
            _transcript_settled = dikte_module.Dikte._transcript_settled

            def __init__(self):
                self._queued_retries = collections.deque()
                self.answered, self.homes = [], []
                self.pipeline = mock.Mock()
                self.pipeline.run.return_value = None

            def _set_state(self, state):
                self.state = state

            def _settle(self, _kind, payload):
                self.answered.append(payload)

            def _home_settled(self, _kind, payload):
                self.homes.append(payload)

        self.app = Bare()

    def test_what_a_restart_cut_short_is_finished_without_pasting(self):
        row = {"audio": "/kept.wav", "duration": 1}
        self.app.pipeline.recover.return_value = [row]
        self.app.conf = mock.Mock()
        self.app.conf.transcribe_ready.return_value = True
        self.app.recover_dictations()
        call = self.app.pipeline.run.call_args
        self.assertEqual(call.args[0], "/kept.wav")
        self.assertIs(call.kwargs["paste"], False)
        self.assertEqual(call.kwargs["retry"], row)

    def test_with_no_way_to_transcribe_the_rows_are_only_kept(self):
        self.app.pipeline.recover.return_value = [{"audio": "/kept.wav"}]
        self.app.conf = mock.Mock()
        self.app.conf.transcribe_ready.return_value = False
        self.app.recover_dictations()
        self.app.pipeline.run.assert_not_called()

    def test_a_dictation_ahead_of_a_retry_is_answered_with_its_own_text(self):
        self.app._transcripts_pending += 1
        self.app._queued_retries.append(False)
        self.app.retry_dictation({"audio": "/kept.wav", "duration": 1})
        self.app._transcript_settled({"text": "mine"})
        self.assertEqual(self.app.answered, [{"text": "mine"}])
        self.app._transcript_settled({"text": "retried"})
        self.assertEqual(self.app.answered, [{"text": "mine"}])
        self.assertEqual(self.app.homes, [{"text": "retried"}])
        self.assertEqual(self.app.state, "idle")

    def test_a_retry_refused_as_a_duplicate_leaves_no_trace(self):
        self.app.pipeline.run.return_value = False
        self.app.retry_dictation({"audio": "/kept.wav", "duration": 1})
        self.assertEqual(self.app._transcripts_pending, 0)
        self.assertEqual(list(self.app._queued_retries), [])


class Stuck(ChainBase):
    STALLED = api.ApiError("No answer for 15 s.", retryable=True)

    def test_a_stuck_cleanup_is_asked_once_more(self):
        run = self.run_chain(cleanup_error=[self.STALLED, "Book it."])
        self.assertEqual(run["done"][0][1:3], ("Book it.", ""))
        self.assertIn("Cleanup got stuck, trying again…", run["stages"])

    def test_stuck_twice_pastes_what_was_heard(self):
        run = self.run_chain(cleanup_error=[self.STALLED, self.STALLED])
        self.assertEqual(run["cleanup"].call_count, 2)
        run["copy"].assert_called_once_with("uh, book it for Thursday")
        self.assertIn("No answer", run["done"][0][2])

    def test_a_refused_cleanup_is_not_asked_again(self):
        run = self.run_chain(cleanup_error=api.ApiError("bad key", 401))
        self.assertEqual(run["cleanup"].call_count, 1)

    def test_a_model_on_this_machine_is_not_asked_again(self):
        self.conf["cleanup_provider"] = "local"
        with mock.patch.object(worker.cleanup, "run",
                               side_effect=self.STALLED) as asked:
            with self.assertRaises(api.ApiError):
                worker.Pipeline(self.conf)._clean("hello", "", "Cleaning up…")
        self.assertEqual(asked.call_count, 1)

    def test_a_long_cleanup_counts_up(self):
        pipeline, stages = worker.Pipeline(self.conf), []
        pipeline.stage.connect(stages.append)

        def run(*args, on_progress, **kwargs):
            for length in (0, 1, 40, 41, 300):
                on_progress(length)
            return "done"
        with mock.patch.object(worker.cleanup, "run", side_effect=run), \
                mock.patch.object(worker.time, "monotonic",
                                  side_effect=[0, 0.5, 2, 2, 2.1, 9, 9]):
            pipeline._clean("x" * 100, "", "Cleaning up…")
        self.assertEqual(stages, ["Cleaning up… 40%", "Cleaning up… 99%"])

    def test_a_stuck_transcription_is_cut_off_and_retried(self):
        self.conf["language"] = "en"
        self.conf["transcribe_provider"] = "openrouter"
        self.patch_attr(worker, "TRANSCRIBE_SECONDS", 0.4)
        cut = []

        def hang(*args, aborter, **kwargs):
            if cut:
                return "hello"
            landed = threading.Event()
            with aborter.holding(landed.set):
                landed.wait(5)
            cut.append(True)
            raise api.Aborted
        run = self.run_chain(transcribe_error=hang, duration=0.01)
        self.assertEqual(cut, [True])
        self.assertEqual(run["sleeps"], [worker.RETRY_WAITS[0]])
        self.assertEqual(run["failures"], [])


class Interrupted(ChainBase):
    def pending(self):
        return sorted((cfg.RECORDINGS_DIR / "pending").glob("*"))

    def shelved(self, **kwargs):
        """The path a run is queued under, with nothing working the queue."""
        pipeline = worker.Pipeline(self.conf)
        pipeline._draining = True
        pipeline.run(self.wav, 2.0, kwargs.pop("rms", self.rms), **kwargs)
        return pipeline._jobs[0][0]

    def test_a_recording_waits_where_a_restart_can_find_it(self):
        path = self.shelved()
        self.assertEqual([str(p) for p in self.pending()], [path])
        self.assertFalse(os.path.exists(self.wav))

    def test_a_command_to_the_agent_is_not_run_again_by_a_restart(self):
        self.assertEqual(self.shelved(ask=True), self.wav)
        self.assertEqual(self.pending(), [])

    def test_silence_is_not_kept_for_later(self):
        self.assertEqual(self.shelved(rms=[0.0005] * 60), self.wav)

    @posix_only
    def test_only_the_user_can_read_what_is_waiting(self):
        self.shelved()
        self.assertEqual(
            (cfg.RECORDINGS_DIR / "pending").stat().st_mode & 0o777, 0o700)

    def test_speech_for_a_local_model_is_not_uploaded_by_a_later_start(self):
        self.conf["transcribe_provider"] = "local"
        self.shelved()
        self.conf["transcribe_provider"] = "openai"
        self.assertEqual(worker.Pipeline(self.conf).recover(), [])
        row, = cfg.read_history()
        self.assertTrue(worker.is_kept_recording(row["audio"]))

    def test_a_finished_dictation_leaves_nothing_behind(self):
        self.wav = self.shelved()
        self.run_chain()
        self.assertEqual(self.pending(), [])
        self.assertEqual(worker.Pipeline(self.conf).recover(), [])

    def test_the_next_start_makes_it_a_row_that_can_be_retried(self):
        self.shelved()
        rows = worker.Pipeline(self.conf).recover()
        self.assertEqual(cfg.read_history(), rows)
        self.assertTrue(rows[0]["failed"])
        self.assertTrue(worker.is_kept_recording(rows[0]["audio"]))
        self.assertEqual(self.pending(), [])
        self.assertEqual(worker.Pipeline(self.conf).recover(), [])

        self.wav = rows[0]["audio"]
        self.run_chain(retry=rows[0], paste_override=False)
        row, = cfg.read_history()
        self.assertEqual(row["text"], "Book it for Thursday.")

    def test_a_dikte_that_is_closing_leaves_it_to_the_next_one(self):
        path = self.shelved()
        for outcome in ({"return_value": "hello"},
                        {"side_effect": api.ApiError("server gone")}):
            pipeline, failed = worker.Pipeline(self.conf), []
            self.conf["language"] = "en"
            self.conf["cleanup_enabled"] = False
            pipeline.close()
            with mock.patch.object(api, "transcribe", **outcome), \
                    mock.patch.object(paste, "copy") as copy, \
                    contextlib.redirect_stderr(io.StringIO()):
                pipeline._work(path, 2.0, self.rms, False)
            copy.assert_not_called()
            self.assertEqual(cfg.read_history(), [])
            self.assertTrue(os.path.exists(path))

    def test_audio_that_cannot_be_moved_is_not_deleted(self):
        self.wav = self.shelved()
        with mock.patch.object(worker, "_move", side_effect=OSError("held")):
            self.run_chain(transcribe_error=api.ApiError("bad key", 401))
        self.assertTrue(os.path.exists(self.wav))

    def test_a_refused_move_leaves_one_file(self):
        target = str(self.path("target.wav"))
        with mock.patch.object(os, "replace", side_effect=PermissionError):
            with self.assertRaises(OSError):
                worker._move(self.wav, target)
        self.assertFalse(os.path.exists(target))

    def test_a_move_to_another_disk(self):
        target = str(self.path("target.wav"))
        with mock.patch.object(os, "replace",
                               side_effect=OSError(errno.EXDEV, "other disk")):
            worker._move(self.wav, target)
        self.assertTrue(os.path.exists(target))
        self.assertFalse(os.path.exists(self.wav))

    def test_a_broken_file_does_not_stop_the_others(self):
        self.shelved()
        (cfg.RECORDINGS_DIR / "pending" / "broken.wav").write_bytes(b"no")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(len(worker.Pipeline(self.conf).recover()), 1)


class Abandoned(ChainBase):
    """A dictation stopped while it is being worked on, on the pipeline's own
    thread and with every outside call faked."""

    WAIT = 5

    def setUp(self):
        super().setUp()
        self.conf["language"] = "en"
        self.conf["cleanup_enabled"] = False
        self.pipeline = worker.Pipeline(self.conf)
        self.done, self.failed, self.cancels = [], [], []
        direct = Qt.ConnectionType.DirectConnection
        self.pipeline.finished.connect(lambda *args: self.done.append(args), direct)
        self.pipeline.failed.connect(self.failed.append, direct)
        self.pipeline.cancelled.connect(lambda: self.cancels.append(True), direct)
        self.entered, self.go = threading.Event(), threading.Event()
        self.addCleanup(self.go.set)
        for name in ("copy", "copy_bytes", "press"):
            setattr(self, name, self.patch_attr(paste, name, mock.Mock()))
        self.patch_attr(paste, "read_clipboard", mock.Mock(return_value=b""))
        quiet = contextlib.redirect_stderr(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def late(self, answer):
        """A call that cannot be cut: it answers only once told to."""
        def call(*_args, **_kwargs):
            self.entered.set()
            self.go.wait(self.WAIT)
            return answer
        return call

    def run_one(self, name="clip.wav", **kwargs):
        self.pipeline.run(make_wav(self.path(name), speech(2.0)), 2.0, self.rms, **kwargs)

    def finish(self):
        self.go.set()
        self.pipeline._thread.join(self.WAIT)
        self.assertFalse(self.pipeline.busy)

    def assert_kept(self):
        """Nothing went out, and the history has the recording to try again."""
        for call in (self.copy, self.copy_bytes, self.press):
            call.assert_not_called()
        self.assertEqual((self.done, self.failed, self.cancels), ([], [], [True]))
        row, = cfg.read_history()
        self.assertTrue(row["failed"] and row["stopped"])
        self.assertTrue(worker.is_kept_recording(row["audio"]))
        self.assertEqual(self.pipeline.stopped_row, row)
        return row

    def test_a_transcript_that_comes_late_goes_nowhere(self):
        with mock.patch.object(api, "transcribe", side_effect=self.late("hello")):
            self.run_one()
            self.assertTrue(self.entered.wait(self.WAIT))
            self.assertTrue(self.pipeline.abandon())
            self.finish()
        self.assert_kept()

    def test_a_silent_one_is_not_transcribed_after_the_stop(self):
        def level(_rms):
            if self.pipeline._active is not None:   # asked once before it runs, too
                self.assertTrue(self.pipeline.abandon())
                self.assertFalse(self.pipeline.abandon())   # once is enough
            return -70.0
        with mock.patch.object(self.pipeline, "_silence", side_effect=level), \
                mock.patch.object(api, "transcribe") as asked:
            self.run_one()
            self.finish()
        asked.assert_not_called()
        self.assert_kept()

    def test_no_cleanup_is_started_after_the_stop(self):
        self.conf["cleanup_enabled"] = True

        def heard(*_args, **_kwargs):
            self.pipeline.abandon()
            return "hello"
        with mock.patch.object(api, "transcribe", side_effect=heard), \
                mock.patch.object(worker.cleanup, "run") as cleaned:
            self.run_one()
            self.finish()
        cleaned.assert_not_called()
        self.assert_kept()

    def test_a_cleanup_that_comes_late_goes_nowhere(self):
        self.conf["cleanup_enabled"] = True
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(worker.cleanup, "run", side_effect=self.late("Hello.")):
            self.run_one()
            self.assertTrue(self.entered.wait(self.WAIT))
            self.assertTrue(self.pipeline.abandon())
            self.finish()
        self.assert_kept()

    def test_an_error_after_the_stop_is_not_reported(self):
        def fails(*_args, **_kwargs):
            self.late(None)()
            raise api.ApiError("bad key", 401)
        with mock.patch.object(api, "transcribe", side_effect=fails):
            self.run_one()
            self.assertTrue(self.entered.wait(self.WAIT))
            self.pipeline.abandon()
            self.finish()
        self.assertEqual(self.assert_kept()["error"], "Stopped.")

    def test_a_request_on_its_way_is_cut(self):
        def hang(*_args, aborter, **_kwargs):
            cut = threading.Event()
            with aborter.holding(cut.set):
                self.entered.set()
                self.assertTrue(cut.wait(self.WAIT))
            raise api.Aborted
        for provider in ("openai", "local"):
            with self.subTest(provider=provider):
                self.conf["transcribe_provider"] = provider
                cfg.delete_history(cfg.read_history())
                self.cancels.clear()
                self.entered.clear()
                with mock.patch.object(api, "transcribe", side_effect=hang):
                    self.run_one()
                    self.assertTrue(self.entered.wait(self.WAIT))
                    self.pipeline.abandon()
                    # Without `go`: the cut alone ends it.
                    self.pipeline._thread.join(self.WAIT)
                    self.assertFalse(self.pipeline.busy)
                self.assert_kept()

    def test_a_wait_before_another_try_is_cut(self):
        asked = mock.Mock(side_effect=api.ApiError("rate limited", 429))
        self.pipeline.stage.connect(
            lambda words: "Retrying" in words and self.entered.set(),
            Qt.ConnectionType.DirectConnection)
        with mock.patch.object(api, "transcribe", asked):
            self.run_one()
            self.assertTrue(self.entered.wait(self.WAIT))
            self.pipeline.abandon()
            self.finish()
        self.assertEqual(asked.call_count, 1)
        self.assert_kept()

    def test_the_kept_recording_can_be_tried_again(self):
        with mock.patch.object(api, "transcribe", side_effect=self.late("hello")):
            self.run_one()
            self.assertTrue(self.entered.wait(self.WAIT))
            self.pipeline.abandon()
            self.finish()
            row = self.assert_kept()
            self.pipeline.run(row["audio"], 2.0, paste=False, retry=row)
            self.pipeline._thread.join(self.WAIT)
        self.copy.assert_called_once_with("hello")
        after, = cfg.read_history()
        self.assertEqual((after["text"], after["ts"]), ("hello", row["ts"]))
        self.assertNotIn("failed", after)

    def test_a_stopped_retry_keeps_its_row(self):
        kept = make_wav(cfg.RECORDINGS_DIR / "kept.wav", speech(2.0))
        row = {"ts": "2026-11-08 10:00:00", "failed": True, "error": "Timed out",
               "audio": kept, "duration": 2.0, "text": "", "raw": ""}
        cfg.append_history(row)
        cfg.append_history({"ts": "2026-11-08 11:00:00", "text": "A later one"})
        with mock.patch.object(api, "transcribe", side_effect=self.late("hello")):
            self.pipeline.run(kept, 2.0, paste=False, retry=row)
            self.assertTrue(self.entered.wait(self.WAIT))
            self.pipeline.abandon()
            self.finish()
        self.copy.assert_not_called()
        first, second = cfg.read_history()
        self.assertEqual(first["ts"], row["ts"])
        self.assertTrue(first["failed"] and worker.is_kept_recording(first["audio"]))
        self.assertEqual(second["text"], "A later one")
        self.assertEqual(self.pipeline.stopped_row, first)

    def test_a_text_already_on_its_way_out_arrives(self):
        """From the history write on there is nothing left to stop."""
        answers = []

        def copying(_text):
            answers.append(self.pipeline.abandon())
        self.copy.side_effect = copying
        with mock.patch.object(api, "transcribe", return_value="hello"):
            self.run_one()
            self.pipeline._thread.join(self.WAIT)
        self.assertEqual(answers, [False])
        self.assertEqual(self.done[0][1], "hello")
        self.assertEqual(self.cancels, [])
        self.assertFalse(self.pipeline.abandon())   # and nothing is on now
        self.assertNotIn("failed", cfg.read_history()[-1])

    def test_the_run_queued_behind_it_goes_on(self):
        """Its text arrives, and the wait before its second try is a full
        one: stopping the first run left nothing behind."""
        waits, asked = [], []
        real = worker._Run

        class Counted(real):
            def __init__(self, *args):
                super().__init__(*args)
                wait = self.waits.wait

                def recorded(_seconds):
                    waits.append(wait(0))
                    return waits[-1]
                self.waits.wait = recorded

        def answer(_target, path, **_kwargs):
            asked.append(path)
            if len(asked) == 1:
                return self.late("first")()
            if len(asked) == 2:
                raise api.ApiError("rate limited", 429)
            return "second"
        with mock.patch.object(worker, "_Run", Counted), \
                mock.patch.object(api, "transcribe", side_effect=answer):
            self.run_one("first.wav")
            self.assertTrue(self.entered.wait(self.WAIT))
            self.run_one("second.wav")
            self.pipeline.abandon()
            self.finish()
        self.assertEqual(waits, [False])
        self.assertEqual([args[1] for args in self.done], ["second"])
        self.copy.assert_called_once_with("second")
        self.assertEqual(self.cancels, [True])
        self.assertEqual([bool(row.get("stopped")) for row in cfg.read_history()], [True, False])

    def test_quitting_before_it_ran_out_does_not_send_it_at_the_next_start(self):
        with mock.patch.object(api, "transcribe", side_effect=self.late("hello")):
            self.run_one()
            self.assertTrue(self.entered.wait(self.WAIT))
            self.pipeline.abandon()
            self.pipeline.close()
            self.assertEqual(worker.Pipeline(self.conf).recover(), [])
            row, = cfg.read_history()
            self.assertTrue(worker.is_kept_recording(row["audio"]))
            self.finish()
        self.copy.assert_not_called()
        self.assertEqual(cfg.read_history(), [row])


if __name__ == "__main__":
    unittest.main()
