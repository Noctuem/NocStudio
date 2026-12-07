#!/usr/bin/env python3
"""Studio: file candidates for the user's judgment, act on their verdicts, keep what was decided.

    python studio.py serve --open                 the user judges in the browser
    python studio.py status                       what waits on whom
    python studio.py todo                         verdicts the user submitted that nobody acted on yet

Filing a batch (Claude Code does this, never by hand-editing JSON):

    python studio.py new creature-model --kind model --slot enemy.creature.model \\
        --title "Creature model" --ask "Which creature goes into the hall?" \\
        --look "Height against the 1.8 m figure" --target height_m=1.8
    python studio.py add <batch> out/a.glb out/a.png --title "Faceted" --tool blender --seed 3
    python studio.py file <batch>                 runs the checks; only a clean batch reaches the user

Needs Python 3.11 or newer and nothing else. The studio home is --home, or
STUDIO_HOME, or the folder above this file when it holds a studio.toml.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from studiolib import bake, board, checks, notes as notebox, server, setup, sync  # noqa: E402
from studiolib.store import (HAND_KINDS, HAND_STATUS, KINDS, MILESTONE_STATUS, MODES, NOTE_KINDS, OLD_KIND,  # noqa: E402
                             OLD_SOURCE, OLD_STATUS, SLOT_STATUS, TRIAGE_STATUS, Studio, StudioError)
from studiolib.store import box_text, span_head  # noqa: E402


def today_names(argv: list[str]) -> list[str]:
    """Old values in a command line (a skill written before the rename): --kind ingame, --status in_game,
    --type playtest. Each is passed on under its name today."""
    old = {"--kind": OLD_KIND, "--status": OLD_STATUS, "--type": OLD_SOURCE}
    out = list(argv)
    for i, arg in enumerate(out):
        flag, eq, value = arg.partition("=")
        if eq and flag in old:
            out[i] = flag + "=" + old[flag].get(value, value)
        elif i and out[i - 1] in old:
            out[i] = old[out[i - 1]].get(arg, arg)
    return out


def find_home(arg: str) -> Path:
    if arg:
        return Path(arg)
    if os.environ.get("STUDIO_HOME"):
        return Path(os.environ["STUDIO_HOME"])
    here = Path(__file__).resolve().parent
    for cand in (here.parent, here, Path.cwd()):
        if (cand / "studio.toml").exists():
            return cand
    raise StudioError("no studio home: pass --home <folder>, set STUDIO_HOME, or run: studio.py init <folder>")


def pairs(items) -> dict:
    out = {}
    for item in items or []:
        if "=" not in item:
            raise StudioError(f"{item!r}: write it as key=value")
        key, value = item.split("=", 1)
        try:
            out[key] = json.loads(value)
        except ValueError:
            out[key] = value
    return out


def text_arg(value: str, file_value: str) -> str:
    if file_value:
        return Path(file_value).read_text(encoding="utf-8")
    return value or ""


def print_report(report: dict) -> None:
    for line in report["errors"]:
        print(f"  ERROR  {line}")
    for line in report["warnings"]:
        print(f"  warn   {line}")
    if not report["errors"] and not report["warnings"]:
        print("  all checks pass")


# ------------------------------------------------------------------ commands
def cmd_init(a):
    studio = Studio.init(a.folder, a.project, a.repo)
    print(f"studio home ready: {studio.home}")
    print(f"next: edit {studio.home / 'studio.toml'}, then: python {Path(__file__).name} serve --open")


def cmd_create(a):
    made = setup.create(a.repo, project=a.project, home=a.to, port=a.port, agents=a.agents or ["claude"])
    print(f"Studio for {made['project']} is ready.")
    print(f"  home      {made['home']}" + ("" if made["git"] else "   (no git history: git init it by hand)"))
    print(f"  open it   {made['launcher']}   (port {made['port']})")
    for skill in made["skills"]:
        print(f"  skill     {skill}")
    print(f"  S is      {made['s']}")
    print(f"\nNext, in {made['repo']}: merge {made['section']} into {' and '.join(made['docs'])}, near the top,")
    print("then move the project in: the goal, milestones, slots, live reporting. The steps are in\n"
          f"{Path(__file__).resolve().parents[1] / 'docs' / 'MOVE-IN.md'}"
          + (" (or the studio-create skill)" if "claude" in (a.agents or ["claude"]) else "") + "; S status lists what is left.")


def cmd_studios(a):
    rows = setup.studios()
    if not rows:
        print("no studio is registered yet")
    for r in rows:
        print(f"{r['name']:24} port {r['port']}  {r['home']}  <-  {r['repo']}")


def cmd_serve(a):
    server.serve(find_home(a.home), a.port, a.host, a.open, hosts=a.allow)


def cmd_serve_all(a):
    server.serve_all(a.homes, a.port, a.host, hosts=a.allow)


def cmd_share(a):
    from studiolib import share
    s = Studio(find_home(a.home))
    started = time.time_ns()
    if a.action == "make":
        rec = share.make(s, a.items, title=a.title, hours=a.time, by=os.environ.get("STUDIO_SESSION") or "claude-code", grab=True)
        sync.page_wrote(s.home, started, "/api/share", now=False)  # the next sync sends it, even while a session works here
        print(f"{rec['id']}: {len(rec['files'])} file(s) until {rec['expires']}")
        print(rec["url"] or f"(no public address set: [share] url in hub.toml or studio.toml) token {rec['token']}")
        if rec["clip_url"]:
            print(f"Straight to the clip: {rec['clip_url']}")
        if rec["clip"] and not rec["still"]:
            import shutil
            print("No still of the clip (" + ("ffmpeg could not take a frame" if shutil.which("ffmpeg") else "ffmpeg is not on PATH")
                  + "), so a chat such as Discord shows the link as a plain card.")
        print("It opens once the Studio's sync has taken it to the server, a minute or two from now.")
        return
    if a.action == "stop":
        for sid in a.items:
            print(f"{share.stop(s, sid)['id']}: stopped")
        sync.page_wrote(s.home, started, "/api/share", now=False)
        return
    if a.action == "time":
        if len(a.items) != 2:
            raise StudioError("say: share time <id> <time>, as 1h, 3d or 90d")
        rec = share.retime(s, a.items[0], a.items[1])
        sync.page_wrote(s.home, started, "/api/share", now=False)
        print(f"{rec['id']}: until {rec['expires']}")
        return
    rows = share.listing(s)
    for r in rows:
        if a.all or r["state"] == "live":
            print(f"{r['id']}  {r['state']:8} until {r['expires']}  {len(r['files'])} file(s)  {r['title']}")
            if r["state"] == "live" and r["url"]:
                print(f"            {r['url']}")
    if not rows:
        print("No share links.")


def cmd_serve_shares(a):
    from studiolib import share
    share.serve(a.roots, a.host, a.port, quiet=not a.log)


def cmd_sync(a):
    s = Studio(find_home(a.home))
    if a.setup:
        done = sync.setup(s)
        print("\n".join(done) if done else "Already set up.")
        return
    out = sync.step(s, a.commit)
    bits = [f"committed {out['committed']}" if out["committed"] else "",
            f"took {out['took']} commit{'s' if out['took'] != 1 else ''}" if out["took"] else "",
            f"pushed {out['pushed']}" if out["pushed"] else ""]
    print(("; ".join(b for b in bits if b) or "Already in step.") if not out["error"] else "NOT synced: " + out["error"])
    if out["waiting"]:
        print("Waiting: " + out["waiting"])
    if out["error"]:
        sys.exit(1)


def cmd_new(a):
    s = Studio(find_home(a.home))
    batch = s.new_batch(a.slug, title=a.title, kind=a.kind, mode=a.mode, slot=a.slot, ask=a.ask,
                        look_at=a.look, brief=text_arg(a.brief, a.brief_file), parent=a.parent,
                        max_winners=a.max_winners, targets=pairs(a.target), dest=a.dest, steps=a.step,
                        launch=a.launch, date=a.date, filed_by=a.by, round_no=a.round)
    print(batch["id"])


def cmd_add(a):
    s = Studio(find_home(a.home))
    made = {k: v for k, v in (("tool", a.tool), ("model", a.model), ("seed", a.seed), ("source", a.source),
                              ("prompt", text_arg(a.prompt, a.prompt_file))) if v not in (None, "")}
    if a.param:
        made["params"] = pairs(a.param)
    if a.ref:
        made["refs"] = a.ref
    if a.bpm is None and (a.beats is not None or a.first_beat is not None):
        raise StudioError("--beats and --first-beat say how to count a tempo; give the tempo too, as --bpm 120")
    tempo = None if a.bpm is None else {"bpm": a.bpm, "beats": 4 if a.beats is None else a.beats, "first": a.first_beat or 0.0}
    if tempo and not (1 <= tempo["beats"] <= 32 and tempo["first"] >= 0):
        raise StudioError("--beats is 1 to 32 beats to the bar, and --first-beat is a second from the start, 0 or later")
    cand = s.add_candidate(a.batch, a.files, cid=a.id, title=a.title, summary=a.summary, label=a.label,
                           body=text_arg(a.body, a.body_file), recommended=a.recommended, made_with=made,
                           slot=a.slot, dest=a.dest, motion=a.motion, tempo=tempo)
    print(f"{a.batch}: added candidate {cand['id']} ({len(cand['files'])} file{'s' if len(cand['files']) != 1 else ''})")


def cmd_carry(a):
    s = Studio(find_home(a.home))
    cand = s.carry(a.batch, a.from_batch, a.candidate, a.id)
    print(f"{a.batch}: carried {a.from_batch}/{a.candidate} in as {cand['id']}")


def cmd_context(a):
    Studio(find_home(a.home)).add_context(a.batch, a.file, a.label)
    print(f"{a.batch}: reference added")


def cmd_check(a):
    s = Studio(find_home(a.home))
    batch = s.load_batch(a.batch)
    report = checks.check_batch(s, batch)
    s.save_batch(batch)
    print(f"{a.batch}:")
    print_report(report)
    return 1 if report["errors"] else 0


def cmd_file(a):
    s = Studio(find_home(a.home))
    report = s.publish(a.batch, force=a.force)
    batch = s.load_batch(a.batch)
    print(f"{a.batch}:")
    print_report(report)
    if not report["ready"]:
        print("NOT filed: fix the errors and file again. The user has not been shown this batch.")
        return 1
    n = len(batch["candidates"])
    print(f"Filed. Say to the user, in one line: \"{batch['title']} is in the Studio ({n} to judge).\"")
    return 0


def cmd_withdraw(a):
    """Take batches the user has not judged (filed or not) out of the Inbox and the to-file list, to be made again."""
    import datetime
    s = Studio(find_home(a.home))
    code = 0
    for bid in a.batch:
        batch = s.load_batch(bid)
        if batch["status"] not in ("open", "draft", "building") or (batch["status"] == "draft" and not a.started):
            print(f"{bid}: left as it is ({batch['status']}: the user has judged or started it)")
            code = 1
            continue
        batch["ready"] = False
        batch["withdrawn"] = {"why": a.why, "on": datetime.date.today().isoformat()}
        s.save_batch(batch)
        print(f"{bid}: out of the Inbox ({a.why})")
    return code


def cmd_status(a):
    s = Studio(find_home(a.home))
    state = s.state()
    groups = {"open": [], "draft": [], "submitted": [], "processed": []}
    for b in state["batches"]:
        groups.setdefault(b["status"], []).append(b)
    building = [b for b in s.batch_ids() if s.load_batch(b)["status"] == "building"]
    print(f"{state['project']}  ({s.home})")
    view = state["overview"]["board"]
    cur = next((m for m in view["milestones"] if m.get("status") == "current"), None)
    print(f"\n{view['pct']:g}% of the way, {view['milestones_done']} of {len(view['milestones'])} milestones done"
          + (f"; now {cur['id']} {cur.get('name', '')} at {cur['pct']:g}%" if cur else ""))
    for lane in view["lanes"]:
        print(f"  running  {lane['id']}  {lane['name']}  [{lane['state']}]" + (f"  eta {lane['eta']}" if lane.get("eta") else ""))
    lines = state["overview"].get("setup") or []
    must = [x for x in lines if not x.get("optional")]
    if any(not x["done"] for x in lines):  # the Getting organised list, as the Overview shows it (docs/MOVE-IN.md works through it)
        print(f"\nGetting organised: {sum(x['done'] for x in must)} of {len(must)} needed"
              + ("" if any(not x["done"] for x in must) else " (the box is gone; what is left is only if the project has any)"))
        for x in lines:
            print(f"  [{'x' if x['done'] else ' '}] {x['id']:6} {x['title']}" + ("  (only if it has any; not counted)" if x.get("optional") else ""))
    print(f"\nWaiting on the user: {len(groups['open']) + len(groups['draft'])}")
    for b in groups["open"] + groups["draft"]:
        print(f"  {b['id']}  {b['title']}  [{b['kind']}, {b['count']}]" + ("  (they have started)" if b["status"] == "draft" else ""))
    print(f"\nWaiting on Claude: {len(groups['submitted'])}   (studio.py todo)")
    for b in groups["submitted"]:
        print(f"  {b['id']}  {b['title']}  -> {b['action']}")
    hands = [x for x in s.hands() if x.get("status") == "open"]
    if hands:
        print(f"\nIn Needs you, for the user to do or answer: {len(hands)}")
        for x in hands:
            print(f"  {x['id']}  {x['title']}")
    unseen = s.unseen_hands()
    if unseen:
        print(f"\nThe user answered, and nobody has read it: {len(unseen)}   (studio.py todo)")
    if building:
        print(f"\nNot filed yet: {len(building)}")
        for b in building:
            print(f"  {b}")
    counts = {}
    for slot in state["slots"]:
        counts[slot["status"]] = counts.get(slot["status"], 0) + 1
    if counts:
        print("\nSlots: " + ", ".join(f"{counts[k]} {k.replace('_', ' ')}" for k in SLOT_STATUS if k in counts))
    open_notes = sum(1 for p in state["test_runs"] for r in p["reports"] if r["triage"].get("status") == "open")
    if state["test_runs"]:
        print(f"Test-run notes not yet answered: {open_notes}")
    print(f"Closed batches: {len(groups['processed'])}   Decisions on record: {len(state['decisions'])}")
    note_line(s)
    reminders(s)


def note_line(s: Studio) -> None:
    """The user's notes that no session has dealt with: the hooks hand them over, and this says so when asked."""
    rows = s.notes_view()
    mine, theirs = [n for n in rows if n["waits"] == "claude"], [n for n in rows if n["waits"] == "you"]
    if mine:
        print(f"\nNotes from the user that wait on a session: {len(mine)}   (studio.py note waiting)")
    if theirs:
        print(f"Notes that wait on the user, on the page: {len(theirs)}")


