"""The terminal interface, which is the part a script depends on.

Output is a contract as much as an interface: --json prints one object on
stdout, progress goes to stderr so it never lands in a pipe, and the exit code
says which of the four things happened. Nothing here starts an instance; the
socket is faked, and everything that runs locally runs for real.
"""

import contextlib
import io
import json
import os
import sys
import unittest
import webbrowser
from typing import ClassVar
from unittest import mock

from dikte import audio
from dikte import cleanup
from dikte import cli
from dikte import config as cfg
from dikte import ggml
from dikte import hotkey
from dikte import hub
from dikte import ipc
from dikte import paste
from dikte import update
from tests.support import DikteTest, fake_urlopen, only_these_tools, url_error


class Options:
    """The parsed command line, as much of it as the printers read."""

    def __init__(self, **values):
        self.json = False
        self.quiet = False
        for key, value in values.items():
            setattr(self, key, value)


@contextlib.contextmanager
def captured():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class Printing(unittest.TestCase):
    def test_plain_output_is_the_thing_a_person_wanted(self):
        with captured() as (out, err):
            code = cli.out(Options(), {"ok": True, "text": "hello"}, "hello")
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "hello")
        self.assertEqual(err.getvalue(), "")

    def test_json_output_is_one_object(self):
        with captured() as (out, _):
            cli.out(Options(json=True), {"ok": True, "text": "hello"}, "hello")
        self.assertEqual(json.loads(out.getvalue()), {"ok": True, "text": "hello"})

    def test_nothing_to_say_prints_nothing(self):
        with captured() as (out, _):
            cli.out(Options(), {"ok": True})
        self.assertEqual(out.getvalue(), "")

    def test_progress_never_reaches_stdout(self):
        with captured() as (out, err):
            cli.note(Options(), "Transcribing…")
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Transcribing…", err.getvalue())

    def test_quiet_keeps_progress_off_stderr_too(self):
        with captured() as (_, err):
            cli.note(Options(quiet=True), "Transcribing…")
        self.assertEqual(err.getvalue(), "")

    def test_a_failure_goes_to_stderr_and_returns_one(self):
        with captured() as (out, err):
            code = cli.fail(Options(), "no microphone")
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("no microphone", err.getvalue())

    def test_a_failure_as_json_stays_on_stdout(self):
        with captured() as (out, err):
            code = cli.fail(Options(json=True), "no microphone", 3, running=False)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out.getvalue()),
                         {"ok": False, "error": "no microphone", "running": False})
        self.assertEqual(err.getvalue(), "")


class Coerce(unittest.TestCase):
    """A value off the command line, in the type the setting is stored as."""

    def test_a_string_stays_a_string(self):
        self.assertEqual(cli._coerce("cleanup_model", "some/model"), "some/model")

    def test_the_words_that_mean_true(self):
        for raw in ("1", "true", "TRUE", "yes", "on", " True "):
            with self.subTest(raw=raw):
                self.assertIs(cli._coerce("cleanup_enabled", raw), True)

    def test_the_words_that_mean_false(self):
        for raw in ("0", "false", "no", "off"):
            with self.subTest(raw=raw):
                self.assertIs(cli._coerce("cleanup_enabled", raw), False)

    def test_anything_else_is_not_a_boolean(self):
        with self.assertRaises(ValueError):
            cli._coerce("cleanup_enabled", "maybe")

    def test_a_whole_number(self):
        self.assertEqual(cli._coerce("history_limit", "50"), 50)
        self.assertEqual(cli._coerce("history_limit", "50.9"), 50)

    def test_a_number_with_a_fraction(self):
        self.assertEqual(cli._coerce("silence_db", "-42.5"), -42.5)

    def test_something_that_is_not_a_number(self):
        with self.assertRaises(ValueError):
            cli._coerce("history_limit", "lots")

    def test_a_boolean_is_settled_before_it_is_read_as_a_number(self):
        """bool is a subclass of int, so the order of the checks matters."""
        self.assertIs(cli._coerce("cleanup_enabled", "1"), True)


class Masking(unittest.TestCase):
    def test_a_key_is_shown_by_its_last_four(self):
        self.assertEqual(cli._mask("openai_api_key", "sk-abcdefgh1234"), "…1234")

    def test_an_empty_key_is_not_masked_into_something(self):
        self.assertEqual(cli._mask("openai_api_key", ""), "")

    def test_anything_that_is_not_a_key_is_shown(self):
        self.assertEqual(cli._mask("cleanup_model", "some/model"), "some/model")

    def test_both_keys_are_covered(self):
        for key in cli.SECRET_KEYS:
            with self.subTest(key=key):
                self.assertTrue(cli._mask(key, "sk-secret").startswith("…"))


class Parser(unittest.TestCase):
    """Every verb has to parse, and keep the flag that was typed before it."""

    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_no_verb_uses_the_plain_gui_command(self):
        # argparse leaves the dest as None; run() selects home.
        opts = self.parse()
        self.assertIsNone(opts.verb)
        self.assertEqual(opts.func, cli.cmd_plain)

    def test_every_global_shortcut_runs_a_verb_that_exists(self):
        """A shortcut registers a command line; a verb the parser never heard of
        is a key that does nothing at all when it is pressed."""
        for name, spec in hotkey.SHORTCUTS.items():
            with self.subTest(name=name):
                opts = self.parse(spec.verb)
                self.assertTrue(callable(opts.func))

    def test_remove_help_explains_the_default_removes_all_dictation_keys(self):
        with captured() as (output, _), self.assertRaises(SystemExit):
            self.parse("shortcut", "remove", "--help")
        self.assertIn("all dictation shortcuts", " ".join(output.getvalue().split()))

    def test_every_shortcut_can_be_installed_and_removed_by_name(self):
        for name in hotkey.SHORTCUTS:
            with self.subTest(name=name):
                self.assertEqual(self.parse("shortcut", "install", name).which,
                                 name)
                self.assertEqual(self.parse("shortcut", "remove", name).which,
                                 name)

    def test_every_verb_is_wired_to_something(self):
        for verb in ("record", "toggle", "start", "stop", "pause", "cancel", "start-over", "ask",
                     "session", "transcribe", "meeting", "meetings", "history",
                     "config", "prompt", "devices", "models", "test-key",
                     "doctor", "shortcut", "status", "settings", "restart",
                     "quit", "help"):
            with self.subTest(verb=verb):
                argv = [verb]
                if verb == "transcribe":
                    argv.append("clip.mp3")
                opts = self.parse(*argv)
                self.assertEqual(opts.verb, verb)
                self.assertTrue(callable(opts.func))

    def test_the_old_spellings_still_parse(self):
        for verb in ("ask-cancel", "ask-reset", "meeting-cancel"):
            with self.subTest(verb=verb):
                self.assertEqual(self.parse(verb).verb, verb)

    def test_a_flag_typed_before_the_verb_survives(self):
        self.assertTrue(self.parse("--json", "status").json)

    def test_a_flag_typed_after_the_verb_works_too(self):
        self.assertTrue(self.parse("status", "--json").json)

    def test_a_flag_before_the_verb_is_not_overwritten_by_the_default(self):
        opts = self.parse("--quiet", "record")
        self.assertTrue(opts.quiet)

    def test_a_command_to_the_agent_is_taken_as_written(self):
        opts = self.parse("ask", "book", "it", "for", "Thursday")
        self.assertEqual(opts.text, ["book", "it", "for", "Thursday"])

    def test_a_command_with_no_text_is_a_recording(self):
        self.assertEqual(self.parse("ask").text, [])

    def test_the_subcommands_of_a_group(self):
        self.assertEqual(self.parse("config", "get", "cleanup_model").key,
                         "cleanup_model")
        self.assertEqual(self.parse("history", "list", "--limit", "5").limit, 5)
        self.assertEqual(self.parse("meetings", "show", "3").which, "3")

    def test_a_group_with_no_subcommand_asks_for_one(self):
        with captured():
            self.assertEqual(self.parse("config").func(Options()), 2)

    def test_the_three_way_flags_start_out_undecided(self):
        """--cleanup and --no-cleanup both given as nothing means the setting."""
        opts = self.parse("transcribe", "clip.mp3")
        self.assertIsNone(opts.cleanup)
        self.assertIsNone(opts.timestamps)
        self.assertFalse(self.parse("transcribe", "clip.mp3", "--no-cleanup").cleanup)
        self.assertTrue(self.parse("transcribe", "clip.mp3", "--cleanup").cleanup)

    def test_a_setting_that_is_not_a_choice_is_refused(self):
        with self.assertRaises(SystemExit), captured():
            self.parse("models", "--provider", "ollama")

    def test_a_flag_that_falls_back_to_the_setting(self):
        self.assertIs(cli._pick(None, True), True)
        self.assertIs(cli._pick(False, True), False)


