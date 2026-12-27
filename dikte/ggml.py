"""Speech to text and cleanup on this machine: whisper.cpp and llama.cpp.

Two programs, one treatment. Fetch a release from GitHub, unpack it under the
data directory, fetch a model from Hugging Face, then keep one server alive on a
port of its own. Both of them speak the shape api.py already sends to the hosted
providers, so what the rest of Dikte sees is a base URL and nothing else:
whisper-server is started on `--inference-path /v1/audio/transcriptions`, the
exact path api.py builds, and llama-server answers /v1/chat/completions the way
OpenRouter does.

A server rather than a one-shot run, because the model is the slow part. Loading
a large whisper model takes a second or two while transcribing a few seconds of
speech takes a fraction of one, and an LLM is worse: a server pays that once and
a run per dictation pays it every time.

Nothing downloaded is trusted for having arrived. Every file is checked against
the sha256 its index published, and the bytes go to a `.part` that is only
renamed once the whole thing is there, so an interrupted download can never be
mistaken for a working one.

This module imports hub and the string table, and nothing else of Dikte's: it
knows how to fetch a file and how to run a process, and nothing about dictation.
Its errors leave as LocalError and api.py turns them into the ApiError the
interface already knows how to show.
"""

import atexit
import collections
import contextlib
import ctypes
import ctypes.util
import hashlib
import http.client
import json
import os
import pathlib
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

from . import hardware
from . import hub
from . import paths
from .i18n import t

HOST = "127.0.0.1"
# The path api.py asks for, so its URL and the server's line up.
INFERENCE_PATH = "/v1/audio/transcriptions"

# Not worked out here: a Mac keeps its data under ~/Library, and a copy of the
# rule that did not know that put several gigabytes of models somewhere no Mac
# user looks and uninstall.sh never deleted from.
DATA_DIR = paths.DATA_DIR
BIN_DIR = DATA_DIR / "bin"
MODELS_DIR = DATA_DIR / "models"


def set_models_dir(path):
    """Use a user-selected model directory, or the platform default. Whether
    that moved it."""
    global MODELS_DIR
    chosen = pathlib.Path(path).expanduser() if path else DATA_DIR / "models"
    moved = chosen != MODELS_DIR
    MODELS_DIR = chosen
    return moved

# Loading a large model onto a GPU is the slow part of a start, and on a cold
# page cache a large LLM read from a spinning disk is slower still.
STARTUP_TIMEOUT = 180.0
# A child that loses the bind race fails and exits at once; a model that fails
# to load takes longer than this to be read in first. The line between "worth
# another port" and "would fail the same way again" is drawn on time.
EARLY_EXIT_WINDOW = 5.0
# How often the watcher looks at a model it has been asked to unload when idle.
# Short next to any window worth setting, so the memory goes back within seconds
# of the window closing rather than a minute after it.
IDLE_CHECK_SECONDS = 5.0
DOWNLOAD_CHUNK = 1 << 20

# `health` is the path that answers only once the model is in memory. whisper
# does not have one and does not need one: it binds its port after the model is
# loaded, so the port opening is the signal.
Program = collections.namedtuple("Program", "name repo binary health")

WHISPER = Program("whisper", "ggml-org/whisper.cpp", "whisper-server", "")
LLAMA = Program("llama", "ggml-org/llama.cpp", "llama-server", "/health")
DIKTE_REPO = "yusufipk/dikte"
MANAGED_WHISPER_VERSION = "v1.9.3"
# The release tags are derived from the version, the same way the workflow
# derives them, so a bump writes the version and the digest and nothing else.
MANAGED_WHISPER_RELEASE = f"whisper.cpp-{MANAGED_WHISPER_VERSION}"
MANAGED_WHISPER_VULKAN = "whisper-bin-ubuntu-vulkan-x64.tar.gz"
MANAGED_WHISPER_SHA256 = (
    "c25ca76504144da488eb74441390a7b9aa7ce547e5f2f391cbd831253c9b54d8"
)
# The Windows x64 bundle comes out of the same workflow and the same pinned
# source, under a release tag of its own so either platform can be published
# without the other. A platform whose digest is the empty placeholder installs
# exactly what it did before its bundle existed.
UNREVIEWED_DIGEST = ""
MANAGED_WHISPER_WINDOWS_VERSION = "v1.9.4"
MANAGED_WHISPER_WINDOWS_RELEASE = (
    f"whisper.cpp-{MANAGED_WHISPER_WINDOWS_VERSION}-windows")
MANAGED_WHISPER_WINDOWS_VULKAN = "whisper-bin-win-vulkan-x64.zip"
MANAGED_WHISPER_WINDOWS_SHA256 = (
    "69e5aa03cf88afb40e19a5d75e9dad2e3ee1cdcaa9c3ee662fd7d1115b07fae8"
)

ManagedBundle = collections.namedtuple("ManagedBundle",
                                       "release version asset sha256")

# Where the models are listed. Neither list is written into Dikte: a catalogue
# in the source means a release of Dikte for every model somebody else
# publishes.
WHISPER_MODELS_REPO = "ggerganov/whisper.cpp"
LLM_AUTHOR = "ggml-org"

# The file llama.cpp attaches to its version releases in place of the binaries:
# a line naming the nightly tag those are published under.
NIGHTLY_TAG = "nightly-tag.txt"

# What the whisper repository holds besides models: Core ML encoders for Apple
# hardware and the odd loose file.
WHISPER_PREFIX = "ggml-"
WHISPER_SUFFIX = ".bin"
# The mark on the whisper models trained on English alone. They are half of the
# list, and they belong under the model they are a variant of rather than
# scattered through it by size.
ENGLISH_ONLY = ".en"

# Full-precision weights, however they are spelled. Several times the memory of
# a quantisation of the same model, for a difference dictation and cleanup
# cannot see, so nothing here ever points at one.
SIXTEEN_BIT = ("bf16", "f16", "fp16")

# How many bits a weight is stored in, read off the file name. Every one of
# these lists spells it differently, `q5_1` and `Q4_K_M` and `MXFP4` and
# `BF16`, and the only part of that anybody choosing between two rows needs is
# the number. Longest mark first, so `bf16` is not read as `f16`.
BIT_DEPTHS = (("mxfp4", 4), ("bf16", 16), ("fp16", 16), ("f16", 16),
              ("q2", 2), ("q3", 3), ("q4", 4), ("q5", 5), ("q6", 6), ("q8", 8))

# What a GGUF repository holds besides the model: mmproj is the vision half of a
# multimodal model, and mtp, dflash, dspark and eagle3 are draft heads for
# speculative decoding. None of them is a model a server can be started on, and
# they are the small files in the repository, so a list sorted by size puts them
# at the top where they are likeliest to be clicked.
GGUF_SKIP = ("mmproj", "mtp-", "dflash-", "dspark-", "eagle3-", "draft-")
# Big enough for a 12B at Q4 and far past anything cleanup wants; the point is
# to keep a 400 GB frontier model out of a list somebody might click.
GGUF_MAX_BYTES = 16 << 30

# Repositories that carry GGUF files but nothing a cleanup server can be started
# on: a vision or audio tower with no text half worth running, a speech model,
# and the base models, which continue text rather than following an instruction
# and answer a cleanup prompt by carrying on writing the transcript.
# Matched as plain substrings, so every one of these carries its own
# delimiters: an unanchored "test-" is also inside "Latest-" and would drop a
# publisher that is perfectly usable.
LLM_REPO_SKIP = ("-Base-GGUF", "-VL-", "-Vision-", "-Omni-", "-Video-",
                 "-TTS-", "parakeet", "/test-")

GB = 1 << 30

# Suggestions, not a catalogue: the list itself is fetched, and these are only
# the rows that float to the top of it. Cleanup is punctuation, capitals and
# filler words rather than anything that wants thinking about, so what it is
# picked on is instruction following at a size a desktop can spare. Gemma 4
# scores 94.6 on IFEval at E2B and 96.7 at E4B, and E2B leads here rather than
# E4B because two points of instruction following is not worth twice the
# weights on a job that runs while somebody waits for their sentence to appear.
# SmolLM3 and Gemma 3 are the older pair below them. Qwen3.5 0.8B is for the
# machines nothing else fits on; it thinks before it answers, which is what the
# Thinking box in the settings window turns off.
SUGGESTED_LLM = (
    "ggml-org/gemma-4-E2B-it-GGUF",
    "ggml-org/gemma-4-E4B-it-GGUF",
    "ggml-org/gemma-3-4b-it-GGUF",
    "ggml-org/SmolLM3-3B-GGUF",
    "ggml-org/Qwen3.5-0.8B-GGUF",
)
# Roughly what each of those weighs at the quantisation cleanup would run, to
# the nearest half gigabyte. Not a catalogue of files: the sizes on the rows
# come from the publisher, and this only decides which suggestion is offered
# first on a machine that has room for some of them and not others.
SUGGESTED_LLM_SIZE = {
    "ggml-org/gemma-4-E2B-it-GGUF": 3 * GB,
    "ggml-org/gemma-4-E4B-it-GGUF": 5 * GB,
    "ggml-org/gemma-3-4b-it-GGUF": 5 * GB // 2,
    "ggml-org/SmolLM3-3B-GGUF": 2 * GB,
    "ggml-org/Qwen3.5-0.8B-GGUF": GB // 2,
}

# What each of them is, in the words somebody choosing between them would
# use. A repository id says the publisher, the parameter count, the shape of
# the weights and nothing at all about whether it is the one to click, and
# `ggml-org/gemma-4-E2B-it-GGUF` reads as four pieces of jargon to everybody
# who has not been reading model cards all year.
SUGGESTED_LLM_NOTE = {
    "ggml-org/gemma-4-E2B-it-GGUF":
        "Google Gemma 4, the small one. The default: nothing else this size "
        "follows an instruction as closely, and cleanup is all instruction.",
    "ggml-org/gemma-4-E4B-it-GGUF":
        "The same model one size up. A little more accurate, about twice the "
        "weights and twice the wait.",
    "ggml-org/gemma-3-4b-it-GGUF":
        "The previous Gemma. Still good, and the smallest of the Gemmas here.",
    "ggml-org/SmolLM3-3B-GGUF":
        "Hugging Face's own small model, for a machine the Gemmas crowd.",
    "ggml-org/Qwen3.5-0.8B-GGUF":
        "The smallest of them, for a machine nothing else fits on. It thinks "
        "before it answers unless Thinking below is off.",
}

