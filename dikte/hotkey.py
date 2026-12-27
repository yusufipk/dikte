"""Global shortcuts: the desktop's own registry, plus a listener of our own.

Two things have to happen for a key combination to reach Dikte. Somewhere has
to be told about it, and something has to be listening. Two desktops keep a
registry we can write into and read back, and something outside Dikte acts on
it: KDE has a file, GNOME has gsettings. There the /dev/input listener only
covers the wait until the registry is live.

Everywhere else there is nothing to write into, so Dikte holds the combination
itself for as long as it runs: macOS asks Carbon for it, and every other Linux
session (i3, XFCE, Cinnamon, sway, whatever the session calls itself) leans on
the /dev/input listener. That is not a fallback there, it is the mechanism, so
nothing about installing or removing a registry entry should be offered.
"""

import ast
import collections
import ctypes
import ctypes.util
import glob
import os
import pathlib
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import QObject, pyqtSignal

from . import mac_window
from .i18n import t

DESKTOP_ID = "dikte-toggle.desktop"
CANCEL_DESKTOP_ID = "dikte-cancel.desktop"
PAUSE_DESKTOP_ID = "dikte-pause.desktop"
MEETING_DESKTOP_ID = "dikte-meeting.desktop"
ASK_DESKTOP_ID = "dikte-ask.desktop"
ASSIST_DESKTOP_ID = "dikte-assist.desktop"
APPLICATIONS_DIR = pathlib.Path.home() / ".local/share/applications"
DESKTOP_FILE = APPLICATIONS_DIR / DESKTOP_ID
SHORTCUTS_FILE = pathlib.Path.home() / ".config/kglobalshortcutsrc"
GNOME_MEDIA_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_BINDING_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"

Shortcut = collections.namedtuple("Shortcut", "verb desktop_id name setting fallback")

# Every global shortcut in one place, because there are six of them and the
# command line, the settings window and the installer each used to carry their
# own copy of the list. `fallback` is what to register when the setting is
# empty: only the toggle has one, since it is the key the application is
# unusable without.
SHORTCUTS = {
    "toggle": Shortcut("toggle", DESKTOP_ID, "Dikte: start/stop recording",
                       "shortcut", "Ctrl+Space"),
    "pause": Shortcut("pause", PAUSE_DESKTOP_ID,
                      "Dikte: pause/resume the recording", "pause_shortcut", ""),
    "cancel": Shortcut("cancel", CANCEL_DESKTOP_ID, "Dikte: discard the recording",
                       "cancel_shortcut", ""),
    "ask": Shortcut("ask", ASK_DESKTOP_ID, "Dikte: ask the agent",
                    "assistant_shortcut", ""),
    "meeting": Shortcut("meeting", MEETING_DESKTOP_ID,
                        "Dikte: start/end a meeting recording",
                        "meeting_shortcut", ""),
    "assist": Shortcut("assist", ASSIST_DESKTOP_ID,
                       "Dikte: ask about the selected text",
                       "selection_assist_shortcut", ""),
}

DICTATION_LIMIT = 10
_DICTATION_EXTRAS = {
    f"toggle_{slot}": SHORTCUTS["toggle"]._replace(
        desktop_id=f"dikte-toggle-{slot}.desktop",
        setting="shortcut_extras", fallback="")
    for slot in range(2, DICTATION_LIMIT + 1)
}
DICTATION_SLOTS = ("toggle", *_DICTATION_EXTRAS)
SHORTCUT_MODES = ("toggle", "hold", "hybrid")

# The fallbacks above are Linux's. macOS holds Ctrl+Space for the input-source
# switch, so asking for it there gets a combination that either loses to the
# system or fires while the keyboard layout changes underneath the dictation.
MACOS_FALLBACKS = {"toggle": "Ctrl+Option+Space"}

# --- evdev key codes (linux/input-event-codes.h) --------------------------

