"""Push: a notification on the phone and the PC when something new lands in Needs you, sent by the server that
watches the Studio, so it reaches a locked phone with no page open.

What is new is what the desktop notification (server.Watch) calls new: a batch to judge, an open ask, a note
waiting on the user. A watch on each served Studio looks every few seconds and right after a sync takes commits,
so a card filed on this machine and a card that arrives from the other copy through git are both seen. Each card
is pushed once, ever: the keys already seen are kept in push_state.json beside ui.json (out of git, with the
private key), so a restart sends nothing again, and the first look at a Studio only learns what is there.

Three ways out, each optional:

    Web Push    the browser's own (a phone's home-screen app, a desktop browser): the Push switch on the page
                subscribes that browser. Needs https, or the PC's own 127.0.0.1. Standard library only (webpush.py).
    ntfy        an ntfy topic (https://ntfy.sh/<a long secret topic>, or your own ntfy server); the ntfy app
                rings on a locked phone, and its web page or desktop app on the PC.
    webhook     a JSON POST to any address: {content, text, title, body, url, project, batch_id, key, kind}.

Settings, on the page (Push, then the two addresses: kept in ui.json), or in this kit's studio.local.toml:

    [push]
    ntfy = "https://ntfy.sh/some-long-secret-topic"
    ntfy_token = ""                      # an access token, for an ntfy server that asks for one
    ntfy_priority = 4                    # 1 to 5
    webhook = "https://example.com/hook"
    webhook_headers = { X-Push-Secret = "env:PUSH_NOTIFY_SECRET" }   # "env:NAME" reads that variable
    url = "https://apps.example.com/studio/"   # where the page is, for the links (else the page tells it)
    contact = "mailto:you@example.com"   # for Web Push services (else the page's own https address)
    every_seconds = 20

`studio.py notify` shows, sets and tests them from the command line.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import store, webpush
from .store import StudioError, iso_now, read_json, tomllib, write_json

OPENER = urllib.request.urlopen  # every request this module makes goes through it: the self-test puts its own here
AGENT = "NocStudio-push/1"
TIMEOUT = 10
MOST = 3  # more new cards than this at once (a long sync, the PC waking): one message that counts them
KEEP_DAYS = 120  # a key no longer waiting is forgotten this long after it was first seen
GONE = (404, 410)  # a Web Push subscription the browser has dropped
SAID = {"To judge": "to judge", "A question to answer": "a question", "To do": "to do", "To decide": "to decide",
        "To try": "to try", "To know": "to know", "A note to confirm": "a note to confirm", "A note waits on you": "a note"}
LOCK = threading.RLock()
STATIONS: list["Station"] = []


class PushError(StudioError):
    pass


# ------------------------------------------------------------------------------ where things are kept
def state_file() -> Path:
    """push_state.json beside ui.json: one per copy of the tool (the PC's, the server's), never in git."""
    return Path(os.environ.get("STUDIO_PUSH_STATE") or Path(store.PREFS).with_name("push_state.json"))


class _Held:
    """The state file, read and written by one process at a time (the app and a studio.cmd may share it)."""

    def __init__(self, path: Path):
        self.path, self.lock = path, path.with_name(path.name + ".lock")

    def __enter__(self) -> dict:
        LOCK.acquire()
        until = time.monotonic() + 10
        while True:
            try:
                os.close(os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                try:
                    if time.time() - self.lock.stat().st_mtime > 30:  # left by a process that died
                        self.lock.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue
                if time.monotonic() > until:
                    LOCK.release()
                    raise PushError(f"{self.lock} is held by another process") from None
                time.sleep(0.05)
            except OSError as err:
                LOCK.release()
                raise PushError(f"cannot keep push state at {self.path}: {err}") from err
        try:
            raw = read_json(self.path, {}) or {}
        except StudioError:
            raw = {}  # a broken file: start again rather than stop every notification
        self.state = raw if isinstance(raw, dict) else {}
        for key, empty in (("subs", []), ("homes", {})):
            if not isinstance(self.state.get(key), type(empty)):
                self.state[key] = empty
        self.before = json.dumps(self.state, sort_keys=True)
        return self.state

    def __exit__(self, kind, err, tb):
        try:
            if kind is None and json.dumps(self.state, sort_keys=True) != self.before:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                write_json(self.path, self.state)
                if os.name != "nt":
                    os.chmod(self.path, 0o600)  # it holds the private key
        finally:
            self.lock.unlink(missing_ok=True)
            LOCK.release()
        return False


def held() -> _Held:
    return _Held(state_file())


def peek() -> dict:
    """The state as it is now, for a view; nothing is written."""
    try:
        raw = read_json(state_file(), {}) or {}
    except StudioError:
        raw = {}
    return raw if isinstance(raw, dict) else {}


def _toml() -> dict:
    """[push] from studio.toml and studio.local.toml beside ui.json: this copy of the tool's own home."""
    out: dict = {}
    for name in ("studio.toml", "studio.local.toml"):
        path = Path(store.PREFS).with_name(name)
        if tomllib is None or not path.is_file():
            continue
        try:
            with open(path, "rb") as fh:
                got = tomllib.load(fh).get("push")
        except (OSError, ValueError):
            continue
        if isinstance(got, dict):
            out.update(got)
    return out