class ConfigCommands(DikteTest):
    def run_cmd(self, func, **values):
        with captured() as (out, err):
            code = func(Options(**values))
        return code, out.getvalue(), err.getvalue()

    def test_only_saved_held_modes_remove_desktop_toggles(self):
        self.config(shortcut="Ctrl+F7", shortcut_extras=["Ctrl+J"]).save()
        modes = '{"toggle":"hold","toggle_2":"hybrid"}'
        with mock.patch.object(hotkey, "backend", return_value=hotkey.GNOME), \
                mock.patch.object(hotkey.glob, "glob", return_value=["fake"]), \
                mock.patch.object(hotkey.os, "access", return_value=True), \
                mock.patch.object(hotkey, "remove_shortcut") as remove, \
                mock.patch.object(ipc, "send"):
            with mock.patch.object(cfg.Config, "save", side_effect=OSError):
                self.run_cmd(cli.cmd_config_set, key="shortcut_modes", value=modes)
            remove.assert_not_called()
            code, _, error = self.run_cmd(cli.cmd_config_set, key="shortcut_modes",
                                          value=modes)
            self.assertEqual(code, 0, error)
            self.assertCountEqual(remove.call_args_list, [
                mock.call("dikte-toggle.desktop"), mock.call("dikte-toggle-2.desktop")])

    def test_reading_a_setting(self):
        code, out, _ = self.run_cmd(cli.cmd_config_get, key="cleanup_model")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), cfg.DEFAULTS["cleanup_model"])

    def test_reading_a_setting_that_is_not_a_string(self):
        _, out, _ = self.run_cmd(cli.cmd_config_get, key="history_limit")
        self.assertEqual(out.strip(), str(cfg.DEFAULTS["history_limit"]))

    def test_a_setting_nobody_has(self):
        code, _, err = self.run_cmd(cli.cmd_config_get, key="no_such_setting")
        self.assertEqual(code, 2)
        self.assertIn("unknown setting", err)

    def test_writing_a_setting_reaches_the_file(self):
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(cli.cmd_config_set, key="cleanup_model",
                                      value="some/model")
        self.assertEqual(code, 0)
        self.assertEqual(cfg.Config()["cleanup_model"], "some/model")

    def test_a_running_instance_is_told_to_read_it_back(self):
        """It would otherwise write its own copy back over the change."""
        with mock.patch.object(ipc, "send") as send:
            self.run_cmd(cli.cmd_config_set, key="cleanup_model", value="some/model")
        send.assert_called_once_with("reload")

    def test_writing_a_boolean(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_enabled", value="off")
        self.assertIs(cfg.Config()["cleanup_enabled"], False)

    def test_a_value_of_the_wrong_type(self):
        with mock.patch.object(ipc, "send"):
            code, _, err = self.run_cmd(cli.cmd_config_set,
                                        key="history_limit", value="lots")
        self.assertEqual(code, 2)
        # A number says only what could not be converted; a boolean names the
        # setting as well, because "true or false" needs the context.
        self.assertIn("lots", err)

    def test_a_key_is_masked_when_it_is_written_back(self):
        with mock.patch.object(ipc, "send"):
            _, out, _ = self.run_cmd(cli.cmd_config_set, key="openai_api_key",
                                     value="sk-abcdefgh1234")
        self.assertNotIn("sk-abcdefgh", out)
        self.assertIn("1234", out)

    def test_the_listing_masks_the_keys(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="openai_api_key",
                         value="sk-abcdefgh1234")
        _, out, _ = self.run_cmd(cli.cmd_config_list, reveal=False)
        self.assertNotIn("sk-abcdefgh", out)

    def test_a_key_belongs_to_whoever_asked_for_it_by_name(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="openai_api_key",
                         value="sk-abcdefgh1234")
        _, out, _ = self.run_cmd(cli.cmd_config_list, reveal=True)
        self.assertIn("sk-abcdefgh1234", out)

    def test_the_listing_shortens_a_long_value(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_prompt", value="x" * 200)
        _, out, _ = self.run_cmd(cli.cmd_config_list, reveal=False)
        self.assertNotIn("x" * 100, out)

    def test_resetting_one_setting(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_model", value="some/model")
            code, _, _ = self.run_cmd(cli.cmd_config_reset, key=["cleanup_model"],
                                      all=False)
        self.assertEqual(code, 0)
        self.assertEqual(cfg.Config()["cleanup_model"], cfg.DEFAULTS["cleanup_model"])

    def test_setting_device_auto_restores_gpu_processing(self):
        self.write_config({"local_device": "cpu", "local_gpu": False})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_set, key="local_device", value="auto"
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), ("auto", True))
        conf.apply_local()
        self.addCleanup(ggml.whisper.configure, gpu=True, device="auto")
        self.assertTrue(ggml.whisper.settings()["gpu"])
        self.assertEqual(ggml.whisper.settings()["device"], "auto")

    def test_setting_device_cpu_disables_legacy_gpu_processing(self):
        self.write_config({"local_device": "auto", "local_gpu": True})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_set, key="local_device", value="cpu"
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), ("cpu", False))
        conf.apply_local()
        self.addCleanup(ggml.whisper.configure, gpu=True, device="auto")
        self.assertFalse(ggml.whisper.settings()["gpu"])

    def test_setting_an_explicit_device_enables_legacy_gpu_processing(self):
        device = "vulkan:00112233445566778899aabbccddeeff"
        self.write_config({"local_device": "cpu", "local_gpu": False})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_set, key="local_device", value=device
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), (device, True))

    def test_resetting_device_restores_gpu_processing(self):
        self.write_config({"local_device": "cpu", "local_gpu": False})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_reset, key=["local_device"], all=False
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), ("auto", True))

    def test_setting_the_legacy_gpu_flag_updates_the_device(self):
        for value, expected in (("true", ("auto", True)),
                                ("false", ("cpu", False))):
            with self.subTest(value=value):
                self.write_config({"local_device": "cpu", "local_gpu": False})
                with mock.patch.object(ipc, "send"):
                    code, _, _ = self.run_cmd(
                        cli.cmd_config_set, key="local_gpu", value=value
                    )
                self.assertEqual(code, 0)
                conf = cfg.Config()
                self.assertEqual(
                    (conf["local_device"], conf["local_gpu"]), expected
                )

    def test_resetting_the_legacy_gpu_flag_updates_the_device(self):
        self.write_config({"local_device": "cpu", "local_gpu": False})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_reset, key=["local_gpu"], all=False
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), ("auto", True))

    def test_enabling_the_legacy_gpu_flag_preserves_an_explicit_device(self):
        device = "vulkan:00112233445566778899aabbccddeeff"
        self.write_config({"local_device": device, "local_gpu": False})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_set, key="local_gpu", value="true"
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), (device, True))

    def test_disabling_the_legacy_gpu_flag_replaces_an_explicit_device(self):
        device = "vulkan:00112233445566778899aabbccddeeff"
        self.write_config({"local_device": device, "local_gpu": True})
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(
                cli.cmd_config_set, key="local_gpu", value="false"
            )
        self.assertEqual(code, 0)
        conf = cfg.Config()
        self.assertEqual((conf["local_device"], conf["local_gpu"]), ("cpu", False))

    def test_resetting_nothing_asks_what_to_reset(self):
        code, _, err = self.run_cmd(cli.cmd_config_reset, key=[], all=False)
        self.assertEqual(code, 2)
        self.assertIn("--all", err)

    def test_resetting_everything(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_model", value="some/model")
            self.run_cmd(cli.cmd_config_reset, key=[], all=True)
        conf = cfg.Config()
        self.assertEqual(conf["cleanup_model"], cfg.DEFAULTS["cleanup_model"])
        self.assertEqual(
            (conf["local_device"], conf["local_gpu"]),
            (cfg.DEFAULTS["local_device"], cfg.DEFAULTS["local_gpu"]),
        )

    def test_where_things_are_stored(self):
        _, out, _ = self.run_cmd(cli.cmd_config_path, json=True)
        paths = json.loads(out)
        self.assertEqual(paths["config"], str(cfg.CONFIG_FILE))
        self.assertEqual(paths["history"], str(cfg.HISTORY_FILE))

    def test_the_prompt_a_run_would_really_send(self):
        _, out, _ = self.run_cmd(cli.cmd_prompt, which="cleanup")
        self.assertEqual(out.strip(), cfg.CLEANUP_PROMPT_EN.strip())

    def test_all_four_prompts_at_once(self):
        _, out, _ = self.run_cmd(cli.cmd_prompt, which=None, json=True)
        self.assertEqual(set(json.loads(out)["prompts"]),
                         {"cleanup", "subtitles", "meeting", "agent"})


class ShortcutStatus(DikteTest):
    """Where the answer comes from, which is not one place on every system.

    macOS keeps no shortcut registry: a combination is held by the running
    process and by nothing else, so a command line that reads its own idea of
    "installed" reports every shortcut as missing while all of them work.
    """

    def run_cmd(self, func, **values):
        with captured() as (out, err):
            code = func(Options(**values))
        return code, out.getvalue(), err.getvalue()

    def status(self, reply):
        with mock.patch.object(ipc, "send", return_value=reply) as send:
            code, out, _ = self.run_cmd(cli.cmd_shortcut, shortcut="status",
                                        json=True)
        return code, json.loads(out), send

    def test_what_the_running_instance_holds_is_what_is_reported(self):
        code, answer, _ = self.status({
            "shortcuts": {"toggle": "Ctrl+Option+Space", "cancel": None,
                          "ask": None, "meeting": None},
            "listener": True,
        })
        self.assertEqual(code, 0)
        self.assertEqual(answer["shortcuts"]["toggle"]["registered"],
                         "Ctrl+Option+Space")
        self.assertIsNone(answer["shortcuts"]["cancel"]["registered"])
        self.assertIs(answer["listener"], True)

    def test_extra_keys_report_saved_and_live_or_desktop_combinations(self):
        self.config(shortcut_extras=["", "Ctrl+F8"]).save()
        with mock.patch.object(hotkey, "shortcut_status",
                               {"dikte-toggle-3.desktop": "Ctrl+F9"}.get):
            for reply, registered in (
                    ({"shortcuts": {"toggle_3": "Ctrl+F7"}}, "Ctrl+F7"),
                    (None, "Ctrl+F9")):
                _, answer, _ = self.status(reply)
                self.assertEqual(answer["shortcuts"]["toggle_3"], {
                    "configured": "Ctrl+F8", "registered": registered})
                self.assertNotIn("toggle_2", answer["shortcuts"])

    def test_the_instance_is_the_one_asked(self):
        _, _, send = self.status({"shortcuts": {}, "listener": False})
        send.assert_called_once_with("status")

    def test_nothing_running_falls_back_to_what_this_process_can_read(self):
        """Which on Linux is the registry, and on macOS is nothing, correctly
        so, because there the keys really are gone with the process."""
        code, answer, _ = self.status(None)
        self.assertEqual(code, 0)
        for name, spec in hotkey.SHORTCUTS.items():
            with self.subTest(name=name):
                self.assertEqual(answer["shortcuts"][name]["registered"],
                                 hotkey.shortcut_status(spec.desktop_id))

    def test_the_configured_combination_is_reported_either_way(self):
        code, answer, _ = self.status(None)
        self.assertEqual(answer["shortcuts"]["toggle"]["configured"],
                         cfg.Config()["shortcut"])

    def test_remove_toggle_cleans_up_even_slots_missing_from_settings(self):
        for desktop, remover in ((hotkey.KDE, "remove_kde_shortcut"),
                                 (hotkey.GNOME, "remove_gnome_shortcut")):
            with mock.patch.object(hotkey, "backend", return_value=desktop), \
                    mock.patch.object(hotkey, remover) as remove:
                code, output, error = self.run_cmd(
                    cli.cmd_shortcut, shortcut="remove", which="toggle",
                    json=False)
                self.assertEqual(code, 0, error)
                self.assertIn("all dictation shortcuts", output)
                self.assertEqual(remove.call_args_list, [
                    mock.call("dikte-toggle.desktop"),
                    *(mock.call(f"dikte-toggle-{slot}.desktop")
                      for slot in range(2, 11)),
                ])

    def test_offline_desktop_shortcut_cannot_report_a_live_hold(self):
        self.config(shortcut_modes={"toggle": "hold"}).save()
        with mock.patch.object(hotkey, "shortcut_status", return_value="Ctrl+F7"):
            _, answer, _ = self.status(None)
        self.assertIsNone(answer["shortcuts"]["toggle"]["registered"])

    def test_installer_cannot_turn_a_held_key_into_a_desktop_toggle(self):
        for desktop, mode in ((hotkey.KDE, "hold"), (hotkey.GNOME, "hybrid")):
            self.config(shortcut="Ctrl+F7", shortcut_modes={"toggle": mode}).save()
            with mock.patch.object(hotkey, "backend", return_value=desktop), \
                    mock.patch.object(hotkey, "conflicting_shortcuts", return_value=[]), \
                    mock.patch.object(hotkey, "install_shortcut", return_value=(True, "")) as install, \
                    mock.patch.object(ipc, "send"):
                code, _, error = self.run_cmd(
                    cli.cmd_shortcut, shortcut="install", which="toggle",
                    combo="Ctrl+F7", force=True)
            install.assert_not_called()
            self.assertNotEqual(code, 0)
            self.assertIn(mode, error)

    def test_fn_can_be_saved_as_a_mac_shortcut(self):
        with mock.patch.object(hotkey.sys, "platform", "darwin"), \
                mock.patch.object(ipc, "send", return_value=None):
            self.addCleanup(hotkey._REGISTERED.clear)
            code, _, error = self.run_cmd(cli.cmd_shortcut, shortcut="install",
                                          which="toggle", combo="Fn",
                                          force=False, json=False)
            self.assertEqual(code, 0, error)
            self.assertEqual(cfg.Config()["shortcut"], "Fn")

    def test_install_cannot_take_an_extra_key_even_under_an_alias(self):
        with mock.patch.object(hotkey.sys, "platform", "darwin"), \
                mock.patch.object(hotkey, "install_shortcut",
                                  return_value=(True, "Saved")) as install, \
                mock.patch.object(ipc, "send") as send:
            for saved, requested in (("Fn", "fn"), ("Option+F8", "Alt+F8")):
                self.config(shortcut="Ctrl+F9",
                            shortcut_extras=["", saved]).save()
                code, _, error = self.run_cmd(
                    cli.cmd_shortcut, shortcut="install", which="toggle",
                    combo=requested, force=True, json=False)
                self.assertEqual(code, 1)
                self.assertIn("toggle_3", error)
                self.assertEqual(cfg.Config()["shortcut"], "Ctrl+F9")
                self.assertEqual(cfg.Config()["shortcut_extras"], ["", saved])
            install.assert_not_called()
            send.assert_not_called()

    def test_a_refused_key_is_an_error_and_is_not_stored(self):
        before = cfg.Config()["shortcut"]
        refused = {"action": [[hotkey.CANCEL_DESKTOP_ID, "_launch", "Discard", "Discard"]],
                   "isGlobalShortcutAvailable": [False], "shortcut": [[]]}
        with mock.patch.object(hotkey, "backend", return_value=hotkey.KDE), \
                mock.patch.object(hotkey, "APPLICATIONS_DIR", self.path("applications")), \
                mock.patch.object(hotkey, "SHORTCUTS_FILE", self.path("rc")), \
                mock.patch.object(hotkey, "_kglobalaccel_call",
                                  lambda method, _args: (True, refused[method])):
            code, _, err = self.run_cmd(cli.cmd_shortcut, shortcut="install",
                                        which="toggle", combo="Meta+X",
                                        force=True, json=False)
        self.assertEqual(code, 1)
        self.assertIn("already used by: Discard", err)
        self.assertEqual(cfg.Config()["shortcut"], before)

    def test_force_is_offered_only_where_it_can_help(self):
        rc = self.path("rc")
        rc.write_text("[kwin]\nOverview=Meta+W,Meta+W,Toggle Overview\n", encoding="utf-8")
        holder = ["kwin", "Overview", "KWin", "Toggle Overview"]
        for action, free, said, unsaid in (
                (holder, False, "KWin → Toggle Overview", "--force"),
                ([], True, "--force", "would not give")):
            answers = {"action": [action], "isGlobalShortcutAvailable": [free],
                       "shortcut": [[]]}
            with mock.patch.object(hotkey, "backend", return_value=hotkey.KDE), \
                    mock.patch.object(hotkey, "APPLICATIONS_DIR", self.path("applications")), \
                    mock.patch.object(hotkey, "SHORTCUTS_FILE", rc), \
                    mock.patch.object(hotkey, "_kglobalaccel_call",
                                      lambda method, _args, said=answers: (True, said[method])):
                code, _, err = self.run_cmd(cli.cmd_shortcut, shortcut="install",
                                            which="toggle", combo="Meta+W",
                                            force=False, json=False)
            self.assertEqual(code, 1)
            self.assertIn(said, err)
            self.assertNotIn(unsaid, err)


class Providers(DikteTest):
    """The terminal reaches every provider the settings window does."""

    def run_cmd(self, func, **values):
        with captured() as (out, err):
            code = func(Options(**values))
        return code, out.getvalue(), err.getvalue()

    def test_a_provider_the_settings_window_offers_is_a_choice_here_too(self):
        parser = cli.build_parser()
        for provider in cfg.TRANSCRIBERS:
            with self.subTest(provider=provider):
                opts = parser.parse_args(["models", "--provider", provider])
                self.assertEqual(opts.provider, provider)
                self.assertEqual(parser.parse_args(["test-key", provider]).which,
                                 provider)

    def test_deepseek_models_reaches_the_configured_endpoint(self):
        opts = cli.build_parser().parse_args(["models", "--provider", "deepseek"])
        self.assertEqual(opts.provider, "deepseek")
        self.write_config({"deepseek_api_key": "test-only", "deepseek_base_url": "https://example.invalid/v1"})
        with fake_urlopen({"data": [{"id": "deepseek-flash"}]}) as calls:
            code, output, _ = self.run_cmd(cli.cmd_models, provider=opts.provider, transcription=False)
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), "deepseek-flash")
        self.assertEqual(calls[0].full_url, "https://example.invalid/v1/models")
        self.assertEqual(calls[0].get_header("Authorization"), "Bearer test-only")

    def test_doctor_names_missing_gateway_transcription_keys(self):
        for name in ("groq", "requesty", "gemini"):
            self.write_config({"transcribe_provider": name})
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(ipc, "send", return_value=None):
                _, output, _ = self.run_cmd(cli.cmd_doctor)
            self.assertIn(f"✗ {cfg.PRESETS[name].service} key, transcribing on", output)

    def test_deepseek_has_no_transcription_model_catalog(self):
        code, output, _ = self.run_cmd(cli.cmd_models, provider="deepseek", transcription=True)
        self.assertEqual(code, 1)

    def test_the_model_list_is_read_from_the_chosen_provider(self):
        self.write_config({"groq_api_key": "gsk-test"})
        with fake_urlopen({"data": [{"id": "whisper-large-v3"}]}) as calls:
            code, out, _ = self.run_cmd(cli.cmd_models, provider="groq",
                                        transcription=False)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0].full_url, "https://api.groq.com/openai/v1/models")
        self.assertEqual(out.strip(), "whisper-large-v3")

    def test_requesty_lists_its_managed_models_ahead_of_the_catalog(self):
        with fake_urlopen({"data": [{"id": "openai/gpt-4o-mini"}]},
                          {"data": [{"id": "gpt-5.4-mini"}]}) as calls:
            code, out, _ = self.run_cmd(cli.cmd_models, provider="requesty",
                                        transcription=False)
        self.assertEqual(code, 0)
        self.assertEqual(calls[1].full_url,
                         "https://router.requesty.ai/v1/models/managed")
        self.assertEqual(out.split(), ["gpt-5.4-mini", "openai/gpt-4o-mini"])

    def test_a_key_that_is_not_there_is_reported_under_its_own_name(self):
        code, out, _ = self.run_cmd(cli.cmd_test_key, which="groq")
        self.assertEqual(code, 1)
        self.assertIn("groq", out)
        self.assertIn("Groq", out)

    def test_opencode_is_a_choice_and_reports_under_its_own_name(self):
        parser = cli.build_parser()
        self.assertEqual(
            parser.parse_args(["test-key", "opencode"]).which, "opencode")
        self.write_config({"opencode_api_key": "opencode-test"})
        with fake_urlopen({"data": [{"id": "deepseek-v4-flash"}]}):
            code, out, _ = self.run_cmd(cli.cmd_test_key, which="opencode")
        self.assertEqual(code, 0)
        self.assertIn("opencode: connection works, 1 models visible", out)

    def test_deepseek_is_a_choice_and_reports_under_its_own_name(self):
        parser = cli.build_parser()
        self.assertEqual(
            parser.parse_args(["test-key", "deepseek"]).which, "deepseek")
        self.write_config({"deepseek_api_key": "sk-deepseek-test"})
        with fake_urlopen({"data": [{"id": "deepseek-flash"}]}):
            code, out, _ = self.run_cmd(cli.cmd_test_key, which="deepseek")
        self.assertEqual(code, 0)
        self.assertIn("deepseek: connection works, 1 models visible", out)

    def test_google_ai_studio_lists_its_chat_models_for_transcription_too(self):
        self.write_config({"gemini_api_key": "AIza-test"})
        catalog = {"data": [{"id": "models/gemini-3.5-flash-lite"},
                            {"id": "gemini-embedding-001"}]}
        with fake_urlopen(catalog) as calls:
            code, out, _ = self.run_cmd(cli.cmd_models, provider="gemini",
                                        transcription=True)
        self.assertEqual(code, 0)
        self.assertEqual(out.split(), ["gemini-3.5-flash-lite"])
        self.assertEqual(calls[0].full_url,
                         "https://generativelanguage.googleapis.com/v1beta/openai/models")

    def test_google_ai_studio_is_tested_once_under_its_own_name(self):
        self.write_config({"gemini_api_key": "AIza-test"})
        with fake_urlopen({"data": [{"id": "gemini-3.5-flash-lite"}]}) as calls:
            code, out, _ = self.run_cmd(cli.cmd_test_key, which="gemini")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out.strip(), "✓ gemini: connection works, 1 models visible")

    def test_requesty_is_a_choice_and_reports_under_its_own_name(self):
        parser = cli.build_parser()
        self.assertEqual(
            parser.parse_args(["test-key", "requesty"]).which, "requesty")
        self.write_config({"requesty_api_key": "rqsty-test"})
        with fake_urlopen({"data": [{"id": "openai/gpt-4o-mini"}]}) as calls:
            code, out, _ = self.run_cmd(cli.cmd_test_key, which="requesty")
        self.assertEqual(code, 0)
        self.assertIn("requesty: connection works, 1 models visible", out)
        self.assertEqual(calls[0].full_url, "https://router.requesty.ai/v1/models")


