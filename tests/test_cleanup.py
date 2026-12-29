"""Who cleans the transcript up, and what they are asked.

The CLIs are faked at subprocess.Popen: what the tests read is the argument
list each one is given, where the answer is picked up from, and what happens to
the chain when the program is missing, slow or unhappy. The OpenRouter path is
the one that was always there and is checked here only for still being taken.
"""

import os
import subprocess
import unittest
from unittest import mock

from dikte import api
from dikte import cleanup
from dikte import ggml
from dikte import profiles
from tests.support import DikteTest, fake_urlopen, sent_json, url_error
from tests.test_api import FakeServer, chat_reply


def fake_cli(stdout="", code=0, stderr="", last_message="", inputs=None):
    """Stand in for subprocess.Popen.

    _output hands the process a temporary file for each stream, so the fake
    writes into those, plus the file Codex would have written on its way out.
    """
    calls = []

    def popen(cmd, **kwargs):
        calls.append(cmd)
        if inputs is not None:
            inputs.append(kwargs["stdin"].read().decode("utf-8"))
        kwargs["stdout"].write(stdout.encode("utf-8"))
        kwargs["stderr"].write(stderr.encode("utf-8"))
        if last_message and "-o" in cmd:
            with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as fh:
                fh.write(last_message)
        proc = mock.Mock()
        proc.returncode = code
        return proc

    return mock.patch.object(subprocess, "Popen", side_effect=popen), calls


class Provider(DikteTest):
    def test_the_default_is_still_openrouter(self):
        self.assertEqual(cleanup.provider(self.config()), "openrouter")

    def test_a_provider_this_version_does_not_have(self):
        self.assertEqual(
            cleanup.provider(self.config(cleanup_provider="ollama")), "openrouter")

    def test_each_one_is_recognised(self):
        for name in cleanup.PROVIDERS:
            with self.subTest(name=name):
                self.assertEqual(
                    cleanup.provider(self.config(cleanup_provider=name)), name)

    def test_what_each_one_runs(self):
        self.assertEqual(cleanup.executable("claude"), "claude")
        self.assertEqual(cleanup.executable("codex"), "codex")
        self.assertEqual(cleanup.executable("agy"), "agy")
        self.assertEqual(cleanup.executable("openrouter"), "")
        self.assertEqual(cleanup.executable("gemini"), "")
        self.assertEqual(cleanup.executable("opencode"), "")
        self.assertEqual(cleanup.executable("deepseek"), "")

    def test_the_model_named_in_the_history_is_the_one_that_did_it(self):
        self.assertEqual(cleanup.model(self.config(cleanup_model="some/model")),
                         "some/model")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="claude")), "haiku")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="claude",
                                      cleanup_claude_model="opus")), "opus")
        # Codex on its own default has no model id to report, only a name.
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="codex")), "codex")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="codex",
                                      cleanup_codex_model="gpt-5.4")), "gpt-5.4")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="gemini")),
            "gemini-3.5-flash-lite")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="deepseek")),
            "deepseek-flash")
        # Antigravity is left on its own default the way Codex is.
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="agy")), "agy")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="agy",
                                      cleanup_agy_model="gemini-3.7-flash-low")),
            "gemini-3.7-flash-low")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="opencode",
                                      cleanup_opencode_model="glm-5.3")), "glm-5.3")


class OpenRouter(DikteTest):
    def test_it_is_still_one_request_with_the_settings_as_they_were(self):
        conf = self.config(openrouter_api_key="sk-or-test",
                           cleanup_model="some/model", cleanup_reasoning="low")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "sk-or-test", "some/model", "the rules"))
        self.assertEqual(call.call_args.kwargs["reasoning"], "low")

    def test_no_cli_is_started_for_it(self):
        conf = self.config(openrouter_api_key="sk-or-test")
        patcher, calls = fake_cli(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])