def _web_url(value, what: str) -> str:
    value = str(value or "").strip()
    if value and (urlsplit(value).scheme not in ("http", "https") or not urlsplit(value).netloc):
        raise PushError(f"the {what} address starts with https:// (or http://)")
    return value


def settings() -> dict:
    """Where pushes go. What the page set (ui.json) comes before studio.local.toml."""
    ui, raw = store.Studio.ui(), _toml()
    pick = lambda key, name: str(ui[key] if key in ui else raw.get(name) or "").strip()  # noqa: E731
    headers = {}
    for name, value in (raw.get("webhook_headers") or {}).items() if isinstance(raw.get("webhook_headers"), dict) else []:
        value = str(value)
        headers[str(name)] = os.environ.get(value[4:], "") if value.startswith("env:") else value
    try:
        priority = min(5, max(1, int(raw.get("ntfy_priority") or 4)))
    except (TypeError, ValueError):
        priority = 4
    try:
        every = max(2, int(raw.get("every_seconds") or 20))
    except (TypeError, ValueError):
        every = 20
    return {"ntfy": pick("push_ntfy_url", "ntfy"), "ntfy_token": str(raw.get("ntfy_token") or ""), "ntfy_priority": priority,
            "webhook": pick("push_webhook_url", "webhook"), "webhook_headers": {k: v for k, v in headers.items() if v},
            "url": str(raw.get("url") or "").strip(), "contact": str(raw.get("contact") or "").strip(), "every": every}


def set_addresses(ntfy=None, webhook=None) -> dict:
    """The ntfy topic and the webhook, as the page or `studio.py notify set` gives them; "" turns one off."""
    ui = store.Studio.ui()
    if ntfy is not None:
        ui["push_ntfy_url"] = _web_url(ntfy, "ntfy")
    if webhook is not None:
        ui["push_webhook_url"] = _web_url(webhook, "webhook")
    write_json(store.PREFS, ui)
    return view()


# ------------------------------------------------------------------------------ Web Push keys and browsers
def vapid() -> tuple[int, str]:
    """This copy's own VAPID key pair, made the first time it is needed."""
    with held() as st:
        keys = st.get("vapid") or {}
        try:
            private = int.from_bytes(webpush.unb64u(keys["private"]), "big")
            if webpush.b64u(webpush.public_of(private)) != keys.get("public"):
                raise KeyError("public")
        except (KeyError, TypeError, webpush.PushError):
            private, public = webpush.new_key()
            st["vapid"] = {"private": webpush.b64u(private.to_bytes(32, "big")), "public": webpush.b64u(public), "made": iso_now()}
        return private, st["vapid"]["public"]


def _base(value) -> str:
    try:
        value = _web_url(value, "page")
    except PushError:
        return ""
    return value if not value or value.endswith("/") else value + "/"