EV_SYN = 0x00
EV_KEY = 0x01
SYN_REPORT = 0
SYN_DROPPED = 3
KEYS = {
    "space": 57, "tab": 15, "enter": 28, "return": 28, "esc": 1, "escape": 1,
    "backspace": 14, "insert": 110, "delete": 111, "home": 102, "end": 107,
    "pgup": 104, "pgdown": 109, "up": 103, "down": 108, "left": 105, "right": 106,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24,
    "p": 25, "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37,
    "l": 38, "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65, "f8": 66,
    "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}
MODS = {
    "ctrl": (29, 97), "control": (29, 97),
    "shift": (42, 54),
    "alt": (56, 100),
    "meta": (125, 126), "super": (125, 126),
}
ALL_MOD_CODES = {code for pair in MODS.values() for code in pair}


def parse_shortcut(text):
    """'Ctrl+Space' -> ({'ctrl'}, 57), or (None, None) when unparsable."""
    parts = [p.strip().lower() for p in str(text).split("+") if p.strip()]
    if not parts:
        return None, None
    mods, key = set(), None
    for part in parts:
        if part in MODS:
            mods.add("ctrl" if part == "control" else "super" if part == "meta" else part)
        else:
            key = KEYS.get(part)
            if key is None:
                return None, None
    if key is None:
        return None, None
    return mods, key


# What the running listener holds. Where there is no registry this is the whole
# of "installed", and it lasts as long as the process does: there is no file,
# and no other program to read one. Written by the listener that is in use,
# read by the status line, so what Settings shows is what is actually being
# listened for.
_REGISTERED = {}


def _record_shortcut(which: str, combo: str) -> None:
    spec = shortcut_spec(which)
    if spec:
        _REGISTERED[spec.desktop_id] = combo


# --- built-in listener ----------------------------------------------------

class _Hotkey(QObject):
    triggered = pyqtSignal(str)
    released = pyqtSignal(str, float)
    interrupted = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = {}

    def start(self, bindings, held=()):
        self.stop()
        self._held = frozenset(held)
        return self._start(bindings)

    def _press(self, name, chord=None, timestamp=None):
        if name in self._active:
            return
        if name in self._held:
            pressed = time.monotonic() if timestamp is None else timestamp
            self._active[name] = chord, pressed
        self.triggered.emit(name)

    def _finish(self, name, interrupted=False, timestamp=None):
        if name in self._active:
            _, pressed = self._active.pop(name)
            if interrupted:
                self.interrupted.emit(name)
            else:
                released = time.monotonic() if timestamp is None else timestamp
                self.released.emit(name, released - pressed)

    def _interrupt_all(self):
        for name in tuple(self._active):
            self._finish(name, interrupted=True)


def input_access_error():
    return t(
        "Cannot read /dev/input. Your user needs to be in the 'input' group:\n"
        "  sudo usermod -aG input $USER   (then log out and back in)"
    )


def can_read_input():
    return any(os.access(path, os.R_OK) for path in glob.glob("/dev/input/event*"))


class EvdevHotkey(_Hotkey):
    """Catches global shortcuts by reading /dev/input directly.

    It does not swallow the key; the focused application sees the combination
    too. On KDE that is the price of not waiting for the next login, and the
    registry takes over once it is live. On a desktop with no registry at all
    it is the only way the keys arrive, and the price is permanent.
    """

    EVENT_FMT = "llHHi"
    EVENT_SIZE = struct.calcsize(EVENT_FMT)
    RESCAN_SECONDS = 1.0   # how long a keyboard plugged in later goes unheard

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._stop = threading.Event()
        self._bindings = {}   # key code -> [(mods, name)]

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def _start(self, bindings):
        """`bindings` is {name: 'Ctrl+Space'}; an empty combination is skipped."""
        parsed = {}
        for name, shortcut in bindings.items():
            if not shortcut:
                continue
            mods, key = parse_shortcut(shortcut)
            if key is None:
                self.failed.emit(
                    t("Could not parse the shortcut: {shortcut}", shortcut=shortcut)
                )
                continue
            parsed.setdefault(key, []).append((mods, name))
        if not parsed:
            return False
        devices = self._open_devices()
        if not devices:
            self.failed.emit(input_access_error())
            return False
        self._bindings = parsed
        for matches in parsed.values():
            for _, name in matches:
                _record_shortcut(name, bindings[name])
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(devices,), daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
        self._thread = None
        _REGISTERED.clear()

    def _open_devices(self, known=()):
        """{path: fd} for every readable device whose path is not in `known`."""
        devices = {}
        for path in sorted(glob.glob("/dev/input/event*")):
            if path in known:
                continue
            try:
                devices[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
        return devices

    def _loop(self, devices):
        held = {}   # path -> the modifiers down on that device
        dropped = set()
        next_scan = time.monotonic() + self.RESCAN_SECONDS
        try:
            while not self._stop.is_set():
                # Short enough that stop() does not stall its caller waiting for
                # the read to come back around.
                ready, _, _ = select.select(list(devices.values()), [], [], 0.15)
                for path, fd in list(devices.items()):
                    if fd not in ready:
                        continue
                    try:
                        data = os.read(fd, self.EVENT_SIZE * 64)
                    except BlockingIOError:
                        continue
                    except OSError:
                        data = b""
                    if not data:
                        # Unplugged. select() calls such a device readable for
                        # ever, so keeping it would spin this loop flat out.
                        # The modifiers go with it: no release is coming.
                        del devices[path]
                        dropped.discard(path)
                        removed = held.pop(path, None)
                        self._release_chords(held, removed)
                        self._close(fd)
                        continue
                    self._read_events(data, held, path, dropped)
                # A device that comes back is a new node, often under the same
                # name, and has to be opened again. udev grants access to it a
                # moment after it appears, so one that will not open is simply
                # tried again on the next round.
                if time.monotonic() >= next_scan:
                    devices.update(self._open_devices(devices))
                    next_scan = time.monotonic() + self.RESCAN_SECONDS
        finally:
            self._interrupt_all()
            for fd in devices.values():
                self._close(fd)

    def _release_chords(self, held, own, code=None, timestamp=None):
        if not self._active:
            return
        down = set().union(*held.values())
        for name, ((device, key, mods), _) in tuple(self._active.items()):
            if (device is own and code in (None, key)) or any(
                    down.isdisjoint(MODS[mod]) for mod in mods):
                self._finish(name, interrupted=code is None, timestamp=timestamp)

    def _read_events(self, data, held, path, dropped):
        """`own` is the set in `held` belonging to the device `data` is from."""
        own = held.setdefault(path, set())
        for offset in range(0, len(data) - self.EVENT_SIZE + 1, self.EVENT_SIZE):
            seconds, micros, etype, code, value = struct.unpack(
                self.EVENT_FMT, data[offset:offset + self.EVENT_SIZE]
            )
            if etype == EV_SYN:
                if code == SYN_DROPPED:
                    dropped.add(path)
                    own.clear()
                    self._release_chords(held, own)
                elif code == SYN_REPORT:
                    dropped.discard(path)
                continue
            if etype != EV_KEY or path in dropped:
                continue
            timestamp = seconds + micros / 1_000_000
            if code in ALL_MOD_CODES:
                own.add(code) if value else own.discard(code)
            if value == 0:
                self._release_chords(held, own, code, timestamp)
            elif value == 1 and code in self._bindings:
                down = set().union(*held.values())
                for mods, name in self._bindings[code]:
                    if self._mods_match(down, mods):
                        self._press(name, (own, code, mods), timestamp)

    @staticmethod
    def _close(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    @staticmethod
    def _mods_match(held, wanted):
        for name, codes in MODS.items():
            if name in ("control", "meta"):
                continue
            pressed = any(code in held for code in codes)
            if pressed != (name in wanted):
                return False
        return True


# --- macOS: Carbon's hotkey service ---------------------------------------

# Apple virtual key codes: where a key sits, not what is printed on it.
MAC_FN = 0x3F
MAC_KEYS = {
    "space": 49, "tab": 48, "enter": 36, "return": 36, "esc": 53, "escape": 53,
    "backspace": 51, "delete": 117, "home": 115, "end": 119,
    "pgup": 116, "pgdown": 121, "up": 126, "down": 125, "left": 123, "right": 124,
    "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26,
    "8": 28, "9": 25, "0": 29,
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3, "g": 5, "h": 4,
    "i": 34, "j": 38, "k": 40, "l": 37, "m": 46, "n": 45, "o": 31,
    "p": 35, "q": 12, "r": 15, "s": 1, "t": 17, "u": 32, "v": 9,
    "w": 13, "x": 7, "y": 16, "z": 6,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
# Carbon's own modifier bits, which are not the ones CoreGraphics uses in
# paste.py: the same four modifiers, numbered differently by two APIs.
MAC_MODS = {
    "cmd": 1 << 8, "command": 1 << 8, "meta": 1 << 8, "super": 1 << 8,
    "shift": 1 << 9,
    "alt": 1 << 11, "option": 1 << 11,
    "ctrl": 1 << 12, "control": 1 << 12,
}
HOTKEY_SIGNATURE = "Dikt"          # what our registrations are labelled with
KEYBOARD_EVENT_CLASS = "keyb"
HOTKEY_PRESSED = 5                 # kEventHotKeyPressed
HOTKEY_RELEASED = 6
PARAMETER_ANY = "----"             # kEventParamDirectObject / typeWildCard
HOTKEY_ID_PARAMETER = "hkid"
MAC_KEY_DOWN = 10
MAC_KEY_UP = 11
MAC_FLAGS_CHANGED = 12
MAC_SYSTEM_DEFINED = 14
MAC_FN_FLAG = 1 << 23
MAC_MODIFIER_FLAGS = 0x1E0000
MAC_KEYCODE_FIELD = 9
MAC_REPEAT_FIELD = 8
MAC_TAP_DISABLED = (0xFFFFFFFE, 0xFFFFFFFF)
MAC_SESSION_TAP = 1
MAC_LISTEN_ONLY = 1


def is_fn_shortcut(text):
    return str(text).strip().lower() == "fn"


def parse_macos_shortcut(text):
    """'Cmd+Space' -> (256, 49), or (None, None) when unusable."""
    if is_fn_shortcut(text):
        return 0, MAC_FN
    parts = [part.strip().lower() for part in str(text).split("+") if part.strip()]
    modifiers, key = 0, None
    for part in parts:
        if part in MAC_MODS:
            modifiers |= MAC_MODS[part]
        elif key is None and part in MAC_KEYS:
            key = MAC_KEYS[part]
        else:
            return None, None
    if key is None:
        return None, None
    return modifiers, key


def _fourcc(text):
    """A Carbon four-character code, which is those four bytes as a number."""
    return int.from_bytes(text.encode("ascii"), "big")


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


def _fn_services():
    pointer = ctypes.c_void_p
    number = ctypes.c_uint32
    events = ctypes.CDLL(
        "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    loop = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    events.CGPreflightListenEventAccess.argtypes = []
    events.CGPreflightListenEventAccess.restype = ctypes.c_bool
    events.CGEventTapCreate.argtypes = [
        number, number, number, ctypes.c_uint64, pointer, pointer]
    events.CGEventTapCreate.restype = pointer
    events.CGEventTapEnable.argtypes = [pointer, ctypes.c_bool]
    events.CGEventTapEnable.restype = None
    events.CGEventGetIntegerValueField.argtypes = [pointer, number]
    events.CGEventGetIntegerValueField.restype = ctypes.c_int64
    events.CGEventGetFlags.argtypes = [pointer]
    events.CGEventGetFlags.restype = ctypes.c_uint64
    events.CGEventGetTimestamp.argtypes = [pointer]
    events.CGEventGetTimestamp.restype = ctypes.c_uint64
    loop.CFMachPortCreateRunLoopSource.argtypes = [
        pointer, pointer, ctypes.c_long]
    loop.CFMachPortCreateRunLoopSource.restype = pointer
    loop.CFRunLoopGetMain.restype = pointer
    loop.CFRunLoopAddSource.argtypes = [pointer, pointer, pointer]
    loop.CFRunLoopAddSource.restype = None
    loop.CFMachPortInvalidate.argtypes = [pointer]
    loop.CFMachPortInvalidate.restype = None
    loop.CFRelease.argtypes = [pointer]
    loop.CFRelease.restype = None
    return events, loop, pointer.in_dll(loop, "kCFRunLoopCommonModes")


class _FnShortcut:
    def __init__(self, listener, name):
        self._events, self._loop, modes = _fn_services()
        if not self._events.CGPreflightListenEventAccess():
            raise OSError(t(
                "To use Fn, allow Dikte in System Settings → Privacy & "
                "Security → Input Monitoring.\n"
                "If Dikte is already on, remove it from the list and add it again."))
        self._listener = listener
        self._name = name
        self._fn_down = False
        self._pressed = False
        self._keys_down = 0
        self._media_down = set()
        pointer = ctypes.c_void_p
        self._callback = ctypes.CFUNCTYPE(
            pointer, pointer, ctypes.c_uint32, pointer, pointer)(self._event)
        mask = sum(1 << kind for kind in (
            MAC_FLAGS_CHANGED, MAC_KEY_DOWN, MAC_KEY_UP, MAC_SYSTEM_DEFINED))
        self._tap = self._events.CGEventTapCreate(
            MAC_SESSION_TAP, 0, MAC_LISTEN_ONLY, mask, self._callback, None)
        if not self._tap:
            raise OSError(t("Could not listen for Fn."))
        source = self._loop.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        if not source:
            self.stop()
            raise OSError(t("Could not listen for Fn."))
        self._loop.CFRunLoopAddSource(
            self._loop.CFRunLoopGetMain(), source, modes)
        self._loop.CFRelease(source)

    def stop(self):
        self._loop.CFMachPortInvalidate(self._tap)
        self._loop.CFRelease(self._tap)
        self._tap = None

    def _interrupt(self):
        if self._pressed:
            self._pressed = False
            self._listener._finish(self._name, interrupted=True)

    def _event(self, _proxy, kind, event, _context):
        if kind in MAC_TAP_DISABLED:
            self._interrupt()
            self._fn_down = False
            self._keys_down = 0
            self._media_down.clear()
            self._events.CGEventTapEnable(self._tap, True)
            return event
        if kind == MAC_SYSTEM_DEFINED:
            media = mac_window.media_key(event)
            if media:
                code, down = media
                if down:
                    self._media_down.add(code)
                else:
                    self._media_down.discard(code)
                self._interrupt()
            return event
        field = self._events.CGEventGetIntegerValueField
        if kind in (MAC_KEY_DOWN, MAC_KEY_UP):
            if kind == MAC_KEY_UP:
                self._keys_down = max(0, self._keys_down - 1)
            elif not field(event, MAC_REPEAT_FIELD):
                self._keys_down += 1
            self._interrupt()
            return event
        if field(event, MAC_KEYCODE_FIELD) != MAC_FN:
            self._interrupt()
            return event
        flags = self._events.CGEventGetFlags(event)
        alone = not (self._keys_down or self._media_down
                     or flags & MAC_MODIFIER_FLAGS)
        down = bool(flags & MAC_FN_FLAG)
        if self._fn_down == down:
            return event
        self._fn_down = down
        watched = self._name in self._listener._held
        if watched:
            timestamp = self._events.CGEventGetTimestamp(event) / 1_000_000_000
        if not alone:
            self._interrupt()
        elif down:
            self._pressed = True
            if watched:
                self._listener._press(self._name, timestamp=timestamp)
        elif self._pressed:
            self._pressed = False
            if watched:
                self._listener._finish(self._name, timestamp=timestamp)
            else:
                self._listener._press(self._name)
        return event


class CarbonHotkey(_Hotkey):
    """Catches global shortcuts through macOS's own hotkey service.

    RegisterEventHotKey asks for one combination rather than reading the
    keyboard, so it needs no permission at all. Accessibility is a separate
    matter, and only for the Cmd+V that puts the text back (see paste.py).

    Unlike the evdev listener this one does swallow the key: while Dikte holds
    a combination, nothing else on the Mac receives it.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._carbon = None
        self._callback = None
        self._handler = ctypes.c_void_p()
        self._registrations = []
        self._names = {}
        self._fn = None

    @property
    def running(self):
        return bool(self._registrations) or self._fn is not None

    def _start(self, bindings):
        """`bindings` is {name: 'Cmd+Space'}; an empty combination is skipped."""
        try:
            self._carbon = _carbon()
        except OSError as exc:
            self.failed.emit(t("Could not reach the macOS shortcut service: "
                               "{error}", error=exc))
            return False
        if not self._install_handler():
            return False

        for identifier, (name, shortcut) in enumerate(bindings.items(), 1):
            if not shortcut:
                continue
            modifiers, key = parse_macos_shortcut(shortcut)
            if key == MAC_FN:
                if self._fn:
                    self.failed.emit(t("Fn is already assigned in Dikte."))
                    continue
                try:
                    self._fn = _FnShortcut(self, name)
                except (OSError, AttributeError, ValueError) as exc:
                    self.failed.emit(str(exc))
                    continue
            elif key is None:
                self.failed.emit(
                    t("Could not parse the shortcut: {shortcut}", shortcut=shortcut)
                )
                continue
            else:
                reference = ctypes.c_void_p()
                code = self._carbon.RegisterEventHotKey(
                    key, modifiers,
                    _EventHotKeyID(_fourcc(HOTKEY_SIGNATURE), identifier),
                    self._carbon.GetApplicationEventTarget(), 0,
                    ctypes.byref(reference),
                )
                if code != 0:
                    self.failed.emit(t(
                        "macOS would not give Dikte {shortcut}; another application "
                        "already holds it.", shortcut=shortcut))
                    continue
                self._registrations.append(reference)
                self._names[identifier] = name
            _record_shortcut(name, shortcut)
        return self.running

    def stop(self):
        self._interrupt_all()
        if self._fn:
            self._fn.stop()
            self._fn = None
        if self._carbon:
            for reference in self._registrations:
                self._carbon.UnregisterEventHotKey(reference)
            if self._handler:
                self._carbon.RemoveEventHandler(self._handler)
        self._registrations = []
        self._names = {}
        self._handler = ctypes.c_void_p()
        self._callback = None
        _REGISTERED.clear()

    def _install_handler(self):
        carbon = self._carbon
        callback_type = ctypes.CFUNCTYPE(
            ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )

        def handle_event(_next_handler, event, _user_data):
            wanted = _EventHotKeyID()
            size = ctypes.c_uint32()
            code = carbon.GetEventParameter(
                event, _fourcc(PARAMETER_ANY), _fourcc(HOTKEY_ID_PARAMETER), None,
                ctypes.sizeof(wanted), ctypes.byref(size), ctypes.byref(wanted),
            )
            released = carbon.GetEventKind(event) == HOTKEY_RELEASED
            name = self._names.get(wanted.id) if code == 0 else None
            if name and released:
                self._finish(name, timestamp=carbon.GetEventTime(event))
            elif name:
                self._press(name, timestamp=carbon.GetEventTime(event))
            elif released and code != 0:
                for action in self._names.values():
                    self._finish(action, interrupted=True)
            return 0

        # Kept on self: Carbon holds the address of this function, and nothing
        # on the Python side would otherwise stop it being collected.
        self._callback = callback_type(handle_event)
        event_types = (_EventTypeSpec * 2)(
            _EventTypeSpec(_fourcc(KEYBOARD_EVENT_CLASS), HOTKEY_PRESSED),
            _EventTypeSpec(_fourcc(KEYBOARD_EVENT_CLASS), HOTKEY_RELEASED))
        code = carbon.InstallEventHandler(
            carbon.GetApplicationEventTarget(), self._callback, len(event_types),
            event_types, None, ctypes.byref(self._handler),
        )
        if code != 0:
            self.failed.emit(t("Could not reach the macOS shortcut service: "
                               "{error}", error=code))
            self._callback = None
            return False
        return True


def _carbon():
    """Carbon, with its calls typed the way they are used above."""
    path = (ctypes.util.find_library("Carbon")
            or "/System/Library/Frameworks/Carbon.framework/Carbon")
    carbon = ctypes.CDLL(path)
    carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    carbon.GetEventKind.restype = ctypes.c_uint32
    carbon.GetEventKind.argtypes = [ctypes.c_void_p]
    carbon.GetEventTime.restype = ctypes.c_double
    carbon.GetEventTime.argtypes = [ctypes.c_void_p]
    carbon.InstallEventHandler.restype = ctypes.c_int32
    carbon.InstallEventHandler.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    carbon.RegisterEventHotKey.restype = ctypes.c_int32
    carbon.RegisterEventHotKey.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p),
    ]
    carbon.UnregisterEventHotKey.restype = ctypes.c_int32
    carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
    carbon.RemoveEventHandler.restype = ctypes.c_int32
    carbon.RemoveEventHandler.argtypes = [ctypes.c_void_p]
    carbon.GetEventParameter.restype = ctypes.c_int32
    carbon.GetEventParameter.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
    ]
    return carbon


# --- Windows: RegisterHotKey ------------------------------------------------

# Windows virtual-key codes: where a key sits, not what a layout prints on it.
WIN_KEYS = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "insert": 0x2D,
    "delete": 0x2E, "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    **{str(digit): 0x30 + digit for digit in range(10)},
    **{chr(ord("a") + i): 0x41 + i for i in range(26)},
    **{f"f{n}": 0x6F + n for n in range(1, 13)},
}
WIN_MODS = {
    "alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004,
    "meta": 0x0008, "super": 0x0008, "win": 0x0008,
}
WIN_MOD_NOREPEAT = 0x4000   # holding the combination fires it once
WIN_MOD_KEYS = {"shift": (0x10,), "ctrl": (0x11,), "alt": (0x12,),
                "win": (0x5B, 0x5C)}
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


def _win_input():
    """user32 and kernel32, which is all the listener talks to.

    Loaded on the first start rather than at import: this module is read on
    every system, and these two libraries exist on one of them.
    """
    return ctypes.windll.user32, ctypes.windll.kernel32


def parse_windows_shortcut(text):
    """'Ctrl+Space' -> (2, 32), or (None, None) when unusable."""
    parts = [part.strip().lower() for part in str(text).split("+") if part.strip()]
    modifiers, key = 0, None
    for part in parts:
        if part in WIN_MODS:
            modifiers |= WIN_MODS[part]
        elif key is None and part in WIN_KEYS:
            key = WIN_KEYS[part]
        else:
            return None, None
    if key is None:
        return None, None
    return modifiers, key


class WinHotkey(_Hotkey):
    """Catches global shortcuts through Windows' own hotkey service.

    RegisterHotKey asks for one combination rather than reading the keyboard,
    so it needs no permission at all. Like Carbon's and unlike the evdev
    listener it swallows the key: while Dikte holds a combination, nothing
    else on the machine receives it.

    RegisterHotKey only fires on the thread that called it, so registration
    and the message loop live together on one worker thread; start() hands the
    bindings over and waits for it to report what Windows actually gave us.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._user32 = None
        self._kernel32 = None
        self._thread = None
        self._thread_id = None
        self._count = 0

    @property
    def running(self):
        return self._count > 0 and self._thread is not None and self._thread.is_alive()

    def _start(self, bindings):
        """`bindings` is {name: 'Ctrl+Space'}; an empty combination is skipped."""
        try:
            self._user32, self._kernel32 = _win_input()
        except (AttributeError, OSError) as exc:
            self.failed.emit(t("Could not reach the Windows shortcut service: "
                               "{error}", error=exc))
            return False
        wanted = []
        for identifier, (name, shortcut) in enumerate(bindings.items(), 1):
            if not shortcut:
                continue
            modifiers, key = parse_windows_shortcut(shortcut)
            if key is None:
                self.failed.emit(
                    t("Could not parse the shortcut: {shortcut}", shortcut=shortcut)
                )
                continue
            wanted.append((identifier, name, shortcut, modifiers, key))
        if not wanted:
            return False

        ready = threading.Event()
        outcome = {"count": 0, "thread_id": None}
        self._thread = threading.Thread(
            target=self._loop, args=(wanted, ready, outcome), daemon=True
        )
        self._thread.start()
        ready.wait(timeout=5)
        self._thread_id = outcome["thread_id"]
        self._count = outcome["count"]
        if not self._count:
            self._thread = None
        return self._count > 0

    def stop(self):
        if self._thread and self._thread_id and self._user32:
            self._user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = None
        self._count = 0
        _REGISTERED.clear()

    def _loop(self, wanted, ready, outcome):
        import ctypes.wintypes
        user32, kernel32 = self._user32, self._kernel32
        outcome["thread_id"] = kernel32.GetCurrentThreadId()

        # The message queue a PostThreadMessage needs only exists once the
        # thread has asked for messages; peek once before reporting ready.
        message = ctypes.wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, WM_QUIT, WM_QUIT, 0)

        chords = {}
        for identifier, name, shortcut, modifiers, key in wanted:
            if user32.RegisterHotKey(None, identifier,
                                     modifiers | WIN_MOD_NOREPEAT, key):
                groups = [(key,)] + [keys for mod, keys in WIN_MOD_KEYS.items()
                                     if modifiers & WIN_MODS[mod]]
                chords[identifier] = (name, groups)
                _record_shortcut(name, shortcut)
            else:
                # This is the conflict warning on Windows: there is no list to
                # read beforehand, the answer comes from asking for the key.
                self.failed.emit(t(
                    "Windows would not give Dikte {shortcut}; another "
                    "application already holds it.", shortcut=shortcut))
        outcome["count"] = len(chords)
        ready.set()
        if not chords:
            return

        try:
            while True:
                if self._active and not user32.PeekMessageW(
                        ctypes.byref(message), None, 0, 0, 0):
                    time.sleep(0.02)
                elif user32.GetMessageW(ctypes.byref(message), None, 0, 0) <= 0:
                    break
                elif message.message == WM_HOTKEY and message.wParam in chords:
                    self._press(*chords[message.wParam])
                for name, (groups, _) in tuple(self._active.items()):
                    if not all(any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in keys)
                               for keys in groups):
                        self._finish(name)
        finally:
            self._interrupt_all()
            for identifier in chords:
                user32.UnregisterHotKey(None, identifier)


# --- the desktop's own shortcut -------------------------------------------

# The five ways a combination can reach Dikte. Everything below asks backend()
# rather than looking at the session itself, so the name shown, the status read
# back, what Install writes and what the installer promises cannot disagree
# about which one this session got.
KDE = "kde"
GNOME = "gnome"
MACOS = "macos"
WINDOWS = "windows"
LISTENER = "listener"


def _macos():
    return sys.platform == "darwin"


def _windows():
    return sys.platform == "win32"


def backend():
    """Which shortcut mechanism this session has.

    A desktop only counts when the program that writes its registry is
    installed too: a GNOME session without gsettings, or a Plasma one without
    kwriteconfig6, has nothing we can register into. Anything unrecognised is
    the listener's, which is every other Linux desktop and needs nothing from
    the session at all.
    """
    if _macos():
        return MACOS
    if _windows():
        return WINDOWS
    names = os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
    names = [name.strip() for name in names if name.strip()]
    if any("gnome" in name for name in names) and shutil.which("gsettings"):
        return GNOME
    if (any("kde" in name or "plasma" in name for name in names)
            and shutil.which("kwriteconfig6")):
        return KDE
    return LISTENER


def _gnome_path(desktop_id):
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", desktop_id.removesuffix(".desktop"))
    return f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/{name}/"


def gnome_accelerator(shortcut):
    """Translate Qt-style Ctrl+Alt+A into GNOME's <Primary><Alt>a syntax."""
    parts = [part.strip() for part in str(shortcut).split("+") if part.strip()]
    modifiers = []
    key = ""
    names = {
        "ctrl": "<Primary>", "control": "<Primary>",
        "alt": "<Alt>", "shift": "<Shift>",
        "super": "<Super>", "meta": "<Super>",
    }
    for part in parts:
        modifier = names.get(part.lower())
        if modifier:
            if modifier not in modifiers:
                modifiers.append(modifier)
        else:
            key = part.lower() if len(part) == 1 else part
    return "".join(modifiers) + key if key else ""


def display_accelerator(accelerator):
    """Translate a GNOME accelerator back to the form shown in Dikte."""
    text = str(accelerator)
    parts = []
    for token, label in (("<Primary>", "Ctrl"), ("<Control>", "Ctrl"),
                         ("<Alt>", "Alt"), ("<Shift>", "Shift"),
                         ("<Super>", "Super")):
        if token.lower() in text.lower():
            parts.append(label)
            text = re.sub(re.escape(token), "", text, flags=re.IGNORECASE)
    key = text.strip()
    if len(key) == 1:
        key = key.upper()
    if key:
        parts.append(key)
    return "+".join(parts)


def _gsettings(*args, check=True):
    return subprocess.run(
        ["gsettings", *args], capture_output=True, text=True, timeout=10, check=check,
    )


def _gsettings_array(value):
    """Parse a gsettings string-array, including the empty `@as []` form."""
    text = str(value).strip()
    if text.startswith("@as "):
        text = text[4:].strip()
    parsed = ast.literal_eval(text) if text else []
    if not isinstance(parsed, (list, tuple)):
        raise ValueError(f"not a string array: {value}")
    return list(parsed)


def install_gnome_shortcut(shortcut, exec_command,
                           name="Dikte: start/stop recording",
                           desktop_id=DESKTOP_ID):
    path = _gnome_path(desktop_id)
    try:
        current = _gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"
        ).stdout.strip()
        paths = _gsettings_array(current)
        if path not in paths:
            paths.append(path)
            _gsettings("set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(paths))
        schema = f"{GNOME_BINDING_SCHEMA}:{path}"
        _gsettings("set", schema, "name", repr(name))
        _gsettings("set", schema, "command", repr(exec_command))
        accelerator = gnome_accelerator(shortcut)
        if not accelerator:
            raise ValueError(t("Could not parse the shortcut: {shortcut}",
                               shortcut=shortcut))
        _gsettings("set", schema, "binding", repr(accelerator))
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError) as exc:
        return False, t("Could not register the GNOME shortcut: {error}", error=exc)
    return True, t("Shortcut saved: {shortcut}", shortcut=shortcut)


def remove_gnome_shortcut(desktop_id=DESKTOP_ID):
    path = _gnome_path(desktop_id)
    try:
        current = _gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"
        ).stdout.strip()
        paths = _gsettings_array(current)
        if path in paths:
            paths.remove(path)
            _gsettings("set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(paths))
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError):
        pass


def gnome_shortcut_status(desktop_id=DESKTOP_ID):
    path = _gnome_path(desktop_id)
    try:
        current = _gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"
        ).stdout.strip()
        paths = _gsettings_array(current)
        if path not in paths:
            return None
        value = _gsettings(
            "get", f"{GNOME_BINDING_SCHEMA}:{path}", "binding"
        ).stdout.strip()
        accelerator = ast.literal_eval(value)
        return display_accelerator(accelerator) if accelerator else None
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError):
        return None