class Updates(DikteTest):
    """`dikte update` looks, says what it found, and installs nothing."""

    RELEASE: ClassVar[dict] = {
        "tag_name": "v9.9.9",
        "html_url": "https://github.com/yusufipk/dikte/releases/tag/v9.9.9",
    }

    def setUp(self):
        super().setUp()
        self.patch_attr(hub, "CACHE_DIR", self.path("cache"))
        # Nothing here may reach a browser, whatever the answer turns out to be.
        self.opened = []
        self.patch_attr(webbrowser, "open", self.opened.append)

    def run_update(self, reply, **values):
        with fake_urlopen(reply), captured() as (out, err):
            code = cli.cmd_update(Options(open=False, **values))
        return code, out.getvalue(), err.getvalue()

    def test_a_newer_release_is_named_with_its_page(self):
        code, out, _ = self.run_update(self.RELEASE)
        self.assertEqual(code, 0)
        self.assertIn("9.9.9", out)
        self.assertIn(self.RELEASE["html_url"], out)

    def test_this_build_being_the_newest_is_not_a_failure(self):
        code, out, _ = self.run_update({"tag_name": f"v{cli.__version__}"})
        self.assertEqual(code, 0)
        self.assertIn("newest", out)

    def test_the_json_answer_says_both_numbers(self):
        code, out, _ = self.run_update(self.RELEASE, json=True)
        answer = json.loads(out)
        self.assertTrue(answer["update"])
        self.assertEqual(answer["latest"], "9.9.9")
        self.assertEqual(answer["current"], cli.__version__)

    def test_github_being_unreachable_is_a_failure_with_a_reason(self):
        with fake_urlopen(url_error("no route to host")), captured() as (_, err):
            code = cli.cmd_update(Options(open=False))
        self.assertEqual(code, 1)
        self.assertIn("api.github.com", err.getvalue())

    def test_the_browser_is_opened_only_when_asked_and_only_when_there_is_one(self):
        self.run_update(self.RELEASE)
        self.assertEqual(self.opened, [])
        with fake_urlopen({"tag_name": f"v{cli.__version__}"}), captured():
            cli.cmd_update(Options(open=True))
        self.assertEqual(self.opened, [])
        with fake_urlopen(self.RELEASE), captured():
            cli.cmd_update(Options(open=True))
        self.assertEqual(self.opened, [self.RELEASE["html_url"]])

    def test_the_answer_is_written_down_for_the_application(self):
        """A check at a terminal is a check; the tray must not go and ask the
        same question an hour later."""
        self.run_update(self.RELEASE)
        self.assertEqual(update.state()["version"], "9.9.9")
        self.assertFalse(update.due())


