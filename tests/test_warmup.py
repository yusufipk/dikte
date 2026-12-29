"""Speculative server wake and local LLM prompt prefill on recording start."""

import http.server
import json
import socketserver
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

_REAL_URLOPEN = urllib.request.urlopen
_REAL_BUILD_OPENER = urllib.request.build_opener

from PyQt6.QtWidgets import QApplication

from dikte import api
from dikte import app
from dikte import ggml
from dikte import paste
from dikte import worker
from tests.support import DikteTest, fake_urlopen, make_wav, sent_json, speech

_app = QApplication.instance() or QApplication([])


class _FakeProc:
    def __init__(self, pid=12345):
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


class ServerWarmStateTests(unittest.TestCase):
    def setUp(self):
        self.server = ggml.Server(ggml.LLAMA, lambda s: ["llama-server"], {"model": "m.gguf"})

    def test_touch_refreshes_used_only_when_running(self):
        self.assertFalse(self.server.touch())
        self.server._proc = _FakeProc()
        self.server._used = 10.0
        with mock.patch.object(ggml.time, "monotonic", return_value=42.5):
            self.assertTrue(self.server.touch())
        self.assertEqual(self.server._used, 42.5)

    def test_claim_and_clear_warm_key_lifecycle(self):
        key = ("m.gguf", "sys prompt")
        # Not running -> skipped
        self.assertFalse(self.server.claim_warm_key(key))

        self.server._proc = _FakeProc()
        # Busy -> skipped
        with self.server.busy():
            self.assertFalse(self.server.claim_warm_key(key))

        # Running and idle -> claimed once per process/key
        self.assertTrue(self.server.claim_warm_key(key))
        self.assertFalse(self.server.claim_warm_key(key))

        # Clear releases the key
        self.server.clear_warm_key(key)
        self.assertTrue(self.server.claim_warm_key(key))

        # Stop resets _warmed_key
        with mock.patch.object(self.server, "_forget"):
            self.server._stop_now()
        self.assertIsNone(self.server._warmed_key)


class ApiPromptCacheTests(DikteTest):
    def test_cleanup_sets_cache_prompt_only_for_local_llm(self):
        reply = {"choices": [{"message": {"content": "Hello."}, "finish_reason": "stop"}]}
        with fake_urlopen(reply) as seen:
            api.cleanup("hello", "", "m.gguf", "Tidy.", reasoning="none",
                        base_url="http://127.0.0.1:8080/v1", provider="local-llm")
        local_body = sent_json(seen[0])
        self.assertTrue(local_body.get("cache_prompt"))

        with fake_urlopen(reply) as seen:
            api.cleanup("hello", "sk-test", "openai/gpt-4o", "Tidy.", reasoning="none",
                        provider="openrouter")
        cloud_body = sent_json(seen[0])
        self.assertNotIn("cache_prompt", cloud_body)

    def test_warm_local_prompt_payload_and_error_handling(self):
        reply = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
        with fake_urlopen(reply) as seen:
            ok = api.warm_local_prompt("http://127.0.0.1:8080/v1", "gemma.gguf", "Tidy.")
        self.assertTrue(ok)
        body = sent_json(seen[0])
        self.assertEqual(body["model"], "gemma.gguf")
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["max_tokens"], 1)
        self.assertTrue(body["cache_prompt"])
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(body["messages"][0]["content"], "Tidy.")
        self.assertEqual(body["messages"][1]["content"], "<transcript>\nok\n</transcript>")

        with fake_urlopen(reply) as seen:
            ok = api.warm_local_prompt("http://127.0.0.1:8080/v1", "gemma.gguf", "Tidy.", reasoning="low")
        self.assertTrue(ok)
        self.assertEqual(sent_json(seen[0])["chat_template_kwargs"], {"enable_thinking": True})

        with fake_urlopen(urllib.error.URLError("down")):
            self.assertFalse(api.warm_local_prompt("http://127.0.0.1:8080/v1", "gemma.gguf", "Tidy."))


