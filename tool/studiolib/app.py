"""NocStudio, the Studio app: one window with a menu of every project's Studio.

The user opens it from the Start menu. The menu lists the Studios in studios.json; the one they pick is
started and shown in the same window. Nothing runs before the window opens, and when it closes
every Studio this app started stops with it. Standard library only; the window is the browser
already on the machine (Edge, else Chrome) in its app mode, with a profile of its own so that the
window's life can be told apart from the user's everyday browser's.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import setup, sync, vault
from .server import MAX_BODY, TYPES, WEB, Watch, glance, make_handler
from .store import Studio, StudioError

HUB_PORT = 8760
IDLE_SECONDS = 180  # with no window of its own to wait on, the app stops this long after the pages go quiet
NAME = "NocStudio"
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / NAME
SHORTCUT = NAME + ".lnk"
OLD = ("Studio", "Studio.lnk")  # what the app's folder and shortcut were called before it had its name


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows the default would let two servers share a port
    daemon_threads = True


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=3) as res:
            return json.loads(res.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


_TOUCHED: dict[str, tuple] = {}


def touched(repo: str, home: str) -> float:
    """When a project was last worked on: the newest of its commits and checkouts, its Claude Code sessions
    (its worktrees' too) and, for a folder that is not git yet, the folder. Kept for half a minute; the
    menu asks every few seconds."""
    hit = _TOUCHED.get(repo + "|" + home)
    if hit and time.monotonic() - hit[0] < 30:
        return hit[1]
    from .talk import projects_dir, slug
    times = []

    def mtime(path: Path) -> None:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            pass
    if repo:  # not git's index: a plain `git status` rewrites it, so anything that only looks would count
        mtime(Path(repo) / ".git" / "logs" / "HEAD")
        if not (Path(repo) / ".git").exists():
            mtime(Path(repo))
        base = slug(Path(repo))
        try:
            dirs = [d for d in projects_dir().iterdir() if d.name == base or d.name.startswith((base + "--claude-worktrees-", base + "-wt"))]
        except OSError:
            dirs = []
        for d in dirs:
            for f in d.glob("*.jsonl"):
                mtime(f)
    when = max(times, default=0.0)
    _TOUCHED[repo + "|" + home] = (time.monotonic(), when)
    return when


class Hub:
    """The menu's own small server, and the Studios it has started."""

    def __init__(self, registry: Path | None = None, port: int = HUB_PORT):
        self.registry = registry
        self.lock = threading.Lock()
        self.running: dict[int, Server] = {}
        self.seen = time.monotonic()
        self.watch = Watch()  # what lands in Needs you in the Studios opened here, for one notification each
        self.opened: list[str] = []  # the Studios opened here, opened again when the app starts again on new code
        self.window: dict = {}  # the window this app waits on: its process id, and on Windows a handle to it
        self.closing = False
        self.httpd = Server(("127.0.0.1", port), self._handler())
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.push = None  # the watch for push notifications (push.py), on every Studio in the list while the app runs

    def watch_push(self):
        """Push what lands in Needs you in any Studio in the list, open or not, while the app runs."""
        from . import push
        if self.push is None:
            self.push = push.Station(lambda: [(r["home"], f"http://127.0.0.1:{int(r['port'])}/") for r in setup.studios(self.registry)
                                              if r.get("home") and r.get("port")]).start()
        return self.push

    def touch(self) -> None:
        self.seen = time.monotonic()

    def rows(self) -> list[dict]:
        from . import talk
        out = []
        for r in setup.studios(self.registry):
            row = {"name": r.get("name") or Path(r["home"]).name, "home": r["home"], "repo": r.get("repo", ""),
                   "running": r.get("port") in self.running, "missing": False,
                   "touched": touched(r.get("repo") or "", r["home"])}
            try:
                row.update(glance(r["home"]))
                row["talk"] = talk.waiting(r["home"])
            except StudioError as err:
                row.update(missing=True, why=str(err))
            out.append(row)
        return sorted(out, key=lambda row: (row["missing"], -row["touched"]))

    def open(self, home: str) -> str:
        """Start the Studio at `home` if it is not up, and say where it is."""
        row = next((r for r in setup.studios(self.registry) if Path(r["home"]) == Path(home)), None)
        if row is None:
            raise StudioError("that Studio is not in the list any more")
        Studio(row["home"])  # the folder must still be there
        if row["home"] not in self.opened:
            self.opened.append(row["home"])
        port = int(row["port"])
        url = f"http://127.0.0.1:{port}/"
        with self.lock:
            if port in self.running:
                return url
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            try:
                httpd = Server(("127.0.0.1", port), make_handler(Path(row["home"]), allowed, quiet=True,
                                                                  hub=self.url, seen=self.touch, watch=self.watch))
            except OSError:
                state = _get(url + "api/state") or {}
                if state.get("home") and Path(state["home"]) == Path(row["home"]).resolve():
                    self.watch.add(row["home"], url, remote=True)  # its own server hands out what lands there
                    return url  # started some other way (studio.cmd): use it, and leave it running
                raise StudioError(f"port {port} is taken by something that is not this Studio") from None
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.running[port] = httpd
            sync.start(row["home"])  # when its studio.local.toml asks to be kept in step with another copy
        self.watch.add(row["home"], url)  # from now on, what lands in its Needs you is new
        return url

    def close(self) -> None:
        if self.push is not None:
            self.push.stop()
        for httpd in [*self.running.values(), self.httpd]:  # the menu last: a new run of the app waits for its port, and then finds the Studios' free
            httpd.shutdown()
            httpd.server_close()
        self.running.clear()

    def _handler(self):
        hub = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "StudioApp/0.1"
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def send(self, body: bytes, ctype: str, status: int = 200, worker: bool = False):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                if worker:  # the push worker: its scope is the menu above web/
                    self.send_header("Service-Worker-Allowed", "../")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def send_json(self, data, status: int = 200):
                self.send(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

            def guard(self) -> bool:
                """Refuse anything that is not this machine talking to itself."""
                hub.touch()
                ours = {f"127.0.0.1:{hub.port}", f"localhost:{hub.port}"}
                origin = self.headers.get("Origin")
                if (self.headers.get("Host") or "").lower() not in ours or (
                        self.command == "POST" and (origin and urlsplit(origin).netloc.lower() not in ours
                                                    or "application/json" not in (self.headers.get("Content-Type") or ""))):
                    self.send_json({"error": "this server answers only on its own address"}, 403)
                    return False
                return True

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                if not self.guard():
                    return
                parts = [unquote(p) for p in urlsplit(self.path).path.split("/") if p]
                if not parts:
                    return self.send((WEB / "hub.html").read_bytes(), TYPES[".html"])
                if parts == ["api", "hub"]:
                    return self.send_json({"studio_hub": True, "studios": hub.rows(), "ui": Studio.ui()})
                if parts == ["api", "notices"]:  # what is new in Needs you in the Studios opened here; handed out once
                    return self.send_json(hub.watch.look("can=1" in urlsplit(self.path).query.split("&")))
                if parts == ["api", "usage"]:  # the plan's usage, from Claude Code's own /usage
                    from . import talk
                    try:
                        return self.send_json(talk.usage(fresh="fresh=1" in urlsplit(self.path).query))
                    except talk.TalkError as err:
                        return self.send_json({"error": str(err)}, 502)
                if parts[:2] == ["api", "push"]:  # push notifications to the phone and the PC (push.py)
                    from . import push
                    from .server import split_q
                    status, out = push.api("GET", parts[2:], query=split_q(self.path))
                    return self.send_json(out, status)
                if parts == ["api", "ideas"]:  # whether the menu may start an idea
                    from . import idea
                    return self.send_json({"ideas": bool(idea.hub_settings().get("folder"))})
                if parts == ["api", "vault"]:  # the user's own notes beside the menu, when hub.toml names them
                    try:
                        cfg = vault.settings()
                        return self.send_json(vault.view(cfg) if cfg else {"vault": False})
                    except vault.VaultError as err:
                        return self.send_json({"vault": False, "error": str(err)})
                if parts[0] == "web" and len(parts) > 1:
                    path = (WEB / "/".join(parts[1:])).resolve()
                    if path.is_relative_to(WEB.resolve()) and path.is_file():
                        return self.send(path.read_bytes(), TYPES.get(path.suffix.lower(), "application/octet-stream"),
                                         worker=path.name == "sw.js")
                return self.send_json({"error": "no such page"}, 404)

            def do_POST(self):
                if not self.guard():
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > MAX_BODY:
                        raise StudioError("request too large")
                    data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    route = urlsplit(self.path).path
                    if isinstance(data, dict) and route.startswith("/api/push/"):  # push: this browser, the addresses, a test
                        from . import push
                        status, out = push.api("POST", [p for p in route.split("/")[3:] if p], data)
                        return self.send_json(out, status)
                    if not isinstance(data, dict) or route not in ("/api/open", "/api/dump", "/api/idea", "/api/ui"):
                        return self.send_json({"error": "no such route"}, 404)
                    if route == "/api/ui":  # the Notify switch on the menu: the same one each Studio's Needs you has
                        return self.send_json({"ok": True, "ui": Studio.set_ui(notify=data.get("notify"))})
                    if route == "/api/idea":  # a loose idea: its own project folder and Studio, opened on its Talk page
                        from . import idea
                        folder = idea.hub_settings().get("folder")
                        if not folder:
                            raise StudioError("say where new projects go: folder = \"...\" under [ideas] in " + str(vault.settings_file()))
                        home = idea.new(Path(folder), str(data.get("name") or ""), str(data.get("text") or ""), registry=hub.registry)
                        return self.send_json({"ok": True, "url": hub.open(str(home)) + "#talk"})
                    if route == "/api/dump":
                        cfg = vault.settings()
                        if not cfg:
                            raise StudioError("no notes folder is set (hub.toml)")
                        return self.send_json({"ok": True, "page": vault.add(cfg, str(data.get("text") or ""))})
                    return self.send_json({"ok": True, "url": hub.open(str(data.get("home") or ""))})
                except vault.VaultError as err:
                    return self.send_json({"error": str(err)}, 400)
                except (StudioError, ValueError) as err:
                    return self.send_json({"error": str(err)}, 400)

        return Handler


# ------------------------------------------------------------------------------ the window
def browser() -> str:
    """The program that draws the window: Edge, else Chrome. STUDIO_APP_BROWSER names another."""
    given = os.environ.get("STUDIO_APP_BROWSER")
    if given:
        return given
    roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for root in roots:
            if root and (Path(root) / rel).is_file():
                return str(Path(root) / rel)
    return shutil.which("msedge") or shutil.which("chrome") or ""


def window(url: str, quiet: bool = False) -> subprocess.Popen | None:
    """Open the app's window on `url`. With a profile of its own, the process lives as long as the window."""
    exe = browser()
    if not exe:
        return None
    info = None
    if quiet and hasattr(subprocess, "STARTUPINFO"):  # for a test: minimised, and it takes no focus
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 7
    old = DATA.with_name(OLD[0])
    if old.is_dir() and not DATA.exists():  # keep the window's place and size across the rename
        try:
            old.rename(DATA)
        except OSError:
            pass
    profile = DATA / "app-profile"
    profile.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                             "--no-default-browser-check", "--disable-background-mode"], startupinfo=info)