class Doctor(DikteTest):
    """One pass over everything the settings window checks behind its buttons."""

    def run_doctor(self, as_json=True, **settings):
        self.write_config(settings)
        with mock.patch.object(ipc, "send", return_value=None), \
                captured() as (out, _err):
            cli.cmd_doctor(Options(json=as_json))
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def test_cleanup_on_openrouter_is_a_question_about_the_key(self):
        reply = self.run_doctor(cleanup_model="some/model")
        self.assertEqual(reply["cleanup"]["provider"], "openrouter")
        self.assertEqual(reply["cleanup"]["model"], "some/model")
        self.assertIn("OpenRouter key, cleaning up on some/model",
                      self.run_doctor(as_json=False, cleanup_model="some/model"))

    def test_cleanup_on_opencode_is_a_question_about_its_own_key(self):
        reply = self.run_doctor(cleanup_provider="opencode",
                                cleanup_opencode_model="glm-5.3")
        self.assertEqual(reply["cleanup"]["provider"], "custom")
        self.assertEqual(reply["cleanup"]["model"], "glm-5.3")
        self.assertIn("OpenCode Go key, cleaning up on glm-5.3",
                      self.run_doctor(as_json=False, cleanup_provider="opencode",
                                      cleanup_opencode_model="glm-5.3"))

    def test_cleanup_on_deepseek_is_a_question_about_its_own_key(self):
        reply = self.run_doctor(cleanup_provider="deepseek",
                                cleanup_deepseek_model="deepseek-flash")
        self.assertEqual(reply["cleanup"]["provider"], "custom")
        self.assertEqual(reply["cleanup"]["model"], "deepseek-flash")
        self.assertIn(
            "DeepSeek key, cleaning up on deepseek-flash",
            self.run_doctor(as_json=False, cleanup_provider="deepseek"),
        )

    def test_cleanup_on_requesty_is_a_question_about_its_own_key(self):
        reply = self.run_doctor(cleanup_provider="requesty",
                                cleanup_requesty_model="gpt-5.4-mini")
        self.assertEqual(reply["cleanup"]["provider"], "custom")
        self.assertEqual(reply["cleanup"]["model"], "gpt-5.4-mini")
        self.assertIs(reply["cleanup"]["key"], False)
        self.assertIn("Requesty key, cleaning up on gpt-5.4-mini",
                      self.run_doctor(as_json=False, cleanup_provider="requesty",
                                      cleanup_requesty_model="gpt-5.4-mini"))

    def test_it_survives_every_provider_cleanup_can_be_set_to(self):
        """It used to raise KeyError on the local model, whose executable is ""."""
        for name in cleanup.PROVIDERS:
            with self.subTest(provider=name):
                reply = self.run_doctor(cleanup_provider=name)
                self.assertEqual(reply["cleanup"]["provider"], name)
                self.run_doctor(as_json=False, cleanup_provider=name)

    def test_a_provider_with_no_key_to_check_says_so_rather_than_no(self):
        """A CLI needs none, so `false` there would read as one gone missing."""
        self.assertIsNone(self.run_doctor(cleanup_provider="claude")["cleanup"]["key"])
        self.assertIsNone(self.run_doctor(cleanup_provider="local")["cleanup"]["key"])
        self.assertIs(self.run_doctor(cleanup_provider="gemini")["cleanup"]["key"],
                      False)

    def test_cleanup_on_google_is_a_question_about_its_own_key(self):
        line = self.run_doctor(as_json=False, cleanup_provider="gemini",
                               cleanup_gemini_model="gemini-2.5-flash")
        self.assertIn("Google AI Studio key, cleaning up on gemini-2.5-flash", line)

    def test_it_asks_after_the_programs_this_desktop_actually_uses(self):
        """A missing ydotool on a Mac is a red mark with nothing behind it."""
        with mock.patch.object(cli.paste, "desktop", return_value=paste.MACOS):
            mac = self.run_doctor()["programs"]
        with mock.patch.object(cli.paste, "desktop", return_value=paste.WAYLAND):
            wayland = self.run_doctor()["programs"]
        self.assertIn("pbcopy", mac)
        self.assertNotIn("ydotool", mac)
        self.assertIn("ydotool", wayland)
        self.assertIn("ffmpeg", mac)   # the one every system records through

    def test_a_system_that_shells_out_for_neither_half_is_asked_for_neither(self):
        # shutil.which is faked as well as the platform: the real one reads
        # sys.platform too, and reaches for a Windows API this machine has not
        # got the moment it is told it is on Windows.
        with mock.patch.object(cli.paste, "desktop", return_value=paste.WINDOWS), \
                only_these_tools("ffmpeg"), \
                mock.patch.object(cli.sys, "platform", "win32"):
            programs = self.run_doctor()["programs"]
        self.assertNotIn("", programs)
        self.assertEqual([name for name in ("wl-copy", "ydotool", "pactl",
                                            "pw-record", "kwriteconfig6")
                          if name in programs], [])

    def test_cleanup_on_a_cli_is_a_question_about_the_program(self):
        reply = self.run_doctor(cleanup_provider="codex",
                                cleanup_codex_model="gpt-5.4")
        self.assertEqual(reply["cleanup"]["provider"], "codex")
        self.assertEqual(reply["cleanup"]["model"], "gpt-5.4")
        self.assertIn("codex", reply["programs"])
        self.assertIn("codex, cleaning up on gpt-5.4",
                      self.run_doctor(as_json=False, cleanup_provider="codex",
                                      cleanup_codex_model="gpt-5.4"))

    def test_agent_on_hosted_provider_does_not_ask_for_a_cli_program(self):
        for provider in ("openrouter", "opencode", "requesty"):
            with self.subTest(provider=provider):
                reply = self.run_doctor(assistant_provider=provider)
                self.assertEqual(reply["agent"]["provider"], "custom" if provider in cfg.ALIASES else provider)
                for cli_name in ("claude", "codex", "agy"):
                    self.assertNotIn(cli_name, reply["programs"])

    def test_agent_on_a_cli_asks_for_the_program(self):
        for provider, binary in (("claude", "claude"), ("codex", "codex"), ("agy", "agy")):
            with self.subTest(provider=provider):
                reply = self.run_doctor(assistant_provider=provider)
                self.assertEqual(reply["agent"]["provider"], "custom" if provider in cfg.ALIASES else provider)
                self.assertIn(binary, reply["programs"])


