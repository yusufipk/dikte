"""Two-stage local draft preview: audio snapshot, LocalAgreement, overlay, and E2E."""

import http.server
import io
import json
import socketserver
import threading
import time
import unittest
import urllib.request
import wave
from unittest import mock

from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication

from dikte import audio
from dikte import draft
from dikte import ggml
from dikte import overlay
from dikte import worker
from tests.support import DikteTest, make_wav, speech

_app = QApplication.instance() or QApplication([])
_REAL_URLOPEN = urllib.request.urlopen
_REAL_BUILD_OPENER = urllib.request.build_opener


class _FakeProc:
    def __init__(self, pid=22222):
        self.pid = pid
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.returncode = -9


class AudioSnapshotTests(unittest.TestCase):
    def test_snapshot_pcm_frame_aligned_and_wav_bytes(self):
        rec = audio.Recorder()
        # 1.5 seconds of 16kHz s16le mono = 48000 bytes, plus 1 stray odd byte
        pcm_1500ms = b"\x01\x02" * (audio.RATE + audio.RATE // 2) + b"\xff"
        with rec._lock:
            rec._buffer.extend(pcm_1500ms)

        full_pcm, full_dur = rec.snapshot_pcm()
        self.assertEqual(len(full_pcm) % 2, 0)
        self.assertEqual(len(full_pcm), (audio.RATE + audio.RATE // 2) * 2)
        self.assertAlmostEqual(full_dur, 1.5, places=3)

        tail_pcm, tail_dur = rec.snapshot_pcm(max_seconds=0.5)
        self.assertEqual(len(tail_pcm), (audio.RATE // 2) * 2)
        self.assertAlmostEqual(tail_dur, 0.5, places=3)

        wav_bytes = audio.pcm_to_wav_bytes(tail_pcm)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), audio.RATE)
            self.assertEqual(wf.readframes(wf.getnframes()), tail_pcm)


class LocalAgreementTests(unittest.TestCase):
    def test_overlap_seam_deduplication_and_subset_handling(self):
        agg = draft.LocalAgreement()
        self.assertEqual(agg.update("Hello, world this"), "Hello, world this")
        self.assertEqual(agg.update("world this is a test"), "Hello, world this is a test")
        # Strict subset of existing tail should not duplicate
        self.assertEqual(agg.update("is a test"), "Hello, world this is a test")
        # New continuation with punctuation seam
        self.assertEqual(agg.update("a test. Done!"), "Hello, world this is a test. Done!")


class OverlayPreviewTests(unittest.TestCase):
    def test_preview_across_recording_busy_done_and_note_fallback(self):
        pill = overlay.Overlay()
        self.addCleanup(pill.close)
        self.addCleanup(pill.deleteLater)

        pill.show_recording()
        pill.set_note("Selected (10 chars): hello")
        self.assertEqual(pill._bottom_lines(), ["Selected (10 chars): hello"])

        long_text = " ".join(f"word{i}" for i in range(40))
        pill.set_preview(long_text)
        lines = pill._bottom_lines()
        self.assertEqual(len(lines), overlay.NOTE_LINES)
        self.assertTrue(lines[0].startswith("\u2026 "))
        self.assertIn("word39", lines[-1])

        # Render in recording state
        self.assertFalse(pill.grab().isNull())

        # Transition to busy preserves preview and renders it
        pill.show_busy("Transcribing...")
        self.assertEqual(pill.state, "busy")
        self.assertEqual(len(pill._bottom_lines()), overlay.NOTE_LINES)
        self.assertFalse(pill.grab().isNull())

        # Done clears preview
        pill.show_done("Ready")
        self.assertEqual(pill.preview, "")
        self.assertEqual(pill._bottom_lines(), [])


class DraftConfigAndArgsTests(DikteTest):
    def test_local_draft_ready_and_cpu_only_args(self):
        bin_dir = self.path("data", "dikte", "bin", "whisper")
        bin_dir.mkdir(parents=True, exist_ok=True)
        exe_name = "whisper-server.exe" if ggml.sys.platform == "win32" else "whisper-server"
        exe = bin_dir / exe_name
        exe.write_bytes(b"bin")
        exe.chmod(0o755)

        models_dir = self.path("data", "dikte", "models", "whisper")
        models_dir.mkdir(parents=True, exist_ok=True)
        main_model = models_dir / "ggml-large-v3-turbo-q5_0.bin"
        draft_model = models_dir / "ggml-base-q5_1.bin"
        main_model.write_bytes(b"main")
        draft_model.write_bytes(b"draft")

        conf = self.config(
            transcribe_provider="local",
            local_binary=str(exe),
            local_model="ggml-large-v3-turbo-q5_0.bin",
            local_draft_preview=False,
            local_draft_model="ggml-base-q5_1.bin",
        )
        self.assertFalse(conf.local_draft_ready())

        conf["local_draft_preview"] = True
        self.assertTrue(conf.local_draft_ready())

        # Must be False if draft model == main model
        conf["local_draft_model"] = "ggml-large-v3-turbo-q5_0.bin"
        self.assertFalse(conf.local_draft_ready())

        # Verify CPU-only args (-ng) and capped threads
        conf["local_draft_model"] = "ggml-base-q5_1.bin"
        conf["local_threads"] = 16
        conf.apply_local()
        args = ggml._whisper_draft_args(ggml.whisper_draft.settings())
        self.assertIn("-ng", args)
        t_idx = args.index("-t")
        self.assertLessEqual(int(args[t_idx + 1]), 4)


class _DraftHandler(http.server.BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.seen.append(self.path)
        raw = json.dumps({"text": "draft hello world"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format, *args):
        pass


class _MainWhisperHandler(http.server.BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.seen.append(self.path)
        time.sleep(0.15)
        raw = json.dumps({"text": "Final accurate transcript."}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format, *args):
        pass


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class DualServerDraftE2ETests(DikteTest):
    def test_live_and_stop_draft_then_stage2_main_whisper_paste(self):
        _DraftHandler.seen = []
        _MainWhisperHandler.seen = []
        draft_srv = _ThreadingHTTPServer(("127.0.0.1", 0), _DraftHandler)
        main_srv = _ThreadingHTTPServer(("127.0.0.1", 0), _MainWhisperHandler)
        threading.Thread(target=draft_srv.serve_forever, daemon=True).start()
        threading.Thread(target=main_srv.serve_forever, daemon=True).start()
        self.addCleanup(draft_srv.server_close)
        self.addCleanup(draft_srv.shutdown)
        self.addCleanup(main_srv.server_close)
        self.addCleanup(main_srv.shutdown)

        draft_server = ggml.Server(ggml.WHISPER, lambda s: ["whisper-server"],
                                   {"model": "ggml-base-q5_1.bin"})
        draft_server._proc = _FakeProc(101)
        draft_server._port = draft_srv.server_address[1]
        draft_server._key = draft_server._settings_key()

        main_server = ggml.Server(ggml.WHISPER, lambda s: ["whisper-server"],
                                  {"model": "ggml-large-v3-turbo-q5_0.bin"})
        main_server._proc = _FakeProc(102)
        main_server._port = main_srv.server_address[1]
        main_server._key = main_server._settings_key()

        conf = self.config(
            transcribe_provider="local",
            local_model="ggml-large-v3-turbo-q5_0.bin",
            local_draft_preview=True,
            local_draft_model="ggml-base-q5_1.bin",
            cleanup_enabled=False,
            language="en",
            auto_paste=False,
            skip_silent=False,
            filter_hallucinations=False,
        )

        pill = overlay.Overlay()
        self.addCleanup(pill.close)
        self.addCleanup(pill.deleteLater)
        pill.show_recording()

        rec = audio.Recorder()
        raw_pcm = speech(1.5)
        with rec._lock:
            rec._buffer.extend(raw_pcm)

        ctrl = draft.DraftPreviewController(conf)
        self.addCleanup(ctrl.cancel)

        pasted = []
        with mock.patch.object(urllib.request, "urlopen", _REAL_URLOPEN), \
                mock.patch.object(urllib.request, "build_opener", _REAL_BUILD_OPENER), \
                mock.patch.object(conf, "local_draft_ready", return_value=True), \
                mock.patch.object(ggml, "whisper_draft", draft_server), \
                mock.patch.object(ggml, "whisper", main_server), \
                mock.patch("dikte.paste.copy", side_effect=pasted.append):
            loop = QEventLoop()

            def _on_preview(*_):
                loop.quit()

            ctrl.preview_ready.connect(_on_preview)
            try:
                ctrl.start(rec, pill, run_id=1)
                ctrl._on_tick()
                deadline = time.monotonic() + 10.0
                while not pill.preview and time.monotonic() < deadline:
                    remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
                    QTimer.singleShot(min(50, remaining_ms), loop.quit)
                    loop.exec()
                _app.processEvents()
            finally:
                ctrl.preview_ready.disconnect(_on_preview)

            # Stage 1 draft must never trigger clipboard/paste
            self.assertEqual(pasted, [])
            self.assertEqual(pill.preview, "draft hello world")

            # Stop -> busy overlay keeps draft while Stage-2 runs
            pill.show_busy("Transcribing...")
            ctrl.flush_on_stop(rec, pill, run_id=1)
            _app.processEvents()
            self.assertEqual(pill.state, "busy")

            wav = self.path("final.wav")
            make_wav(wav, raw_pcm)
            pipe = worker.Pipeline(conf)
            finished = []
            pipe.finished.connect(lambda *args: finished.append(args))
            pipe._work(wav, 1.5, [], ask=False, paste_override=False)

        self.assertEqual(len(_MainWhisperHandler.seen), 1)
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0][1], "Final accurate transcript.")
        self.assertEqual(pasted, ["Final accurate transcript."])
        pill.show_done("Done")
        self.assertEqual(pill.preview, "")

    def test_deleted_overlay_runtime_error_is_ignored(self):
        conf = self.config(local_draft_preview=True, transcribe_provider="local")
        ctrl = draft.DraftPreviewController(conf)
        dead = mock.Mock()
        dead.state = "recording"
        dead.set_preview.side_effect = RuntimeError("wrapped C/C++ object deleted")
        with mock.patch.object(conf, "local_draft_ready", return_value=True):
            ctrl.start(mock.Mock(), dead, run_id=7)
            ctrl._apply_preview(7, "hello")
        self.assertIsNone(ctrl._overlay)
