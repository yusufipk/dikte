"""What `dikte phone` hands the Android app."""

import base64
import contextlib
import io
import json
import os
import zlib
from unittest import mock

from dikte import cli
from dikte import phone
from tests.support import DikteTest


def decode(link):
    if isinstance(link, tuple):
        link = link[0]
    data = link.removeprefix(phone.SCHEME + "z")
    return json.loads(zlib.decompress(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))))


class Payload(DikteTest):
    def test_openrouter_transcription_and_custom_cleanup(self):
        conf = self.config(
            transcribe_provider="openrouter", openrouter_api_key="or-key",
            openrouter_transcribe_model="a/b", openrouter_backup_model="c/d",
            cleanup_provider="custom", custom_base_url="http://ev:8317/v1",
            custom_api_key="c-key", cleanup_custom_model="luna", language="tr")
        data = decode(phone.link(conf))
        self.assertEqual(data["t"], {"p": "OPENROUTER", "u": "https://openrouter.ai/api/v1",
                                     "k": "or-key", "m": "a/b", "b": "c/d"})
        self.assertEqual(data["c"], {"p": "CUSTOM", "u": "http://ev:8317/v1",
                                     "k": "c-key", "m": "luna"})
        self.assertEqual((data["v"], data["ce"], data["l"]), (1, True, "tr"))
        self.assertEqual(phone.notes(conf), [])

    def test_groq_preset_keeps_its_name(self):
        conf = self.config(transcribe_provider="custom", transcribe_custom_preset="groq",
                           groq_api_key="g", groq_transcribe_model="whisper-large-v3-turbo")
        step = decode(phone.link(conf))["t"]
        self.assertEqual((step["p"], step["k"], step["m"]),
                         ("GROQ", "g", "whisper-large-v3-turbo"))

    def test_what_the_phone_cannot_do_is_left_out(self):
        conf = self.config(transcribe_provider="local", cleanup_provider="claude")
        data = decode(phone.link(conf))
        self.assertNotIn("t", data)
        self.assertNotIn("c", data)
        self.assertEqual(len(phone.notes(conf)), 2)
        # Google AI Studio hears audio only inside a chat message.
        conf = self.config(transcribe_provider="custom", transcribe_custom_preset="gemini",
                           gemini_api_key="x")
        self.assertNotIn("t", decode(phone.link(conf)))
        # AssemblyAI hears it on a path of its own.
        conf = self.config(transcribe_provider="assemblyai", assemblyai_api_key="x")
        self.assertNotIn("t", decode(phone.link(conf)))

    def test_a_step_without_its_key_or_on_localhost_is_not_sent(self):
        # It would wipe a phone setting that works.
        conf = self.config(transcribe_provider="openrouter", openrouter_api_key="",
                           cleanup_provider="custom", custom_base_url="http://localhost:8080/v1")
        data = decode(phone.link(conf))
        self.assertNotIn("t", data)
        self.assertNotIn("c", data)

    def test_backup_is_cleared_when_this_machine_has_none(self):
        conf = self.config(transcribe_provider="openrouter", openrouter_api_key="k",
                           openrouter_backup_model="")
        self.assertEqual(decode(phone.link(conf))["t"]["b"], "")

    def test_a_dictionary_too_big_for_one_code_is_left_out(self):
        conf = self.config(openrouter_api_key="k",
                           transcribe_prompt=", ".join(os.urandom(8).hex() for _ in range(400)))
        link, trimmed = phone.link(conf)
        self.assertTrue(trimmed)
        self.assertLessEqual(len(link), phone.QR_LIMIT)
        self.assertNotIn("d", decode(link))

    def test_cleanup_switched_off_is_not_a_skipped_step(self):
        conf = self.config(cleanup_enabled=False, cleanup_provider="claude")
        self.assertFalse(decode(phone.link(conf))["ce"])
        self.assertFalse(any("cleanup" in line for line in phone.notes(conf)))


class Command(DikteTest):
    def test_link_flag_prints_the_link(self):
        self.config(openrouter_api_key="k").save()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.run(["phone", "--link"]), 0)
        self.assertTrue(stdout.getvalue().startswith(phone.SCHEME))

    def test_link_reaches_qrencode_on_stdin_not_argv(self):
        with mock.patch("shutil.which", return_value="/usr/bin/qrencode"), \
                mock.patch("subprocess.run") as run, \
                mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((0, 0))), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            run.return_value.returncode = 0
            run.return_value.stdout = b"##\n"
            self.assertEqual(cli.run(["phone"]), 0)
        args, kwargs = run.call_args
        self.assertTrue(kwargs["input"].startswith(phone.SCHEME.encode()))
        self.assertFalse(any(phone.SCHEME in a for a in args[0]))

    def test_a_code_wider_than_the_terminal_is_refused(self):
        wide = mock.Mock(returncode=0, stdout=("\x1b[47m" + "█" * 100 + "\x1b[0m\n").encode() * 10)
        with mock.patch("shutil.which", return_value="/usr/bin/qrencode"), \
                mock.patch("subprocess.run", return_value=wide), \
                mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 40))), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(cli.run(["phone"]), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("--png", stderr.getvalue())

    def test_png_is_private(self):
        path = self.path("qr.png")
        png = mock.Mock(returncode=0, stdout=b"PNG")
        with mock.patch("shutil.which", return_value="/usr/bin/qrencode"), \
                mock.patch("subprocess.run", return_value=png), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.run(["phone", "--png", str(path)]), 0)
        self.assertEqual(path.read_bytes(), b"PNG")
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_without_qrencode_it_says_what_to_do(self):
        stderr = io.StringIO()
        with mock.patch("shutil.which", return_value=None), contextlib.redirect_stderr(stderr):
            self.assertEqual(cli.run(["phone"]), 1)
        self.assertIn("--link", stderr.getvalue())