def subscribe(sub, base: str = "", agent: str = "") -> int:
    """Keep one browser's subscription (the object pushManager.subscribe gives). Returns how many there are."""
    if not isinstance(sub, dict):
        raise PushError("send the browser's subscription")
    endpoint = str(sub.get("endpoint") or "")
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    if urlsplit(endpoint).scheme != "https" or len(endpoint) > 2000:
        raise PushError("a push endpoint is an https address")
    try:
        webpush.decode_point(webpush.unb64u(keys.get("p256dh")))
        if len(webpush.unb64u(keys.get("auth"))) != 16:
            raise webpush.PushError("auth")
    except webpush.PushError as err:
        raise PushError("the subscription's keys are not a browser's") from err
    with held() as st:
        st["subs"] = [s for s in st["subs"] if s.get("endpoint") != endpoint]
        st["subs"].append({"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
                           "added": iso_now(), "agent": str(agent or "")[:160]})
        if _base(base):
            st["base"] = _base(base)
        return len(st["subs"])


def unsubscribe(endpoint: str) -> int:
    with held() as st:
        st["subs"] = [s for s in st["subs"] if s.get("endpoint") != str(endpoint or "")]
        return len(st["subs"])


def learn(base: str) -> None:
    """Where the page is, as the browser sees it (behind a proxy the server cannot tell), for links."""
    if _base(base) and peek().get("base") != _base(base):
        with held() as st:
            st["base"] = _base(base)


def view(endpoint: str = "") -> dict:
    cfg, st = settings(), peek()
    subs = st.get("subs") if isinstance(st.get("subs"), list) else []
    return {"ntfy": cfg["ntfy"], "webhook": cfg["webhook"], "key": (st.get("vapid") or {}).get("public", ""),
            "subscribed": len(subs), "this": bool(endpoint) and any(s.get("endpoint") == endpoint for s in subs),
            "watching": bool(STATIONS), "last": st.get("last") or None}


# ------------------------------------------------------------------------------ the message, and the three ways out
def message(project: str, items: list[dict], page: str) -> dict:
    """One notification for one card, or one that counts several. `page` is the Studio's address (absolute,
    or relative to the root a browser's service worker resolves it against)."""
    if len(items) == 1:
        x = items[0]
        kind = SAID.get(x.get("what") or "", str(x.get("what") or "").lower())
        title, body, to, tag = f"{project} · New card in Inbox", f"{x['title']} ({kind})", page + x["to"], f"{project}|{x['key']}"
    else:
        names = ", ".join(x["title"] for x in items[:MOST])
        title = f"{project} · {len(items)} new cards in Inbox"
        body, to, tag = names + (f" and {len(items) - MOST} more" if len(items) > MOST else ""), page + "#overview", f"{project}|many"
    first = items[0] if items else {}
    return {"title": title, "body": body, "url": to, "tag": tag, "project": project, "key": first.get("key", ""),
            "kind": first.get("what", ""), "batch_id": first["key"][6:] if len(items) == 1 and first.get("key", "").startswith("batch:") else ""}


def _header_text(text: str) -> str:
    """A header value ntfy reads back as UTF-8: plain ASCII as it is, anything else as an RFC 2047 word."""
    text = " ".join(str(text).split())
    return text if text.isascii() else "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def _post(url: str, data: bytes, headers: dict) -> int:
    req = urllib.request.Request(url, data=data, headers=dict({"User-Agent": AGENT}, **headers), method="POST")
    try:
        with OPENER(req, timeout=TIMEOUT) as res:
            return int(getattr(res, "status", 0) or res.getcode())
    except urllib.error.HTTPError as err:
        return int(err.code)


def ntfy_request(cfg: dict, msg: dict) -> tuple[str, bytes, dict]:
    headers = {"Title": _header_text(msg["title"]), "Priority": str(cfg["ntfy_priority"]), "Tags": "inbox_tray",
               "Content-Type": "text/plain; charset=utf-8"}
    if urlsplit(msg.get("url") or "").scheme in ("http", "https"):
        headers["Click"] = msg["url"]
    if cfg.get("ntfy_token"):
        headers["Authorization"] = "Bearer " + cfg["ntfy_token"]
    return cfg["ntfy"], msg["body"].encode("utf-8"), headers


def webhook_request(cfg: dict, msg: dict) -> tuple[str, bytes, dict]:
    link = msg["url"] if urlsplit(msg.get("url") or "").scheme in ("http", "https") else ""
    content = f"**{msg['title']}**\n{msg['body']}" + (f"\n{link}" if link else "")
    body = {"content": content[:1900], "text": content, "title": msg["title"], "body": msg["body"], "url": link,
            "project": msg["project"], "batch_id": msg["batch_id"], "key": msg["key"], "kind": msg["kind"]}
    return cfg["webhook"], json.dumps(body, ensure_ascii=False).encode("utf-8"), dict({"Content-Type": "application/json"}, **cfg["webhook_headers"])