def linger(hub: Hub, every: float = 2.0) -> None:
    """The window is closed. A Talk session in the middle of a turn is not cut off: the app stays, with no
    window, until every session has finished its turn (one waiting on Allow or Deny waits for it), and then
    until no page has been open for IDLE_SECONDS. Opening NocStudio again meanwhile opens a window on this
    app, with the same sessions where they were."""
    from . import talk
    if not talk.busy():
        return
    print(f"window closed; staying while {len(talk.busy())} session(s) finish their turn", flush=True)
    while talk.busy() or time.monotonic() - hub.seen < IDLE_SECONDS:
        time.sleep(every)
    print("every session has finished its turn", flush=True)


# ------------------------------------------------------------------- new code: the app starts again on it
SELF_EVERY = 3.0   # how often the app looks at its own Python
SELF_SETTLE = 5.0  # how long that Python must be still first: a deploy copies several files
AGAIN = "STUDIO_APP_AGAIN"  # hands the new run what the old one had open
LOGGED = False  # what is printed goes to app.log


def code_files(root: Path = WEB.parent) -> dict[str, tuple[int, int]]:
    """The app's own Python (studio.py, studio_app.pyw, studiolib/*.py), each with when it last changed and its size."""
    out = {}
    for f in [root / "studio.py", root / "studio_app.pyw", *sorted((root / "studiolib").glob("*.py"))]:
        try:
            st = f.stat()
        except OSError:
            continue
        out[f.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    return out


def held() -> list[str]:
    """What starting again now would cut off: a session in the middle of a turn, a sync, files of notes on
    the move, or a run the user started from a button."""
    from . import buttons, notefiles, talk
    out = [f"a session in {t.repo.name}" for t in talk.busy()]
    out += ["a sync"] if sync.busy() else []
    out += ["files of notes"] if any(lock.locked() for lock in list(notefiles.LOCKS.values())) else []
    out += [f"the run {key[1]}" for key, proc in list(buttons.PROCS.items()) if proc.poll() is None]
    return out


class Updates:
    """Notices when the app's own Python changes, and says when the app may start again on it."""

    def __init__(self, root: Path = WEB.parent, settle: float = SELF_SETTLE, held=held, clock=time.monotonic):
        self.root, self.settle, self.held, self.clock = root, settle, held, clock
        self.base = self.last = code_files(root)
        self.moved = clock()

    def look(self) -> str:
        """"" (the code in hand), "settling" (it changed a moment ago), "held" (something would be cut off) or "ready"."""
        now = code_files(self.root)
        if now != self.last:
            self.last, self.moved = now, self.clock()
        if now == self.base:
            return ""
        if self.clock() - self.moved < self.settle:
            return "settling"
        return "held" if self.held() else "ready"

    def keep(self) -> None:
        """Take the code there now as the code in hand: it did not load, so wait for the next change."""
        self.base = self.last


def loads(root: Path = WEB.parent) -> str:
    """Whether the new code loads: every file compiles and the app imports. "" when it does, else why not."""
    for name in code_files(root):
        try:
            compile((root / name).read_bytes(), str(root / name), "exec")
        except (OSError, SyntaxError, ValueError) as err:
            return f"{name}: {err}"
    try:
        run = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(root)!r}); import studiolib.app"],
                             capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as err:
        return str(err)
    return "" if run.returncode == 0 else ((run.stderr or b"").decode("utf-8", "replace").strip().splitlines() or ["it did not import"])[-1]


