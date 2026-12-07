"""The web server. Standard library only; listens on this machine alone unless told the names it may answer to."""
from __future__ import annotations

import json
import mimetypes
import re
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from .store import Studio, StudioError, slugify, tomllib

WEB = Path(__file__).resolve().parent.parent / "web"
TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".html": "text/html; charset=utf-8", ".json": "application/json", ".md": "text/markdown; charset=utf-8",
         ".txt": "text/plain; charset=utf-8", ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
         ".wav": "audio/wav", ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".flac": "audio/flac",
         ".m4a": "audio/mp4", ".aac": "audio/aac", ".opus": "audio/ogg", ".oga": "audio/ogg", ".weba": "audio/webm",
         ".webmanifest": "application/manifest+json",
         ".mp4": "video/mp4", ".webm": "video/webm", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml"}
MAX_BODY = 2 * 1024 * 1024
LOCK = threading.Lock()  # one writer at a time; the files are the database


def split_q(path: str) -> dict:
    return parse_qs(urlsplit(path).query)


LAUNCH_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]| (?=[^ ])){0,47}")  # Ignition 0.7.0 takes single spaces inside


def launch_info(studio: Studio, url: str) -> dict | None:
    """Where the page asks for a remote Claude session on the PC (an Ignition launcher, `[serve] launch` on a
    server copy), and the project folder it names. The folder is the PC's, from studio.toml itself: a server
    copy's own studio.local.toml clears project_repo."""
    if not url or not studio.config.get("site"):
        return None
    try:
        with open(studio.home / "studio.toml", "rb") as fh:
            raw = tomllib.load(fh) if tomllib else {}
            repo = str(raw.get("project_repo") or raw.get("game_repo") or "")  # game_repo: a home not yet migrated
    except (OSError, ValueError):
        repo = ""
    name = PureWindowsPath(repo.replace("/", "\\")).name if repo else ""
    if not name:
        return None
    ok = bool(LAUNCH_NAME.fullmatch(name))
    return {"url": url if url.endswith("/") else url + "/", "folder": name, "repo": "p:" + name if ok else "",
            "why": "" if ok else f"The launcher takes folder names of letters, digits, dots, dashes, underscores and single spaces; “{name}” has something else in it."}