def contact(cfg: dict, st: dict) -> str:
    """Who runs this sender, as Web Push services ask: the setting, else the page's own https address."""
    if cfg["contact"]:
        return cfg["contact"]
    for url in (cfg["url"], st.get("base") or ""):
        if urlsplit(url).scheme == "https":
            return f"https://{urlsplit(url).netloc}"
    return "mailto:nocstudio@example.com"


def deliver(msgs: list[dict], only: str = "") -> list[dict]:
    """Send each message every way that is set up; `only` keeps Web Push to that one browser (Send test).
    Returns one line per way and message, and keeps the last in the state for the page."""
    cfg, st = settings(), peek()
    subs = [s for s in st.get("subs") or [] if not only or s.get("endpoint") == only]
    out, dead = [], set()
    for msg in msgs:
        for way, build in (("ntfy", ntfy_request), ("webhook", webhook_request)):
            if not cfg[way]:
                continue
            try:
                url, data, headers = build(cfg, msg)
                code = _post(url, data, headers)
                out.append({"way": way, "ok": 200 <= code < 300, "status": code, "error": "" if 200 <= code < 300 else f"answered {code}"})
            except (OSError, ValueError) as err:
                out.append({"way": way, "ok": False, "status": 0, "error": str(getattr(err, "reason", "") or err)[:200]})
        if subs:
            try:
                private, _ = vapid()
            except PushError as err:
                out.append({"way": "web", "ok": False, "status": 0, "error": str(err)})
                subs = []
            who = contact(cfg, st)
            for sub in subs:
                if sub.get("endpoint") in dead:
                    continue
                payload = {"title": msg["title"], "body": msg["body"], "url": msg["url"], "tag": msg["tag"]}
                try:
                    code = webpush.send(sub, payload, private, who, topic=hashlib.sha256(msg["tag"].encode()).hexdigest()[:32],
                                        opener=OPENER, timeout=TIMEOUT)
                    ok = 200 <= code < 300
                    out.append({"way": "web", "ok": ok, "status": code, "to": urlsplit(sub["endpoint"]).netloc,
                                "error": "" if ok else ("this browser unsubscribed" if code in GONE else f"answered {code}")})
                    if code in GONE:
                        dead.add(sub["endpoint"])
                except (OSError, ValueError, webpush.PushError) as err:
                    out.append({"way": "web", "ok": False, "status": 0, "to": urlsplit(str(sub.get("endpoint"))).netloc,
                                "error": str(getattr(err, "reason", "") or err)[:200]})
    if out or dead:
        try:
            with held() as st2:
                if dead:
                    st2["subs"] = [s for s in st2["subs"] if s.get("endpoint") not in dead]
                if out:
                    st2["last"] = {"at": iso_now(), "title": msgs[-1]["title"] if msgs else "", "results": out[-12:]}
        except PushError:
            pass
    return out


def test(page: str = "", only: str = "") -> list[dict]:
    """A test notification, every way that is set up."""
    cfg = settings()
    if not (cfg["ntfy"] or cfg["webhook"] or any(not only or s.get("endpoint") == only for s in peek().get("subs") or [])):
        raise PushError("nothing to send to: turn Push on in this browser, or give an ntfy topic or a webhook")
    msg = {"title": "NocStudio · Test", "body": "Push works. New cards in the Inbox will arrive like this.",
           "url": page or cfg["url"] or peek().get("base") or "", "tag": "test", "project": "NocStudio", "key": "test",
           "kind": "test", "batch_id": ""}
    return deliver([msg], only=only)


# ------------------------------------------------------------------------------ what is new
def _old(stamp: str, days: int) -> bool:
    try:
        when = datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return True
    return (datetime.datetime.now(datetime.timezone.utc) - when).days > days