def reminders(s: Studio) -> None:
    """What a session must not leave behind: a board that is not true, unsaved history, a skill that has fallen behind."""
    for line in board.advice(s):
        print(f"\n{line}")
    n = s.unsaved()
    if n:
        print(f"\nThe Studio has {n} unsaved change{'s' if n != 1 else ''} (the user's verdicts and answers on the page count). "
              f"Before this session ends: studio.py save")
    root = s.repo_root()
    own = s.home / "claude" / "skills" / "studio" / "SKILL.md"
    for copy in setup.skill_copies(root) if root else []:  # one copy per agent that works in the project
        try:
            source = own.read_text(encoding="utf-8") if own.is_file() else setup.skill_text(s.config.get("project") or root.name, s.home, root)
            if source.replace("\r\n", "\n") != copy.read_text(encoding="utf-8").replace("\r\n", "\n"):
                print(f"\nThis repo's studio skill has fallen behind the Studio's. Copy it over, and commit it there:\n  "
                      + (f"{own}  ->  {copy}" if own.is_file() else f"studio.py skill --out {copy}"))
        except (OSError, ValueError):  # a copy that is not UTF-8 (written by PowerShell's >) is not read
            pass


def cmd_save(a):
    s = Studio(find_home(a.home))
    out = s.save(a.message or "")
    print(f"Committed {out['files']} file{'s' if out['files'] != 1 else ''} as {out['commit']}." if out["commit"] else "Nothing new to commit.")
    print("Pushed." if out["pushed"] else f"NOT pushed: {out['note']}.")


