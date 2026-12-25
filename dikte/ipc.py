"""The socket the running instance listens on, and one request over it.

A command typed at a terminal is answered rather than only obeyed: the reply
carries the transcript, the agent's answer, or the reason nothing happened,
which is what lets a script wait for a dictation instead of guessing when it is
done. One JSON object goes each way per connection. A bare verb is still
understood, because that is what earlier versions sent and what a stale KDE
shortcut may still send.
"""

import json
import os
import pathlib
import plistlib
import shlex
import stat
import subprocess
import sys
from xml.parsers.expat import ExpatError

from PyQt6.QtCore import QLockFile
from PyQt6.QtNetwork import QLocalSocket

from . import integrate
from . import paths

SERVER_NAME = "dikte-" + (
    str(os.getuid()) if hasattr(os, "getuid")
    else os.environ.get("USERNAME", "user"))

# Long enough for a process that is already running to answer, short enough that
# "nothing is running" is not a noticeable pause in front of a key press.
CONNECT_MS = 800

# What a desktop shortcut runs (hotkey.SHORTCUTS, which a test holds this to).
KEY_VERBS = frozenset({"toggle", "pause", "cancel", "ask", "meeting", "assist"})


def script_path():
    """The package entry point, as a path.

    A shortcut and a relaunch both start a second process, and neither has a
    working directory to run `-m dikte` from, so the file is named outright.
    """
    return os.path.realpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "__main__.py")
    )


def macos_bundle():
    """The .app containing this process, or None for a plain interpreter."""
    if sys.platform != "darwin":
        return None
    # This branch is macOS-only even when a cross-platform test simulates it;
    # parse it with macOS's POSIX path rules rather than the test host's rules.
    executable = pathlib.PurePosixPath(sys.executable)
    macos = executable.parent
    contents = macos.parent
    bundle = contents.parent
    if (macos.name == "MacOS" and contents.name == "Contents"
            and bundle.suffix == ".app"):
        try:
            metadata = plistlib.loads(pathlib.Path(contents / "Info.plist").read_bytes())
        except (OSError, ValueError, ExpatError):
            return None
        # Homebrew's Python.app has the same directory shape. Only our
        # application identity may be relaunched without a script argument.
        if (isinstance(metadata, dict)
                and metadata.get("CFBundleIdentifier") == "io.github.yusufipk.dikte"
                and metadata.get("CFBundleExecutable") == executable.name):
            return str(bundle)
    return None


def launcher():
    """The argv that starts Dikte again on this installation.

    An interpreter and a file is only how a checkout starts. A packaged build
    has no __main__.py on disk to name, and an AppImage is a squashfs mounted
    under a fresh /tmp path every run, so what a shortcut written today has to
    say is the .AppImage file the user keeps, not the binary inside this run's
    mount. APPIMAGE is what the runtime puts that path in.

    The Windows build is two executables over one program, and the one to start
    again is always the windowed one: `dikte toggle` typed at a terminal runs
    the console one, and the application it leaves running should no more be
    tied to that terminal than the one the Start Menu starts.
    """
    if not getattr(sys, "frozen", False):
        return [sys.executable, script_path()]
    if sys.platform == "win32":
        windowed = integrate.windowed_executable()
        if windowed is not None:
            return [str(windowed)]
    return [os.environ.get("APPIMAGE") or sys.executable]


def command_for(verb):
    """The command line a desktop's shortcut runs for one of the verbs.

    Also what Settings shows an i3 or XFCE user to paste into their own
    configuration, since there is no registry there for Dikte to write into.
    Quoted, because a Mac keeps applications under a path with a space in it
    and an AppImage lives wherever it was downloaded to.
    """
    return shlex.join(launcher() + ([verb] if verb else []))


def already_serving():
    """Whether a running instance answers on this user's name.

    Asked before an instance opens a server of its own, because listen() is
    not the check: a Windows named pipe takes a second server on the same name
    rather than refusing it, and everywhere else removeServer() would first
    take the live socket away from the instance holding it. Either way two
    whole Diktes then run, and the newer one's sweep() kills the whisper the
    older one is answering dictations with. The probe is "status" and nothing
    else: a verb with a side effect here would fire it during the relaunch a
    slow-to-answer instance provokes, on top of the verb being forwarded.
    """
    return send("status") is not None