# Turbo at q5_0 is smaller than `small` and better than it, which makes the
# usual "start small" advice point at the same file as "start good". It is
# large-v3 with the decoder cut from 32 layers to 4: several times faster, at
# one to two points of word error in English and about two and a half in the
# other languages.
SUGGESTED_WHISPER = "ggml-large-v3-turbo-q5_0.bin"
# Those two and a half points back, for twice the file and several times the
# work per second. Only suggested where there is a card to do the work and
# memory to hold it, because that is where the trade stops costing anything a
# person waiting for a dictation would notice.
ACCURATE_WHISPER = "ggml-large-v3-q5_0.bin"
# What to point at instead on a machine the turbo model would crowd. Same
# quantisation ladder, one rung down in size and in accuracy.
SMALL_MACHINE_WHISPER = "ggml-small-q5_1.bin"
# Under this much system memory, a 600 MB model plus the rest of a desktop is
# already tight, so the suggestion drops to the smaller one. Over the other,
# the accurate model is the one to point at.
SMALL_MACHINE = 4 * GB
# Fifteen and not sixteen: what the machine reports is what is left after the
# firmware and the graphics have taken their reservations out of it, and a
# 16 GB machine answers about 15.4. A threshold written at the number on the
# box is one no machine sold as that size ever reaches.
ROOMY_MACHINE = 15 * GB
# What a model may take of this machine's memory before it is called too big:
# half of it, less a gigabyte for the context and the runtime around the
# weights. A rule of thumb rather than a measurement, and deliberately a
# cautious one, because the failure it is guarding against is a machine that
# swaps itself to a standstill rather than a model that refuses to load.
MEMORY_SHARE = 0.5
MEMORY_OVERHEAD = GB
# What is left to offer on a machine too small for the sum above to leave
# anything. Enough for the smallest whisper models and for a sub-billion
# cleanup model, which is what such a machine can run.
MEMORY_FLOOR = GB // 2
# What total_memory() read the one time it asked. None until it has.
_MEMORY = None


class LocalError(Exception):
    pass


def human_size(count):
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024.0
    return f"{count:.1f} GB"


# --- fetching -------------------------------------------------------------


def download(item, target, on_progress=None, should_stop=None, require_hash=True):
    """Fetch one hub.Item to `target`. True when it landed, False when stopped.

    The bytes go to a `.part` that is renamed only after both the length and the
    hash agree with what the index said. A truncated file would otherwise sit
    there looking installed and fail much later, inside a server, as a corrupt
    model; a file that is the right length but the wrong content is worse, and
    this is a program as often as it is a model.

    A file whose index published no hash is refused rather than taken on trust.
    Everything fetched here is either run or parsed by something written in C++,
    and GitHub did not always publish a digest: a release old enough to predate
    that would otherwise install unchecked, which is the one case where this
    would matter most and say least.
    """
    target = pathlib.Path(target)
    if require_hash and not item.sha256:
        raise LocalError(t("{name} is published without a checksum, so there is "
                           "no way to tell what arrived. Nothing was installed.",
                           name=item.name))
    part = target.with_name(target.name + ".part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LocalError(t("Could not create {path}: {error}",
                           path=target.parent, error=exc)) from exc

    request = urllib.request.Request(item.url, headers={"User-Agent": hub.USER_AGENT})
    digest = hashlib.sha256()
    done = 0
    try:
        with hub.open_url(request, timeout=60, should_stop=should_stop) as response:
            total = int(response.headers.get("Content-Length") or item.size or 0)
            # Windows refuses to delete a file that is open, so nothing is
            # unlinked until the handle is closed again.
            stopped = overlong = False
            with open(part, "wb") as out:
                while True:
                    if should_stop is not None and should_stop():
                        stopped = True
                        break
                    block = response.read(DOWNLOAD_CHUNK)
                    if not block:
                        break
                    out.write(block)
                    digest.update(block)
                    done += len(block)
                    # More than was announced: a body that does not end is the
                    # one way this loop could run until the disk is full.
                    if total and done > total:
                        overlong = True
                        break
                    if on_progress is not None:
                        on_progress(done, total)
            if stopped:
                part.unlink(missing_ok=True)
                return False
            if overlong:
                part.unlink(missing_ok=True)
                raise LocalError(t("{name} is longer than it said it "
                                   "would be.", name=item.name))
        # A proxy notice or an error page that came back as 200 would otherwise
        # be renamed into place and only fail when something tries to read it.
        if total and done != total:
            part.unlink(missing_ok=True)
            raise LocalError(t("The download stopped early ({done} of {total}).",
                               done=human_size(done), total=human_size(total)))
        if item.sha256 and digest.hexdigest() != item.sha256:
            part.unlink(missing_ok=True)
            raise LocalError(t("{name} does not match its published checksum. "
                               "Nothing was installed.", name=item.name))
        try:
            part.replace(target)
        except PermissionError as exc:
            # Windows refuses to replace a file something has open, and a
            # running server holds its model and its binary open. The bytes
            # are complete and verified: keeping the .part costs a retry,
            # deleting it costs the whole download again.
            raise LocalError(t("{name} downloaded, but the old file is held "
                               "open by the running server. Stop it and try "
                               "again.", name=item.name)) from exc
        return True
    except hub.Stopped:
        part.unlink(missing_ok=True)
        return False
    except urllib.error.HTTPError as exc:
        part.unlink(missing_ok=True)
        exc.close()   # it holds the response body open until it is collected
        raise LocalError(t("Could not download {name}: HTTP {code}",
                           name=item.name, code=exc.code)) from exc
    except urllib.error.URLError as exc:
        part.unlink(missing_ok=True)
        raise LocalError(t("Could not download {name}: {error}",
                           name=item.name, error=exc.reason)) from exc
    except OSError as exc:
        # A connection cut mid-body arrives here too, and gigabytes in is
        # exactly where that happens.
        part.unlink(missing_ok=True)
        raise LocalError(t("Could not write {name}: {error}",
                           name=item.name, error=exc)) from exc


# --- the programs ---------------------------------------------------------


def _arch():
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return "arm64"
    return "x64"


def _has_vulkan():
    """Whether a Vulkan loader is installed, which decides which build to fetch.

    llama.cpp publishes no CUDA build for Linux, so Vulkan is what a graphics
    card gets here. The build without it is smaller and runs on the CPU, and
    fetching the Vulkan one for a machine that cannot load it would only make
    the download bigger. Windows spells the loader vulkan-1.dll.
    """
    return bool(ctypes.util.find_library("vulkan")
                or (sys.platform == "win32"
                    and ctypes.util.find_library("vulkan-1")))


def _wanted_assets(program):
    """Asset name endings to accept, best first.

    llama.cpp publishes native Metal-enabled macOS archives. whisper.cpp does
    not publish a runnable macOS server archive, so an arm64 Mac must not
    mistake Ubuntu's arm64 archive for a native build.
    """
    arch = _arch()
    if sys.platform == "darwin":
        return () if program is WHISPER else (f"bin-macos-{arch}.tar.gz",)
    if sys.platform == "win32":
        if program is WHISPER:
            # Dikte's own Vulkan build is not in this list: it is a release of
            # Dikte's, not of whisper.cpp, and _pick_asset asks for it first.
            #
            # The BLAS build first: on a plain CPU it transcribes about twice
            # as fast as the stock one, and it carries everything it needs.
            # Full names, because "bin-x64.zip" alone would also match the
            # CUDA archives, whichever the release happened to list first.
            #
            # x64 whatever this machine is, because whisper.cpp publishes no
            # arm64 build for Windows: a Snapdragon runs this one emulated,
            # which is slow but is the only local option there is.
            return ("whisper-blas-bin-x64.zip", "whisper-bin-x64.zip")
        if _has_vulkan() and arch == "x64":
            return ("bin-win-vulkan-x64.zip", f"bin-win-cpu-{arch}.zip")
        return (f"bin-win-cpu-{arch}.zip",)
    if program is LLAMA and _has_vulkan():
        return (f"bin-ubuntu-vulkan-{arch}.tar.gz", f"bin-ubuntu-{arch}.tar.gz")
    return (f"bin-ubuntu-{arch}.tar.gz",)


def install_command(program):
    """What to type where there is no download to press a button for, or "".

    whisper.cpp on a Mac is the only one: Homebrew has the server that the
    release does not. llama.cpp attaches a macOS build to its releases.
    """
    if sys.platform == "darwin" and program is WHISPER:
        return "brew install whisper.cpp"
    return ""


def _managed_whisper(program, tag=""):
    """Whether this machine is one Dikte publishes its own whisper-server for.

    Linux or Windows on x86_64 with a Vulkan loader on it, and no version asked
    for by hand: a pinned version is upstream's to answer. Python on Windows
    calls the architecture AMD64.

    A system whose bundle has no reviewed digest yet is not one: nothing is
    published for it to fall back from, so its install must not be recorded
    as a fallback, nor its card treated as out of reach.
    """
    return (not tag and program is WHISPER
            and sys.platform in ("linux", "win32")
            and platform.machine().lower() in ("x86_64", "amd64")
            and _reviewed(_managed_bundle().sha256)
            and _has_vulkan())


def _reviewed(digest):
    """Whether a pinned digest is a real one rather than the placeholder.

    The placeholder, UNREVIEWED_DIGEST, is the empty string, and it must never
    be compared with an asset's digest: a file published without one has an
    empty digest too, and the two would match.
    """
    return bool(digest)


def _managed_bundle():
    """Release, version, archive name and reviewed digest for this system.

    Read at call time rather than bound once, so that the pinned tuple is the
    only place a version bump has to touch.
    """
    if sys.platform == "win32":
        return ManagedBundle(MANAGED_WHISPER_WINDOWS_RELEASE,
                             MANAGED_WHISPER_WINDOWS_VERSION,
                             MANAGED_WHISPER_WINDOWS_VULKAN,
                             MANAGED_WHISPER_WINDOWS_SHA256)
    return ManagedBundle(MANAGED_WHISPER_RELEASE, MANAGED_WHISPER_VERSION,
                         MANAGED_WHISPER_VULKAN, MANAGED_WHISPER_SHA256)


