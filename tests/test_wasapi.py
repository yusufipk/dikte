"""WASAPI meeting capture without Windows, a sound device or optional wheels."""

import array
import queue
import threading
import wave
from types import SimpleNamespace
from unittest import mock

from dikte import audio, meeting, wasapi
from tests.support import DikteTest


def device(identifier, loopback=False):
    return SimpleNamespace(id=identifier, name="Headset", isloopback=loopback)


def samples(value, count):
    return array.array("h", [value] * count).tobytes()


class Devices(DikteTest):
    def setUp(self):
        super().setUp()
        self.mic = device("{0.0.1}.{first}")
        self.other = device("{0.0.1}.{second}")
        self.output = device("out", True)
        self.card = mock.Mock()
        self.card.all_microphones.return_value = [self.mic, self.other, self.output]
        self.card.default_microphone.return_value = self.other
        self.card.default_speaker.return_value = self.output
        self.card.all_speakers.return_value = [self.output]
        self.enterContext(mock.patch.object(wasapi, "_libraries",
                                            return_value=(self.card, None)))

    def test_the_output_list_returns_stable_ids(self):
        self.assertEqual(wasapi.outputs(), [("out", "Headset")])
        self.assertEqual(wasapi.default_output(), "out")

    def test_a_dshow_moniker_survives_duplicate_names(self):
        capture = wasapi.Capture(r"@device_cm_{class}\wave_{FIRST}", "")
        self.assertEqual(capture.ids, [self.mic.id, "out"])

    def test_neither_a_missing_nor_an_ambiguous_mic_opens_another_one(self):
        for name in ("missing", "Headset"):
            with self.assertRaisesRegex(OSError, "microphone"):
                wasapi.Capture(name, "")
        self.card.default_microphone.assert_not_called()

    def test_a_real_microphone_is_never_accepted_as_loopback(self):
        with self.assertRaisesRegex(OSError, "output"):
            wasapi.Capture("", self.mic.id)

    def test_only_an_approved_alternative_can_open(self):
        capture = wasapi.Capture(self.mic.id, "")
        self.card.all_microphones.return_value = [self.other, self.output]
        self.other.recorder = mock.MagicMock()
        self.other.recorder.return_value.__enter__.return_value.record.side_effect = (
            lambda **kw: capture.stop.set())
        proposals = []

        def retry(_seconds):
            if proposals:
                self.other.recorder.assert_not_called()
                proposals[0].approved.set()

        # The first stream delivered audio before the headset disappeared.
        self.disconnect(capture, retry, proposals)
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0].name, self.other.name)
        self.other.recorder.assert_called_once()
        self.assertEqual(capture.ids[0], self.other.id)

    def test_a_changed_default_cannot_borrow_the_previous_approval(self):
        capture = wasapi.Capture(self.mic.id, "")
        self.card.all_microphones.return_value = [self.other, self.output]
        third = device("third")
        third.recorder = mock.Mock()
        proposals = []

        def retry(_seconds):
            if len(proposals) == 1:
                proposals[0].approved.set()
                self.card.default_microphone.return_value = third
            elif len(proposals) == 2:
                capture.stop.set()

        self.disconnect(capture, retry, proposals)
        self.assertEqual([p.id for p in proposals], [self.other.id, third.id])
        third.recorder.assert_not_called()

    def test_declining_the_offer_waits_for_the_original_microphone(self):
        capture = wasapi.Capture(self.mic.id, "")
        self.other.recorder = mock.Mock()
        self.mic.recorder = mock.MagicMock()
        stream = self.mic.recorder.return_value.__enter__.return_value
        stream.record.side_effect = [[1], OSError("unplugged"), [2]]
        proposals = []

        def received(side, data):
            if data == b"back":
                capture.stop.set()

        devices = [self.mic, None, None, self.mic]
        with mock.patch.object(wasapi, "_endpoint", side_effect=devices), \
                mock.patch.object(wasapi, "_pcm", side_effect=[b"first", b"back"]), \
                mock.patch.object(capture, "_send", side_effect=received), \
                mock.patch.object(capture.stop, "wait", side_effect=[False] * 3):
            capture._record(0, proposals.append)
        self.assertEqual([p.id if p else None for p in proposals], [self.other.id, None])
        self.other.recorder.assert_not_called()
        self.assertEqual(self.mic.recorder.call_count, 2)

    def test_a_lost_output_can_resume_on_the_default_loopback(self):
        capture = wasapi.Capture(self.mic.id, "")
        speaker = device("laptop", True)
        self.output.recorder = mock.MagicMock()
        stream = self.output.recorder.return_value.__enter__.return_value
        stream.record.side_effect = [[1], OSError("unplugged")]
        speaker.recorder = mock.MagicMock()
        speaker.recorder.return_value.__enter__.return_value.record.side_effect = (
            lambda **kw: capture.stop.set())

        def unplug(_seconds):
            self.card.all_microphones.return_value = [self.mic, speaker]
            self.card.default_speaker.return_value = speaker

        with mock.patch.object(wasapi, "_pcm", return_value=b"first"), \
                mock.patch.object(capture.stop, "wait", side_effect=unplug):
            capture._record(1, self.fail)
        self.assertEqual(capture.ids, [self.mic.id, speaker.id])
        self.assertEqual(capture.packets.get_nowait()[::2], (1, b"first"))
        self.assertEqual(capture.packets.get_nowait()[::2], (1, None))

    def disconnect(self, capture, retry, proposals):
        self.mic.recorder = mock.MagicMock()
        stream = self.mic.recorder.return_value.__enter__.return_value
        stream.record.side_effect = [[1], OSError("unplugged")]
        # Bound the loop even if a regression prevents a proposal.
        attempts = iter(range(8))

        def wait(seconds):
            next(attempts)
            retry(seconds)

        with mock.patch.object(wasapi, "_endpoint", side_effect=[self.mic] + [None] * 8), \
                mock.patch.object(wasapi, "_pcm", return_value=b"\1\0"), \
                mock.patch.object(capture.stop, "wait", side_effect=wait):
            capture._record(0, proposals.append)
        self.assertEqual(capture.packets.get_nowait()[2], b"\1\0")
        self.assertIsNone(capture.packets.get_nowait()[2])
        self.assertTrue(capture.packets.empty())

    def test_a_missing_side_leaves_a_timed_gap_in_the_wav_and_minutes(self):
        capture = wasapi.Capture(self.mic.id, "")
        chunk = audio.CHUNK_FRAMES
        tick = chunk / audio.RATE
        events = [(0, tick, samples(11, chunk)), (1, tick, samples(22, chunk)),
                  (0, tick, None), (1, tick * 2, samples(33, chunk)),
                  (0, tick * 3, samples(44, chunk)), (1, tick * 3, samples(55, chunk))]

        def packet(timeout):
            if not events:
                raise queue.Empty
            if len(events) == 1:
                capture.stop.set()
            return events.pop(0)

        capture.packets.get = packet
        recorder = audio.MeetingRecorder()
        path = str(self.path("call.wav"))
        warnings = []
        durations = []
        recorder.warned.connect(warnings.append)
        recorder.stopped.connect(lambda path, duration: durations.append(duration))
        # Four blocks meet the recorder's minimum duration.
        events.extend([(0, tick * 4, samples(66, chunk)),
                       (1, tick * 4, samples(77, chunk))])
        with mock.patch.object(audio, "sound", return_value=audio.DSHOW), \
                mock.patch.object(wasapi, "Capture", return_value=capture), \
                mock.patch.object(wasapi, "time", monotonic=lambda: 0), \
                mock.patch.object(capture, "_reader"), \
                mock.patch.object(threading.Thread, "start", lambda t: t.run()), \
                mock.patch.object(threading.Thread, "join"):
            recorder.start(path, self.mic.id)
            recorder.stop()
        self.assertEqual(durations, [4 * tick])
        self.assertEqual(recorder.gaps, [(0, tick, 2 * tick)])
        self.assertEqual(len(warnings), 1)
        self.assertIn("Microphone", warnings[0])
        with wave.open(path, "rb") as wav:
            self.assertEqual(wav.getnchannels(), 2)
            self.assertEqual(wav.getframerate(), audio.RATE)
            pcm = array.array("h", wav.readframes(wav.getnframes()))
        self.assertEqual(list(pcm[::2 * chunk]), [11, 0, 44, 66])
        self.assertEqual(list(pcm[1::2 * chunk]), [22, 33, 55, 77])
        doc = meeting.build_document("Call", "", 64, "Minutes", "Spoken words",
                                     [(0, 2, 5), (1, 59, 62)])
        self.assertIn("Microphone) from 00:02 to 00:05", doc)
        self.assertIn("Speaker output) from 00:59 to 01:02", doc)
        self.assertEqual(meeting.read_transcript(doc), "Spoken words")


