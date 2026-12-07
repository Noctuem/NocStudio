"""Voice notes: the user speaks a note on a mark, and the words are written into the note.

The sound is kept at once, beside the batch's marks; turning it into words comes after and may fail without
losing it. Two ways to get the words, set in [voice] of studio.toml or studio.local.toml beside ui.json (this
copy of the tool's own home, as for [push]):

    [voice]
    backend = "auto"                # "http", "local", "auto" (http when url is set, else local) or "off"
    url = "http://speech:9881"      # http: a service that takes POST <url>/api/transcribe, multipart "file",
                                    #   and answers JSON with "text"; STUDIO_VOICE_URL sets it too
    model = "small"                 # local: a faster-whisper model, on this machine
    device = "auto"                 # local: "cuda", "cpu" or "auto" (cuda when it loads, else cpu)
    language = "en"                 # "" lets the model tell
    timeout_seconds = 120

http needs only the standard library, so it runs in the server's plain Python container. local needs the
faster-whisper package, which is looked for only when it is asked for: a machine without it says so, and
nothing else here needs it. With "auto" and both set up, local is tried when the service does not answer.
"""
from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import store
from .store import StudioError, tomllib

OPENER = urllib.request.urlopen  # every request goes through it: the self-test puts its own here
LOCAL = None  # the self-test puts a function here in place of faster-whisper: (path, cfg) -> text
TYPES = {".weba": "audio/webm", ".webm": "audio/webm", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac",
         ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
_model: dict = {}  # the loaded faster-whisper model, kept warm: {"key": (model, device), "it": the model}
_lock = threading.Lock()  # one decode at a time


class VoiceError(StudioError):
    pass


def settings() -> dict:
    raw: dict = {}
    for name in ("studio.toml", "studio.local.toml"):
        path = Path(store.PREFS).with_name(name)
        if tomllib is None or not path.is_file():
            continue
        try:
            with open(path, "rb") as fh:
                got = tomllib.load(fh).get("voice")
        except (OSError, ValueError):
            continue
        if isinstance(got, dict):
            raw.update(got)
    backend = str(raw.get("backend") or "auto").lower()
    if backend not in ("auto", "http", "local", "off"):
        backend = "auto"
    try:
        timeout = min(600, max(5, int(raw.get("timeout_seconds") or 120)))
    except (TypeError, ValueError):
        timeout = 120
    url = str(os.environ.get("STUDIO_VOICE_URL") or raw.get("url") or "").strip().rstrip("/")
    return {"backend": backend, "url": url, "model": str(raw.get("model") or "small"), "device": str(raw.get("device") or "auto").lower(),
            "language": str(raw.get("language") if "language" in raw else "en"), "timeout": timeout}


def has_local() -> bool:
    if LOCAL:
        return True
    import importlib.util
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        return False


def ways(cfg: dict | None = None) -> list[str]:
    """The ways the words can be had here, in the order they are tried."""
    cfg = cfg or settings()
    if cfg["backend"] == "off":
        return []
    if cfg["backend"] == "http":
        return ["http"] if cfg["url"] else []
    if cfg["backend"] == "local":
        return ["local"] if has_local() else []
    return (["http"] if cfg["url"] else []) + (["local"] if has_local() else [])


def status() -> dict:
    got = ways()
    return {"ok": bool(got), "backend": got[0] if got else ""}


# ------------------------------------------------------------------------------ the two ways
def _multipart(path: Path, fields: dict) -> tuple[bytes, str]:
    mark = "studio" + uuid.uuid4().hex
    out = []
    for key, value in fields.items():
        out.append(f'--{mark}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    kind = TYPES.get(path.suffix.lower(), "application/octet-stream")
    out.append(f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\nContent-Type: {kind}\r\n\r\n'.encode("utf-8"))
    out.append(path.read_bytes())
    out.append(f"\r\n--{mark}--\r\n".encode("ascii"))
    return b"".join(out), f"multipart/form-data; boundary={mark}"


def _json(req, timeout: float) -> tuple[int, dict]:
    try:
        with OPENER(req, timeout=timeout) as res:
            code, raw = int(getattr(res, "status", 0) or res.getcode()), res.read()
    except urllib.error.HTTPError as err:
        code, raw = int(err.code), err.read()
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        data = {}
    return code, data if isinstance(data, dict) else {}


def _http(path: Path, cfg: dict) -> str:
    import time
    fields = {"language": cfg["language"]} if cfg["language"] else {}
    body, kind = _multipart(path, fields)
    req = urllib.request.Request(cfg["url"] + "/api/transcribe", data=body, headers={"Content-Type": kind, "User-Agent": "NocStudio-voice/1"}, method="POST")
    try:
        code, data = _json(req, cfg["timeout"])
        until = time.monotonic() + cfg["timeout"]
        while code == 202 and data.get("poll"):  # long audio: the service works on it and is asked until it is done
            if time.monotonic() > until:
                raise VoiceError("the transcription took too long")
            time.sleep(1)
            code, job = _json(urllib.request.Request(cfg["url"] + str(data["poll"]), headers={"User-Agent": "NocStudio-voice/1"}), 15)
            if job.get("status") == "done":
                code, data = 200, job.get("result") or {}
            elif job.get("status") in ("failed", "error"):
                raise VoiceError(str(job.get("detail") or "the transcription failed"))
            else:
                code = 202
    except OSError as err:
        raise VoiceError(f"the transcription service did not answer ({getattr(err, 'reason', '') or err})") from err
    if code != 200 or not isinstance(data.get("text"), str):
        raise VoiceError(str(data.get("detail") or data.get("error") or f"the transcription service answered {code}"))
    return data["text"].strip()


def _load(cfg: dict):
    from faster_whisper import WhisperModel  # looked for only here: the rest of the tool is standard library alone
    key = (cfg["model"], cfg["device"])
    if _model.get("key") == key:
        return _model["it"]
    tries = {"cuda": [("cuda", "float16")], "cpu": [("cpu", "int8")]}.get(cfg["device"], [("cuda", "float16"), ("cpu", "int8")])
    last = None
    for device, compute in tries:
        try:
            it = WhisperModel(cfg["model"], device=device, compute_type=compute)
            _model.update(key=key, it=it, device=device)
            return it
        except Exception as err:  # noqa: BLE001 - no CUDA here, or no such model: the next way, or the error
            last = err
    raise VoiceError(f"faster-whisper did not load {cfg['model']}: {last}")


def _local(path: Path, cfg: dict) -> str:
    if LOCAL:
        return str(LOCAL(path, cfg)).strip()
    try:
        with _lock:
            model = _load(cfg)
            try:
                segments, _ = model.transcribe(str(path), language=cfg["language"] or None, vad_filter=True, beam_size=5)
                return " ".join(s.text.strip() for s in segments).strip()
            except RuntimeError:
                if _model.get("device") != "cuda" or cfg["device"] == "cuda":
                    raise
                # the CUDA libraries are not all here: it shows on the first decode. This machine's own processor, then
                _model.clear()
                model = _load(dict(cfg, device="cpu"))
                _model["key"] = (cfg["model"], cfg["device"])
                segments, _ = model.transcribe(str(path), language=cfg["language"] or None, vad_filter=True, beam_size=5)
                return " ".join(s.text.strip() for s in segments).strip()
    except VoiceError:
        raise
    except ImportError as err:
        raise VoiceError("faster-whisper is not installed here") from err
    except Exception as err:  # noqa: BLE001 - a file it cannot read, a model that fails
        raise VoiceError(f"faster-whisper failed: {err}") from err


def transcribe(path) -> dict:
    """The words in one recording: {"text", "backend"}. Raises VoiceError with a short reason."""
    path, cfg = Path(path), settings()
    if not path.is_file() or not path.stat().st_size:
        raise VoiceError("there is no recording to transcribe")
    got, last = ways(cfg), None
    if not got:
        raise VoiceError("no transcription is set up here")
    for way in got:
        try:
            return {"text": (_http if way == "http" else _local)(path, cfg), "backend": way}
        except VoiceError as err:
            last = err
    raise last


def warm() -> None:
    """Get ready while the user is still speaking: load the local model, or wake the service."""
    cfg = settings()
    got = ways(cfg)
    if not got:
        return

    def run():
        try:
            if got[0] == "http":
                OPENER(urllib.request.Request(cfg["url"] + "/api/health", headers={"User-Agent": "NocStudio-voice/1"}), timeout=5).close()
            elif not LOCAL:
                with _lock:
                    _load(cfg)
        except Exception:  # noqa: BLE001 - only a head start
            pass
    threading.Thread(target=run, daemon=True, name="studio-voice-warm").start()