class Devices(DikteTest):
    def test_a_machine_with_nothing_names_its_own_missing_program(self):
        """The Windows README sends people here, and pactl is not on it."""
        for here, expected in ((audio.DSHOW, "ffmpeg"),
                               (audio.PULSE, "pulseaudio-utils")):
            with self.subTest(sound=expected):
                with mock.patch.object(cli.audio, "sound", return_value=here), \
                        mock.patch.object(cli.audio, "list_sources",
                                          return_value=[]), \
                        mock.patch.object(cli.audio, "list_monitors",
                                          return_value=[]), \
                        mock.patch.object(cli.audio, "default_monitor",
                                          return_value=""), \
                        captured() as (out, _err):
                    code = cli.cmd_devices(Options(json=True))
                self.assertEqual(code, 1)
                self.assertIn(expected, json.loads(out.getvalue())["error"])


class Finding(DikteTest):
    def test_no_history_at_all(self):
        self.assertIsNone(cli._find_history("last"))

    def test_the_newest_entry(self):
        for text in ("first", "second"):
            cfg.append_history({"ts": "now", "text": text})
        self.assertEqual(cli._find_history("last")["text"], "second")
        self.assertEqual(cli._find_history("1")["text"], "second")
        self.assertEqual(cli._find_history("2")["text"], "first")

    def test_counting_past_the_end(self):
        cfg.append_history({"ts": "now", "text": "only one"})
        self.assertIsNone(cli._find_history("2"))
        self.assertIsNone(cli._find_history("0"))

    def test_something_that_is_not_a_number(self):
        cfg.append_history({"ts": "now", "text": "only one"})
        self.assertIsNone(cli._find_history("yesterday"))

    def test_deleting_a_row_sets_an_unreadable_dictionary_aside(self):
        """The command line rewrites the dictionary file to forget the names
        the row held; one it cannot read is kept, not replaced."""
        from dikte import dictionary
        cfg.append_history({"ts": "now", "raw": "on openframe",
                            "text": "On OpenFrame."})
        cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        dictionary.path().write_text("{not json", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli.cmd_history_delete(Options(which=["1"]))
        self.assertEqual(code, 0)
        self.assertEqual(cfg.read_history(), [])
        self.assertEqual((cfg.CONFIG_DIR / "dictionary.json.broken")
                         .read_text(encoding="utf-8"), "{not json")

    def test_a_meeting_by_its_stem(self):
        for base in ("20260801-100000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("20260801-100000")["base"],
                         "20260801-100000")

    def test_a_meeting_by_the_start_of_its_stem(self):
        for base in ("20260801-100000", "20260801-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("20260801-1")["base"], "20260801-110000")

    def test_a_meeting_by_the_date_it_was_recorded(self):
        """A stem is all digits too, so a date must not be read as a position."""
        for base in ("20260801-100000", "20260801-140000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("20260801")["base"], "20260801-140000")

    def test_a_meeting_by_position(self):
        for base in ("20260801-100000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("1")["base"], "20260802-110000")
        self.assertEqual(cli._find_meeting("2")["base"], "20260801-100000")
        self.assertEqual(cli._find_meeting("last")["base"], "20260802-110000")

    def test_a_position_wins_while_there_are_that_many_meetings(self):
        """Counting back is what a small number has always meant, and a stem
        never starts with one: it starts with the year."""
        for base in ("20260801-100000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("2")["base"], "20260801-100000")

    def test_counting_past_the_end_finds_nothing_rather_than_the_wrong_one(self):
        cfg.save_meeting({"base": "20260801-100000", "status": "done"})
        self.assertIsNone(cli._find_meeting("9"))
        self.assertIsNone(cli._find_meeting("0"))

    def test_a_meeting_nobody_recorded(self):
        cfg.save_meeting({"base": "20260801-100000", "status": "done"})
        self.assertIsNone(cli._find_meeting("20261231"))


class WithoutAnInstance(DikteTest):
    """Nothing is listening on the socket, which is three different things.

    A verb that can start the application does; one that asks for a state the
    application is already in succeeds; anything else fails with code 3.
    """

    def run_verb(self, argv):
        # launch_gui replaces this process with the application, so it never
        # comes back in real use and must not be allowed to here.
        # `ask` with no text reads what was piped in, and the runner's own
        # stdin is not that: under pytest it is an object that refuses to be
        # read at all.
        with mock.patch.object(ipc, "send", return_value=None), \
                mock.patch.object(sys, "stdin", io.StringIO()), \
                mock.patch.object(cli, "launch_gui") as launch, \
                captured() as (out, err):
            code = cli.run(argv)
        return code, out.getvalue(), err.getvalue(), launch

    def test_pressing_the_key_on_a_fresh_login_starts_it_recording(self):
        """What the KDE shortcut has always relied on."""
        _, _, _, launch = self.run_verb(["toggle"])
        launch.assert_called_once_with("toggle")

    def test_every_verb_that_opens_a_window_can_start_it(self):
        for verb in ("home", "settings", "toggle", "ask", "meeting", "assist"):
            with self.subTest(verb=verb):
                self.assertTrue(self.run_verb([verb])[3].called)

    def test_bare_command_opens_the_daily_workspace(self):
        _, _, _, launch = self.run_verb([])
        launch.assert_called_once_with("home")

    def test_a_verb_asked_to_wait_starts_nothing(self):
        """There would be no run to wait for; the process would just be replaced."""
        _, _, _, launch = self.run_verb(["toggle", "--wait"])
        launch.assert_not_called()

    def test_asking_it_to_stop_when_it_is_not_going_is_not_a_failure(self):
        for verb in ("cancel", "start-over", "quit", "restart", "ask-reset"):
            with self.subTest(verb=verb):
                code, _, _, launch = self.run_verb([verb])
                self.assertEqual(code, 0)
                launch.assert_not_called()

    def test_anything_else_says_nothing_is_running(self):
        for argv in (["record"], ["start"]):
            with self.subTest(argv=argv):
                code, _, err, _ = self.run_verb(argv)
                self.assertEqual(code, cli.NOT_RUNNING)
                self.assertIn("not running", err)

    def test_status_answers_the_question_rather_than_failing_it(self):
        """"Is it running" has an answer when it is not, and it goes to stdout."""
        code, out, _, _ = self.run_verb(["status"])
        self.assertEqual(code, cli.NOT_RUNNING)
        self.assertIn("not running", out)

    def test_status_as_json_says_so_in_a_field(self):
        _, out, _, _ = self.run_verb(["--json", "status"])
        self.assertFalse(json.loads(out)["running"])

    def test_the_answer_says_so_in_json_too(self):
        code, out, _, _ = self.run_verb(["--json", "record"])
        self.assertEqual(code, cli.NOT_RUNNING)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["running"])

    def test_a_verb_that_needs_nothing_running_still_works(self):
        with captured() as (out, _):
            code = cli.run(["config", "get", "cleanup_model"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), cfg.DEFAULTS["cleanup_model"])


class Replies(DikteTest):
    """What the instance said, turned into output and an exit code."""

    def run_verb(self, argv, reply):
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, err):
            code = cli.run(argv)
        return code, out.getvalue(), err.getvalue()

    def test_a_dictation_prints_its_transcript(self):
        code, out, _ = self.run_verb(["stop", "--wait"],
                                     {"ok": True, "text": "Book it for Thursday."})
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "Book it for Thursday.")

    def test_the_json_answer_carries_the_detected_language(self):
        code, out, _ = self.run_verb(
            ["--json", "record"],
            {"ok": True, "text": "Selam", "speech_language": "tr"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["speech_language"], "tr")

    def test_a_dictation_that_failed(self):
        code, out, err = self.run_verb(["stop", "--wait"],
                                       {"ok": False, "error": "No speech detected"})
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("No speech", err)

    def test_a_warning_goes_to_stderr_beside_the_answer(self):
        code, out, err = self.run_verb(
            ["stop", "--wait"],
            {"ok": True, "text": "hello", "warning": "cleanup failed"})
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "hello")
        self.assertIn("cleanup failed", err)

    def test_a_verb_with_nothing_to_say_prints_nothing(self):
        code, out, _ = self.run_verb(["restart"], {"ok": True})
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_start_over_goes_to_the_instance_by_its_own_name(self):
        with mock.patch.object(ipc, "send", return_value={"ok": True}) as send, captured():
            self.assertEqual(cli.run(["start-over"]), 0)
        self.assertEqual(send.call_args.args[0], "start-over")

    def test_start_over_on_an_instance_that_does_not_know_it_fails(self):
        """An instance started before the update answers "unknown command"."""
        reply = {"ok": False, "error": "unknown command: start-over"}
        with mock.patch.object(ipc, "send", return_value=reply), captured():
            self.assertNotEqual(cli.run(["start-over"]), 0)

    def test_cancelling_something_that_is_not_running_is_not_a_failure(self):
        with mock.patch.object(ipc, "send", return_value={"ok": True, "legacy": True}), \
                captured():
            self.assertEqual(cli.run(["cancel"]), 0)

    def test_pausing_a_recording_nobody_started_is_not_a_failure_either(self):
        """A key that pauses can be pressed when there is nothing to pause, and
        it must not start an application to tell you so."""
        with mock.patch.object(ipc, "send", return_value=None), \
                mock.patch.object(cli, "launch_gui") as launched, captured():
            self.assertEqual(cli.run(["pause"]), 0)
        self.assertFalse(launched.called)


class LocalModels(DikteTest):
    """Whether the model on this machine is loaded, and what it is loaded on."""

    def status(self, local, **rest):
        reply = {"ok": True, "running": True, "dictation": "idle", "ask": "idle",
                 "meeting": "idle", "listener": True, "local": local, **rest}
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, _err):
            cli.cmd_status(Options(json=False))
        return out.getvalue()

    def entry(self, **values):
        base = {"running": True, "used": True, "pid": 7, "port": 4321,
                "model": "ggml-small.bin", "gpu_wanted": True,
                "backend": "CUDA", "device": "RTX 4070", "layers": "",
                "available": ["CUDA", "CPU"]}
        base.update(values)
        return base

    def test_a_loaded_model_says_what_it_is_loaded_on(self):
        line = self.status({"whisper": self.entry()})
        self.assertIn("whisper:", line)
        self.assertIn("loaded on the graphics card (CUDA, RTX 4070)", line)
        self.assertIn("ggml-small.bin", line)

    def test_a_card_asked_for_and_not_found_is_said_out_loud(self):
        line = self.status({"whisper": self.entry(
            backend="CPU", device="CPU", available=["CPU"])})
        self.assertIn("loaded on the processor", line)
        self.assertIn("only the CPU backend was loaded", line)

    def test_a_download_is_not_assumed_to_lack_gpu_support(self):
        line = self.status({"whisper": self.entry(
            backend="CPU", device="CPU", available=["CPU"], downloaded=True)})
        self.assertIn("only the CPU backend was loaded", line)
        self.assertIn("driver errors", line)
        self.assertNotIn("has no GPU backend", line)

    def test_a_card_the_build_could_have_used_says_something_else(self):
        line = self.status({"whisper": self.entry(
            backend="CPU", device="CPU", available=["CUDA", "CPU"])})
        self.assertIn("could not be used", line)
        self.assertNotIn("carries none", line)

    def test_a_card_nobody_asked_for_is_not_a_complaint(self):
        line = self.status({"whisper": self.entry(
            backend="CPU", device="CPU", gpu_wanted=False, available=["CPU"])})
        self.assertIn("loaded on the processor", line)
        self.assertNotIn("switched on", line)

    def test_a_model_that_is_wanted_and_not_loaded_says_so(self):
        line = self.status({"whisper": self.entry(running=False)})
        self.assertIn("whisper:", line)
        self.assertIn("not loaded", line)

    def test_a_model_neither_used_nor_loaded_is_not_worth_a_line(self):
        line = self.status({"llama": self.entry(running=False, used=False)})
        self.assertNotIn("llama", line)

    def test_an_instance_too_old_to_have_been_asked_says_nothing(self):
        reply = {"ok": True, "running": True, "dictation": "idle", "ask": "idle",
                 "meeting": "idle", "listener": True}
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, _err):
            cli.cmd_status(Options(json=False))
        self.assertNotIn("whisper", out.getvalue())

    # ---- doctor, which can be asked with nothing running -----------------

    def doctor(self, as_json=False, **settings):
        self.write_config(settings)
        with mock.patch.object(ipc, "send", return_value=None), \
                captured() as (out, _err):
            cli.cmd_doctor(Options(json=as_json))
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def log(self, text):
        path = ggml.DATA_DIR / "whisper-server.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_with_nothing_running_the_last_start_is_read_off_its_log(self):
        self.log("load_backend: loaded CPU backend from /x.so\n"
                 "whisper_backend_init_gpu: device 0: CPU (type: 0)\n"
                 "whisper_backend_init_gpu: no GPU found\n")
        line = self.doctor(transcribe_provider="local", local_gpu=True)
        self.assertIn("last run on the processor", line)
        self.assertNotIn("this build carries none", line)
        self.assertNotIn("check the server log", line)

    def test_old_cpu_log_does_not_diagnose_a_new_system_binary(self):
        self.log("load_backend: loaded CPU backend from /old-download.so\n"
                 "whisper_backend_init_gpu: no GPU found\n")
        with mock.patch.object(ggml, "program_path",
                               return_value="/usr/bin/whisper-server"):
            line = self.doctor(transcribe_provider="local", local_gpu=True)
            data = self.doctor(as_json=True, transcribe_provider="local",
                               local_gpu=True)
        self.assertIn("last run on the processor", line)
        self.assertNotIn("carries none", line)
        self.assertNotIn("gpu_wanted", data["local"]["whisper"])
        self.assertNotIn("downloaded", data["local"]["whisper"])

    def test_enabling_gpu_does_not_reinterpret_a_past_cpu_run(self):
        self.log("load_backend: loaded Vulkan backend from /gpu.so\n"
                 "load_backend: loaded CPU backend from /cpu.so\n"
                 "whisper_init_with_params_no_state: use gpu = 0\n"
                 "whisper_backend_init_gpu: no GPU found\n")
        line = self.doctor(transcribe_provider="local", local_gpu=True)
        self.assertIn("last run on the processor", line)
        self.assertNotIn("none was found", line)
        self.assertNotIn("could not be used", line)

    def test_a_run_that_named_no_backend_is_not_read_as_no_run_at_all(self):
        # A log with nothing recognisable in it still says a server started
        # here once, which is a different thing from never having started.
        self.log("whisper_model_load: model size    =  147.37 MB\n")
        line = self.doctor(transcribe_provider="local")
        self.assertIn("said nothing about what it was running on", line)
        self.assertNotIn("never run here", line)

    def test_a_machine_that_never_ran_one_is_not_made_up_a_history_for(self):
        line = self.doctor(transcribe_provider="local")
        self.assertIn("never run here", line)

    def test_a_setup_that_transcribes_in_the_cloud_reads_about_none_of_it(self):
        line = self.doctor(transcribe_provider="openai", cleanup_enabled=False)
        self.assertNotIn("whisper ", line)
        self.assertNotIn("never run here", line)

    def test_an_instance_that_cannot_be_asked_is_not_read_as_a_no(self):
        """It used to print "not loaded", which is a different claim."""
        self.write_config({"transcribe_provider": "local"})
        with mock.patch.object(ipc, "send", return_value={"ok": True}), \
                captured() as (out, _err):
            cli.cmd_doctor(Options(json=False))
        self.assertIn("too old to say", out.getvalue())