def cmd_install_skill(a):
    for who in a.agents or ["claude"]:
        print(f"Wrote {setup.install_create_skill(who=who)}\nIn any project, say to {setup.agent(who)['name']}: create a studio page for this")


def cmd_skill(a):
    s = Studio(find_home(a.home))
    own = s.home / "claude" / "skills" / "studio" / "SKILL.md"
    root = s.repo_root()
    text = (own.read_text(encoding="utf-8") if own.is_file()
            else setup.skill_text(s.config.get("project") or (root.name if root else s.home.name), s.home, root or s.home))
    if a.out:  # written by the tool, as UTF-8: PowerShell's > would write UTF-16
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
        print(f"Wrote {out}")
        return
    sys.stdout.write(text)


def voice_line(v, note: str, pad: str) -> None:
    """A spoken note under the note it made: the recording, and the words as transcribed where the note differs."""
    if not v:
        return
    print(f"{pad}spoken" + (f", {v['seconds']:g} s" if v["seconds"] else "") + f"; the recording: {v['file'] or '(not here)'}")
    if v["text"] and v["text"] != (note or "").strip():
        print(f"{pad}as transcribed: \"{v['text']}\"")
    elif not v["text"] and not note:
        print(f"{pad}it has no transcript: `studio.py voice` says why")


def cmd_voice(a):
    """Spoken notes: how they are turned into words here, and the words of one recording."""
    from studiolib import voice
    cfg, ways = voice.settings(), voice.ways()
    if a.file:
        got = voice.transcribe(a.file)
        print(got["text"])
        return
    print("Spoken notes are transcribed by: " + (", then ".join(
        f"{cfg['url']} (http)" if w == "http" else f"faster-whisper {cfg['model']} on this machine (local)" for w in ways) or "nothing"))
    if not ways:
        print("  set [voice] in studio.local.toml beside the tool: url = \"http://<service>:<port>\" (it takes POST /api/transcribe), "
              "or install faster-whisper for backend = \"local\"")


def cmd_todo(a):
    s = Studio(find_home(a.home))
    for batch_id in s.batch_ids():  # notes spoken where nothing could transcribe them get their words here, when that works
        batch = s.load_batch(batch_id)
        if batch["status"] == "submitted" and '"voice"' in json.dumps(batch["verdict"]):
            s.voice_fill(batch)
    items = s.todo()
    for item in items:
        if item["action"] in ("another_round", "ship_and_iterate"):
            s.brief(item["batch"])
    unseen = s.unseen_hands()
    edits = s.library_edits()
    if a.json:
        extra = {k: v for k, v in (("hands", unseen), ("library_edits", edits)) if v}
        print(json.dumps(dict(verdicts=items, **extra) if extra else items, indent=2, ensure_ascii=False))
        return
    if edits:
        print(f"{len(edits)} text{'s' if len(edits) != 1 else ''} the user edited in the Library. Their version is the "
              "one that counts: use it where the text lives in the repo (re-record from it if it is a script), then: "
              "studio.py slot seen <slot>\n")
        for e in edits:
            print(f"  {e['slot']}  {e['title']}" + (f"  [{e['group']}]" if e.get("group") else ""))
            print(f"    their version: {e['file']}")
            print(f"    what they changed, in the home: git diff --no-index --word-diff \"{e['before']}\" \"{e['file']}\"")
        print()
    if unseen:
        print(f"{len(unseen)} thing{'s' if len(unseen) != 1 else ''} only the user could do, answered on the page. "
              "Act on each, then: studio.py hand seen <id>\n")
        for x in unseen:
            said = {"done": "they say it is done", "parked": "they parked it", "open": "they opened it again"}[x["status"]]
            print(f"  {x['id']}  {x['title']}: {said}" + (f"  \"{x['his_note']}\"" if x.get("his_note") else ""))
        print()
    if not items:
        print("No verdict waiting." if edits or unseen else "Nothing to do: the user has no submitted verdict waiting.")
        note_line(s)
        reminders(s)
        return
    print(f"{len(items)} verdict{'s' if len(items) != 1 else ''} to act on, oldest first. Their words are quoted exactly.\n")
    for n, item in enumerate(items, 1):
        print(f"{n}. {item['title']}   [{item['batch']}]")
        print(f"   kind {item['kind']} · slot {item['slot'] or '-'} · their call: {item['action'].replace('_', ' ')}")
        if item["his_answer"]:
            print(f"   their answer: \"{item['his_answer']}\"")
        if item["his_note"]:
            print(f"   their note:   \"{item['his_note']}\"")
        for name in ("winners", "keep", "redo", "reject", "unmarked"):
            for row in item[name]:
                if name == "unmarked" and not (row.get("note") or row.get("marks")):
                    continue
                score = f" {row['score']}/10" if row.get("score") else ""
                label = f" ({row['label']})" if row.get("label") else ""
                note = f" \"{row['note']}\"" if row.get("note") else ""
                print(f"   {name.rstrip('s'):7} {row['candidate']}{label}: {row['title']}{score}{note}")
                voice_line(row.get("voice"), row.get("note", ""), "           ")
                if row.get("edited"):
                    print(f"           the user edited it; their version: {row['edited']}")
                marks = row.get("marks")
                if marks and "spans" in marks:  # a clip or a sound: moments and stretches of time, each with its own note
                    what = "clip" if marks["on"] == "video" else "sound"
                    tempo = marks.get("tempo")
                    about = ", ".join(x for x in (marks.get("file", ""), f"{marks['length']:.2f} s" if marks.get("length") else "",
                                                  f"{tempo['bpm']:g} beats a minute, {tempo['beats']} to the bar" if tempo else "",
                                                  f"{marks['fps']:g} frames a second" if marks.get("fps") else "",
                                                  f"{marks['size'][0]} x {marks['size'][1]}" if marks.get("size") else "") if x)
                    print(f"           marks on the timeline of the {what}" + (f" ({about})" if about else "")
                          + f"; the sheet: {marks['picture'] or '(not saved; ask them to open it again)'}")
                    for m in marks["spans"]:
                        print(f"             {span_head(m, marks['on'])}: " + (f"\"{m['note']}\"" if m["note"] else "(no note)"))
                        voice_line(m.get("voice"), m["note"], "                     ")
                        if m["where"]:
                            print(f"                     where: {m['where']}")
                        if m["picture"]:
                            print(f"                     its own picture: {m['picture']}")
                        if m.get("box"):
                            print(f"                     box: {box_text(m, marks)}")
                            for more in m["box_pictures"]:
                                print(f"                     the box on its {more['frame']} frame: {more['picture']}")
                    marks = None
                if marks:
                    print(f"           marked in colours; the picture of it: {marks['picture'] or '(not saved; ask them to open it again)'}")
                    for m in marks["colours"]:
                        said = f"\"{m['note']}\"" if m["note"] else "(no note)"
                        print(f"             {m['colour']:7} {said}" + (f"\n                     at {m['where']}" if m["where"] else ""))
                        voice_line(m.get("voice"), m["note"], "                     ")
        print("   do:")
        for k, step in enumerate(item["steps"], 1):
            print(f"     {k}. {step}")
        print()
    print("When the last one is closed: studio.py save")
    reminders(s)


def cmd_brief(a):
    print(Studio(find_home(a.home)).brief(a.batch))


def cmd_import(a):
    s = Studio(find_home(a.home))
    rows = s.import_batch(a.batch, repo=a.repo, dry_run=a.dry_run, again=a.again)
    if not rows:
        print("nothing marked winner or approve")
        return 1
    for row in rows:
        print(f"{'would copy' if a.dry_run else 'copied'} candidate {row['candidate']}"
              + (f" -> slot {row['slot']} v{row['version']}" if row["slot"] else ""))
        if row["library"]:
            print(f"  library  {row['library']}")
        for dest in row["dest"]:
            print(f"  project  {dest}")
        if row.get("dest_skipped"):
            print(f"  project  SKIPPED: {row['dest_skipped']}")
    return 0


def cmd_done(a):
    s = Studio(find_home(a.home))
    result = s.mark_done(a.batch, ruling=a.ruling, commit=a.commit, next_batch=a.next, note=a.note,
                         in_use=a.in_use, by=a.by)
    s.write_index()
    print(f"{a.batch}: closed. Logged as {result['decision']}.")


