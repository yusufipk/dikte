"""Parsing a shortcut, and the entry the desktop is asked to register it as."""

import contextlib
import errno
import os
import pathlib
import queue
import re
import select
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from PyQt6.QtCore import Qt

from dikte import config as cfg
from dikte import hotkey
from dikte import i18n
from dikte import mac_window
from tests.support import DikteTest, FakeCompleted, linux_only

SHORTCUTS_RC = """[services][dikte-toggle.desktop]
_launch=Ctrl+Space

[services][org.kde.spectacle.desktop]
RectangularRegionScreenShot=Meta+Shift+X\\tMeta+Shift+Print

[kwin]
Overview=Meta+W,Meta+W,Toggle Overview
ExposeAll=Launch (C)\\tCtrl+F10,Launch (C)\\tCtrl+F10\\tMeta+F10,Toggle Present Windows
Switch Window Down=Meta+Alt+Down,Meta+Alt+Down,Switch to Window Below
"""


class ParseShortcut(unittest.TestCase):
    def test_the_default(self):
        self.assertEqual(hotkey.parse_shortcut("Ctrl+Space"), ({"ctrl"}, 57))

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(hotkey.parse_shortcut(" ctrl + SPACE "), ({"ctrl"}, 57))

    def test_several_modifiers(self):
        mods, key = hotkey.parse_shortcut("Ctrl+Alt+Shift+D")
        self.assertEqual(mods, {"ctrl", "alt", "shift"})
        self.assertEqual(key, 32)

    def test_the_synonyms_land_on_one_name(self):
        self.assertEqual(hotkey.parse_shortcut("Control+Space"),
                         hotkey.parse_shortcut("Ctrl+Space"))
        self.assertEqual(hotkey.parse_shortcut("Meta+Space"),
                         hotkey.parse_shortcut("Super+Space"))

    def test_a_key_on_its_own(self):
        self.assertEqual(hotkey.parse_shortcut("F9"), (set(), 67))

    def test_modifiers_with_no_key(self):
        self.assertEqual(hotkey.parse_shortcut("Ctrl+Alt"), (None, None))

    def test_a_key_nobody_mapped(self):
        self.assertEqual(hotkey.parse_shortcut("Ctrl+F13"), (None, None))

    def test_nothing(self):
        self.assertEqual(hotkey.parse_shortcut(""), (None, None))
        self.assertEqual(hotkey.parse_shortcut("+++"), (None, None))

    def test_something_that_is_not_even_a_string(self):
        self.assertEqual(hotkey.parse_shortcut(None), (None, None))


class DictationShortcuts(DikteTest):
    def test_configured_shortcuts_extend_the_original_six(self):
        conf = {"shortcut": "Ctrl+Space", "cancel_shortcut": "Ctrl+D"}
        expected = {"toggle": "Ctrl+Space", "cancel": "Ctrl+D", "pause": "",
                    "ask": "", "meeting": "", "assist": ""}
        self.assertEqual(hotkey.configured_shortcuts(conf), expected)
        conf["shortcut_extras"] = ["", "Ctrl+F3"]
        self.assertEqual(hotkey.configured_shortcuts(conf),
                         {**expected, "toggle_3": "Ctrl+F3"})

    def test_linux_reports_only_parsed_slots(self):
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        with mock.patch.object(listener, "_open_devices", return_value=[99]), \
                mock.patch.object(hotkey.threading, "Thread"), \
                mock.patch.object(hotkey, "backend", return_value=hotkey.LISTENER):
            self.assertTrue(listener.start({"toggle_2": "Ctrl+F2",
                                            "toggle_3": "Ctrl+F13",
                                            "custom": "Ctrl+F4"}))
            self.assertEqual(hotkey.shortcut_status("dikte-toggle-2.desktop"),
                             "Ctrl+F2")
            self.assertIsNone(hotkey.shortcut_status("dikte-toggle-3.desktop"))

    def test_held_shortcut_is_live_without_a_desktop_registration(self):
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        with mock.patch.object(listener, "_open_devices", return_value={}), \
                mock.patch.object(hotkey, "backend", return_value=hotkey.KDE):
            self.assertFalse(listener.start({"toggle_2": "Ctrl+F2"},
                                            held={"toggle_2"}))
            self.assertIsNone(hotkey.listener_shortcut("toggle_2"))
        with mock.patch.object(listener, "_open_devices", return_value={"kbd": 99}), \
                mock.patch.object(hotkey.threading, "Thread"):
            self.assertTrue(listener.start({"toggle_2": "Ctrl+F2"},
                                           held={"toggle_2"}))
            self.assertEqual(hotkey.listener_shortcut("toggle_2"), "Ctrl+F2")
            listener.stop()
            self.assertIsNone(hotkey.listener_shortcut("toggle_2"))

    def test_aliases_and_modifier_order_identify_one_shortcut(self):
        for platform, combos in (
            ("darwin", ("Option+Cmd+D", "command + Alt + d")),
            ("win32", ("Win+Ctrl+D", "Control+Meta+D")),
            ("linux", ("Meta+Ctrl+D", "Control+Super+D")),
        ):
            with self.subTest(platform=platform), mock.patch.object(
                    hotkey.sys, "platform", platform):
                identities = {hotkey.shortcut_identity(c) for c in combos}
                self.assertEqual(len(identities), 1)
                self.assertNotIn(None, identities)
                self.assertNotIn(hotkey.shortcut_identity("D"), identities)
                self.assertIsNone(hotkey.shortcut_identity("Ctrl+Alt"))

    def test_clearing_a_slot_keeps_the_other_desktop_entries(self):
        conf = self.config(shortcut="Ctrl+Space",
                           shortcut_extras=["Ctrl+F2", "Ctrl+F3"])
        self.assertEqual(list(hotkey.dictation_shortcuts(conf)),
                         ["toggle", "toggle_2", "toggle_3"])
        conf["shortcut_extras"][0] = ""
        self.assertEqual(hotkey.dictation_shortcuts(conf),
                         {"toggle": "Ctrl+Space", "toggle_3": "Ctrl+F3"})
        self.assertEqual(hotkey.shortcut_spec("toggle_3"), hotkey.Shortcut(
            "toggle", "dikte-toggle-3.desktop", hotkey.SHORTCUTS["toggle"].name,
            "shortcut_extras", ""))
        self.assertIs(hotkey.shortcut_spec("toggle"), hotkey.SHORTCUTS["toggle"])
        self.assertEqual(hotkey.shortcut_spec("toggle_10").desktop_id,
                         "dikte-toggle-10.desktop")
        self.assertIsNone(hotkey.shortcut_spec("toggle_11"))
        self.assertIsNone(hotkey.shortcut_spec("toggle_../name"))


