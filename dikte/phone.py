"""These settings, packed into a link the Android app imports.

The phone has no local model and no agent CLI, and it sends audio only to an
endpoint that takes it as multipart. Whatever cannot be carried over for one of
those reasons is left out rather than guessed at, and the phone keeps what it
already had for that step; `notes()` says which things those were.

The link carries API keys. It is meant to be shown as a QR code on this screen
and scanned from the phone, and the phone asks before it changes anything.
"""

import base64
import json
import urllib.parse
import zlib

from . import cleanup

SCHEME = "dikte://import#"
LANGUAGES = ("auto", "tr", "en")
# Gateways the phone has a name for. Every other preset goes over as a custom
# server at the preset's address, which is the same request.
NAMED = {"groq": "GROQ"}
# What a QR code at the lowest error correction holds, less a margin. A link
# longer than this goes without the dictionary rather than not at all.
QR_LIMIT = 2800
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def _local(url):
    """An address only this machine answers, which the phone cannot reach."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in LOCAL_HOSTS or host.startswith("127.")


def _step(provider, url, key, model, key_optional=False):
    # A step without an address, or without the key its service requires,
    # would replace a phone setting that works with one that cannot.
    if not url or _local(url) or (not key and not key_optional):
        return None
    return {"p": provider, "u": url, "k": key, "m": model}


def _custom(target, role):
    """A Custom server target as the phone stores it, or None."""
    # Google AI Studio takes audio only inside a chat message and AssemblyAI on
    # a path of its own, neither of which the phone sends.
    if role == "transcribe" and target.preset in ("gemini", "assemblyai"):
        return None
    named = NAMED.get(target.preset)
    return _step(named or "CUSTOM", target.base_url, target.api_key, target.model,
                 key_optional=target.preset == "other")


def transcription(conf):
    name = conf["transcribe_provider"]
    if name == "custom":
        return _custom(conf.custom_target("transcribe"), "transcribe")
    if name not in ("openrouter", "openai"):
        return None
    target = conf.transcribe_target()
    step = _step(name.upper(), target.base_url, target.api_key, target.model)
    if step and name == "openrouter":
        # Always sent, so a phone with an old backup model loses it when
        # this machine has none.
        backup = conf.transcribe_backup()
        step["b"] = backup.model if backup else ""
    return step


def cleaning(conf):
    name = cleanup.provider(conf)
    if name == "custom":
        return _custom(conf.custom_target("cleanup"), "cleanup")
    if name == "openrouter":
        return _step("OPENROUTER", conf["openrouter_base_url"].strip(),
                     conf.openrouter_key(), conf["cleanup_model"])
    return None


def payload(conf, dictionary=True):
    data = {"v": 1, "ce": bool(conf["cleanup_enabled"])}
    step = transcription(conf)
    if step:
        data["t"] = step
    step = cleaning(conf)
    if step:
        data["c"] = step
    if conf["language"] in LANGUAGES:
        data["l"] = conf["language"]
    if dictionary:
        data["d"] = conf.dictionary_hint()
    return data


def encode(data):
    """Compressed before it is encoded: a QR code holds less than three
    kilobytes, and the keys and the dictionary are what would fill it."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = zlib.compress(raw, 9)
    return SCHEME + "z" + base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


def link(conf):
    """The link, and whether the dictionary had to be left out to fit."""
    full = encode(payload(conf))
    if len(full) <= QR_LIMIT:
        return full, False
    return encode(payload(conf, dictionary=False)), True


def notes(conf):
    """What the phone will not take over, one English sentence each."""
    out = []
    if transcription(conf) is None:
        out.append("The phone cannot use this machine's transcription setting; it keeps its own.")
    if conf["cleanup_enabled"] and cleaning(conf) is None:
        out.append("The phone cannot use this machine's cleanup setting; it keeps its own.")
    if conf["language"] not in LANGUAGES:
        out.append("The phone knows only Turkish and English; it keeps its own language.")
    return out