def listener(parent=None):
    """The thing that hears the key, for whichever system this is."""
    if _macos():
        return CarbonHotkey(parent)
    if _windows():
        return WinHotkey(parent)
    return EvdevHotkey(parent)


def shortcut_spec(which: str) -> Shortcut | None:
    return SHORTCUTS.get(which) or _DICTATION_EXTRAS.get(which)


def listener_shortcut(name: str) -> str | None:
    spec = shortcut_spec(name)
    return _REGISTERED.get(spec.desktop_id) if spec else None


def shortcut_mode(conf, name: str) -> str:
    modes = conf.get("shortcut_modes", {})
    if name in DICTATION_SLOTS and isinstance(modes, dict):
        mode = modes.get(name)
        if mode in SHORTCUT_MODES:
            return mode
    return "toggle"


def dictation_shortcuts(conf) -> dict[str, str]:
    shortcuts = {"toggle": conf.get("shortcut", "")}
    for slot, combo in zip(_DICTATION_EXTRAS, conf.get("shortcut_extras", [])):
        if combo:
            shortcuts[slot] = combo
    return shortcuts


def save_shortcuts(conf, before):
    switched = []
    previous = dictation_shortcuts(before)
    for slot, combo in dictation_shortcuts(conf).items():
        if shortcut_mode(conf, slot) == "toggle":
            continue
        was_toggle = shortcut_mode(before, slot) == "toggle"
        if (was_toggle or combo != previous.get(slot)) and not valid_shortcut(combo):
            raise ValueError(t("Could not parse the shortcut: {shortcut}", shortcut=combo))
        if was_toggle and installs_shortcuts():
            switched.append(slot)
    if switched and not can_read_input():
        raise ValueError(input_access_error())
    conf.save()
    for slot in switched:
        remove_shortcut(shortcut_spec(slot).desktop_id)
    return switched