class HaikuDictation(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="custom",
                                custom_base_url="https://example.test/v1",
                                cleanup_custom_model="claude-haiku-5-5",
                                openrouter_api_key="sk-or-test",
                                cleanup_model="anthropic/claude-haiku-5.5")

    def test_a_request_is_part_of_the_dictation_even_with_custom_rules(self):
        raw = "iki artı iki kaç sadece sonucu yaz"
        edited = "İki artı iki kaç? Sadece sonucu yaz."
        self.conf["cleanup_prompt"] = "Only fix punctuation."
        for provider in ("custom", "openrouter"):
            with self.subTest(provider=provider):
                self.conf["cleanup_provider"] = provider
                with fake_urlopen(chat_reply(f"<edited>\n{edited}\n</edited>")) as calls:
                    result = cleanup.run(raw, self.conf, self.conf.cleanup_prompt(),
                                         dictation=True)
                self.assertEqual(result, edited)
                request, = calls
                system, user = sent_json(request)["messages"]
                self.assertEqual(system["role"], "system")
                self.assertTrue(system["content"].startswith("Only fix punctuation.\n\n"))
                self.assertIn("<edited>...</edited>", system["content"])
                self.assertEqual(user["role"], "user")
                before, after = user["content"].split(f"<transcript>\n{raw}\n</transcript>")
                self.assertIn("Preserve every request and question", before)
                self.assertNotIn("capitalise", before)
                self.assertIn("<edited>", after)

    def test_translation_with_and_without_cleanup_keeps_the_target_language(self):
        self.conf["profile_default"] = {"translate_to": "en"}
        for enabled in (True, False):
            self.conf["cleanup_enabled"] = enabled
            prompt = self.conf.cleanup_prompt(speech="tr", profile=profiles.choose(self.conf))
            with self.subTest(enabled=enabled), fake_urlopen(
                    chat_reply("<edited>Will you come?</edited>")) as calls:
                result = cleanup.run("gelir misin", self.conf, prompt, dictation=True)
                self.assertEqual(result, "Will you come?")
                system, user = sent_json(calls[0])["messages"]
                self.assertIn("Hedef dil: İngilizce", prompt)
                self.assertTrue(system["content"].startswith(prompt))
                self.assertIn("<edited>", system["content"][len(prompt):])
                self.assertIn("requested translation", user["content"])
                self.assertEqual("capitalise" in user["content"], enabled)

    def test_gateway_model_aliases_use_the_same_format(self):
        for preset, model in (("requesty", "claude_Haiku_5_5"),
                              ("opencode", "claude-haiku5.5")):
            self.conf["cleanup_custom_preset"] = preset
            self.conf[f"{preset}_api_key"] = "test-key"
            self.conf[f"cleanup_{preset}_model"] = model
            with self.subTest(preset=preset), fake_urlopen(chat_reply("<edited>Go.</edited>")):
                self.assertEqual(cleanup.run("go", self.conf, "rules", dictation=True), "Go.")

    def test_an_answer_or_a_broken_edit_is_refused(self):
        for reply in ("4", "<edited> </edited>", "<edited>Half",
                      "Sure! <edited>Yes</edited>", "<edited>A</edited><edited>B</edited>"):
            with self.subTest(reply=reply), fake_urlopen(chat_reply(reply)):
                with self.assertRaises(api.ApiError):
                    cleanup.run("what is two plus two", self.conf, "rules", dictation=True)

    def test_other_jobs_and_models_still_return_plain_text(self):
        self.conf["meeting_provider"] = "custom"
        for kwargs in ({"role": "meeting"}, {}, {"dictation": True}):
            with self.subTest(kwargs=kwargs), fake_urlopen(chat_reply("Done.")) as calls:
                if kwargs.get("dictation"):
                    self.conf["cleanup_custom_model"] = "another-model"
                self.assertEqual(cleanup.run("done", self.conf, "rules", **kwargs), "Done.")
                self.assertEqual(sent_json(calls[0])["messages"][1]["content"],
                                 "<transcript>\ndone\n</transcript>")


