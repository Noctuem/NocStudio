"""The Studio store.

Every record is a plain file under one folder, the studio home. Nothing here
needs a database, a network or a package outside the standard library.

    <home>/
      studio.toml                 settings the user may edit
      studio.local.toml           settings for this copy alone, kept out of git (a server's copy, sync.py)
      batches/<id>/batch.json     what was asked, the candidates, how each was made
      batches/<id>/files/...      the candidate files
      batches/<id>/draft.json     the user's verdict while they are still judging
      batches/<id>/verdict.json   the user's verdict, once they press Submit
      batches/<id>/result.json    what was done with the verdict
      slots/<slot>.json           one per thing the project needs (a model, a sound...)
      library/<slot>/v<n>/...     the approved masters, with where they came from
      decisions/decisions.jsonl   every ruling, in the user's words, append only
      test_runs/triage.json       what happened to each test-run note
      overview/roadmap.json       the milestones, each with its steps
      overview/now.json           the goal, the current build, what is next
      overview/hands.json         what waits on the user: things to do and questions to answer
      notes/N-<n>.json            what the user typed into the notes box, and what became of each (notes.py)
      overview/lanes.json, events.jsonl, days.json    work in progress, the log, a snapshot a day (board.py)
      live/<session>.json         what each Claude Code session is doing now (tool/hook.py); not history
      motions/<id>.glb            a character with its motions baked in as clips, by the project itself
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import notes as notebox

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None

SCHEMA = 1
KINDS = ("image", "texture", "model", "audio", "video", "text", "in_app", "question", "mixed")
MODES = ("pick", "rate", "question")
CALLS = {
    "pick": ("winner", "keep", "redo", "reject"),
    "rate": ("approve", "redo", "reject"),
    "question": ("winner",),
}
ACTIONS = {
    "pick": ("ship", "ship_and_iterate", "another_round", "park"),
    "rate": ("ship", "ship_and_iterate", "another_round", "park"),
    "question": ("answer", "park"),
}
SLOT_STATUS = ("needed", "placeholder", "in_review", "approved", "in_use", "parked")
# Names from when the tool was built for one game. Still read, never written; `studio.py migrate` rewrites a home.
OLD_STATUS = {"in_game": "in_use"}
OLD_KIND = {"ingame": "in_app"}
OLD_CONFIG = {"game_repo": "project_repo", "playtests": "test_runs"}
OLD_SOURCE = {"playtest": "test_run"}
TRIAGE_STATUS = ("open", "planned", "fixed", "wontfix", "question")
MILESTONE_STATUS = ("done", "current", "next", "later", "parked")
EDIT_MAX = 400_000  # characters of the user's own version of a text candidate
MARK_COLOURS = ("red", "yellow", "green", "blue", "purple")  # the user's marks on a picture or a model, in this order
MARK_LIMIT = 200_000  # face numbers or stroke points kept on one candidate
MARK_PICTURE_MAX = 16 * 1024 * 1024
TIMELINE_KINDS = ("sound", "video")  # marks on these are moments and stretches of time, each with its own note
MARK_TAGS = ("change", "cut", "keep")  # what a mark on a sound or a clip asks for; keep is a fence around that part
MARK_SPANS = 40  # marks kept on one sound or clip
MARK_ID = re.compile(r"m[0-9]{1,6}")  # a mark's own name: given once by the page, and the name of its picture
MARK_SHOT = re.compile(r"m[0-9]{1,6}(-middle|-end)?")  # a mark's own picture: its first frame, and with a box its middle and last ones
BOX_PARTS = (("-middle", "middle"), ("-end", "last"))  # the pictures of a box on a stretch besides its first frame, and what they show
VOICE_KEY = re.compile(r"m[0-9]{1,6}|red|yellow|green|blue|purple|note")  # what a spoken note is on: a mark on a sound or a clip, a colour, or the candidate's own note
VOICE_EXT = ("weba", "webm", "m4a", "mp4", "aac", "ogg", "oga", "opus", "mp3", "wav")  # what a browser records in, by the name it is kept under
VOICE_MAX = 32 * 1024 * 1024
VOICE_FRESH = 120  # seconds a recording is safe from pruning: the draft that names it is still on its way
BOX_LEAST = 0.005  # a box narrower or lower than this share of the frame cannot be seen, and is dropped
BOX_SAY = ("A mark on a clip may carry a box: the part of the screen the user points at, on screen for the whole of that "
           "mark. Its place is given as shares of the frame from its top left corner (left, top, width, height), and its "
           "pictures show it drawn on the mark's first, middle and last frames. The note is about what is in the box.")
HAND_STATUS = ("open", "later", "done", "parked")  # later: the user's, but nothing waits on it yet
HAND_KINDS = ("action", "decision", "play", "info")  # something to do, a question to answer, a build to try, a thing to know
# how the user likes the page: one answer for every Studio here (STUDIO_PREFS names another file, for a test)
PREFS = Path(os.environ.get("STUDIO_PREFS") or Path(__file__).resolve().parents[2] / "ui.json")
MOVE_IN = Path(__file__).resolve().parents[2] / "docs" / "MOVE-IN.md"  # the guide an agent follows to move a project in
NOTE_KINDS, NOTE_CONFIRMED = notebox.KINDS, notebox.CONFIRMED
SAMPLE = "sample-"  # a batch id that starts so is made-up: kept under samples/, never counted or acted on

EXT_KIND = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "image",
    ".glb": "model", ".gltf": "model",
    ".wav": "audio", ".ogg": "audio", ".mp3": "audio", ".flac": "audio",
    ".mp4": "video", ".webm": "video",
    ".md": "text", ".txt": "text",
}

DEFAULT_CONFIG = {
    "project": "Untitled project",
    "project_repo": "",
    "port": 8770,
    "review": {"max_candidates": 6, "max_open_batches": 8},
    "checks": {
        "audio": {"max_peak_dbfs": -20.0, "max_seconds": 3.0, "sample_width_bits": 16},
        "model": {"max_triangles": 5000},
        "texture": {"max_size": 2048, "power_of_two": True},
        "image": {"min_width": 512},
        "file": {"max_mb": 64},
    },
    "recipes": {},
    "test_runs": {"dirs": []},
    "notes": {"after_minutes": 10},
}


class StudioError(Exception):
    """A problem the person at the keyboard can fix; the message says how."""


def clean_voice(raw, key: str) -> dict | None:
    """A spoken note as the verdict keeps it: the recording's name beside the marks, its length, and the words as
    they were transcribed (the note itself holds the words as the user left them)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("file"), str):
        return None
    stem, _, ext = raw["file"].rpartition(".")
    if stem != key or ext not in VOICE_EXT or not VOICE_KEY.fullmatch(key):
        return None
    out = {"file": raw["file"]}
    sec = raw.get("seconds")
    if isinstance(sec, (int, float)) and not isinstance(sec, bool) and 0 < sec <= 3600:
        out["seconds"] = round(float(sec), 1)
    if isinstance(raw.get("text"), str) and raw["text"].strip():
        out["text"] = raw["text"].strip()[:8000]
    return out