def manifest(up: str) -> dict:
    """What a phone installs as the NocStudio app. `up` is the way from web/ to the page the app opens at: the
    menu when several Studios are served, so the app is one and the same from the menu and from any project."""
    return {"name": "NocStudio", "short_name": "NocStudio", "start_url": up, "scope": up, "display": "standalone",
            "background_color": "#09090b", "theme_color": "#09090b",
            "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}


def make_handler(home: Path, allowed_hosts: set[str], quiet: bool = False, hub: str = "", seen=None, launch: str = "",
                 watch: "Watch | None" = None):
    """`hub` is the Studio app's menu, when this Studio was started from it; `seen` is called on every request.
    `launch` is where a server copy's page asks for a remote Claude session on the PC (see launch_info).
    `watch` hands the page what is new in Needs you, for a desktop notification; with none, the page sends none."""
    class Handler(BaseHTTPRequestHandler):
        server_version = "Studio/0.1"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet: one line per write, none per read
            if self.command != "GET" and not quiet:
                sys.stderr.write("  %s %s\n" % (self.command, self.path))

        # ------------------------------------------------------------ helpers
        def studio(self) -> Studio:
            return Studio(home)  # read fresh: Claude Code edits these files while the page is open

        def send_json(self, data, status=200, ctype="application/json; charset=utf-8"):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def fail(self, status, message):
            self.send_json({"error": message}, status)

        def send_file(self, path: Path):
            try:
                size = path.stat().st_size
            except OSError:
                return self.fail(404, "no such file")
            ctype = TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            worker = path.name == "sw.js" and path.parent == WEB  # the push worker: its scope is the page above web/
            start, end, status = 0, size - 1, 200
            rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "") or "")
            if rng and size:
                a, b = rng.groups()
                if a == "" and b:
                    start = max(0, size - int(b))
                elif a:
                    start = int(a)
                    end = min(int(b), size - 1) if b else size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "no-cache")
            if worker:
                self.send_header("Service-Worker-Allowed", "../")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(path, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(65536, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    left -= len(chunk)

        def upload(self, most: int) -> bytes:
            """A file the page sends as it is (a recording): all of it, up to `most` bytes."""
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                raise StudioError("send the file with its length")
            if int(length) > most:
                self.close_connection = True  # what was sent is not read
                raise StudioError(f"the file is over {most // (1024 * 1024)} MB")
            return self.rfile.read(int(length))

        def under(self, root: Path, rel: str) -> Path | None:
            root = root.resolve()
            path = (root / rel).resolve()
            return path if path.is_relative_to(root) and path.is_file() else None

        def guard(self) -> bool:
            """Refuse anything that is not this machine talking to itself."""
            if seen:
                seen()
            host = (self.headers.get("Host") or "").lower()
            if host not in allowed_hosts:
                self.fail(403, "this server answers only on its own address")
                return False
            if self.command != "GET" and self.command != "HEAD":
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc.lower() not in allowed_hosts:
                    self.fail(403, "cross-site request refused")
                    return False
                # JSON, or a file sent with the page's own header: a plain form from another site can send neither
                if "application/json" not in (self.headers.get("Content-Type") or "") and not self.headers.get("X-Studio-File"):
                    self.fail(415, "send JSON")
                    return False
            return True

        def body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise StudioError("request too large")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError) as err:
                raise StudioError(f"bad JSON: {err}") from err
            if not isinstance(data, dict):
                raise StudioError("send a JSON object")
            return data

        # ------------------------------------------------------------- talking to sessions
        def talk_repo(self, studio: Studio) -> Path:
            if studio.config.get("site"):
                raise StudioError("sessions run on the PC; talking to them from this copy comes later")
            repo = studio.repo_root()
            if repo is None or not repo.is_dir():
                raise StudioError("this Studio names no project folder (project_repo in studio.toml)")
            return repo

        def talk_get(self, studio: Studio, rest: list, query: dict):
            from . import board, talk
            try:
                if not rest:
                    repo = self.talk_repo(studio)
                    live = {s["id"]: s for s in board.sessions(studio)}
                    mine = {r["id"] for r in talk.listing(studio.home)}
                    past = [dict(r, live=live.get(r["id"], {}).get("state", "") if r["id"] not in mine else "") for r in talk.past(repo)]
                    return self.send_json({"talks": talk.listing(studio.home), "past": past, "repo": str(repo)})
                if len(rest) == 1:
                    after = int((query.get("after") or ["0"])[0] or 0)
                    t = talk.get(rest[0])
                    view = t.view(after)
                    from . import buttons  # the buttons this session filed, beside the talk
                    view["buttons"] = [r for r in buttons.attach(studio, studio.hands()) if r.get("button")
                                       and r.get("status") in buttons.RUNNABLE and r.get("session") in (rest[0], view.get("key"))]
                    if (query.get("seen") or [""])[0] == "1":  # the page is in front of the user: what it shows is read
                        t.mark_seen()
                    return self.send_json(view)
                if len(rest) == 2 and rest[1] == "history":  # an older session, read from its transcript before carrying on
                    return self.send_json({"events": talk.history(self.talk_repo(studio), rest[0])})
                return self.fail(404, "no such route")
            except talk.TalkError as err:
                return self.fail(404, str(err))

        def talk_post(self, studio: Studio, rest: list, data: dict):
            from . import talk
            try:
                if not rest:
                    t = talk.start(studio.home, self.talk_repo(studio), text=str(data.get("text") or ""),
                                   resume=str(data.get("resume") or ""), fork=bool(data.get("fork")))
                    return self.send_json({"ok": True, "key": t.key})
                if rest == ["desktop"]:  # carry a session on in the Claude desktop app instead of here
                    talk.to_desktop(self.talk_repo(studio), str(data.get("id") or ""))
                    return self.send_json({"ok": True})
                t, action = talk.get(rest[0]), str(data.get("action") or "")
                if action == "say":  # while it works it reads this at its next step; with stop, the turn stops first
                    t.say(str(data.get("text") or ""), stop=bool(data.get("stop")))
                elif action in ("allow", "deny"):
                    t.answer(str(data.get("ask") or ""), action == "allow", str(data.get("text") or ""))
                elif action == "interrupt":
                    t.interrupt()
                elif action == "stop":
                    t.stop()
                else:
                    raise talk.TalkError("say say, allow, deny, interrupt or stop")
                return self.send_json({"ok": True, "key": t.key})
            except talk.TalkError as err:
                return self.fail(400, str(err))

        def idea_post(self, studio: Studio, data: dict):
            """The idea loop: start it (a session told how to run it), or say it is done (it writes the spec)."""
            from . import idea, talk
            action, extra = str(data.get("action") or ""), idea.hub_settings().get("when_done", "")
            try:
                if action == "start":
                    first = str(data.get("text") or "").strip()
                    if not first:
                        raise StudioError("write the idea, however loose")
                    if idea.state(studio).get("new"):
                        words = "The idea, as I put it: " + first
                    else:
                        words = "An idea for this project, as I put it: " + first + "\n\nWork on docs/idea.md in this repo."
                    t = talk.start(studio.home, self.talk_repo(studio), text=words, system=idea.LOOP)
                    idea.set_state(studio, stage="loop", key=t.key, first=idea.state(studio).get("first") or first)
                    return self.send_json({"ok": True, "key": t.key})
                if action == "done":
                    key = str(data.get("key") or idea.state(studio).get("key") or "")
                    try:
                        t = talk.get(key)
                        if t.proc.poll() is not None:
                            raise talk.TalkError("stopped")
                    except talk.TalkError:  # stopped since: carry it on, with the loop's instructions still in its record
                        t = talk.start(studio.home, self.talk_repo(studio), resume=key)
                    t.say(idea.done_words(studio, extra))
                    idea.set_state(studio, stage="done", key=t.key)
                    return self.send_json({"ok": True, "key": t.key})
                raise StudioError("say start or done")
            except talk.TalkError as err:
                return self.fail(400, str(err))

        # ------------------------------------------------------------- routes
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.guard():
                return
            parts = [unquote(p) for p in urlsplit(self.path).path.split("/") if p]
            try:
                if not parts:
                    return self.send_file(WEB / "index.html")
                head = parts[0]
                if parts == ["web", "manifest.json"]:  # under a menu of Studios the app is the menu's: one app for them all
                    return self.send_json(manifest("../../" if hub == "../" else "../"), ctype="application/manifest+json")
                if head == "web" and len(parts) > 1:
                    path = self.under(WEB, "/".join(parts[1:]))
                    return self.send_file(path) if path else self.fail(404, "no such file")
                if head == "api":
                    studio = self.studio()
                    if parts[1:] == ["voice"]:  # whether spoken notes can be turned into words here; asked as a recording starts
                        from . import voice
                        voice.warm()
                        return self.send_json(voice.status())
                    if parts[1:] == ["state"]:
                        return self.send_json(dict(studio.state(), hub=hub, launch=launch_info(studio, launch),
                                                   notify=bool(watch) and not studio.config.get("site")))
                    if parts[1:] == ["notices"]:  # what is new in Needs you; each thing is handed out once
                        if not watch or studio.config.get("site"):
                            return self.send_json({"on": False, "notices": []})
                        return self.send_json(watch.look((split_q(self.path).get("can") or [""])[0] == "1"))
                    if parts[1:2] == ["push"]:  # push notifications to the phone and the PC (push.py)
                        from . import push
                        return self.send_json(*reversed(push.api("GET", parts[2:], query=split_q(self.path))))
                    if parts[1:] == ["shares"]:
                        from . import share
                        return self.send_json({"shares": share.listing(studio), "public": bool(share.base_url(studio))})
                    if parts[1:] == ["pulse"]:
                        return self.send_json({"stamp": studio.stamp()})
                    if parts[1:] == ["live"]:
                        from . import board
                        return self.send_json(board.live(studio))
                    if parts[1:] == ["wake"]:  # for Send verdicts: what no session has seen, and who can be told
                        from . import wake
                        return self.send_json(wake.view(studio))
                    if len(parts) == 3 and parts[1] == "batch":
                        return self.send_json(studio.load_batch(parts[2]))
                    if len(parts) == 3 and parts[1] == "button":  # the last press: running, or its exit code and last lines
                        from . import buttons
                        return self.send_json({"ran": buttons.last(studio, parts[2], with_tail=True)})
                    if parts[1:] == ["idea"]:
                        from . import idea
                        return self.send_json(idea.view(studio))
                    if parts[1:2] == ["talk"]:
                        return self.talk_get(studio, parts[2:], split_q(self.path))
                    if parts[1:] == ["usage"]:  # the plan's usage, from Claude Code's own /usage
                        from . import talk
                        if studio.config.get("site"):
                            return self.fail(404, "usage is read on the PC")
                        try:
                            return self.send_json(talk.usage(fresh=(split_q(self.path).get("fresh") or [""])[0] == "1"))
                        except talk.TalkError as err:
                            return self.fail(502, str(err))
                    return self.fail(404, "no such route")
                if head == "files" and len(parts) > 2:
                    studio = self.studio()
                    path = self.under(studio.batch_dir(parts[1]), "/".join(parts[2:]))
                    return self.send_file(path) if path else self.fail(404, "no such file")
                if head == "library" and len(parts) > 1:
                    path = self.under(self.studio().library_dir, "/".join(parts[1:]))
                    return self.send_file(path) if path else self.fail(404, "no such file")
                if head == "notefile" and len(parts) == 3:  # a file on a note; a closed note's comes back from the archive
                    from . import notefiles
                    path = notefiles.bring(self.studio(), parts[1], parts[2])
                    return self.send_file(path) if path else self.fail(404, "that file is not here and the archive does not have it")
                if head == "motions" and len(parts) == 2:
                    path = self.under(self.studio().motions_dir, parts[1])
                    return self.send_file(path) if path else self.fail(404, "no such file")
                if head in ("repo", "game") and len(parts) > 1:  # game: links from a page served before the rename
                    return self.send_file(self.studio().repo_file("/".join(parts[1:])))
                if head == "pt" and len(parts) > 2 and parts[1].isdigit():
                    return self.send_file(self.studio().test_run_file(int(parts[1]), "/".join(parts[2:])))
                return self.fail(404, "no such page")
            except StudioError as err:
                return self.fail(404, str(err))

        def do_PUT(self):
            self.write()

        def do_POST(self):
            self.write()

        def write(self):
            started = time.time_ns()
            self.marks = True  # a read-only post (the link check) turns this off, so a session's own writes are not taken as the user's
            try:
                self._write()
            finally:  # what this click changed, so a sync can send it while a session works on other files
                from . import sync
                try:
                    if self.marks:
                        sync.page_wrote(home, started, urlsplit(self.path).path)
                except Exception:  # noqa: BLE001 - the click itself went through
                    pass

        def _write(self):
            if not self.guard():
                return
            split = urlsplit(self.path)
            parts = [unquote(p) for p in split.path.split("/") if p]
            try:
                if len(parts) == 4 and parts[:2] == ["api", "note"] and parts[3] == "file" and self.command == "PUT":
                    length = self.headers.get("Content-Length")  # a file on a note: streamed to disk, no size cap
                    if length is None or not length.isdigit():
                        return self.fail(411, "send the file with its length")
                    name = (parse_qs(split.query).get("name") or [""])[0]
                    note = self.studio().attach_file(parts[2], name, self.rfile, int(length), lock=LOCK)
                    return self.send_json({"ok": True, "note": note})
                if parts == ["api", "talkfile"] and self.command == "PUT":
                    length = self.headers.get("Content-Length")  # a file for a session: kept under live/, its path goes in the message
                    if length is None or not length.isdigit():
                        return self.fail(411, "send the file with its length")
                    from . import notefiles
                    studio = self.studio()
                    folder = studio.home / "live" / "talkfiles" / time.strftime("%Y-%m-%d")
                    entry = notefiles.receive_to(folder, (parse_qs(split.query).get("name") or [""])[0], self.rfile, int(length))
                    return self.send_json({"ok": True, "path": str(folder / entry["name"]), "name": entry["name"], "size": entry["size"]})
                if len(parts) == 5 and parts[:2] == ["api", "batch"] and parts[3] == "marks" and self.command == "PUT":
                    length = int(self.headers.get("Content-Length") or 0)  # the picture of the user's marks on one candidate
                    if length > 16 * 1024 * 1024:
                        raise StudioError("the marked picture is over 16 MB")
                    data = self.rfile.read(length)
                    with LOCK:
                        self.studio().put_marks_picture(parts[2], parts[4], data)
                    return self.send_json({"ok": True})
                if len(parts) == 6 and parts[:2] == ["api", "batch"] and parts[3] == "marks" and self.command == "PUT":
                    length = int(self.headers.get("Content-Length") or 0)  # the picture of one mark on a clip or a sound
                    if length > 16 * 1024 * 1024:
                        raise StudioError("the mark's picture is over 16 MB")
                    data = self.rfile.read(length)
                    with LOCK:
                        self.studio().put_mark_picture(parts[2], parts[4], parts[5], data)
                    return self.send_json({"ok": True})
                if len(parts) == 6 and parts[:2] == ["api", "batch"] and parts[3] == "voice" and self.command == "PUT":
                    from .store import VOICE_MAX  # a note spoken on a mark, a colour or the candidate: kept at once; nothing sent takes it away
                    data = self.upload(VOICE_MAX)
                    ext = (parse_qs(split.query).get("ext") or [""])[0].lower()
                    with LOCK:
                        name = self.studio().put_voice(parts[2], parts[4], parts[5], ext, data)
                    return self.send_json({"ok": True, "file": name})
                if parts == ["api", "voice"] and self.command == "PUT":  # the words of a recording that is kept nowhere (a note from the Library)
                    from . import voice
                    from .store import VOICE_EXT, VOICE_MAX
                    import uuid
                    self.marks = False
                    data = self.upload(VOICE_MAX)
                    ext = (parse_qs(split.query).get("ext") or [""])[0].lower()
                    if ext not in VOICE_EXT or not data:
                        raise StudioError("send a recording")
                    tmp = self.studio().home / "live" / "voice" / f"{uuid.uuid4().hex}.{ext}"
                    tmp.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(data)
                    try:
                        return self.send_json(dict(voice.transcribe(tmp), ok=True))
                    except voice.VoiceError as err:
                        return self.fail(502, str(err))
                    finally:
                        tmp.unlink(missing_ok=True)
                if parts[:2] == ["api", "talk"]:
                    return self.talk_post(self.studio(), parts[2:], self.body())
                if parts == ["api", "idea"]:
                    return self.idea_post(self.studio(), self.body())
                data = self.body()
                if len(parts) == 6 and parts[:2] == ["api", "batch"] and parts[3] == "voice":  # the words of a kept recording: it may take a while, and holds nothing else up
                    from . import voice
                    try:
                        return self.send_json(dict(self.studio().transcribe_voice(parts[2], parts[4], parts[5]), ok=True))
                    except voice.VoiceError as err:
                        return self.fail(502, str(err))
                if parts[:2] == ["api", "push"]:  # this browser's push subscription, the ntfy and webhook addresses, a test
                    from . import push
                    self.marks = False  # nothing in the record changes
                    status, out = push.api("POST", parts[2:], data)
                    return self.send_json(out, status)
                if parts == ["api", "share"] and data.get("action") == "check":  # has a new link reached the public server yet: only its id comes from the page
                    from . import share
                    self.marks = False
                    return self.send_json(dict(share.check_live(self.studio(), str(data.get("id") or "")), ok=True))
                if parts == ["api", "wake"]:  # the user pressed Send verdicts: tell that session there are verdicts to check
                    from . import wake
                    studio = self.studio()
                    if studio.config.get("site"):
                        return self.fail(403, "sessions run on the PC; send verdicts from the PC's Studio")
                    return self.send_json(dict(wake.send(studio, str(data.get("session") or "")), ok=True))
                if parts == ["api", "button"]:  # the user's click on a button a session filed: only its id comes from the page
                    from . import buttons
                    studio, hid = self.studio(), str(data.get("id") or "")
                    if studio.config.get("site"):
                        return self.fail(403, "buttons run on the PC; this copy runs nothing")
                    action = str(data.get("action") or "press")
                    if action not in ("press", "stop"):
                        raise StudioError("say press or stop")
                    done = buttons.press(studio, hid) if action == "press" else buttons.stop(studio, hid)
                    return self.send_json({"ok": True, "ran": done})
                with LOCK:
                    studio = self.studio()
                    if len(parts) == 4 and parts[:2] == ["api", "batch"]:
                        batch_id, verb = parts[2], parts[3]
                        if verb == "draft":
                            studio.save_draft(batch_id, data)
                            return self.send_json({"ok": True})
                        if verb == "submit":
                            return self.send_json({"ok": True, "verdict": studio.submit(batch_id, data),
                                                   "pending": len(studio.todo())})
                        if verb == "reopen":
                            studio.reopen(batch_id)
                            if watch:  # the user put it back themselves: not new
                                watch.keep(studio.home, "batch:" + batch_id)
                            return self.send_json({"ok": True})
                        if verb == "reset":
                            studio.reset_sample(batch_id)
                            return self.send_json({"ok": True})
                    if len(parts) == 4 and parts[:2] == ["api", "slot"] and parts[3] == "text":  # the user's edit in the Library
                        slot = studio.edit_text(parts[2], str(data.get("file") or ""), data.get("text"))
                        return self.send_json({"ok": True, "unchanged": bool(slot.get("unchanged")),
                                               "version": slot["current"]["version"]})
                    if parts == ["api", "decisions"]:
                        record = studio.add_decision(title=str(data.get("title") or ""),
                                                     his_words=str(data.get("his_words") or ""),
                                                     ruling=str(data.get("ruling") or ""),
                                                     source_type="studio", ref="written by hand",
                                                     tags=[str(t) for t in data.get("tags") or []][:12])
                        return self.send_json({"ok": True, "decision": record})
                    if parts == ["api", "triage"]:
                        key = str(data.get("key") or "")
                        if not re.fullmatch(r"[^/\\]+/f8-\d+", key):
                            raise StudioError("bad test-run note key")
                        confirmed = data.get("confirmed")
                        entry = studio.set_triage(key, confirmed=confirmed if isinstance(confirmed, bool) else None,
                                                  confirm_note=str(data.get("confirm_note") or ""))
                        return self.send_json({"ok": True, "triage": entry})
                    if parts == ["api", "ui"]:
                        return self.send_json({"ok": True, "ui": studio.set_ui(scale=data.get("scale"), theme=data.get("theme"),
                                                                                 volume=data.get("volume"), notify=data.get("notify"))})
                    if parts == ["api", "setup"]:  # the Getting organised box hidden, or brought back
                        return self.send_json({"ok": True, "page": studio.hide_setup(bool(data.get("hidden")))})
                    if parts == ["api", "note"]:
                        note = studio.add_note(str(data.get("text") or ""), kind=str(data.get("kind") or ""),
                                               urgent=bool(data.get("urgent")))
                        return self.send_json({"ok": True, "note": note})
                    if len(parts) == 3 and parts[:2] == ["api", "note"] and data.get("action") == "unfile":
                        return self.send_json({"ok": True, "note": studio.unfile(parts[2], str(data.get("name") or ""))})
                    if len(parts) == 3 and parts[:2] == ["api", "note"]:
                        note = studio.answer_note(parts[2], str(data.get("action") or ""), text=str(data.get("text") or ""),
                                                  kind=str(data.get("kind") or ""), session=str(data.get("session") or ""))
                        if data.get("action") in ("done", "park", "reopen"):
                            from . import notefiles
                            notefiles.kick(studio)  # closed files go to the archive, reopened ones come back
                        return self.send_json({"ok": True, "note": note})
                    if parts == ["api", "share"]:  # a link for someone outside: library files, or a batch's candidates (<batch>, <batch>/<candidate>), for a set time
                        from . import share
                        if data.get("action") == "stop":
                            return self.send_json({"ok": True, "share": share.stop(studio, str(data.get("id") or ""))})
                        if data.get("action") == "time":  # a live link's end: now plus the time picked
                            return self.send_json({"ok": True, "share": share.retime(studio, str(data.get("id") or ""), str(data.get("time") or ""))})
                        if data.get("action") == "still":  # one frame of the clip a live link opens with, sent after the link was copied
                            return self.send_json({"ok": True, "share": share.add_still(studio, str(data.get("id") or ""), data.get("still") or None)})
                        if data.get("action"):
                            raise StudioError("say stop, time, still or check")
                        files = data.get("files")
                        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
                            raise StudioError("name the files to share")
                        rec = share.make(studio, files, title=str(data.get("title") or ""),
                                         hours=str(data.get("time") or "7d"), by="the page", still=data.get("still") or None)
                        return self.send_json({"ok": True, "share": rec})
                    if parts == ["api", "hand"]:
                        row = studio.answer_hand(str(data.get("id") or ""), str(data.get("action") or ""),
                                                 str(data.get("note") or ""))
                        if watch and data.get("action") in ("undo", "reopen"):
                            watch.keep(studio.home, "ask:" + str(data.get("id") or ""))
                        return self.send_json({"ok": True, "hand": row})
                return self.fail(404, "no such route")
            except StudioError as err:
                return self.fail(400, str(err))

    return Handler


def serve(home, port: int = 0, host: str = "", open_browser: bool = False, hosts=()) -> None:
    """`hosts`: other names the page is reached by, as the browser and any proxy in front say them
    (a server's copy behind a login, such as "apps.example.com" and "studio-app:8771"); also [serve] hosts."""
    from . import sync
    studio = Studio(home)
    served = studio.config.get("serve") or {}
    port = port or int(served.get("port") or studio.config.get("port") or 8770)
    host = host or str(served.get("host") or "127.0.0.1")
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if host not in ("127.0.0.1", "localhost", "0.0.0.0"):
        allowed.add(f"{host}:{port}")
    allowed |= {str(x).lower() for x in [*(served.get("hosts") or []), *hosts] if x}
    watch = None
    if not studio.config.get("site"):  # a page in a browser tab may notify too, for this project alone
        watch = Watch()
        watch.add(studio.home)
    httpd = ThreadingHTTPServer((host, port), make_handler(studio.home, allowed, launch=str(served.get("launch") or ""), watch=watch))
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    from . import push
    page = lambda: push.settings()["url"] or url  # noqa: E731
    push.Station(lambda: [(studio.home, page())]).start()  # new in Needs you: to the phone and the PC, once each
    syncing = sync.start(studio.home)
    print(f"Studio for {studio.config.get('project')}")
    print(f"  home  {studio.home}")
    print(f"  open  {url}   (Ctrl+C stops it)")
    if syncing:
        print(f"  sync  every {sync.settings(studio)['every']} s with the git remote (live/sync.json)")
    if open_browser:
        import webbrowser
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()


def glance(home) -> dict:
    """What waits in one Studio, for a menu of them all."""
    studio = Studio(home)
    status = [studio.load_batch(b)["status"] for b in studio.batch_ids()]
    return {"judge": sum(s in ("open", "draft") for s in status), "sent": status.count("submitted"),
            "hands": sum(1 for x in studio.hands() if x.get("status") == "open"),
            "notes": sum(1 for n in studio.notes_view() if n.get("waits") == "you")}


ASK_SAID = {"action": "To do", "decision": "To decide", "play": "To try", "info": "To know"}


def needs(home) -> list[dict]:
    """What waits on the user in one Studio's Needs you, for a notification: its open asks, its batches to judge
    and its notes waiting on them. Each has a key that stays the same while it waits, and the page it opens."""
    studio = Studio(home)
    out = []
    for batch_id in studio.batch_ids():
        batch = studio.load_batch(batch_id)
        if batch["status"] in ("open", "draft"):
            out.append({"key": "batch:" + batch_id, "title": str(batch.get("title") or batch_id), "to": "#b." + batch_id,
                        "what": "A question to answer" if batch.get("mode") == "question" else "To judge"})
    for x in studio.hands():
        if x.get("status") == "open":
            out.append({"key": "ask:" + x["id"], "title": str(x.get("title") or x["id"]), "to": "#ask." + x["id"],
                        "what": ASK_SAID.get(x.get("kind") or "action", "To do")})
    for n in studio.notes_view():
        if n.get("waits") == "you":
            text = str((n.get("reading") if n.get("status") == "confirm" else "") or n.get("text") or n["id"])
            out.append({"key": "note:" + n["id"], "title": text if len(text) <= 120 else text[:119].rstrip() + "…",
                        "to": "#note." + n["id"], "what": "A note to confirm" if n.get("status") == "confirm" else "A note waits on you"})
    project = str(studio.config.get("project") or studio.home.name)
    return [dict(item, project=project) for item in out]


class Watch:
    """What lands in Needs you in the Studios a window has open. Each new thing is handed out once, to the first
    page that asks and can show it, so several tabs or a reload still make one notification. What already waits
    when a Studio is added, or when the user turns notifications on, is not new."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.homes: dict[str, str] = {}  # each home, and the address its page is at ("" for the page that asks)
        self.known: dict[str, set] = {}  # the keys in each home's Needs you at the last look
        self.held: dict[tuple, dict] = {}  # new, and not yet handed to a page that can show it
        self.since = None  # when the user last turned notifications on, as this watch last saw it
        self.remote: set = set()  # homes whose own server watches them already (started by studio.cmd): asked, not read

    @staticmethod
    def _read(home: str) -> list | None:
        try:
            return needs(home)
        except (StudioError, OSError, ValueError):
            return None  # a file being written, or the folder gone: next time

    def add(self, home, url: str = "", remote: bool = False) -> None:
        """Watch one more Studio; `url` is where its page is. A `remote` one has its own server and its own watch,
        which is asked what is new, so each thing still has one watch that hands it out."""
        home = str(Path(home).resolve())
        with self.lock:
            self.homes[home] = url
            if remote:
                self.remote.add(home)
                return
            self.remote.discard(home)
            if home not in self.known:
                items = self._read(home)
                if items is not None:
                    self.known[home] = {i["key"] for i in items}

    def keep(self, home, key: str) -> None:
        """The user put this back in Needs you themselves (Change my verdict, Undo, Open again): it is not new."""
        home = str(Path(home).resolve())
        with self.lock:
            if home in self.known:
                self.known[home].add(key)

    @staticmethod
    def _ask(url: str, can: bool) -> list:
        """What another Studio's own watch hands out, at the address of its page."""
        try:
            with urllib.request.urlopen(url + "api/notices" + ("?can=1" if can else ""), timeout=2) as res:
                got = json.loads(res.read().decode("utf-8"))
            return [dict(n, url=urljoin(url, str(n.get("url") or ""))) for n in got.get("notices") or [] if isinstance(n, dict)]
        except (OSError, ValueError, AttributeError):
            return []  # closed, or busy: next time

    def look(self, can: bool) -> dict:
        """Whether notifications are on, and what is new since the last look; `can` says the asking page can show them."""
        ui = Studio.ui()
        on = bool(ui.get("notify"))
        with self.lock:
            remote = [url for home, url in self.homes.items() if home in self.remote]
        asked = [n for url in remote for n in self._ask(url, can)] if on else []
        with self.lock:
            fresh = on and self.since == ui.get("notify_since")
            self.since = ui.get("notify_since") if on else None
            for home, url in self.homes.items():
                if home in self.remote:
                    continue
                items = self._read(home)
                if items is None:
                    continue
                keys, before = {i["key"] for i in items}, self.known.get(home)
                self.known[home] = keys
                for gone in [k for k in self.held if k[0] == home and k[1] not in keys]:
                    del self.held[gone]
                if fresh and before is not None:
                    for item in items:
                        if item["key"] not in before:
                            self.held[(home, item["key"])] = dict(item, url=url + item.pop("to"))
            if not fresh:  # off, or just turned on: what is held is not new either
                self.held.clear()
            out = list(self.held.values()) if on and can else []
            if out:
                self.held.clear()
        return {"on": on, "notices": out + asked}


def studios_by_name(homes) -> dict:
    """Each Studio home under the name it is served at, from its project's name."""
    studios = {}
    for home in homes:
        studio = Studio(home)
        slug = slugify(str(studio.config.get("project") or studio.home.name))
        if slug in studios or slug in ("web", "api"):
            raise StudioError(f"two Studios would both be at /{slug}/: give one another project name")
        studios[slug] = studio.home
    return studios


def menu_handler(studios: dict, allowed: set[str], launch: str = ""):
    """The handler for several Studios behind one address: the menu at /, each Studio at /<its name>/."""
    handlers = {slug: make_handler(home, allowed, quiet=True, hub="../", launch=launch) for slug, home in studios.items()}

    class Menu(handlers[next(iter(handlers))]):
        def pass_on(self, verb: str) -> bool:
            """A request for one Studio goes to it, with its name taken off the path. The handler is that
            Studio's for this one request only: the next one on the same connection may be for another."""
            split = urlsplit(self.path)
            parts = split.path.split("/")
            if len(parts) < 2 or unquote(parts[1]) not in handlers:
                return False
            self.__class__ = handlers[unquote(parts[1])]
            self.path = "/" + "/".join(parts[2:]) + ("?" + split.query if split.query else "")
            try:
                getattr(self, verb)()
            finally:
                self.__class__ = Menu
            return True

        def do_GET(self):
            if self.pass_on("do_GET"):
                return
            if not self.guard():
                return
            parts = [unquote(p) for p in urlsplit(self.path).path.split("/") if p]
            if not parts:
                return self.send_file(WEB / "hub.html")
            if parts[:2] == ["api", "push"]:
                from . import push
                return self.send_json(*reversed(push.api("GET", parts[2:], query=split_q(self.path))))
            if parts == ["api", "hub"]:
                rows = []
                for slug, home in studios.items():
                    try:
                        rows.append(dict(glance(home), name=Studio(home).config.get("project") or slug, url=slug + "/", home=str(home)))
                    except StudioError as err:
                        rows.append({"name": slug, "url": slug + "/", "missing": True, "why": str(err)})
                return self.send_json({"studio_hub": True, "served": True, "studios": rows, "ui": Studio.ui()})
            if parts == ["web", "manifest.json"]:
                return self.send_json(manifest("../"), ctype="application/manifest+json")
            if parts[0] == "web" and len(parts) > 1:
                path = self.under(WEB, "/".join(parts[1:]))
                return self.send_file(path) if path else self.fail(404, "no such file")
            if len(parts) == 1 and self.path.split("?")[0].endswith("/"):  # a Studio no longer served here (a kept place, an old link): the menu
                self.send_response(302)
                self.send_header("Location", "../?hub=1")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            return self.fail(404, "no such page")

        def write(self):
            if self.pass_on("write"):
                return
            if not self.guard():
                return None
            parts = [unquote(p) for p in urlsplit(self.path).path.split("/") if p]
            if parts[:2] == ["api", "push"] and self.command == "POST":
                from . import push
                try:
                    data = self.body()
                except StudioError as err:
                    return self.fail(400, str(err))
                status, out = push.api("POST", parts[2:], data)
                return self.send_json(out, status)
            return self.fail(404, "no such route")

    return Menu


def serve_all(homes, port: int = 0, host: str = "", hosts=()) -> None:
    """Several Studios behind one address, for a server. The first home's [serve] settings are used for all
    (host, port, the names it answers to)."""
    from . import sync
    studios = studios_by_name(homes)
    first = Studio(next(iter(studios.values())))
    served = first.config.get("serve") or {}
    port = port or int(served.get("port") or 8771)
    host = host or str(served.get("host") or "127.0.0.1")
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if host not in ("127.0.0.1", "localhost", "0.0.0.0"):
        allowed.add(f"{host}:{port}")
    allowed |= {str(x).lower() for x in [*(served.get("hosts") or []), *hosts] if x}
    httpd = ThreadingHTTPServer((host, port), menu_handler(studios, allowed, launch=str(served.get("launch") or "")))
    httpd.daemon_threads = True
    from . import push

    def watched() -> list:  # each Studio at the address the page reaches it by, when the page has said (push.learn)
        base = push.settings()["url"] or push.peek().get("base") or ""
        base = base if not base or base.endswith("/") else base + "/"
        return [(home, base + slug + "/") for slug, home in studios.items()]
    push.Station(watched).start()  # new in Needs you, here or from the PC through git: to the phone and the PC, once each
    for home in studios.values():
        sync.start(home)
    print(f"{len(studios)} Studio{'s' if len(studios) != 1 else ''} at http://127.0.0.1:{port}/   (Ctrl+C stops them)")
    for slug, home in studios.items():
        print(f"  /{slug}/  {home}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