class Table(unittest.TestCase):
    """The one list of global shortcuts. The command line, the settings window
    and install.sh read it instead of keeping a copy each, so what it has to
    hold together is checked here rather than in three places."""

    def test_every_shortcut_remembers_itself_in_a_real_setting(self):
        for name, spec in hotkey.SHORTCUTS.items():
            with self.subTest(name=name):
                self.assertIn(spec.setting, cfg.DEFAULTS)

    def test_no_two_share_a_desktop_entry(self):
        ids = [spec.desktop_id for spec in hotkey.SHORTCUTS.values()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_only_the_toggle_falls_back_to_a_key_of_its_own(self):
        """The rest are off until you pick one, and emptying the box is how you
        turn them off again."""
        self.assertEqual(hotkey.SHORTCUTS["toggle"].fallback, "Ctrl+Space")
        self.assertEqual([name for name, spec in hotkey.SHORTCUTS.items()
                          if spec.fallback], ["toggle"])

    def test_the_uninstaller_takes_every_one_of_them_back(self):
        """uninstall.sh is shell and cannot read the table, so it carries the
        verbs and the desktop files twice; a new shortcut has to be in both."""
        script = (pathlib.Path(__file__).parents[1] / "scripts"
                  / "uninstall.sh").read_text("utf-8")
        verbs = re.search(r"for which in ([\w -]+); do", script).group(1).split()
        ids = re.search(r"for id in ([\w -]+); do", script).group(1).split()
        for name, spec in hotkey.SHORTCUTS.items():
            with self.subTest(name=name):
                self.assertIn(spec.verb, verbs)
                self.assertIn(spec.desktop_id.removesuffix(".desktop"), ids)

    def test_the_fallback_a_mac_gets_is_not_one_macos_already_holds(self):
        """Ctrl+Space switches the input source there and Cmd+Space is
        Spotlight, so the table's own fallback is Linux's and only Linux's."""
        with mock.patch.object(hotkey.sys, "platform", "darwin"):
            self.assertEqual(hotkey.default_combo("toggle"), "Ctrl+Option+Space")
            self.assertEqual(hotkey.default_combo("cancel"), "")
        with mock.patch.object(hotkey.sys, "platform", "linux"):
            self.assertEqual(hotkey.default_combo("toggle"), "Ctrl+Space")
            self.assertEqual(hotkey.default_combo("cancel"), "")


class ModsMatch(unittest.TestCase):
    """The combination has to be exact, or Ctrl+Space fires on Ctrl+Shift+Space."""

    def match(self, held, wanted):
        return hotkey.EvdevHotkey._mods_match(set(held), set(wanted))

    def test_the_wanted_modifier_is_down(self):
        self.assertTrue(self.match({29}, {"ctrl"}))

    def test_either_side_of_the_keyboard_counts(self):
        self.assertTrue(self.match({97}, {"ctrl"}))

    def test_nothing_held_and_nothing_wanted(self):
        self.assertTrue(self.match(set(), set()))

    def test_a_modifier_too_many(self):
        self.assertFalse(self.match({29, 42}, {"ctrl"}))

    def test_a_modifier_missing(self):
        self.assertFalse(self.match(set(), {"ctrl"}))

    def test_the_wrong_modifier(self):
        self.assertFalse(self.match({56}, {"ctrl"}))


@linux_only
class EvdevUnplug(DikteTest):
    """A receiver that is unplugged and comes back under the same name.

    Named pipes stand in for the event nodes: one whose writer has gone is
    readable for ever, which is what select() says about an unplugged device.
    """

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "event0")
        os.mkfifo(self.path)
        for patch in (mock.patch.object(hotkey.glob, "glob",
                                        side_effect=lambda _: [self.path]
                                        if os.path.exists(self.path) else []),
                      mock.patch.object(hotkey.EvdevHotkey, "RESCAN_SECONDS", 0.05,
                                        create=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.heard = threading.Event()
        self.listener = hotkey.EvdevHotkey()
        self.listener.triggered.connect(lambda _: self.heard.set(),
                                        Qt.ConnectionType.DirectConnection)
        self.addCleanup(self.listener.stop)

    def press(self, fd, *codes):
        for code in codes:
            os.write(fd, struct.pack(hotkey.EvdevHotkey.EVENT_FMT, 0, 0,
                                     hotkey.EV_KEY, code, 1))

    def plug(self):
        """The writing end, once the listener has the reading one open."""
        deadline = time.monotonic() + 3
        while True:
            try:
                return os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                if time.monotonic() > deadline:
                    self.fail("the listener never opened the device")
                time.sleep(0.01)

    def unplug(self, fd):
        os.unlink(self.path)
        os.close(fd)

    def test_an_unplugged_device_does_not_spin(self):
        calls = []
        real = select.select
        with mock.patch.object(hotkey.select, "select",
                               side_effect=lambda *a: calls.append(1) or real(*a)):
            self.assertTrue(self.listener.start({"toggle": "F9"}))
            self.unplug(self.plug())
            time.sleep(0.5)
            self.listener.stop()
        self.assertLess(len(calls), 50)

    def test_a_read_error_drops_the_device(self):
        reads = []

        def gone(*_):
            reads.append(1)
            raise OSError(errno.ENODEV, "No such device")

        self.assertTrue(self.listener.start({"toggle": "F9"}))
        fd = self.plug()
        with mock.patch.object(hotkey.os, "read", side_effect=gone):
            os.unlink(self.path)
            self.press(fd, 67)
            time.sleep(0.5)
            self.listener.stop()
        os.close(fd)
        self.assertEqual(len(reads), 1)

    def test_a_device_that_comes_back_is_heard(self):
        self.assertTrue(self.listener.start({"toggle": "F9"}))
        self.unplug(self.plug())
        os.mkfifo(self.path)
        fd = self.plug()
        self.addCleanup(os.close, fd)
        self.press(fd, 67)
        self.assertTrue(self.heard.wait(2))

    def test_a_modifier_held_while_unplugged_is_let_go(self):
        self.assertTrue(self.listener.start({"toggle": "F9"}))
        fd = self.plug()
        self.press(fd, 42)
        time.sleep(0.1)
        self.unplug(fd)
        os.mkfifo(self.path)
        fd = self.plug()
        self.addCleanup(os.close, fd)
        self.press(fd, 67)
        self.assertTrue(self.heard.wait(2))


class EvdevRelease(DikteTest):
    def listen(self, combo, events):
        listener = hotkey.EvdevHotkey()
        self.patch_attr(listener, "_open_devices", lambda *args: {"a": 1, "b": 2})
        self.patch_attr(listener, "_close", lambda fd: None)
        finished = threading.Event()

        def ready(*args):
            if events:
                return [events[0][0]], [], []
            finished.set()
            time.sleep(0.01)
            return [], [], []

        def read(fd, size):
            _, code, state, *kind = events.pop(0)
            if code is None:
                return b""
            event_type = kind[0] if kind else hotkey.EV_KEY
            return struct.pack(listener.EVENT_FMT, 0, 0, event_type, code, state)

        heard = []
        for signal in ("triggered", "released", "interrupted"):
            getattr(listener, signal).connect(
                lambda name, *_, kind=signal: heard.append((kind, name, len(events))),
                Qt.ConnectionType.DirectConnection)
        with mock.patch.object(select, "select", ready), mock.patch.object(os, "read", read):
            try:
                self.assertTrue(listener.start({"toggle": combo}, held={"toggle"}))
                self.assertTrue(finished.wait(2))
            finally:
                listener.stop()
        return heard

    def test_dropped_events_interrupt_and_ignore_stale_keys_until_report(self):
        dropped, report = (1, 3, 0, 0), (1, 0, 0, 0)
        heard = self.listen("Ctrl+Space", [
            (1, 29, 1), (2, 57, 1), dropped, (1, 29, 1), (1, 57, 1),
            report, (1, 57, 1), (1, 29, 1), (1, 57, 1), dropped, report])
        self.assertEqual(heard, [
            ("triggered", "toggle", 9), ("interrupted", "toggle", 8),
            ("triggered", "toggle", 2), ("interrupted", "toggle", 1)])

    def test_dropped_events_leave_the_other_keyboard_live(self):
        heard = self.listen("Space", [
            (2, 57, 1), (1, 3, 0, 0), (2, 57, 0), (1, 57, 1),
            (1, 0, 0, 0), (1, 57, 1), (1, 57, 0)])
        self.assertEqual(heard, [
            ("triggered", "toggle", 6), ("released", "toggle", 4),
            ("triggered", "toggle", 1), ("released", "toggle", 0)])

    def test_holding_d_alone_never_starts_meta_d_dictation(self):
        heard = self.listen("Meta+D", [
            (1, 32, 1), (1, 32, 0), (1, 125, 1), (1, 32, 1), (1, 125, 0)])
        self.assertEqual(heard, [
            ("triggered", "toggle", 1), ("released", "toggle", 0)])

    def test_only_the_matching_keyboard_releases_and_unplug_interrupts(self):
        heard = self.listen("Ctrl+Space", [
            (1, 29, 1), (2, 57, 1), (2, 57, 2), (1, 57, 0),
            (1, 29, 0), (2, 57, 0), (1, 29, 1), (2, 57, 1),
            (2, 57, 0), (2, 57, 1), (1, None, None)])
        self.assertEqual(heard, [
            ("triggered", "toggle", 9), ("released", "toggle", 6),
            ("triggered", "toggle", 3), ("released", "toggle", 2),
            ("triggered", "toggle", 1), ("interrupted", "toggle", 0)])


@linux_only
class Bindings(DikteTest):
    """start() before it reaches /dev/input, which a test may not read."""

    def test_a_binding_with_no_shortcut_is_skipped(self):
        listener = hotkey.EvdevHotkey()
        with mock.patch.object(listener, "_open_devices", return_value=[]):
            self.assertFalse(listener.start({"toggle": "", "ask": ""}))

    def test_an_unparsable_shortcut_is_reported_and_the_rest_go_on(self):
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        failures = []
        listener.failed.connect(failures.append)
        with mock.patch.object(listener, "_open_devices", return_value=[99]), \
                mock.patch.object(hotkey.threading, "Thread"):
            self.assertTrue(listener.start({"toggle": "Ctrl+F13",
                                            "ask": "Ctrl+Space"}))
        self.assertEqual(len(failures), 1)
        self.assertIn("Ctrl+F13", failures[0])
        self.assertEqual(list(listener._bindings), [57])

    def test_no_readable_devices_says_what_to_do_about_it(self):
        listener = hotkey.EvdevHotkey()
        failures = []
        listener.failed.connect(failures.append)
        with mock.patch.object(listener, "_open_devices", return_value=[]):
            self.assertFalse(listener.start({"toggle": "Ctrl+Space"}))
        self.assertIn("input", failures[0])

    def test_two_shortcuts_on_one_key_are_both_kept(self):
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        with mock.patch.object(listener, "_open_devices", return_value=[]), \
                mock.patch.object(hotkey.threading, "Thread") as thread:
            listener._open_devices.return_value = [99]
            self.assertTrue(listener.start({"toggle": "Ctrl+Space",
                                            "ask": "Ctrl+Alt+Space"}))
            thread.assert_called_once()
        self.assertEqual(len(listener._bindings[57]), 2)

    def test_starting_and_discarding_do_not_fire_on_each_other(self):
        """The two defaults are one modifier apart on the same key code, so the
        modifier set is the only thing keeping them apart."""
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        with mock.patch.object(listener, "_open_devices", return_value=[99]), \
                mock.patch.object(hotkey.threading, "Thread"):
            listener.start({"toggle": "Ctrl+Space", "cancel": "Ctrl+Alt+Space"})

        def fired(held):
            return [name for mods, name in listener._bindings[57]
                    if hotkey.EvdevHotkey._mods_match(held, mods)]

        self.assertEqual(fired({29}), ["toggle"])          # ctrl
        self.assertEqual(fired({29, 56}), ["cancel"])      # ctrl + alt
        self.assertEqual(fired({29, 42}), [])              # ctrl + shift


class Chooser(DikteTest):
    """Which mechanism the session gets, and everything keyed off that."""

    def setUp(self):
        super().setUp()
        self.patch_attr(hotkey.sys, "platform", "linux")
        self.addCleanup(hotkey._REGISTERED.clear)

    @contextlib.contextmanager
    def under(self, desktop, tools=True):
        """A session that says it is this desktop, with or without its tools."""
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}), \
                mock.patch.object(hotkey.shutil, "which",
                                  return_value="/usr/bin/tool" if tools else None):
            yield

    def test_gnome_when_the_session_says_so_and_gsettings_is_there(self):
        with self.under("GNOME"):
            self.assertEqual(hotkey.backend(), hotkey.GNOME)
            self.assertEqual(hotkey.desktop_name(), "GNOME")

    def test_kde_when_the_session_says_so_and_kwriteconfig_is_there(self):
        with self.under("KDE"):
            self.assertEqual(hotkey.backend(), hotkey.KDE)
            self.assertEqual(hotkey.desktop_name(), "KDE")

    def test_a_desktop_with_no_registry_is_the_listeners(self):
        """The bug this replaced: i3 was told KDE, and KWin was not running."""
        for desktop in ("i3", "XFCE", "X-Cinnamon", "sway", "MATE", ""):
            with self.subTest(desktop=desktop), self.under(desktop):
                self.assertEqual(hotkey.backend(), hotkey.LISTENER)

    def test_the_desktop_that_has_no_registry_is_called_by_its_own_name(self):
        with self.under("i3"):
            self.assertEqual(hotkey.desktop_name(), "i3")
        with self.under("XFCE:GNOME-Flashback", tools=False):
            self.assertEqual(hotkey.desktop_name(), "XFCE")
        with self.under(""):
            self.assertEqual(hotkey.desktop_name(), "This desktop")

    def test_a_gnome_session_with_no_gsettings_falls_back_to_the_listener(self):
        """Nothing to write the binding with, and KDE's file is not an answer:
        KWin is no more running here than it is on i3."""
        with self.under("GNOME", tools=False):
            self.assertEqual(hotkey.backend(), hotkey.LISTENER)

    def test_the_desktop_is_matched_loosely(self):
        for desktop in ("GNOME", "ubuntu:GNOME", "gnome"):
            with self.subTest(desktop=desktop), self.under(desktop):
                self.assertEqual(hotkey.backend(), hotkey.GNOME)
        for desktop in ("KDE", "KDE:plasma", "plasma"):
            with self.subTest(desktop=desktop), self.under(desktop):
                self.assertEqual(hotkey.backend(), hotkey.KDE)

    def test_only_a_registry_is_installed_into_and_only_kwin_waits(self):
        with self.under("KDE"):
            self.assertTrue(hotkey.installs_shortcuts())
            self.assertTrue(hotkey.shortcut_needs_restart())
        with self.under("GNOME"):
            self.assertTrue(hotkey.installs_shortcuts())
            self.assertFalse(hotkey.shortcut_needs_restart())
        with self.under("i3"):
            self.assertFalse(hotkey.installs_shortcuts())
            self.assertFalse(hotkey.shortcut_needs_restart())

    def test_installing_goes_to_whichever_it_is(self):
        with self.under("GNOME"), \
                mock.patch.object(hotkey, "install_gnome_shortcut",
                                  return_value=(True, "ok")) as gnome:
            hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        gnome.assert_called_once()

        with self.under("KDE"), \
                mock.patch.object(hotkey, "install_kde_shortcut",
                                  return_value=(True, "ok")) as kde:
            hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        kde.assert_called_once()

    def test_a_desktop_with_no_registry_installs_nothing_anywhere(self):
        with self.under("i3"), \
                mock.patch.object(hotkey, "install_kde_shortcut") as kde, \
                mock.patch.object(hotkey, "install_gnome_shortcut") as gnome:
            ok, message = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
            self.assertEqual(hotkey.shortcut_status(), "Ctrl+Space")
            hotkey.remove_shortcut()
            self.assertIsNone(hotkey.shortcut_status())
        kde.assert_not_called()
        gnome.assert_not_called()
        self.assertTrue(ok)
        self.assertIn("i3", message)
        self.assertNotIn("log out", message)

    def test_removing_and_reading_back_go_to_the_same_one(self):
        with self.under("GNOME"), \
                mock.patch.object(hotkey, "remove_gnome_shortcut") as remove, \
                mock.patch.object(hotkey, "gnome_shortcut_status",
                                  return_value="Ctrl+Space") as status:
            hotkey.remove_shortcut()
            self.assertEqual(hotkey.shortcut_status(), "Ctrl+Space")
        remove.assert_called_once()
        status.assert_called_once()

    def test_only_kde_has_a_list_of_conflicts_to_read(self):
        """A leftover kglobalshortcutsrc from a Plasma the user has since left
        would otherwise refuse combinations nothing is holding."""
        rc = self.path("kglobalshortcutsrc")
        rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.patch_attr(hotkey, "SHORTCUTS_FILE", rc)
        self.patch_attr(hotkey, "_kglobalaccel_call", lambda *_args: (False, None))
        with self.under("KDE"):
            self.assertTrue(hotkey.conflicting_shortcuts("Meta+W"))
        with self.under("i3"):
            self.assertEqual(hotkey.conflicting_shortcuts("Meta+W"), [])