def look(homes: list[tuple]) -> list[dict]:
    """One look at each Studio, as (home, its page's address). Marks every card waiting now as seen, and returns
    the messages for the ones never seen before. The first look at a Studio sends nothing."""
    from .server import needs
    found = []
    for home, page in homes:
        try:
            items = needs(home)
        except (StudioError, OSError, ValueError):
            continue  # a file half written, or the folder gone: next time
        found.append((str(Path(home).resolve()), page, items))
    msgs, now = [], iso_now()
    with held() as st:
        for home, page, items in found:
            rec = st["homes"].get(home)
            current = {i["key"] for i in items}
            if not isinstance(rec, dict) or not isinstance(rec.get("keys"), dict):
                st["homes"][home] = {"keys": {k: now for k in current}, "since": now}
                continue
            keys = rec["keys"]
            new = [i for i in items if i["key"] not in keys]
            for k in current:
                keys.setdefault(k, now)
            for k in [k for k, at in keys.items() if k not in current and _old(at, KEEP_DAYS)]:
                del keys[k]
            if new:
                project = new[0].get("project") or Path(home).name
                msgs += [message(project, [i], page) for i in new] if len(new) <= MOST else [message(project, new, page)]
    return msgs


def wanted() -> bool:
    cfg = settings()
    return bool(cfg["ntfy"] or cfg["webhook"] or peek().get("subs"))


class Station:
    """The watch one server keeps on the Studios it serves: a look every few seconds, and one at once when a
    sync has taken commits (nudge). `homes` gives (home, page address) for each, at the time of the look."""

    def __init__(self, homes, every: float | None = None):
        self.homes, self.every = homes, every
        self.wake = threading.Event()
        self.stopped = False
        self.thread: threading.Thread | None = None

    def watches(self, home) -> bool:
        key = str(Path(home).resolve())
        try:
            return any(str(Path(h).resolve()) == key for h, _ in self.homes())
        except Exception:  # noqa: BLE001
            return False

    def check(self) -> list[dict]:
        msgs = look(list(self.homes()))
        return deliver(msgs) if msgs else []

    def start(self) -> "Station":
        STATIONS.append(self)

        def run():
            while not self.stopped:
                try:
                    self.check()
                except Exception as err:  # noqa: BLE001 - a notification must never take the page down
                    print(f"push: {err}", flush=True)
                self.wake.wait(self.every or settings()["every"])
                self.wake.clear()

        self.thread = threading.Thread(target=run, daemon=True, name="studio-push")
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped = True
        self.wake.set()
        if self in STATIONS:
            STATIONS.remove(self)


def nudge(home=None) -> None:
    """Look now: a sync took commits, or something was filed. Only this process's watches hear it."""
    for station in list(STATIONS):
        if home is None or station.watches(home):
            station.wake.set()


def check_once(homes: list[tuple]) -> list[dict]:
    """One look and its sends, with no watch running (`studio.py notify check`, a cron line)."""
    msgs = look(homes)
    return deliver(msgs) if msgs else []


# ------------------------------------------------------------------------------ the page's routes
def api(method: str, rest: list, data: dict | None = None, query: dict | None = None) -> tuple[int, dict]:
    """/api/push/...: GET (what is set), GET key, POST subscribe, unsubscribe, test, settings. The same on a
    Studio's page, the menu of serve-all and the app's menu."""
    data, query = data or {}, query or {}
    try:
        if method == "GET":
            endpoint = (query.get("endpoint") or [""])[0]
            if rest == []:
                return 200, view(endpoint)
            if rest == ["key"]:
                return 200, {"key": vapid()[1]}
            return 404, {"error": "no such route"}
        learn(str(data.get("base") or ""))
        if rest == ["subscribe"]:
            subscribe(data.get("subscription"), agent=str(data.get("agent") or ""))
            return 200, dict(view(str((data.get("subscription") or {}).get("endpoint") or "")), ok=True)
        if rest == ["unsubscribe"]:
            unsubscribe(str(data.get("endpoint") or ""))
            return 200, dict(view(), ok=True)
        if rest == ["settings"]:
            return 200, dict(set_addresses(ntfy=data.get("ntfy"), webhook=data.get("webhook")), ok=True)
        if rest == ["test"]:
            results = test(page=_base(data.get("page")), only=str(data.get("endpoint") or ""))
            return 200, {"ok": any(r["ok"] for r in results), "results": results}
        return 404, {"error": "no such route"}
    except StudioError as err:
        return 400, {"error": str(err)}