class TranscribeRunsHere(DikteTest):
    """`dikte transcribe` runs in this process, not in the instance."""

    def test_the_local_servers_are_handed_the_settings_first(self):
        # The GUI does this at startup; a CLI run has no GUI to have done it,
        # and without it the whisper server holds an empty model name.
        wav = self.path("clip.wav")
        wav.write_bytes(b"RIFF not really audio")
        self.write_config({"local_model": "ggml-base.bin"})
        self.addCleanup(ggml.whisper.configure,
                        model="", threads=0, gpu=True, binary="")

        opts = cli.build_parser().parse_args(["transcribe", str(wav)])
        with mock.patch.object(cli.filetranscribe, "FileTranscriber"), \
                mock.patch.object(cli, "_headless",
                                  return_value={"error": "stopped"}), \
                captured():
            cli.cmd_transcribe(opts)

        self.assertEqual(ggml.whisper.settings()["model"], "ggml-base.bin")

    def test_the_worker_is_let_finish_its_cleanup_before_exit(self):
        # Finished arrives before the worker removes its scratch audio, and its
        # thread is a daemon: exiting straight away left the directory behind.
        wav = self.path("clip.wav")
        wav.write_bytes(b"RIFF not really audio")
        opts = cli.build_parser().parse_args(["transcribe", str(wav)])
        with mock.patch.object(cli.filetranscribe, "FileTranscriber") as worker, \
                mock.patch.object(cli, "_headless",
                                  return_value={"error": "stopped"}), \
                captured():
            cli.cmd_transcribe(opts)
        worker.return_value.wait.assert_called_once()

    def test_a_worker_failure_is_the_exit_path(self):
        # finished and failed are the only ways out of the event loop, so a
        # failure has to arrive as the same kind of result.
        wav = self.path("clip.wav")
        wav.write_bytes(b"RIFF not really audio")
        opts = cli.build_parser().parse_args(["transcribe", str(wav)])
        seen = {}

        def headless(begin, on_interrupt=None):
            begin(lambda result: seen.setdefault("result", result))
            worker.return_value.failed.connect.call_args[0][0]("boom")
            return seen["result"]

        with mock.patch.object(cli.filetranscribe, "FileTranscriber") as worker, \
                mock.patch.object(cli, "_headless", side_effect=headless), \
                captured() as (_out, err):
            code = cli.cmd_transcribe(opts)
        self.assertEqual(code, 1)
        self.assertIn("boom", err.getvalue())

    def started_with(self, *args):
        """What the worker was started with, or None if it never was."""
        wav = self.path("clip.wav")
        wav.write_bytes(b"RIFF not really audio")
        opts = cli.build_parser().parse_args(["transcribe", str(wav), *args])

        def headless(begin, on_interrupt=None):
            begin(lambda result: None)
            return {"error": "stopped"}

        with mock.patch.object(cli.filetranscribe, "FileTranscriber") as worker, \
                mock.patch.object(cli, "_headless", side_effect=headless), \
                captured() as (out, err):
            code = cli.cmd_transcribe(opts)
        call = worker.return_value.start.call_args
        return code, call.args if call else None, out.getvalue() + err.getvalue()

    def test_the_input_is_refused_as_output_before_transcription(self):
        code, started, said = self.started_with("-o", str(self.path("clip.wav")))
        self.assertEqual(code, 1)
        self.assertIsNone(started)
        self.assertIn("input file", said)

    def test_a_second_name_for_the_recording_is_refused_too(self):
        wav = self.path("clip.wav")
        wav.touch()
        alias = self.path("clip.srt")
        alias.hardlink_to(wav)
        code, started, said = self.started_with("--srt", "--out", str(alias), "--json")
        self.assertEqual(code, 1)
        self.assertIsNone(started)
        self.assertIn("input file", json.loads(said)["error"])

    def test_the_recording_can_move_to_the_output_path_during_a_run(self):
        wav, output = self.path("clip.wav"), self.path("clip.txt")
        wav.write_bytes(b"RIFF original audio")
        opts = cli.build_parser().parse_args(["transcribe", str(wav), "-o", str(output)])

        def finish(*args, **kwargs):
            wav.rename(output)
            return {"text": "hello", "segments": []}

        with mock.patch.object(cli, "_headless", side_effect=finish), captured() as (_, err):
            code = cli.cmd_transcribe(opts)
        self.assertEqual(output.read_bytes(), b"RIFF original audio")
        self.assertEqual(code, 1)
        self.assertIn("input file", err.getvalue())

    def test_a_separate_output_is_replaced_even_when_the_new_text_is_shorter(self):
        wav, output = self.path("clip.wav"), self.path("clip.txt")
        wav.write_bytes(b"RIFF original audio")
        output.write_text("a longer old transcript", encoding="utf-8")
        opts = cli.build_parser().parse_args(["transcribe", str(wav), "-o", str(output)])
        result = {"text": "hello", "segments": []}
        with mock.patch.object(cli, "_headless", return_value=result), captured():
            self.assertEqual(cli.cmd_transcribe(opts), 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "hello\n")
        self.assertEqual(wav.read_bytes(), b"RIFF original audio")

    def test_subtitles_from_a_provider_with_no_timestamps_are_refused(self):
        self.write_config({"transcribe_provider": "gemini",
                           "gemini_api_key": "AIza-test"})
        for flag in ("--srt", "--timestamps"):
            with self.subTest(flag=flag):
                code, started, said = self.started_with(flag)
                self.assertEqual(code, 1)
                self.assertIsNone(started)
                self.assertIn("Google AI Studio", said)

    def test_a_stored_timestamps_setting_is_not_held_against_it(self):
        """The window greys the switch out and keeps the setting for later."""
        self.write_config({"transcribe_provider": "gemini",
                           "gemini_api_key": "AIza-test",
                           "file_timestamps": True})
        _code, started, _ = self.started_with()
        self.assertFalse(started[1])

    def test_the_others_still_take_the_stored_setting(self):
        self.write_config({"transcribe_provider": "openai",
                           "openai_api_key": "sk-test",
                           "file_timestamps": True})
        _code, started, _ = self.started_with()
        self.assertTrue(started[1])


if __name__ == "__main__":
    unittest.main()