def configured_shortcuts(conf) -> dict[str, str]:
    shortcuts = {name: conf.get(spec.setting, "")
                 for name, spec in SHORTCUTS.items()}
    shortcuts.update(dictation_shortcuts(conf))
    return shortcuts


def default_combo(which):
    """What to register for `which` when the setting has been cleared.

    The one place the platforms disagree about a default, so that the command
    line and the settings window cannot drift apart on it.
    """
    if _macos():
        return MACOS_FALLBACKS.get(which, "")
    spec = SHORTCUTS.get(which)
    return spec.fallback if spec else ""


def valid_shortcut(text):
    """Whether this machine can bind the combination as it was typed."""
    return shortcut_identity(text) is not None


def shortcut_identity(combo: str) -> tuple | None:
    if _macos():
        modifiers, code = parse_macos_shortcut(combo)
    elif _windows():
        modifiers, code = parse_windows_shortcut(combo)
    else:
        modifiers, code = parse_shortcut(combo)
        modifiers = frozenset(modifiers or ())
    return (modifiers, code) if code is not None else None


def installs_shortcuts():
    """Whether this system keeps a shortcut registry to write into.

    KDE and GNOME do, and something outside Dikte reads it, so the combination
    survives Dikte being closed. macOS, Windows and the plain listener do not:
    there is nothing to install, nothing to remove, and Settings should not
    offer either.
    """
    return backend() in (KDE, GNOME)