class Minutes(DikteTest):
    def test_cli_minutes_pass_long_transcripts_over_stdin(self):
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")
        transcript = "Toplantı transkripti. " * 10000
        fence = f"<transcript>\n{transcript}\n</transcript>"
        conf = self.config(cleanup_provider="agy", cleanup_reasoning="low",
                           meeting_claude_model="opus", meeting_codex_model="gpt-5.4",
                           meeting_reasoning="high")
        for provider, flag, model in (("claude", "--model", "opus"),
                                      ("codex", "-m", "gpt-5.4")):
            with self.subTest(provider=provider):
                conf["meeting_provider"] = provider
                inputs = []
                patcher, calls = fake_cli(stdout="Agreed.", last_message="Agreed.",
                                          inputs=inputs)
                with patcher, mock.patch.object(cleanup, "_output",
                                                wraps=cleanup._output) as output:
                    answer = cleanup.run(transcript, conf, "the rules", timeout=600,
                                         role="meeting")
                self.assertEqual(answer, "Agreed.")
                self.assertEqual(output.call_args.args[1], 600)
                cmd, = calls
                self.assertEqual(cmd[0], provider)
                self.assertEqual(cmd[cmd.index(flag) + 1], model)
                self.assertFalse(any(arg.startswith("<transcript>") for arg in cmd))
                if provider == "claude":
                    self.assertEqual(inputs, [fence])
                    self.assertEqual(cmd[cmd.index("--system-prompt") + 1], "the rules")
                    self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
                    self.assertEqual(cmd[cmd.index("--tools") + 1], "")
                else:
                    self.assertEqual(inputs, [f"the rules\n\n---\n\n{fence}"])
                    self.assertEqual(cmd[-1], "-")
                    self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
                    self.assertIn('model_reasoning_effort="high"', cmd)

    def test_custom_minutes_use_the_cleanup_target(self):
        conf = self.config(meeting_provider="custom", meeting_reasoning="high",
                           custom_base_url="https://example.test/v1",
                           cleanup_custom_model="minutes-capable")
        with mock.patch.object(api, "cleanup", return_value="Agreed.") as call:
            cleanup.run("hello", conf, "the rules", timeout=600, role="meeting")
        self.assertEqual(call.call_args.args[2], "minutes-capable")
        self.assertEqual(call.call_args.kwargs["base_url"], "https://example.test/v1")
        self.assertEqual(call.call_args.kwargs["provider"], "custom")
        self.assertEqual(call.call_args.kwargs["reasoning"], "high")
        self.assertEqual(call.call_args.kwargs["timeout"], 600)
        self.assertEqual(cleanup.model(conf, role="meeting"), "minutes-capable")

    def test_local_minutes_keep_the_local_model_settings_and_its_long_timeout(self):
        conf = self.config(meeting_provider="local", meeting_reasoning="high",
                           local_llm_model="local.gguf", local_llm_reasoning="none")
        with mock.patch.object(api, "serving", return_value="http://localhost/v1"), \
                mock.patch.object(api, "cleanup", return_value="Agreed.") as call:
            cleanup.run("hello", conf, "the rules", timeout=600, role="meeting")
        self.assertEqual(call.call_args.args[2], "local.gguf")
        self.assertEqual(call.call_args.kwargs["provider"], "local-llm")
        self.assertEqual(call.call_args.kwargs["reasoning"], "none")
        self.assertEqual(call.call_args.kwargs["timeout"], api.LOCAL_TIMEOUT)
        self.assertEqual(cleanup.model(conf, role="meeting"), "local.gguf")

    def test_unsupported_minutes_provider_never_receives_the_transcript(self):
        conf = self.config(meeting_provider="agy")
        with mock.patch.object(cleanup, "_agy") as agy, \
                mock.patch.object(api, "cleanup") as http:
            with self.assertRaises(cleanup.CleanupError):
                cleanup.run("hello", conf, "the rules", timeout=600, role="meeting")
        agy.assert_not_called()
        http.assert_not_called()

    def test_cli_defaults_for_minutes_are_independent_of_cleanup(self):
        conf = self.config(meeting_provider="codex", cleanup_codex_model="gpt-5.4",
                           cleanup_claude_model="haiku")
        self.assertEqual(cleanup.model(conf, role="meeting"), "codex")
        with mock.patch.object(cleanup, "_codex") as run:
            cleanup.run("hello", conf, "the rules", timeout=600, role="meeting")
        self.assertEqual(run.call_args.args[1], "")
        conf["meeting_provider"] = "claude"
        self.assertEqual(cleanup.model(conf, role="meeting"), "sonnet")


class AtlasCloud(DikteTest):
    def test_it_uses_atlas_cloud_s_endpoint_key_and_model(self):
        conf = self.config(cleanup_provider="custom",
                           cleanup_custom_preset="atlascloud",
                           atlascloud_api_key="sk-atlas-test")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        self.assertEqual(
            call.call_args.args,
            ("uh, done", "sk-atlas-test", "deepseek-ai/deepseek-v4-flash", "the rules"),
        )
        self.assertEqual(call.call_args.kwargs["preset"], "atlascloud")
        self.assertEqual(call.call_args.kwargs["service"], "Atlas Cloud")
        self.assertEqual(call.call_args.kwargs["base_url"],
                         "https://api.atlascloud.ai/v1")