def instance_lock():
    """This user's one-Dikte lock, taken before anything else is built.

    The probe above has a hole: two copies started in the same moment both ask
    before either listens, and both come up. A lock file closes it, and
    QLockFile writes the holder's pid into it, so a lock a killed instance
    left behind identifies itself as stale and clears. None when the data
    directory cannot be made, which a start should survive: the probe still
    stands guard, just without the simultaneous-start case.
    """
    try:
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    lock = QLockFile(str(paths.DATA_DIR / "dikte.lock"))
    # Never presume a lock is stale by age alone; the pid check is the truth.
    lock.setStaleLockTime(0)
    return lock


def respawn(arguments):
    """Start this installation again with `arguments`, leaving this process.

    execv everywhere it works the way it says: the new process takes this
    pid and nothing is left behind. On Windows execv mangles arguments with
    spaces and leaves the two processes sharing a console, so the replacement
    is started detached instead. Re-execing a UIElement process on macOS 26
    loses its status item, so an application bundle is restarted through
    LaunchServices. In both cases the caller exits on its own.
    """
    bundle = macos_bundle()
    if bundle is not None:
        subprocess.Popen(
            ["/usr/bin/open", "-n", "-a", bundle,
             "--args", *arguments],
            close_fds=True,
        )
        return
    args = launcher() + list(arguments)
    if sys.platform == "win32":
        # By value where the names are missing, so the Windows half of this is
        # testable from the suite's other platforms too.
        detached = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
        subprocess.Popen(args, creationflags=detached, close_fds=True)
        return
    os.execv(args[0], args)


def send(cmd, wait=False, timeout=0, **args):
    """Send one request; the reply, or None when no instance is running.

    `wait` asks the instance to hold its reply back until the job the request
    started is over, which is how a terminal gets the transcript rather than
    only the fact that recording began. `timeout` bounds that wait in seconds;
    0 waits for as long as the job takes.
    """
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if not sock.waitForConnected(CONNECT_MS):
        return None

    request = {"cmd": cmd}
    request.update({key: value for key, value in args.items() if value is not None})
    if wait:
        request["wait"] = True
    # A verb carrying nothing goes as the bare word it used to be, so that an
    # instance still running the older code obeys it: that is the one request
    # that has to work across an update, since it is how you install the update.
    line = cmd if list(request) == ["cmd"] else json.dumps(request)
    sock.write((line + "\n").encode("utf-8"))
    sock.flush()
    sock.waitForBytesWritten(CONNECT_MS)

    limit = (int(timeout * 1000) if timeout else -1) if wait else CONNECT_MS
    buffer = b""
    while b"\n" not in buffer:
        if not sock.waitForReadyRead(limit):
            break
        buffer += bytes(sock.readAll())
    sock.disconnectFromServer()

    line = buffer.decode("utf-8", "replace").strip()
    if not line:
        # An instance from before replies existed answers by staying silent, and
        # for a fire-and-forget verb that silence means it went through. A wait
        # that ends this way did not: the run never reported back.
        return ({"ok": False, "legacy": True,
                 "error": "the running instance is too old to answer; "
                          "reload it with: dikte restart"}
                if wait else {"ok": True, "legacy": True})
    try:
        reply = json.loads(line)
    except json.JSONDecodeError:
        return {"ok": True, "legacy": True}
    return reply if isinstance(reply, dict) else {"ok": True, "legacy": True}


def press(argv):
    """Pass a shortcut's verb straight on; the exit code, or None to go on.

    Every key press on a desktop with a shortcut registry is a process of its
    own, and the recording waits for it. Loading the windows and the command
    line only to send one word is most of that wait, so a bare verb is sent
    from here. None means nothing was sent and the command line has to take
    over: any other arguments, or no instance running to hear it.
    """
    if len(argv) != 1 or argv[0] not in KEY_VERBS:
        return None
    if argv[0] == "ask" and not _stdin_is_empty():
        return None   # the command for the agent may be on its way in
    reply = send(argv[0])
    if reply is None:
        return None
    if not reply.get("ok"):
        print(f"dikte: {reply.get('error') or argv[0]}", file=sys.stderr)
        return 1
    return 0


def _stdin_is_empty():
    """Whether standard input can hold nothing: a terminal, or the null
    device a desktop starts its programs with."""
    try:
        if os.isatty(0):
            return True
        # Windows numbers neither a pipe nor its null device, so there the
        # two compare as the same file; only the kind tells them apart.
        given = os.fstat(0)
        return (stat.S_ISCHR(given.st_mode)
                and os.path.samestat(given, os.stat(os.devnull)))
    except (OSError, ValueError):
        return False