def _managed_asset(refresh=False):
    """The Vulkan whisper-server Dikte builds itself, or None.

    Taken only when the archive's digest is the reviewed one. Anything else,
    a release that is not there yet, a GitHub that cannot be reached, a file
    that is not the reviewed bytes, leaves upstream's processor build as the
    answer, and the install record says which of the two landed.

    A bundle with no reviewed digest is refused before GitHub is asked at all.
    """
    bundle = _managed_bundle()
    if not _reviewed(bundle.sha256):
        return None
    try:
        _, assets = hub.release(DIKTE_REPO, bundle.release, refresh=refresh)
    except hub.HubError:
        return None
    return next((a for a in assets
                 if a.name.endswith(bundle.asset)
                 and a.sha256 == bundle.sha256), None)


def _matching_asset(program, assets):
    """The archive this machine wants out of one release's files, or None."""
    for ending in _wanted_assets(program):
        item = next((a for a in assets if a.name.endswith(ending)), None)
        if item:
            return item
    return None


def _pick_asset(program, tag="", refresh=False):
    """(tag, Item) for the release archive to install. Item is None when there
    is none for this machine.

    Dikte's own Vulkan whisper-server comes before upstream's where this
    machine is one it is built for, because whisper.cpp publishes no Vulkan
    archive for Linux or Windows at all.

    A named tag is taken as given. For the newest, what GitHub answers is not
    always where the builds are: llama.cpp's latest release is a version marker
    carrying a single nightly-tag.txt, which names the tag the archives are
    actually attached to, and those are prereleases that "latest" never points
    at. The pointer is followed when it is there, and when it is not, the newest
    release that does carry a build for this machine is taken instead.
    """
    if _managed_whisper(program, tag):
        item = _managed_asset(refresh=refresh)
        if item:
            return _managed_bundle().version, item
    named = bool(tag) and tag != "latest"
    missing = None
    try:
        tag, assets = hub.release(program.repo, tag or "latest", refresh=refresh)
    except hub.HubError as exc:
        # A release carrying no files at all is the case the search below exists
        # for, not a reason to stop before it: the build for this machine may be
        # attached to a prerelease that "latest" never points at. The failure is
        # kept rather than dropped, because an unreachable GitHub arrives here
        # the same way and that one is the message the caller wants.
        if named:
            raise
        missing, assets = exc, []
    item = _matching_asset(program, assets)
    if item or named:
        return tag, item
    # Best effort from here on: a machine this project publishes nothing for is
    # not a failed lookup, and the caller's message about that is the useful
    # one. Whatever goes wrong while looking further leaves it standing.
    try:
        pointer = next((a for a in assets if a.name == NIGHTLY_TAG), None)
        if pointer:
            nightly = hub.text(pointer.url).strip()
            if nightly:
                found, assets = hub.release(program.repo, nightly, refresh=refresh)
                item = _matching_asset(program, assets)
                if item:
                    return found, item
        for found, assets in hub.releases(program.repo, refresh=refresh):
            item = _matching_asset(program, assets)
            if item:
                return found, item
    except hub.HubError:
        pass
    if missing is not None:
        raise missing
    return tag, None


def _install_record(program):
    return BIN_DIR / program.name / "installed.json"