@linux_only
class GnomeAccelerator(DikteTest):
    """Qt spells a combination one way, GNOME another."""

    def test_the_default_shortcut(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Space"), "<Primary>Space")

    def test_several_modifiers_keep_their_order(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Alt+A"), "<Primary><Alt>a")

    def test_the_synonyms(self):
        self.assertEqual(hotkey.gnome_accelerator("Meta+A"),
                         hotkey.gnome_accelerator("Super+A"))
        self.assertEqual(hotkey.gnome_accelerator("Control+A"),
                         hotkey.gnome_accelerator("Ctrl+A"))

    def test_a_modifier_repeated_is_written_once(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Control+A"), "<Primary>a")

    def test_modifiers_with_no_key_are_not_a_shortcut(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Alt"), "")
        self.assertEqual(hotkey.gnome_accelerator(""), "")

    def test_what_goes_out_comes_back_the_way_dikte_writes_it(self):
        for shortcut in ("Ctrl+Space", "Ctrl+Alt+A", "Shift+F9", "Super+M"):
            with self.subTest(shortcut=shortcut):
                accelerator = hotkey.gnome_accelerator(shortcut)
                self.assertEqual(hotkey.display_accelerator(accelerator), shortcut)

    def test_the_control_spelling_gnome_also_uses(self):
        self.assertEqual(hotkey.display_accelerator("<Control>a"), "Ctrl+A")

    def test_an_empty_binding(self):
        self.assertEqual(hotkey.display_accelerator(""), "")


@linux_only
class GsettingsArray(DikteTest):
    def test_a_list_of_paths(self):
        self.assertEqual(
            hotkey._gsettings_array("['/org/gnome/one/', '/org/gnome/two/']"),
            ["/org/gnome/one/", "/org/gnome/two/"])

    def test_the_empty_form_gsettings_prints(self):
        self.assertEqual(hotkey._gsettings_array("@as []"), [])

    def test_nothing_at_all(self):
        self.assertEqual(hotkey._gsettings_array(""), [])

    def test_something_that_is_not_an_array(self):
        with self.assertRaises(ValueError):
            hotkey._gsettings_array("'just a string'")


@linux_only
class GnomeShortcut(DikteTest):
    """The gsettings calls, without a session bus to make them against."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ,
                                          {"XDG_CURRENT_DESKTOP": "GNOME"}))
        self.enterContext(mock.patch.object(hotkey.shutil, "which",
                                            return_value="/usr/bin/gsettings"))

    def gsettings(self, listed="@as []", binding="'<Primary>Space'"):
        def run(cmd, **kwargs):
            if cmd[1] == "get" and cmd[3] == "custom-keybindings":
                return FakeCompleted(stdout=listed)
            return FakeCompleted(stdout=binding)
        return mock.patch.object(subprocess, "run", side_effect=run)

    def written(self, run, key):
        """The value the last `gsettings set ... <key>` was given."""
        for call in reversed(run.mock_calls):
            cmd = call.args[0] if call.args else []
            if len(cmd) > 4 and cmd[1] == "set" and cmd[3] == key:
                return cmd[4]
        return None

    def test_installing_registers_the_path_the_name_and_the_binding(self):
        with self.gsettings() as run:
            ok, message = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertIn("Ctrl+Space", message)
        self.assertIn(hotkey.DESKTOP_ID.removesuffix(".desktop"),
                      self.written(run, "custom-keybindings"))
        self.assertEqual(self.written(run, "command"), repr("dikte toggle"))
        self.assertEqual(self.written(run, "binding"), repr("<Primary>Space"))

    def test_installing_twice_does_not_list_the_path_twice(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path])) as run:
            hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertIsNone(self.written(run, "custom-keybindings"))

    def test_each_verb_gets_its_own_path(self):
        self.assertNotEqual(hotkey._gnome_path(hotkey.DESKTOP_ID),
                            hotkey._gnome_path(hotkey.ASK_DESKTOP_ID))

    def test_a_shortcut_gnome_cannot_express(self):
        with self.gsettings():
            ok, message = hotkey.install_shortcut("Ctrl+Alt", "dikte toggle")
        self.assertFalse(ok)
        self.assertIn("Ctrl+Alt", message)

    def test_no_session_bus_to_talk_to(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("no bus")):
            ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertFalse(ok)

    def test_reading_back_a_shortcut_that_is_registered(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path])):
            self.assertEqual(hotkey.shortcut_status(), "Ctrl+Space")

    def test_reading_back_one_that_is_not(self):
        with self.gsettings(listed="@as []"):
            self.assertIsNone(hotkey.shortcut_status())

    def test_removing_takes_the_path_off_the_list(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path, "/org/gnome/other/"])) as run:
            hotkey.remove_shortcut()
        self.assertEqual(self.written(run, "custom-keybindings"),
                         repr(["/org/gnome/other/"]))

    def test_removing_one_that_was_never_installed(self):
        with self.gsettings(listed="@as []"):
            hotkey.remove_shortcut()   # must not raise


@linux_only
class KdeShortcut(DikteTest):
    def setUp(self):
        super().setUp()
        self.apps = self.path("applications")
        self.apps.mkdir(parents=True)
        self.rc = self.path("kglobalshortcutsrc")
        self.patch_attr(hotkey, "APPLICATIONS_DIR", self.apps)
        self.patch_attr(hotkey, "SHORTCUTS_FILE", self.rc)
        # A Plasma session with kwriteconfig6 on it, whatever the machine
        # running the suite happens to be logged into.
        session = mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"})
        session.start()
        self.addCleanup(session.stop)
        self.patch_attr(hotkey.shutil, "which", lambda _name: "/usr/bin/tool")
        # Never reach the real session KGlobalAccel service during tests.
        self.dbus_calls = []
        self.dbus_handler = self._accept_dbus
        self.patch_attr(hotkey, "_kglobalaccel_call", self._fake_dbus_call)
        self.patch_attr(hotkey.time, "sleep", lambda _seconds: None)

    def _fake_dbus_call(self, method, typed_args):
        self.dbus_calls.append((method, typed_args))
        return self.dbus_handler(method, typed_args)

    @staticmethod
    def _accept_dbus(method, typed_args):
        if method == "setShortcut":
            keys = typed_args[1][1]
            return True, [list(keys)]
        if method in ("unregister", "isGlobalShortcutAvailable"):
            return True, [True]
        if method == "action":
            return True, [[]]
        return True, []

    def test_kde_keycode_maps_supported_combinations(self):
        self.assertEqual(hotkey.kde_keycode("Ctrl+Space"), 67108896)
        self.assertEqual(hotkey.kde_keycode("Ctrl+Alt+Space"), 201326624)
        self.assertEqual(hotkey.kde_keycode("Control+Space"), 67108896)
        self.assertEqual(hotkey.kde_keycode("Super+Space"),
                         hotkey.kde_keycode("Meta+Space"))
        self.assertIsNotNone(hotkey.kde_keycode("Ctrl++"))
        self.assertIsNone(hotkey.kde_keycode("Ctrl+Alt"))
        self.assertIsNone(hotkey.kde_keycode(""))
        self.assertIsNone(hotkey.kde_keycode(None))
        self.assertIsNone(hotkey.kde_keycode("Ctrl+BogusKey"))
        self.assertIsNone(hotkey.kde_keycode("Ctrl+Space, Ctrl+K"))

    def test_installing_writes_desktop_file_and_registers_live_with_kglobalaccel(self):
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        text = (self.apps / hotkey.DESKTOP_ID).read_text(encoding="utf-8")
        self.assertIn("Exec=dikte toggle", text)
        self.assertIn("X-KDE-GlobalAccel-CommandShortcut=true", text)
        self.assertIn("Ctrl+Space", message)
        self.assertNotIn("log out", message)
        action_id = [hotkey.DESKTOP_ID, "_launch", "Dikte",
                     "Dikte: start/stop recording"]
        self.assertEqual(self.dbus_calls, [
            ("action", [("i", 67108896)]),
            ("isGlobalShortcutAvailable",
             [("i", 67108896), ("s", hotkey.DESKTOP_ID)]),
            ("doRegister", [("as", action_id)]),
            ("setShortcut", [
                ("as", action_id),
                ("ai", [67108896]),
                ("u", hotkey.KDE_SET_PRESENT | hotkey.KDE_NO_AUTOLOADING),
            ]),
        ])

    def test_installing_falls_back_to_logout_notice_when_dbus_unavailable(self):
        self.dbus_handler = lambda _method, _args: (False, None)
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertIn("Ctrl+Space", message)
        self.assertIn("log out", message)

    def test_installing_falls_back_when_kglobalaccel_does_not_know_the_action(self):
        """No keys in the answer is not a refusal: the desktop file is too new
        for the running session, and the next login finds it."""
        def unknown(method, args):
            if method == "setShortcut":
                return True, [[]]
            return self._accept_dbus(method, args)

        self.dbus_handler = unknown
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertIn("log out", message)
        self.assertEqual(
            [method for method, _args in self.dbus_calls].count("setShortcut"), 2)

    def test_a_desktop_file_kde_has_not_seen_yet_is_tried_again(self):
        """KDE looks for new desktop files at most every 1.5 seconds, so the
        second key of a first install is not found at once."""
        answers = [[[]], [[67108896]]]
        waits = []

        def late(method, args):
            if method == "setShortcut":
                return True, answers.pop(0)
            return self._accept_dbus(method, args)

        self.dbus_handler = late
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()), \
                mock.patch.object(hotkey.time, "sleep", side_effect=waits.append):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertNotIn("log out", message)
        self.assertGreater(sum(waits), 1.5)
        self.assertEqual([method for method, _args in self.dbus_calls][-4:],
                         ["doRegister", "setShortcut"] * 2)

    def test_the_login_notice_names_the_key_that_waits(self):
        """install.sh prints it without the first line, after both keys."""
        self.dbus_handler = lambda _method, _args: (False, None)
        for language in ("en", "tr"):
            i18n.set_language(language)
            with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
                _ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
            self.assertIn("Ctrl+Space", message.partition("\n")[2])

    def test_installing_a_key_that_already_works_changes_nothing(self):
        """Dropping it and asking again would lose its place in front of a
        program that took the same key later."""
        def ours(method, args):
            if method == "action":
                return True, [[hotkey.DESKTOP_ID, "_launch", "Dikte", "Dikte"]]
            if method == "isGlobalShortcutAvailable":
                return True, [False]
            return self._accept_dbus(method, args)

        self.dbus_handler = ours
        # With a second key from System Settings, which has to survive too.
        for entry in ("Ctrl+Space", "Meta+J\\tCtrl+Space"):
            self.rc.write_text(f"[services][dikte-toggle.desktop]\n_launch={entry}\n",
                               encoding="utf-8")
            with mock.patch.object(subprocess, "run",
                                   return_value=FakeCompleted()) as run:
                ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
            self.assertTrue(ok)
            self.assertEqual(message, "Shortcut saved: Ctrl+Space")
            self.assert_nothing_was_changed(run)

    def test_a_live_key_the_file_does_not_have_is_written_there(self):
        """The file still holds a key that waited for a login, and it is what
        the next login goes by."""
        def ours(method, args):
            if method == "action":
                return True, [[hotkey.DESKTOP_ID, "_launch", "Dikte", "Dikte"]]
            return self._accept_dbus(method, args)

        self.dbus_handler = ours
        self.rc.write_text("[services][dikte-toggle.desktop]\n_launch=Meta+J\n",
                           encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            answer = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertEqual(answer, (True, "Shortcut saved: Ctrl+Space"))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][-3:], ["--key", "_launch", "Ctrl+Space"])
        self.assert_session_was_only_asked()

    def test_a_changed_command_waits_for_a_login(self):
        """The running KGlobalAccel starts the command it read at first, for the
        key it has as well as for a new one."""
        ours = [hotkey.DESKTOP_ID, "_launch", "Dikte", "Dikte"]
        for held, before, waits in ((ours, "old toggle", True), ([], "old toggle", True),
                                    (ours, "dikte toggle", False),
                                    ([], "dikte toggle", False)):
            self.dbus_handler = lambda method, args, held=held: (
                (True, [held]) if method == "action" else self._accept_dbus(method, args))
            for language, notice in (("en", "log out"), ("tr", "Oturumu yeniden açana")):
                i18n.set_language(language)
                (self.apps / hotkey.DESKTOP_ID).write_text(
                    f"[Desktop Entry]\nExec={before}\nName=Dikte\n", encoding="utf-8")
                with self.subTest(held=held, before=before, language=language), \
                        mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
                    ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
                    self.assertTrue(ok)
                    # install.sh prints the notice without the first line.
                    rest = message.partition("\n")[2]
                    self.assertEqual(notice in rest and "Ctrl+Space" in rest, waits)
                    self.assertEqual(bool(rest), waits)

    def test_a_refusal_does_not_hide_that_the_command_changed(self):
        """The next key has to come with the login notice all the same."""
        desktop_file = self.apps / hotkey.DESKTOP_ID
        desktop_file.write_text("[Desktop Entry]\nExec=old toggle\n", encoding="utf-8")
        self.dbus_handler = lambda _method, _args: (True, [False])
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            self.assertFalse(hotkey.install_kde_shortcut("Meta+W", "dikte toggle")[0])
            self.dbus_handler = self._accept_dbus
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertIn("log out", message)

    def test_the_holders_name_is_one_printable_line(self):
        self.dbus_handler = lambda method, _args: (True, {
            "action": [["x", "y", "Bad\x1b[31m\nName", "Do\u202e  it"]],
            "isGlobalShortcutAvailable": [False], "shortcut": [[]]}[method])
        answer = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assert_told_the_key_is_taken(*answer, holder="Bad [31m Name → Do it")

    def test_a_key_the_file_gives_us_but_the_session_does_not_is_refused(self):
        def behind(method, args):
            if method == "action":
                return True, [["other.desktop", "_launch", "Other", "Other"]]
            if method == "isGlobalShortcutAvailable":
                return True, [False]
            if method == "shortcut":
                return True, [[0]]
            return self._accept_dbus(method, args)

        self.dbus_handler = behind
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            answer = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assert_told_the_key_is_taken(*answer, holder="Other")
        self.assert_nothing_was_changed(run)

    def test_a_key_we_share_with_an_older_holder_can_be_installed_again(self):
        """That holder may not be running, and a press then reaches Dikte."""
        keycode = hotkey.kde_keycode("Meta+W")

        def shared(method, args):
            return True, {"action": [["kwin", "Overview", "KWin", "Overview"]],
                          "isGlobalShortcutAvailable": [False],
                          "shortcut": [[keycode]]}[method]

        self.dbus_handler = shared
        self.rc.write_text(SHORTCUTS_RC.replace("=Ctrl+Space", "=Meta+W"), encoding="utf-8")
        # Asked about when it was first installed, so not again.
        self.assertEqual(hotkey.conflicting_shortcuts("Meta+W"), [])
        self.assertIn(("shortcut", [("as", [hotkey.DESKTOP_ID, "_launch", "Dikte",
                                            "Dikte"])]), self.dbus_calls)
        desktop_file = self.apps / hotkey.DESKTOP_ID
        for before, notes in (("old toggle", 2), ("dikte toggle", 1)):
            for language in ("en", "tr"):
                i18n.set_language(language)
                desktop_file.write_text(f"[Desktop Entry]\nExec={before}\n", encoding="utf-8")
                with self.subTest(before=before, language=language), \
                        mock.patch.object(subprocess, "run",
                                          return_value=FakeCompleted()) as run:
                    ok, message = hotkey.install_kde_shortcut("Meta+W", "dikte toggle")
                    self.assertTrue(ok)
                    # install.sh prints these without the first line.
                    said = message.split("\n")[1:]
                    self.assertEqual(len(said), notes)
                    self.assertTrue(all("Meta+W" in line for line in said))
                    self.assertIn("KWin → Overview", said[-1])
                    self.assertIn("Exec=dikte toggle", desktop_file.read_text("utf-8"))
                    self.assert_nothing_was_changed(run)

    def test_the_desktop_file_is_swapped_so_that_kde_sees_a_changed_folder(self):
        """Written over in place, the folder keeps its time and KDE its old
        list of applications, with the old command in it."""
        desktop_file = self.apps / hotkey.DESKTOP_ID
        desktop_file.write_text("[Desktop Entry]\nExec=old toggle\n", encoding="utf-8")
        os.utime(self.apps, (1, 1))
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertGreater(self.apps.stat().st_mtime, 1)
        self.assertIn("Exec=dikte toggle", desktop_file.read_text("utf-8"))
        self.assertEqual(list(self.apps.iterdir()), [desktop_file])

    def assert_session_was_only_asked(self):
        self.assertLessEqual({method for method, _args in self.dbus_calls},
                             {"action", "isGlobalShortcutAvailable", "shortcut"})

    def assert_nothing_was_changed(self, run):
        """Neither in the session nor in kglobalshortcutsrc."""
        self.assert_session_was_only_asked()
        run.assert_not_called()

    def assert_told_the_key_is_taken(self, ok, message, holder="another shortcut",
                                     shortcut="Ctrl+Space"):
        self.assertFalse(ok)
        self.assertIn(f"KDE would not give Dikte {shortcut}; "
                      f"it is already used by: {holder}.", message)
        self.assertNotIn("saved", message)
        self.assertNotIn("log out", message)
        # install.sh prints the first line of an error and no more.
        self.assertNotIn("\n", message)

    def test_a_refusal_names_the_holder(self):
        """Another Dikte key is one like any other, and has to be freed first
        when two of them trade places."""
        for action, holder in (
                ([hotkey.CANCEL_DESKTOP_ID, "_launch", "Dikte: discard the recording",
                  "Dikte: discard the recording"], "Dikte: discard the recording"),
                (["kwin", "Overview", "KWin", "Toggle Overview"],
                 "KWin → Toggle Overview")):
            answers = {"action": [action], "isGlobalShortcutAvailable": [False],
                       "shortcut": [[]]}
            self.dbus_handler = lambda method, _args, said=answers: (True, said[method])
            with mock.patch.object(subprocess, "run",
                                   return_value=FakeCompleted()) as run:
                answer = hotkey.install_kde_shortcut("Meta+W", "dikte toggle")
            self.assert_told_the_key_is_taken(*answer, holder=holder, shortcut="Meta+W")
            self.assert_nothing_was_changed(run)

    def test_a_key_held_by_another_program_is_not_registered_or_promised(self):
        def held(method, args):
            if method == "isGlobalShortcutAvailable":
                return True, [False]
            return self._accept_dbus(method, args)

        self.dbus_handler = held
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            answer = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assert_told_the_key_is_taken(*answer)
        methods = [method for method, _args in self.dbus_calls]
        self.assertNotIn("doRegister", methods)
        self.assertNotIn("setShortcut", methods)

    def test_a_key_lost_while_registering_leaves_no_action_behind(self):
        """KGlobalAccel answers a refusal with key 0."""
        def refuse(method, args):
            if method == "setShortcut":
                return True, [[0]]
            return self._accept_dbus(method, args)

        self.dbus_handler = refuse
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            answer = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assert_told_the_key_is_taken(*answer)
        self.assertEqual(self.dbus_calls[-1][0], "unregister")
        # Nor an entry that the next login would bring back.
        self.assertIn("--delete", run.call_args.args[0])
        self.assertFalse((self.apps / hotkey.DESKTOP_ID).exists())

    def test_a_refused_key_leaves_the_previous_one_working(self):
        """Asked before anything is dropped, and the file keeps the key that
        KGlobalAccel goes on holding."""
        def held(method, args):
            if method == "isGlobalShortcutAvailable":
                return True, [False]
            return self._accept_dbus(method, args)

        self.dbus_handler = held
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            answer = hotkey.install_kde_shortcut("Meta+K", "dikte toggle")
        self.assert_told_the_key_is_taken(*answer, shortcut="Meta+K")
        self.assertEqual(hotkey.kde_shortcut_status(), "Ctrl+Space")
        self.assert_nothing_was_changed(run)

    def test_nothing_is_waited_for_when_the_key_is_taken(self):
        self.dbus_handler = lambda _method, _args: (True, [False])
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()), \
                mock.patch.object(hotkey.time, "sleep") as sleep:
            answer = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assert_told_the_key_is_taken(*answer)
        sleep.assert_not_called()

    def test_installing_falls_back_when_shortcut_has_no_qt_keycode(self):
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Alt", "dikte toggle")
        self.assertTrue(ok)
        self.assertIn("log out", message)
        self.assertEqual(self.dbus_calls, [])

    def test_the_shortcut_is_registered_under_the_desktop_id(self):
        with mock.patch.object(subprocess, "run",
                               return_value=FakeCompleted()) as run:
            hotkey.install_kde_shortcut("Meta+D", "dikte ask",
                                        name="Dikte: ask the agent",
                                        desktop_id=hotkey.ASK_DESKTOP_ID)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "kwriteconfig6")
        self.assertIn(hotkey.ASK_DESKTOP_ID, cmd)
        self.assertEqual(cmd[-1], "Meta+D")
        calls = dict(self.dbus_calls)
        self.assertEqual(calls["doRegister"][0][1][0], hotkey.ASK_DESKTOP_ID)
        self.assertEqual(calls["setShortcut"][1][1],
                         [hotkey.kde_keycode("Meta+D")])

    def test_each_verb_gets_its_own_entry(self):
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
            hotkey.install_kde_shortcut("Meta+M", "dikte meeting",
                                        desktop_id=hotkey.MEETING_DESKTOP_ID)
        self.assertTrue((self.apps / hotkey.DESKTOP_ID).exists())
        self.assertTrue((self.apps / hotkey.MEETING_DESKTOP_ID).exists())

    def test_no_kwriteconfig_installed(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertFalse(ok)
        self.assertIn("kglobalshortcutsrc", message)
        self.assert_session_was_only_asked()

    def test_removing_takes_the_desktop_file_and_unregisters_live(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            hotkey.remove_kde_shortcut()
        self.assertFalse((self.apps / hotkey.DESKTOP_ID).exists())
        self.assertIn("--delete", run.call_args.args[0])
        self.assertEqual(self.dbus_calls, [
            ("unregister", [("s", hotkey.DESKTOP_ID), ("s", "_launch")]),
        ])

    def test_removing_one_that_was_never_installed(self):
        self.dbus_handler = lambda _method, _args: (False, None)
        with mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            hotkey.remove_kde_shortcut()   # must not raise

    def test_the_registered_shortcut_is_read_back(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(hotkey.kde_shortcut_status(), "Ctrl+Space")

    def test_registered_shortcut_is_read_back_when_friendly_name_precedes_launch(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text(
            "[services][dikte-toggle.desktop]\n"
            "_k_friendly_name=Dikte\n"
            "_launch=Ctrl+Space\n",
            encoding="utf-8",
        )
        self.assertEqual(hotkey.kde_shortcut_status(), "Ctrl+Space")

    def test_cleared_launch_shortcut_reads_as_not_installed(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text(
            "[services][dikte-toggle.desktop]\n"
            "_k_friendly_name=Dikte\n"
            "_launch=none\n",
            encoding="utf-8",
        )
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_no_desktop_file_means_nothing_is_installed(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_a_desktop_file_with_no_entry_beside_it(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text("[kwin]\nOverview=Meta+W\n", encoding="utf-8")
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_no_shortcuts_file_at_all(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_a_combination_somebody_else_already_took(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        hits = hotkey.conflicting_shortcuts("Meta+W")
        self.assertEqual(len(hits), 1)
        self.assertIn("kwin", hits[0])
        self.assertIn("Overview", hits[0])

    def test_a_key_the_session_refuses_is_left_to_the_refusal(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.dbus_handler = lambda _method, _args: (True, [False])
        self.assertEqual(hotkey.conflicting_shortcuts("Meta+W"), [])
        self.assert_session_was_only_asked()
        # Without an answer the file is all there is to go by.
        self.dbus_handler = lambda _method, _args: (False, None)
        self.assertEqual(len(hotkey.conflicting_shortcuts("Meta+W")), 1)

    def test_our_own_entry_is_not_a_conflict(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])

    def test_a_free_combination(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Alt+J"), [])

    def test_a_tab_separated_entry_is_read_too(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        hits = hotkey.conflicting_shortcuts("Meta+Shift+Print")
        self.assertEqual(len(hits), 1)
        self.assertIn("spectacle", hits[0])

    def test_a_default_that_is_not_in_use_is_no_conflict(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(len(hotkey.conflicting_shortcuts("Ctrl+F10")), 1)
        self.assertEqual(hotkey.conflicting_shortcuts("Meta+F10"), [])

    def test_only_the_first_of_our_keys_is_read_back(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text("[services][dikte-toggle.desktop]\n"
                           "_launch=Ctrl+Space\\tMeta+J\n", encoding="utf-8")
        self.assertEqual(hotkey.kde_shortcut_status(), "Ctrl+Space")

    def test_no_shortcuts_file_means_no_conflicts(self):
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])


@linux_only
class InstallerShortcuts(DikteTest):
    """The part of install.sh that registers the keys, run for real with a
    stand-in for the Python it calls."""

    def install(self, answer="", code=0, error=""):
        script = (pathlib.Path(__file__).parents[1] / "install.sh").read_text("utf-8")
        helpers = "\n".join(re.findall(r"^(?:say|ok|warn)\(\).*$", script, re.M))
        section = script[script.index('KDE_NOTES=""'):script.index('\necho\nok "Done.')]
        tools = self.path("tools")
        tools.mkdir()
        # Called as `python3 -c ...` for the checks and as
        # `python3 ENTRY shortcut install NAME --combo KEYS` to install.
        fake = tools / "python3"
        fake.write_text(
            '#!/bin/sh\n[ "$1" = -c ] && { echo kde; exit 0; }\n'
            f'printf "{error}" "$6" >&2\nprintf "{answer}" "$6"\nexit {code}\n',
            encoding="utf-8")
        fake.chmod(0o755)
        env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}",
               "PY": str(fake), "ENTRY": "entry", "DIR": str(tools),
               "SHORTCUT": "Ctrl+Space", "CANCEL_SHORTCUT": "Meta+X"}
        done = subprocess.run(
            ["bash", "-c", f"set -euo pipefail\n{helpers}\n{section}"],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_live_keys_come_with_no_warning(self):
        said = self.install("Shortcut saved: %s")
        self.assertIn("Start and stop: Ctrl+Space", said)
        self.assertIn("Discard the recording: Meta+X", said)
        self.assertNotIn("!", said)

    def test_the_login_notice_is_printed_for_every_key_that_waits(self):
        said = self.install("Shortcut saved: %s\\n$6 waits for a login.")
        self.assertEqual(said.count("Ctrl+Space waits for a login."), 1)
        self.assertEqual(said.count("Meta+X waits for a login."), 1)

    def test_what_qt_says_about_the_locale_is_not_a_notice(self):
        said = self.install("Shortcut saved: %s\\n",
                            error="Detected locale C\\nQt depends on UTF-8\\n")
        self.assertNotIn("!", said)
        self.assertNotIn("locale", said)

    def test_an_error_that_is_not_dikte_s_own_is_shown_by_its_last_line(self):
        said = self.install(error="Traceback\\nImportError: no PyQt6\\n", code=1)
        self.assertIn("ImportError: no PyQt6", said)
        self.assertNotIn("Traceback", said)

    def test_a_taken_key_is_named_and_no_login_is_promised(self):
        said = self.install(code=1, error="Detected locale C\\n"
                                          "dikte: Another program holds it: %s\\n")
        self.assertIn("Another program holds it: Ctrl+Space", said)
        self.assertIn("Another program holds it: Meta+X", said)
        self.assertNotIn("Start and stop", said)
        self.assertNotIn("login", said)


@linux_only
class KdeGlobalAccelDbus(DikteTest):
    """The D-Bus transport to org.kde.KGlobalAccel, with a fake session bus."""

    def _fake_bus(self, connected=True, reply=None):
        sent = []

        class FakeBus:
            def isConnected(self):
                return connected

            def call(self, message, mode, timeout):
                sent.append((message.service(), message.path(),
                             message.interface(), message.member(), timeout))
                return reply

        return FakeBus(), sent

    def _fake_reply(self, ok=True, arguments=()):
        from PyQt6.QtDBus import QDBusMessage

        msg_type = (QDBusMessage.MessageType.ReplyMessage if ok
                    else QDBusMessage.MessageType.ErrorMessage)

        class FakeReply:
            def type(self):
                return msg_type

            def arguments(self):
                return list(arguments)

        return FakeReply()

    def test_sends_typed_call_to_kglobalaccel_and_returns_reply(self):
        bus, sent = self._fake_bus(
            connected=True, reply=self._fake_reply(ok=True, arguments=[[67108896]])
        )
        with mock.patch.object(hotkey, "_kde_session_bus", return_value=bus):
            ok, reply = hotkey._kglobalaccel_call("setShortcut", [
                ("as", [hotkey.DESKTOP_ID, "_launch", "Dikte",
                        "Dikte: start/stop recording"]),
                ("ai", [67108896]),
                ("u", hotkey.KDE_SET_PRESENT | hotkey.KDE_NO_AUTOLOADING),
            ])
        self.assertTrue(ok)
        self.assertEqual(reply, [[67108896]])
        self.assertEqual(sent, [(
            hotkey.KDE_GLOBALACCEL_SERVICE,
            hotkey.KDE_GLOBALACCEL_PATH,
            hotkey.KDE_GLOBALACCEL_INTERFACE,
            "setShortcut",
            hotkey.KDE_DBUS_TIMEOUT_MS,
        )])

    def test_disconnected_bus_returns_failure(self):
        bus, sent = self._fake_bus(connected=False)
        with mock.patch.object(hotkey, "_kde_session_bus", return_value=bus):
            ok, reply = hotkey._kglobalaccel_call("doRegister", [
                ("as", [hotkey.DESKTOP_ID, "_launch", "Dikte", "Dikte"]),
            ])
        self.assertFalse(ok)
        self.assertIsNone(reply)
        self.assertEqual(sent, [])

    def test_dbus_error_reply_returns_failure(self):
        bus, _sent = self._fake_bus(
            connected=True, reply=self._fake_reply(ok=False)
        )
        with mock.patch.object(hotkey, "_kde_session_bus", return_value=bus):
            ok, reply = hotkey._kglobalaccel_call("unregister", [
                ("s", hotkey.DESKTOP_ID), ("s", "_launch"),
            ])
        self.assertFalse(ok)
        self.assertIsNone(reply)


# --- macOS ----------------------------------------------------------------

class ParseMacShortcut(unittest.TestCase):
    def test_a_combination_a_mac_would_use(self):
        self.assertEqual(hotkey.parse_macos_shortcut("Cmd+Space"),
                         (hotkey.MAC_MODS["cmd"], 49))

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(hotkey.parse_macos_shortcut(" ctrl + option + a "),
                         hotkey.parse_macos_shortcut("Ctrl+Option+A"))

    def test_several_modifiers_are_one_number(self):
        modifiers, key = hotkey.parse_macos_shortcut("Cmd+Shift+M")
        self.assertEqual(modifiers,
                         hotkey.MAC_MODS["cmd"] | hotkey.MAC_MODS["shift"])
        self.assertEqual(key, hotkey.MAC_KEYS["m"])

    def test_the_names_a_mac_keyboard_uses(self):
        for name in ("cmd", "command", "meta", "super"):
            with self.subTest(name=name):
                self.assertEqual(hotkey.parse_macos_shortcut(f"{name}+space"),
                                 hotkey.parse_macos_shortcut("cmd+space"))
        self.assertEqual(hotkey.parse_macos_shortcut("option+a"),
                         hotkey.parse_macos_shortcut("alt+a"))

    def test_a_key_on_its_own(self):
        self.assertEqual(hotkey.parse_macos_shortcut("F5"), (0, 96))

    def test_modifiers_with_no_key(self):
        self.assertEqual(hotkey.parse_macos_shortcut("Cmd+Shift"), (None, None))

    def test_a_key_nobody_mapped(self):
        self.assertEqual(hotkey.parse_macos_shortcut("Cmd+F13"), (None, None))

    def test_two_keys_are_not_a_shortcut(self):
        self.assertEqual(hotkey.parse_macos_shortcut("A+B"), (None, None))

    def test_nothing(self):
        self.assertEqual(hotkey.parse_macos_shortcut(""), (None, None))
        self.assertEqual(hotkey.parse_macos_shortcut(None), (None, None))


class FakeCarbon:
    """Enough of Carbon to watch what the listener asks it for.

    The references are numbers standing in for pointers, which is all the code
    does with them: it collects them and hands them back to be unregistered.
    """

    def __init__(self, install=0, register=0):
        self.install, self.register = install, register   # what they return
        self.registered = []     # (key, modifiers, identifier)
        self.unregistered = []
        self.handlers_removed = 0
        self.pressed_id = 0
        self.parameter_result = 0

    def GetApplicationEventTarget(self):
        return 7000

    def InstallEventHandler(self, target, callback, count, spec, data, out):
        self.callback = callback
        self.kinds = [spec[index].eventKind for index in range(count)]
        if self.install == 0:
            out._obj.value = 8000
        return self.install

    def GetEventKind(self, event):
        return event or 5

    def GetEventTime(self, event):
        return 9.0 if event == 5 else 10.25

    def send(self, identifier, kind):
        self.pressed_id = identifier
        if kind in self.kinds:
            self.callback(None, kind, None)

    def RegisterEventHotKey(self, key, modifiers, identifier, target, options, out):
        if self.register != 0:
            return self.register
        self.registered.append((key, modifiers, identifier.id))
        out._obj.value = 9000 + len(self.registered)
        return 0

    def UnregisterEventHotKey(self, reference):
        self.unregistered.append(reference.value)
        return 0

    def RemoveEventHandler(self, handler):
        self.handlers_removed += 1
        return 0

    def GetEventParameter(self, event, kind, name, wanted_type, size, out_size, out):
        out._obj.id = self.pressed_id
        return self.parameter_result


class CarbonListener(DikteTest):
    """What the listener asks macOS for, without a Mac to ask."""

    def setUp(self):
        super().setUp()
        self.carbon = FakeCarbon()
        self.patch_attr(hotkey, "_carbon", lambda: self.carbon)
        self.addCleanup(hotkey._REGISTERED.clear)
        self.listener = hotkey.CarbonHotkey()
        self.addCleanup(self.listener.stop)
        self.failures = []
        self.listener.failed.connect(self.failures.append)

    def test_every_binding_is_asked_for_by_position_and_modifier(self):
        self.assertTrue(self.listener.start({"toggle": "Ctrl+Option+Space"}))
        self.assertEqual(self.carbon.registered,
                         [(49, hotkey.MAC_MODS["ctrl"] | hotkey.MAC_MODS["option"], 1)])
        self.assertEqual(self.failures, [])
        self.assertTrue(self.listener.running)

    def fn_services(self):
        self.appkit = mock.Mock()
        self.appkit.event_subtype.return_value = 8
        self.patch_attr(mac_window, "_appkit", lambda: self.appkit)
        self.events = mock.Mock()
        self.events.CGPreflightListenEventAccess.return_value = True
        self.loop = mock.Mock()
        self.patch_attr(hotkey, "_fn_services",
                        lambda: (self.events, self.loop, 1))
        self.heard = []
        self.listener.triggered.connect(self.heard.append)

    def test_queued_shortcuts_keep_their_original_press_duration(self):
        self.listener.start({"toggle": "Cmd+Space"}, held={"toggle"})
        durations = []
        self.listener.released.connect(
            lambda slot, duration=None: durations.append(duration))
        self.carbon.send(1, 5)
        self.carbon.send(1, 6)
        self.assertEqual(durations, [1.25])

    def test_carbon_pairs_only_watched_presses_and_releases(self):
        self.listener.start({"toggle": "Cmd+Space", "ask": "Cmd+A"},
                            held={"toggle"})
        pressed, released = [], []
        self.listener.triggered.connect(pressed.append)
        self.listener.released.connect(released.append)
        for identifier, kind in [(1, 5), (1, 5), (2, 5), (2, 6), (1, 6), (1, 6)]:
            self.carbon.send(identifier, kind)
        self.assertEqual(pressed, ["toggle", "ask"])
        self.assertEqual(released, ["toggle"])

    def send_key(self, code, flags, kind=12, repeat=False):
        mask, callback = self.events.CGEventTapCreate.call_args.args[3:5]
        if kind < 64 and not mask & (1 << kind):
            return
        if kind == 14:
            self.appkit.ask_signed.return_value = code
        self.events.CGEventGetIntegerValueField.side_effect = (
            lambda event, field: code if field == 9 else repeat)
        self.events.CGEventGetFlags.return_value = flags
        self.events.CGEventGetTimestamp.return_value = 10_000_000_000
        self.assertEqual(callback(None, kind, 1, None), 1)

    def test_held_fn_interrupts_on_delete_or_tap_loss_and_recovers(self):
        self.fn_services()
        released, interrupted = [], []
        self.listener.released.connect(released.append)
        self.listener.interrupted.connect(interrupted.append)
        self.listener.start({"toggle_2": "Fn"}, held={"toggle_2"})
        self.send_key(63, 0x840000)
        self.send_key(63, 0x40000)
        self.send_key(63, 0x800000)
        self.assertEqual(self.heard, ["toggle_2"])
        self.send_key(117, 0x800000, kind=10)
        self.send_key(117, 0x800000, kind=11)
        self.send_key(63, 0)
        self.send_key(63, 0x800000)
        self.send_key(0, 0, kind=0xFFFFFFFE)
        self.send_key(63, 0)
        self.assertEqual(interrupted, ["toggle_2", "toggle_2"])
        self.assertEqual(released, [])
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle_2"] * 3)
        self.assertEqual(released, ["toggle_2"])

    def test_brightness_interrupts_held_fn_without_sending_the_recording(self):
        self.fn_services()
        interrupted, released = [], []
        self.listener.interrupted.connect(interrupted.append)
        self.listener.released.connect(released.append)
        self.listener.start({"toggle": "Fn"}, held={"toggle"})
        self.send_key(63, 0x800000)
        self.send_key(0, 0x800000, kind=14)
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle"])
        self.assertEqual(interrupted, ["toggle"])
        self.assertEqual(released, [])

    def test_lost_carbon_release_does_not_interrupt_a_held_fn(self):
        self.fn_services()
        interrupted, released = [], []
        self.listener.interrupted.connect(interrupted.append)
        self.listener.released.connect(released.append)
        self.listener.start({"toggle": "Fn", "toggle_2": "Cmd+A"},
                            held={"toggle", "toggle_2"})
        self.carbon.send(2, 5)
        self.send_key(63, 0x800000)
        self.carbon.parameter_result = -50
        self.carbon.send(2, 6)
        self.assertEqual(interrupted, ["toggle_2"])
        self.send_key(63, 0)
        self.assertEqual(released, ["toggle"])

    def test_fn_reports_and_fires_the_extra_slot(self):
        self.fn_services()
        self.assertTrue(self.listener.start({"toggle": "Ctrl+Space",
                                             "toggle_10": "Fn"}))
        with mock.patch.object(hotkey.sys, "platform", "darwin"):
            self.assertEqual(hotkey.shortcut_status("dikte-toggle-10.desktop"),
                             "Fn")
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle_10"])

    def test_fn_fires_on_its_own_release_without_claiming_a_carbon_key(self):
        self.fn_services()
        self.assertTrue(self.listener.start({"ask": "Fn"}))
        self.assertTrue(self.listener.running)
        self.assertEqual(self.carbon.registered, [])
        self.send_key(63, 0x800000)
        self.assertEqual(self.heard, [])
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["ask"])
        self.listener.stop()
        self.assertFalse(self.listener.running)
        self.loop.CFMachPortInvalidate.assert_called_once_with(
            self.events.CGEventTapCreate.return_value)

    def test_fn_with_another_key_does_not_trigger_dictation(self):
        self.fn_services()
        self.listener.start({"toggle": "fn"})
        self.send_key(63, 0)
        self.send_key(63, 0x800000)
        self.send_key(117, 0x800000, kind=10)
        self.send_key(117, 0x800000, kind=11)
        self.send_key(63, 0)
        self.send_key(63, 0x840000)
        self.send_key(63, 0x40000)
        self.send_key(63, 0x800000)
        self.send_key(56, 0x820000)
        self.send_key(56, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, [])

    def test_a_key_already_down_is_not_a_standalone_fn_press(self):
        self.fn_services()
        self.listener.start({"toggle": "Fn"})
        self.send_key(117, 0, kind=10)
        self.send_key(117, 0, kind=10, repeat=True)
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.send_key(117, 0, kind=11)
        self.assertEqual(self.heard, [])
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle"])

    def test_fn_cannot_be_assigned_twice_and_never_replaces_another_key(self):
        self.fn_services()
        self.listener.start({"toggle": "Fn", "ask": "fn", "cancel": "Ctrl+D"})
        self.assertEqual(len(self.failures), 1)
        self.assertIn("Fn", self.failures[0])
        self.assertEqual(len(self.carbon.registered), 1)
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle"])

    def test_fn_chords_never_toggle_and_the_next_fn_still_works(self):
        self.fn_services()
        self.listener.start({"toggle": "Fn"})
        fn = 0x800000
        for chord, down, up in (
            ("brightness", (0x30A00, fn, 14), (0x30B00, 0, 14)),
            ("F1", (122, fn, 10), (122, fn, 11)),
            ("A", (0, fn, 10), (0, fn, 11)),
            ("Shift", (56, fn | 0x20000, 12), (56, fn, 12)),
        ):
            for fn_first in (True, False):
                with self.subTest(chord=chord, fn_first=fn_first):
                    self.heard.clear()
                    self.send_key(63, fn)
                    self.send_key(*down)
                    if fn_first:
                        self.send_key(63, 0)
                    self.send_key(*up)
                    if not fn_first:
                        self.send_key(63, fn)
                        self.send_key(63, 0)
                    self.assertEqual(self.heard, [])
                    self.send_key(63, fn)
                    self.send_key(63, 0)
                    self.assertEqual(self.heard, ["toggle"])

    def test_fn_while_volume_down_is_held_is_not_a_shortcut(self):
        self.fn_services()
        self.listener.start({"toggle": "Fn"})
        self.send_key(0x10A00, 0, kind=14)
        self.send_key(0x10A01, 0, kind=14)
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, [])
        self.send_key(0x10B00, 0, kind=14)
        self.send_key(63, 0x800000)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle"])

    def test_a_mouse_system_event_is_not_a_media_key(self):
        self.fn_services()
        self.appkit.event_subtype.return_value = 7
        self.listener.start({"toggle": "Fn"})
        self.send_key(63, 0x800000)
        self.send_key(0, 0, kind=14)
        self.send_key(63, 0)
        self.assertEqual(self.heard, ["toggle"])

    def test_denied_fn_access_leaves_other_shortcuts_working(self):
        self.fn_services()
        self.events.CGPreflightListenEventAccess.return_value = False
        self.assertTrue(self.listener.start({"toggle": "Fn", "ask": "Ctrl+D"}))
        self.events.CGEventTapCreate.assert_not_called()
        self.assertIn("Input Monitoring", self.failures[0])
        self.assertIn("remove it from the list and add it again", self.failures[0])
        self.assertEqual(len(self.carbon.registered), 1)

    def test_a_failed_tap_is_not_reported_as_a_live_shortcut(self):
        self.fn_services()
        self.events.CGEventTapCreate.return_value = None
        self.assertFalse(self.listener.start({"toggle": "Fn"}))
        self.assertIn("Could not listen", self.failures[0])

    def test_a_disabled_tap_drops_a_held_fn_before_resuming(self):
        self.fn_services()
        self.listener.start({"toggle": "Fn"})
        self.send_key(63, 0x800000)
        self.send_key(0, 0, kind=0xFFFFFFFE)
        self.send_key(63, 0)
        self.assertEqual(self.heard, [])
        self.events.CGEventTapEnable.assert_called_once_with(
            self.events.CGEventTapCreate.return_value, True)

    def test_a_binding_with_no_shortcut_is_skipped(self):
        self.assertFalse(self.listener.start({"toggle": "", "ask": ""}))
        self.assertEqual(self.carbon.registered, [])
        self.assertFalse(self.listener.running)

    def test_an_unparsable_shortcut_is_reported_and_the_rest_go_on(self):
        self.assertTrue(self.listener.start({"toggle": "Cmd+F13",
                                             "ask": "Cmd+Shift+Space"}))
        self.assertEqual(len(self.failures), 1)
        self.assertIn("Cmd+F13", self.failures[0])
        self.assertEqual(len(self.carbon.registered), 1)

    def test_a_combination_another_application_already_holds(self):
        """The conflict warning macOS has: it is the answer to asking."""
        self.carbon.register = -9878        # eventHotKeyExistsErr
        self.assertFalse(self.listener.start({"toggle": "Cmd+Shift+Space"}))
        self.assertIn("Cmd+Shift+Space", self.failures[0])
        self.assertFalse(self.listener.running)

    def test_a_handler_that_will_not_install(self):
        self.carbon.install = -50
        self.assertFalse(self.listener.start({"toggle": "Cmd+Shift+Space"}))
        self.assertEqual(self.carbon.registered, [])
        self.assertEqual(len(self.failures), 1)

    def test_no_carbon_to_talk_to(self):
        self.patch_attr(hotkey, "_carbon",
                        mock.Mock(side_effect=OSError("no such library")))
        self.assertFalse(self.listener.start({"toggle": "Cmd+Shift+Space"}))
        self.assertIn("no such library", self.failures[0])

    def test_the_key_press_arrives_under_the_name_it_was_registered_with(self):
        self.listener.start({"toggle": "Cmd+Shift+Space", "ask": "Cmd+Shift+A"})
        heard = []
        self.listener.triggered.connect(heard.append)
        self.carbon.pressed_id = 2          # the second binding, which is "ask"
        self.listener._callback(None, 0, None)
        self.assertEqual(heard, ["ask"])

    def test_a_press_carbon_could_not_identify_is_dropped(self):
        self.listener.start({"toggle": "Cmd+Shift+Space"})
        heard = []
        self.listener.triggered.connect(heard.append)
        self.carbon.parameter_result = -50
        self.listener._callback(None, 0, None)
        self.assertEqual(heard, [])

    def test_stopping_hands_every_registration_back(self):
        self.listener.start({"toggle": "Cmd+Shift+Space", "ask": "Cmd+Shift+A"})
        self.listener.stop()
        self.assertEqual(self.carbon.unregistered, [9001, 9002])
        self.assertEqual(self.carbon.handlers_removed, 1)
        self.assertFalse(self.listener.running)

    def test_starting_twice_does_not_leave_the_first_set_behind(self):
        self.listener.start({"toggle": "Cmd+Shift+Space"})
        self.listener.start({"toggle": "Cmd+Shift+A"})
        self.assertEqual(self.carbon.unregistered, [9001])
        self.assertEqual(len(self.listener._registrations), 1)

    def test_what_it_registered_is_what_the_status_line_reads_back(self):
        with mock.patch.object(hotkey.sys, "platform", "darwin"):
            self.listener.start({"toggle": "Ctrl+Option+Space",
                                 "meeting": "Ctrl+Option+M"})
            self.assertEqual(hotkey.shortcut_status(), "Ctrl+Option+Space")
            self.assertEqual(hotkey.shortcut_status(hotkey.MEETING_DESKTOP_ID),
                             "Ctrl+Option+M")
            self.listener.stop()
            self.assertIsNone(hotkey.shortcut_status())


class MacChooser(DikteTest):
    """What the shortcut verbs mean where there is nothing to write them into."""

    def setUp(self):
        super().setUp()
        self.patch_attr(hotkey.sys, "platform", "darwin")
        self.addCleanup(hotkey._REGISTERED.clear)

    def test_the_listener_is_the_one_macos_has(self):
        self.assertIsInstance(hotkey.listener(), hotkey.CarbonHotkey)

    def test_everywhere_else_reads_the_keyboard_itself(self):
        with mock.patch.object(hotkey.sys, "platform", "linux"):
            self.assertIsInstance(hotkey.listener(), hotkey.EvdevHotkey)

    def test_there_is_nothing_to_install_into(self):
        self.assertFalse(hotkey.installs_shortcuts())
        self.assertFalse(hotkey.shortcut_needs_restart())
        self.assertEqual(hotkey.desktop_name(), "macOS")

    def test_installing_records_it_rather_than_writing_anything(self):
        with mock.patch.object(hotkey.subprocess, "run") as run:
            ok, message = hotkey.install_shortcut("Cmd+Shift+Space", "dikte toggle")
        run.assert_not_called()
        self.assertTrue(ok)
        self.assertIn("Cmd+Shift+Space", message)
        self.assertEqual(hotkey.shortcut_status(), "Cmd+Shift+Space")

    def test_removing_takes_it_back_out(self):
        hotkey.install_shortcut("Cmd+Shift+Space", "dikte toggle")
        hotkey.remove_shortcut()
        self.assertIsNone(hotkey.shortcut_status())

    def test_each_verb_is_kept_apart(self):
        hotkey.install_shortcut("Cmd+Shift+Space", "dikte toggle")
        hotkey.install_shortcut("Cmd+Shift+M", "dikte meeting",
                                desktop_id=hotkey.MEETING_DESKTOP_ID)
        self.assertEqual(hotkey.shortcut_status(), "Cmd+Shift+Space")
        self.assertEqual(hotkey.shortcut_status(hotkey.MEETING_DESKTOP_ID),
                         "Cmd+Shift+M")

    def test_no_list_of_conflicts_to_read(self):
        """Not even KDE's file, which a Mac could well have a copy of."""
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])

    def test_a_combination_is_checked_against_the_mac_table(self):
        self.assertTrue(hotkey.valid_shortcut("Cmd+Shift+Space"))
        self.assertFalse(hotkey.valid_shortcut("Ctrl+F13"))

    def test_the_other_table_is_the_one_used_elsewhere(self):
        with mock.patch.object(hotkey.sys, "platform", "linux"):
            self.assertTrue(hotkey.valid_shortcut("Ctrl+F1"))
            self.assertFalse(hotkey.valid_shortcut("Cmd+Space"))


# --- Windows ----------------------------------------------------------------

class ParseWindowsShortcut(unittest.TestCase):
    def test_the_default(self):
        self.assertEqual(hotkey.parse_windows_shortcut("Ctrl+Space"),
                         (hotkey.WIN_MODS["ctrl"], 0x20))

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(hotkey.parse_windows_shortcut(" ctrl + SPACE "),
                         hotkey.parse_windows_shortcut("Ctrl+Space"))

    def test_several_modifiers_are_one_number(self):
        modifiers, key = hotkey.parse_windows_shortcut("Ctrl+Shift+M")
        self.assertEqual(modifiers,
                         hotkey.WIN_MODS["ctrl"] | hotkey.WIN_MODS["shift"])
        self.assertEqual(key, hotkey.WIN_KEYS["m"])

    def test_the_synonyms_land_on_one_number(self):
        for name in ("meta", "super", "win"):
            with self.subTest(name=name):
                self.assertEqual(hotkey.parse_windows_shortcut(f"{name}+space"),
                                 (hotkey.WIN_MODS["win"], 0x20))
        self.assertEqual(hotkey.parse_windows_shortcut("Control+Space"),
                         hotkey.parse_windows_shortcut("Ctrl+Space"))

    def test_a_key_on_its_own(self):
        self.assertEqual(hotkey.parse_windows_shortcut("F9"),
                         (0, hotkey.WIN_KEYS["f9"]))

    def test_modifiers_with_no_key(self):
        self.assertEqual(hotkey.parse_windows_shortcut("Ctrl+Alt"), (None, None))

    def test_a_key_nobody_mapped(self):
        self.assertEqual(hotkey.parse_windows_shortcut("Ctrl+F13"), (None, None))

    def test_something_that_is_not_even_a_string(self):
        self.assertEqual(hotkey.parse_windows_shortcut(None), (None, None))


class FakeWinHotkeys:
    """user32 and kernel32, as much of both as the listener calls.

    The message queue is a real queue: GetMessageW blocks on it the way the
    real one blocks on the thread's, so the listener runs its actual loop and
    a test presses the key by posting the message a press would.
    """

    def __init__(self):
        self.registered = {}    # identifier -> (modifiers, key)
        self.refused = set()    # (modifiers, key) another program holds
        self.unregistered = []
        self.queue = queue.Queue()
        self.down = set()
        self.checked = set()

    # --- user32
    def RegisterHotKey(self, hwnd, identifier, modifiers, key):
        if (modifiers & ~hotkey.WIN_MOD_NOREPEAT, key) in self.refused:
            return 0
        self.registered[identifier] = (modifiers, key)
        return 1

    def UnregisterHotKey(self, hwnd, identifier):
        self.unregistered.append(identifier)
        self.registered.pop(identifier, None)
        return 1

    def PeekMessageW(self, reference, hwnd, low, high, remove):
        return not self.queue.empty()

    def GetAsyncKeyState(self, code):
        self.checked.add(code)
        return 0x8000 if code in self.down else 1

    def GetMessageW(self, reference, hwnd, low, high):
        kind, wparam = self.queue.get()
        if kind == hotkey.WM_QUIT:
            return 0
        message = reference._obj
        message.message = kind
        message.wParam = wparam
        return 1

    def PostThreadMessageW(self, thread_id, message, wparam, lparam):
        self.queue.put((message, wparam))
        return 1

    # --- kernel32
    def GetCurrentThreadId(self):
        return 1

    # --- the keyboard
    def press(self, identifier):
        self.queue.put((hotkey.WM_HOTKEY, identifier))


class WinListener(DikteTest):
    """What the listener asks Windows for, without a Windows to ask."""

    def setUp(self):
        super().setUp()
        self.api = FakeWinHotkeys()
        self.patch_attr(hotkey, "_win_input", lambda: (self.api, self.api))
        self.addCleanup(hotkey._REGISTERED.clear)
        self.listener = hotkey.WinHotkey()
        self.addCleanup(self.listener.stop)
        self.failures = []
        # Direct, because the emits come from the listener's own thread and
        # there is no event loop here to carry a queued one across.
        self.listener.failed.connect(self.failures.append,
                                     Qt.ConnectionType.DirectConnection)

    @staticmethod
    def settles(seen, count=1):
        """The signals arrive from the listener's own thread, not this one."""
        deadline = time.monotonic() + 2
        while len(seen) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        return seen

    def test_only_active_windows_chords_are_checked_until_release(self):
        pressed, released, interrupted = [], [], []
        direct = Qt.ConnectionType.DirectConnection
        self.listener.triggered.connect(pressed.append, direct)
        self.listener.released.connect(released.append, direct)
        self.listener.interrupted.connect(interrupted.append, direct)
        self.listener.start({"toggle_2": "Ctrl+Space", "ask": "F9"},
                            held={"toggle_2"})
        self.api.press(2)
        self.assertEqual(self.settles(pressed), ["ask"])
        self.assertFalse(self.api.checked)
        for index, code in enumerate((0x11, 0x20), 1):
            self.api.down = {0x11, 0x20}
            self.api.press(1)
            self.assertEqual(self.settles(pressed, index + 1)[-1], "toggle_2")
            self.assertEqual(self.settles(self.api.checked, 2), {0x11, 0x20})
            self.assertEqual(len(released), index - 1)
            self.api.down.remove(code)
            self.assertEqual(self.settles(released, index), ["toggle_2"] * index)
        self.api.down = {0x11, 0x20}
        self.api.press(1)
        self.assertEqual(len(self.settles(pressed, 4)), 4)
        self.listener.stop()
        self.assertEqual(interrupted, ["toggle_2"])
        self.assertEqual(self.api.registered, {})

    def test_windows_reports_the_extra_slot(self):
        self.assertTrue(self.listener.start({"toggle_2": "Ctrl+F2"}))
        with mock.patch.object(hotkey.sys, "platform", "win32"):
            self.assertEqual(hotkey.shortcut_status("dikte-toggle-2.desktop"),
                             "Ctrl+F2")

    def test_every_binding_is_registered_with_its_modifiers(self):
        self.assertTrue(self.listener.start({"toggle": "Ctrl+Space",
                                             "cancel": "Ctrl+Shift+Space"}))
        norepeat = hotkey.WIN_MOD_NOREPEAT
        self.assertEqual(self.api.registered, {
            1: (hotkey.WIN_MODS["ctrl"] | norepeat, 0x20),
            2: (hotkey.WIN_MODS["ctrl"] | hotkey.WIN_MODS["shift"] | norepeat, 0x20),
        })

    def test_what_landed_is_what_the_status_line_shows(self):
        self.listener.start({"toggle": "Ctrl+Space"})
        self.assertEqual(hotkey._REGISTERED,
                         {hotkey.DESKTOP_ID: "Ctrl+Space"})

    def test_a_press_arrives_under_the_name_it_was_registered_as(self):
        seen = []
        self.listener.triggered.connect(seen.append,
                                        Qt.ConnectionType.DirectConnection)
        self.listener.start({"toggle": "Ctrl+Space", "cancel": "Ctrl+Shift+Space"})
        self.api.press(2)
        self.assertEqual(self.settles(seen), ["cancel"])

    def test_a_held_combination_is_reported_and_the_rest_still_land(self):
        self.api.refused = {(hotkey.WIN_MODS["ctrl"], 0x20)}
        started = self.listener.start({"toggle": "Ctrl+Space",
                                       "cancel": "Ctrl+Shift+Space"})
        self.assertTrue(started)
        self.assertIn("Ctrl+Space", self.settles(self.failures)[0])
        self.assertEqual(list(self.api.registered), [2])

    def test_an_unparsable_binding_is_reported(self):
        self.assertFalse(self.listener.start({"toggle": "Ctrl+F13"}))
        self.assertIn("Ctrl+F13", self.failures[0])

    def test_nothing_but_empty_bindings_does_not_start(self):
        self.assertFalse(self.listener.start({"toggle": "", "cancel": ""}))
        self.assertFalse(self.listener.running)

    def test_stop_lets_go_of_everything(self):
        self.listener.start({"toggle": "Ctrl+Space", "cancel": "Ctrl+Shift+Space"})
        self.listener.stop()
        self.assertEqual(self.api.registered, {})
        self.assertEqual(hotkey._REGISTERED, {})
        self.assertFalse(self.listener.running)

    def test_a_second_start_is_a_clean_slate(self):
        self.listener.start({"toggle": "Ctrl+Space"})
        self.assertTrue(self.listener.start({"toggle": "Ctrl+Shift+Space"}))
        self.assertEqual(self.api.registered,
                         {1: (hotkey.WIN_MODS["ctrl"] | hotkey.WIN_MODS["shift"]
                              | hotkey.WIN_MOD_NOREPEAT, 0x20)})


class WindowsChooser(DikteTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(hotkey.sys, "platform", "win32"))
        self.addCleanup(hotkey._REGISTERED.clear)

    def test_the_listener_is_the_windows_hotkey_service(self):
        self.assertIsInstance(hotkey.listener(), hotkey.WinHotkey)

    def test_a_combination_is_checked_against_the_windows_table(self):
        self.assertTrue(hotkey.valid_shortcut("Ctrl+Space"))
        self.assertFalse(hotkey.valid_shortcut("Ctrl+F13"))

    def test_no_registry_to_write_into_and_no_restart_to_wait_for(self):
        self.assertFalse(hotkey.installs_shortcuts())
        self.assertFalse(hotkey.shortcut_needs_restart())
        self.assertEqual(hotkey.desktop_name(), "Windows")

    def test_installing_records_it_rather_than_writing_anything(self):
        with mock.patch.object(hotkey.subprocess, "run") as run:
            ok, message = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        run.assert_not_called()
        self.assertTrue(ok)
        self.assertEqual(hotkey.shortcut_status(), "Ctrl+Space")
        hotkey.remove_shortcut()
        self.assertIsNone(hotkey.shortcut_status())

    def test_no_list_of_conflicts_to_read(self):
        """Not even KDE's file, which a dual-boot home directory could hold."""
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])


if __name__ == "__main__":
    unittest.main()