def shortcut_needs_restart():
    """Whether an installed shortcut may have to wait for the next login.

    KDE is asked to take the key at once, but where it cannot be reached only
    kglobalshortcutsrc is left, and KWin reads that once, when it starts. GNOME
    picks a binding up as it is written, and the others never had one to write.
    """
    return backend() == KDE


def install_shortcut(shortcut, exec_command, name="Dikte: start/stop recording",
                     desktop_id=DESKTOP_ID):
    which = backend()
    if which == GNOME:
        return install_gnome_shortcut(shortcut, exec_command, name, desktop_id)
    if which == KDE:
        return install_kde_shortcut(shortcut, exec_command, name, desktop_id)
    _REGISTERED[desktop_id] = shortcut
    if which in (MACOS, WINDOWS):
        return True, t(
            "Shortcut saved: {shortcut}\nDikte holds this one itself while it "
            "is running, so it works as soon as the settings are saved.",
            shortcut=shortcut,
        )
    return True, t(
        "Shortcut saved: {shortcut}\n{desktop} has no shortcut registry to "
        "install into, so Dikte listens for this one itself while it is "
        "running. It works as soon as the settings are saved.",
        shortcut=shortcut, desktop=desktop_name(),
    )


def remove_shortcut(desktop_id=DESKTOP_ID):
    which = backend()
    if which == GNOME:
        remove_gnome_shortcut(desktop_id)
    elif which == KDE:
        remove_kde_shortcut(desktop_id)
    else:
        _REGISTERED.pop(desktop_id, None)


