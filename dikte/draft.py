"""The words on the indicator while they are still being said.

Two ways to get them, and neither ever touches the text that is pasted:

* A small second model on the processor, reading the last few seconds
  (LocalAgreement and DraftPreviewController's draft mode).
* The main model itself, on a graphics card fast enough to read the whole
  sentence again every second (LiveText). Slower per step, but the words are the
  ones that will be pasted, which for Turkish a small model does not manage.
"""

import json
import math
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from . import api
from . import audio
from . import ggml
from . import vad

WINDOW_SECONDS = 4.0
STEP_SECONDS = 1.2
MIN_WINDOW_SECONDS = 0.8
SILENCE_DB = -55.0

# The main model reading the sentence again and again.
LIVE_STEP_SECONDS = 0.7
# Whisper hears 30 s at once. Past this much the front is settled and let go,
# at the quietest moment that leaves enough behind to go on with.
LIVE_WINDOW_SECONDS = 20.0
LIVE_KEEP_SECONDS = 4.0
LIVE_EARLIEST_CUT_SECONDS = 8.0
# A step slower than this keeps the final transcript waiting behind it, so the
# rest of the recording goes without.
LIVE_SLOWEST_SECONDS = 2.5
BLOCK_SECONDS = audio.CHUNK_FRAMES / audio.RATE

_EDGE_PUNCT = re.compile(r"^[^\w]+|[^\w]+$", re.UNICODE)


def _norm_word(word):
    return _EDGE_PUNCT.sub("", word).lower()


def _pcm_rms_db(pcm):
    if len(pcm) < 2:
        return -120.0
    _, rms = audio.chunk_levels(pcm)
    if rms <= 0:
        return -120.0
    return 20.0 * math.log10(rms)