def cmd_decide(a):
    s = Studio(find_home(a.home))
    rec = s.add_decision(title=a.title, his_words=text_arg(a.words, a.words_file), ruling=a.ruling,
                         source_type=a.type, ref=a.ref, tags=a.tag, supersedes=a.supersedes,
                         legacy=a.legacy, date=a.date)
    s.write_index()
    print(rec["id"])


def cmd_slot(a):
    s = Studio(find_home(a.home))
    if a.action == "seen":
        if not a.id:
            raise StudioError("slot seen needs an id")
        s.see_edits(a.id)
        print(f"{a.id}: the user's edits are marked seen")
        return
    if a.action == "list":
        for slot in sorted(s.slots(), key=lambda x: (x.get("group", ""), x["id"])):
            cur = slot.get("current") or {}
            print(f"{slot['status']:11} {slot['id']:44} {slot.get('kind', ''):8} "
                  f"{'v' + str(cur['version']) if cur else ''}")
        return
    if not a.id:
        raise StudioError("slot set needs an id")
    if a.motion:
        s.motion_ref(a.motion)
    slot = s.set_slot(a.id, title=a.title, kind=a.kind, group=a.group, status=a.status,
                      project_path=a.project_path, notes=a.notes, needed_by=a.needed_by, motion=a.motion)
    print(f"{slot['id']}: {slot['status']}")


def cmd_adopt(a):
    s = Studio(find_home(a.home))
    slot = s.adopt(a.slot, a.files, title=a.title, note=text_arg(a.note, a.note_file), source=a.source,
                   date=a.date, score=a.score, status=a.status or "approved")
    print(f"{slot['id']}: v{slot['current']['version']} in {slot['current']['library']}")


def cmd_put(a):
    s = Studio(find_home(a.home))
    slot = s.put(a.slot, a.files, title=a.title, source=a.source, status=a.status)
    if slot.get("unchanged"):
        print(f"{slot['id']}: the Library already has these files (v{slot['current']['version']})")
    else:
        print(f"{slot['id']}: v{slot['current']['version']} in {slot['current']['library']}")


def cmd_motion(a):
    s = Studio(find_home(a.home))
    if a.action == "list":
        for mid, entry in sorted(s.motions().items()):
            print(f"{mid}  ({entry.get('updated', '')})" + ("   made-up motion for the samples; not the project's" if entry.get("sample") else ""))
            for clip in entry["clips"]:
                print(f"  {mid}:{clip['name']:28} {clip.get('seconds', 0):.2f} s")
        return
    if a.action == "set":
        if len(a.args) != 2:
            raise StudioError("motion set <id> <baked .glb>")
        entry = s.set_motion(a.args[0], a.args[1])
        print(f"{a.args[0]}: {len(entry['clips'])} clips kept")
        return
    if a.action == "bake":
        if len(a.args) != 2:
            raise StudioError("motion bake <id> <samples.json> [--model <the model's .glb>]")
        mid, path = a.args
        try:
            samples = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise StudioError(f"{path}: {err}") from err
        model = Path(a.model) if a.model else None
        if model is None:
            root = s.repo_root()
            if not samples.get("model") or root is None:
                raise StudioError("say which model: --model <file.glb>, or \"model\" in the samples")
            model = root / samples["model"]
        if not model.is_file():
            raise StudioError(f"{model}: no such model")
        tmp = s.motions_dir / f"{mid}.baking.glb"
        try:
            made = bake.bake(model, samples, tmp)
            entry = s.set_motion(mid, tmp)
        finally:
            tmp.unlink(missing_ok=True)
        print(f"{mid}: {len(entry['clips'])} clips baked from {model.name} at scale {made['scale']:g}")
        for clip in made["clips"]:
            print(f"  {mid}:{clip['name']:28} {clip['seconds']:.2f} s" + (f"   ({clip['label']})" if clip["label"] else ""))
        if made["unsampled"]:
            print(f"  not sampled, so they stand still: {', '.join(made['unsampled'])}")
        return
    if len(a.args) < 2 or any("=" not in x for x in a.args[1:]):
        raise StudioError("motion link <batch> <candidate>=<motion set>:<clip> [...]")
    if a.action != "link":
        raise StudioError("motion set | bake | list | link")
    for pair in a.args[1:]:
        cid, ref = pair.split("=", 1)
        s.link_motion(a.args[0], cid, ref)
        print(f"{a.args[0]}: {cid} loops {ref}")


def cmd_notify(a):
    """Push notifications for what lands in Needs you: where they go, a test, and one look by hand."""
    from studiolib import push
    if a.action == "set":
        if a.ntfy is None and a.webhook is None:
            raise StudioError("say --ntfy <address> or --webhook <address> (\"\" turns one off)")
        push.set_addresses(ntfy=a.ntfy, webhook=a.webhook)
    if a.action == "test":
        results = push.test()
        for r in results:
            print(f"  {'sent' if r['ok'] else 'NOT sent':9} {r['way']}{' (' + r['to'] + ')' if r.get('to') else ''}"
                  + ("" if r["ok"] else f": {r['error']}"))
        if not any(r["ok"] for r in results):
            sys.exit(1)
        return
    if a.action == "check":
        homes = [Path(h) for h in a.homes] or [find_home(a.home)]
        rows = []
        for h in homes:
            s = Studio(h)
            rows.append((s.home, push.settings()["url"] or f"http://127.0.0.1:{int(s.config.get('port') or 8770)}/"))
        results = push.check_once(rows)
        print(f"{len(results)} sent" if results else "Nothing new.")
        return
    v, cfg = push.view(), push.settings()
    print(f"ntfy      {v['ntfy'] or '(none)'}")
    print(f"webhook   {v['webhook'] or '(none)'}" + (f"  with {', '.join(cfg['webhook_headers'])}" if cfg["webhook_headers"] else ""))
    print(f"browsers  {v['subscribed']} subscribed to Web Push")
    print(f"kept in   {push.state_file()}")
    if v["last"]:
        print(f"last      {v['last']['at']}  {v['last']['title']}")
        for r in v["last"]["results"]:
            print(f"            {'sent' if r['ok'] else 'NOT sent'} {r['way']}" + ("" if r["ok"] else f": {r['error']}"))


def cmd_app(a):
    from studiolib import app
    if a.install:
        print(f"Made {app.install()}\nOpen the Start menu and type NocStudio. Right-click it there to pin it to the taskbar.")
        return
    app.main()


def cmd_samples(a):
    from studiolib import samples
    s = Studio(find_home(a.home))
    made = samples.build(s, model=a.model, fresh=a.fresh)
    for row in made:
        print(f"  {row['id']:26} {row['note']}")
    print(f"{len(s.sample_ids())} samples under {s.samples_dir}. The user opens them from the Inbox: Samples. "
          f"Nothing in them is counted, recorded or acted on.")


def cmd_migrate(a):
    s = Studio(find_home(a.home))
    changed = s.migrate(dry_run=a.dry_run)
    print(f"{len(changed)} file(s) {'would be' if a.dry_run else 'were'} rewritten under the new names"
          + (":" if changed and a.dry_run else "."))
    if a.dry_run:
        for path in changed:
            print("  " + path)


def cmd_triage(a):
    s = Studio(find_home(a.home))
    entry = s.set_triage(a.key, status=a.status, build=a.build, ref=a.ref, note=a.note)
    print(f"{a.key}: {entry['status']}")


def cmd_milestone(a):
    s = Studio(find_home(a.home))
    if a.action == "list":
        for m in board.view(s)["milestones"]:
            print(f"{m['status']:8} {m['id']:4} {m['pct']:5g}%  {m.get('name', '')}" + (f"  eta {m['eta']}" if m.get("eta") else "")
                  + (f"  ({m['note']})" if m.get("note") else ""))
        return
    if not a.id:
        raise StudioError("milestone set needs an id")
    m = s.set_milestone(a.id, name=a.name, status=a.status, goal=a.goal, question=a.question, note=a.note,
                        estimate=a.estimate, eta=a.eta, weight=a.weight)
    board.snapshot(s)
    print(f"{m['id']}: {m['status']}")


