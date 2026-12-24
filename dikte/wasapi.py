"""The two sides of a Windows meeting, on one monotonic clock."""

import array
import collections
import contextlib
import ctypes
import queue
import statistics
import threading
import time

from . import audio
from .i18n import t

# How late a reader may come back for its next block without losing audio:
# Windows buffers this much, and the playout waits as long. Seven blocks are
# also the most that can be late without moving the median in Timeline.put.
LATE_FRAMES = 7 * audio.CHUNK_FRAMES

# How many blocks of 2 KB may wait for a disk that stalls: about two minutes of
# a microphone and an output. The meeting ends there with what has been written.
WAITING_BLOCKS = 4096


def _widen_propvariant(mf):
    # SoundCard issue 202: its PROPVARIANT is 8 bytes short on 64-bit, so
    # reading a device's name or channels writes past the end of the buffer.
    size = 24
    if mf._ffi.sizeof("PROPVARIANT") >= size:
        return

    def allocate(self):
        self.ptr = mf._ffi.cast("PROPVARIANT *", mf._ole32.CoTaskMemAlloc(size))
        mf._ffi.memmove(self.ptr, bytes(size), size)

    mf._PropVariant.__init__ = allocate


def _libraries():
    # A checkout can still dictate, open Settings and list devices without
    # either wheel. SoundCard also loads a CFFI header at import time.
    try:
        import numpy
        import soundcard
        from soundcard import mediafoundation
        _widen_propvariant(mediafoundation)
    except (ImportError, OSError, RuntimeError, AttributeError) as exc:
        raise OSError(t("Windows meeting recording needs soundcard and numpy. "
                        "Run pip install soundcard==0.4.6 numpy.")) from exc
    return soundcard, numpy


def outputs():
    try:
        card, _ = _libraries()
        return [(d.id, d.name) for d in card.all_speakers()]
    except Exception:  # SoundCard can also raise a COM error during enumeration.
        return []


def default_output():
    try:
        card, _ = _libraries()
        return card.default_speaker().id
    except Exception:
        return ""


def _microphone(card, target):
    if not target:
        return card.default_microphone()
    # DirectShow's @device_cm_...\wave_{GUID} and WASAPI's
    # {0.0.1.00000000}.{GUID} share the endpoint GUID. SoundCard's own
    # lookup also accepts partial names, unsafe for choosing a microphone.
    devices = card.all_microphones()
    for device in devices:
        if (device.id == target or
                target.lower().endswith("\\wave_" + device.id.rsplit(".", 1)[-1].lower())):
            return device
    matches = [d for d in devices if d.name == target]
    if len(matches) == 1:
        return matches[0]
    raise OSError(t("Select a connected microphone in Settings → Meeting."))


def _endpoints(card, side):
    # A loopback is listed alongside the real microphones, never accept
    # the latter as a substitute for the speakers.
    return {d.id: d for d in card.all_microphones(include_loopback=bool(side))
            if d.isloopback == bool(side)}


def _call_output():
    """The output Windows gives to calls, or '' when it cannot be read.

    It can differ from the default one, and SoundCard only asks for that.
    """
    try:
        from soundcard import mediafoundation as mf
        with mf._DeviceEnumerator() as enum:
            found = mf._ffi.new("IMMDevice **")
            render, communications = 0, 2
            mf._com.check_error(enum._ptr[0][0].lpVtbl.GetDefaultAudioEndpoint(
                enum._ptr[0], render, communications, found))
            try:
                return enum._device_id(found)
            finally:
                mf._com.release(found)
    except Exception:
        return ""


@contextlib.contextmanager
def _com():
    # SoundCard initializes COM on the importing thread only.
    ole = ctypes.windll.ole32
    initialized = ole.CoInitializeEx(None, 0) >= 0
    try:
        yield
    finally:
        if initialized:
            ole.CoUninitialize()


def _pcm(block, np):
    # Asking WASAPI for just one channel loses part of a stereo mix.
    mono = block.mean(axis=1)
    return np.clip(mono * 32768, -32768, 32767).astype("<i2").tobytes()


def _mix(blocks):
    heard = [array.array("h", block) for block in blocks if any(block)]
    if len(heard) < 2:
        return heard[0].tobytes() if heard else blocks[0]
    return array.array("h", (max(-32768, min(32767, sum(frame)))
                             for frame in zip(*heard))).tobytes()