def shortcut_status(desktop_id=DESKTOP_ID):
    which = backend()
    if which == GNOME:
        return gnome_shortcut_status(desktop_id)
    if which == KDE:
        return kde_shortcut_status(desktop_id)
    return _REGISTERED.get(desktop_id)


def desktop_name():
    """What to call this session in the interface.

    The listener's desktops get the name the session gave itself, so an i3 user
    is told about i3 rather than about a KDE that is not running.
    """
    which = backend()
    if which == MACOS:
        return "macOS"
    if which == WINDOWS:
        return "Windows"
    if which == GNOME:
        return "GNOME"
    if which == KDE:
        return "KDE"
    name = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[0].strip()
    return name or "This desktop"


# --- KDE ------------------------------------------------------------------

KDE_GLOBALACCEL_SERVICE = "org.kde.kglobalaccel"
KDE_GLOBALACCEL_PATH = "/kglobalaccel"
KDE_GLOBALACCEL_INTERFACE = "org.kde.KGlobalAccel"
KDE_SET_PRESENT = 0x2
KDE_NO_AUTOLOADING = 0x4
KDE_DBUS_TIMEOUT_MS = 2000
# KDE looks for new desktop files at most once every 1.5 seconds.
KDE_APP_LIST_SECONDS = 1.6
# KConfig writes the tab between two keys of one action as a backslash and a t.
KDE_KEY_SEPARATOR = re.compile(r"\\t|\t")

