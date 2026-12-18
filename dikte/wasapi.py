"""The two sides of a Windows meeting, on one monotonic clock."""

import contextlib
import ctypes
import queue
import threading
import time

from . import audio
from .i18n import t


def _libraries():
    # A checkout can still dictate, open Settings and list devices without
    # either wheel. SoundCard also loads a CFFI header at import time.
    try:
        import numpy
        import soundcard
    except (ImportError, OSError, RuntimeError) as exc:
        raise OSError(t("Windows meeting recording needs soundcard and numpy. "
                        "Run pip install soundcard numpy.")) from exc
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


def _endpoint(card, side, identifier):
    # A loopback is listed alongside the real microphones, never accept
    # the latter as a substitute for the speakers.
    return next((d for d in card.all_microphones(include_loopback=bool(side))
                 if d.isloopback == bool(side) and d.id == identifier), None)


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


class Timeline:
    """A short playout buffer shared by two independent device clocks."""

    def __init__(self):
        self.frame = 0
        self.pending = [bytearray(), bytearray()]

    def put(self, side, end, pcm):
        # Each packet ends at its arrival time. Keep successive packets
        # contiguous across scheduler jitter, but correct a difference of
        # more than 20 ms before a long call can accumulate seconds of skew.
        buf = self.pending[side]
        offset = end - len(pcm) // 2 - self.frame
        delta = offset - len(buf) // 2
        if not buf or abs(delta) > audio.RATE // 50:
            if delta > 0:
                buf.extend(bytes(delta * 2))
            else:
                pcm = pcm[-delta * 2:]
        buf.extend(pcm)

    def take(self, frames):
        channels = []
        for buf in self.pending:
            size = frames * 2
            channels.append(buf[:size].ljust(size, b"\0"))
            del buf[:size]
        self.frame += frames
        return audio.interleave_mono(*channels)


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
            if _endpoint(self.card, 1, speaker) is None:
                raise OSError(t("Select a connected output in Settings → Meeting."))
            self.ids = [mic.id, speaker]
        except OSError:
            raise
        except Exception as exc:
            raise OSError(t("Could not start recording: {error}", error=exc)) from exc
        self.stop = threading.Event()
        self.packets = queue.Queue(maxsize=2 * audio.QUEUE_BLOCKS)
        self.gaps = []
        self.error = ""

    def _send(self, side, data):
        try:
            self.packets.put((side, time.monotonic(), data), timeout=1)
        except queue.Full:
            self.stop.set()

    def _reader(self, side, ask):
        # Each blocking read, from opening to closing, belongs to its own
        # thread. Waiting for an idle output must never stall the microphone.
        try:
            with _com():
                self._record(side, ask)
        except Exception as exc:
            self.error = str(exc)
            self.stop.set()

    def _record(self, side, ask):
        lost = False
        started = False
        proposal = None
        while not self.stop.is_set():
            try:
                device = _endpoint(self.card, side, self.ids[side])
                if device is None and lost:
                    if side:
                        device = _endpoint(self.card, side, self.card.default_speaker().id)
                    else:
                        candidate = self.card.default_microphone()
                        if candidate.id == self.ids[0]:
                            device = candidate
                        elif proposal is None or proposal.id != candidate.id:
                            proposal = Replacement(candidate)
                            ask(proposal)
                        elif proposal.approved.is_set():
                            device = candidate
                if device is None:
                    raise OSError(t("Audio device disconnected."))
                if self.stop.is_set():
                    return
                with device.recorder(samplerate=audio.RATE,
                                     blocksize=audio.CHUNK_FRAMES) as stream:
                    self.ids[side] = device.id
                    checked = time.monotonic()
                    while not self.stop.is_set():
                        block = stream.record(numframes=audio.CHUNK_FRAMES)
                        if self.stop.is_set():
                            return
                        now = time.monotonic()
                        # Some drivers return silent blocks after removal.
                        if now - checked >= 1:
                            checked = now
                            if _endpoint(self.card, side, device.id) is None:
                                raise OSError(t("Audio device disconnected."))
                        if not len(block):
                            raise OSError(t("Audio device disconnected."))
                        self._send(side, _pcm(block, self.np))
                        started = True
                        lost = False
                        if proposal is not None:
                            ask(None)
                            proposal = None
            except Exception:  # HRESULTs, removed endpoints and failed reads
                if not started:
                    raise
                if not lost and not self.stop.is_set():
                    self._send(side, None)
                    lost = True
                self.stop.wait(1)

    def run(self, write, warn, ask):
        start = time.monotonic()
        timeline = Timeline()
        last = [0, 0]
        missing = [False, False]
        readers = [threading.Thread(target=self._reader, args=(side, ask),
                                    daemon=True) for side in (0, 1)]
        for reader in readers:
            reader.start()

        def gap(side):
            if not missing[side]:
                missing[side] = True
                warn(t("Speaker output disconnected. The gap will be marked.")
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
                    stamp, data = time.monotonic(), b""
                now = round((stamp - start) * audio.RATE)
                # Do not allocate an hour of silence on wake from suspend.
                if now - timeline.frame > audio.STALL_SECONDS * audio.RATE:
                    return
                if self.error and not all(last):
                    return
                if data is None:
                    gap(side)
                elif data:
                    resumed(side, max(last[side], now - len(data) // 2))
                    timeline.put(side, now, data)
                    last[side] = now
                for index in (0, 1):
                    if now - last[index] >= audio.STALL_SECONDS * audio.RATE:
                        gap(index)
                # Leave two blocks for a reader that woke up a little late.
                final = self.stop.is_set() and self.packets.empty()
                due = now if final else now - 2 * audio.CHUNK_FRAMES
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
            for reader in readers:
                reader.join(timeout=0.5)