def clean_marks(raw) -> dict | None:
    """The user's marks on a candidate, as the page sends them: a note and a place for each colour, and the
    strokes (on a picture, or over a model's surface), and the face numbers of a model marked by faces. Anything
    else is dropped."""
    if isinstance(raw, dict) and raw.get("kind") in TIMELINE_KINDS:
        return clean_timeline(raw)
    if not isinstance(raw, dict) or raw.get("kind") not in ("image", "model"):
        return None
    pick = lambda d, n: {c: str(v).strip()[:n] for c, v in (d or {}).items() if c in MARK_COLOURS and isinstance(v, str)}  # noqa: E731
    notes, where = pick(raw.get("notes"), 4000), pick(raw.get("where"), 800)
    out, budget = {"kind": raw["kind"], "notes": notes, "where": where}, MARK_LIMIT
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    if raw["kind"] == "image":
        strokes = []
        for s in raw.get("strokes") or []:
            if budget <= 0:
                break
            if not isinstance(s, dict) or s.get("c") not in MARK_COLOURS + ("erase",):
                continue
            pts = [[int(p[0]), int(p[1])] for p in s.get("p") or [] if isinstance(p, list) and len(p) == 2 and num(p[0]) and num(p[1])][:budget]
            budget -= len(pts)
            r = float(s["r"]) if num(s.get("r")) and 0 < s["r"] < 100_000 else 1.0
            if pts:
                strokes.append({"c": s["c"], "r": r, "p": pts})
        out["strokes"] = strokes
        size = raw.get("size")
        if isinstance(size, list) and len(size) == 2 and all(num(x) and x > 0 for x in size):
            out["size"] = [int(size[0]), int(size[1])]
    else:
        faces, meshes = {}, {}
        for key, by in (raw.get("faces") or {}).items():
            if not isinstance(by, dict):
                continue
            kept = {}
            for c, ids in by.items():
                if c in MARK_COLOURS and isinstance(ids, list) and budget > 0:
                    ints = sorted({int(f) for f in ids if num(f) and f >= 0})[:budget]
                    budget -= len(ints)
                    if ints:
                        kept[c] = ints
            if kept:
                faces[str(key)[:20]] = kept
                meshes[str(key)[:20]] = str((raw.get("meshes") or {}).get(key) or key)[:200]
        strokes = []  # paint over the surface: points in a mesh's own space (x, y, z, then the way to the eye from it), six numbers each
        tidy = lambda x: int(x) if x == int(x) else x  # noqa: E731
        for s in raw.get("strokes") or []:
            if budget <= 0:
                break
            if not isinstance(s, dict) or s.get("c") not in MARK_COLOURS + ("erase",) or not isinstance(s.get("m"), (str, int)) \
                    or not num(s.get("r")) or not 0 < s["r"] < 100_000 or not isinstance(s.get("p"), list):
                continue
            flat = s["p"][:min(len(s["p"]) // 6, budget) * 6]
            if not flat or not all(num(x) and abs(x) < 1e9 for x in flat):
                continue
            budget -= len(flat) // 6
            key = str(s["m"])[:20]
            pts = [tidy(float(f"{x:.7g}") if i % 6 < 3 else round(float(x), 2)) for i, x in enumerate(flat)]
            strokes.append(dict({"c": s["c"], "r": float(f"{s['r']:.4g}"), "m": key, "p": pts}, **({"j": 1} if s.get("j") else {})))
            meshes.setdefault(key, str((raw.get("meshes") or {}).get(key) or key)[:200])
        if strokes:
            out["strokes"] = strokes
        out["faces"], out["meshes"] = faces, meshes
        moments = {}  # a colour painted on a moving model: the motion and the moment, in seconds
        for c, mo in (raw.get("moments") or {}).items():
            if c in MARK_COLOURS and isinstance(mo, dict) and isinstance(mo.get("clip"), str) and num(mo.get("t")) and num(mo.get("length")):
                moments[c] = {"clip": mo["clip"][:200], "t": round(float(mo["t"]), 3), "length": round(float(mo["length"]), 3)}
        if moments:
            out["moments"] = moments
    voice = {c: v for c in MARK_COLOURS for v in [clean_voice((raw.get("voice") or {}).get(c), c) if isinstance(raw.get("voice"), dict) else None] if v}
    if voice:  # a note spoken on a colour: the recording, beside the marks' pictures
        out["voice"] = voice
        for c in voice:
            notes.setdefault(c, "")
    return out if notes or where else None


def clean_tempo(raw) -> dict | None:
    """A tempo as it is kept: beats a minute, beats to the bar, and the second the first bar starts at."""
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")  # noqa: E731
    if not isinstance(raw, dict) or not num(raw.get("bpm")) or not 20 <= raw["bpm"] <= 400:
        return None
    beats, first = raw.get("beats", 4), raw.get("first", 0.0)
    return {"bpm": round(float(raw["bpm"]), 3), "beats": int(beats) if num(beats) and 1 <= int(beats) <= 32 else 4,
            "first": round(float(first), 3) if num(first) and 0 <= first <= 86400 else 0.0}


def clean_timeline(raw: dict) -> dict | None:
    """The user's marks on a sound or a clip, as the page sends them: moments and stretches of time, each with its
    own note, colour and kind (change, cut or keep); on a clip a mark may carry paint on its first frame. Anything
    else is dropped. A mark with no note is kept: a Keep or a Cut says something by itself."""
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")  # noqa: E731
    video = raw["kind"] == "video"
    length = round(float(raw["length"]), 3) if num(raw.get("length")) and 0 < raw["length"] <= 86400 else 0.0
    out = {"kind": raw["kind"], "file": str(raw.get("file") or "")[:300], "length": length}
    if video:
        if num(raw.get("fps")) and 1 <= raw["fps"] <= 1000:
            out["fps"] = round(float(raw["fps"]), 3)
        size = raw.get("size")
        if isinstance(size, list) and len(size) == 2 and all(num(x) and 0 < x <= 100_000 for x in size):
            out["size"] = [int(size[0]), int(size[1])]
    tempo = clean_tempo(raw.get("tempo"))
    if tempo:
        out["tempo"] = tempo
    spans, seen, budget = [], set(), MARK_LIMIT
    for s in raw.get("spans") or []:
        if len(spans) >= MARK_SPANS:
            break
        if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not MARK_ID.fullmatch(s["id"]) or s["id"] in seen:
            continue
        if not num(s.get("t0")):
            continue
        top = length or 86400.0
        t0 = min(top, max(0.0, float(s["t0"])))
        t1 = min(top, max(0.0, float(s["t1"]))) if num(s.get("t1")) else t0
        t0, t1 = round(min(t0, t1), 3), round(max(t0, t1), 3)
        span = {"id": s["id"], "c": s["c"] if s.get("c") in MARK_COLOURS else MARK_COLOURS[0],
                "tag": s["tag"] if s.get("tag") in MARK_TAGS else MARK_TAGS[0], "t0": t0, "t1": t1,
                "note": s["note"].strip()[:4000] if isinstance(s.get("note"), str) else "",
                "where": s["where"].strip()[:800] if isinstance(s.get("where"), str) else ""}
        if not video and isinstance(s.get("facts"), dict):  # what the page measured in that stretch of the sound: plain numbers
            facts = {}
            for key, val in list(s["facts"].items())[:40]:
                if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", key):
                    continue
                if isinstance(val, bool) or num(val):
                    facts[key] = val if isinstance(val, bool) else round(float(val), 3)
                elif isinstance(val, list) and len(val) <= 8 and all(num(x) for x in val):
                    facts[key] = [round(float(x), 3) for x in val]
            if facts:
                span["facts"] = facts
        if video and clean_box(s.get("box")):  # a part of the picture, on screen for the whole of the mark
            span["box"] = clean_box(s["box"])
        if video:  # paint on the frame at the mark's start, in the clip's own pixels
            strokes = []
            for k in s.get("strokes") or []:
                if budget <= 0:
                    break
                if not isinstance(k, dict) or k.get("c") not in MARK_COLOURS + ("erase",):
                    continue
                pts = [[int(p[0]), int(p[1])] for p in k.get("p") or [] if isinstance(p, list) and len(p) == 2 and num(p[0]) and num(p[1])][:budget]
                budget -= len(pts)
                if pts:
                    strokes.append({"c": k["c"], "r": float(k["r"]) if num(k.get("r")) and 0 < k["r"] < 100_000 else 1.0, "p": pts})
            if strokes:
                span["strokes"] = strokes
        if clean_voice(s.get("voice"), s["id"]):  # a note spoken on this mark
            span["voice"] = clean_voice(s["voice"], s["id"])
        seen.add(s["id"])
        spans.append(span)
    spans.sort(key=lambda x: (x["t0"], x["t1"], int(x["id"][1:])))  # in time order: the page numbers them 1, 2, 3 this way
    out["spans"] = spans
    return out if spans else None


def clean_box(raw) -> dict | None:
    """A box on a clip's picture as shares of the frame from its top left corner, cut to the frame; one that is no box,
    or too small to see, is dropped."""
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")  # noqa: E731
    if not isinstance(raw, dict) or not all(num(raw.get(k)) for k in ("left", "top", "width", "height")):
        return None
    fit = lambda x: min(1.0, max(0.0, float(x)))  # noqa: E731
    x0, x1 = fit(raw["left"]), fit(raw["left"] + raw["width"])
    y0, y1 = fit(raw["top"]), fit(raw["top"] + raw["height"])
    if x1 - x0 < BOX_LEAST or y1 - y0 < BOX_LEAST:
        return None
    return {"left": round(x0, 4), "top": round(y0, 4), "width": round(x1 - x0, 4), "height": round(y1 - y0, 4)}


def box_text(row: dict, marks: dict) -> str:
    """Where a mark's box sits on the clip, and when it is on screen, in a line."""
    b, say = row["box"], lambda t: f"{t:.2f} s"  # noqa: E731
    line = f"left {b['left']:.3f}, top {b['top']:.3f}, width {b['width']:.3f}, height {b['height']:.3f} of the frame"
    if marks.get("size"):
        w, h = marks["size"]
        line += (f" (x {round(b['left'] * w)} to {round((b['left'] + b['width']) * w)},"
                 f" y {round(b['top'] * h)} to {round((b['top'] + b['height']) * h)} of {w} x {h})")
    if row["t1"] > row["t0"]:
        return line + f"; on screen from {say(row['t0'])} to {say(row['t1'])}, the whole of the mark"
    return line + f"; on screen at {say(row['t0'])} only"


def marks_say(marks) -> bool:
    """Whether the marks on a clip or a sound say anything by themselves: a note, a Cut or a Keep."""
    spans = (marks or {}).get("spans") if isinstance(marks, dict) else None
    return any(isinstance(s, dict) and (s.get("note") or s.get("voice") or s.get("tag") in ("cut", "keep")) for s in spans or [])


def clock(t: float) -> str:
    """A time on a sound, as the page writes it: 0:03.20."""
    t = round(max(0.0, float(t)), 2)
    return f"{int(t // 60)}:{t % 60:05.2f}"


def span_head(row: dict, on: str) -> str:
    """One mark on a clip or a sound in a line: its number, KEEP or CUT in capitals, when, and its colour."""
    tag = {"keep": "KEEP", "cut": "CUT"}.get(row.get("tag"), "change")
    say = (lambda t: f"{t:.2f} s") if on == "video" else clock
    if row["t1"] > row["t0"]:
        when = f"{say(row['t0'])} to {say(row['t1'])} ({row['t1'] - row['t0']:.2f} s)"
    else:
        when = f"at {say(row['t0'])}"
    return f"{row['number']}. {tag}, {when}, {row['colour']}"


def fresh_slot(slot):
    """A slot under today's names, whatever names it was saved with."""
    if not isinstance(slot, dict):
        return slot
    for key in ("status", "previous_status"):
        if slot.get(key) in OLD_STATUS:
            slot[key] = OLD_STATUS[slot[key]]
    if slot.get("kind") in OLD_KIND:
        slot["kind"] = OLD_KIND[slot["kind"]]
    if "game_path" in slot:
        old = slot.pop("game_path")
        slot["project_path"] = slot.get("project_path") or old
    return slot


def fresh_batch(batch):
    """A batch under today's names, whatever names it was saved with."""
    if not isinstance(batch, dict):
        return batch
    for item in [batch] + [c for c in batch.get("candidates") or [] if isinstance(c, dict)]:
        if item.get("kind") in OLD_KIND:
            item["kind"] = OLD_KIND[item["kind"]]
    return batch


def iso_now() -> str:
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    return now.isoformat().replace("+00:00", "Z")


def today() -> str:
    return datetime.date.today().isoformat()


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "item"


def read_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as err:
        raise StudioError(f"{path}: not valid JSON ({err})") from err


def write_json(path: Path, data) -> None:
    """Write whole and at once: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def file_kind(path: str, batch_kind: str = "") -> str:
    kind = EXT_KIND.get(Path(path).suffix.lower(), "file")
    if kind == "image" and batch_kind == "texture":
        return "texture"
    return kind


def safe_id(text: str, what: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", text or ""):
        raise StudioError(f"{what} {text!r}: use letters, digits, dot, dash and underscore only")
    return text


class Studio:
    def __init__(self, home):
        self.home = Path(home).resolve()
        if not self.home.is_dir():
            raise StudioError(f"studio home {self.home} does not exist; run: studio.py init {self.home}")
        self.batches_dir = self.home / "batches"
        self.slots_dir = self.home / "slots"
        self.library_dir = self.home / "library"
        self.decisions_file = self.home / "decisions" / "decisions.jsonl"
        self.triage_file = self.home / "test_runs" / "triage.json"
        if not self.triage_file.exists() and (self.home / "playtests" / "triage.json").exists():
            self.triage_file = self.home / "playtests" / "triage.json"  # a home not yet migrated
        self.overview_dir = self.home / "overview"
        self.notes_dir = self.home / "notes"
        self.motions_dir = self.home / "motions"
        self.samples_dir = self.home / "samples"
        self.config = self._load_config()

    # ------------------------------------------------------------------ setup
    @staticmethod
    def init(home, project: str = "", project_repo: str = "") -> "Studio":
        home = Path(home).resolve()
        for sub in ("batches", "slots", "library", "decisions", "test_runs", "overview", "motions"):
            (home / sub).mkdir(parents=True, exist_ok=True)
        cfg = home / "studio.toml"
        if not cfg.exists():
            cfg.write_text(DEFAULT_TOML.format(project=project or "Untitled project",
                                               project_repo=project_repo.replace("\\", "/")),
                           encoding="utf-8", newline="\n")
        ignore = home / ".gitignore"
        if not ignore.exists():
            ignore.write_text("# drafts are the user's unfinished thoughts; everything else is history\n"
                              "draft.json\n*.tmp\n__pycache__/\n# settings for one copy alone\nstudio.local.toml\n", encoding="utf-8", newline="\n")
        attrs = home / ".gitattributes"
        if not attrs.exists():
            attrs.write_text("* text=auto eol=lf\n"
                             "decisions/decisions.jsonl merge=union\n"
                             "*.glb binary\n*.wav binary\n*.png binary\n*.jpg binary\n*.mp4 binary\n",
                             encoding="utf-8", newline="\n")
        return Studio(home)

    def _load_config(self) -> dict:
        config = merge(DEFAULT_CONFIG, {})
        for path in (self.home / "studio.toml", self.home / "studio.local.toml"):  # the second: this copy's own
            if not path.exists():
                continue
            if tomllib is None:
                raise StudioError("Python 3.11 or newer is needed to read studio.toml")
            try:
                with open(path, "rb") as fh:
                    raw = tomllib.load(fh)
                for old, new in OLD_CONFIG.items():
                    if old in raw:
                        raw.setdefault(new, raw.pop(old))
                recipes = raw.get("recipes")
                for old, new in OLD_KIND.items():
                    if isinstance(recipes, dict) and old in recipes:
                        recipes.setdefault(new, recipes.pop(old))
                config = merge(config, raw)
            except tomllib.TOMLDecodeError as err:
                raise StudioError(f"{path}: {err}") from err
        if not re.fullmatch(r"[a-z]{0,3}", str(config.get("site") or "")):
            raise StudioError("site is up to three lowercase letters, such as p")
        return config

    def _next_id(self, prefix: str, ids) -> str:
        """The next number, with this copy's letter after it when it has one, so two copies never clash (sync.py)."""
        numbers = [int(m.group(1)) for i in ids if (m := re.fullmatch(prefix + r"-(\d+)[a-z]*", i or ""))]
        return f"{prefix}-{(max(numbers) if numbers else 0) + 1:04d}{self.config.get('site') or ''}"

    def repo_root(self, override: str = "") -> Path | None:
        root = override or self.config.get("project_repo") or ""
        if not root:
            return None
        path = Path(root)
        return path if path.is_absolute() else (self.home / path).resolve()

    def migrate(self, dry_run: bool = False) -> list[str]:
        """Rewrite this home's files under today's names (in_use, project_path, in_app, project_repo,
        test_runs). The decisions log is left as it was written; it is read under the new names."""
        changed = []
        # the two made-up samples whose words were about a game: made again rather than renamed
        stale = [d for d in (self.samples_dir / (SAMPLE + "in-game"), self.samples_dir / (SAMPLE + "motions"))
                 if (d / "batch.json").exists() and '"ingame"' in (d / "batch.json").read_text(encoding="utf-8")]
        changed += stale
        if not dry_run:
            for d in stale:
                shutil.rmtree(d)
        for path in sorted(self.slots_dir.glob("*.json")) if self.slots_dir.is_dir() else []:
            raw = read_json(path)
            if isinstance(raw, dict) and fresh_slot(json.loads(json.dumps(raw))) != raw:
                changed.append(path)
                if not dry_run:
                    write_json(path, fresh_slot(raw))
        for root in (self.batches_dir, self.samples_dir):
            for path in sorted(root.glob("*/batch.json")) if root.is_dir() else []:
                if path.parent in stale:
                    continue
                raw = read_json(path)
                if isinstance(raw, dict) and fresh_batch(json.loads(json.dumps(raw))) != raw:
                    changed.append(path)
                    if not dry_run:
                        write_json(path, fresh_batch(raw))
        lines = [(re.compile(r"^game_repo(\s*=)", re.M), r"project_repo\1"),
                 (re.compile(r"^\[playtests\]", re.M), "[test_runs]"),
                 (re.compile(r"^\[recipes\.ingame\]", re.M), "[recipes.in_app]"),
                 (re.compile(r"^# Folders the (?:game|project) writes playtest sessions into", re.M),
                  "# Folders the project writes test-run sessions into"),
                 (re.compile(r"Playtests tab"), "Test runs tab")]
        for path in (self.home / "studio.toml", self.home / "studio.local.toml"):
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            new = text
            for pattern, to in lines:
                new = pattern.sub(to, new)
            if new != text:
                changed.append(path)
                if not dry_run:
                    path.write_text(new, encoding="utf-8", newline="\n")
        old = self.home / "playtests"
        if old.is_dir():
            changed.append(old)
            if not dry_run:
                target = self.home / "test_runs"
                target.mkdir(exist_ok=True)
                for item in old.iterdir():
                    if not (target / item.name).exists():
                        shutil.move(str(item), str(target / item.name))
                if not any(old.iterdir()):
                    old.rmdir()
                self.triage_file = target / "triage.json"
        if not dry_run:
            self.config = self._load_config()
            if stale:
                from . import samples
                samples.build(self)
        return [p.relative_to(self.home).as_posix() for p in changed]

    # ---------------------------------------------------------------- batches
    def batch_dir(self, batch_id: str) -> Path:
        name = safe_id(batch_id, "batch")
        return (self.samples_dir if name.startswith(SAMPLE) else self.batches_dir) / name

    def sample_ids(self) -> list[str]:
        """Made-up batches for trying the page on. No other listing holds them."""
        if not self.samples_dir.is_dir():
            return []
        return sorted(p.name for p in self.samples_dir.iterdir()
                      if p.name.startswith(SAMPLE) and (p / "batch.json").is_file())

    def batch_ids(self) -> list[str]:
        if not self.batches_dir.is_dir():
            return []
        return sorted(p.name for p in self.batches_dir.iterdir() if (p / "batch.json").is_file())

    def load_batch(self, batch_id: str) -> dict:
        folder = self.batch_dir(batch_id)
        batch = fresh_batch(read_json(folder / "batch.json"))
        if batch is None:
            raise StudioError(f"no batch {batch_id!r}; see: studio.py status")
        batch["verdict"] = read_json(folder / "verdict.json")
        batch["draft"] = read_json(folder / "draft.json")
        batch["result"] = read_json(folder / "result.json")
        batch["status"] = self._status(batch)
        return batch

    @staticmethod
    def _status(batch: dict) -> str:
        if batch.get("result"):
            return "processed"
        if batch.get("verdict"):
            return "submitted"
        if batch.get("withdrawn"):
            return "withdrawn"
        if not batch.get("ready"):
            return "building"
        return "draft" if batch.get("draft") else "open"

    def save_batch(self, batch: dict) -> None:
        clean = {k: v for k, v in batch.items() if k not in ("verdict", "draft", "result", "status")}
        write_json(self.batch_dir(batch["id"]) / "batch.json", clean)

    def summary(self, batch: dict) -> dict:
        verdict = batch.get("verdict") or {}
        calls = {cid: (c or {}).get("call") for cid, c in (verdict.get("candidates") or {}).items()}
        thumb = None
        for cand in batch.get("candidates", []):
            for f in cand.get("files", []):
                if f.get("kind") in ("image", "texture"):
                    thumb = f["path"]
                    break
            if thumb:
                break
        return {
            "id": batch["id"], "title": batch.get("title", batch["id"]), "kind": batch.get("kind"),
            "sample": bool(batch.get("sample")), "order": batch.get("order", 0),
            "mode": batch.get("mode"), "slot": batch.get("slot"), "round": batch.get("round", 1),
            "parent": batch.get("parent"), "ask": batch.get("ask", ""), "status": batch["status"],
            "created": batch.get("created"), "filed": batch.get("filed"),
            "count": len(batch.get("candidates", [])), "thumb": thumb,
            "action": verdict.get("action"), "submitted": verdict.get("submitted"),
            "winners": [cid for cid, call in calls.items() if call in ("winner", "approve")],
            "processed": (batch.get("result") or {}).get("processed"),
            "next_batch": (batch.get("result") or {}).get("next_batch"),
            "problems": sum(1 for c in batch.get("candidates", [])
                            for chk in c.get("checks", []) if chk.get("level") in ("warn", "error")),
        }

    def new_batch(self, slug: str, *, title: str = "", kind: str = "", mode: str = "", slot: str = "",
                  ask: str = "", look_at: list[str] | None = None, brief: str = "", parent: str = "",
                  max_winners: int | None = None, targets: dict | None = None, dest: str = "",
                  steps: list[str] | None = None, launch: str = "", date: str = "",
                  filed_by: str = "", round_no: int = 0, sample: bool = False) -> dict:
        base: dict = {}
        if parent:
            base = self.load_batch(parent)
        round_no = round_no or (int(base.get("round", 1)) + 1 if parent else 1)
        kind = kind or base.get("kind") or ""
        if kind not in KINDS:
            raise StudioError(f"--kind must be one of: {', '.join(KINDS)}")
        mode = mode or base.get("mode") or ("question" if kind == "question" else "pick")
        if mode not in MODES:
            raise StudioError(f"--mode must be one of: {', '.join(MODES)}")
        batch_id = f"{date or today()}-{slugify(slug)}-r{round_no}"
        if sample:
            batch_id = SAMPLE + slugify(slug)
        elif batch_id.startswith(SAMPLE):
            raise StudioError(f"a batch id may not start with {SAMPLE!r}: that names a sample")
        folder = self.batch_dir(batch_id)
        if (folder / "batch.json").exists():
            raise StudioError(f"batch {batch_id} already exists")
        base_import = base.get("import") or {}
        batch = {
            "schema": SCHEMA,
            "id": batch_id,
            "title": title or (re.sub(r",? round \d+$", "", base.get("title", "")) + f", round {round_no}"
                               if base.get("title") else slug),
            "kind": kind,
            "mode": mode,
            "max_winners": max_winners if max_winners is not None else base.get("max_winners", 1),
            "slot": slot or base.get("slot", ""),
            "round": round_no,
            "parent": parent or None,
            "created": iso_now(),
            "filed": None,
            "filed_by": filed_by or "claude-code",
            "ready": False,
            "ask": ask or base.get("ask", ""),
            "look_at": look_at if look_at else base.get("look_at", []),
            "brief": brief or "",
            "targets": targets if targets else base.get("targets", {}),
            "launch": launch or base.get("launch", ""),
            "context": [],
            "candidates": [],
            "import": {"dest": dest or base_import.get("dest", ""),
                       "steps": steps if steps else base_import.get("steps", [])},
            "checks": [],
        }
        if sample:
            batch["sample"] = True
        (folder / "files").mkdir(parents=True, exist_ok=True)
        self.save_batch(batch)
        return batch

    def _editable(self, batch_id: str) -> dict:
        batch = self.load_batch(batch_id)
        if batch["status"] in ("submitted", "processed"):
            raise StudioError(f"batch {batch_id} is already judged; a change is a new round "
                              f"(studio.py new ... --parent {batch_id})")
        return batch

    def add_candidate(self, batch_id: str, files: list, *, cid: str = "", title: str = "",
                      summary: str = "", label: str = "", body: str = "", recommended: bool = False,
                      made_with: dict | None = None, slot: str = "", dest: str = "", motion: str = "",
                      tempo: dict | None = None) -> dict:
        batch = self._editable(batch_id)
        if tempo and not clean_tempo(tempo):
            raise StudioError("a tempo is 20 to 400 beats a minute; give it as --bpm 120")
        if motion:
            self.motion_ref(motion, sample=bool(batch.get("sample")))
        taken = {c["id"] for c in batch["candidates"]}
        if not cid:
            cid = next(ch for ch in "abcdefghijklmnopqrstuvwxyz" if ch not in taken)
        safe_id(cid, "candidate id")
        if cid in taken:
            raise StudioError(f"batch {batch_id} already has a candidate {cid!r}")
        folder = self.batch_dir(batch_id) / "files" / cid
        entries = []
        for src in files:
            src = Path(src)
            if not src.is_file():
                raise StudioError(f"{src}: no such file")
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, folder / src.name)
            entries.append({"path": f"files/{cid}/{src.name}", "kind": file_kind(src.name, batch["kind"]),
                            "label": src.stem.replace("_", " ")})
        self._assign_roles(entries, batch["kind"])
        cand = {"id": cid, "title": title or cid.upper(), "summary": summary, "files": entries,
                "made_with": made_with or {}, "facts": {}, "checks": []}
        if label:
            cand["label"] = label
        if body:
            cand["body"] = body
        if recommended:
            cand["recommended"] = True
        if slot:
            cand["slot"] = slot
        if dest:
            cand["dest"] = dest
        if motion:
            cand["motion"] = motion
        if tempo:  # given by the maker, never worked out: the page counts bars from it on a sound's timeline
            cand["tempo"] = clean_tempo(tempo)
        batch["candidates"].append(cand)
        batch["ready"] = False
        self.save_batch(batch)
        return cand

    @staticmethod
    def _assign_roles(entries: list, batch_kind: str) -> None:
        want = {"texture": "texture", "image": "image"}.get(batch_kind, batch_kind)
        primary = next((e for e in entries if e["kind"] == want), entries[0] if entries else None)
        for entry in entries:
            entry["role"] = "primary" if entry is primary else "extra"
        if primary and primary["kind"] not in ("image", "texture"):
            preview = next((e for e in entries if e["kind"] == "image"), None)
            if preview:
                preview["role"] = "preview"

    def carry(self, batch_id: str, from_batch: str, from_cid: str, cid: str = "") -> dict:
        """Bring a candidate the user liked into a later round, to judge new ones against."""
        source = self.load_batch(from_batch)
        old = next((c for c in source["candidates"] if c["id"] == from_cid), None)
        if old is None:
            raise StudioError(f"batch {from_batch} has no candidate {from_cid!r}")
        files = [self.batch_dir(from_batch) / f["path"] for f in old.get("files", [])]
        cand = self.add_candidate(batch_id, files, cid=cid, title=old.get("title", ""),
                                  summary=old.get("summary", ""), label=old.get("label", ""),
                                  body=old.get("body", ""), made_with=old.get("made_with"), tempo=old.get("tempo"))
        batch = self.load_batch(batch_id)
        for c in batch["candidates"]:
            if c["id"] == cand["id"]:
                c["carried_from"] = f"{from_batch}/{from_cid}"
        self.save_batch(batch)
        return cand

    def add_context(self, batch_id: str, src, label: str = "") -> None:
        batch = self._editable(batch_id)
        src = Path(src)
        if not src.is_file():
            raise StudioError(f"{src}: no such file")
        folder = self.batch_dir(batch_id) / "files" / "_context"
        folder.mkdir(parents=True, exist_ok=True)
        name, n = src.name, 2
        while (folder / name).exists():  # two pictures of one name never overwrite each other
            name, n = f"{src.stem}_{n}{src.suffix}", n + 1
        shutil.copy2(src, folder / name)
        batch.setdefault("context", []).append({"path": f"files/_context/{name}",
                                                "kind": file_kind(src.name), "label": label or src.stem})
        self.save_batch(batch)

    def publish(self, batch_id: str, force: bool = False) -> dict:
        """Run the checks; a batch reaches the user's inbox only when none of them is an error."""
        from . import checks
        batch = self._editable(batch_id)
        report = checks.check_batch(self, batch)
        batch["ready"] = force or not report["errors"]
        if batch["ready"] and not batch.get("filed"):
            batch["filed"] = iso_now()
        self.save_batch(batch)
        if batch["ready"]:
            for slot_id in {batch.get("slot")} | {c.get("slot") for c in batch["candidates"]}:
                slot = self.slot(slot_id) if slot_id else None
                if slot and slot.get("status") in ("needed", "placeholder", "approved", "in_use"):
                    slot["previous_status"] = slot["status"]
                    slot["status"] = "in_review"
                    slot["open_batch"] = batch_id
                    self.save_slot(slot)
        report["ready"] = batch["ready"]
        return report

    # ---------------------------------------------------------------- verdicts
    def marks_picture(self, batch_id: str, cid: str) -> Path:
        """The picture of the user's marks on one candidate, with a legend: what Claude looks at."""
        return self.batch_dir(batch_id) / "marks" / f"{safe_id(cid, 'candidate')}.png"

    def put_marks_picture(self, batch_id: str, cid: str, data: bytes) -> None:
        """Keep the page's picture of the marks; an empty one means there are none any more."""
        batch = self.load_batch(batch_id)
        if batch["status"] == "processed":
            raise StudioError("this batch is closed")
        if cid not in [c["id"] for c in batch.get("candidates", [])]:
            raise StudioError(f"no candidate {cid!r} in {batch_id}")
        path = self.marks_picture(batch_id, cid)
        if not data:
            path.unlink(missing_ok=True)
            return
        if len(data) > MARK_PICTURE_MAX or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise StudioError("send the marks as a PNG of at most 16 MB")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def mark_picture(self, batch_id: str, cid: str, span: str) -> Path:
        """The picture of one mark on a clip or a sound: what is at its start, large enough to see. With a box on a
        stretch, m3-middle and m3-end are its middle and last frames."""
        if not MARK_SHOT.fullmatch(str(span)):
            raise StudioError(f"{span!r} is not a mark; a mark is named m1, m2 and so on")
        return self.batch_dir(batch_id) / "marks" / safe_id(cid, "candidate") / f"{span}.png"

    def put_mark_picture(self, batch_id: str, cid: str, span: str, data: bytes) -> None:
        """Keep the page's picture of one mark; an empty one takes it away."""
        batch = self.load_batch(batch_id)
        if batch["status"] == "processed":
            raise StudioError("this batch is closed")
        if cid not in [c["id"] for c in batch.get("candidates", [])]:
            raise StudioError(f"no candidate {cid!r} in {batch_id}")
        path = self.mark_picture(batch_id, cid, span)
        if not data:
            path.unlink(missing_ok=True)
            return
        if len(data) > MARK_PICTURE_MAX or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise StudioError("send the mark's picture as a PNG of at most 16 MB")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def _prune_mark_pictures(self, batch: dict, verdict: dict) -> None:
        """Throw away the pictures of marks that are no longer in the verdict."""
        for cand in batch.get("candidates", []):
            folder = self.batch_dir(batch["id"]) / "marks" / cand["id"]
            if not folder.is_dir():
                continue
            marks = (verdict["candidates"].get(cand["id"]) or {}).get("marks") or {}
            live = {s["id"] + part for s in marks.get("spans") or [] for part in ("",) + (tuple(p for p, _ in BOX_PARTS) if s.get("box") else ())}
            for path in folder.glob("*.png"):
                if path.stem not in live:
                    path.unlink(missing_ok=True)
            entry = verdict["candidates"].get(cand["id"]) or {}
            spoken = {s["id"] for s in marks.get("spans") or [] if s.get("voice")} | set(marks.get("voice") or {}) | ({"note"} if entry.get("voice") else set())
            for path in folder.iterdir():  # the recordings of spoken notes, and the words beside each
                key = path.name.split(".")[0]
                if path.suffix == ".png" or not VOICE_KEY.fullmatch(key) or key in spoken:
                    continue
                try:
                    if time.time() - path.stat().st_mtime > VOICE_FRESH:  # a new one may be ahead of the draft that names it
                        path.unlink()
                except OSError:
                    pass
            if not any(folder.iterdir()):
                folder.rmdir()

    # ---------------------------------------------------------------- spoken notes
    def voice_dir(self, batch_id: str, cid: str) -> Path:
        return self.batch_dir(batch_id) / "marks" / safe_id(cid, "candidate")

    def voice_file(self, batch_id: str, cid: str, key: str) -> Path | None:
        """The recording of the note spoken on one mark, colour or candidate ("note"), if there is one."""
        if not VOICE_KEY.fullmatch(str(key)):
            raise StudioError(f"{key!r} is not a mark, a colour or the note")
        folder = self.voice_dir(batch_id, cid)
        return next((p for ext in VOICE_EXT for p in [folder / f"{key}.{ext}"] if p.is_file()), None)

    def put_voice(self, batch_id: str, cid: str, key: str, ext: str, data: bytes) -> str:
        """Keep a recording (the one before it goes); an empty one takes it away. Returns the name it is kept under."""
        batch = self.load_batch(batch_id)
        if batch["status"] == "processed":
            raise StudioError("this batch is closed")
        if cid not in [c["id"] for c in batch.get("candidates", [])]:
            raise StudioError(f"no candidate {cid!r} in {batch_id}")
        if not VOICE_KEY.fullmatch(str(key)):
            raise StudioError(f"{key!r} is not a mark, a colour or the note")
        if data and ext not in VOICE_EXT:
            raise StudioError("a recording is one of: " + ", ".join(VOICE_EXT))
        if len(data) > VOICE_MAX:
            raise StudioError(f"the recording is over {VOICE_MAX // (1024 * 1024)} MB")
        folder = self.voice_dir(batch_id, cid)
        for old in [folder / f"{key}.{e}" for e in VOICE_EXT] + [folder / f"{key}.voice.json"]:
            old.unlink(missing_ok=True)
        if not data:
            return ""
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{key}.{ext}"
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return path.name

    def voice_words(self, batch_id: str, cid: str, key: str) -> dict:
        """The words of one recording as they were last transcribed: {"text", "backend", "at"} or {"error", "at"}; {} for none."""
        got = read_json(self.voice_dir(batch_id, cid) / f"{key}.voice.json", {}) if VOICE_KEY.fullmatch(str(key)) else {}
        return got if isinstance(got, dict) else {}

    def transcribe_voice(self, batch_id: str, cid: str, key: str) -> dict:
        """Turn one recording into words and keep them beside it. The recording stays whatever happens here."""
        from . import voice
        path = self.voice_file(batch_id, cid, key)
        if not path:
            raise StudioError("there is no recording here")
        side = path.with_name(f"{key}.voice.json")
        try:
            got = dict(voice.transcribe(path), at=iso_now())
        except voice.VoiceError as err:
            if path.is_file():
                write_json(side, {"error": str(err), "at": iso_now()})
            raise
        if path.is_file():  # it may have been recorded again meanwhile
            write_json(side, got)
        return got

    def _voice_view(self, batch_id: str, cid: str, key: str, kept: dict | None) -> dict | None:
        """A spoken note as Claude reads it: where the recording is, and its words as they were transcribed."""
        if not kept:
            return None
        path = self.voice_file(batch_id, cid, key)
        text = kept.get("text") or self.voice_words(batch_id, cid, key).get("text") or ""
        return {"file": str(path) if path else "", "seconds": kept.get("seconds") or 0, "text": text}

    def voice_fill(self, batch: dict) -> int:
        """Transcribe the spoken notes of a verdict that have no words yet (recorded where no transcription was set
        up, or while it was down). Returns how many it did; a failure leaves the recording for Claude to name."""
        from . import voice
        verdict, done = batch.get("verdict") or batch.get("draft") or {}, 0
        if not voice.ways():
            return 0
        for cid, entry in (verdict.get("candidates") or {}).items():
            marks = entry.get("marks") or {}
            keys = [("note", entry.get("voice"), entry.get("note"))]
            keys += [(s["id"], s.get("voice"), s.get("note")) for s in marks.get("spans") or []]
            keys += [(c, v, (marks.get("notes") or {}).get(c)) for c, v in (marks.get("voice") or {}).items()]
            for key, kept, note in keys:
                if not kept or kept.get("text") or note or self.voice_words(batch["id"], cid, key).get("text"):
                    continue
                try:
                    if self.voice_file(batch["id"], cid, key):
                        self.transcribe_voice(batch["id"], cid, key)
                        done += 1
                except StudioError:
                    pass
        return done

    def marks_view(self, batch_id: str, cid: str, marks: dict | None) -> dict | None:
        """The user's marks on a candidate as Claude reads them: the picture, then each colour's note and place."""
        if not marks:
            return None
        if marks.get("kind") in TIMELINE_KINDS:
            # a clip or a sound: the sheet, then each mark in time order with its number, its kind, when, the note,
            # where, and its own picture when there is one
            sheet, rows = self.marks_picture(batch_id, cid), []
            for n, s in enumerate(marks.get("spans") or [], 1):
                own = self.mark_picture(batch_id, cid, s["id"])
                rows.append({"number": n, "id": s["id"], "colour": s["c"], "tag": s["tag"], "moment": s["t1"] <= s["t0"],
                             "t0": s["t0"], "t1": s["t1"], "note": s.get("note", ""), "where": s.get("where", ""),
                             "picture": str(own) if own.exists() else ""})
                if s.get("box"):  # a part of the picture, and the pictures of it on the mark's middle and last frames
                    more = [(at, self.mark_picture(batch_id, cid, s["id"] + part)) for part, at in BOX_PARTS]
                    rows[-1].update(box=s["box"], box_pictures=[{"frame": at, "picture": str(p)} for at, p in more if p.exists()])
                if s.get("voice"):
                    rows[-1]["voice"] = self._voice_view(batch_id, cid, s["id"], s["voice"])
            return dict({k: marks[k] for k in ("file", "length", "fps", "size", "tempo") if k in marks},
                        on=marks["kind"], picture=str(sheet) if sheet.exists() else "", colours=[], spans=rows)
        picture = self.marks_picture(batch_id, cid)
        colours = [dict({"colour": c, "note": (marks.get("notes") or {}).get(c, ""), "where": (marks.get("where") or {}).get(c, "")},
                        **({"moment": marks["moments"][c]} if c in (marks.get("moments") or {}) else {}),
                        **({"voice": self._voice_view(batch_id, cid, c, marks["voice"][c])} if c in (marks.get("voice") or {}) else {}))
                   for c in MARK_COLOURS if c in (marks.get("notes") or {}) or c in (marks.get("where") or {})]
        return {"on": marks.get("kind"), "picture": str(picture) if picture.exists() else "", "colours": colours}

    def save_draft(self, batch_id: str, draft: dict) -> None:
        batch = self.load_batch(batch_id)
        if batch["status"] == "processed":
            raise StudioError("this batch is closed")
        verdict = self._clean_verdict(batch, draft, strict=False)
        write_json(self.batch_dir(batch_id) / "draft.json", verdict)
        if not batch.get("verdict"):  # a verdict that was sent keeps its marks' pictures: a stray draft from another tab takes none
            self._prune_mark_pictures(batch, verdict)

    def _clean_verdict(self, batch: dict, raw: dict, strict: bool) -> dict:
        mode = batch.get("mode", "pick")
        ids = [c["id"] for c in batch.get("candidates", [])]
        texts = {c["id"] for c in batch.get("candidates", []) if self.text_file(c)}
        out_c = {}
        for cid, entry in (raw.get("candidates") or {}).items():
            if cid not in ids or not isinstance(entry, dict):
                continue
            call = entry.get("call") or None
            if call not in CALLS[mode]:
                call = None
            score = entry.get("score")
            score = int(score) if isinstance(score, (int, float)) and 1 <= int(score) <= 10 else None
            note = str(entry.get("note") or "").strip()
            edited = entry.get("edited")
            if not (isinstance(edited, str) and cid in texts):
                edited = None
            elif len(edited) > EDIT_MAX:
                if strict:
                    raise StudioError(f"the edited text of {cid} is over {EDIT_MAX // 1000} KB")
                edited = None
            marks = clean_marks(entry.get("marks"))
            voice = clean_voice(entry.get("voice"), "note")  # the candidate's own note, spoken
            if call or score or note or edited is not None or marks or voice:
                out_c[cid] = {"call": call, "score": score, "note": note}
                if voice:
                    out_c[cid]["voice"] = voice
                if edited is not None:
                    out_c[cid]["edited"] = edited.replace("\r\n", "\n")
                if marks:
                    out_c[cid]["marks"] = marks
        action = raw.get("action")
        if action not in ACTIONS[mode]:
            action = None
        verdict = {"schema": SCHEMA, "batch": batch["id"], "action": action,
                   "note": str(raw.get("note") or "").strip(),
                   "answer": str(raw.get("answer") or "").strip(), "candidates": out_c}
        if strict:
            problem = self.verdict_problem(batch, verdict)
            if problem:
                raise StudioError(problem)
        return verdict

    @staticmethod
    def text_file(cand: dict) -> dict | None:
        """The markdown or text file the user can edit on the card, if the candidate's main file is one."""
        files = cand.get("files") or []
        main = next((f for f in files if f.get("role") == "primary"), files[0] if files else None)
        return main if main and main.get("kind") == "text" else None

    def edited_path(self, batch_id: str, cand: dict) -> Path | None:
        """Where the user's own version of a text candidate is kept once they submit."""
        main = self.text_file(cand)
        return self.batch_dir(batch_id) / "edited" / cand["id"] / Path(main["path"]).name if main else None

    def _write_edits(self, batch: dict, verdict: dict) -> None:
        shutil.rmtree(self.batch_dir(batch["id"]) / "edited", ignore_errors=True)
        for cand in batch["candidates"]:
            text = (verdict["candidates"].get(cand["id"]) or {}).get("edited")
            out = self.edited_path(batch["id"], cand) if isinstance(text, str) else None
            if out:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text, encoding="utf-8", newline="\n")

    def edits(self, batch: dict) -> dict[str, str]:
        """{candidate: the user's version, relative to the home} for each text they edited."""
        verdict = batch.get("verdict") or {}
        out = {}
        for cand in batch["candidates"]:
            path = self.edited_path(batch["id"], cand)
            if path and isinstance((verdict.get("candidates", {}).get(cand["id"]) or {}).get("edited"), str) and path.is_file():
                out[cand["id"]] = path.relative_to(self.home).as_posix()
        return out

    @staticmethod
    def verdict_problem(batch: dict, verdict: dict) -> str:
        mode = batch.get("mode", "pick")
        calls = [c.get("call") for c in verdict["candidates"].values()]
        chosen = sum(1 for c in calls if c in ("winner", "approve"))
        action = verdict.get("action")
        if not action:
            return "Choose what happens next before you submit."
        if mode == "question":
            if action == "answer" and not chosen and not verdict.get("answer"):
                return "Pick an option or write your own answer."
            return ""
        if action in ("ship", "ship_and_iterate") and not chosen:
            return "Nothing is marked to ship. Mark a winner, or choose another round."
        limit = int(batch.get("max_winners") or 1)
        if mode == "pick" and chosen > limit:
            return f"This batch takes {limit} winner{'s' if limit != 1 else ''}; {chosen} are marked."
        if action in ("another_round", "ship_and_iterate"):
            said = verdict.get("note") or any(c.get("note") or c.get("voice") or c.get("call") in ("keep", "redo")
                                              or any((c.get("marks") or {}).get("notes", {}).values())
                                              or (c.get("marks") or {}).get("voice")
                                              or marks_say(c.get("marks"))
                                              for c in verdict["candidates"].values())
            if not said:
                return "Another round needs a direction: write a note, or mark a Keep or a Redo."
        return ""

    def submit(self, batch_id: str, raw: dict) -> dict:
        batch = self.load_batch(batch_id)
        if batch["status"] == "processed":
            raise StudioError("this batch is closed; ask for a new round instead")
        if batch["status"] == "building":
            raise StudioError("this batch is not filed yet")
        verdict = self._clean_verdict(batch, raw, strict=True)
        verdict["submitted"] = iso_now()
        verdict["revision"] = int((batch.get("verdict") or {}).get("revision", 0)) + 1
        folder = self.batch_dir(batch_id)
        self._write_edits(batch, verdict)
        self._prune_mark_pictures(batch, verdict)
        write_json(folder / "verdict.json", verdict)
        with open(folder / "verdicts.log.jsonl", "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(verdict, ensure_ascii=False) + "\n")  # the user's words are never lost
        draft = folder / "draft.json"
        if draft.exists():
            draft.unlink()
        return verdict

    def reopen(self, batch_id: str) -> None:
        batch = self.load_batch(batch_id)
        if batch["status"] != "submitted":
            raise StudioError("only a submitted verdict that has not been acted on can be reopened")
        folder = self.batch_dir(batch_id)
        write_json(folder / "draft.json", {k: batch["verdict"].get(k) for k in
                                            ("schema", "batch", "action", "note", "answer", "candidates")})
        (folder / "verdict.json").unlink()

    def reset_sample(self, batch_id: str) -> None:
        """Start a sample over: the user's marks on it are thrown away. Only a sample can lose a verdict."""
        batch = self.load_batch(batch_id)
        if not batch.get("sample"):
            raise StudioError("only a sample can be started over; a real verdict is changed, never erased")
        for name in ("draft.json", "verdict.json", "verdicts.log.jsonl", "next-round-brief.md"):
            (self.batch_dir(batch_id) / name).unlink(missing_ok=True)
        shutil.rmtree(self.batch_dir(batch_id) / "marks", ignore_errors=True)  # the pictures of the marks go with them

    # ------------------------------------------------------------------ slots
    def slots(self) -> list[dict]:
        if not self.slots_dir.is_dir():
            return []
        out = [fresh_slot(read_json(p)) for p in sorted(self.slots_dir.glob("*.json"))]
        return [s for s in out if s]

    def slot(self, slot_id: str) -> dict | None:
        return fresh_slot(read_json(self.slots_dir / (safe_id(slot_id, "slot") + ".json")))

    def save_slot(self, slot: dict) -> None:
        if slot.get("status") not in SLOT_STATUS:
            raise StudioError(f"slot status must be one of: {', '.join(SLOT_STATUS)}")
        write_json(self.slots_dir / (safe_id(slot["id"], "slot") + ".json"), slot)

    def set_slot(self, slot_id: str, **fields) -> dict:
        slot = self.slot(slot_id) or {"schema": SCHEMA, "id": slot_id, "title": slot_id, "kind": "",
                                      "group": "", "status": "needed", "project_path": "", "notes": "",
                                      "current": None, "history": []}
        for key, value in fields.items():
            if value not in (None, ""):
                slot[key] = value
        self.save_slot(slot)
        return slot

    def adopt(self, slot_id: str, files: list, *, title: str = "", note: str = "", source: str = "",
              date: str = "", score: int | None = None, status: str = "approved") -> dict:
        """Bring in a master the user approved before the Studio existed. No batch, no verdict: the
        provenance says where it came from and that it predates the Studio."""
        slot = self.slot(slot_id)
        if slot is None:
            raise StudioError(f"no slot {slot_id!r}; make it first: studio.py slot set {slot_id} ...")
        version = int((slot.get("current") or {}).get("version", 0)) + 1
        lib = self.library_dir / slot_id / f"v{version}"
        paths = [Path(f) for f in files]
        for src in paths:
            if not src.is_file():
                raise StudioError(f"{src}: no such file")
        lib.mkdir(parents=True, exist_ok=True)
        for src in paths:
            shutil.copy2(src, lib / src.name)
        rel = lib.relative_to(self.home).as_posix()
        write_json(lib / "provenance.json", {
            "slot": slot_id, "version": version, "batch": None, "predates_studio": True, "source": source,
            "title": title or slot.get("title", ""), "score": score, "his_note": note, "approved": date})
        picture = next((p.name for p in paths if file_kind(p.name) == "image"), None)
        current = {"version": version, "batch": None, "candidate": None, "title": title or slot.get("title", ""),
                   "score": score, "date": date, "library": rel, "thumb": f"{rel}/{picture}" if picture else None,
                   "note": note, "source": source}
        slot.setdefault("history", []).append(current)
        slot["current"] = current
        slot["status"] = status
        self.save_slot(slot)
        return slot

    def _lib_files(self, slot: dict) -> list[Path]:
        cur = slot.get("current") or {}
        lib = (self.home / cur["library"]) if cur.get("library") else None
        if not lib or not lib.is_dir():
            return []
        return sorted(p for p in lib.iterdir() if p.is_file() and p.name != "provenance.json")

    def put(self, slot_id: str, files: list, *, title: str = "", source: str = "", status: str = "") -> dict:
        """A working copy of what the project holds now, for the user to look at, hear or edit in the Library.
        Not a verdict and not an approval. The same files as the copy already there change nothing."""
        slot = self.slot(slot_id)
        if slot is None:
            raise StudioError(f"no slot {slot_id!r}; make it first: studio.py slot set {slot_id} ...")
        paths = [Path(f) for f in files]
        for src in paths:
            if not src.is_file():
                raise StudioError(f"{src}: no such file")
            if src.name == "provenance.json":
                raise StudioError("provenance.json is the Studio's own name; rename the file")
        if len({p.name for p in paths}) != len(paths):
            raise StudioError("two files with the same name")
        have = {p.name: p for p in self._lib_files(slot)}
        if set(have) == {p.name for p in paths} and all(have[p.name].read_bytes() == p.read_bytes() for p in paths):
            if status and slot.get("status") != status:
                slot["status"] = status
                self.save_slot(slot)
            return dict(slot, unchanged=True)
        version = int((slot.get("current") or {}).get("version", 0)) + 1
        lib = self.library_dir / slot_id / f"v{version}"
        lib.mkdir(parents=True, exist_ok=True)
        for src in paths:
            shutil.copy2(src, lib / src.name)
        rel = lib.relative_to(self.home).as_posix()
        when = iso_now()
        write_json(lib / "provenance.json", {"slot": slot_id, "version": version, "batch": None, "working": True,
                                             "source": source, "title": title or slot.get("title", ""), "put": when})
        picture = next((p.name for p in paths if file_kind(p.name) == "image"), None)
        current = {"version": version, "batch": None, "candidate": None, "title": title or "Working copy", "score": None,
                   "date": when, "library": rel, "thumb": f"{rel}/{picture}" if picture else None,
                   "source": source, "working": True}
        slot.setdefault("history", []).append(current)
        slot["current"] = current
        if status:
            slot["status"] = status
        self.save_slot(slot)
        return slot

    def edit_text(self, slot_id: str, name: str, text: str) -> dict:
        """The user's edit of a text file in the Library: a new version with their words, every other file
        carried over. Sessions are told of it (`library_edits`) until one marks it seen."""
        slot = self.slot(slot_id)
        if slot is None:
            raise StudioError(f"no slot {slot_id!r}")
        if not isinstance(text, str):
            raise StudioError("send the text")
        if len(text) > EDIT_MAX:
            raise StudioError(f"the text is over {EDIT_MAX // 1000} KB")
        text = text.replace("\r\n", "\n")
        have = {p.name: p for p in self._lib_files(slot)}
        if name not in have or file_kind(name) != "text":
            raise StudioError(f"{name!r} is not a text file of {slot_id}'s latest version")
        if have[name].read_text(encoding="utf-8") == text:
            return dict(slot, unchanged=True)
        prev = int(slot["current"]["version"])
        version = prev + 1
        lib = self.library_dir / slot_id / f"v{version}"
        lib.mkdir(parents=True, exist_ok=True)
        for other, src in have.items():
            if other != name:
                shutil.copy2(src, lib / other)
        (lib / name).write_text(text, encoding="utf-8", newline="\n")
        rel = lib.relative_to(self.home).as_posix()
        when = iso_now()
        write_json(lib / "provenance.json", {"slot": slot_id, "version": version, "batch": None, "edited_by_user": True,
                                             "from_version": prev, "file": name, "edited": when})
        old = slot["current"]
        current = {"version": version, "batch": None, "candidate": None, "title": "Your edit of v" + str(prev),
                   "score": None, "date": when, "library": rel,
                   "thumb": old.get("thumb", "").replace(old["library"], rel) if old.get("thumb") else None,
                   "source": "edited by you in the Library", "edited_by_user": True, "working": bool(old.get("working"))}
        slot.setdefault("history", []).append(current)
        slot["current"] = current
        slot.setdefault("edits", []).append({"version": version, "from_version": prev, "file": name, "at": when, "seen": False})
        self.save_slot(slot)
        return slot

    def library_edits(self) -> list[dict]:
        """Every text the user edited in the Library that no session has acted on: one row per slot, from the
        last version a session saw to their newest."""
        out = []
        for slot in self.slots():
            new = [e for e in slot.get("edits") or [] if not e.get("seen")]
            if not new:
                continue
            first, last = min(new, key=lambda e: e["version"]), max(new, key=lambda e: e["version"])
            lib = self.library_dir / slot["id"]
            out.append({"slot": slot["id"], "title": slot.get("title", ""), "group": slot.get("group", ""),
                        "file": (lib / f"v{last['version']}" / last["file"]).relative_to(self.home).as_posix(),
                        "before": (lib / f"v{first['from_version']}" / first["file"]).relative_to(self.home).as_posix(),
                        "version": last["version"], "at": last["at"], "times": len(new)})
        return sorted(out, key=lambda r: r["at"])

    def see_edits(self, slot_id: str) -> dict:
        slot = self.slot(slot_id)
        if slot is None:
            raise StudioError(f"no slot {slot_id!r}")
        for e in slot.get("edits") or []:
            e["seen"] = True
        self.save_slot(slot)
        return slot

    # -------------------------------------------------------------- decisions
    def decisions(self) -> list[dict]:
        if not self.decisions_file.exists():
            return []
        out = []
        with open(self.decisions_file, "r", encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as err:
                    raise StudioError(f"{self.decisions_file}:{n}: {err}") from err
                source = record.get("source") if isinstance(record, dict) else None
                if isinstance(source, dict) and source.get("type") in OLD_SOURCE:  # the log is never rewritten
                    source["type"] = OLD_SOURCE[source["type"]]
                out.append(record)
        # the log is append only: a later ruling retires an earlier one by naming it
        by_name = {}
        for record in out:
            by_name[record.get("id")] = record
            if record.get("legacy"):
                by_name[record["legacy"]] = record
        for record in out:
            for name in record.get("supersedes") or []:
                old = by_name.get(name)
                if old is not None and old is not record:
                    old["status"] = "superseded"
                    old["superseded_by"] = record["id"]
        return out

    def add_decision(self, *, title: str, his_words: str = "", ruling: str = "", source_type: str = "chat",
                     ref: str = "", tags: list[str] | None = None, supersedes: list[str] | None = None,
                     legacy: str = "", date: str = "", status: str = "active") -> dict:
        if not title.strip():
            raise StudioError("a decision needs a title")
        record = {"id": self._next_id("D", [d.get("id", "") for d in self.decisions()]), "date": date or today(),
                  "title": title.strip(), "ruling": ruling.strip(), "his_words": his_words.strip(),
                  "source": {"type": source_type, "ref": ref}, "tags": tags or [],
                  "supersedes": supersedes or [], "status": status}
        if legacy:
            record["legacy"] = legacy
        self.decisions_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.decisions_file, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record

    # ---------------------------------------------------- the queue for Claude
    def todo(self) -> list[dict]:
        """Every verdict the user has submitted that nobody has acted on yet."""
        items = []
        for batch_id in self.batch_ids():
            batch = self.load_batch(batch_id)
            if batch["status"] == "submitted":
                items.append(self._todo_item(batch))
        items.sort(key=lambda i: i["submitted"] or "")
        return items

    def _todo_item(self, batch: dict) -> dict:
        verdict = batch["verdict"]
        edits = self.edits(batch)
        by_call: dict[str, list] = {}
        for cand in batch["candidates"]:
            entry = verdict["candidates"].get(cand["id"]) or {}
            row = {"candidate": cand["id"], "title": cand.get("title", ""), "label": cand.get("label", ""),
                   "score": entry.get("score"), "note": entry.get("note", ""),
                   "files": [f["path"] for f in cand.get("files", [])]}
            if cand["id"] in edits:
                row["edited"] = edits[cand["id"]]
            if entry.get("voice"):
                row["voice"] = self._voice_view(batch["id"], cand["id"], "note", entry["voice"])
            marks = self.marks_view(batch["id"], cand["id"], entry.get("marks"))
            if marks:
                row["marks"] = marks
            by_call.setdefault(entry.get("call") or "unmarked", []).append(row)
        action = verdict["action"]
        me = "python tool/studio.py"
        winners = by_call.get("winner", []) + by_call.get("approve", [])
        steps = []
        for cand in batch["candidates"]:
            if cand["id"] in edits:
                first = f"batches/{batch['id']}/{self.text_file(cand)['path']}"
                steps.append(f"The user edited the text of {cand['id']} on the card. Their version is {edits[cand['id']]}; "
                             f"it is the one that counts (import copies it). See what they changed, in the home: "
                             f"git diff --no-index --word-diff \"{first}\" \"{edits[cand['id']]}\"")
        timed = [c["id"] for c in batch["candidates"]
                 if ((verdict["candidates"].get(c["id"]) or {}).get("marks") or {}).get("kind") in TIMELINE_KINDS]
        if timed:
            steps.append(f"The user put marks on the timeline of {', '.join(timed)}: moments and stretches of time, each with its own "
                         "note. You cannot hear a sound or watch a clip, so before anything else open the pictures listed with the "
                         "candidate: the sheet first (every mark numbered on it, with a legend), then a mark's own picture where it "
                         "has one. Then read each mark: its times, the user's note, and its 'where' line, which the page measured. "
                         "A note is about its own moment or stretch only. KEEP is a fence around that part: it must come through the "
                         "redo as it is. CUT means that stretch goes. A plain change with no note still says that part is wrong."
                         + (" On a clip the frames count from 0 (frame n starts n / fps seconds in), and paint is on the mark's first "
                            "frame: its own picture is that frame at the clip's size with the paint over it."
                            if any(((verdict["candidates"].get(c) or {}).get("marks") or {}).get("kind") == "video" for c in timed) else "")
                         + (" " + BOX_SAY if any(s.get("box") for c in timed for s in ((verdict["candidates"].get(c) or {}).get("marks") or {}).get("spans") or []) else ""))
        marked = [c["id"] for c in batch["candidates"] if (verdict["candidates"].get(c["id"]) or {}).get("marks")]
        marked = [c for c in marked if c not in timed]
        if '"voice"' in json.dumps(verdict["candidates"]):
            steps.append("Some notes were spoken: the note is the user's words as transcribed, and as they then left them. "
                         "Quote them as written. The recording is named with each (you cannot hear it); where a note has "
                         "no words the transcription failed, so say that and name the recording rather than guess.")
        if marked:
            steps.append(f"The user marked parts of {', '.join(marked)} in colours, with a note for each colour. Before anything else, "
                         "open each marked picture (listed with the candidate; the marks are painted on it, with a legend) and read "
                         "each colour's note with where it is: that is what the note is about. A colour marked in a motion names the "
                         "clip and the second; the picture shows the model posed at that moment.")
        if batch["mode"] == "question":
            if action == "answer":
                steps.append("The user's answer is a ruling. Apply it where it belongs (spec, content, TODO).")
            else:
                steps.append("The user parked the question: change nothing, ask again only when they say so.")
        else:
            if action in ("ship", "ship_and_iterate"):
                names = ", ".join(w["candidate"] for w in winners)
                if batch["kind"] == "in_app":
                    steps.append(f"Record the user's pick ({names}) on its slot; there is no file to copy: "
                                 f"{me} import {batch['id']}")
                else:
                    steps.append(f"Copy the winner ({names}) into the library and the project: "
                                 f"{me} import {batch['id']}")
                recipe = (self.config.get("recipes") or {}).get(batch["kind"]) or {}
                steps += list(recipe.get("steps") or [])
                steps += list((batch.get("import") or {}).get("steps") or [])
                steps.append("Build, run the fast tier, and commit the project change.")
            if action in ("another_round", "ship_and_iterate"):
                steps.append(f"Read batches/{batch['id']}/next-round-brief.md "
                             f"({me} brief {batch['id']} writes it), make the next candidates from it, "
                             f"and file them: {me} new <slug> --parent {batch['id']}")
                if by_call.get("keep"):
                    kept = ", ".join(k["candidate"] for k in by_call["keep"])
                    steps.append(f"Carry what the user kept ({kept}) into the new round so they can compare: "
                                 f"{me} carry <new batch> {batch['id']} <candidate>")
            if action == "park":
                steps.append("The user parked it: make nothing more for this slot until they say so.")
        steps.append(f"Close it: {me} done {batch['id']} --ruling \"<what this settles, one sentence>\" "
                     f"[--commit <sha>] [--next <new batch id>] [--in-use]")
        return {
            "batch": batch["id"], "title": batch.get("title", ""), "kind": batch["kind"], "mode": batch["mode"],
            "slot": batch.get("slot", ""), "action": action, "submitted": verdict.get("submitted"),
            "his_note": verdict.get("note", ""), "his_answer": verdict.get("answer", ""),
            "winners": winners, "keep": by_call.get("keep", []), "redo": by_call.get("redo", []),
            "reject": by_call.get("reject", []), "unmarked": by_call.get("unmarked", []),
            "import": batch.get("import") or {}, "steps": steps,
        }

    def _brief_voice(self, voice: dict | None, note: str, pad: str = "") -> list[str]:
        """The lines that say a note was spoken: the recording, and the words as transcribed where the note differs."""
        if not voice:
            return []
        there = f"`{Path(voice['file']).relative_to(self.home).as_posix()}`" if voice["file"] else "(the recording is not here)"
        line = f"{pad}Spoken" + (f", {voice['seconds']:g} s" if voice["seconds"] else "") + f"; the recording: {there}"
        if voice["text"] and voice["text"] != (note or "").strip():
            return ["", line + ". As transcribed:", "", pad + "> " + voice["text"].replace("\n", "\n" + pad + "> ")]
        return ["", line + ("" if voice["text"] or note else ". It has no transcript.")]

    def _brief_spans(self, marks: dict) -> list[str]:
        """The marks on a clip or a sound, as the next round's makers read them."""
        here = lambda p: f"`{Path(p).relative_to(self.home).as_posix()}`"  # noqa: E731
        what = "clip" if marks["on"] == "video" else "sound"
        tempo = marks.get("tempo")
        lines = [f"The user put marks on the timeline of the {what}" + (f" `{marks['file']}`" if marks.get("file") else "")
                 + (f" ({marks['length']:.2f} s" + (f", {tempo['bpm']:g} beats a minute, {tempo['beats']} to the bar" if tempo else "")
                    + (f", {marks['fps']:g} frames a second counted from 0" if marks.get("fps") else "")
                    + (f", {marks['size'][0]} x {marks['size'][1]}" if marks.get("size") else "") + ")"
                    if marks.get("length") else "")
                 + ". Each note is about its own moment or stretch only. KEEP is a fence around that part: it must come "
                   "through the redo as it is. CUT means that stretch goes."
                 + (" Paint is on a mark's first frame: its own picture is that frame at the clip's size with the paint over it."
                    if marks["on"] == "video" else "")
                 + (" " + BOX_SAY if any(m.get("box") for m in marks["spans"]) else "")
                 + (f" Open the sheet first, {here(marks['picture'])}: every mark is numbered on it, with a legend." if marks["picture"] else ""), ""]
        for m in marks["spans"]:
            said = "> " + m["note"].replace("\n", "\n> ") if m["note"] else "(no note for this mark)"
            lines += [f"- **{span_head(m, marks['on'])}**" + (f" ({m['where']})" if m["where"] else "") + ":", "", "  " + said.replace("\n", "\n  ")]
            lines += self._brief_voice(m.get("voice"), m["note"], "  ")
            if m["picture"]:
                lines += ["", f"  Its own picture: {here(m['picture'])}"]
            if m.get("box"):
                lines += ["", f"  Box: {box_text(m, marks)}"
                          + "".join(f"; the box on its {more['frame']} frame: {here(more['picture'])}" for more in m["box_pictures"])]
        return lines

    def brief(self, batch_id: str) -> str:
        """What the next round's makers are told: the old ask plus everything the user said."""
        batch = self.load_batch(batch_id)
        verdict = batch.get("verdict")
        if not verdict:
            raise StudioError(f"batch {batch_id} has no submitted verdict yet")
        self.voice_fill(batch)
        lines = [f"# Next round brief: {batch.get('title', batch_id)}", "",
                 f"From batch `{batch_id}` (round {batch.get('round', 1)}), judged {verdict.get('submitted', '')}.",
                 "The user's words below are quoted exactly. Do not paraphrase them into the prompt; act on them.", ""]
        lines += ["## What the user was asked", "", batch.get("ask", "") or "(no ask recorded)", ""]
        if batch.get("look_at"):
            lines += ["## What the user was told to look at", ""] + [f"- {x}" for x in batch["look_at"]] + [""]
        if batch.get("targets"):
            lines += ["## Hard targets", ""] + [f"- {k}: {v}" for k, v in batch["targets"].items()] + [""]
        if verdict.get("note"):
            lines += ["## The user's note on the whole batch", "", "> " + verdict["note"].replace("\n", "\n> "), ""]
        edits = self.edits(batch)
        order = [("winner", "Winner"), ("approve", "Approved"), ("keep", "Keep: more in this direction"),
                 ("redo", "Redo: right idea, fix what the user says"), ("reject", "Rejected: do not go here again"),
                 (None, "Not marked")]
        for call, heading in order:
            rows = [(c, verdict["candidates"].get(c["id"]) or {}) for c in batch["candidates"]]
            rows = [(c, e) for c, e in rows if (e.get("call") or None) == call]
            if not rows:
                continue
            lines += [f"## {heading}", ""]
            for cand, entry in rows:
                score = f" · {entry['score']}/10" if entry.get("score") else ""
                lines.append(f"### {cand['id']}: {cand.get('title', '')}{score}")
                if entry.get("note"):
                    lines += ["", "> " + entry["note"].replace("\n", "\n> ")]
                lines += self._brief_voice(self._voice_view(batch_id, cand["id"], "note", entry.get("voice")), entry.get("note", ""))
                marks = self.marks_view(batch_id, cand["id"], entry.get("marks"))
                if marks and "spans" in marks:
                    lines += ["", *self._brief_spans(marks)]
                    marks = None
                if marks:
                    pic = self.marks_picture(batch_id, cand["id"])
                    lines += ["", "The user marked parts of it in colours"
                              + (f"; the marks are painted on `{pic.relative_to(self.home).as_posix()}`, with a legend:" if marks["picture"] else ":")]
                    for m in marks["colours"]:
                        said = "> " + m["note"].replace("\n", "\n> ") if m["note"] else "(no note for this colour)"
                        lines += [f"- **{m['colour']}**" + (f" ({m['where']})" if m["where"] else "") + ":", "", "  " + said.replace("\n", "\n  ")]
                        lines += self._brief_voice(m.get("voice"), m["note"], "  ")
                if cand["id"] in edits:
                    lines += ["", "The user edited this text on the card. Their version, which the next round starts from: "
                                  f"`{edits[cand['id']]}`"]
                made = cand.get("made_with") or {}
                if made:
                    lines += ["", "Made with: " + json.dumps(made, ensure_ascii=False)]
                lines.append("")
        if batch.get("brief"):
            lines += ["## The brief the last round was made from", "", batch["brief"], ""]
        text = "\n".join(lines).rstrip() + "\n"
        (self.batch_dir(batch_id) / "next-round-brief.md").write_text(text, encoding="utf-8", newline="\n")
        return text

    def import_batch(self, batch_id: str, repo: str = "", dry_run: bool = False, again: bool = False) -> list[dict]:
        """Copy each winner to the library (the master) and into the project folder."""
        batch = self.load_batch(batch_id)
        if batch.get("sample"):
            raise StudioError(f"{batch_id} is a sample: nothing in it is imported, recorded or acted on")
        verdict = batch.get("verdict")
        folder = self.batch_dir(batch_id)
        if not verdict:
            raise StudioError(f"batch {batch_id} has no submitted verdict")
        if verdict.get("action") not in ("ship", "ship_and_iterate"):
            raise StudioError(f"the user's verdict on {batch_id} is {verdict.get('action')!r}: there is nothing to import")
        if (folder / "import.json").exists() and not (again or dry_run):
            raise StudioError(f"batch {batch_id} was imported already; pass --again to copy it a second time")
        repo_root = self.repo_root(repo)
        winners: dict[str, list] = {}
        for cand in batch["candidates"]:
            entry = verdict["candidates"].get(cand["id"]) or {}
            if entry.get("call") in ("winner", "approve"):
                winners.setdefault(cand.get("slot") or batch.get("slot") or "", []).append((cand, entry))
        done = []
        for slot_id, group in winners.items():
            slot = self.slot(slot_id) if slot_id else None
            if slot_id and slot is None:
                slot = self.set_slot(slot_id, title=batch.get("title", slot_id), kind=batch["kind"])
            version = (int((slot.get("current") or {}).get("version", 0)) + 1) if slot else 1
            thumb = None
            for cand, entry in group:
                row = {"candidate": cand["id"], "slot": slot_id, "version": version, "library": "", "dest": []}
                sources = [folder / f["path"] for f in cand.get("files", [])]
                primary = next((folder / f["path"] for f in cand.get("files", []) if f.get("role") == "primary"),
                               sources[0] if sources else None)
                mine = self.edited_path(batch_id, cand) if isinstance(entry.get("edited"), str) else None
                if mine and mine.is_file():  # the user's own version of the text ships, under the draft's name
                    sources = [mine if f is self.text_file(cand) else folder / f["path"] for f in cand.get("files", [])]
                    primary = mine
                    row["edited"] = True
                if slot_id and sources:
                    # two winners for one slot share a version, each in a folder of its own
                    lib = self.library_dir / slot_id / f"v{version}"
                    if len(group) > 1:
                        lib = lib / cand["id"]
                    row["library"] = lib.relative_to(self.home).as_posix()
                    if not dry_run:
                        lib.mkdir(parents=True, exist_ok=True)
                        for src in sources:
                            shutil.copy2(src, lib / src.name)
                        write_json(lib / "provenance.json", {
                            "slot": slot_id, "version": version, "batch": batch_id, "candidate": cand["id"],
                            "title": cand.get("title", ""), "made_with": cand.get("made_with") or {},
                            "facts": cand.get("facts") or {}, "score": entry.get("score"),
                            "his_note": entry.get("note", ""), "approved": verdict.get("submitted"),
                            "edited_by_user": bool(row.get("edited"))})
                    picture = next((f["path"] for f in cand.get("files", []) if f.get("kind") in ("image", "texture")), None)
                    if picture and not thumb:
                        thumb = f"{row['library']}/{Path(picture).name}"
                dest = cand.get("dest") or (batch.get("import") or {}).get("dest") or ""
                if dest and primary is not None:
                    if repo_root is None:
                        row["dest_skipped"] = "no project_repo in studio.toml and no --repo given"
                    else:
                        root = repo_root.resolve()
                        target = (root / dest).resolve()
                        if not target.is_relative_to(root):
                            raise StudioError(f"import dest {dest!r} leaves the project folder")
                        as_dir = dest.endswith("/") or (len(sources) > 1 and not Path(dest).suffix)
                        for src in (sources if as_dir else [primary]):
                            out = target / src.name if as_dir else target
                            row["dest"].append(out.relative_to(root).as_posix())
                            if not dry_run:
                                out.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(src, out)
                done.append(row)
            if slot and not dry_run:
                first_cand, first_entry = group[0]
                rows = [r for r in done if r["slot"] == slot_id]
                current = {"version": version, "batch": batch_id, "candidate": first_cand["id"],
                           "candidates": [c["id"] for c, _ in group],
                           "title": " + ".join(c.get("title", c["id"]) for c, _ in group),
                           "score": max((e.get("score") or 0 for _, e in group), default=0) or None,
                           "date": verdict.get("submitted"),
                           "library": (self.library_dir / slot_id / f"v{version}").relative_to(self.home).as_posix()
                           if any(r["library"] for r in rows) else "",
                           "thumb": thumb}
                slot.setdefault("history", []).append(current)
                slot["current"] = current
                slot["status"] = "approved"
                slot.pop("open_batch", None)
                dests = [d for r in rows for d in r["dest"]]
                if dests and not slot.get("project_path"):
                    slot["project_path"] = dests[0]
                self.save_slot(slot)
        if not dry_run:
            write_json(folder / "import.json", {"imported": done, "at": iso_now()})
        return done

    def mark_done(self, batch_id: str, *, ruling: str = "", commit: str = "", next_batch: str = "",
                  note: str = "", in_use: bool = False, by: str = "claude-code") -> dict:
        batch = self.load_batch(batch_id)
        if batch.get("sample"):
            raise StudioError(f"{batch_id} is a sample: nothing in it is imported, recorded or acted on")
        verdict = batch.get("verdict")
        if not verdict:
            raise StudioError(f"batch {batch_id} has no submitted verdict to close")
        if batch.get("result"):
            raise StudioError(f"batch {batch_id} is already closed")
        folder = self.batch_dir(batch_id)
        action = verdict["action"]
        imported = (read_json(folder / "import.json") or {}).get("imported", [])
        if action in ("ship", "ship_and_iterate") and batch["mode"] != "question" and not imported:
            raise StudioError(f"the user's verdict ships a winner, but nothing was imported: "
                              f"run studio.py import {batch_id} first")
        if next_batch and not (self.batch_dir(next_batch) / "batch.json").exists():
            raise StudioError(f"--next {next_batch}: no such batch")
        # one decision per verdict, the user's words kept exactly
        words = []
        if verdict.get("answer"):
            words.append(verdict["answer"])
        if verdict.get("note"):
            words.append(verdict["note"])
        titles = {c["id"]: c.get("title", "") for c in batch["candidates"]}
        chosen = []
        for cid, entry in verdict["candidates"].items():
            call = entry.get("call")
            if call in ("winner", "approve"):
                chosen.append(cid)
            if entry.get("note"):
                score = f" {entry['score']}/10" if entry.get("score") else ""
                words.append(f"[{cid}: {titles.get(cid, '')}, {call or 'no call'}{score}] {entry['note']}")
        outcome = {"ship": "picked", "ship_and_iterate": "picked, and another round", "answer": "answered",
                   "another_round": "another round", "park": "parked"}[action]
        picked = ", ".join(f"{c} ({titles.get(c, '')})" for c in chosen)
        title = f"{re.sub(r',? round [0-9]+$', '', batch.get('title', batch_id))}: {outcome}" + (f": {picked}" if picked else "")
        decision = self.add_decision(title=title, his_words="\n".join(words), ruling=ruling,
                                     source_type="question" if batch["mode"] == "question" else "batch",
                                     ref=batch_id, tags=[t for t in (batch["kind"], batch.get("slot", "")) if t])
        result = {"processed": iso_now(), "by": by, "action": action, "imported": imported,
                  "next_batch": next_batch or None, "commit": commit or None,
                  "decision": decision["id"], "note": note}
        write_json(folder / "result.json", result)
        won = {r["slot"] for r in imported if r.get("slot")}
        touched = won | {batch.get("slot")} | {c.get("slot") for c in batch["candidates"]}
        for slot_id in sorted(t for t in touched if t):
            slot = self.slot(slot_id)
            if not slot:
                continue
            if action in ("ship", "ship_and_iterate") and slot_id not in won:
                # judged in this batch but not approved: on to the next round if the user said redo, else back to what it was
                calls = {(verdict["candidates"].get(c["id"]) or {}).get("call") for c in batch["candidates"]
                         if (c.get("slot") or batch.get("slot")) == slot_id}
                again = next_batch and (calls & {"redo", "keep"} or slot_id == batch.get("slot"))
                slot["status"] = "in_review" if again else slot.get("previous_status", "placeholder")
                if not again:
                    slot.pop("open_batch", None)
                    self.save_slot(slot)
                    continue
            elif action == "park":
                slot["status"] = "parked"
            elif action in ("ship", "ship_and_iterate"):
                slot["status"] = "in_use" if in_use else "approved"
            elif action == "another_round":
                slot["status"] = "in_review" if next_batch else slot.get("previous_status", "placeholder")
            if next_batch:
                slot["open_batch"] = next_batch
            else:
                slot.pop("open_batch", None)
            self.save_slot(slot)
        return result

    # -------------------------------------------------------------- test_runs
    def test_run_dirs(self) -> list[Path]:
        out = []
        for raw in (self.config.get("test_runs") or {}).get("dirs") or []:
            path = Path(os.path.expandvars(os.path.expanduser(raw)))
            out.append(path if path.is_absolute() else (self.home / path).resolve())
        return out

    def triage(self) -> dict:
        return read_json(self.triage_file, {}) or {}

    def set_triage(self, key: str, **fields) -> dict:
        data = self.triage()
        entry = data.get(key) or {"status": "open"}
        for k, v in fields.items():
            if v is not None:
                entry[k] = v
        if entry.get("status") not in TRIAGE_STATUS:
            raise StudioError(f"triage status must be one of: {', '.join(TRIAGE_STATUS)}")
        entry["updated"] = iso_now()
        data[key] = entry
        write_json(self.triage_file, data)
        return entry

    def test_runs(self) -> list[dict]:
        triage = self.triage()
        sessions = []
        for index, root in enumerate(self.test_run_dirs()):
            if not root.is_dir():
                continue
            for folder in sorted(root.iterdir(), reverse=True):
                if not folder.is_dir():
                    continue
                reports = sorted((p for p in folder.iterdir() if p.is_dir() and re.fullmatch(r"f8-\d+", p.name)),
                                 key=lambda p: int(p.name.split("-")[1]))
                if not reports and not (folder / "results.json").exists():
                    continue
                sessions.append(self._session(index, folder, reports, triage))
        sessions.sort(key=lambda s: s["name"], reverse=True)
        return sessions

    @staticmethod
    def _session(index: int, folder: Path, reports: list, triage: dict) -> dict:
        name = folder.name
        m = re.match(r"(\d{4}-\d{2}-\d{2})-(.+?)(?:-(cs-[\w-]+|[A-Za-z][\w]*-(?:desktop|laptop)))?$", name)
        session = {"name": name, "root": index, "date": m.group(1) if m else "",
                   "build": m.group(2) if m else name, "machine": (m.group(3) or "") if m else "",
                   "checklist": [], "sliders": {}, "end_note": "", "reports": []}
        results = {}
        try:
            raw = read_json(folder / "results.json", {}) or {}
            rows = raw.get("items", raw) if isinstance(raw, dict) else raw
            if isinstance(rows, dict):
                rows = [dict(v, id=k) if isinstance(v, dict) else {"id": k, "result": v} for k, v in rows.items()]
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict) and row.get("id"):
                    results[str(row["id"])] = str(row.get("result") or row.get("state") or row.get("status") or "untested")
        except StudioError:
            pass
        checklist = folder / "checklist.toml"
        if checklist.exists() and tomllib is not None:
            try:
                with open(checklist, "rb") as fh:
                    data = tomllib.load(fh)
                for part in ("new", "affected"):
                    for item in data.get(part) or []:
                        if isinstance(item, dict):
                            iid = str(item.get("id", ""))
                            session["checklist"].append({"id": iid, "part": part,
                                                         "feature": item.get("feature", iid),
                                                         "result": results.get(iid, "untested")})
            except (tomllib.TOMLDecodeError, OSError):
                pass
        if not session["checklist"]:
            session["checklist"] = [{"id": k, "part": "new", "feature": k, "result": v} for k, v in results.items()]
        try:
            sliders = read_json(folder / "sliders.json", {}) or {}
            if isinstance(sliders, dict) and isinstance(sliders.get("sliders"), list):
                # one project's own shape: the end screen's ratings as a list, and what the tester wrote there
                session["sliders"] = {str(row.get("label")): row.get("value") for row in sliders["sliders"]
                                      if isinstance(row, dict) and row.get("label")}
                session["end_note"] = str(sliders.get("text") or "").strip()
            elif isinstance(sliders, dict):
                session["sliders"] = {k: v for k, v in sliders.items() if isinstance(v, (int, float))}
        except StudioError:
            pass
        for rep in reports:
            note = ""
            if (rep / "note.txt").exists():
                note = (rep / "note.txt").read_text(encoding="utf-8", errors="replace").strip()
            try:
                stats = read_json(rep / "stats.json", {}) or {}
            except StudioError:
                stats = {}
            shot = next((p.name for p in sorted(rep.iterdir())
                         if p.suffix.lower() in (".png", ".jpg", ".jpeg")), None)
            key = f"{name}/{rep.name}"
            session["reports"].append({"id": rep.name, "key": key, "note": note, "screenshot": shot,
                                       "has_log": (rep / "log.txt").exists(),
                                       "stats": stats if isinstance(stats, dict) else {},
                                       "triage": triage.get(key) or {"status": "open"}})
        return session

    def test_run_file(self, root_index: int, rel: str) -> Path:
        roots = self.test_run_dirs()
        if not 0 <= root_index < len(roots):
            raise StudioError("no such test-run folder")
        root = roots[root_index].resolve()
        path = (root / rel).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise StudioError("no such file")
        return path

    # ---------------------------------------------------------------- motions
    def motions(self) -> dict:
        return read_json(self.motions_dir / "index.json", {}) or {}

    def set_motion(self, mid: str, src, sample: bool = False) -> dict:
        """Keep a character's baked motions: one .glb, the model with a clip for each motion,
        written by the project's own code so the page shows what the project draws."""
        from .checks import model_facts
        src = Path(src)
        if not src.is_file() or src.suffix.lower() != ".glb":
            raise StudioError(f"{src}: give the baked .glb")
        try:
            facts = model_facts(src)
        except Exception as err:
            raise StudioError(f"{src}: could not read the model ({err})") from err
        if not facts.get("clips"):
            raise StudioError(f"{src} holds no animation clip: bake the motions into it first")
        self.motions_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, self.motions_dir / (safe_id(mid, "motion set") + ".glb"))
        index = self.motions()
        index[mid] = {"file": f"motions/{mid}.glb", "clips": facts["clips"], "height_m": facts.get("height_m"),
                      "triangles": facts.get("triangles"), "source": str(src), "updated": iso_now()}
        if sample:
            index[mid]["sample"] = True
        write_json(self.motions_dir / "index.json", index)
        return index[mid]

    def motion_ref(self, ref: str, sample: bool = False) -> tuple[str, str]:
        """`<motion set>:<clip>`, checked against what was baked."""
        mid, _, clip = (ref or "").partition(":")
        entry = self.motions().get(mid)
        if entry is not None and entry.get("sample") and not sample:
            raise StudioError(f"{mid} is made-up motion for the samples, not the project's: it goes on no real batch or slot")
        if entry is None:
            raise StudioError(f"no baked motions {mid!r}; bake them and run: studio.py motion set {mid or '<id>'} <file.glb>")
        names = [c["name"] for c in entry["clips"]]
        if clip not in names:
            raise StudioError(f"{mid} has no clip {clip!r}; it has: {', '.join(names)}")
        return mid, clip

    def link_motion(self, batch_id: str, cid: str, ref: str) -> None:
        """Show a candidate's motion beside its label. It changes what the user sees, not what was asked."""
        batch = self.load_batch(batch_id)
        self.motion_ref(ref, sample=bool(batch.get("sample")))
        cand = next((c for c in batch["candidates"] if c["id"] == cid), None)
        if cand is None:
            raise StudioError(f"batch {batch_id} has no candidate {cid!r}")
        cand["motion"] = ref
        self.save_batch(batch)

    # --------------------------------------------------------------- overview
    def roadmap(self) -> list[dict]:
        return (read_json(self.overview_dir / "roadmap.json", {}) or {}).get("milestones", [])

    def set_milestone(self, mid: str, **fields) -> dict:
        rows = self.roadmap()
        row = next((r for r in rows if r["id"] == mid), None)
        if row is None:
            row = {"id": safe_id(mid, "milestone"), "name": mid, "status": "later", "goal": "",
                   "question": "", "note": ""}
            rows.append(row)
        for key, value in fields.items():
            if value not in (None, ""):
                row[key] = value
        if row.get("status") not in MILESTONE_STATUS:
            raise StudioError(f"milestone status must be one of: {', '.join(MILESTONE_STATUS)}")
        if "weight" in row:
            try:
                row["weight"] = float(row["weight"])
            except (TypeError, ValueError):
                raise StudioError("a milestone's weight is a number: 1 for an ordinary one, 2 for one twice the work") from None
        row["updated"] = iso_now()
        write_json(self.overview_dir / "roadmap.json", {"schema": SCHEMA, "milestones": rows})
        return row

    def now(self) -> dict:
        return read_json(self.overview_dir / "now.json", {}) or {}

    def set_now(self, **fields) -> dict:
        """What the current build is and what comes next. A list given replaces the old one."""
        data = self.now()
        for key, value in fields.items():
            if value in (None, "", []):
                continue
            data[key] = value
        data["updated"] = iso_now()
        write_json(self.overview_dir / "now.json", data)
        return data

    def page_prefs(self) -> dict:
        """What the user set on this project's page and wants on every copy of it (the phone's too)."""
        return read_json(self.overview_dir / "page.json", {}) or {}

    def hide_setup(self, hidden: bool) -> dict:
        """The Getting organised box: hidden by the user, or brought back."""
        data = self.page_prefs()
        data["setup_hidden"] = bool(hidden)
        data["updated"] = iso_now()
        write_json(self.overview_dir / "page.json", data)
        return data

    def hands(self) -> list[dict]:
        return (read_json(self.overview_dir / "hands.json", {}) or {}).get("items", [])

    def _hands_shown(self) -> list[dict]:
        from . import buttons
        return buttons.attach(self, self.hands())

    def _save_hands(self, rows: list) -> None:
        write_json(self.overview_dir / "hands.json", {"schema": SCHEMA, "items": rows})

    def _hand(self, rows: list, hid: str) -> dict:
        row = next((r for r in rows if r["id"] == hid), None)
        if row is None:
            raise StudioError(f"no hand {hid!r}; see: studio.py hand list")
        return row

    def set_hand(self, hid: str, **fields) -> dict:
        """One thing only the user can do: try a build, run a check on another machine, sign a paper."""
        if fields.get("run") and fields.get("open"):
            raise StudioError("a button runs a command (--run) or opens a file or folder (--open), one of the two")
        rows = self.hands()
        row = next((r for r in rows if r["id"] == hid), None)
        if row is None:
            row = {"id": safe_id(hid, "hand"), "title": hid, "detail": "", "gates": "", "time": "",
                   "run": "", "status": "open", "created": iso_now()}
            rows.append(row)
        for key, value in fields.items():
            if value not in (None, ""):
                row[key] = value
        if fields.get("open"):  # a button opens a file now, or runs a line now: not both
            row["run"] = ""
            row.pop("cwd", None)
        elif fields.get("run") and fields.get("cwd"):
            row.pop("open", None)
        if row.get("status") not in HAND_STATUS:
            raise StudioError(f"hand status must be one of: {', '.join(HAND_STATUS)}")
        if row.setdefault("kind", "action") not in HAND_KINDS:
            raise StudioError(f"an ask is one of: {', '.join(HAND_KINDS)}")
        if row.get("button") and bool(row.get("run")) == bool(row.get("open")):
            raise StudioError("a button runs a command (--run) or opens a file or folder (--open), one of the two")
        if row.get("open") and not row.get("button"):
            raise StudioError("--open needs --button, the words on the button")
        row["urgent"] = bool(row.get("urgent"))
        row["updated"] = iso_now()
        self._save_hands(rows)
        return row

    def close_hand(self, hid: str, answer: str) -> dict:
        """The user answered somewhere else (in chat, say): their words go on the ask and it is closed."""
        rows = self.hands()
        row = self._hand(rows, hid)
        row.update(status="done", his_note=answer.strip(), answered=iso_now(), seen=True, updated=iso_now())
        self._save_hands(rows)
        return row

    UNDO_KEYS = ("status", "his_note", "answered", "seen", "updated")

    def answer_hand(self, hid: str, action: str, note: str = "") -> dict:
        """The user's own word from the page: done, parked, or open again. Claude reads it in `todo`.
        `undo` puts the ask back as it was before their last word, as if it had not been said."""
        rows = self.hands()
        row = self._hand(rows, hid)
        if action == "undo":
            before = row.pop("undo", None)
            if not isinstance(before, dict):
                raise StudioError("there is nothing to undo on this one")
            for key in self.UNDO_KEYS:
                if before.get(key) is None:
                    row.pop(key, None)
                else:
                    row[key] = before[key]
            self._save_hands(rows)
            return row
        status = {"done": "done", "park": "parked", "reopen": "open"}.get(action)
        if not status:
            raise StudioError("say done, park, reopen or undo")
        before = {key: row.get(key) for key in self.UNDO_KEYS}
        row.update(status=status, his_note=note.strip(), answered=iso_now(), seen=False, updated=iso_now(), undo=before)
        self._save_hands(rows)
        return row

    def see_hand(self, hid: str) -> dict:
        rows = self.hands()
        row = self._hand(rows, hid)
        row["seen"] = True
        self._save_hands(rows)
        return row

    def unseen_hands(self) -> list[dict]:
        return [r for r in self.hands() if r.get("answered") and not r.get("seen")]

    # ------------------------------------------------------------ the notes box
    def notes(self) -> list[dict]:
        return notebox.load(self.home)

    def note(self, nid: str) -> dict:
        note = read_json(self.notes_dir / f"{safe_id(nid, 'note')}.json")
        if not isinstance(note, dict):
            raise StudioError(f"no note {nid!r}; see: studio.py note list")
        return note

    def _save_note(self, note: dict) -> dict:
        note["updated"] = iso_now()
        write_json(self.notes_dir / f"{note['id']}.json", note)
        return note

    @staticmethod
    def _say(note: dict, who: str, text: str, options: list | None = None) -> None:
        """One more entry on a note's thread. It is written once and never changed: the phone copy merges threads entry by entry."""
        said = {"who": who, "at": iso_now(), "text": text.strip()}
        if options:
            said["options"] = options
        note.setdefault("thread", []).append(said)

    @staticmethod
    def _options(options) -> list[dict]:
        """The choices a session gives with a reading or an answer, each a short name and what it means."""
        least, most = notebox.OPTIONS
        out = []
        for item in options or []:
            name, _, what = str(item).partition("::")
            name, what = " ".join(name.split()), " ".join(what.split())
            if not name:
                raise StudioError("a choice needs a name: --option \"<name> :: <what it means>\"")
            if len(name) > notebox.OPTION_NAME:
                raise StudioError(f"a choice's name is at most {notebox.OPTION_NAME} characters ({name[:24]}... has {len(name)}); "
                                  "keep the name short and put the rest after \" :: \"")
            if len(what) > notebox.OPTION_WHAT:
                raise StudioError(f"what a choice means is at most {notebox.OPTION_WHAT} characters ({name} has {len(what)}); "
                                  "say it in a line or two and put the rest in the text")
            if any(name.lower() == o["name"].lower() for o in out):
                raise StudioError(f"two choices are both named {name!r}; give each its own name")
            out.append({"name": name, "what": what})
        if out and not least <= len(out) <= most:
            raise StudioError(f"give {least} to {most} choices, each as its own --option ({len(out)} given)")
        return out

    def add_note(self, text: str, *, kind: str = "", urgent: bool = False, parent: str = "") -> dict:
        """What the user typed, as they typed it. A kind they chose themselves stands; otherwise a session sorts it."""
        if not text.strip():
            raise StudioError("a note needs some words")
        if kind and kind not in NOTE_KINDS:
            raise StudioError(f"a note is one of: {', '.join(NOTE_KINDS)}")
        note = {"id": self._next_id("N", [p.stem for p in self.notes_dir.glob("N-*.json")]), "text": text.strip(), "created": iso_now(),
                "kind": kind, "kind_by": "you" if kind else "", "status": "later" if kind == "later" else "new",
                "urgent": bool(urgent), "reading": "", "thread": []}
        if parent:
            note["from"] = parent
        return self._save_note(note)

    def sort_note(self, nid: str, kind: str, *, reading: str = "", lane: str = "", session: str = "", options=None) -> dict:
        """A session says what kind of note this is and what it takes it to mean. Choices given with the reading
        wait on the user's pick: the page shows each as a card."""
        note, options = self.note(nid), self._options(options)
        if note["status"] != "new":
            raise StudioError(f"{nid} is already sorted ({note['kind']}, {note['status']})")
        if kind not in NOTE_KINDS:
            raise StudioError(f"a note is one of: {', '.join(NOTE_KINDS)}")
        if note.get("kind_by") == "you" and kind != note["kind"]:
            raise StudioError(f"the user marked {nid} as {note['kind']} themselves; sort it as that")
        if kind == "discussion":
            raise StudioError("a discussion is sorted by answering it: studio.py note reply <id> \"<your answer>\"")
        if kind != "later" and not reading.strip():
            raise StudioError("say what you take it to mean: --reading \"...\"")
        if options and kind == "later":
            raise StudioError("an idea kept for later asks the user nothing; leave --option off")
        if lane:
            from . import board
            if not any(r["id"] == lane for r in board.lanes(self)):
                raise StudioError(f"no lane {lane!r} on the board; see: studio.py lane list")
        note.update(kind=kind, reading=reading.strip(), lane=lane, session="" if lane else session, anyone=False,
                    status="later" if kind == "later" else "confirm" if kind in NOTE_CONFIRMED else "go",
                    reading_options=options, options_after=len(note.get("thread") or []))
        return self._save_note(note)

    def split_note(self, nid: str, text: str) -> dict:
        """One note that holds two things: the part named becomes a note of its own, in the user's words."""
        note = self.note(nid)
        squash = lambda t: " ".join(t.split()).lower()  # noqa: E731
        if squash(text) not in squash(note["text"]):
            raise StudioError(f"the part must be the user's own words, as they stand in {nid}")
        return self.add_note(text, urgent=bool(note.get("urgent")), parent=nid)

    def reply_note(self, nid: str, text: str, *, session: str = "", options=None) -> dict:
        """A session's answer in a discussion. Answering a note nobody has sorted makes it a discussion.
        Choices given with the answer are kept on it, apart from its text."""
        note, options = self.note(nid), self._options(options)
        if not text.strip():
            raise StudioError("a reply needs some words")
        if note["status"] == "new" and note.get("kind_by") == "you" and note["kind"] != "discussion":
            raise StudioError(f"the user marked {nid} as {note['kind']} themselves; sort it as that")
        if note["status"] not in ("new", "talk"):
            raise StudioError(f"{nid} is not a discussion ({note['kind']}, {note['status']})")
        self._say(note, "claude", text, options)
        note.update(kind="discussion", status="talk", session=session or note.get("session") or "")
        return self._save_note(note)

    def close_note(self, nid: str, *, result: str, ref: str = "", parked: bool = False) -> dict:
        """A session did what the note asked, or says why it will not be done. A directive or a rule goes on the record."""
        note = self.note(nid)
        if note["status"] in ("done", "parked"):
            raise StudioError(f"{nid} is already closed")
        if note["status"] == "confirm":
            raise StudioError(f"{nid} waits on the user to confirm what it means; nothing is done on it before that")
        if not result.strip():
            raise StudioError("say what was done: --result \"...\"")
        note.update(status="parked" if parked else "done", result=result.strip(), ref=ref, closed=iso_now(), closed_by="claude")
        if not parked and note.get("kind") in NOTE_CONFIRMED and not note.get("decision"):
            words = "\n".join([note["text"]] + [m["text"] for m in note.get("thread") or [] if m.get("who") == "you"])
            note["decision"] = self.add_decision(title=note.get("reading") or note["text"], his_words=words, ruling=result,
                                                 source_type="note", ref=nid, tags=["rule"] if note["kind"] == "rule" else [])["id"]
        return self._save_note(note)

    def answer_note(self, nid: str, action: str, *, text: str = "", kind: str = "", session: str = "") -> dict:
        """The user's own word on a note, from the page."""
        note, text = self.note(nid), text.strip()
        status = note["status"]
        if action == "confirm":
            if status != "confirm":
                raise StudioError("there is nothing to confirm on that note")
            if notebox.choices(note):
                raise StudioError("that reading came with choices; pick one of them, or say what you meant instead")
            if text:
                self._say(note, "you", text)
            note["status"] = "go"
        elif action == "back":  # not what they meant: a session reads it again, with what they added
            if status != "confirm":
                raise StudioError("there is nothing to send back on that note")
            if not text:
                raise StudioError("say what you meant instead")
            self._say(note, "you", text)
            note["status"] = "new"
        elif action == "reply":
            if status not in ("talk", "go", "new"):
                raise StudioError("that note is not open for a reply")
            if not text:
                raise StudioError("write your reply first")
            self._say(note, "you", text)
        elif action == "kind":  # the user sorts it themselves, says a session sorted it wrong, or hands it back unsorted ("")
            if kind and kind not in NOTE_KINDS:
                raise StudioError(f"a note is one of: {', '.join(NOTE_KINDS)}, or nothing for a session to sort it")
            if status in ("done", "parked"):
                raise StudioError("that note is closed; open it again first")
            if kind == (note.get("kind") or "") and (kind or status == "new"):
                return note  # the category it has already: nothing changes, and no session is handed it again
            note.update(kind=kind, kind_by="you" if kind else "", reading="", lane="", session="", anyone=False,
                        status="later" if kind == "later" else "new",
                        reading_options=[], options_after=len(note.get("thread") or []))
        elif action == "send":  # to a session by hand, or to whichever comes first
            if status != "go":
                raise StudioError("only a note that is to be worked in can be sent to a session")
            note.update(lane="", session=session, anyone=not session)
        elif action == "urgent":
            note["urgent"] = not note.get("urgent")
        elif action in ("park", "done"):
            if status in ("done", "parked"):
                raise StudioError("that note is already closed")
            note.update(status="parked" if action == "park" else "done", closed=iso_now(), closed_by="you")
        elif action == "reopen":
            if status not in ("done", "parked", "later"):
                raise StudioError("that note is open already")
            if text:
                self._say(note, "you", text)
            talk = note.get("kind") == "discussion" and bool(note.get("thread")) and note["thread"][-1]["who"] == "you"
            if note.get("kind") == "later":
                note.update(kind="", kind_by="")
            note["status"] = "talk" if talk else "new"
        else:
            raise StudioError("say confirm, back, reply, kind, send, urgent, park, done or reopen")
        return self._save_note(note)

    def attach_file(self, nid: str, name: str, stream, length: int, lock=None) -> dict:
        """A file the user put on a note, from the page: any kind, any size, kept beside the note and out of git.
        The bytes are written before `lock` is taken, so a big upload never holds up other clicks."""
        import contextlib
        from . import notefiles
        note = self.note(nid)
        if note["status"] not in notebox.OPEN and note["status"] != "later":
            raise StudioError("that note is closed; open it again to add a file")
        try:
            entry = notefiles.receive(self.home, note["id"], name, stream, length, {f["name"] for f in note.get("files") or []})
        except notefiles.FilesError as err:
            raise StudioError(str(err)) from err
        with lock or contextlib.nullcontext():
            note = self.note(nid)  # read again: the upload took a while and the note may have moved on
            note.setdefault("files", []).append(entry)
            return self._save_note(note)

    def unfile(self, nid: str, name: str) -> dict:
        """Take a file off a note again (the user attached the wrong one)."""
        from . import notefiles
        note = self.note(nid)
        if note["status"] not in notebox.OPEN and note["status"] != "later":
            raise StudioError("that note is closed; open it again first")
        if not any(f["name"] == name for f in note.get("files") or []):
            raise StudioError(f"{nid} has no file {name!r}")
        notefiles.drop(self.home, note["id"], name)
        note["files"] = [f for f in note["files"] if f["name"] != name]
        return self._save_note(note)

    def notes_view(self) -> list[dict]:
        """Every note, with who it waits on and the session it is with, as the page shows it."""
        lane_rows, sessions, told = notebox.lanes(self.home), notebox.alive(self.home), notebox.told(self.home)
        from . import notefiles

        def name(sid: str) -> str:
            rec = sessions.get(sid) or {}
            return rec.get("title") or rec.get("prompt") or "a session"

        def stamp(at: float) -> str:
            when = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).replace(microsecond=0)
            return when.isoformat().replace("+00:00", "Z")

        out = []
        for note in self.notes():
            to, was = notebox.route(note, lane_rows, sessions), told.get(note["id"]) or {}
            handed = was if was.get("key") == notebox.key(note) and was.get("session") in sessions else None
            files = [dict(f, here=bool(notefiles.here(self.home, note["id"], f["name"]))) for f in note.get("files") or []]
            asks = notebox.choices(note) if note["status"] in notebox.OPEN else None  # the set of choices that still takes a click
            out.append(dict(note, files=files, waits=notebox.waits(note), to=to, choice_at=asks[0] if asks else None,
                            to_name=(lane_rows.get(note.get("lane")) or {}).get("name") or (name(to) if to not in ("", "*") else ""),
                            handed={"session": handed["session"], "name": name(handed["session"]), "at": stamp(handed["at"])} if handed else None))
        return out

    _GIT_CACHE: dict = {}

    def repo_git(self) -> dict:
        """The project folder as git sees it: branch, version, the last commits. Read only."""
        root = self.repo_root()
        if root is None or not (root / ".git").exists():
            return {}
        updated = self.now().get("updated") or ""
        try:
            key = (str(root), (root / ".git" / "logs" / "HEAD").stat().st_mtime_ns, updated)
        except OSError:
            key = (str(root), 0, updated)
        if Studio._GIT_CACHE.get("key") == key:
            return Studio._GIT_CACHE["value"]

        def git(*args) -> str:
            try:
                out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=8,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                return ""
            return out.stdout.decode("utf-8", errors="replace").strip() if out.returncode == 0 else ""

        commits = []
        for line in git("log", "-n", "12", "--no-merges", "--format=%h%x1f%cI%x1f%s").splitlines():
            parts = line.split("\x1f")
            if len(parts) == 3:
                commits.append({"sha": parts[0], "date": parts[1], "subject": parts[2]})
        count = git("rev-list", "--count", "--no-merges", f"--since={updated}", "HEAD") if updated else ""
        try:
            version = (root / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            version = ""
        value = {"branch": git("rev-parse", "--abbrev-ref", "HEAD"), "head": git("rev-parse", "--short", "HEAD"),
                 "version": version, "commits": commits, "since_now": int(count) if count.isdigit() else 0}
        Studio._GIT_CACHE.update(key=key, value=value)
        return value

    def overview(self) -> dict:
        from . import board, setup
        hooks = bool(setup.hooks_on())
        return {"now": self.now(), "repo": self.repo_git(), "milestones": self.roadmap(), "hands": self._hands_shown(),
                "board": board.view(self), "live": board.live(self), "hooks": hooks, "hooks_notes": setup.hooks_hand_over_all(),
                "setup": board.checklist(self, hooks), "setup_hidden": bool(self.page_prefs().get("setup_hidden")),
                "move_in": str(MOVE_IN) if MOVE_IN.is_file() and not self.config.get("site") else ""}

    # ------------------------------------------------- the files behind a slot
    def repo_file(self, rel: str) -> Path:
        """A file of the project folder the user may look at or hear from the Library. Media only."""
        root = self.repo_root()
        if root is None:
            raise StudioError("no project_repo in studio.toml")
        root = root.resolve()
        path = (root / rel).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in EXT_KIND:
            raise StudioError("no such file")
        return path

    def slot_files(self, slot: dict) -> list[dict]:
        """What the user can open for a slot: the approved master, and what the project holds today.
        `project_path` is a file, a folder or a glob (content/audio/*/step_*.wav)."""
        out = []
        kind = slot.get("kind", "")
        cur = slot.get("current") or {}
        lib = (self.home / cur["library"]) if cur.get("library") else None
        if lib and lib.is_dir():
            for p in sorted(lib.rglob("*")):
                if p.is_file() and p.suffix.lower() in EXT_KIND:
                    out.append({"url": "/" + p.relative_to(self.home).as_posix(), "kind": file_kind(p.name, kind),
                                "label": p.stem.replace("_", " "), "from": "library"})
        root = self.repo_root()
        pattern = slot.get("project_path") or ""
        if root is not None and pattern and ".." not in pattern and not Path(pattern).is_absolute():
            root = root.resolve()
            hits = sorted(root.glob(pattern)) if any(ch in pattern for ch in "*?[") else [root / pattern]
            files = []
            for hit in hits:
                files += sorted(hit.rglob("*")) if hit.is_dir() else [hit]
            for p in files:
                if len(out) >= 80:
                    break
                if p.is_file() and p.suffix.lower() in EXT_KIND:
                    rel = p.relative_to(root).as_posix()
                    out.append({"url": "/repo/" + rel, "kind": file_kind(p.name, kind), "label": rel, "from": "repo"})
        return out

    # ------------------------------------------------- the record, kept in git
    def _git(self, *args, timeout: int = 30):
        try:
            return subprocess.run(["git", "-C", str(self.home), *args], capture_output=True, timeout=timeout,
                                  text=True, encoding="utf-8", errors="replace",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as err:
            raise StudioError(f"git did not run: {err}") from err

    def unsaved(self) -> int | None:
        """How many files in the home differ from its last commit. None: the home keeps no history."""
        if not (self.home / ".git").exists():
            return None
        out = self._git("status", "--porcelain")
        return len([line for line in out.stdout.splitlines() if line.strip()]) if out.returncode == 0 else None

    def save(self, message: str = "") -> dict:
        """Commit everything in the home and push it: what the user judged and ruled, and what was filed for them."""
        if not (self.home / ".git").exists():
            raise StudioError(f"{self.home} keeps no history yet: run `git init` in it once")
        if self.unsaved():  # the index carries the time it was written: rewrite it only beside real changes
            self.write_index()
        changed = [line[3:].strip().strip('"') for line in self._git("status", "--porcelain").stdout.splitlines() if line.strip()]
        out = {"files": len(changed), "commit": "", "pushed": False, "note": ""}
        if changed:
            areas: dict[str, int] = {}
            for path in changed:
                top = path.split("/")[0] if "/" in path else "the home"
                areas[top] = areas.get(top, 0) + 1
            subject = message.strip() or "Studio: " + ", ".join(f"{n} in {a}" for a, n in sorted(areas.items(), key=lambda kv: -kv[1])[:6])
            added = self._git("add", "-A")
            done = added if added.returncode else self._git("commit", "-q", "-m", subject)
            if done.returncode:
                raise StudioError(f"the commit failed: {(done.stderr or done.stdout).strip()}")
            out["commit"] = self._git("rev-parse", "--short", "HEAD").stdout.strip()
        remotes = self._git("remote").stdout.split()
        if not remotes:
            out["note"] = "no remote is set, so nothing was pushed"
            return out
        tracked = self._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode == 0
        branch = self._git("branch", "--show-current").stdout.strip()
        remote = "origin" if "origin" in remotes else remotes[0]
        if tracked:  # another copy (a server's, for the phone) may have pushed since: take its commits first
            self._git("fetch", "-q", timeout=120)
            if self._git("rev-list", "--count", "HEAD..@{u}").stdout.strip() not in ("", "0"):
                joined = self._git("rebase", "-q", "@{u}", timeout=120)
                if joined.returncode:
                    self._git("rebase", "--abort")
                    out["note"] = ("the other copy changed the same thing, so nothing was pushed: "
                                   + ((joined.stderr or joined.stdout).strip().splitlines() or ["no reason given"])[0])
                    return out
        push = self._git("push", timeout=180) if tracked else self._git("push", "-u", remote, branch, timeout=180)
        out["pushed"] = push.returncode == 0
        if not out["pushed"]:
            out["note"] = "the push failed: " + ((push.stderr or push.stdout).strip().splitlines() or ["no reason given"])[-1]
        return out

    # ---------------------------------------------- how the user likes the page
    @staticmethod
    def ui() -> dict:
        return read_json(PREFS, {}) or {}

    @staticmethod
    def set_ui(scale=None, theme=None, volume=None, notify=None) -> dict:
        """The page's size, theme and play bar volume, and whether Windows tells the user what lands in Needs you, kept beside the
        tool so every Studio and window opens the way the user left it."""
        ui = Studio.ui()
        if notify is not None:
            if not isinstance(notify, bool):
                raise StudioError("notify is true or false")
            if notify and not ui.get("notify"):
                ui["notify_since"] = iso_now()  # what already waits then is not new
            ui["notify"] = notify
        if scale is not None:
            try:
                ui["scale"] = round(min(2.0, max(0.75, float(scale))), 2)
            except (TypeError, ValueError) as err:
                raise StudioError("scale is a number, 1 for the page as drawn") from err
        if theme is not None:
            if theme not in ("dark", "light"):
                raise StudioError("theme is dark or light")
            ui["theme"] = theme
        if volume is not None:
            level = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and x == x
            if not isinstance(volume, dict) or not level(volume.get("level")) or not level(volume.get("back", 1)):
                raise StudioError("volume is a level from 0 to 1, with muted true or false")
            ui["volume"] = {"level": round(min(1.0, max(0.0, float(volume["level"]))), 2), "muted": volume.get("muted") is True,
                            "back": round(min(1.0, max(0.0, float(volume.get("back", 1)))), 2)}
        write_json(PREFS, ui)
        return ui

    # ------------------------------------------------------------------ views
    def _shown(self, ids: list[str]) -> tuple[list, list]:
        batches, held = [], []
        for batch_id in ids:
            batch = self.load_batch(batch_id)
            if batch["status"] != "building":
                batches.append(self.summary(batch))
                continue
            # made, checked and refused: the user is told it exists, and why they were not shown it
            errors = [c["msg"] for c in batch.get("checks", []) if c.get("level") == "error"]
            errors += [f"{cand['id']}: {c['msg']}" for cand in batch.get("candidates", [])
                       for c in cand.get("checks", []) if c.get("level") == "error"]
            if errors:
                held.append({"id": batch_id, "title": batch.get("title", batch_id), "kind": batch.get("kind"),
                             "errors": errors})
        return batches, held

    def state(self) -> dict:
        batches, held = self._shown(self.batch_ids())
        batches.sort(key=lambda b: b.get("filed") or b.get("created") or "", reverse=True)
        samples, samples_held = self._shown(self.sample_ids())
        samples.sort(key=lambda b: b["order"])
        return {"project": self.config.get("project"), "home": str(self.home), "static": False, "site": str(self.config.get("site") or ""),
                "idea": (read_json(self.overview_dir / "idea.json", {}) or {}).get("stage", ""),
                "limits": self.config.get("review"), "batches": batches, "held": held,
                "samples": samples, "samples_held": samples_held, "ui": self.ui(),
                "slots": [dict(s, files=self.slot_files(s)) for s in self.slots()],
                "decisions": self.decisions(), "test_runs": self.test_runs(), "overview": self.overview(),
                "has_test_runs": bool(self.test_run_dirs()), "motions": self.motions(),
                "notes": self.notes_view(), "sync": read_json(self.home / "live" / "sync.json", None), "stamp": self.stamp()}

    def stamp(self) -> str:
        """Changes whenever anything the user could see changes; the page polls it."""
        parts = []
        for folder in ([self.batches_dir] + [self.batches_dir / b for b in self.batch_ids()] +
                       [self.samples_dir] + [self.samples_dir / b for b in self.sample_ids()] +
                       [self.slots_dir, self.decisions_file.parent, self.triage_file.parent, self.overview_dir,
                        self.motions_dir, self.notes_dir]):
            try:
                for p in folder.iterdir():
                    if p.is_file() and p.suffix in (".json", ".jsonl"):
                        st = p.stat()
                        parts.append(f"{p.name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                continue
        for root in self.test_run_dirs():
            try:
                parts.append(f"{root}:{root.stat().st_mtime_ns}:{sum(1 for _ in root.iterdir())}")
            except OSError:
                continue
        try:  # a note handed to a session shows as handed over
            st = (self.home / "live" / "notes.json").stat()
            parts.append(f"told:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
        root = self.repo_root()
        if root is not None:  # a commit in the project folder moves the overview
            try:
                st = (root / ".git" / "logs" / "HEAD").stat()
                parts.append(f"repo:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass
        import hashlib
        return hashlib.sha1("|".join(sorted(parts)).encode()).hexdigest()[:16]

    def write_index(self) -> list[Path]:
        """Plain-text views for people and agents who would rather read than click."""
        state = self.state()
        waiting = [b for b in state["batches"] if b["status"] in ("open", "draft")]
        pending = [b for b in state["batches"] if b["status"] == "submitted"]
        lines = [f"# {state['project']}: studio index", "", f"Written {iso_now()} by `studio.py index`. Do not edit.", "",
                 f"## Waiting on the user ({len(waiting)})", ""]
        lines += [f"- `{b['id']}`: {b['title']} ({b['kind']}, {b['count']} candidates)" for b in waiting] or ["- nothing"]
        lines += ["", f"## Waiting on Claude ({len(pending)})", ""]
        lines += [f"- `{b['id']}`: {b['title']}: {b['action']}" for b in pending] or ["- nothing"]
        lines += ["", "## Slots", "", "| Slot | Kind | Status | Current | Used at |", "|---|---|---|---|---|"]
        for s in sorted(state["slots"], key=lambda s: (s.get("group", ""), s["id"])):
            cur = s.get("current") or {}
            lines.append(f"| `{s['id']}` | {s.get('kind', '')} | {s.get('status', '')} | "
                         f"{('v' + str(cur.get('version')) + ' from ' + str(cur.get('batch'))) if cur else ''} | "
                         f"{s.get('project_path', '')} |")
        index = self.home / "INDEX.md"
        index.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        dl = [f"# {state['project']}: decisions", "",
              "Newest first. The user's words are quoted exactly. Written by `studio.py index`; "
              "the record is `decisions/decisions.jsonl`.", ""]
        for d in reversed(state["decisions"]):
            head = f"## {d['id']}" + (f" ({d['legacy']})" if d.get("legacy") else "") + f": {d['title']}"
            dl += [head, "", f"{d.get('date', '')} · {d.get('status', 'active')} · "
                   f"{(d.get('source') or {}).get('type', '')} {(d.get('source') or {}).get('ref', '')}".rstrip(), ""]
            if d.get("his_words"):
                dl += ["> " + d["his_words"].replace("\n", "\n> "), ""]
            if d.get("ruling"):
                dl += [d["ruling"], ""]
        dec = self.home / "decisions" / "DECISIONS.md"
        dec.parent.mkdir(parents=True, exist_ok=True)
        dec.write_text("\n".join(dl) + "\n", encoding="utf-8", newline="\n")
        return [index, dec]


DEFAULT_TOML = '''# Studio settings. Edit freely; the tool reads this file on every start.

project = "{project}"

# Where approved assets are copied to. Forward slashes work on Windows.
project_repo = "{project_repo}"

port = 8770

[review]
max_candidates = 6      # per batch; past this, judging gets sloppy
max_open_batches = 8    # filing warns when the user's inbox is already this full

# A candidate that breaks a rule is flagged before the user ever sees it.
[checks.audio]
max_peak_dbfs = -20.0
max_seconds = 3.0
sample_width_bits = 16

[checks.model]
max_triangles = 5000

[checks.texture]
max_size = 2048
power_of_two = true

[checks.image]
min_width = 512

[checks.file]
max_mb = 64

# Folders the project writes test-run sessions into (each holds f8-<n>/ reports).
[test_runs]
dirs = []

# The notes box: how long a note you typed waits before it is handed to a session in the middle
# of its work. A session that finishes a turn is handed it at once.
[notes]
after_minutes = 10

# What "ship the winner" means for each kind of asset, as steps for Claude Code.
# studio.py todo prints them after the copy step.
[recipes.audio]
steps = []
[recipes.model]
steps = []
[recipes.texture]
steps = []
[recipes.image]
steps = []
[recipes.in_app]
steps = []
'''