# Where a key stands in the running session.
KDE_LIVE = "live"
KDE_FREE = "free"
KDE_SHARED = "shared"
KDE_REFUSED = "refused"
KDE_UNREACHABLE = "unreachable"


def kde_keycode(shortcut):
    """'Ctrl+Space' -> 67108896 (Qt combined keycode), or None when unusable."""
    text = str(shortcut or "").strip()
    if not text:
        return None
    normalized = re.sub(r"(?i)\bcontrol\b", "Ctrl", text)
    normalized = re.sub(r"(?i)\bsuper\b", "Meta", normalized)
    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QKeySequence
    except Exception:
        return None
    seq = QKeySequence(normalized)
    if seq.count() != 1:
        return None
    combo = seq[0]
    modifier_keys = {
        Qt.Key.Key_unknown, Qt.Key.Key_Control, Qt.Key.Key_Shift,
        Qt.Key.Key_Alt, Qt.Key.Key_Meta, Qt.Key.Key_AltGr,
        Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
    }
    if combo.key() in modifier_keys:
        return None
    return int(combo.toCombined())


def _kde_session_bus():
    """The session D-Bus connection, loaded lazily so non-Linux imports stay clean."""
    try:
        from PyQt6.QtDBus import QDBusConnection
        return QDBusConnection.sessionBus()
    except Exception:
        return None


def _kglobalaccel_call(method, typed_args):
    """Call a method on org.kde.KGlobalAccel with explicit D-Bus signatures.

    PyQt6 marshals Python lists as `av` and Python ints as `i`, which KGlobalAccel
    rejects where its signature expects `as`, `ai` or `u`. Wrapping those through
    QDBusArgument sends the exact wire types.
    """
    bus = _kde_session_bus()
    if bus is None or not bus.isConnected():
        return False, None
    try:
        from PyQt6.QtCore import QMetaType
        from PyQt6.QtDBus import QDBus, QDBusArgument, QDBusMessage

        packed = []
        for dbus_type, value in typed_args:
            if dbus_type == "as":
                arg = QDBusArgument()
                arg.beginArray(QMetaType.Type.QString.value)
                for item in value:
                    arg.add(str(item))
                arg.endArray()
                packed.append(arg)
            elif dbus_type == "ai":
                arg = QDBusArgument()
                arg.beginArray(QMetaType.Type.Int.value)
                for item in value:
                    arg.add(int(item), QMetaType.Type.Int.value)
                arg.endArray()
                packed.append(arg)
            elif dbus_type == "u":
                arg = QDBusArgument()
                arg.add(int(value), QMetaType.Type.UInt.value)
                packed.append(arg)
            else:
                packed.append(value)

        message = QDBusMessage.createMethodCall(
            KDE_GLOBALACCEL_SERVICE, KDE_GLOBALACCEL_PATH,
            KDE_GLOBALACCEL_INTERFACE, method,
        )
        message.setArguments(packed)
        reply = bus.call(message, QDBus.CallMode.Block, KDE_DBUS_TIMEOUT_MS)
        if reply.type() != QDBusMessage.MessageType.ReplyMessage:
            return False, None
        return True, reply.arguments()
    except Exception:
        return False, None


def _kde_key_state(keycode, desktop_id):
    """Where the key stands now, asked without changing anything.

    KDE_LIVE when a press already reaches our action, KDE_SHARED when our
    action has the key next to an older holder, KDE_REFUSED when only something
    else holds it, KDE_FREE when it can be claimed, and KDE_UNREACHABLE when the
    session gave no usable answer. Comes with the name KDE has for the holder,
    empty when it gave none.
    """
    if keycode is None:
        return KDE_UNREACHABLE, ""
    # From 6.7 on several actions can hold one key. This names the oldest of
    # them, even while its program is not running.
    ok, reply = _kglobalaccel_call("action", [("i", keycode)])
    if not ok:
        return KDE_UNREACHABLE, ""
    action = list(reply[0] or ()) if reply else []
    if action[:2] == [desktop_id, "_launch"]:
        return KDE_LIVE, ""
    ok, reply = _kglobalaccel_call("isGlobalShortcutAvailable", [
        ("i", keycode), ("s", desktop_id),
    ])
    if not ok or not reply:
        return KDE_UNREACHABLE, ""
    if reply[0]:
        return KDE_FREE, ""
    # The program's name and the action's, which are the same for a command.
    # Both are free text from that program, so only printable characters stay.
    names = (" ".join("".join(char if char.isprintable() else " " for char in name).split())
             for name in action[2:4])
    holder = " → ".join(dict.fromkeys(filter(None, names)))
    # A press goes to the oldest holder whose program is running, which can
    # still be us.
    ok, reply = _kglobalaccel_call("shortcut", [
        ("as", [desktop_id, "_launch", "Dikte", "Dikte"]),
    ])
    ours = reply[0] if ok and reply else None
    if isinstance(ours, (list, tuple)) and keycode in ours:
        return KDE_SHARED, holder
    return KDE_REFUSED, holder


def _claim_kde_key(keycode, name, desktop_id):
    """Give our action a free key, in place of any key it had.

    Returns KDE_LIVE only when KGlobalAccel confirms that our keycode was
    assigned, KDE_REFUSED when the key was taken in the meantime, and
    KDE_UNREACHABLE when only the next login can bring it.
    """
    action_id = [desktop_id, "_launch", "Dikte", name]
    for wait in (0, KDE_APP_LIST_SECONDS):
        time.sleep(wait)
        ok, _ = _kglobalaccel_call("doRegister", [("as", action_id)])
        if not ok:
            return KDE_UNREACHABLE
        ok, reply = _kglobalaccel_call("setShortcut", [
            ("as", action_id),
            ("ai", [keycode]),
            ("u", KDE_SET_PRESENT | KDE_NO_AUTOLOADING),
        ])
        if not ok or not reply or not isinstance(reply[0], (list, tuple)):
            return KDE_UNREACHABLE
        if keycode in reply[0]:
            return KDE_LIVE
        if reply[0]:
            # The key it had is gone by now, so no entry may claim otherwise.
            remove_kde_shortcut(desktop_id)
            return KDE_REFUSED
        # No keys at all means the action is unknown there: the desktop file
        # is newer than the list of applications it is looked up in.
    return KDE_UNREACHABLE


def _unregister_kde_live(desktop_id):
    """Drop the action from the running KGlobalAccel session, if reachable."""
    _kglobalaccel_call("unregister", [("s", desktop_id), ("s", "_launch")])