class Timeline:
    """A short playout buffer shared by independent device clocks.

    Side 0 is the microphone. Every other side is an output, and they are
    mixed into the right channel.
    """

    def __init__(self):
        self.frame = 0
        self.pending = collections.defaultdict(bytearray, {0: bytearray()})
        # How far each packet of about the last second was from its place.
        self.recent = collections.defaultdict(
            lambda: collections.deque(maxlen=audio.RATE // audio.CHUNK_FRAMES))
        # Any other side starts where its next packet arrives.
        self.running = set()

    def put(self, side, end, pcm):
        # A packet that arrives late lost nothing, so successive packets stay
        # contiguous, even after the playout has run a side dry: placing the
        # first one by its time would push the late ones behind it too far
        # back. Only a median over the last second more than 15 ms out is
        # corrected, for clock drift and for what Windows dropped. Both sides
        # drifting apart at that limit stay within 40 ms.
        buf, recent = self.pending[side], self.recent[side]
        delta = end - len(pcm) // 2 - self.frame - len(buf) // 2
        if side in self.running:
            if delta < 0 and not any(pcm):
                # SoundCard makes up zeros for the time an output was idle, all
                # at once after a stall. Those the playout has already filled
                # in would push the next words back, to be cut off later.
                pcm, delta = pcm[-delta * 2:], 0
            recent.append(delta)
            delta = round(statistics.median(recent))
            if len(recent) < recent.maxlen or abs(delta) <= audio.RATE * 15 // 1000:
                delta = 0
            delta = max(delta, -(len(pcm) // 2))
            for index in range(len(recent)):
                recent[index] -= delta
        else:
            recent.clear()
            self.running.add(side)
        if delta > 0:
            buf.extend(bytes(delta * 2))
        else:
            pcm = pcm[-delta * 2:]
        buf.extend(pcm)

    def take(self, frames):
        channels = []
        size = frames * 2
        for buf in self.pending.values():
            channels.append(buf[:size].ljust(size, b"\0"))
            del buf[:size]
        self.frame += frames
        return audio.interleave_mono(channels[0], _mix(channels[1:] or [bytes(size)]))


class Replacement:
    """One approval applies to exactly one device during one interruption."""

    def __init__(self, device):
        self.id = device.id
        self.name = device.name
        self.approved = threading.Event()


class Capture:
    def __init__(self, microphone, output):
        self.card, self.np = _libraries()
        try:
            mic = _microphone(self.card, microphone)
            speaker = output or self.card.default_speaker().id
            if speaker not in _endpoints(self.card, 1):
                raise OSError(t("Select a connected output in Settings → Meeting."))
            self.ids = [mic.id, speaker]  # the second one is being followed
            self.output = output  # empty to follow the Windows default
            self.calls = ""  # the Windows default for calls, while it is used
        except OSError:
            raise
        except Exception as exc:
            raise OSError(t("Could not start recording: {error}", error=exc)) from exc
        self.stop = threading.Event()
        self.readers = {}
        self.lock = threading.Lock()
        self.packets = queue.Queue(maxsize=WAITING_BLOCKS)
        self.gaps = []
        self.error = ""

    def _send(self, packet):
        try:
            self.packets.put_nowait(packet)
        except queue.Full:
            self.stop.set()

    def _start(self, side, ask, started=True):
        with self.lock:
            if side not in self.readers:
                self.readers[side] = threading.Thread(
                    target=self._reader, args=(side, ask, started), daemon=True)
                self.readers[side].start()

    def _follow(self, listed, since, ask):
        # Only the reader of the followed output calls this, and handing over
        # to another one is the last thing it does. The defaults only stand in
        # for a chosen output while that is away.
        if self.output in listed:
            speaker, self.calls = self.output, ""
        else:
            speaker, self.calls = self.card.default_speaker().id, _call_output()
            if self.calls:
                self._start(self.calls, ask)
        if speaker != self.ids[1]:
            self._send((1, since, speaker))
            self._start(speaker, ask)
            self.ids[1] = speaker

    def _reader(self, side, ask, started=False):
        # Each blocking read, from opening to closing, belongs to its own
        # thread. Waiting for an idle output must never stall the microphone.
        try:
            with _com():
                self._record(side, ask, started)
        except Exception as exc:
            if not self.stop.is_set():
                # SoundCard checks the device's format with bare asserts.
                self.error = str(exc) or t("The audio device's format is not supported.")
                self.stop.set()

    def _record(self, side, ask, started=False):
        """Record the microphone (0) or, by its id, an output.

        Windows does not say which output a call plays on, and the call may
        stay where it was or be silent just now. So an output that has been
        in use is recorded until the meeting ends, whenever it is connected.
        Only a device the meeting starts with has to open at once.
        """
        lost = False
        pause = 1
        failures = 0  # opens in a row that gave no block
        proposal = None
        since = time.perf_counter()  # when the device was last known to work
        while not self.stop.is_set():
            try:
                listed = _endpoints(self.card, side)
                if not listed:
                    # Asking for a default raises then.
                    failures, pause = 0, 1
                if side == self.ids[1]:
                    self._follow(listed, since, ask)
                device = listed.get(side or self.ids[0])
                if device is None and lost and not side:
                    candidate = self.card.default_microphone()
                    if candidate.id == self.ids[0]:
                        device = candidate
                    elif proposal is None or proposal.id != candidate.id:
                        proposal = Replacement(candidate)
                        ask(proposal)
                    elif proposal.approved.is_set():
                        device = candidate
                if device is None:
                    failures = 0
                    pause = 1
                    raise OSError(t("Audio device disconnected."))
                if self.stop.is_set():
                    return
                failures += 1
                with device.recorder(samplerate=audio.RATE,
                                     blocksize=LATE_FRAMES) as stream:
                    if side == 0:
                        self.ids[0] = device.id
                    since = checked = time.perf_counter()
                    while not self.stop.is_set():
                        block = stream.record(numframes=audio.CHUNK_FRAMES)
                        # Before anything slow: this is where the block ends.
                        # monotonic() moves in 16 ms steps on Python 3.12.
                        now = time.perf_counter()
                        if self.stop.is_set():
                            return
                        if not len(block):
                            raise OSError(t("Audio device disconnected."))
                        self._send((side, now, _pcm(block, self.np)))
                        started = True
                        lost = False
                        failures = 0
                        # Windows moves a call to another output at once. A
                        # microphone gets a second to return before the offer.
                        pause = 0.1 if side else 1
                        if proposal is not None:
                            ask(None)
                            proposal = None
                        # Counted from the end of the last check, or slow ones
                        # would leave no time to read in between.
                        if now - checked < 1:
                            continue
                        # Some drivers return silent blocks after removal.
                        listed = _endpoints(self.card, side)
                        if device.id not in listed:
                            # It may have been silent since the last check.
                            self._send((side, since, None))
                            lost = True
                            raise OSError(t("Audio device disconnected."))
                        if side == self.ids[1]:
                            self._follow(listed, since, ask)
                        since = now
                        checked = time.perf_counter()
            except Exception:  # HRESULTs, removed endpoints and failed reads
                if not started:
                    raise
                if not lost and not self.stop.is_set():
                    since = time.perf_counter()
                    self._send((side, since, None))
                    lost = True
                self.stop.wait(pause)
                # One that is there but will not open is tried less and less
                # often: SoundCard 0.4.6 leaks a little on every such try.
                pause = min(2 ** failures, 10)

    def run(self, write, warn, ask):
        start = time.perf_counter()
        timeline = Timeline()
        last = [0, 0]
        missing = [False, False]
        followed = self.ids[1]
        for side in (0, followed):
            self._start(side, ask, started=False)

        def gap(side):
            if not missing[side]:
                missing[side] = True
                warn(t("Speaker output disconnected or changed. The gap will be marked.")
                     if side else t("Microphone disconnected. The gap will be marked."))

        def resumed(side, frame):
            if missing[side]:
                self.gaps.append((side, last[side] / audio.RATE, frame / audio.RATE))
                missing[side] = False

        try:
            while True:
                try:
                    side, stamp, data = self.packets.get(timeout=0.025)
                except queue.Empty:
                    side, stamp, data = 0, time.perf_counter(), b""
                now = round((stamp - start) * audio.RATE)
                # Do not allocate an hour of silence on wake from suspend.
                if now - timeline.frame > audio.STALL_SECONDS * audio.RATE:
                    return
                if side == 1:
                    followed, data = data, None
                    if followed in timeline.running:
                        continue  # already recorded, nothing is missing
                elif data is None:
                    timeline.running.discard(side)
                elif data:
                    timeline.put(side, now, data)
                if side not in (0, 1, followed):
                    # Not known to carry the call, so it has no gaps to mark.
                    if data is None and side == self.calls:
                        warn(t("The output Windows uses for calls disconnected or "
                               "cannot be recorded. If your call plays there, part "
                               "of the other side will be missing."))
                    continue
                channel = 1 if side else 0
                if data is None:
                    gap(channel)
                    last[channel] = min(last[channel], now)
                    continue  # an earlier stamp is no time to end on
                if data:
                    resumed(channel, max(last[channel], now - len(data) // 2))
                    last[channel] = now
                for index in (0, 1):
                    if now - last[index] >= audio.STALL_SECONDS * audio.RATE:
                        gap(index)
                final = self.stop.is_set() and self.packets.empty()
                if self.error and not all(last):
                    raise audio.AudioDeviceError(self.error)
                due = now if final else now - LATE_FRAMES
                while due - timeline.frame >= (1 if final else audio.CHUNK_FRAMES):
                    if not write(timeline.take(min(audio.CHUNK_FRAMES, due - timeline.frame))):
                        return
                if final:
                    return
        finally:
            self.stop.set()
            for index in (0, 1):
                if last[index] < timeline.frame:
                    resumed(index, timeline.frame)
            for reader in list(self.readers.values()):
                reader.join(timeout=0.5)