class Timing(DikteTest):
    def test_an_idle_output_leaves_silence_at_the_right_time(self):
        clock = wasapi.Timeline()
        block = audio.CHUNK_FRAMES
        clock.put(0, block * 2, samples(11, block * 2))
        clock.put(1, block * 2, samples(22, block))
        self.assertEqual(clock.take(block), audio.interleave_mono(
            samples(11, block), samples(0, block)))
        self.assertEqual(clock.take(block), audio.interleave_mono(
            samples(11, block), samples(22, block)))

    def test_an_hour_with_opposing_clock_drift(self):
        # One frame per 100 ms in opposite directions would put the two
        # voices 4.5 seconds apart at the end of the hour.
        clock = wasapi.Timeline()
        block = audio.RATE // 10
        left, right = samples(1, block + 1), samples(2, block - 1)
        quiet = (bytes(len(left)), bytes(len(right)))
        markers = 0
        for index in range(1, 36001):
            # One simultaneous pulse each minute. Read its onset back
            # across the block boundary in case one side was a little early.
            a, b = (left, right) if index % 600 == 300 else quiet
            clock.put(0, index * block, a)
            clock.put(1, index * block, b)
            if index > 1:
                chunk = clock.take(block)
                if index % 600 == 300:
                    before = chunk
                if index % 600 == 301:
                    pcm = array.array("h", before + chunk)
                    mine = pcm[::2].index(1)
                    theirs = pcm[1::2].index(2)
                    self.assertLessEqual(abs(mine - theirs), audio.RATE * 0.04)
                    markers += 1
        clock.take(block)
        self.assertEqual(markers, 60)
        self.assertEqual(clock.frame, audio.RATE * 3600)
