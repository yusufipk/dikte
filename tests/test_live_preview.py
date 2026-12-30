"""The main model's words on the indicator while they are being said."""

import unittest
from unittest import mock

from PyQt6.QtWidgets import QApplication

from dikte import audio, draft, ggml, overlay, paste
from tests.support import DikteTest, only_these_tools, silence, speech
from tests.test_selection import completed

_app = QApplication.instance() or QApplication([])


def feed(recorder, pcm):
    """What the pump does with a capture, without a microphone."""
    for at in range(0, len(pcm) - audio.CHUNK_BYTES + 1, audio.CHUNK_BYTES):
        chunk = pcm[at:at + audio.CHUNK_BYTES]
        recorder._buffer.extend(chunk)
        recorder._rms.append(audio.chunk_levels(chunk)[1])


class LiveText(unittest.TestCase):
    def setUp(self):
        self.recorder = audio.Recorder()
        self.lengths = []
        self.answers = []
        self.live = draft.LiveText(self.listen)

    def listen(self, pcm):
        self.lengths.append(len(pcm) / audio.RATE / audio.SAMPLE_WIDTH)
        return self.answers.pop(0)

    def step(self, answer, seconds=1.0):
        feed(self.recorder, speech(seconds))
        self.answers = [answer] if isinstance(answer, str) else list(answer)
        return self.live.step(self.recorder)

    def test_what_two_readings_agree_on_is_settled(self):
        self.assertTrue(self.step("Kollar burada"))
        self.assertEqual(self.live.settled, 0)
        self.step("Kodlar buraya yazılsın.")
        self.assertEqual(self.live.settled, 0)
        self.step("kodlar buraya yazılsın. Hedef")
        self.assertEqual(self.live.settled, 3)
        self.assertEqual(self.live.words[-1], "Hedef")

    def test_a_pause_is_not_read_again(self):
        self.step("Merhaba dünya")
        feed(self.recorder, silence(1.0))
        self.assertFalse(self.live.step(self.recorder))
        self.assertEqual(len(self.lengths), 1)

    def test_silence_never_reaches_the_model(self):
        feed(self.recorder, silence(2.0))
        self.assertFalse(self.live.step(self.recorder))
        self.assertEqual(self.lengths, [])

    def test_half_a_word_waits_for_the_rest_of_it(self):
        self.step("Kodlar buraya yaz-")
        self.assertEqual(self.live.words, ["Kodlar", "buraya"])

    def test_a_stock_phrase_is_not_shown(self):
        self.assertFalse(self.step("Altyazı M.K."))

    def test_a_long_recording_lets_its_front_go_once(self):
        self.step("bir iki", seconds=19)
        self.step(["bir iki", "üç dört"], seconds=3)
        self.assertEqual(self.live.words, ["bir", "iki", "üç", "dört"])
        self.assertEqual(self.live.settled, 2)
        self.step("üç dört beş")
        self.assertEqual(self.live.words, ["bir", "iki", "üç", "dört", "beş"])
        self.assertEqual(self.live.settled, 4)
        # Nothing read twice and nothing left out at the seam.
        blocks = len(self.recorder._rms) - self.live._block
        self.assertAlmostEqual(self.lengths[-1], blocks * draft.BLOCK_SECONDS)
        self.assertLess(max(self.lengths), 30)


class Controller(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(local_live_preview=True, transcribe_provider="local",
                                local_model="ggml-x.bin")
        self.pill = overlay.Overlay()
        self.addCleanup(self.pill.deleteLater)
        self.pill.show_recording()
        self.recorder = audio.Recorder()
        self.controller = draft.DraftPreviewController(self.conf)
        self.addCleanup(self.controller.cancel)

    def run_step(self):
        """One tick, with its thread run in place."""
        class Now:
            def __init__(self, target, daemon=None):
                self.start = target
        with mock.patch.object(draft.threading, "Thread", Now), \
                mock.patch.object(ggml.whisper, "serve", return_value="http://x/v1"):
            self.controller._on_tick()

    def start(self):
        with mock.patch.object(self.conf, "local_live_ready", return_value=True):
            return self.controller.start(self.recorder, self.pill, 1)

    def test_the_words_reach_the_indicator_from_the_main_server(self):
        self.assertEqual(self.start(), 1)
        feed(self.recorder, speech(1.0))
        with mock.patch.object(draft, "transcribe_draft_bytes",
                               return_value="Merhaba dünya") as ask:
            self.run_step()
        self.assertEqual(self.pill.preview, "Merhaba dünya")
        self.assertEqual(self.pill._moving, 2)
        self.assertIs(ask.call_args.kwargs["server"], ggml.whisper)

    def test_stopping_leaves_the_server_to_the_final_transcript(self):
        self.start()
        feed(self.recorder, speech(1.0))
        with mock.patch.object(draft, "transcribe_draft_bytes") as ask:
            self.controller.stop_and_flush(self.recorder, self.pill, 1)
        ask.assert_not_called()
        self.assertFalse(self.controller._timer.isActive())

    def test_a_slow_card_is_asked_once(self):
        self.start()
        with mock.patch.object(draft, "transcribe_draft_bytes",
                               return_value="Merhaba") as ask, \
                mock.patch.object(draft, "LIVE_SLOWEST_SECONDS", -1):
            for _ in range(3):
                feed(self.recorder, speech(1.0))
                self.run_step()
        self.assertEqual(ask.call_count, 1)

    def test_it_wants_a_graphics_card(self):
        with mock.patch.object(ggml, "program_path", return_value="/x"), \
                mock.patch.object(ggml, "have_model", return_value=True):
            self.assertTrue(self.conf.local_live_ready())
            self.conf["local_device"] = "cpu"
            self.assertFalse(self.conf.local_live_ready())


class Typed(unittest.TestCase):
    """KDE without ydotool: the text is typed by kwtype."""

    def deliver(self, text, *tools, desktop="KDE"):
        with mock.patch.object(paste, "desktop", return_value=paste.WAYLAND), \
                mock.patch.dict("os.environ", XDG_CURRENT_DESKTOP=desktop), \
                only_these_tools(*tools), \
                mock.patch.object(paste.time, "sleep"), \
                mock.patch.object(paste.subprocess, "run",
                                  return_value=completed()) as run:
            paste.deliver(text)
        return run.call_args.args[0]

    def test_typed_when_there_is_nothing_to_press_with(self):
        self.assertEqual(self.deliver("-ğüş ", "kwtype"), ["kwtype", "--", "-ğüş"])

    def test_ydotool_comes_first(self):
        self.assertEqual(self.deliver("a", "kwtype", "ydotool")[0], "ydotool")

    def test_a_line_break_is_never_typed(self):
        with self.assertRaises(paste.PasteError):
            self.deliver("bir\niki", "kwtype")

    def test_only_on_kde(self):
        with self.assertRaises(paste.PasteError):
            self.deliver("a", "kwtype", desktop="GNOME")


if __name__ == "__main__":
    unittest.main()