def _write_kde_entry(shortcut, desktop_id):
    """Put the key into kglobalshortcutsrc. Returns None, or what went wrong."""
    try:
        subprocess.run(
            ["kwriteconfig6", "--notify", "--file", "kglobalshortcutsrc",
             "--group", "services", "--group", desktop_id,
             "--key", "_launch", shortcut],
            capture_output=True, text=True, timeout=10, check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return t("Could not write kglobalshortcutsrc: {error}", error=exc)
    return None


def _kde_refusal(shortcut, holder):
    """The answer for a key that something else holds, in one line."""
    return False, t(
        "KDE would not give Dikte {shortcut}; it is already used by: {holder}. "
        "Free it in System Settings → Shortcuts or pick another combination, "
        "then install it again.",
        shortcut=shortcut, holder=holder or t("another shortcut"),
    )


def install_kde_shortcut(shortcut, exec_command, name="Dikte: start/stop recording",
                         desktop_id=DESKTOP_ID):
    """Write the desktop file, persist kglobalshortcutsrc, and register live.

    When KGlobalAccel accepts the D-Bus registration the shortcut works in the
    current session. A key something else holds is an error that changes nothing;
    otherwise KWin picks the file up at the next login.
    Returns (True, message) or (False, error).
    """
    keycode = kde_keycode(shortcut)
    state, holder = _kde_key_state(keycode, desktop_id)
    if state == KDE_REFUSED:
        return _kde_refusal(shortcut, holder)

    desktop_file = APPLICATIONS_DIR / desktop_id
    try:
        before = re.search(r"^Exec=(.*)$", desktop_file.read_text(encoding="utf-8"), re.M)
    except (OSError, ValueError):
        before = None
    try:
        desktop_file.parent.mkdir(parents=True, exist_ok=True)
        # Swapped in rather than written over: KDE looks at the time of the
        # folder to tell whether its list of applications is out of date, and
        # would start the old command after the next login too.
        fresh = desktop_file.with_name(f"{desktop_id}.tmp")
        fresh.write_text(
            "[Desktop Entry]\n"
            f"Exec={exec_command}\n"
            f"Name={name}\n"
            "NoDisplay=true\n"
            "StartupNotify=false\n"
            "Type=Application\n"
            "X-KDE-GlobalAccel-CommandShortcut=true\n",
            encoding="utf-8",
        )
        fresh.replace(desktop_file)
    except OSError as exc:
        return False, t("Could not write the desktop file: {error}", error=exc)

    # A live key can still be missing from the file, which decides at the next
    # login. One that is there stays as it is, next to any second key.
    if state in (KDE_FREE, KDE_UNREACHABLE) or (
            state in (KDE_LIVE, KDE_SHARED)
            and keycode not in map(kde_keycode, _kde_entry_keys(desktop_id))):
        error = _write_kde_entry(shortcut, desktop_id)
        if error:
            return False, error
    if state == KDE_FREE:
        state = _claim_kde_key(keycode, name, desktop_id)

    if state == KDE_REFUSED:
        return _kde_refusal(shortcut, holder)
    # install.sh prints whatever follows the first line, once for both keys, so
    # each note names the key it is about.
    if state in (KDE_LIVE, KDE_SHARED):
        lines = [t("Shortcut saved: {shortcut}", shortcut=shortcut)]
        if before and before[1] != exec_command:
            # KGlobalAccel goes on using the desktop file it read when it first
            # met the action, also when the key changes. Only the install that
            # changes the command can tell; the next one finds the new file.
            lines.append(t(
                "Until you log out and back in, {shortcut} still looks for Dikte "
                "in its previous location.", shortcut=shortcut))
        if state == KDE_SHARED:
            lines.append(t(
                "{shortcut} is also used by: {holder}. If that opens instead of "
                "Dikte, free it in System Settings → Shortcuts.",
                shortcut=shortcut, holder=holder or t("another shortcut")))
        return True, "\n".join(lines)
    return True, t(
        "Shortcut saved: {shortcut}\nKWin only reads this file at startup, so "
        "{shortcut} will not fire until you log out and back in. To use it right "
        "away, turn on the built-in listener.",
        shortcut=shortcut,
    )


def remove_kde_shortcut(desktop_id=DESKTOP_ID):
    try:
        (APPLICATIONS_DIR / desktop_id).unlink(missing_ok=True)
    except OSError:
        pass
    _unregister_kde_live(desktop_id)
    # kwriteconfig6 deletes keys rather than groups, so both of the ones KDE
    # keeps in there go and the empty group is left behind harmlessly.
    for key in ("_launch", "_k_friendly_name"):
        try:
            subprocess.run(
                ["kwriteconfig6", "--notify", "--file", "kglobalshortcutsrc",
                 "--group", "services", "--group", desktop_id,
                 "--key", key, "--delete"],
                capture_output=True, timeout=10,
            )
        except (subprocess.SubprocessError, OSError):
            pass


def _kde_entry_keys(desktop_id):
    """The keys kglobalshortcutsrc has for our action."""
    try:
        text = SHORTCUTS_FILE.read_text(encoding="utf-8")
    except OSError:
        return []
    section = f"[services][{desktop_id}]"
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_section = stripped == section
            continue
        if in_section and stripped.startswith("_launch="):
            keys = KDE_KEY_SEPARATOR.split(stripped.partition("=")[2])
            return [key.strip() for key in keys
                    if key.strip().lower() not in ("", "none")]
    return []


def kde_shortcut_status(desktop_id=DESKTOP_ID):
    """The registered shortcut, or None."""
    if not (APPLICATIONS_DIR / desktop_id).exists():
        return None
    return next(iter(_kde_entry_keys(desktop_id)), None)


def conflicting_shortcuts(shortcut, desktop_id=DESKTOP_ID):
    """Names of other KDE entries bound to the same combination.

    Empty when the running session refuses the key, since installing it anyway
    is not possible then, and when our action already has it next to another one.
    Either way the answer to the install names the holder.
    """
    if backend() != KDE:
        # Nowhere else has a list to read. macOS and Windows answer the question
        # by refusing the registration, which their listeners report when they
        # ask for the key; the other two would only be reading a file their
        # session never looks at, and a leftover one from a Plasma install the
        # user has since left would refuse perfectly good combinations.
        return []
    try:
        text = SHORTCUTS_FILE.read_text(encoding="utf-8")
    except OSError:
        return []
    hits, section = [], ""
    for line in text.splitlines():
        if line.startswith("["):
            section = line.strip("[]").replace("][", " / ")
            continue
        if "=" not in line or desktop_id in section:
            continue
        key, _, value = line.partition("=")
        # What follows the first comma is the default and the action's name.
        if any(shortcut.lower() == part.strip().lower()
               for part in KDE_KEY_SEPARATOR.split(value.partition(",")[0])):
            hits.append(f"{section} → {key}")
    if hits and _kde_key_state(kde_keycode(shortcut), desktop_id)[0] in (
            KDE_REFUSED, KDE_SHARED):
        return []
    return hits