def restart(hub: Hub) -> bool:
    """Start this app again on its new code: the same interpreter and arguments, the same port, the Studios it
    had open and the window it has, with no new window. Sessions between turns are stopped; each carries on
    from where it stopped when the user next says something. Returns False when it did not start again."""
    from . import talk
    if held():
        return False
    for t in list(talk.TALKS.values()):
        t.stop()
    for _ in range(600):  # a sync that began a moment ago
        if not sync.busy():
            break
        time.sleep(0.2)
    state = {"port": hub.port, "homes": list(hub.opened), "window": dict(hub.window), "log": LOGGED}
    kw: dict = {"env": dict(os.environ, **{AGAIN: json.dumps(state)}), "cwd": os.getcwd()}
    handle = int(hub.window.get("handle") or 0)
    if os.name == "nt" and handle:  # the new run waits on the same window, by a handle it is given
        os.set_handle_inheritable(handle, True)
        kw["startupinfo"] = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})
    if LOGGED:
        kw.update(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        subprocess.Popen([sys.executable, *sys.orig_argv[1:]], **kw)
    except OSError as err:
        print(f"the app's code changed, but it could not start again: {err}", flush=True)
        return False
    print(f"the app's code changed; starting again on it at {hub.url}", flush=True)
    hub.closing = True
    hub.close()
    os._exit(0)


def keep_current(hub: Hub, every: float = SELF_EVERY) -> threading.Thread:
    """Watch the app's own Python while it runs; once it has changed and been still, and nothing would be cut
    off, start again on it."""
    updates = Updates()

    def run():
        while not hub.closing:
            time.sleep(every)
            if hub.closing or updates.look() != "ready":
                continue
            why = loads()
            if why:
                print(f"the app's new code does not load; staying on the old code: {why}", flush=True)
                updates.keep()
            elif not restart(hub):
                updates.moved = updates.clock()  # try again once it has settled again

    thread = threading.Thread(target=run, daemon=True, name="studio-app-code")
    thread.start()
    return thread


def handed() -> dict:
    """What the run before this one had open, when this run is that app starting again on new code."""
    raw = os.environ.pop(AGAIN, "")
    try:
        state = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return state if isinstance(state, dict) and state.get("port") else {}


def rebind(state: dict, tries: int = 60) -> Hub | None:
    """The menu again on its old port, once the old run has let it go."""
    for _ in range(tries):
        try:
            return Hub(port=int(state["port"]))
        except OSError:
            time.sleep(0.25)
    return None


def wait_window(win: dict, every: float = 2.0) -> None:
    """Wait for the window an earlier run of this app opened to close."""
    pid = int(win.get("pid") or 0)
    if os.name == "nt":
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.OpenProcess.restype = ctypes.c_void_p
        handle = int(win.get("handle") or 0)
        if handle and k.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF) & 0xFFFFFFFF != 0xFFFFFFFF:
            return
        handle = k.OpenProcess(0x00100000, False, pid) if pid else None  # SYNCHRONIZE
        if handle:
            k.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
        return
    while pid:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(every)