def _read_record(program):
    """The install record, or {} however it fails to read."""
    try:
        record = json.loads(_install_record(program).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def installed_program(program):
    """The binary Dikte downloaded, or "" when there is none that still runs."""
    path = _read_record(program).get("binary") or ""
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else ""


def installed_version(program):
    return _read_record(program).get("tag") or ""


def vulkan_missing(program):
    """Whether what Dikte installed is the processor build on a machine the
    Vulkan one was fetched for.

    The Vulkan whisper-server is a release of Dikte's own, published by hand
    once the reviewed archive is built, and the install falls back to the
    upstream processor build whenever that release, the file in it, or its
    reviewed digest is not there. Nothing is wrong with the fallback except
    that it is invisible: a graphics card sitting idle looks exactly like a
    graphics card being used.
    """
    return (bool(installed_program(program))
            and _read_record(program).get("backend") == "processor")


# ggml backends that run on the processor whatever the machine has. BLAS is a
# CPU matrix library, RPC hands work to another machine, ZenDNN is AMD's CPU
# library. Any other backend name may reach a graphics card, so a build that
# carries one is never called processor-only here.
_PROCESSOR_BACKENDS = ("cpu", "blas", "rpc", "zendnn")
# libggml.so.0, libggml-base.so, libggml-cpu-haswell.so, ggml-vulkan.dll.
_GGML_LIBRARY = re.compile(
    r"(?:lib)?ggml(?:-(?P<backend>[a-z0-9_]+)(?:-[a-z0-9_]+)*)?"
    r"\.(?:dll|so|dylib)(?:\.[0-9]+)*", re.IGNORECASE)


def processor_only(program, binary):
    """Whether the build at `binary` is one Dikte downloaded and that carries
    no graphics backend at all.

    True means the processing device cannot be anything but the processor:
    upstream's Windows BLAS and CPU archives, and the Linux processor build a
    machine without a Vulkan loader, or without the managed bundle, ends up
    with. The settings window disables its device choice on that answer
    instead of offering a card the build cannot reach.

    Read from the files rather than from the install record, so a build that
    was installed before the record learned about it is answered too. Every
    ggml backend is its own library in these archives, so the directory says
    exactly what can load. A build Dikte did not download is never claimed:
    a system package can link its backends into one library, and a wrong
    "processor only" there would take a working card away.
    """
    installed = installed_program(program)
    if not binary or not installed or "GGML_BACKEND_PATH" in os.environ:
        return False
    try:
        if pathlib.Path(binary).resolve() != pathlib.Path(installed).resolve():
            return False
        names = os.listdir(pathlib.Path(installed).resolve().parent)
    except OSError:
        return False
    backends = [found.group("backend") or "" for found in
                map(_GGML_LIBRARY.fullmatch, names) if found]
    # Without a processor backend among the files the backends are linked in
    # somewhere this cannot see, and nothing can be said about them.
    if "cpu" not in (backend.lower() for backend in backends):
        return False
    return all(backend.lower() in ("", "base") + _PROCESSOR_BACKENDS
               for backend in backends)


def _vulkan_backend_names(log):
    """Names in Vulkan-local order; callers must verify the other backends."""
    indexed = {}
    for line in log.splitlines():
        if not line.startswith("ggml_vulkan:"):
            continue
        ordinal, separator, details = line[len("ggml_vulkan:"):].partition("=")
        if not separator:
            continue
        try:
            ordinal = int(ordinal.strip())
        except ValueError:
            continue
        name = details.partition(" | ")[0].strip()
        if ordinal in indexed and indexed[ordinal] != name:
            return ()
        if name:
            indexed[ordinal] = name
    if sorted(indexed) != list(range(len(indexed))):
        return ()
    return tuple(indexed[index] for index in range(len(indexed)))


def managed_vulkan_in_use(binary):
    """Whether this is the recorded managed Vulkan binary (not backend proof)."""
    record = _read_record(WHISPER)
    installed = record.get("binary") or ""
    if record.get("backend") != "vulkan" or not installed:
        return False
    try:
        return pathlib.Path(binary).resolve() == pathlib.Path(installed).resolve()
    except OSError:
        return False


def _vulkan_order_known(binary):
    """Whether the -dev order of this binary can be read at all."""
    return managed_vulkan_in_use(binary) and not any(
        name in os.environ for name in (
            "GGML_VK_VISIBLE_DEVICES", "GGML_BACKEND_PATH",
            "LD_PRELOAD", "DYLD_LIBRARY_PATH",
            "DYLD_FALLBACK_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
        )
    )


def managed_vulkan_devices(binary, devices=None):
    """Vulkan cards in the managed whisper binary's actual -dev order."""
    if not _vulkan_order_known(binary):
        # Do not rewrite the user's loader environment. Auto/CPU can still
        # use it, but its backend ordering is outside our mapping contract.
        return ()
    inventory = hardware.graphics_devices() if devices is None else devices
    if not inventory:
        # Nothing to match the backend's names against, as on every system
        # but Linux, whose cards are the only ones listed: starting the
        # server to initialise Vulkan would only be thrown away.
        return ()
    # PyInstaller sets LD_LIBRARY_PATH for ordinary AppImages. Probe with the
    # same inherited environment as launch and verify the loaded backends below.
    try:
        binary = str(pathlib.Path(binary).resolve())
        completed = subprocess.run(
            [binary, "--help"],
            # The pinned GGML loader searches executable directory AND cwd.
            # Use the same bundle-only search context as the actual server.
            cwd=str(pathlib.Path(binary).parent),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # Waking the sleeping card of a hybrid laptop takes 2 to 2.5 s.
            timeout=5,
            # The managed bundle runs on Windows too, where a console program
            # started from a windowed one would flash a window of its own.
            creationflags=paths.NO_WINDOW,
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return ()
    if completed.returncode != 0:
        return ()
    log = (completed.stdout or "") + "\n" + (completed.stderr or "")
    # Vulkan's local indices are Whisper's GPU indices only when no other
    # device backend is loaded. Metadata/path identity alone cannot prove it.
    loaded = set()
    for line in log.splitlines():
        if line.startswith("load_backend: loaded "):
            backend, separator, source = line[len("load_backend: loaded "):].partition(
                " backend from "
            )
            if not separator or not source.strip() or backend not in {"CPU", "Vulkan"}:
                return ()
            loaded.add(backend)
    if "Vulkan" not in loaded:
        return ()
    return hardware.match_backend_devices(
        inventory, _vulkan_backend_names(log)
    )


def _dedicated_card(binary):
    """The card Automatic asks for, or None to leave the choice to whisper.cpp.

    whisper.cpp takes device 0, which on a hybrid laptop is often the
    integrated one. Only Linux lists its cards and only the managed Vulkan
    build has a known -dev order, so everything else keeps that default. The
    probe starts a process, so it is spared where it could change nothing.
    """
    if not _vulkan_order_known(binary):
        return None
    inventory = hardware.graphics_devices()
    if not {True, False} <= {device.shared for device in inventory}:
        return None
    card = next((device for device in managed_vulkan_devices(binary, inventory)
                 if device.shared is False), None)
    # Device 0 is taken anyway. Naming it would only make the fallback load the
    # model onto the same card a second time.
    return card if card is not None and card.backend_index else None


_HOMEBREW_PREFIXES = (pathlib.Path("/opt/homebrew"), pathlib.Path("/usr/local"))


def _macos_homebrew_program(program):
    """Find Homebrew whisper-server outside a shell PATH.

    The formula passes WHISPER_BUILD_SERVER=OFF, but whisper.cpp 1.9.5 builds
    and installs the server with the examples regardless. Should a later
    release honour that flag again, the formula stops shipping the server and
    this finds nothing.
    """
    if sys.platform != "darwin" or program is not WHISPER:
        return ""
    arch = platform.machine().lower()
    if arch in ("arm64", "aarch64"):
        prefixes = _HOMEBREW_PREFIXES
    elif arch in ("x86_64", "amd64"):
        # Intel's prefix first. A Python under Rosetta also says x86_64 on an
        # Apple silicon Mac, whose Homebrew lives in the other one.
        prefixes = _HOMEBREW_PREFIXES[::-1]
    else:
        return ""
    for prefix in prefixes:
        # A macOS path even when a cross-platform test stands on Darwin from a
        # Windows runner, where os.path would otherwise insert backslashes.
        candidate = f"{prefix.as_posix()}/opt/whisper.cpp/bin/{program.binary}"
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def homebrew_version(program, path):
    """Homebrew Whisper version encoded by a resolved Cellar path, or empty."""
    if program is not WHISPER or not path:
        return ""
    try:
        resolved = pathlib.Path(path).resolve()
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            return ""
    except (OSError, RuntimeError):
        return ""
    for prefix in _HOMEBREW_PREFIXES:
        try:
            cellar = (prefix / "Cellar" / "whisper.cpp").resolve()
            relative = resolved.relative_to(cellar)
        except (OSError, RuntimeError, ValueError):
            continue
        parts = relative.parts
        if len(parts) == 3 and parts[1:] == ("bin", program.binary):
            return parts[0]
    return ""


def program_path(program, custom=""):
    """Which copy of the program to run, or "" when there is none.

    A system one wins over a downloaded one. The distribution package is built
    against whatever the machine has, which on this platform means it may reach
    the graphics card, while the release binaries carry CPU backends only.
    """
    custom = (custom or "").strip()
    if custom:
        if not os.path.isfile(custom) or not os.access(custom, os.X_OK):
            return ""
        try:
            return str(pathlib.Path(custom).resolve())
        except (OSError, RuntimeError):
            return ""
    return (shutil.which(program.binary) or _macos_homebrew_program(program)
            or installed_program(program))


def system_program(program):
    """Whether the program came from the system rather than from Dikte."""
    return bool(shutil.which(program.binary) or _macos_homebrew_program(program))


def _binary_file(program):
    """What the program's file is called on disk here."""
    return f"{program.binary}.exe" if sys.platform == "win32" else program.binary


def _find_binary(root, name):
    for path in sorted(pathlib.Path(root).rglob(name)):
        if path.is_file():
            return path
    return None


def _extract(archive, into):
    """Unpack a release archive, refusing anything that reaches outside `into`.

    The archives lay their libraries next to their binaries and are linked with
    an $ORIGIN runpath, so a whole directory is what has to survive the trip and
    the binary cannot be lifted out of it. Linux and macOS releases come as
    tarballs, Windows ones as zips; zipfile never writes outside its target.
    """
    try:
        if str(archive).endswith(".zip"):
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(into)
            return
        with tarfile.open(archive, "r:gz") as tar:
            try:
                tar.extractall(into, filter="data")
            except TypeError:      # Python without the extraction filters
                tar.extractall(into)
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as exc:
        raise LocalError(t("Could not unpack {name}: {error}",
                           name=os.path.basename(str(archive)), error=exc)) from exc


def _under(path, root):
    """Whether `path` lies inside `root`, symlinks and case resolved.

    Resolved on both sides, because the same directory can be reached under
    two spellings and this answer decides whether a server gets stopped.
    """
    try:
        pathlib.Path(path).resolve().relative_to(pathlib.Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def install_program(program, tag="", on_progress=None, should_stop=None,
                    refresh=False):
    """Fetch and unpack a release. The path to the binary, or "" when stopped.

    `tag` is empty for whatever the project released last, which is the point:
    a version pinned in Dikte's source would mean a release of Dikte every time
    whisper.cpp has one. The Linux and Windows Vulkan whisper-server is the
    exception, and _pick_asset says why.
    """
    managed = _managed_whisper(program, tag)
    try:
        tag, item = _pick_asset(program, tag, refresh=refresh)
    except hub.HubError as exc:
        raise LocalError(str(exc)) from exc

    if item is None:
        # Homebrew's whisper.cpp formula provides the macOS server. Dikte
        # discovers its stable opt path even when the app starts outside a shell.
        if install_command(program):
            raise LocalError(t(
                "No macOS server download is available here. Install it with "
                "`brew install whisper.cpp`, then reopen Settings. Dikte detects "
                "Homebrew's whisper-server automatically. A build of your own "
                "goes in with `dikte config set local_binary <path>`."
            ))
        raise LocalError(t("{repo} {tag} has no build for this machine.",
                           repo=program.repo, tag=tag))

    into = BIN_DIR / program.name / tag
    fresh = into.with_name(tag + ".new")
    archive = BIN_DIR / program.name / item.name

    try:
        if not download(item, archive, on_progress, should_stop):
            return ""
        try:
            # Unpacked into a sibling and swapped in only once the binary is
            # known to be inside: a failure anywhere in here leaves the
            # previous install, and its record, exactly as they were.
            shutil.rmtree(fresh, ignore_errors=True)
            _extract(archive, fresh)
            binary = _find_binary(fresh, _binary_file(program))
            if binary is None:
                raise LocalError(t("{name} was not in the download.",
                                   name=program.binary))
            binary.chmod(binary.stat().st_mode | 0o111)
            # A running server holds its binary open, and Windows will not
            # delete an open file: whichever of our servers runs out of this
            # program's directory is stopped here, after the download and the
            # unpack are known good, so the outage is the swap and not the
            # whole transfer.
            for server in SERVERS:
                current = program_path(server.program,
                                       server.settings().get("binary", ""))
                if current and _under(current, BIN_DIR / program.name):
                    server.stop()
            if into.exists():
                try:
                    shutil.rmtree(into)
                except OSError as exc:
                    # Not ignore_errors: silently losing this would rename the
                    # new version somewhere it can never land, and the user can
                    # actually fix it by closing whatever holds the directory.
                    raise LocalError(t(
                        "Could not replace {path}: a file in it is still "
                        "open: {error}", path=into, error=exc)) from exc
            fresh.rename(into)
        except BaseException:
            # Half an unpacked sibling is not worth keeping, and the swap
            # never ran, so the previous install is still whole.
            shutil.rmtree(fresh, ignore_errors=True)
            raise
        # Found under the sibling, run from the final directory.
        binary = into / binary.relative_to(fresh)
        # Written last, so the record never points at anything half-made.
        record = {"tag": tag, "binary": str(binary)}
        if managed:
            # Which of the two builds this machine ended up with. Only written
            # where both were on offer, so an install that never had the
            # choice is not made to look like a fallback.
            record["backend"] = (
                "vulkan" if item.name.endswith(_managed_bundle().asset)
                else "processor")
        _install_record(program).write_text(json.dumps(record), encoding="utf-8")
    except OSError as exc:
        raise LocalError(t("Could not install {name}: {error}",
                           name=program.name, error=exc)) from exc
    finally:
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
    _drop_old_versions(program, keep=tag)
    return str(binary)


def _drop_old_versions(program, keep):
    """Leave one unpacked release behind, not one per update."""
    root = BIN_DIR / program.name
    try:
        for path in root.iterdir():
            if not path.is_dir() or path.name == keep:
                continue
            # A ".new" sibling belongs to an install mid-swap; housekeeping
            # must not pull it out from under it.
            if path.name.endswith(".new"):
                continue
            # ignore_errors on purpose: this is housekeeping, and a locked old
            # version is a little wasted disk rather than a failed install.
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


# --- what this machine can run --------------------------------------------


def total_memory():
    """Bytes of memory on this machine, or 0 when it cannot be read.

    Zero is a real answer and not a failure: every caller treats an unknown
    machine as one big enough for whatever it is looking at, because a wrong
    "too big" is worse advice than none.

    Read once and kept. The memory in a machine does not change while Dikte
    runs, and a list of thirty rows asks this question seventy times: on the
    Mac path below, where the answer comes from a program rather than a
    library call, that was seventy processes started on the interface thread
    every time a list was drawn.
    """
    global _MEMORY
    if _MEMORY is None:
        _MEMORY = max(_read_memory(), 0)
    return _MEMORY


def _read_memory():
    """What the system says, which on a bad day is a negative number.

    sysconf answers -1 for a limit it holds to be indeterminate, and CPython
    hands that straight back rather than raising, so the product below can
    come out negative. The caller floors it at zero, which is the answer for
    a machine nothing could be read from: a 64 GB workstation whose sysconf
    shrugged was otherwise being told every model past 512 MB was too big
    for it.
    """
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        pass
    if sys.platform == "darwin":
        # Not every build of Python on a Mac has SC_PHYS_PAGES in its sysconf
        # table, and this is the number the system itself is asked for.
        try:
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], check=True,
                                 capture_output=True, text=True, timeout=5)
            return int(out.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0
    if sys.platform != "win32":
        return 0

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    try:
        status = Status()
        status.dwLength = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullTotalPhys)
    except (AttributeError, OSError, ValueError):
        pass
    return 0


def accelerator():
    """The graphics interface this machine offers, or "".

    The machine's half of the answer only. Whether a card is actually reached
    also depends on which build landed, and the program line above says that:
    a processor build ignores the card whatever is installed here. What this
    is for is the other half, which nothing else on the window says at all.
    """
    if sys.platform == "darwin":
        return ("Metal" if platform.machine().lower() in ("arm64", "aarch64")
                else "")
    return "Vulkan" if _has_vulkan() else ""


def memory_budget(memory=None):
    """What a model may weigh on this machine, or 0 when that is unknown.

    Floored rather than allowed to reach zero: on a 2 GB machine the share
    less the overhead is nothing at all, and a budget of nothing is the same
    number this returns for a machine it could not read, which would turn the
    tightest machine there is into the one where everything is offered.
    """
    memory = total_memory() if memory is None else memory
    if not memory:
        return 0
    return max(int(memory * MEMORY_SHARE) - MEMORY_OVERHEAD, MEMORY_FLOOR)


def fits(size, memory=None):
    """Whether a model of this size is worth offering on this machine."""
    budget = memory_budget(memory)
    return not budget or size <= budget


def suggested_whisper(memory=None, graphics=None):
    """The whisper model to point at here, by name.

    Three machines. One with no room, which gets the model that leaves some.
    One with a card and memory to spare, which gets the accurate model, because
    the several times the work it is per second is several times a fraction of
    a second there. Everything in between gets turbo, which is the answer
    almost every time somebody asks.

    A Vulkan or Metal loader is not proof of a fast card, so the accurate model
    waits on the memory as well: a machine with 16 GB in it and a driver
    installed is one that will not notice either way.
    """
    memory = total_memory() if memory is None else memory
    graphics = accelerator() if graphics is None else graphics
    if memory and memory < SMALL_MACHINE:
        return SMALL_MACHINE_WHISPER
    if graphics and memory >= ROOMY_MACHINE:
        return ACCURATE_WHISPER
    return SUGGESTED_WHISPER


def suggested_llm(memory=None):
    """The suggested cleanup repositories, the ones that fit here first.

    The order they are written in is the order they are worth having. What
    this changes is only which of them a machine that cannot hold the best one
    is shown first, and nothing is dropped: a model that does not fit today
    fits once something else is closed.
    """
    return sorted(SUGGESTED_LLM,
                  key=lambda repo: not fits(SUGGESTED_LLM_SIZE.get(repo, 0),
                                            memory))


def recommended(items, want="", memory=None):
    """The one row out of `items` worth pointing at here, or "".

    `want` is taken when it is on offer and fits. Without it, which is the
    cleanup list, the smallest file that does is taken: q4 is where these
    lists start, and every rung above it is roughly twice the memory and twice
    the wait for a difference neither dictation nor cleanup can see. The
    16-bit weights are left out for the same reason, twice over.
    """
    fitting = [i for i in items if fits(i.size, memory)]
    if want and any(i.name == want for i in fitting):
        return want
    usable = [i for i in fitting
              if not any(mark in i.name.lower() for mark in SIXTEEN_BIT)]
    return min(usable, key=lambda i: i.size).name if usable else ""


# --- the models -----------------------------------------------------------


def bit_depth(name):
    """The bits per weight the file name says, or 0 when it says nothing."""
    lowered = name.lower()
    for mark, bits in BIT_DEPTHS:
        if mark in lowered:
            return bits
    return 0


def whisper_family(name):
    """The model a whisper file belongs to: ggml-small.en-q5_1.bin is `small`.

    The list arrives sorted by size and nothing else, which interleaves the
    families: `large-v3-turbo-q5_0` lands between the two `medium`
    quantisations, half a screen from the turbo model it is a copy of. Grouping
    is what puts the choice between models above the choice of quantisation,
    which is the order somebody actually makes them in.
    """
    stem = name
    if stem.startswith(WHISPER_PREFIX):
        stem = stem[len(WHISPER_PREFIX):]
    if stem.endswith(WHISPER_SUFFIX):
        stem = stem[:-len(WHISPER_SUFFIX)]
    head, _, last = stem.rpartition("-")
    # q5_0, q5_1, q8_0. `turbo` is the other thing a last chunk can be, and it
    # is part of the model's name rather than a quantisation of it.
    if head and last.startswith("q") and last[1:].replace("_", "").isdigit():
        stem = head
    return stem[:-len(ENGLISH_ONLY)] if stem.endswith(ENGLISH_ONLY) else stem


def whisper_groups(items):
    """[(family, [Item])] for a whisper list: one group per model.

    Groups by how big the model gets rather than by a ladder written down
    here, so a family published next year sorts itself. Inside one, the
    multilingual files come before the English-only ones and the small
    quantisations before the large.
    """
    groups = {}
    for item in items:
        groups.setdefault(whisper_family(item.name), []).append(item)
    ordered = sorted(groups.items(),
                     key=lambda pair: (max(i.size for i in pair[1]), pair[0]))
    return [(family, sorted(files,
                            key=lambda i: (ENGLISH_ONLY in i.name, i.size)))
            for family, files in ordered]


def whisper_models(refresh=False):
    """[hub.Item] for every whisper model on offer, smallest first."""
    try:
        files = hub.files(WHISPER_MODELS_REPO, refresh=refresh)
    except hub.HubError as exc:
        raise LocalError(str(exc)) from exc
    models = [f for f in files
              if f.name.startswith(WHISPER_PREFIX) and f.name.endswith(WHISPER_SUFFIX)
              and f.size > 0]
    return sorted(models, key=lambda f: f.size)


def can_clean(repo):
    """Whether a repository could hold a model cleanup can be started on.

    By name, because the alternative is a file listing per repository and the
    list is forty of them. It catches the kinds that are never a cleanup model
    rather than the ones that are too big, which the file sizes answer exactly
    once a publisher is chosen.
    """
    lowered = repo.lower()
    return not any(mark.lower() in lowered for mark in LLM_REPO_SKIP)


def llm_repos(refresh=False):
    """Repository ids for the GGUF models on offer, suggestions first."""
    try:
        found = [r.id for r in hub.repos(author=LLM_AUTHOR, refresh=refresh)
                 if can_clean(r.id)]
    except hub.HubError:
        # A menu rather than a catalogue: with nothing to show, the suggestions
        # are still worth showing, and whatever is wrong with the network will
        # say so where it matters, when a download is asked for.
        found = []
    if not found:
        return list(SUGGESTED_LLM)
    # Gemma publishes its base models under the instruction-tuned one's name
    # with the `-it` taken out, so the two sit next to each other in the list
    # and the wrong one answers a cleanup prompt by carrying on writing the
    # transcript. Dropped only where the tuned sibling is here to drop it for.
    tuned = set(found)
    found = [r for r in found
             if not r.endswith("-GGUF")
             or r[:-len("-GGUF")] + "-it-GGUF" not in tuned]
    first = [r for r in SUGGESTED_LLM if r in found]
    return first + [r for r in found if r not in first]


def llm_quants(repo, refresh=False):
    """[hub.Item] for the model files in one GGUF repository, smallest first."""
    try:
        files = hub.files(repo, refresh=refresh)
    except hub.HubError as exc:
        raise LocalError(str(exc)) from exc
    out = []
    for item in files:
        name = item.name.rsplit("/", 1)[-1]
        if not name.endswith(".gguf") or name.startswith(GGUF_SKIP):
            continue
        # A model split across files needs all of them and a different command
        # line; anything cleanup wants fits in one.
        if "-of-000" in name or not 0 < item.size <= GGUF_MAX_BYTES:
            continue
        out.append(item)
    return sorted(out, key=lambda f: f.size)


def whisper_model_path(name):
    return MODELS_DIR / "whisper" / name


def llm_model_path(name):
    return MODELS_DIR / "llm" / name.rsplit("/", 1)[-1]


def have_model(path):
    path = pathlib.Path(path)
    return path.is_file() and path.stat().st_size > 0


def installed_whisper_models():
    return sorted(p.name for p in (MODELS_DIR / "whisper").glob("*.bin"))


def installed_llm_models():
    return sorted(p.name for p in (MODELS_DIR / "llm").glob("*.gguf"))


def delete_model(path):
    try:
        pathlib.Path(path).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise LocalError(t("Could not delete the model: {error}", error=exc)) from exc


# --- one server -----------------------------------------------------------


def _free_port():
    """A port nothing is listening on, handed straight to the server.

    Between closing this socket and the server binding it, something else could
    take it; that is why a start retries rather than trusting the number.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def _listening(port):
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def _healthy(port, path):
    """Whether the model is in memory, for a server that says so.

    Spoken over http.client rather than urllib because this never leaves the
    machine: it is the same question as _listening, one layer up.
    """
    connection = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        connection.request("GET", path)
        # 503 for as long as the model is still being read in.
        return connection.getresponse().status == 200
    except (http.client.HTTPException, OSError):
        return False
    finally:
        connection.close()


def _tail(path, lines=3):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            found = [line.strip() for line in fh if line.strip()]
    except OSError:
        return ""
    return " | ".join(found[-lines:])


def _complain(message):
    """Say it on stderr, which may be a terminal closed since. The recovery it
    is about has to go on either way."""
    try:
        print(f"dikte: {message}", file=sys.stderr)
    except (OSError, ValueError):
        pass


# --- what the server is running on ----------------------------------------

# Both programs say where the model went, and neither is asked: it is printed
# while they start and captured in the log Dikte already keeps. Reading it back
# is the only way to tell a graphics card that was asked for from one that was
# found, which is a difference the settings checkbox cannot make on its own.
Accel = collections.namedtuple("Accel", "backend device layers available")

NO_ACCEL = Accel("", "", "", ())

# ggml loads each backend from a shared object and says which; whisper then says
# whether it found a card, and llama says how many layers went onto it.
_BACKEND_LOADED = re.compile(r"^load_backend: loaded (\w+) backend", re.M)
_WHISPER_NO_GPU = "whisper_backend_init_gpu: no GPU found"
# "using" precedes the attempt to initialise the backend. A later failure
# invalidates it, even when model weights were already put on that device.
_WHISPER_ATTEMPT = re.compile(
    r"^whisper_backend_init_gpu: (using|failed to initialize) (\S+) backend",
    re.M)
_WHISPER_BUFFER = re.compile(r"^whisper_model_load:\s+(\S+) total size", re.M)
# The device listing, read for the card's name rather than for the verdict.
_WHISPER_DEVICE = re.compile(
    r"^whisper_backend_init_gpu: device (\d+): (.+?) \(type: (\d+)\)", re.M)
_LLAMA_OFFLOAD = re.compile(
    r"^load_tensors: offloaded (\d+)/(\d+) layers to GPU", re.M)
_LLAMA_BUFFER = re.compile(
    r"^load_tensors:\s+(\S+) model buffer size\s*=\s*(\d+(?:\.\d+)?) MiB",
    re.M)

# whisper names the device by its ggml handle, "Vulkan0" or "CUDA0", which says
# which slot rather than which card. Each backend prints the real name as it
# enumerates, one line further up.
_HANDLE = re.compile(r"^([A-Za-z]+?)(\d*)$")
_BARE = re.compile(r"^(?:Vulkan|CUDA|ROCm|SYCL|Metal|MTL|GPU|CPU)\d*$", re.I)
_METAL_DEVICE = re.compile(r"^ggml_metal.*picking default device: (.+)$", re.M)
# The driver in brackets after the card's own name: "(radv)", "(nvidia)". The
# name carries brackets of its own, but in capitals, so the case is what tells
# a driver tag from part of the name.
_DRIVER_TAG = re.compile(r"\s*\([a-z0-9_.\- ]+\)$")


def _backend_name(name):
    """Stable user-facing name for a backend's current log spelling."""
    return "Metal" if name.lower() in ("metal", "mtl") else name


def _enumerated(text, backend, index):
    """The name the backend printed for one of its own devices, by slot.

    Asked by backend rather than by whichever listing came first: a machine
    with both a CUDA build and a Vulkan loader prints two listings, and the
    card named in the wrong one is somebody else's card.
    """
    listings = {
        "vulkan": rf"^ggml_vulkan: {index} = (.+?) \| ",
        "cuda": rf"^\s*Device {index}: (.+?), compute capability",
        "rocm": rf"^\s*Device {index}: (.+?), compute capability",
    }
    pattern = listings.get(backend.lower())
    found = re.search(pattern, text, re.M) if pattern else None
    if found is None and backend.lower() in ("metal", "mtl"):
        found = _METAL_DEVICE.search(text)
    if found is None:
        return ""
    return _DRIVER_TAG.sub("", found.group(1).strip())


def _card_name(text, handle):
    """The card behind a ggml handle like "Vulkan0", named the way it sells.

    The backend's own enumeration is asked first because it is the only listing
    indexed the way the handle is. whisper numbers every device it can see in
    one sequence, so the Vulkan card can be its device 1 while being Vulkan0,
    and reading that row by the handle's digit names whatever else was in slot
    zero. The handle itself is never an answer: it says which slot, and a line
    reading "Vulkan, Vulkan0" tells nobody which card is doing the work.
    """
    parts = _HANDLE.match(handle or "")
    backend, index = (parts.group(1), parts.group(2) or "0") if parts else ("", "0")
    found = _enumerated(text, backend, index)
    if found:
        return found
    # Nothing enumerated: whisper's own listing is all there is, and a single
    # named device in it can only be the one that ran.
    named = [name.strip() for _slot, name, kind in _WHISPER_DEVICE.findall(text)
             if kind != "0" and name.strip() and not _BARE.match(name.strip())]
    return named[0] if len(named) == 1 else ""

# The startup chatter is the first few hundred lines; the rest of the file is a
# line per request and grows for as long as the server lives.
_LOG_HEAD = 64 << 10


def _read_accel(program, log_path):
    """What the server that wrote `log_path` is running on.

    An empty backend is a real answer rather than a failure: a whisper built by
    hand on a Mac has Metal compiled in and prints no load_backend line at all,
    and calling that "the processor" would be a confident lie about the one
    thing this is here to be honest about.
    """
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(_LOG_HEAD)
    except OSError:
        return NO_ACCEL
    # dict.fromkeys rather than a set: the order they were loaded in is the
    # order they are worth showing in, and CPU is always one of them.
    available = tuple(dict.fromkeys(
        _backend_name(name) for name in _BACKEND_LOADED.findall(text)
    ))
    cards = [name for name in available if name.upper() != "CPU"]
    if program is WHISPER:
        handle, failed = "", False
        for event, device in _WHISPER_ATTEMPT.findall(text):
            if event == "using":
                handle, failed = device, False
            elif not handle or device == handle:
                handle, failed = "", True
        if failed:
            return Accel("CPU", "", "", available)
        buffered = _WHISPER_BUFFER.search(text)
        if not handle and buffered:
            handle = buffered.group(1)
        if _WHISPER_NO_GPU in text or handle.upper().startswith("CPU"):
            return Accel("CPU", handle or "", "", available)
        if handle:
            parts = _HANDLE.match(handle)
            backend = _backend_name(parts.group(1)) if parts else ""
            # The backend as the build spells it, so "Vulkan" rather than the
            # capitalisation the handle happened to use.
            backend = next((name for name in cards
                            if name.lower() == backend.lower()), backend)
            return Accel(backend or "GPU", _card_name(text, handle), "",
                         available)
        if available and not cards:
            # Nothing but a processor backend in this build: there was nowhere
            # else the model could have gone.
            return Accel("CPU", "", "", available)
        return Accel("", "", "", available)
    found = _LLAMA_OFFLOAD.search(text)
    if found:
        layers = f"{found.group(1)}/{found.group(2)}"
        if int(found.group(1)) > 0:
            # Loaded libraries do not identify the device holding the model.
            # Host buffers such as CUDA_Host are not GPU allocations. When
            # several devices hold weights, do not pretend only one ran.
            handles = list(dict.fromkeys(
                handle for handle, size in _LLAMA_BUFFER.findall(text)
                if float(size) > 0 and _BARE.fullmatch(handle)
                and not handle.upper().startswith("CPU")))
            if len(handles) == 1:
                handle = handles[0]
                parts = _HANDLE.fullmatch(handle)
                backend = _backend_name(parts.group(1)) if parts else "GPU"
                return Accel(backend, _card_name(text, handle), layers,
                             available)
            return Accel("GPU", "", layers, available)
        return Accel("CPU", "", layers, available)
    if available and not cards:
        return Accel("CPU", "", "", available)
    return Accel("", "", "", available)


def _win_image_name(pid):
    """The full, lower-cased path of the process's executable, or ''.

    The full path rather than the base name, because the name alone is anyone's
    whisper-server.exe and this answer decides what gets killed. MAX_PATH is a
    convention rather than a limit, so the buffer grows until the query fits.
    """
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        length = 260
        while length <= 32768:
            buffer = ctypes.create_unicode_buffer(length)
            size = ctypes.c_uint32(len(buffer))
            ok = kernel32.QueryFullProcessImageNameW(
                ctypes.c_void_p(handle), 0, buffer, ctypes.byref(size))
            if ok:
                return buffer.value.lower()
            if ctypes.get_last_error() != 122:   # ERROR_INSUFFICIENT_BUFFER
                return ""
            length *= 2
        return ""
    finally:
        kernel32.CloseHandle(handle)


class Server:
    """One process, started when something needs it and stopped when nothing does.

    `build` turns the settings into a command line; everything else about
    running a server is the same for both programs.
    """

    def __init__(self, program, build, defaults):
        self.program = program
        self._build = build
        self._settings = dict(defaults)
        # Two locks on purpose. `_lock` is held for the length of a dictionary
        # lookup, so the interface can ask what is running while a model is
        # being loaded; `_starting` is held across the start itself, which can
        # take a minute and which two threads must not both do.
        self._lock = threading.Lock()
        self._starting = threading.Lock()
        self._proc = None
        self._port = 0
        self._log = ""
        self._key = None
        # What the running child settled on, read out of its log once it was
        # ready. Kept beside the process because it belongs to that process and
        # to no other: a restart on new settings may land somewhere else.
        self._accel = NO_ACCEL
        # The settings the running child was started on, which is not what
        # _settings holds: a change made while a start is in flight lands there
        # first, and reporting the new model beside the old process would name
        # a model this server is not running.
        self._live = {}
        # The copy that is running, resolved rather than configured: the
        # setting is usually empty, meaning whichever one program_path finds.
        self._binary = ""
        # The pid this instance last wrote to its pid file, so _forget never
        # removes a file some other Dikte wrote after us.
        self._pid = 0
        # The idle unload. `_idle` is the window in seconds, zero meaning the
        # model stays loaded until something else stops it; `_used` is when the
        # address was last handed out or a request last finished; `_busy` counts
        # the requests still in flight. The count is there because a file being
        # transcribed is one address lookup and then minutes of work, which to a
        # clock started at the lookup looks exactly like a model nobody wants.
        self._idle = 0.0
        self._used = 0.0
        self._busy = 0
        self._warmed_key = None
        # The settings on which the card Automatic picked could not load the
        # model, or went down with it. Starts on the same settings leave the
        # choice to whisper.cpp until they change or Dikte is restarted.
        self._card_failed = None

    # ---- settings --------------------------------------------------------

    def configure(self, **changes):
        """Apply settings. A server started on the old ones is stopped."""
        with self._lock:
            for key, value in changes.items():
                if value is not None and key in self._settings:
                    self._settings[key] = value
            stale = self._proc is not None and self._key != self._settings_key()
        if stale:
            self.stop()

    def settings(self):
        with self._lock:
            return dict(self._settings)

    def set_idle(self, seconds):
        """How long a loaded model may sit unused before the memory goes back.

        Deliberately not one of the settings above: those describe the server
        that is running, and changing one has to restart it. This describes how
        long to keep it, which the server it is applied to never needs to know.
        Zero keeps the model until something else stops it.
        """
        with self._lock:
            self._idle = max(0.0, float(seconds))

    @property
    def idle(self):
        """The window `set_idle` was last given, in seconds."""
        with self._lock:
            return self._idle

    def _settings_key(self):
        """What a running server would have to be restarted for."""
        return json.dumps(self._settings, sort_keys=True, default=str)

    # ---- process ---------------------------------------------------------

    @property
    def running(self):
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def touch(self):
        """Refresh the idle clock when the server is running."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                self._used = time.monotonic()
                return True
            return False

    def claim_warm_key(self, key):
        """Claim once-per-process prompt warm-up for `key`.

        Returns True when this caller should prefill the prompt, or False when
        the server is not running, is busy, or was already warmed for `key`.
        """
        with self._lock:
            up = self._proc is not None and self._proc.poll() is None
            if not up or self._busy > 0 or self._warmed_key == key:
                return False
            self._warmed_key = key
            self._used = time.monotonic()
            return True

    def clear_warm_key(self, key):
        """Release a claimed warm-up key if it is still the active one."""
        with self._lock:
            if self._warmed_key == key:
                self._warmed_key = None

    def base_url(self):
        with self._lock:
            return f"http://{HOST}:{self._port}/v1" if self._port else ""

    def state(self):
        """A snapshot of what this server is doing, for something to show.

        Taken under the short lock rather than the start one, so the interface
        is answered at once even while a model is being read in. Plain types
        throughout, because this travels over the socket to the command line.
        """
        with self._lock:
            up = self._proc is not None and self._proc.poll() is None
            accel = self._accel if up else NO_ACCEL
            # What it is running, when it is running; what it would run
            # otherwise. The two differ for as long as a change waits for the
            # restart that will pick it up.
            settings = self._live if up else self._settings
            return {
                "running": up,
                "pid": self._proc.pid if up else 0,
                "port": self._port if up else 0,
                "model": settings.get("model", ""),
                "gpu_wanted": bool(settings.get("gpu")),
                "backend": accel.backend,
                "device": accel.device,
                "layers": accel.layers,
                "available": list(accel.available),
                "binary": self._binary if up else "",
                "downloaded": bool(up and is_downloaded(self._binary)),
            }

    def error(self):
        """The last thing the server printed, for a failure after it started."""
        with self._lock:
            log = self._log
        return _tail(log) if log else ""

    def serve(self):
        """The base URL of a server that is up and running the current settings."""
        ready = self._current_url()
        if ready:
            return ready
        with self._starting:
            # Somebody may have started it while this thread waited its turn.
            ready = self._current_url()
            if ready:
                return ready
            with self._lock:
                died = self._proc is not None and self._proc.poll() is not None
                if died:
                    # Nobody stopped it, it died. A full card can do that on
                    # the first request, and the retry must not meet it again.
                    self._card_failed = self._live
                    last = _tail(self._log)
            # _stop_now rather than stop(): this thread already holds
            # _starting, and the public stop() waits for it.
            self._stop_now()
            if died:
                _complain(f"{self.program.name}: the server died: {last}")
            with self._lock:
                settings, key = dict(self._settings), self._settings_key()
            wanted = settings
            if settings.get("device") == "auto" and settings == self._card_failed:
                wanted = dict(settings, device="default")
            proc, port, log, accel = self._launch(wanted)
            with self._lock:
                self._proc, self._port, self._log, self._key = proc, port, log, key
                self._accel, self._live = accel, settings
                self._warmed_key = None
                self._binary = program_path(self.program,
                                            settings.get("binary", ""))
                # Only the clock. The count is not this launch's to reset: a
                # caller that took a hold and then asked for the address, which
                # is what the local cleanup does, would have it wiped here and
                # spend the whole request unprotected.
                self._used = time.monotonic()
            threading.Thread(target=self._watch, args=(proc,), daemon=True).start()
            return self.base_url()

    def _current_url(self):
        """The address of a server running the current settings, or "".

        Asking counts as using it. Everything that asks is about to send a
        request, and the idle watcher reads the same clock, so the stamp has to
        be set here rather than where the answer comes back.
        """
        with self._lock:
            up = self._proc is not None and self._proc.poll() is None
            if not (up and self._key == self._settings_key()):
                return ""
            self._used = time.monotonic()
            return f"http://{HOST}:{self._port}/v1"

    @contextlib.contextmanager
    def busy(self):
        """Hold the model for the length of one request.

        A dictation is over a second after the address was handed out, but a
        file is minutes of it, and an hour of meeting is longer still. Without
        the count the watcher would unload the model out from under the request
        that started it.
        """
        with self._lock:
            self._busy += 1
        try:
            yield
        finally:
            with self._lock:
                # Nothing else moves the count, so every hold that was taken is
                # given back here and it stays balanced across a restart. A hold
                # outliving the server it was taken against only keeps the next
                # one loaded a moment longer, which is the safe way round.
                self._busy -= 1
                self._used = time.monotonic()

    def _idle_now(self, proc):
        """Whether `proc` is still ours and has been sitting unused long enough."""
        with self._lock:
            if self._proc is not proc or not self._idle or self._busy:
                return False
            return time.monotonic() - self._used >= self._idle

    def _watch(self, proc):
        """Give the memory back when nothing has asked anything for a while.

        One thread per launch, holding the process it was started for, so that a
        server stopped and started again is watched by the new thread alone and
        this one leaves on the first pass that finds its own process gone.

        Started whatever the window is, zero included: turning the unload on in
        Settings has to reach a model that is already loaded, and a thread that
        wakes every few seconds to read one number is cheaper than the machinery
        for starting one later.
        """
        while True:
            time.sleep(IDLE_CHECK_SECONDS)
            with self._lock:
                if self._proc is not proc:
                    return           # stopped, or replaced by a later launch
            if not self._idle_now(proc):
                continue
            with self._starting:
                # Asked once more under the lock a start has to take. An address
                # handed out while this thread waited its turn stamps _used, and
                # the request behind it must not arrive at a server killed here.
                if self._idle_now(proc):
                    self._stop_now()
                    return

    def _launch(self, settings):
        args = self._build(settings)        # raises LocalError when unusable
        context = {}
        if self.program == WHISPER and managed_vulkan_in_use(args[0]):
            args = list(args)
            # Resolve relative inputs before changing the child's directory;
            # never chdir the application or alter custom/system/llama runs.
            args[0] = str(pathlib.Path(args[0]).resolve())
            model_index = args.index("-m") + 1
            args[model_index] = str(pathlib.Path(args[model_index]).resolve())
            context["cwd"] = str(pathlib.Path(args[0]).parent)
        picked = settings.get("device") == "auto" and "-dev" in args
        last = ""
        for _ in range(3):
            port = _free_port()
            log = DATA_DIR / f"{self.program.name}-server.log"
            try:
                log.parent.mkdir(parents=True, exist_ok=True)
                sink = open(log, "wb")
            except OSError as exc:
                raise LocalError(t("Could not start {name}: {error}",
                                   name=self.program.name, error=exc)) from exc
            try:
                with sink:
                    proc = subprocess.Popen(
                        args + ["--host", HOST, "--port", str(port)],
                        stdout=sink, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        # No console window of its own on Windows.
                        creationflags=paths.NO_WINDOW,
                        **context,
                    )
            except OSError as exc:
                raise LocalError(t("Could not start {name}: {error}",
                                   name=self.program.name, error=exc)) from exc

            # Written before it is ready rather than after, so that a kill
            # during the model load leaves something for the sweep to find.
            self._remember(proc.pid)
            began = time.monotonic()
            try:
                reason, listened = self._wait_ready(proc, port)
            except BaseException:
                # Whatever went wrong while waiting, the process is ours and
                # nothing else is left holding a reference to it. Leaving it
                # running would leak a loaded model with nobody to ask it
                # anything, which is the whole failure this class is careful
                # about elsewhere.
                self._kill(proc)
                self._forget()
                raise
            if reason == "ready":
                # Read now rather than on demand: the startup lines are at the
                # head of a file a long-lived server keeps appending to.
                return proc, port, str(log), _read_accel(self.program, log)
            last = _tail(log)
            self._forget()
            if picked:
                # Its memory may be too small for the model or already taken.
                # Remembered only once the default has worked, since a broken
                # model file fails on every device.
                _complain(f"{self.program.name}: the dedicated graphics card did not "
                          f"take the model, trying the default device: {last}")
                started = self._launch(dict(settings, device="default"))
                self._card_failed = settings
                return started
            # Losing the port between the probe and the bind is the one
            # failure another port fixes, and it has a shape rather than a
            # message: the child died at once without the port ever having
            # answered as its own. Grepping the log for "bind" would tie this
            # to one program's wording in one language.
            early = time.monotonic() - began < EARLY_EXIT_WINDOW
            if reason != "exited" or listened or not early:
                break
        raise LocalError(t("{name} did not start: {error}",
                           name=self.program.binary, error=last or t("no output")))

    def _wait_ready(self, proc, port):
        """("ready" | "exited" | "timeout", whether the port answered as ours).

        whisper binds after the model is loaded, so the open port is the
        answer; llama binds first and answers /health with 503 until it is
        ready. For the health-less case the open port alone is not proof: a
        child that lost the bind race exits at once while the winner keeps the
        port open, so "ready" also wants our child alive a beat after the port
        was first seen open.
        """
        deadline = time.monotonic() + STARTUP_TIMEOUT
        seen_open = False
        listened = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return "exited", listened
            if seen_open:
                # Port open on the last pass and our child still alive now:
                # an imposter's port would have left our child dead by here.
                return "ready", True
            if _listening(port):
                if self.program.health:
                    # llama did the binding itself, so the port is its.
                    listened = True
                    if _healthy(port, self.program.health):
                        return "ready", True
                else:
                    seen_open = True
            time.sleep(0.1)
        self._kill(proc)
        return "timeout", listened

    @staticmethod
    def _kill(proc, gently=False):
        """Stop a process of ours, and wait for it rather than assume."""
        if proc is None or proc.poll() is not None:
            return
        if gently:
            proc.terminate()
            try:
                proc.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def unload(self):
        """Stop the server unless it is in the middle of something.

        The same rule the idle watcher goes by, taken by hand from the menu, and
        it says no for the same reason: the memory is worth having back, but not
        at the price of the dictation waiting on it. A model still being read in
        counts as in the middle of something too, and that is why the lock is
        asked for rather than waited on: this runs on the interface's own
        thread, and a start holds _starting for as long as the load takes, which
        for a large model on a cold cache is most of a minute. True when nothing
        is loaded any more, either way.
        """
        if not self._starting.acquire(blocking=False):
            return False
        try:
            with self._lock:
                if self._proc is None:
                    return True
                if self._busy:
                    return False
            self._stop_now()
            return True
        finally:
            self._starting.release()

    def stop(self):
        # Taking _starting means a stop cannot slide past a launch in flight:
        # serve() finishes registering its child first, and the child is then
        # killed here rather than surviving the shutdown unowned.
        with self._starting:
            self._stop_now()

    def _stop_now(self):
        """stop() for a thread that already holds _starting."""
        with self._lock:
            proc, self._proc = self._proc, None
            self._port, self._log, self._key = 0, "", None
            self._accel, self._live = NO_ACCEL, {}
            self._binary = ""
            self._warmed_key = None
        self._kill(proc, gently=True)
        if proc is not None:
            self._forget()

    # ---- servers a killed Dikte left behind -------------------------------

    def _pid_file(self):
        return DATA_DIR / f"{self.program.name}-server.pid"

    def _remember(self, pid):
        with self._lock:
            self._pid = pid
        try:
            path = self._pid_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(str(pid))
        except OSError:
            pass      # the sweep is a safety net, not something to fail a run over

    def _forget(self, pid=None):
        """Remove the pid file, but only while it still holds our own pid.

        Another Dikte started after us writes its pid over ours, and removing
        that file would hide its server from every future sweep.
        """
        if pid is None:
            with self._lock:
                pid = self._pid
        try:
            if int(self._pid_file().read_text().strip()) == pid:
                self._pid_file().unlink()
        except (OSError, ValueError):
            pass

    def _is_ours(self, pid):
        """True: still our server. False: definitely not. None: cannot tell now.

        Asked because pids are handed out again: by the time anyone looks, the
        number could belong to something else entirely, and killing it would be
        a good deal worse than the leak being cleaned up. The tri-state matters
        for the pid file: a definitive "not ours" means the file is stale and
        safe to drop, while "cannot tell" means it has to stay so a later start
        can ask again.

        On Linux the program name alone could be somebody else's copy; the name
        together with Dikte's own data directory on the command line could not.
        Windows offers no command line to read, so the executable's full path
        is the answer there: under our bin directory, or exactly the binary the
        settings point this server at. Never the base name alone, which is
        anyone's whisper-server.exe.
        """
        if sys.platform == "win32":
            path = _win_image_name(pid)
            if not path:
                # OpenProcess said nothing: the process may be gone or merely
                # unreadable from here, and the difference decides whether the
                # pid file may be dropped, so no verdict rather than a wrong one.
                return None
            path = os.path.normcase(path)
            if path.startswith(os.path.normcase(str(BIN_DIR)) + os.sep):
                return True
            with self._lock:
                custom = self._settings.get("binary", "")
            configured = program_path(self.program, custom)
            if configured:
                resolved = os.path.normcase(str(pathlib.Path(configured).resolve()))
                if path == resolved:
                    return True
            return False
        try:
            blob = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            return False          # the process is definitively gone
        except OSError:
            return None           # /proc would not answer just now
        return (self.program.binary.encode() in blob
                and str(DATA_DIR).encode() in blob)

    def sweep(self):
        """Kill a server a previous Dikte left behind. True when one was found.

        stop() and atexit cover every exit that gets to run code. A SIGKILL does
        not, and neither does a session torn down from under it, and the server
        would then sit there holding the model with nothing left alive to ask it
        anything.
        """
        try:
            pid = int(self._pid_file().read_text().strip())
        except (OSError, ValueError):
            return False
        owned = self._is_ours(pid)
        if owned is None:
            # Could not be verified rather than known stale: the file stays,
            # so the next start asks again instead of losing track of a server
            # that may still be holding a model.
            return False
        if not owned:
            self._forget(pid)
            return False
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            self._forget(pid)
            return False
        self._forget(pid)
        return True


# --- the two of them ------------------------------------------------------


def _whisper_args(settings):
    binary = program_path(WHISPER, settings["binary"])
    if not binary:
        command = install_command(WHISPER)
        if command and settings["binary"]:
            # The path in the settings wins over whatever gets installed.
            raise LocalError(t("Custom program unavailable: {path}",
                               path=settings["binary"]))
        if command:
            raise LocalError(t("whisper.cpp is not installed. Install it with: "
                               "{command}", command=command))
        raise LocalError(t("whisper.cpp is not installed. Settings → API and "
                           "models → Download."))
    model = whisper_model_path(settings["model"])
    if not settings["model"] or not have_model(model):
        raise LocalError(t("No whisper model has been downloaded yet. "
                           "Settings → API and models → Download."))
    args = [
        binary, "-m", str(model),
        "--inference-path", INFERENCE_PATH,
        # Whatever language the request does not name. api.py leaves the field
        # out when the language is "auto", and the server's own language is
        # set here: "auto" makes whisper.cpp detect what it hears.
        "-l", "auto",
        # Stock phrases invented for near-silence come from non-speech tokens,
        # and verbose_json otherwise pays for a language probability sweep
        # nobody asked for. A request that wants the detected language switches
        # that back on per request.
        "-sns", "-nlp",
    ]
    if int(settings["threads"]) > 0:
        args += ["-t", str(int(settings["threads"]))]
    selection = settings.get("device", "auto")
    if not settings["gpu"] or selection == "cpu":
        args.append("-ng")
    elif selection == "auto":
        device = _dedicated_card(binary)
        if device is not None:
            args += ["-dev", str(device.backend_index)]
    elif selection != "default":    # Server's own fallback: no -dev at all
        if isinstance(selection, int):
            raise LocalError(t(
                "The saved processing device is invalid. Choose a device in Settings."
            ))
        else:
            if not managed_vulkan_in_use(binary):
                raise LocalError(t(
                    "A specific graphics card can only be selected with "
                    "Dikte's managed Vulkan program. Choose Automatic or "
                    "Processor in Settings."
                ))
            device = next(
                (candidate for candidate in managed_vulkan_devices(binary)
                 if candidate.identifier == selection),
                None,
            )
            if device is None:
                raise LocalError(t(
                    "The selected graphics card is not available. "
                    "Choose another processing device in Settings."
                ))
            backend_index = device.backend_index
        if backend_index >= 0:
            args += ["-dev", str(backend_index)]
    return args


def _llm_args(settings):
    binary = program_path(LLAMA, settings["binary"])
    if not binary:
        raise LocalError(t("llama.cpp is not installed. Settings → API and "
                           "models → Download."))
    model = llm_model_path(settings["model"])
    if not settings["model"] or not have_model(model):
        raise LocalError(t("No local cleanup model has been downloaded yet. "
                           "Settings → API and models → Download."))
    args = [binary, "-m", str(model), "-c", str(int(settings["context"]))]
    # All of them, or as many as fit: llama.cpp stops offloading when the card
    # is full rather than failing, and a build with no GPU backend ignores it.
    args += ["-ngl", "99" if settings["gpu"] else "0"]
    if not settings["gpu"]:
        # No layers is not the same as no card: a GPU build still opens it and
        # keeps buffers there, which is memory the user asked to have back.
        args += ["-dev", "none"]
    if int(settings["threads"]) > 0:
        args += ["-t", str(int(settings["threads"]))]
    return args


whisper = Server(WHISPER, _whisper_args, {
    "model": "",
    "threads": 0,
    "gpu": True,
    "device": "auto",
    "binary": "",
})

llm = Server(LLAMA, _llm_args, {
    "model": "",
    "threads": 0,
    "gpu": True,
    "binary": "",
    # A dictation and its prompt are short. This is sized for the longest
    # cleanup block rather than for a conversation, and it is what the model
    # costs in memory beyond its own weights.
    "context": 8192,
})

SERVERS = (whisper, llm)


def sweep():
    """Clean up after a Dikte that was killed outright. True when one was found."""
    return any([server.sweep() for server in SERVERS])


def state():
    """What each local server is doing, keyed by program name."""
    return {server.program.name: server.state() for server in SERVERS}


def is_downloaded(path):
    """Whether `path` is a copy Dikte fetched rather than one the system has."""
    return bool(path) and _under(path, BIN_DIR)


def server_log(program):
    """Where this program's server writes, which outlives the process."""
    return DATA_DIR / f"{program.name}-server.log"


def last_accel(program):
    """What the last server for `program` ran on, from the log it left behind.

    For a command line asking with nothing running: the log outlives the process
    and is the only account of the last start there is.
    """
    return _read_accel(program, server_log(program))


def accel_kind(state):
    """"off" | "gpu" | "cpu" | "unknown", for a state() or an Accel.

    A tag rather than a sentence, because the two places that show this write
    their own: the command line answers in English and the settings window in
    whatever language it was opened in.
    """
    if isinstance(state, Accel):
        state = {"running": True, "backend": state.backend}
    if not state.get("running"):
        return "off"
    backend = state.get("backend") or ""
    if not backend:
        return "unknown"
    return "cpu" if backend.upper() == "CPU" else "gpu"


def accel_detail(state):
    """The backend, the card and the layers, joined, or "" when none were said.

    Names as the server printed them: "CUDA", "Vulkan", the card's own model
    name. Translating those would be inventing hardware nobody sells.
    """
    if isinstance(state, Accel):
        state = state._asdict()
    parts = [state.get("backend") or "", state.get("device") or ""]
    if state.get("layers"):
        parts.append(f"{state['layers']} layers")
    # A whisper on the processor prints "CPU" as its device too, and saying it
    # twice reads like two different things.
    seen, out = set(), []
    for part in parts:
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return ", ".join(out)


def cpu_only_loaded(state):
    """Whether CPU is the only backend the log says was loaded.

    A missing GPU backend and one that failed to load look the same here.
    This cannot establish which backends the binary was built to support.
    """
    if isinstance(state, Accel):
        state = state._asdict()
    available = [name.upper() for name in (state.get("available") or [])]
    return available == ["CPU"]


def stop_all():
    for server in SERVERS:
        server.stop()


# Dikte stops the servers itself on quit and on restart; this catches the paths
# that skip that, such as an unhandled exception on the way out.
atexit.register(stop_all)