class DeepSeek(DikteTest):
    def test_it_uses_deepseek_s_endpoint_key_and_model(self):
        conf = self.config(cleanup_provider="deepseek",
                           deepseek_api_key="sk-deepseek-test",
                           cleanup_deepseek_model="deepseek-flash",
                           cleanup_reasoning="none")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual(
            (text, key, model, prompt),
            ("uh, done", "sk-deepseek-test", "deepseek-flash", "the rules"),
        )
        self.assertEqual(call.call_args.kwargs["provider"], "custom")
        self.assertEqual(call.call_args.kwargs["preset"], "deepseek")
        self.assertEqual(call.call_args.kwargs["service"], "DeepSeek")
        self.assertEqual(call.call_args.kwargs["base_url"],
                         "https://api.deepseek.com")
        self.assertEqual(call.call_args.kwargs["reasoning"], "none")

    def test_no_cli_is_started_for_it(self):
        conf = self.config(cleanup_provider="deepseek",
                           deepseek_api_key="sk-deepseek-test")
        patcher, calls = fake_cli(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])



class OpenCode(DikteTest):
    def test_it_is_one_request_with_the_settings_as_they_were(self):
        conf = self.config(cleanup_provider="opencode",
                           opencode_api_key="opencode-test-key",
                           cleanup_opencode_model="some/model",
                           cleanup_reasoning="low")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "opencode-test-key", "some/model", "the rules"))
        self.assertEqual(call.call_args.kwargs["reasoning"], "low")
        self.assertEqual(call.call_args.kwargs["provider"], "custom")
        self.assertEqual(call.call_args.kwargs["preset"], "opencode")
        self.assertEqual(call.call_args.kwargs["service"], "OpenCode Go")
        self.assertEqual(call.call_args.kwargs["base_url"],
                         "https://opencode.ai/zen/go/v1")

    def test_no_cli_is_started_for_it(self):
        conf = self.config(cleanup_provider="opencode",
                           opencode_api_key="opencode-test-key")
        patcher, calls = fake_cli(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])


class Requesty(DikteTest):
    def test_it_is_one_request_with_the_settings_as_they_were(self):
        conf = self.config(cleanup_provider="requesty",
                           requesty_api_key="rqsty-test-key",
                           cleanup_requesty_model="some/model",
                           cleanup_reasoning="low")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "rqsty-test-key", "some/model", "the rules"))
        self.assertEqual(call.call_args.kwargs["reasoning"], "low")
        self.assertEqual(call.call_args.kwargs["provider"], "custom")
        self.assertEqual(call.call_args.kwargs["preset"], "requesty")
        self.assertEqual(call.call_args.kwargs["service"], "Requesty")
        self.assertEqual(call.call_args.kwargs["base_url"],
                         "https://router.requesty.ai/v1")

    def test_the_model_recorded_is_its_own(self):
        conf = self.config(cleanup_provider="requesty",
                           cleanup_requesty_model="gpt-5.4-mini")
        self.assertEqual(cleanup.model(conf), "gpt-5.4-mini")

    def test_no_cli_is_started_for_it(self):
        conf = self.config(cleanup_provider="requesty",
                           requesty_api_key="rqsty-test-key")
        patcher, calls = fake_cli(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])


class CustomServer(DikteTest):
    def test_it_is_one_request_to_the_typed_address(self):
        conf = self.config(cleanup_provider="custom",
                           custom_base_url="http://localhost:8000/v1",
                           cleanup_custom_model=" my-model ",
                           cleanup_reasoning="low")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "", "my-model", "the rules"))
        self.assertEqual(call.call_args.kwargs["provider"], "custom")
        self.assertEqual(call.call_args.kwargs["base_url"], "http://localhost:8000/v1")

    def test_an_empty_model_is_recorded_as_the_server_s_own(self):
        conf = self.config(cleanup_provider="custom")
        self.assertEqual(cleanup.model(conf), "custom")
        conf = self.config(cleanup_provider="custom", cleanup_custom_model="qwen3")
        self.assertEqual(cleanup.model(conf), "qwen3")