def cmd_step(a):
    s = Studio(find_home(a.home))
    if a.action == "list":
        for m in board.view(s)["milestones"]:
            if a.milestone and m["id"] != a.milestone:
                continue
            print(f"{m['id']}  {m.get('name', '')}  {m['pct']:g}%")
            for step in m.get("steps") or []:
                print(f"  {step['status']:9} {step['id']:28} {step.get('name', '')}")
        return
    if not a.milestone or not a.id:
        raise StudioError("step set <milestone> <step id> --name \"...\" --status ...")
    step = board.set_step(s, a.milestone, a.id, name=a.name, status=a.status, note=a.note, date=a.date)
    print(f"{a.milestone} {step['id']}: {step['status']}   ({board.view(s)['pct']:g}% of the way)")


def cmd_lane(a):
    s = Studio(find_home(a.home))
    if a.action == "list":
        for lane in board.lanes(s):
            print(f"{lane['state']:9} {lane['id']:24} {lane['name']}" + (f"  eta {lane['eta']}" if lane.get("eta") else ""))
        return
    if not a.id:
        raise StudioError(f"lane {a.action} needs an id")
    if a.action == "done":
        lane = board.end_lane(s, a.id, note=a.note, step_status=a.step_status)
        print(f"{lane['id']}: off the board")
        return
    lane = board.set_lane(s, a.id, name=a.name, milestone=a.milestone, step=a.step, state=a.state, eta=a.eta, note=a.note)
    print(f"{lane['id']}: {lane['state']}")


def cmd_log(a):
    s = Studio(find_home(a.home))
    if not a.kind:
        for e in board.events(s, 20):
            print(f"{e['ts']}  {e['kind']:8} {e['text']}")
        return
    board.log(s, a.kind, " ".join(a.text), milestone=a.milestone, step=a.step)
    print(f"logged: {a.kind}")