def _multipart_wav(fields, wav_bytes, filename="draft.wav"):
    boundary = f"----dikte-{secrets.token_hex(12)}"
    out = bytearray()
    for name, value in fields:
        out += f"--{boundary}\r\n".encode("utf-8")
        out += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
        out += f"{value}\r\n".encode("utf-8")
    out += f"--{boundary}\r\n".encode("utf-8")
    out += (
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode("utf-8")
    out += wav_bytes + b"\r\n"
    out += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def transcribe_draft_bytes(wav_bytes, model, language="", prompt="", timeout=10.0,
                           server=None):
    """Send in-memory WAV bytes to a local whisper server, the draft one unless told."""
    server = server or ggml.whisper_draft
    with server.busy():
        base_url = server.serve()
        fields = [("model", model), ("response_format", "json")]
        if language and language != "auto":
            fields.append(("language", language))
        if prompt:
            fields.append(("prompt", prompt))
        body, ctype = _multipart_wav(fields, wav_bytes)
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/audio/transcriptions",
            data=body,
            headers={"Content-Type": ctype},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return api._local_text(str(payload.get("text") or "")).strip()


class LiveText:
    """The whole recording so far, read again at every step by the main model.

    Reading it all again is what lets a word heard wrong at first come out right
    once the rest of the sentence is there. What two readings in a row agree on,
    from the start, counts as settled; the rest is shown as still moving.
    """

    def __init__(self, listen):
        self._listen = listen     # pcm -> text
        self._head = []           # words of the audio already let go
        self._block = 0           # the first capture block still being read
        self._heard = 0           # blocks there were at the last reading
        self._last = []
        self.settled = 0          # how many of the words are settled
        self.words = []

    def step(self, recorder):
        """Read again. True when there is something new to show."""
        pcm, rms = recorder.snapshot_since(self._block)
        fresh = rms[max(0, self._heard - self._block):]
        if not fresh or max(vad.to_db(value) for value in fresh) < SILENCE_DB:
            return False
        if vad.is_silent(vad.analyse(rms, BLOCK_SECONDS), SILENCE_DB):
            return False
        self._heard = self._block + len(rms)
        if len(rms) * BLOCK_SECONDS > LIVE_WINDOW_SECONDS:
            cut = self._quietest(rms)
            self._head += self._read(pcm[:cut * audio.CHUNK_BYTES], cut)
            self._block += cut
            self._last = []
            pcm, rms = pcm[cut * audio.CHUNK_BYTES:], rms[cut:]
        words = self._read(pcm, len(rms))
        agreed = 0
        for old, new in zip(self._last, words):
            if _norm_word(old) != _norm_word(new):
                break
            agreed += 1
        self._last = words
        self.words = self._head + words
        self.settled = len(self._head) + agreed
        return bool(self.words)

    def _read(self, pcm, blocks):
        text = self._listen(pcm)
        if not text or vad.looks_like_hallucination(text, blocks * BLOCK_SECONDS):
            return []
        words = text.split()
        # Cut off in the middle of a word, which whisper writes as "yaz-".
        return words[:-1] if words[-1].endswith("-") else words

    @staticmethod
    def _quietest(rms):
        """The block in the middle of the quietest third of a second."""
        first = int(LIVE_EARLIEST_CUT_SECONDS / BLOCK_SECONDS)
        last = len(rms) - int(LIVE_KEEP_SECONDS / BLOCK_SECONDS)
        return min(range(first, last), key=lambda at: sum(rms[at - 2:at + 3]))


class LocalAgreement:
    """Stabilize overlapping sliding-window transcripts with seam deduplication."""

    def __init__(self):
        self._words = []

    @property
    def text(self):
        return " ".join(self._words)

    def reset(self):
        self._words = []

    def update(self, window_text):
        """Merge a new sliding-window transcript into the accumulated draft."""
        incoming = [w for w in (window_text or "").split() if w]
        if not incoming:
            return self.text
        if not self._words:
            self._words = incoming
            return self.text

        norm_existing = [_norm_word(w) for w in self._words]
        norm_incoming = [_norm_word(w) for w in incoming]

        # 1. Exact contiguous subset in existing tail: nothing new to merge.
        tail_len = len(norm_incoming)
        if len(norm_existing) >= tail_len:
            for start in range(len(norm_existing) - tail_len, -1, -1):
                if norm_existing[start:start + tail_len] == norm_incoming:
                    return self.text

        # 2. Align overlapping windows by matching anchor words in the recent tail.
        # Prefer longer matches near the seam, allowing small revisions at the end
        # of existing words or mid-word clips at the start of incoming words.
        n_ex = len(norm_existing)
        n_in = len(norm_incoming)
        best = None
        min_i = max(0, n_ex - 24)
        max_j = min(n_in, 3)

        for i in range(n_ex - 1, min_i - 1, -1):
            for j in range(max_j):
                if not norm_existing[i] or norm_existing[i] != norm_incoming[j]:
                    continue
                k = 0
                while (
                    i + k < n_ex
                    and j + k < n_in
                    and norm_existing[i + k]
                    and norm_existing[i + k] == norm_incoming[j + k]
                ):
                    k += 1
                trailing = n_ex - (i + k)
                if trailing > 3:
                    continue
                if k == 1 and trailing > 1:
                    continue
                if k == 1 and j > 0 and trailing > 0:
                    continue
                score = (k, -trailing, -j, i)
                if best is None or score > best[0]:
                    best = (score, i, j, k)

        if best is not None:
            _, i, j, k = best
            merged_anchor = [
                self._words[i + m] if len(self._words[i + m]) > len(incoming[j + m]) else incoming[j + m]
                for m in range(k)
            ]
            self._words = self._words[:i] + merged_anchor + incoming[j + k:]
            return self.text

        # 3. Mid-word start on the very first incoming word with no full anchor word.
        if (
            norm_existing[-1]
            and norm_incoming[0]
            and len(norm_incoming[0]) >= 3
            and norm_existing[-1].endswith(norm_incoming[0])
        ):
            self._words.extend(incoming[1:])
            return self.text

        self._words.extend(incoming)
        return self.text


class DraftPreviewController(QObject):
    """Single-flight live draft preview controller guarded by run_id and seq."""

    preview_ready = pyqtSignal(int, int, str)
    live_ready = pyqtSignal(int, str, str)   # run, settled words, moving words

    def __init__(self, conf, parent=None):
        super().__init__(parent)
        self.conf = conf
        self._run_id = 0
        self._seq = 0
        self._last_applied_seq = 0
        self._in_flight = 0
        self._overlay = None
        self._recorder = None
        self._stabilizer = LocalAgreement()
        self._live = None
        self._lock = threading.Lock()
        self._timer = QTimer(self)
        self._timer.setInterval(int(STEP_SECONDS * 1000))
        self._timer.timeout.connect(self._on_tick)
        self.preview_ready.connect(self._apply_preview)
        self.live_ready.connect(self._apply_live)

    def start(self, recorder, overlay, run_id=None):
        self.cancel()
        if not callable(getattr(self.conf, "local_draft_ready", None)):
            return None
        live = self.conf.local_live_ready()
        if not live and not self.conf.local_draft_ready():
            return None
        if getattr(overlay, "state", None) == "meeting":
            return None
        with self._lock:
            if run_id is None:
                run_id = self._run_id + 1
            self._run_id = run_id
            self._last_applied_seq = 0
            self._recorder = recorder
            self._overlay = overlay
            self._in_flight = 0
            self._stabilizer.reset()
            self._live = self._live_text() if live else None
        self._timer.setInterval(int(
            (LIVE_STEP_SECONDS if live else STEP_SECONDS) * 1000))
        self._timer.start()
        return run_id

    def _live_text(self):
        # Read once, here on the window's thread: the settings may be edited
        # while the recording runs.
        model, language = self.conf["local_model"], self.conf["language"]
        prompt = self.conf.dictionary_hint()
        return LiveText(lambda pcm: transcribe_draft_bytes(
            audio.pcm_to_wav_bytes(pcm), model, language=language, prompt=prompt,
            timeout=30.0, server=ggml.whisper))

    def stop_and_flush(self, recorder, overlay, run_id=None):
        self._timer.stop()
        with self._lock:
            if run_id is None:
                run_id = self._run_id
            if self._run_id != run_id or self._overlay is None:
                return None
            live = self._live is not None
        if live:
            # The final transcript is next on this same server, and one more
            # reading for the indicator would only stand in its way.
            return run_id
        self._dispatch(recorder, run_id, final_flush=True)
        return run_id

    def flush_on_stop(self, recorder, overlay, run_id=None):
        return self.stop_and_flush(recorder, overlay, run_id=run_id)

    def cancel(self, run_id=None):
        with self._lock:
            if run_id is not None and self._run_id != run_id:
                return False
            self._run_id += 1
            self._last_applied_seq = 0
            self._recorder = None
            self._overlay = None
            self._in_flight = 0
            self._stabilizer.reset()
            self._live = None
        self._timer.stop()
        return True

    def _on_tick(self):
        with self._lock:
            run_id = self._run_id
            recorder = self._recorder
            live = self._live
        if recorder is None or getattr(recorder, "paused", False):
            return
        if live is not None:
            self._dispatch_live(live, recorder, run_id)
            return
        self._dispatch(recorder, run_id, final_flush=False)

    def _dispatch_live(self, live, recorder, run_id):
        with self._lock:
            if self._live is not live or self._in_flight > 0:
                return
            self._in_flight += 1

        def work():
            slow = False
            try:
                # Loading the model is not the step's fault, and happens once.
                ggml.whisper.serve()
                began = time.monotonic()
                fresh = live.step(recorder)
                slow = time.monotonic() - began > LIVE_SLOWEST_SECONDS
            except (OSError, ValueError, ggml.LocalError):
                return
            finally:
                with self._lock:
                    # Left counted when it was too slow, so no step follows it.
                    if self._live is live and not slow:
                        self._in_flight = 0
            if fresh:
                self.live_ready.emit(run_id, " ".join(live.words[:live.settled]),
                                     " ".join(live.words[live.settled:]))

        threading.Thread(target=work, daemon=True).start()

    def _apply_live(self, run_id, settled, moving):
        with self._lock:
            if self._run_id != run_id or self._overlay is None:
                return
            overlay = self._overlay
        try:
            overlay.set_preview(f"{settled} {moving}".strip(),
                                moving=len(moving.split()))
        except RuntimeError:
            self.cancel(run_id)

    def _dispatch(self, recorder, run_id, final_flush=False):
        if not callable(getattr(self.conf, "local_draft_ready", None)):
            return
        if not self.conf.local_draft_ready():
            return
        with self._lock:
            if self._run_id != run_id or (self._in_flight > 0 and not final_flush):
                return
            self._seq += 1
            seq = self._seq
            self._in_flight += 1

        pcm, duration = recorder.snapshot_pcm(WINDOW_SECONDS)
        if duration < MIN_WINDOW_SECONDS or _pcm_rms_db(pcm) < SILENCE_DB:
            with self._lock:
                if self._run_id == run_id:
                    self._in_flight = max(0, self._in_flight - 1)
            return

        wav_bytes = audio.pcm_to_wav_bytes(pcm)
        model = self.conf["local_draft_model"]
        language = self.conf["language"]
        prompt = self.conf.dictionary_hint() if hasattr(self.conf, "dictionary_hint") else ""

        def work():
            text = ""
            try:
                chunk = transcribe_draft_bytes(
                    wav_bytes, model, language=language, prompt=prompt
                )
                with self._lock:
                    if self._run_id != run_id or seq < self._last_applied_seq:
                        return
                    self._last_applied_seq = seq
                    text = self._stabilizer.update(chunk)
            except (OSError, ValueError, ggml.LocalError, urllib.error.URLError):
                return
            finally:
                with self._lock:
                    if self._run_id == run_id:
                        self._in_flight = max(0, self._in_flight - 1)
            if text:
                self.preview_ready.emit(run_id, seq, text)

        threading.Thread(target=work, daemon=True).start()

    def _apply_preview(self, run_id, seq_or_text, text=None):
        if text is None:
            seq = None
            text = seq_or_text
        else:
            seq = seq_or_text
        with self._lock:
            if self._run_id != run_id or self._overlay is None:
                return
            if seq is not None and seq < self._last_applied_seq:
                return
            overlay = self._overlay
        try:
            overlay.set_preview(text)
        except RuntimeError:
            self.cancel(run_id)
