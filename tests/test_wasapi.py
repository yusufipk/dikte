"""WASAPI meeting capture without Windows, a sound device or optional wheels."""

import array
import contextlib
import queue
import sys
import threading
import time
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
        self.laptop = device("laptop", True)
        self.card = mock.Mock()
        self.card.all_microphones.return_value = [self.mic, self.other, self.output]
        self.card.default_microphone.return_value = self.other
        self.card.default_speaker.return_value = self.output
        self.card.all_speakers.return_value = [self.output]
        self.enterContext(mock.patch.object(wasapi, "_libraries",
                                            return_value=(self.card, None)))
        self.enterContext(mock.patch.object(wasapi, "_call_output", return_value=""))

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

        def received(packet):
            if packet[2] == b"back":
                capture.stop.set()

        here = {self.mic.id: self.mic}
        with mock.patch.object(wasapi, "_endpoints", side_effect=[here, {}, {}, here]), \
                mock.patch.object(wasapi, "_pcm", side_effect=[b"first", b"back"]), \
                mock.patch.object(capture, "_send", side_effect=received), \
                mock.patch.object(capture.stop, "wait", side_effect=[False] * 3):
            capture._record(0, proposals.append)
        self.assertEqual([p.id if p else None for p in proposals], [self.other.id, None])
        self.other.recorder.assert_not_called()
        self.assertEqual(self.mic.recorder.call_count, 2)

    def test_a_device_that_will_not_open_is_tried_ever_less_often(self):
        """Each try leaks a little in SoundCard 0.4.6. One that is not there
        costs nothing and is looked for every second."""
        capture = wasapi.Capture(self.mic.id, "")
        opened = mock.MagicMock()
        opened.__enter__.return_value.record.side_effect = [[1], OSError("lost")]
        opened.__exit__.return_value = False
        self.laptop.recorder = mock.Mock(side_effect=[
            *[OSError("in use")] * 6, opened, OSError("in use"), OSError("in use")])
        here, away = {"laptop": self.laptop}, {}
        waits = []

        def wait(seconds):
            waits.append(seconds)
            if len(waits) == 12:
                capture.stop.set()

        with mock.patch.object(wasapi, "_endpoints", side_effect=[here] * 9 + [away] * 3), \
                mock.patch.object(wasapi, "_pcm", return_value=b"heard"), \
                mock.patch.object(capture.stop, "wait", side_effect=wait):
            capture._record("laptop", self.fail, started=True)
        self.assertEqual(waits, [1, 2, 4, 8, 10, 10, 0.1, 1, 2, 1, 1, 1])

    def test_the_only_microphone_is_looked_for_every_second_once_unplugged(self):
        capture = wasapi.Capture(self.mic.id, "")
        self.mic.recorder = mock.Mock(side_effect=OSError("in use"))
        self.card.default_microphone.side_effect = RuntimeError("no devices")
        waits = []

        def wait(seconds):
            waits.append(seconds)
            if len(waits) == 6:
                capture.stop.set()

        with mock.patch.object(wasapi, "_endpoints",
                               side_effect=[{self.mic.id: self.mic}] * 4 + [{}] * 2), \
                mock.patch.object(capture.stop, "wait", side_effect=wait):
            capture._record(0, self.fail, started=True)
        self.assertEqual(waits, [1, 2, 4, 8, 1, 1])

    def test_a_disk_that_stalls_does_not_end_the_meeting(self):
        capture = wasapi.Capture(self.mic.id, "")
        for _ in range(4 * audio.QUEUE_BLOCKS):
            capture._send((0, 0, b""))
        self.assertFalse(capture.stop.is_set())

    def test_a_disk_that_never_answers_ends_it_before_the_memory_fills(self):
        capture = wasapi.Capture(self.mic.id, "")
        for _ in range(wasapi.WAITING_BLOCKS):
            capture._send((0, 0, b""))
        self.assertFalse(capture.stop.is_set())
        capture._send((0, 0, b""))
        self.assertTrue(capture.stop.is_set())

    def test_a_lost_output_is_replaced_by_the_default_almost_at_once(self):
        capture = wasapi.Capture(self.mic.id, "")
        self.output.recorder = mock.MagicMock()
        stream = self.output.recorder.return_value.__enter__.return_value
        stream.record.side_effect = [[1], OSError("unplugged")]
        waits = []

        def unplug(seconds):
            waits.append(seconds)
            self.plugged(self.laptop, default=self.laptop)
            if len(waits) == 3:
                capture.stop.set()

        with mock.patch.object(wasapi, "_pcm", return_value=b"first"), \
                mock.patch.object(capture, "_start") as started, \
                mock.patch.object(capture.stop, "wait", side_effect=unplug):
            capture._record("out", self.fail)
        started.assert_called_once_with("laptop", self.fail)
        self.assertEqual(waits, [0.1, 1, 1])
        self.assertEqual(capture.ids, [self.mic.id, "laptop"])
        packets = [capture.packets.get_nowait() for _ in range(3)]
        self.assertEqual([packet[::2] for packet in packets],
                         [("out", b"first"), ("out", None), (1, "laptop")])
        self.assertEqual(packets[1][1], packets[2][1])

    def follow(self, capture, steps, side, seconds=1.5):
        """Run the reader of one output through `steps`.

        One step comes before each block and one during each wait. Every block
        takes `seconds` on a fake clock. Returns the outputs in the order they
        were opened or handed to another reader, and what the reader sent.
        """
        clock = SimpleNamespace(now=0)
        steps = iter(steps)
        opened = []

        def step(_seconds=0):
            next(steps, capture.stop.set)()

        def record(**_kwargs):
            clock.now += seconds
            step()
            return [1]

        def recorder(identifier):
            def opening(**_kwargs):
                opened.append(identifier)
                stream = mock.MagicMock()
                stream.__enter__.return_value.record = record
                stream.__exit__.return_value = False
                return stream
            return opening

        for speaker in (self.output, self.laptop):
            speaker.recorder = recorder(speaker.id)
        with mock.patch.object(wasapi, "_pcm", return_value=b"\1\0"), \
                mock.patch.object(wasapi, "time", perf_counter=lambda: clock.now), \
                mock.patch.object(capture, "_start",
                                  side_effect=lambda other, _ask: opened.append(other)), \
                mock.patch.object(capture.stop, "wait", side_effect=step):
            capture._record(side, self.fail)
        sent = []
        while not capture.packets.empty():
            sent.append(capture.packets.get_nowait())
        return opened, sent

    def plugged(self, *outputs, default):
        self.card.all_microphones.return_value = [self.mic, *outputs]
        self.card.default_speaker.return_value = default

    def test_a_chosen_output_is_recorded_again_when_it_returns(self):
        self.laptop = device("laptop", True)
        self.plugged(self.output, self.laptop, default=self.laptop)
        capture = wasapi.Capture(self.mic.id, self.output.id)
        opened, sent = self.follow(capture, [
            lambda: None,
            lambda: self.plugged(self.laptop, default=self.laptop),
            lambda: None,
            # The default stays where it is, only the headset comes back.
            lambda: self.plugged(self.output, self.laptop, default=self.laptop),
            lambda: None,
        ], "out")
        self.assertEqual(opened, ["out", "laptop", "out"])
        # Gone since the second block, and marked from the check before it.
        self.assertEqual([packet for packet in sent if packet[2] != b"\1\0"],
                         [("out", 1.5, None), (1, 1.5, "laptop")])
        # The reader of the fallback hands back to the one that has returned.
        capture.stop.clear()
        _opened, sent = self.follow(capture, [lambda: None], "laptop")
        self.assertEqual(capture.ids[1], "out")
        self.assertEqual(sent[0], (1, 0, "out"))

    def test_the_output_for_calls_also_stands_in_for_a_chosen_one(self):
        self.plugged(self.output, self.laptop, default=self.laptop)
        capture = wasapi.Capture(self.mic.id, self.output.id)
        with mock.patch.object(wasapi, "_call_output", return_value="headset"):
            opened, _sent = self.follow(capture, [
                lambda: None,
                lambda: self.plugged(self.laptop, default=self.laptop),
                lambda: None,
            ], "out")
            self.assertEqual(opened, ["out", "headset", "laptop"])
            self.assertEqual(capture.calls, "headset")
            # Not any more once the chosen one is back.
            self.plugged(self.output, self.laptop, default=self.laptop)
            capture.stop.clear()
            opened, _sent = self.follow(capture, [lambda: None], "laptop")
            self.assertEqual(opened, ["out", "laptop"])
            self.assertEqual(capture.calls, "")

    def test_the_current_output_follows_the_default(self):
        self.laptop = device("laptop", True)
        self.plugged(self.output, self.laptop, default=self.laptop)
        capture = wasapi.Capture(self.mic.id, "")
        # The old output stays connected, and a headset takes the call.
        opened, sent = self.follow(capture, [
            lambda: None,
            lambda: self.plugged(self.output, self.laptop, default=self.output),
            lambda: None,
        ], "laptop")
        self.assertEqual(opened, ["laptop", "out"])
        # Marked from the last moment the old one was known to be in use, and
        # the old one goes on in the stream it already had.
        self.assertEqual(sent, [("laptop", 1.5, b"\1\0"), ("laptop", 3, b"\1\0"),
                                (1, 1.5, "out"), ("laptop", 4.5, b"\1\0")])

    def test_a_chosen_output_ignores_a_new_default(self):
        self.laptop = device("laptop", True)
        capture = wasapi.Capture(self.mic.id, self.output.id)
        opened, _sent = self.follow(capture, [
            lambda: self.plugged(self.output, self.laptop, default=self.laptop),
            lambda: None,
        ], "out")
        self.assertEqual(opened, ["out"])

    def test_a_block_is_stamped_before_the_devices_are_listed(self):
        self.laptop = device("laptop", True)
        capture = wasapi.Capture(self.mic.id, "")
        clock = SimpleNamespace(now=0)

        def record(**_kwargs):
            if clock.now > 3:
                capture.stop.set()
            clock.now += 1
            return [1]

        def listing(**_kwargs):
            clock.now += 0.25
            return [self.mic, self.output]

        def convert(*_args):
            clock.now += 0.125
            return b"\1\0"

        self.output.recorder = mock.MagicMock()
        self.output.recorder.return_value.__enter__.return_value.record = record
        self.card.all_microphones.side_effect = listing
        with mock.patch.object(wasapi, "_pcm", side_effect=convert), \
                mock.patch.object(wasapi, "time", perf_counter=lambda: clock.now):
            capture._record("out", self.fail)
        self.assertEqual([capture.packets.get_nowait()[1] for _ in range(3)],
                         [1.25, 2.625, 4])

    def right_channel(self, chosen, steps, call, speed=5):
        """Record with real threads, on a clock `speed` times as fast.

        `steps` change the devices one after the other, one every 40 blocks of
        the microphone, and the meeting stops 48 blocks after the last one.
        `call(output)` is the sample an output plays. Returns the speaker
        channel, and leaves what the user was told in `self.warnings`.
        """
        if sys.platform == "darwin":
            # WASAPI is Windows only, and the hosted Macs wake threads too late
            # and too unevenly for a test in real time.
            self.skipTest("needs threads that wake on time")
        self.warnings = []
        begin = time.perf_counter()
        clock = SimpleNamespace(perf_counter=lambda: (time.perf_counter() - begin) * speed)
        capture = wasapi.Capture(self.mic.id, chosen)
        wait = capture.stop.wait
        due = {40 * (index + 1): step for index, step in enumerate(steps)}
        due[40 * len(steps) + 48] = capture.stop.set

        def recorder(source):
            blocks = 0

            def opening(**_kwargs):
                end = clock.perf_counter()

                def record(numframes):
                    nonlocal end, blocks
                    end += numframes / audio.RATE
                    time.sleep(max(0, end - clock.perf_counter()) / speed)
                    if source not in self.card.all_microphones.return_value:
                        return samples(0, numframes)
                    if source is self.mic:
                        blocks += 1
                        due.get(blocks, lambda: None)()
                    return samples(0 if source is self.mic else call(source), numframes)

                stream = mock.MagicMock()
                stream.__enter__.return_value.record = record
                stream.__exit__.return_value = False
                return stream
            return opening

        for source in (self.mic, self.output, self.laptop):
            source.recorder = recorder(source)
        written = []
        with mock.patch.object(wasapi, "_com", contextlib.nullcontext), \
                mock.patch.object(wasapi, "_pcm", lambda block, _np: block), \
                mock.patch.object(capture.stop, "wait", lambda seconds: wait(seconds / speed)), \
                mock.patch.object(wasapi, "time", clock):
            capture.run(lambda block: written.append(block) or clock.perf_counter() < 60,
                        self.warnings.append, self.fail)
        self.assertEqual(capture.error, "")
        return array.array("h", b"".join(written))[1::2]

    def test_a_call_that_stays_on_the_old_default_is_still_recorded(self):
        self.plugged(self.output, self.laptop, default=self.output)
        moved = []

        def dock():
            self.plugged(self.output, self.laptop, default=self.laptop)
            moved.append(time.perf_counter())

        def call(output):
            # Nobody speaks for two seconds of the meeting around the change.
            quiet = moved and time.perf_counter() - moved[0] < 0.4
            return 500 if output is self.output and not quiet else 0

        heard = self.right_channel("", [dock], call)[-audio.RATE:]
        self.assertGreater(heard.count(500), audio.RATE // 2)

    def test_a_call_that_stays_on_the_fallback_is_still_recorded(self):
        self.plugged(self.output, self.laptop, default=self.laptop)
        heard = self.right_channel(self.output.id, [
            lambda: self.plugged(self.laptop, default=self.laptop),
            lambda: self.plugged(self.output, self.laptop, default=self.laptop),
        ], lambda output: 500 if output is self.laptop else 0)[-audio.RATE:]
        self.assertGreater(heard.count(500), audio.RATE // 2)

    def test_a_fallback_that_is_left_twice_has_no_holes(self):
        # A stream that is opened again leaves its hole at any speed. One from a
        # machine that stood still for a moment closes on a slower clock.
        for speed in (5, 2, 1):
            self.plugged(self.output, self.laptop, default=self.laptop)
            heard = self.right_channel(self.output.id, [
                lambda: self.plugged(self.laptop, default=self.laptop),
                lambda: self.plugged(self.output, self.laptop, default=self.laptop),
            ] * 2, lambda output: 500 if output is self.laptop else 0, speed)
            # Up to the last word: how fast the threads end is not measured here.
            since = heard[heard.index(500):len(heard) - heard[::-1].index(500)]
            self.assertGreater(len(since), audio.RATE * 9)
            hole = len(since) - since.count(500)
            if hole < audio.RATE // 5:
                break
        self.assertLess(hole, audio.RATE // 5)

    def test_the_output_for_calls_is_recorded_next_to_the_default(self):
        self.plugged(self.output, self.laptop, default=self.output)
        with mock.patch.object(wasapi, "_call_output", return_value="laptop"):
            heard = self.right_channel("", [], lambda output:
                                       500 if output is self.laptop else 0)
            self.assertGreater(heard.count(500), audio.RATE * 2)
            # It is no part of an output that was chosen.
            heard = self.right_channel("out", [], lambda output:
                                       500 if output is self.laptop else 0)
            self.assertEqual(heard.count(500), 0)

    def test_an_output_for_calls_that_cannot_be_recorded_is_said_once(self):
        self.plugged(self.output, self.laptop, default=self.output)

        def call(output):
            if output is self.laptop:
                raise OSError("in use")
            return 0

        with mock.patch.object(wasapi, "_call_output", return_value="laptop"):
            self.right_channel("", [], call)
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("uses for calls", self.warnings[0])

    def test_an_earlier_output_that_goes_away_is_not_reported(self):
        capture = wasapi.Capture(self.mic.id, "")
        tick = audio.CHUNK_FRAMES / audio.RATE
        events = [(side, tick, samples(1, audio.CHUNK_FRAMES))
                  for side in (0, "out", "laptop")]
        _written, warnings = self.replay(capture, events + [("laptop", tick, None)], tick)
        self.assertEqual((capture.gaps, warnings), ([], []))

    def test_an_output_is_not_recorded_twice(self):
        capture = wasapi.Capture(self.mic.id, "")
        with mock.patch.object(capture, "_reader") as reader:
            for _ in range(2):
                capture._start("out", self.fail)
                capture._start("laptop", self.fail)
            for thread in capture.readers.values():
                thread.join()
        self.assertEqual([call.args[0] for call in reader.call_args_list],
                         ["out", "laptop"])

    def spoken_during_listings(self, seconds):
        """Record a microphone whose every device listing takes `seconds`.

        Returns what was said, what the left channel has of it, and how many
        samples Windows dropped.
        """
        capture = wasapi.Capture(self.mic.id, "")
        clock = SimpleNamespace(now=0)
        chunk = audio.CHUNK_FRAMES
        spoken = [index % 30000 + 1 for index in range(audio.RATE * 6)]

        dropped = 0

        def recorder(samplerate, blocksize):
            position = 0

            def record(numframes):
                nonlocal position, dropped
                # Windows drops what no longer fits in the buffer.
                lost = round(clock.now * samplerate) - blocksize - position
                if lost > 0:
                    dropped += lost
                    position += lost
                position += numframes
                clock.now = max(clock.now, position / samplerate)
                if clock.now > 5:
                    capture.stop.set()
                return array.array("h", spoken[position - numframes:position]).tobytes()

            stream = mock.MagicMock()
            stream.__enter__.return_value.record = record
            stream.__exit__.return_value = False
            return stream

        def listing(**_kwargs):
            if clock.now:
                clock.now += seconds
            return [self.mic, self.output]

        self.mic.recorder = recorder
        self.card.all_microphones.side_effect = listing
        packets = []
        with mock.patch.object(wasapi, "_pcm", lambda block, _np: block), \
                mock.patch.object(wasapi, "time", perf_counter=lambda: clock.now), \
                mock.patch.object(capture, "_send", packets.append):
            capture._record(0, self.fail)
        # The output keeps delivering while the microphone's reader is late.
        end = packets[-1][1]
        packets += [("out", index * chunk / audio.RATE, samples(0, chunk))
                    for index in range(1, int(end * audio.RATE / chunk) + 1)]
        packets.sort(key=lambda packet: packet[1])
        capture.stop.clear()

        def packet(timeout):
            if not packets:
                capture.stop.set()
                raise queue.Empty
            return packets.pop(0)

        capture.packets.get = packet
        written = []
        clock.now = 0

        def write(block):
            written.append(block)
            clock.now = end
            return True

        with mock.patch.object(wasapi, "time", perf_counter=lambda: clock.now), \
                mock.patch.object(capture, "_reader"):
            capture.run(write, self.fail, self.fail)
        mine = array.array("h", b"".join(written))[::2].tolist()
        self.assertGreater(len(mine), audio.RATE * 4)
        return spoken, mine, dropped

    def test_a_device_listing_of_a_third_of_a_second_loses_no_audio(self):
        spoken, mine, _dropped = self.spoken_during_listings(1 / 3)
        self.assertEqual(mine[:audio.RATE * 4], spoken[:audio.RATE * 4])

    def test_a_longer_listing_loses_only_what_windows_dropped(self):
        for seconds in (0.52, 0.64):
            with self.subTest(seconds=seconds):
                spoken, mine, dropped = self.spoken_during_listings(seconds)
                self.assertGreater(dropped, 0)
                heard = [sample for sample in mine if sample]
                end = spoken.index(heard[-1], len(heard) - 1) + 1
                self.assertEqual(end - len(heard), dropped)

    def test_slow_listings_leave_time_to_read_in_between(self):
        _spoken, _mine, dropped = self.spoken_during_listings(1.1)
        self.assertLess(dropped, audio.RATE * 2)

    def test_a_side_that_fails_to_open_late_is_no_meeting(self):
        capture = wasapi.Capture(self.mic.id, "")
        block = samples(1, audio.CHUNK_FRAMES)
        events = [(0, index * audio.CHUNK_FRAMES / audio.RATE, block)
                  for index in range(1, 32)]
        capture.error = "unsupported format"
        with self.assertRaisesRegex(audio.AudioDeviceError, "unsupported format"):
            self.replay(capture, events, 2)

    def test_a_device_that_fails_after_the_stop_is_no_error(self):
        capture = wasapi.Capture(self.mic.id, "")

        def opening(**_kwargs):
            capture.stop.set()
            raise OSError("too late")

        self.mic.recorder = opening
        with mock.patch.object(wasapi, "_com", contextlib.nullcontext):
            capture._reader(0, self.fail)
        self.assertEqual(capture.error, "")

    def test_an_unsupported_device_format_is_explained(self):
        capture = wasapi.Capture(self.mic.id, "")
        self.mic.recorder = mock.Mock(side_effect=AssertionError())
        with mock.patch.object(wasapi, "_com", contextlib.nullcontext):
            capture._reader(0, self.fail)
        self.assertIn("format is not supported", capture.error)
        self.assertTrue(capture.stop.is_set())

    def disconnect(self, capture, retry, proposals):
        self.mic.recorder = mock.MagicMock()
        stream = self.mic.recorder.return_value.__enter__.return_value
        stream.record.side_effect = [[1], OSError("unplugged")]
        # Bound the loop even if a regression prevents a proposal.
        attempts = iter(range(8))

        def wait(seconds):
            next(attempts)
            retry(seconds)

        with mock.patch.object(wasapi, "_endpoints",
                               side_effect=[{self.mic.id: self.mic}] + [{}] * 8), \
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
        events = [(0, tick, samples(11, chunk)), ("out", tick, samples(22, chunk)),
                  (0, tick, None), ("out", tick * 2, samples(33, chunk)),
                  (0, tick * 3, samples(44, chunk)), ("out", tick * 3, samples(55, chunk))]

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
                       ("out", tick * 4, samples(77, chunk))])
        with mock.patch.object(audio, "sound", return_value=audio.DSHOW), \
                mock.patch.object(wasapi, "Capture", return_value=capture), \
                mock.patch.object(wasapi, "time", perf_counter=lambda: 0), \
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

    def test_a_moved_output_is_a_gap_from_the_last_check_up_to_the_stop(self):
        capture = wasapi.Capture(self.mic.id, "")
        chunk = audio.CHUNK_FRAMES
        tick = chunk / audio.RATE
        events = [(0, tick, samples(1, chunk)), ("out", tick, samples(2, chunk)),
                  (0, tick * 2, samples(1, chunk)), ("out", tick * 2, samples(2, chunk)),
                  (1, tick, "laptop")]
        written, warnings = self.replay(capture, events, tick * 2)
        self.assertEqual(written, audio.interleave_mono(
            samples(1, 2 * chunk), samples(2, 2 * chunk)))
        self.assertEqual(capture.gaps, [(1, tick, 2 * tick)])
        self.assertEqual(len(warnings), 1)

    def test_moving_to_an_output_that_is_already_recorded_is_no_gap(self):
        capture = wasapi.Capture(self.mic.id, "")
        chunk = audio.CHUNK_FRAMES
        tick = chunk / audio.RATE
        events = [(side, tick * index, samples(1, chunk))
                  for index in (1, 2) for side in (0, "out", "laptop")]
        events += [(1, tick, "laptop"), (0, tick * 3, samples(1, chunk)),
                   ("laptop", tick * 3, samples(3, chunk))]
        written, warnings = self.replay(capture, events, tick * 3)
        self.assertEqual(written, audio.interleave_mono(
            samples(1, 3 * chunk), samples(2, 2 * chunk) + samples(3, chunk)))
        self.assertEqual((capture.gaps, warnings), ([], []))

    def replay(self, capture, events, end):
        """Run a capture on packets that have already been read."""
        def packet(timeout):
            if not events:
                raise queue.Empty
            if len(events) == 1:
                capture.stop.set()
            return events.pop(0)

        capture.packets.get = packet
        clock = iter([0, end])
        written, warnings = [], []
        with mock.patch.object(wasapi, "time", perf_counter=lambda: next(clock)), \
                mock.patch.object(capture, "_reader"):
            capture.run(lambda block: written.append(block) or True,
                        warnings.append, self.fail)
        return b"".join(written), warnings


class Libraries(DikteTest):
    def load(self, declared):
        """Import a SoundCard that declares PROPVARIANT with `declared` bytes."""
        class PropVariant:
            def __init__(self):
                self.ptr = None

        self.memory = {}

        def allocate(size):
            self.memory["block"] = bytearray(b"\xab" * size)
            return self.memory["block"]

        def move(target, source, size):
            target[:size] = source[:size]

        mf = SimpleNamespace(
            _PropVariant=PropVariant,
            _ffi=SimpleNamespace(sizeof=lambda _name: declared,
                                 cast=lambda _type, pointer: pointer, memmove=move),
            _ole32=SimpleNamespace(CoTaskMemAlloc=allocate))
        card = SimpleNamespace(mediafoundation=mf)
        with mock.patch.dict(sys.modules, {"numpy": mock.Mock(), "soundcard": card,
                                           "soundcard.mediafoundation": mf}):
            self.assertIs(wasapi._libraries()[0], card)
        return PropVariant()

    def test_a_property_gets_all_the_memory_windows_writes(self):
        self.assertEqual(self.load(16).ptr, bytes(24))

    def test_a_soundcard_with_the_right_size_is_left_alone(self):
        self.assertIsNone(self.load(24).ptr)

    def test_the_output_for_calls_is_asked_for_by_its_role(self):
        def default(_this, flow, role, found):
            found[0] = {(0, 0): "speakers", (0, 2): "headset"}[flow, role]
            return 0

        enum = mock.MagicMock()
        enum.__enter__.return_value = enum
        enum._ptr[0][0].lpVtbl.GetDefaultAudioEndpoint = default
        enum._device_id = lambda found: found[0]
        mf = mock.Mock(_DeviceEnumerator=lambda: enum)
        mf._ffi.new = lambda _type: [None]
        card = SimpleNamespace(mediafoundation=mf)
        with mock.patch.dict(sys.modules, {"soundcard": card,
                                           "soundcard.mediafoundation": mf}):
            self.assertEqual(wasapi._call_output(), "headset")
            mf._com.release.assert_called_once_with(["headset"])
            mf._com.check_error.side_effect = RuntimeError("not found")
            self.assertEqual(wasapi._call_output(), "")


class Timing(DikteTest):
    def test_two_outputs_with_sound_are_mixed_without_wrapping(self):
        clock = wasapi.Timeline()
        clock.put(0, 2, samples(7, 2))
        clock.put(1, 2, array.array("h", [100, 30000]).tobytes())
        clock.put("laptop", 2, array.array("h", [20, 30000]).tobytes())
        self.assertEqual(clock.take(2), audio.interleave_mono(
            samples(7, 2), array.array("h", [120, 32767]).tobytes()))

    def test_an_idle_output_leaves_silence_at_the_right_time(self):
        clock = wasapi.Timeline()
        block = audio.CHUNK_FRAMES
        clock.put(0, block * 2, samples(11, block * 2))
        clock.put(1, block * 2, samples(22, block))
        self.assertEqual(clock.take(block), audio.interleave_mono(
            samples(11, block), samples(0, block)))
        self.assertEqual(clock.take(block), audio.interleave_mono(
            samples(11, block), samples(22, block)))

    def test_a_late_packet_loses_no_samples(self):
        clock = wasapi.Timeline()
        block = audio.CHUNK_FRAMES
        spoken = array.array("h", range(1, 30 * block + 1))
        heard = array.array("h")
        for index in range(30):
            # One 30 ms late before a second has passed, and one after it.
            late = audio.RATE * 30 // 1000 if index in (3, 22) else 0
            clock.put(0, (index + 1) * block + late,
                      spoken[index * block:(index + 1) * block].tobytes())
            if index > 1:
                heard.frombytes(clock.take(block))
        heard.frombytes(clock.take(2 * block))
        self.assertEqual(heard[::2], spoken)

    def test_words_after_a_stall_on_an_idle_output_are_kept(self):
        block = audio.CHUNK_FRAMES
        spoken = array.array("h", range(1, 30 * block + 1))
        for stalled in (9, 12, 16, 30):
            with self.subTest(blocks=stalled):
                clock = wasapi.Timeline()
                heard = array.array("h")
                # All the idle time of the stall arrives when it ends.
                stamps = (list(range(1, 21)) + [20 + stalled] * stalled
                          + list(range(21 + stalled, 51 + stalled)))
                for index, stamp in enumerate(stamps):
                    due = stamp * block - wasapi.LATE_FRAMES - clock.frame
                    if due > 0:
                        heard.frombytes(clock.take(due))
                    word = index - 20 - stalled
                    clock.put("out", stamp * block, samples(0, block) if word < 0 else
                              spoken[word * block:(word + 1) * block].tobytes())
                heard.frombytes(clock.take(wasapi.LATE_FRAMES))
                theirs = heard[1::2]
                self.assertEqual(theirs[(20 + stalled) * block:], spoken)

    def test_a_lasting_offset_is_corrected_within_a_second(self):
        # The device dropped 30 ms: everything after it belongs that much later.
        clock = wasapi.Timeline()
        block = audio.CHUNK_FRAMES
        missing = audio.RATE * 30 // 1000
        for index in range(1, 20):
            clock.put(0, index * block + (missing if index > 3 else 0),
                      samples(1, block))
        self.assertEqual(len(clock.pending[0]) // 2, 19 * block + missing)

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