def cmd_plan(a):
    s = Studio(find_home(a.home))
    if not a.file:
        print(json.dumps(board.plan(s), indent=2, ensure_ascii=False))
        return
    try:
        data = json.loads(Path(a.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise StudioError(f"{a.file}: {err}") from err
    n = board.apply_plan(s, data)
    print(f"Planned: {n['milestones']} milestones, {n['steps']} steps, {n['asks']} asks, {n['slots']} slots. "
          f"{board.view(s)['pct']:g}% of the way.")


def cmd_hooks(a):
    if a.action == "status":
        for who in a.agents or list(setup.AGENTS):
            name, flag = setup.agent(who)["name"], "" if who == "claude" else f" --for {who}"
            events = setup.hooks_installed(who=who)
            print(f"{name} reports {len(events)} kinds of event to {setup.HOOK}"
                  + (", and its sessions are handed the user's notes" if setup.hooks_hand_over(who=who) else "") if events
                  else f"{name}: not installed: studio.py hooks install{flag}   (it edits {setup.hooks_file(who)})")
            if events and not setup.hooks_hand_over(who=who):
                print(f"They were installed before the notes box, so sessions are not handed the user's notes: studio.py hooks install{flag}")
            elif events and who == "claude" and not setup.hooks_wake():
                print("They were installed before the Send verdicts button, which cannot wake a session yet: studio.py hooks install")
        return
    for who in a.agents or ["claude"]:
        out = setup.install_hooks(remove=a.action == "remove", who=who)
        print(f"{'Removed from' if a.action == 'remove' else 'Installed in'} {out['settings']}"
              + (f"\n  as it was before: {out['backup']}" if out["backup"] else ""))
        if who == "codex" and a.action == "install":
            print("  Codex runs a new hook only after you have looked it over: type /hooks in Codex once and trust NocStudio's.")
    if a.action == "install":
        for who in a.agents or ["claude"]:
            name = setup.agent(who)["name"]
            print(f"Every {name} session in a project that has a Studio now shows on its Overview while it works,\n"
                  "and is handed the notes the user leaves for it in the notes box."
                  + (" The page's Send verdicts button\ncan wake one that sits idle, once it has started or finished a turn since this install.\n"
                     "Sessions already open pick it up within a few seconds, or when they next start." if who == "claude"
                     else "\nA Codex session that sits idle is not woken by Send verdicts; it is handed them at its next turn."))


def cmd_now(a):
    s = Studio(find_home(a.home))
    fields = {"headline": a.headline, "build": a.build, "gate": a.gate, "spec": a.spec, "goal": a.goal,
              "finish": a.finish, "built": a.built, "next": a.next, "known": a.known, "start": a.start,
              "counters": [board.counter(c) for c in a.counter]}
    if any(v not in (None, "", []) for v in fields.values()):
        s.set_now(**fields)
    print(json.dumps(s.now(), indent=2, ensure_ascii=False))


def cmd_hand(a):
    s = Studio(find_home(a.home))
    if a.action == "list":
        for x in s.hands():
            flag = "  (the user answered, not read yet)" if x.get("answered") and not x.get("seen") else ""
            btn = f"  [button: {x['button']}]" if x.get("button") else ""
            print(f"{x['status']:7} {x.get('kind', 'action'):9} {x['id']:28} {x['title']}{btn}{flag}")
        return
    if not a.id:
        raise StudioError(f"hand {a.action} needs an id")
    if a.action == "seen":
        s.see_hand(a.id)
        print(f"{a.id}: read")
        return
    if a.action == "answered":
        if not a.answer:
            raise StudioError("hand answered <id> --answer \"<their words, exact>\"")
        s.close_hand(a.id, a.answer)
        print(f"{a.id}: closed with their answer")
        return
    opened = cwd = session = ""
    if a.open:  # paths are kept whole, from the folder this was filed in, so the click finds them from anywhere
        opened = str(Path(a.open).expanduser().resolve())
        if not Path(opened).exists():
            print(f"note: {opened} is not there yet; the button says so until it is", file=sys.stderr)
    if a.button and a.run:
        cwd = str(Path(a.cwd or os.getcwd()).expanduser().resolve())
        if not Path(cwd).is_dir():
            raise StudioError(f"--cwd {cwd} is not a folder")
    elif a.cwd:
        raise StudioError("--cwd is for a button that runs a command: --button \"<label>\" --run \"<line>\" --cwd <folder>")
    if a.button:  # the Talk page shows a session's own buttons beside it
        session = os.environ.get("STUDIO_SESSION", "") or board._caller(s)
    x = s.set_hand(a.id, title=a.title, detail=text_arg(a.detail, a.detail_file), gates=a.gates, time=a.time,
                   run=a.run, status=a.status, group=a.group, kind=a.kind, default=a.default,
                   button=a.button, open=opened, cwd=cwd, session=session,
                   urgent=True if a.urgent else (False if a.no_urgent else None))
    print(f"{x['id']}: {x['status']}" + (f", with a button: {x['button']}" if x.get("button") else ""))


def cmd_note(a):
    s = Studio(find_home(a.home))
    me = a.session or os.environ.get("STUDIO_SESSION", "") or board._caller(s)
    rest = list(a.rest)
    if a.action == "list":
        rows = s.notes_view()
        for n in rows if a.all else [n for n in rows if n["status"] in notebox.OPEN]:
            on = {"you": "waits on the user", "claude": "waits on " + (n["to_name"] or ("any session" if n["to"] == "*" else "no session: nobody is on it"))}.get(n["waits"], "")
            print(f"{n['status']:8} {n['kind'] or '-':11} {n['id']}  {' '.join(n['text'].split())[:70]}" + (f"   ({on})" if on else ""))
        return
    if a.action == "waiting":
        rows = [n for n in s.notes() if notebox.waits(n) == "claude"]
        print(notebox.wording(rows, s.home, notebox.lanes(s.home)) if rows else "No note waits on a session.")
        return
    if a.action == "add":  # something the user said in chat that belongs in the box
        note = s.add_note(" ".join(rest), kind=a.kind)
        print(f"{note['id']}: in the notes box" + (f", as {note['kind']}" if note["kind"] else ""))
        return
    if a.action == "tidy":
        from studiolib import notefiles
        print(json.dumps(notefiles.tidy(s)))
        return
    if not rest:
        raise StudioError(f"note {a.action} needs an id")
    nid, text = rest[0], " ".join(rest[1:])
    if a.action == "fetch":  # the files on a note, brought to this machine, by their full paths
        from studiolib import notefiles
        note = s.note(nid)
        out = notefiles.tidy(s) if any(not notefiles.here(s.home, note["id"], f["name"]) for f in note.get("files") or []) else {}
        for f in note.get("files") or []:
            path = notefiles.here(s.home, note["id"], f["name"]) or notefiles.bring(s, note["id"], f["name"])
            print(path if path else f"{f['name']}: not found here, on the other copy or in the archive" + (f" ({out['error']})" if out.get("error") else ""))
        if not note.get("files"):
            print(f"{nid} has no files.")
        return
    if a.action == "show":
        print(json.dumps(s.note(nid), indent=2, ensure_ascii=False))
    elif a.action == "sort":
        if a.mine and not me:
            raise StudioError("could not tell which session this is: pass --session <id>, or name the work with --lane <id>")
        note = s.sort_note(nid, a.kind, reading=a.reading, lane=a.lane, session=me if a.mine else "", options=a.option)
        after = {"confirm": "the user confirms it on the page before anything is done; do not make the change yet",
                 "later": "kept for later; nothing more to do",
                 "go": "yours to do now; close it with: note done" if a.mine else
                       ("sent to the session on " + a.lane if a.lane else "no session is on that part, and the page says so")}[note["status"]]
        if note.get("reading_options"):  # on a bug or options the pick changes nothing about who it goes to
            after = (f"the user picks one of the {len(note['reading_options'])} choices on the page first; "
                     + ("their pick sends it back to be sorted as what they picked" if note["status"] == "confirm" else
                        "then it is yours to do, with their pick on it; close it with: note done" if a.mine else
                        f"then it goes to the session on {a.lane}, with their pick on it" if a.lane else
                        "after their pick it still goes to no session: none is on that part, and the page says so"))
        print(f"{nid}: {note['kind']}. {after[0].upper()}{after[1:]}.")
    elif a.action == "split":
        note = s.split_note(nid, text)
        print(f"{note['id']}: a note of its own, from {nid}. Sort both.")
    elif a.action == "reply":
        said = s.reply_note(nid, text, session=me, options=a.option)["thread"][-1]
        print(f"{nid}: answered" + (f", with {len(said['options'])} choices as cards" if said.get("options") else "")
              + ". They read it on the page, and their " + ("pick" if said.get("options") else "reply") + " comes back to you.")
    elif a.action == "done":
        note = s.close_note(nid, result=a.result, ref=a.ref, parked=a.parked)
        print(f"{nid}: {'left with the user' if a.parked else 'done'}" + (f", on the record as {note['decision']}" if note.get("decision") else ""))


def cmd_index(a):
    for path in Studio(find_home(a.home)).write_index():
        print(path)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # the user's notes may hold characters a Windows console code page lacks
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="studio.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", default="", help="the studio home folder")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("init", help="make a new studio home")
    c.add_argument("folder"); c.add_argument("--project", default="")
    c.add_argument("--repo", "--game", default="", help="the project folder this Studio serves")
    c.set_defaults(fn=cmd_init)

    c = sub.add_parser("create", help="make a Studio for another project: a home, a launcher, the skill in its repo")
    c.add_argument("repo", help="the project's repo")
    c.add_argument("--project", default="", help="the project's name as the page shows it (default: the repo folder's name)")
    c.add_argument("--to", default="", help="the new studio home (default: <repo>-studio beside the repo)")
    c.add_argument("--port", type=int, default=0)
    c.add_argument("--for", dest="agents", action="append", choices=tuple(setup.AGENTS),
                   help="whose sessions work in the project: each gets the skill where it looks (default: claude; repeat for both)")
    c.set_defaults(fn=cmd_create)

    c = sub.add_parser("studios", help="every Studio on this machine"); c.set_defaults(fn=cmd_studios)

    c = sub.add_parser("serve", help="start the review page")
    c.add_argument("--port", type=int, default=0); c.add_argument("--host", default="", help="default 127.0.0.1, or [serve] host")
    c.add_argument("--allow", action="append", default=[], metavar="NAME",
                   help="another name the page is reached by, such as apps.example.com (again for more; also [serve] hosts)")
    c.add_argument("--open", action="store_true", help="open the browser")
    c.set_defaults(fn=cmd_serve)

    c = sub.add_parser("serve-shares", help="the public share server: only the files each live share link names, read only")
    c.add_argument("roots", nargs="+", help="Studio homes, or folders whose children are homes")
    c.add_argument("--port", type=int, default=8780); c.add_argument("--host", default="127.0.0.1")
    c.add_argument("--log", action="store_true", help="log each request (tokens are hidden)")
    c.set_defaults(fn=cmd_serve_shares)

    c = sub.add_parser("share", help="links that let someone outside see a few library files, or a batch's candidates, until a set time")
    c.add_argument("action", choices=["make", "list", "stop", "time"])
    c.add_argument("items", nargs="*", help="make: library files or version folders, a batch, or <batch>/<candidate>; stop: share ids; time: a share id and its new time from now")
    c.add_argument("--title", default="", help="what the page they open is called")
    c.add_argument("--for", dest="time", default="7d", help="how long the link works: 12h, 7d, 2w (90 days at most)")
    c.add_argument("--all", action="store_true", help="list: expired and stopped links too")
    c.set_defaults(fn=cmd_share)

    c = sub.add_parser("serve-all", help="several Studios behind one address (a server's copy for a phone): a menu, and each at /<name>/")
    c.add_argument("homes", nargs="+", help="the Studio homes; the first one's [serve] settings are used")
    c.add_argument("--port", type=int, default=0); c.add_argument("--host", default="", help="default 127.0.0.1, or [serve] host")
    c.add_argument("--allow", action="append", default=[], metavar="NAME", help="another name the menu is reached by")
    c.set_defaults(fn=cmd_serve_all)

    c = sub.add_parser("sync", help="keep this copy in step with another through the git remote (a server's, for the phone)")
    c.add_argument("--setup", action="store_true", help="once per clone: teach git to merge the Studio's records")
    c.add_argument("--commit", choices=("always", "quiet", "never"), default="",
                   help="commit and push what changed here: always, only while no session is live, or never (default: [sync] commit)")
    c.set_defaults(fn=cmd_sync)

    c = sub.add_parser("new", help="start a batch; prints its id")
    c.add_argument("slug")
    c.add_argument("--kind", default="", choices=("",) + KINDS)
    c.add_argument("--mode", default="", choices=("",) + MODES,
                   help="pick: choose a winner. rate: judge each on its own. question: choose an answer")
    c.add_argument("--title", default=""); c.add_argument("--slot", default="")
    c.add_argument("--ask", default="", help="one sentence: what the user is choosing")
    c.add_argument("--look", action="append", default=[], help="where the user should look; repeat")
    c.add_argument("--brief", default=""); c.add_argument("--brief-file", default="")
    c.add_argument("--parent", default="", help="the batch this is the next round of")
    c.add_argument("--max-winners", type=int, default=None)
    c.add_argument("--target", action="append", default=[], help="hard target, e.g. height_m=1.8; repeat")
    c.add_argument("--dest", default="", help="where the winner goes in the project folder")
    c.add_argument("--step", action="append", default=[], help="a step to do after the copy; repeat")
    c.add_argument("--launch", default="", help="for in-app batches: the line that starts the project")
    c.add_argument("--date", default=""); c.add_argument("--by", default="")
    c.add_argument("--round", type=int, default=0, help="only to record a round judged before the Studio existed")
    c.set_defaults(fn=cmd_new)

    c = sub.add_parser("add", help="add a candidate to a batch")
    c.add_argument("batch"); c.add_argument("files", nargs="*")
    c.add_argument("--id", default=""); c.add_argument("--title", default=""); c.add_argument("--summary", default="")
    c.add_argument("--label", default="", help="the words the user sees over it in the running project")
    c.add_argument("--body", default=""); c.add_argument("--body-file", default="")
    c.add_argument("--recommended", action="store_true")
    c.add_argument("--tool", default=""); c.add_argument("--model", default="")
    c.add_argument("--prompt", default=""); c.add_argument("--prompt-file", default="")
    c.add_argument("--seed", default=None); c.add_argument("--source", default="", help="the script that made it")
    c.add_argument("--param", action="append", default=[]); c.add_argument("--ref", action="append", default=[])
    c.add_argument("--slot", default=""); c.add_argument("--dest", default="")
    c.add_argument("--motion", default="", help="<motion set>:<clip>: the baked motion to loop beside it")
    c.add_argument("--bpm", type=float, default=None, help="music: its tempo in beats a minute, when you know it; the page then counts bars")
    c.add_argument("--beats", type=int, default=None, help="beats to the bar (4 unless you say)")
    c.add_argument("--first-beat", type=float, default=None, help="the second the first bar starts at (0 unless you say)")
    c.set_defaults(fn=cmd_add)

    c = sub.add_parser("carry", help="bring a candidate the user kept into a later round")
    c.add_argument("batch"); c.add_argument("from_batch"); c.add_argument("candidate"); c.add_argument("--id", default="")
    c.set_defaults(fn=cmd_carry)

    c = sub.add_parser("context", help="attach a reference picture or note to a batch")
    c.add_argument("batch"); c.add_argument("file"); c.add_argument("--label", default="")
    c.set_defaults(fn=cmd_context)

    c = sub.add_parser("check", help="run the checks without filing")
    c.add_argument("batch"); c.set_defaults(fn=cmd_check)

    c = sub.add_parser("file", help="run the checks and put the batch in the user's inbox")
    c.add_argument("batch"); c.add_argument("--force", action="store_true", help="file despite errors")
    c.set_defaults(fn=cmd_file)

    c = sub.add_parser("withdraw", help="take filed, unjudged batches out of the user's inbox, to be made again")
    c.add_argument("batch", nargs="+"); c.add_argument("--why", required=True)
    c.add_argument("--started", action="store_true", help="also one the user has started judging")
    c.set_defaults(fn=cmd_withdraw)

    c = sub.add_parser("status", help="what waits on whom"); c.set_defaults(fn=cmd_status)

    c = sub.add_parser("todo", help="the user's submitted verdicts, with the steps for each")
    c.add_argument("--json", action="store_true"); c.set_defaults(fn=cmd_todo)

    c = sub.add_parser("brief", help="write and print the next round's brief from the user's verdict")
    c.add_argument("batch"); c.set_defaults(fn=cmd_brief)

    c = sub.add_parser("import", help="copy the winner to the library and the project")
    c.add_argument("batch"); c.add_argument("--repo", "--game", default=""); c.add_argument("--dry-run", action="store_true")
    c.add_argument("--again", action="store_true", help="copy again after an earlier import")
    c.set_defaults(fn=cmd_import)

    c = sub.add_parser("done", help="close a verdict once it has been acted on")
    c.add_argument("batch"); c.add_argument("--ruling", default="", help="what this settles, one sentence")
    c.add_argument("--commit", default=""); c.add_argument("--next", default="", help="the next round's batch id")
    c.add_argument("--note", default=""); c.add_argument("--in-use", "--in-game", action="store_true")
    c.add_argument("--by", default="claude-code")
    c.set_defaults(fn=cmd_done)

    c = sub.add_parser("decide", help="record a ruling the user made somewhere else (chat, a test run)")
    c.add_argument("--title", required=True); c.add_argument("--words", default=""); c.add_argument("--words-file", default="")
    c.add_argument("--ruling", default=""); c.add_argument("--type", default="chat"); c.add_argument("--ref", default="")
    c.add_argument("--tag", action="append", default=[]); c.add_argument("--supersedes", action="append", default=[])
    c.add_argument("--legacy", default=""); c.add_argument("--date", default="")
    c.set_defaults(fn=cmd_decide)

    c = sub.add_parser("slot", help="the things the project needs, and where each stands")
    c.add_argument("action", choices=("set", "list", "seen"), help="seen <id>: you acted on the user's Library edit of it")
    c.add_argument("id", nargs="?", default="")
    c.add_argument("--title", default=""); c.add_argument("--kind", default=""); c.add_argument("--group", default="")
    c.add_argument("--status", default="", choices=("",) + SLOT_STATUS)
    c.add_argument("--project-path", "--game-path", default=""); c.add_argument("--notes", default=""); c.add_argument("--needed-by", default="")
    c.add_argument("--motion", default="", help="<motion set>:<clip>: the baked motion the Library loops for it")
    c.set_defaults(fn=cmd_slot)

    c = sub.add_parser("adopt", help="bring in a master the user approved before the Studio existed (no batch)")
    c.add_argument("slot"); c.add_argument("files", nargs="+")
    c.add_argument("--title", default=""); c.add_argument("--note", default="", help="the user's words on it, exact")
    c.add_argument("--note-file", default=""); c.add_argument("--source", default="", help="where it came from")
    c.add_argument("--date", default="", help="when the user approved it"); c.add_argument("--score", type=int, default=None)
    c.add_argument("--status", default="", choices=("",) + SLOT_STATUS)
    c.set_defaults(fn=cmd_adopt)

    c = sub.add_parser("put", help="a working copy of what the project holds now, for the user to look at, hear or edit in the Library (no verdict)")
    c.add_argument("slot"); c.add_argument("files", nargs="+")
    c.add_argument("--title", default=""); c.add_argument("--source", default="", help="where it came from (a commit, a command)")
    c.add_argument("--status", default="", choices=("",) + SLOT_STATUS)
    c.set_defaults(fn=cmd_put)

    c = sub.add_parser("motion", help="baked motions: a character's .glb with a clip per motion, looped on the page")
    c.add_argument("action", choices=("bake", "set", "list", "link"))
    c.add_argument("args", nargs="*", help="bake <id> <samples.json> | set <id> <file.glb> | link <batch> <candidate>=<id>:<clip> ...")
    c.add_argument("--model", default="", help="bake: the model the samples are of (default: \"model\" in the samples, in the project folder)")
    c.set_defaults(fn=cmd_motion)

    c = sub.add_parser("save", help="commit everything in the studio home and push it; end every session that touched the Studio with this")
    c.add_argument("-m", "--message", default="", help="what changed, one line (else the tool writes one)")
    c.set_defaults(fn=cmd_save)

    c = sub.add_parser("install-skill", help="put the studio-create skill in your own skills (Claude Code's, or Codex's with --for codex), so any project can ask for a Studio")
    c.add_argument("--for", dest="agents", action="append", choices=tuple(setup.AGENTS), help="whose skills folder (default: claude; repeat for both)")
    c.set_defaults(fn=cmd_install_skill)

    c = sub.add_parser("skill", help="print the studio skill this project's repo should carry")
    c.add_argument("--out", help="write it to this file (as UTF-8) instead of printing it, e.g. <repo>\\.claude\\skills\\studio\\SKILL.md")
    c.set_defaults(fn=cmd_skill)

    c = sub.add_parser("app", help="NocStudio, the app: one window with a menu of every project's Studio")
    c.add_argument("--install", action="store_true", help="put NocStudio in the Start menu and stop")
    c.set_defaults(fn=cmd_app)

    c = sub.add_parser("samples", help="make the made-up batches the user tries the page on (Inbox: Samples)")
    c.add_argument("--fresh", action="store_true", help="make them all again, throwing away the user's marks on them")
    c.add_argument("--model", default="", help="a rigged .glb to move with made-up motion (else [samples] model in studio.toml, else the kit's own)")
    c.set_defaults(fn=cmd_samples)

    c = sub.add_parser("triage", help="say what happened to a test-run note")
    c.add_argument("key", help="<session folder>/f8-<n>")
    c.add_argument("--status", required=True, choices=TRIAGE_STATUS)
    c.add_argument("--build", default=None, help="the build that answers it")
    c.add_argument("--ref", default=None, help="a commit, a spec item or a decision id")
    c.add_argument("--note", default=None, help="what was done, one or two sentences")
    c.set_defaults(fn=cmd_triage)

    c = sub.add_parser("migrate", help="rewrite this Studio's files under today's names (in_use, project_path, in_app, test_runs)")
    c.add_argument("--dry-run", action="store_true", help="list what would change, change nothing")
    c.set_defaults(fn=cmd_migrate)

    c = sub.add_parser("milestone", help="the road to release: where each milestone stands")
    c.add_argument("action", choices=("set", "list")); c.add_argument("id", nargs="?", default="")
    c.add_argument("--name", default=""); c.add_argument("--status", default="", choices=("",) + MILESTONE_STATUS)
    c.add_argument("--goal", default="", help="what the milestone is, in a sentence or two")
    c.add_argument("--question", default="", help="the question the user's verdict answers")
    c.add_argument("--note", default="", help="where it stands today, one line")
    c.add_argument("--estimate", default="")
    c.add_argument("--eta", default="", help="when it should be done: a date or a day, revised when it slips")
    c.add_argument("--weight", default="", help="how much of the whole it is: 1 for an ordinary milestone, 2 for twice the work")
    c.set_defaults(fn=cmd_milestone)

    c = sub.add_parser("step", help="the steps of a milestone; the Overview counts how far along the project is from them")
    c.add_argument("action", choices=("set", "list")); c.add_argument("milestone", nargs="?", default="")
    c.add_argument("id", nargs="?", default="")
    c.add_argument("--name", default="", help="the step as the user would say it")
    c.add_argument("--status", default="", choices=("",) + board.STEP_STATUS,
                   help="planned, building, built (made, not yet proven), tested, done (accepted and in the project), parked, dropped")
    c.add_argument("--note", default=""); c.add_argument("--date", default="", help="only to record a step that landed on an earlier day")
    c.set_defaults(fn=cmd_step)

    c = sub.add_parser("lane", help="work in progress right now: what the Overview shows under Running now")
    c.add_argument("action", choices=("set", "done", "list")); c.add_argument("id", nargs="?", default="")
    c.add_argument("--name", default="", help="the work, in a few words")
    c.add_argument("--milestone", default=""); c.add_argument("--step", default="", help="the step it is on; a planned step becomes building")
    c.add_argument("--state", default="", choices=("",) + board.LANE_STATE)
    c.add_argument("--eta", default="", help="when it should land: a clock time or a date, revised when it slips")
    c.add_argument("--note", default="", help="where it stands, one line")
    c.add_argument("--step-status", default="", choices=("",) + board.STEP_STATUS, help="done: where the work leaves its step")
    c.set_defaults(fn=cmd_lane)

    c = sub.add_parser("log", help="one line in the project's log: a merge, a publish, a setback; with no kind, prints the last lines")
    c.add_argument("kind", nargs="?", default="", choices=("",) + board.EVENT_KINDS); c.add_argument("text", nargs="*")
    c.add_argument("--milestone", default=""); c.add_argument("--step", default="")
    c.set_defaults(fn=cmd_log)

    c = sub.add_parser("plan", help="the whole plan as one JSON document: prints it, or with a file, writes one in")
    c.add_argument("file", nargs="?", default="", help="a plan to add or change: goal, milestones with steps, counters, asks, slots")
    c.set_defaults(fn=cmd_plan)

    c = sub.add_parser("hooks", help="have Claude Code (or Codex, with --for codex) report what each session is doing, so the Overview shows it live")
    c.add_argument("action", choices=("install", "remove", "status"))
    c.add_argument("--for", dest="agents", action="append", choices=tuple(setup.AGENTS),
                   help="whose hooks (default: claude; status shows both)")
    c.set_defaults(fn=cmd_hooks)

    c = sub.add_parser("now", help="the current build for the overview; with no flag, prints it")
    c.add_argument("--headline", default="", help="one sentence: where the project stands today")
    c.add_argument("--build", default="", help="the build the user can play, e.g. 0.0.1+3b4e833f7643")
    c.add_argument("--spec", default="", help="the plan of record")
    c.add_argument("--gate", default="", help="the last gate run, e.g. '2869 of 2869, laptop, 2026-10-08'")
    c.add_argument("--built", action="append", default=[], help="something the user can see in the build; repeat (replaces the list)")
    c.add_argument("--next", action="append", default=[], help="what comes next; repeat (replaces the list)")
    c.add_argument("--known", action="append", default=[], help="known and left as it is; repeat (replaces the list)")
    c.add_argument("--start", action="append", default=[], help="a line that starts the build; repeat (replaces the list)")
    c.add_argument("--goal", default="", help="what the project is and what done looks like, in a sentence or two")
    c.add_argument("--finish", default="", help="your honest estimate of when the whole project is done")
    c.add_argument("--counter", action="append", default=[], help="something the user counts the project by, as Name=have/of; repeat (replaces the list)")
    c.set_defaults(fn=cmd_now)

    c = sub.add_parser("hand", aliases=["ask"], help="what waits on the user: something only they can do, or a question only they can answer")
    c.add_argument("action", choices=("set", "list", "seen", "answered")); c.add_argument("id", nargs="?", default="")
    c.add_argument("--kind", default="", choices=("",) + HAND_KINDS, help="action (default), decision, play, info")
    c.add_argument("--default", default="", help="what you will do if they do not answer")
    c.add_argument("--urgent", action="store_true", help="work is stopped on it"); c.add_argument("--no-urgent", action="store_true")
    c.add_argument("--answer", default="", help="answered: their words, exact, when they answered in chat")
    c.add_argument("--title", default=""); c.add_argument("--detail", default=""); c.add_argument("--detail-file", default="")
    c.add_argument("--gates", default="", help="what waits on it")
    c.add_argument("--time", default="", help="how long it takes the user")
    c.add_argument("--run", default="", help="a line for the user to copy; with --button, the line the button runs on the PC (PowerShell)")
    c.add_argument("--button", default="", help="the words on a button that runs --run, or opens --open, when the user presses it")
    c.add_argument("--open", default="", help="with --button: a file or folder the button opens in its default app")
    c.add_argument("--cwd", default="", help="with --button and --run: the folder it runs in (default: the one you are in)")
    c.add_argument("--group", default="", help="Testing, Machines, Release, ...")
    c.add_argument("--status", default="", choices=("",) + HAND_STATUS)
    c.set_defaults(fn=cmd_hand)

    c = sub.add_parser("note", help="the user's notes box: sort what they typed, answer a discussion, close what was done")
    c.add_argument("action", choices=("waiting", "list", "show", "sort", "reply", "split", "done", "add", "fetch", "tidy"))
    c.add_argument("rest", nargs="*", help="the note's id, then the words for reply, split and add")
    c.add_argument("--kind", default="", choices=("",) + NOTE_KINDS)
    c.add_argument("--reading", default="", help="sort: what you take the note to mean, plainly; the user confirms a directive or a rule against it")
    c.add_argument("--mine", action="store_true", help="sort: it is in the part of the project this session works on, and this session will do it")
    c.add_argument("--lane", default="", help="sort: the piece of work on the board it belongs to")
    c.add_argument("--option", action="append", default=[], metavar="\"<name> :: <what it means>\"",
                   help="sort, reply: one choice for the user to pick from, shown as a card on the page; give it once per choice (two to six)")
    c.add_argument("--result", default="", help="done: what was done, in a sentence the user can read")
    c.add_argument("--ref", default="", help="done: a commit, or the batch filed for options")
    c.add_argument("--parked", action="store_true", help="done: it cannot or should not be done; --result says why")
    c.add_argument("--session", default="", help="this session's id, when the tool cannot tell")
    c.add_argument("--all", action="store_true", help="list: closed notes too")
    c.set_defaults(fn=cmd_note)

    c = sub.add_parser("index", help="rewrite INDEX.md and decisions/DECISIONS.md"); c.set_defaults(fn=cmd_index)

    c = sub.add_parser("notify", help="push notifications to the phone and the PC when a card lands in Needs you: show, set, test")
    c.add_argument("action", nargs="?", default="status", choices=("status", "set", "test", "check"),
                   help="status (default); set the addresses; test: send one now; check: one look now (the first look only learns what waits)")
    c.add_argument("homes", nargs="*", help="check: the Studio homes to look at (default: this one)")
    c.add_argument("--ntfy", default=None, help="set: an ntfy topic address, such as https://ntfy.sh/<a long secret topic>; \"\" for none")
    c.add_argument("--webhook", default=None, help="set: an address that takes a JSON POST (Discord, Slack, your own); \"\" for none")
    c.set_defaults(fn=cmd_notify)

    c = sub.add_parser("voice", help="spoken notes: how they are turned into words here; with a file, its words")
    c.add_argument("file", nargs="?", default="", help="a recording to transcribe now")
    c.set_defaults(fn=cmd_voice)

    args = p.parse_args(today_names(sys.argv[1:] if argv is None else argv))
    try:
        return int(args.fn(args) or 0)
    except StudioError as err:
        print(f"studio: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