def main(quiet: bool = False) -> int:
    global LOGGED
    state = handed()
    if sys.stderr is None or sys.stdout is None or state.get("log"):  # started with no console: keep what would be printed
        DATA.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(DATA / "app.log", "a" if state else "w", encoding="utf-8", buffering=1)
        LOGGED = True
    hub = rebind(state) if state else None
    if hub is not None:  # started again on new code: the same Studios, the same window
        for home in state.get("homes") or []:
            try:
                hub.open(home)
            except StudioError as err:
                print(f"{home}: {err}")
        hub.window = state.get("window") or {}
        hub.watch_push()
        print(f"{NAME} at {hub.url}, started again on its new code", flush=True)
        keep_current(hub)
        if hub.window:
            wait_window(hub.window)
        else:
            while time.monotonic() - hub.seen < IDLE_SECONDS:
                time.sleep(2)
    else:
        try:
            hub = Hub()
        except OSError:
            other = f"http://127.0.0.1:{HUB_PORT}/"
            if (_get(other + "api/hub") or {}).get("studio_hub"):  # the app is open already: one more window on it
                window(other, quiet)
                return 0
            hub = Hub(port=0)  # something else holds the usual port
        print(f"{NAME} at {hub.url}")
        hub.watch_push()
        started = time.monotonic()
        proc = window(hub.url, quiet)
        if proc is not None:
            hub.window = {"pid": proc.pid, "handle": int(getattr(proc, "_handle", 0) or 0)}
        keep_current(hub)
        if proc is None:
            import webbrowser
            webbrowser.open(hub.url)
        else:
            proc.wait()
        if proc is None or time.monotonic() - started < 8:
            # no window of its own to wait on (an everyday browser took the page): stop when the pages go quiet
            hub.window = {}
            hub.touch()
            while time.monotonic() - hub.seen < IDLE_SECONDS:
                time.sleep(2)
    hub.closing = True  # no starting again once the window is closed
    linger(hub)
    hub.close()
    print("closed")
    return 0


# ---------------------------------------------------------------------------- the shortcut
def install() -> Path:
    """Put NocStudio in the Start menu. It starts the app with no console window."""
    runner = shutil.which("pyw") or str(Path(sys.executable).with_name("pythonw.exe"))
    args = ("-3.11 " if Path(runner).stem.lower() == "pyw" else "") + f'"{WEB.parent / "studio_app.pyw"}"'
    start = Path(os.environ.get("APPDATA") or "") / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    if not start.is_dir():
        raise StudioError(f"{start}: no Start menu folder here")
    link = start / SHORTCUT
    (start / OLD[1]).unlink(missing_ok=True)  # the shortcut this one replaces
    quote = lambda s: "'" + str(s).replace("'", "''") + "'"  # noqa: E731
    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quote(link)}); "
              f"$s.TargetPath = {quote(runner)}; $s.Arguments = {quote(args)}; "
              f"$s.WorkingDirectory = {quote(WEB.parent)}; $s.IconLocation = {quote(WEB / 'studio.ico')}; "
              f"$s.Description = 'Every project''s Studio, one window'; $s.Save()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], check=True,
                       capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as err:
        raise StudioError(f"the shortcut could not be made: {err}") from err
    return link