class GoogleAiStudio(DikteTest):
    """Cleanup over Google's OpenAI-compatible endpoint: one request, no CLI."""

    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="gemini",
                                gemini_api_key="AIza-test")

    def test_it_goes_to_google_with_the_settings_as_they_were(self):
        self.conf["cleanup_reasoning"] = "none"
        with fake_urlopen(chat_reply("Done.")) as calls:
            self.assertEqual(cleanup.run("uh, done", self.conf, "the rules"),
                             "Done.")
        self.assertEqual(
            calls[0].full_url,
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        payload = sent_json(calls[0])
        self.assertEqual(payload["model"], "gemini-3.5-flash-lite")
        self.assertEqual(payload["reasoning_effort"], "minimal")
        self.assertIn("uh, done", payload["messages"][1]["content"])

    def test_the_key_travels_as_a_bearer_token(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(calls[0].get_header("Authorization"), "Bearer AIza-test")

    def test_a_missing_key_names_google_rather_than_openrouter(self):
        self.conf["gemini_api_key"] = ""
        with mock.patch.dict(os.environ, {}, clear=True), \
                self.assertRaises(api.ApiError) as caught:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("Google AI Studio", str(caught.exception))

    def test_no_cli_is_started_for_it(self):
        patcher, calls = fake_cli(stdout="never")
        with patcher, fake_urlopen(chat_reply("Done.")):
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(calls, [])


class ClaudeCode(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="claude")
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run_cleanup(self, text="uh, book it", **kwargs):
        patcher, calls = fake_cli(**kwargs)
        with patcher:
            answer = cleanup.run(text, self.conf, "the rules")
        return answer, calls[0]

    def test_the_transcript_goes_in_fenced_and_the_rules_go_in_as_the_prompt(self):
        answer, cmd = self.run_cleanup(stdout="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertEqual(cmd[0], "claude")
        self.assertIn("<transcript>\nuh, book it\n</transcript>", cmd)
        self.assertEqual(cmd[cmd.index("--system-prompt") + 1], "the rules")
        self.assertEqual(cmd[cmd.index("--model") + 1], "haiku")

    def test_haiku_uses_the_same_dictation_format_as_http(self):
        patcher, calls = fake_cli(stdout="<edited>Say yes.</edited>")
        with patcher:
            answer = cleanup.run("say yes", self.conf, "rules", dictation=True)
        self.assertEqual(answer, "Say yes.")
        cmd, = calls
        self.assertIn("<edited>", cmd[cmd.index("--system-prompt") + 1])
        self.assertIn("<transcript>\nsay yes\n</transcript>", cmd[2])
        patcher, _ = fake_cli(stdout="yes")
        with patcher, self.assertRaises(api.ApiError):
            cleanup.run("say yes", self.conf, "rules", dictation=True)

    def test_it_is_given_nothing_to_run_and_nothing_to_remember(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertIn("--no-session-persistence", cmd)

    def test_the_thinking_setting_is_carried_over_in_its_own_words(self):
        self.conf["cleanup_reasoning"] = "none"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "low")

    def test_no_thinking_setting_means_no_flag(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertNotIn("--effort", cmd)

    def test_a_model_of_your_own(self):
        self.conf["cleanup_claude_model"] = "claude-sonnet-5"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-5")

    def test_an_answer_of_nothing_is_a_failure_rather_than_an_empty_paste(self):
        with self.assertRaises(cleanup.CleanupError):
            self.run_cleanup(stdout="   \n")

    def test_the_last_line_of_the_complaint_is_what_gets_shown(self):
        with self.assertRaises(cleanup.CleanupError) as caught:
            self.run_cleanup(code=1, stderr="a warning\nout of credit\n")
        self.assertEqual(str(caught.exception), "out of credit")

    def test_a_failure_is_the_same_kind_the_chain_already_catches(self):
        # worker, the file transcriber and the meeting all keep the raw
        # transcript when an ApiError comes out of here.
        self.assertTrue(issubclass(cleanup.CleanupError, api.ApiError))

    def test_a_program_that_is_not_installed_says_so_before_running_anything(self):
        self.patch_attr(cleanup.shutil, "which", lambda name: "")
        with self.assertRaises(cleanup.CleanupError) as caught:
            self.run_cleanup(stdout="Book it.")
        self.assertIn("claude", str(caught.exception))

    def test_a_run_that_never_ends_is_killed_with_its_whole_tree(self):
        def popen(cmd, **kwargs):
            proc = mock.Mock()
            proc.wait.side_effect = subprocess.TimeoutExpired(cmd, 180)
            return proc

        with mock.patch.object(subprocess, "Popen", side_effect=popen), \
                mock.patch.object(cleanup.assistant, "kill_tree") as kill:
            with self.assertRaises(cleanup.CleanupError) as caught:
                cleanup.run("uh, book it", self.conf, "the rules")
        self.assertIn("180", str(caught.exception))
        kill.assert_called_once()


class Codex(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="codex")
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run_cleanup(self, text="uh, book it", **kwargs):
        patcher, calls = fake_cli(**kwargs)
        with patcher:
            answer = cleanup.run(text, self.conf, "the rules")
        return answer, calls[0]

    def test_the_rules_ride_in_front_of_the_transcript(self):
        answer, cmd = self.run_cleanup(last_message="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertEqual(cmd[:2], ["codex", "exec"])
        self.assertEqual(cmd[-1],
                         "the rules\n\n---\n\n<transcript>\nuh, book it\n</transcript>")

    def test_the_answer_is_read_from_the_file_rather_than_the_noise_on_stdout(self):
        answer, _ = self.run_cleanup(
            stdout="workdir: /home\nmodel: gpt-5.4\ntokens used 400\n",
            last_message="Book it.",
        )
        self.assertEqual(answer, "Book it.")

    def test_that_file_does_not_stay_behind(self):
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertFalse(os.path.exists(cmd[cmd.index("-o") + 1]))

    def test_it_may_read_but_not_write_and_has_nobody_to_ask(self):
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
        self.assertIn('approval_policy="never"', cmd)
        self.assertIn("--ephemeral", cmd)

    def test_the_model_is_left_alone_until_one_is_typed_in(self):
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertNotIn("-m", cmd)
        self.conf["cleanup_codex_model"] = "gpt-5.4"
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertEqual(cmd[cmd.index("-m") + 1], "gpt-5.4")

    def test_the_thinking_setting_lands_on_the_nearest_rung_codex_has(self):
        self.conf["cleanup_reasoning"] = "xhigh"
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertIn('model_reasoning_effort="high"', cmd)

    def test_an_answer_of_nothing(self):
        with self.assertRaises(cleanup.CleanupError):
            self.run_cleanup(stdout="tokens used 400", last_message="")


class Antigravity(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="agy")
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run_cleanup(self, text="uh, book it", **kwargs):
        patcher, calls = fake_cli(**kwargs)
        with patcher:
            answer = cleanup.run(text, self.conf, "the rules")
        return answer, calls[0]

    def test_the_rules_ride_in_front_of_the_transcript(self):
        answer, cmd = self.run_cleanup(stdout="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertEqual(cmd[0], "agy")
        self.assertEqual(cmd[cmd.index("-p") + 1],
                         "the rules\n\n---\n\n<transcript>\nuh, book it\n</transcript>")

    def test_it_starts_somewhere_of_its_own_and_takes_no_slash_commands(self):
        """Without --new-project agy works in whichever project it was last in."""
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertIn("--new-project", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "text")

    def test_it_is_not_left_to_give_up_before_the_caller_does(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--print-timeout") + 1], "180s")

    def test_the_model_is_left_alone_until_one_is_typed_in(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertNotIn("--model", cmd)
        self.conf["cleanup_agy_model"] = "gemini-3.7-flash-low"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--model") + 1], "gemini-3.7-flash-low")

    def test_the_thinking_setting_lands_on_the_nearest_rung_agy_has(self):
        self.conf["cleanup_reasoning"] = "max"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")

    def test_no_thinking_setting_means_no_flag(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertNotIn("--effort", cmd)

    def test_an_answer_of_nothing_is_a_failure_rather_than_an_empty_paste(self):
        with self.assertRaises(cleanup.CleanupError):
            self.run_cleanup(stdout="   ")

    def test_a_program_that_is_not_installed_says_so_before_running_anything(self):
        self.patch_attr(cleanup.shutil, "which", lambda name: "")
        with self.assertRaises(cleanup.CleanupError) as caught:
            self.run_cleanup(stdout="Book it.")
        self.assertIn("agy", str(caught.exception))


if __name__ == "__main__":
    unittest.main()


class Here(DikteTest):
    """llama.cpp, answering the request OpenRouter answers."""

    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="local",
                                local_llm_model="gemma.gguf")
        self.server = FakeServer()
        self.patch_attr(ggml, "llm", self.server)

    def test_the_address_comes_from_the_server_it_starts(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            self.assertEqual(cleanup.run("uh, done", self.conf, "the rules"),
                             "Done.")
        self.assertEqual(self.server.starts, 1)
        self.assertEqual(calls[0].full_url,
                         "http://127.0.0.1:9999/v1/chat/completions")

    def test_no_key_is_wanted_and_none_is_sent(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertNotIn("Authorization", calls[0].headers)

    def test_thinking_is_turned_off_in_the_words_llama_cpp_uses(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["chat_template_kwargs"],
                         {"enable_thinking": False})

    def test_the_models_own_default_asks_for_nothing(self):
        self.conf["local_llm_reasoning"] = ""
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertNotIn("chat_template_kwargs", sent_json(calls[0]))

    def test_a_reply_longer_than_the_transcript_is_cut_off(self):
        # A small model will repeat the transcript until the context is full,
        # and every one of those tokens is a second of somebody waiting.
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("x" * 4000, self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["max_tokens"], 4000)

    def test_a_short_dictation_still_gets_room_to_answer(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["max_tokens"], 512)

    def test_thinking_is_given_room_of_its_own_rather_than_the_answer_s(self):
        # llama.cpp counts the thinking towards the same ceiling, so a rung that
        # took its budget out of the answer would leave a short dictation with
        # nothing to reply with. On a context roomy enough that the clamp the
        # top rung would otherwise meet is not what is being measured.
        self.patch_attr(ggml, "llm", FakeServer(context=32768))
        for rung, room in api.THINKING_ROOM.items():
            with self.subTest(rung=rung):
                self.conf["local_llm_reasoning"] = rung
                with fake_urlopen(chat_reply("Done.")) as calls:
                    cleanup.run("uh, done", self.conf, "the rules")
                self.assertEqual(sent_json(calls[0])["max_tokens"], 512 + room)

    def test_each_rung_of_the_ladder_thinks_longer_than_the_one_below(self):
        rungs = [api.THINKING_ROOM[name] for name in
                 ("minimal", "low", "medium", "high", "xhigh", "max")]
        self.assertEqual(rungs, sorted(rungs))
        self.assertEqual(len(set(rungs)), len(rungs))

    def test_the_models_own_default_is_given_room_to_think_in_too(self):
        # Nothing is sent, so a template that thinks will think, and the ceiling
        # has to survive that as well.
        self.conf["local_llm_reasoning"] = ""
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["max_tokens"],
                         512 + api.DEFAULT_THINKING_ROOM)

    def test_the_ceiling_stays_under_the_context_the_server_was_started_with(self):
        # Above the context there is no ceiling at all: the runaway would run to
        # the end of the context instead of stopping where this says.
        self.patch_attr(ggml, "llm", FakeServer(context=2048))
        self.conf["local_llm_reasoning"] = "max"
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertLess(sent_json(calls[0])["max_tokens"], 2048)

    def test_the_prompt_keeps_its_share_of_a_small_context(self):
        self.patch_attr(ggml, "llm", FakeServer(context=2048))
        self.conf["local_llm_reasoning"] = "max"
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("x" * 2000, self.conf, "the rules")
        # 2048 less half the characters of prompt and transcript together.
        self.assertEqual(sent_json(calls[0])["max_tokens"],
                         2048 - (len("the rules") + 2000) // 2)

    def test_a_reply_that_was_all_thinking_names_the_setting_that_fixes_it(self):
        reply = {"choices": [{"message": {"content": "", "reasoning": "hmm"}}]}
        with fake_urlopen(reply), self.assertRaises(api.ApiError) as caught:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("Thinking", str(caught.exception))

    def test_a_server_that_will_not_start_is_the_error_shown(self):
        self.patch_attr(ggml, "llm", FakeServer(fails="llama.cpp is not installed"))
        with self.assertRaises(api.ApiError) as caught:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("llama.cpp", str(caught.exception))

    def test_a_server_that_dies_mid_request_says_what_it_printed(self):
        self.patch_attr(ggml, "llm", FakeServer(log="out of memory"))
        with fake_urlopen(url_error("connection reset")):
            with self.assertRaises(api.ApiError) as caught:
                cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("out of memory", str(caught.exception))

    def test_no_cli_is_started_for_it(self):
        patcher, calls = fake_cli(stdout="never")
        with patcher, fake_urlopen(chat_reply("Done.")):
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(calls, [])