class _LocalLlmHandler(http.server.BaseHTTPRequestHandler):
    requests_seen = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length)
        if self.path.endswith("/audio/transcriptions"):
            self.requests_seen.append((self.path, None))
            reply = {"text": "hello world"}
        else:
            body = json.loads(raw_body.decode("utf-8"))
            self.requests_seen.append((self.path, body))
            reply = {"choices": [{"message": {"content": "Hello world."}, "finish_reason": "stop"}]}
        raw = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format, *args):
        pass


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class RecordingWarmupTests(DikteTest):
    def _make_dikte(self, conf_overrides):
        conf = self.config(**conf_overrides)
        d = app.Dikte.__new__(app.Dikte)
        d.app = _app
        d.conf = conf
        d.recorder = mock.Mock()
        d.recorder.active = True
        d.cues = mock.Mock()
        d.cues.enabled = False
        d.elapsed = mock.Mock()
        d.ticker = mock.Mock()
        d.output_mute = mock.Mock()
        d.front_before = None
        d.profile_before = None
        d._front_watch = None
        d._run_id = 0
        d._heard = False
        d.paused = False
        d._paused_ms = 0
        d._paused_at = 0
        d._muted = False
        d._unmuting = 0
        d._meeting_pending = False
        d._start_cue_run = None
        d._stop_held_since = None
        d.recorder_owner = None
        return d

    def test_cloud_providers_are_noop(self):
        d = self._make_dikte({
            "transcribe_provider": "openrouter",
            "cleanup_provider": "openrouter",
            "cleanup_enabled": True,
        })
        with mock.patch.object(ggml.whisper, "touch") as w_touch, \
                mock.patch.object(ggml.whisper, "serve") as w_serve, \
                mock.patch.object(ggml.llm, "touch") as l_touch, \
                mock.patch.object(ggml.llm, "serve") as l_serve:
            d._begin_recording(app.DICTATION)
            time.sleep(0.05)
        w_touch.assert_not_called()
        w_serve.assert_not_called()
        l_touch.assert_not_called()
        l_serve.assert_not_called()

    def test_e2e_recording_warmup_then_pipeline_cleanup(self):
        _LocalLlmHandler.requests_seen = []
        srv = _ThreadingHTTPServer(("127.0.0.1", 0), _LocalLlmHandler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)

        base_url = f"http://127.0.0.1:{port}/v1"
        d = self._make_dikte({
            "transcribe_provider": "local",
            "local_model": "ggml-tiny.bin",
            "cleanup_provider": "local",
            "local_llm_model": "gemma.gguf",
            "cleanup_enabled": True,
            "language": "en",
            "auto_paste": False,
            "skip_silent": False,
            "filter_hallucinations": False,
        })

        llm_server = ggml.Server(ggml.LLAMA, lambda s: ["llama-server"],
                                 {"model": "gemma.gguf", "context": 8192})
        llm_server._proc = _FakeProc()
        llm_server._port = port
        llm_server._key = llm_server._settings_key()

        whisper_server = ggml.Server(ggml.WHISPER, lambda s: ["whisper-server"], {"model": "ggml-tiny.bin"})
        whisper_server._proc = _FakeProc()
        whisper_server._port = port
        whisper_server._key = whisper_server._settings_key()

        with mock.patch.object(urllib.request, "urlopen", _REAL_URLOPEN), \
                mock.patch.object(urllib.request, "build_opener", _REAL_BUILD_OPENER), \
                mock.patch.object(d.conf, "local_whisper_ready", return_value=True), \
                mock.patch.object(d.conf, "local_llm_ready", return_value=True), \
                mock.patch.object(ggml, "whisper", whisper_server), \
                mock.patch.object(ggml, "llm", llm_server), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "copy_bytes"), \
                mock.patch.object(paste, "press"), \
                mock.patch.object(paste, "read_clipboard", return_value=None):
            d._begin_recording(app.DICTATION)
            deadline = time.monotonic() + 3.0
            while not _LocalLlmHandler.requests_seen and time.monotonic() < deadline:
                time.sleep(0.02)

            # Second recording with same prompt should NOT re-prefill
            d._begin_recording(app.DICTATION)
            time.sleep(0.05)

            self.assertEqual(len(_LocalLlmHandler.requests_seen), 1)
            warm_path, warm_body = _LocalLlmHandler.requests_seen[0]
            self.assertEqual(warm_path, "/v1/chat/completions")
            self.assertEqual(warm_body["max_tokens"], 1)
            self.assertTrue(warm_body["cache_prompt"])

            # Now run Pipeline._work against the same local servers
            wav = self.path("clip.wav")
            make_wav(wav, speech(0.5))
            pipe = worker.Pipeline(d.conf)
            finished = []
            failed = []
            pipe.finished.connect(lambda *args: finished.append(args))
            pipe.failed.connect(failed.append)
            pipe._work(wav, 0.5, [], ask=False, paste_override=False)

        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0][1], "Hello world.")
        # Request 1: warmup, Request 2: whisper /audio/transcriptions, Request 3: cleanup
        self.assertGreaterEqual(len(_LocalLlmHandler.requests_seen), 2)
        cleanup_path, cleanup_body = _LocalLlmHandler.requests_seen[-1]
        self.assertEqual(cleanup_path, "/v1/chat/completions")
        self.assertTrue(cleanup_body["cache_prompt"])
        self.assertEqual(cleanup_body["messages"][0]["content"], warm_body["messages"][0]["content"])
