<div align="center">

# NocStudio

**A local review desk for work you build with AI coding agents: Claude Code or Codex.**

See how far along the project is and what every session is doing right now, judge what the
agent made, and keep every ruling you give it, in one window on your own machine.

![The Overview of an example project](docs/screenshots/overview.png)

</div>

---

When an agent like Claude Code builds a project with you, the code is the easy part to review.
Everything else piles up in chat: six candidate pictures in a folder, "which of these two sounds
do you prefer?", a decision you made three weeks ago that the next session has never heard of,
and a growing list of things only you can do.

NocStudio gives all of that one place. The agent keeps a **board** you look at instead of asking
for a status update. It **files** what you must judge, and you **judge** it in a page built for
looking, listening and comparing. When you submit a verdict, it reaches the agent the next time it
finishes a turn or you send it a message (or when you say **"process my studio verdicts"**), and the
agent acts on exactly what you marked, in your words.

It is a small Python program and a folder of plain files. No account, no cloud, no packages to
install, and nothing leaves your machine.

## What you get

### An overview you look at instead of asking

The first page is a live board:

- **One number for the whole project.** Each milestone is broken into steps, and the percentage
  is counted from where each step stands (planned, being built, built, tested, done). Nobody
  types it.
- **Running now.** Claude Code's hooks report what every session in the project is doing as it
  happens: working or waiting for you, the last thing it did, which subagents and background
  workflows are running, how many of its tasks are done. The agent adds what each piece of work
  is and when it should land.
- **Day by day.** A chart of progress per day, with bars for steps landed and a red mark on days
  with a setback, and the date the project is done if the last week's pace holds.
- **Milestones and a log.** Each milestone with its bar, its ETA and its steps; merges, publishes
  and setbacks in a log, newest first.
- **Needs you.** A rail of everything that waits on you: batches to judge, builds to try, chores
  only you can do, and questions only you can answer. Each ask says what it blocks and **what
  the agent will do if you say nothing**, so work does not stop while you are away. When you have
  to run something on your PC (a build, a script, the app) or open a file, the ask carries a
  **button**: press it and the page shows it running, then its exit code and its last lines.
  Only a line the agent filed runs, and the server's copy for a phone runs nothing.

### A notes box that reaches your sessions

Type whatever comes to mind on the Notes page, or behind the Note button on any page (press N),
and carry on. Nothing polls for it. Claude Code's hooks hand your notes to a session when it
finishes a turn, and between steps once a note has waited ten minutes, so an empty box costs no
tokens at all. The box has three controls: **Send**, **Attach** and a **Category** menu. Leave the
menu on Unsorted and the session that gets the note says what kind it is; pick a category and it
stands. The same menu sits under every note, so you can overrule a session or change your mind:

| Category | What you typed | What happens |
|---|---|---|
| Change | "jump height to 1.4, same as the ledge" | The session says exactly what it will change. Nothing is done until you confirm. Then it is worked in and recorded as a decision in your words. |
| Discussion | "could saves be plain text? how much work?" | A thread on the page. Your replies reach the session the same way the note did. |
| Bug | "the pause menu opens twice" | Fixed and reported, no confirmation. |
| Options | "the menu feels sluggish" | Two or three variants, filed as a batch for you to judge. |
| Rule | "never autosave during a cutscene" | Confirmed by you, then recorded and written into the project's instructions. |
| Later | "a photo mode someday?" | Kept at no cost, and read when the next milestone is planned. |

A note about work another session is doing goes to that session. If no session is on that part
of the project, the page says so and you send it yourself. What waits on you (a reading to
confirm, an answer to read, choices to pick from) shows in Needs you.

Under a note there is **Reply**, **Close**, **Attach** and the Category menu. Setting a note back
to Unsorted hands it to a session to sort again, and giving a Later note another category brings
it back. The row of filters shows three statuses (Open, Needs you, Closed), then the seven
categories by the same names as the menu.

When a session's answer holds choices, each one is a card of its own with a short name and a line
or two on what it means, so you never dig them out of a paragraph. Click a card and your pick goes
back to the session as your reply. A reading that could mean two things comes the same way: pick
the one you meant. The session gives them apart from its text
(`S note reply <id> "<text>" --option "<name> :: <what it means>"`, once per choice).

A note can carry files: paste a screenshot into the box, drop files on it, or press **Attach**.
Any kind and any size. Pictures show on the note and the rest are links, and the session handed
the note gets each file's full path. Files stay out of the Studio's git, so a big one never lands
in its history. When a note closes, its files can move to an archive on another machine and come
back if the note opens again. Set that in `studio.local.toml`:

```toml
[files]
archive = "you@server:/srv/studio-homes/_archive/MyProject-studio"   # or a folder on this machine
peer = "you@server:/srv/studio-homes/MyProject-studio"              # the phone copy, if there is one
```

Remote places are reached with `ssh` and `tar`, so ssh must work without a password prompt.

![The Notes page: a discussion, a change waiting to be confirmed, and a note not yet read](docs/screenshots/notes.png)

### Talk to the project's sessions

The **Talk** page runs Claude Code in the project's folder and lets you talk to it there. Start a new
session, carry on with the last one (like `claude -c`), or pick any earlier session: what was said
before shows first, and your next message carries on from there. A session open in a terminal is
carried on as a copy, so the two don't trip over each other. Paste a screenshot or attach files and
the session gets their paths.

Auto mode decides what a session may do. Anything it asks about comes to the page with **Allow** and
**Deny** (and a reason, if you want the session to know why). Something auto mode blocks shows there
too, with **Allow it**, which tells the session in your words that you allow it.

While a session works you can still type: as in the terminal, it reads your message at its next step
without stopping. **Stop** (or Esc) halts the turn and the session stays; **Stop and send** halts it
and sends your message as the next turn. A conversation left alone for 30 minutes is stopped and can
be carried on later. **Usage**, at the top of every page, shows your plan's limits from Claude Code's
own `/usage`, which calls no model, so reading it costs nothing. Each one is
`claude -p` with stream-json, so Claude Code's hooks see it like any session: the Overview shows it and
it is handed your notes. It runs on the PC copy only for now. **Open in Claude app** carries a session
on in the Claude desktop app instead (`claude --desktop --resume`): the same session, with all of it.

**Shape an idea** turns the talk into an idea loop, like plan mode for the idea itself. Give it a loose
idea; each turn Claude asks the 3 to 5 questions that matter most, each with what it recommends, and
names the holes it sees. It keeps `docs/idea.md` (the idea, what is settled with your words, what is
open, what is at risk) and the page shows that file beside the talk. **Done** has it write
`docs/spec.md` and record what was settled as rulings. Started from the menu (**Start from an idea**),
an idea gets its own project folder and Studio first, and done also makes it a git repo with a README,
a TODO and a CLAUDE.md. The menu offers that once the app's `hub.toml` says where new projects go:

```toml
[ideas]
folder = "C:/Users/you/Projects"
when_done = "Add it to my project list."   # a last step of your own, if you want one

[vault]                                    # your own notes under the menu, with a box that adds to one
folder = "C:/Users/you/Notes"
show = ["Now.md", "Ideas.md"]
dump = "Inbox.md"
```

`hub.toml` sits in the app's data folder (`%LOCALAPPDATA%\NocStudio`).

### Organised from the start

Say **"start a new project"** or **"plan this project in its Studio"** to Claude Code. It reads
what the project already has, drafts the goal, the milestones and the steps of the first one,
asks you only what you alone can answer, and writes the plan in. A Studio that has not been
planned yet says so on its Overview, with a checklist of what is missing.

A project already under way needs one line. Paste
`Read <where you cloned NocStudio>\docs\MOVE-IN.md and move this project into NocStudio.` to
Claude Code or Codex in the project, and it works through the whole checklist:
[docs/MOVE-IN.md](docs/MOVE-IN.md) has a half for you and a half for the agent. The Overview
shows the same line with the path filled in, and Hide puts the checklist away if you would
rather not see it.

![A new project's Overview, with the checklist of what is still missing](docs/screenshots/new.png)

### An inbox built for judging

Each batch is one decision with up to six candidates. Mark a **Winner**, **Keep** a direction,
send one back to **Redo** with a note, or **Reject** it; score them 1 to 10; then choose what
happens next (ship it, ship it and try for better, another round, park it).

![A batch of pictures with a winner, a keep, a redo and a reject](docs/screenshots/pictures.png)

The page knows how to show each kind of work:

| Kind | What the page does |
|---|---|
| Pictures | Zoom and pan, compare up to four side by side with linked zoom, a reference shown above |
| Textures | Tile them at any size to see the repeat |
| 3D models | Each piece framed to fill the view whatever its size; turn, zoom, wireframe, a 1.8 m reference figure, play the clips the model carries |
| Motions | Each candidate loops in place in the 3D viewer, at full, half or quarter speed |
| Sounds | Waveform, length and peak level, play them in turn, loop one; opened large, the wave on a ruler of seconds (and bars, when it was filed with a tempo), zoom in time, half speed, and marks on moments and stretches of it |
| Video | Looping clips side by side; opened large, a bar to scrub along, steps of one frame, the time as seconds and frame number, half and quarter speed, and marks on moments and stretches of it, with paint on a frame |
| In-app options | Labels to look for in the running app, with the line that starts it |
| Questions | Options written out with what each costs, risks and feels like |
| Writing | Short texts shown as written |

![Three models in the 3D viewer with a reference figure](docs/screenshots/models.png)

**Mark what you mean.** Looking closer at a picture, a texture, a model or a motion, press Mark and
paint over the part you are talking about, in up to five colours, with a note for each colour. On a
model the paint lies over the texture as a see-through layer, as fine as the screen, on the side that
faced you, and it stays on the body when the model is posed or moves (a browser without WebGL2 paints
whole faces instead). On a motion the frame holds while you paint, and each colour keeps the clip and
the second. Rub out takes paint off; Undo takes back the last stroke. The agent gets your words, a
plain account of where each colour sits (on a model: which parts, where in metres and how large), and
one picture of it all (a model from six sides with the paint on it, or posed at each moment you
marked). On an asset in the Library, Mark sends the same thing as a note.

**Mark a part of a sound.** A sound has no place to paint, so its marks sit on its time. Press
Mark on a sound (or Enter) and it opens large. Drag across the wave to mark a stretch, press `M`
to mark the moment the playhead is at, while it plays or held. Each mark has its own note, a
colour, and a kind: **Change**, **Cut** or **Keep**. Keep matters: it tells the agent which part
must come through a redo untouched. Drag a mark's edges or its middle to move it, play one stretch
round and round with its own button, and step through the marks with `[` and `]`. The agent gets
each note with its times, the bar and beat when the sound was filed with a tempo
(`add ... --bpm 120`), what the page measured in that stretch (peak and RMS level, whether it
clips, where its energy sits, each against the whole sound), and one picture: the whole wave with
every mark coloured and numbered on it, and a legend. Nothing is guessed: the page works out no
tempo, no pitch and no loudness score. A sound in the Library has Mark too: it sends a note with a
line for each mark and the picture as its file.

**Mark a part of a clip.** A clip takes the same marks: moments and stretches, each with its own
note, a colour, and Change, Cut or Keep. Press Mark on a clip (or Enter) and it opens large with
the browser's own controls off. Space plays and holds, `,` and `.` step one frame back and on
(with Shift, ten), and the time shows as seconds and as a frame number. Press `M` to mark the
frame the clip is on, `I` and `O` to set the start and the end of a stretch, or drag along the
lane under the bar. **Paint** (`B`) turns the pointer into the brush from the picture marks:
paint on the frame to show where, in the colour of its mark. Painting holds the clip; the paint
goes on the chosen mark when the clip is on that mark's first frame, and starts a new moment
otherwise. A mark with paint keeps its start on the frame that was painted: its end still
moves, and rubbing the paint out lets the start move again. The agent cannot watch a clip, so it gets pictures: one sheet (the whole clip in
eight frames, then the frames of each mark with its paint, then a legend with your notes) and,
for each of the first twelve marks, its first frame at the clip's own size with the paint on
it. With them go each note, its times and frame numbers, and where on the frame the paint sits.
The frames a second are read from an MP4 when the batch is filed; for any other clip the page
measures them while it plays. A clip in the Library has Mark too.

Before a batch reaches you, **checks** run on every file (too loud, too long, too many
triangles, wrong size, no record of how it was made). A batch that breaks a rule is held back
and the agent is told why, so you never spend a minute on something a script could refuse.

### A library of everything the project holds or needs

Every asset has a status: needed, placeholder, in review, approved, in use, parked. Open one to
see or hear the approved master, what the project uses today, and the history of how it got
there, with where each file came from (tool, prompt, seed, script).

![The Library, with a status bar across every asset](docs/screenshots/library.png)

### A record of every ruling

Each verdict becomes a numbered decision with your notes quoted exactly. Rulings you make in
chat or in a test run go on the same log. A new decision can supersede an old one; nothing is
erased. The next session can read what you already settled instead of asking again.

![The decisions log](docs/screenshots/decisions.png)

### One window for every project

`NocStudio` in the Start menu opens a menu of every project that has a Studio, the one worked on
last at the top. A project whose Talk page waits on you (a question to answer, or a reply you have
not read) is lit up, and opens straight on its Talk page. Pick one and it starts and opens there;
moving between projects leaves each one's sessions running. Close the window and it stops, but not
while a session is in the middle of a turn: then it stays with no window until every session has
finished (one waiting on Allow or Deny waits for you), and opening NocStudio again shows the same
sessions where they were.

![The menu of projects](docs/screenshots/menu.png)

### On your phone too

Copies of your Studios can run on a server you own, behind your own login, so you can leave a
note, answer a question or judge a batch from your phone. One address shows a menu of your projects,
with what waits in each, and every Studio below it. Inside a launcher that frames its apps on the
same site, the page takes the launcher's light or dark and leaves the phone's notch to it. The two copies stay in step through the
Studio's git remote. The server's copy commits what you do on the phone and pushes it once a
minute. The PC's copy takes those commits and sends its own. While a session is working there,
what you change on the PC's page goes the moment you change it, and the session's own changes
wait for its save. Notes and decisions made on the phone get their own numbers (`N-0012p`), so the two
copies never hand out the same one. The Studio's records merge field by field, so the copies
rarely clash. The page shows **Synced** when the copies match, and **Not synced** with the reason
when they don't. `tool/deploy/` holds the container and the cron script.

Add the page to the phone's home screen and it is an app of its own: one app for every project,
which opens where you left it (the project, the page, the closer look). With Push turned on, a new
batch in any project rings the phone, and a tap opens that batch.

In the closer look a note can be spoken: Record, say it, Stop. On a clip or a sound it lands on a
mark at the playhead; on a picture or a model, on the colour in hand. The recording is kept beside
the batch at once, and its words are written into the note for you to edit. The words come from a
transcription service (`[voice] url = "http://host:port"`, anything that takes
`POST /api/transcribe` with a file and answers JSON with `text`) or from faster-whisper on the
machine itself when it is installed. Both are set in `studio.local.toml` beside the tool, and
`studio.py voice` says which is in use.

### Samples to try it on

Every Studio comes with made-up batches, one for each kind of work, so you can try the whole
flow before your project has filed anything. Nothing in a sample is counted or acted on.

![The Samples list](docs/screenshots/samples.png)

### Dark and light, at your size

<p>
<img src="docs/screenshots/motions.png" width="49%" alt="Motions looping in place, dark theme">
<img src="docs/screenshots/light.png" width="49%" alt="A batch in the light theme">
</p>

## Quick start

You need Windows 10 or 11, [Python 3.11](https://www.python.org/downloads/) (with the
`py` launcher; the commands run `py -3.11`, so 3.11 itself must be installed), git, and Edge or Chrome. Nothing else is installed.

```
git clone https://github.com/Noctuem/NocStudio.git
cd NocStudio
py -3.11 tool\selftest.py
py -3.11 tool\studio.py install-skill
py -3.11 tool\studio.py hooks install
py -3.11 tool\studio.py app --install
```

Then, in your project, say to Claude Code: **set up a studio for this project**. Open
**NocStudio** from the Start menu, pick the project, and try **Inbox → Samples** while it works.

The full walk-through, including how to teach your agent to use it, is in
[docs/QUICKSTART.md](docs/QUICKSTART.md).

## How it works with your agent

`create` puts a **skill** in your project (`.claude/skills/studio/SKILL.md`) that teaches Claude
Code the rules:

1. Anything you must judge is filed as a batch. The agent never asks you to open a folder or
   pick in chat.
2. One batch, one decision, six candidates at most.
3. You only see what passes the checks.
4. Nothing happens on a verdict until you submit it. Claude Code's hooks hand it to a session when
   it finishes a turn or you send it a message; never in the middle of its work. An idle session is
   woken for it only when you press Send verdicts at the top of the page: the button is lit while a
   verdict waits that no session has seen, and it tells the session you pick to check them.
5. Your words are quoted, never paraphrased.
6. The board is kept true as work happens: a step moves, work starts or lands, a merge, a
   publish, a setback.
7. Every question for you goes in Needs you with the default the agent will use. It does not
   stop and wait unless nothing can go on without your answer.
8. Your notes are handed to it; it never polls for them. It makes no change for an order or a
   rule until you confirm what it took the note to mean.

The agent works through one command (`studio.py new`, `add`, `file`, `todo`, `done`, `decide`,
`step`, `lane`, `log`, `ask`, `note`, `save`, and a few more). Claude Code's hooks report session
activity on their own and hand a session the notes you left for it: `studio.py hooks install`
adds them to your own Claude Code settings (keeping a copy from before), they say nothing to a
session unless a note of yours waits on it, and a project without a Studio is left alone. You
work in the page. Between you is a folder of JSON and media files
that either side can read, and that lives in its own git repository so the history of what you
judged is kept.

### With Codex

The same skill and the same hook work with OpenAI's Codex, which reads skills from `.agents/skills`
and keeps its hooks in `~/.codex/hooks.json`:

```
py -3.11 tool\studio.py install-skill --for codex
py -3.11 tool\studio.py hooks install --for codex
```

Then type `/hooks` in Codex once and trust NocStudio's: Codex runs a new hook only after you have
looked it over. `studio.py create <repo> --for codex` puts the skill where Codex looks (give `--for`
twice for a project both agents work in), and the section for `CLAUDE.md` goes into `AGENTS.md`. A
Codex session shows under Running now marked as Codex's and is handed your notes and verdicts the
same way. Two things are Claude Code's alone for now: the Talk page, and waking an idle session with
Send verdicts. The Codex side is covered by the self-test and is new: expect rough edges.

The skill is plain markdown, so other agents that can run a command and follow written
instructions can use it too.

## What it is made of

- **Python 3.11, standard library only.** The server, the checks, the 3D motion baker, the
  session hook and the app launcher have no dependencies.
- **One page of plain JavaScript and CSS.** No build step. [three.js](https://threejs.org) is
  vendored for the 3D viewer.
- **Plain files.** A Studio home is folders of JSON, markdown and your media. You can read it,
  diff it and back it up like anything else.
- **Local by default.** The server listens on `127.0.0.1` and refuses requests from anywhere
  else. A server's copy for a phone answers only to the names it is given and relies on the
  login in front of it.

```
tool/             the program: studio.py (the command), hook.py (what Claude Code's hooks run),
                  studiolib/ (the server and store), web/ (the page),
                  samples_src/ (placeholder files for the Samples), selftest.py
claude/templates/ the skill and the CLAUDE.md section each project gets
docs/             the quick start and the screenshots
```

## Status

NocStudio started with one game project and is now in daily use across several kinds of project. It is young. Expect rough
edges, and expect it to change.

- **Windows first.** The Start menu app and the launchers are Windows only. The page and the
  command are plain Python and may run elsewhere with `python3 tool/studio.py serve`, but that
  is untested.
- **Started in a game.** A few kinds (models, textures, baked motions) came from making one.
  Pictures, sounds, clips, writing, questions and in-app options work for any project.
- **One person.** A Studio is for one person judging. There are no accounts and no sharing. A
  second copy on a server (Linux, Docker, a sign-in proxy in front) is for that same person's phone.
- **Marks on a sound or a clip point; they do not edit.** Left out on purpose: stems played
  together with solo and mute, a spectrogram to look at, comparing two versions at the same
  moment, the clip's own sound drawn as a wave, any editing (cut, fade, gain), replies and
  approvals on a mark, timecode with drop-frame, and playing backwards.
- **Notes need a session that is working.** A session that has finished its turn and sits at
  the prompt is not woken by a note; it gets it the next time it works. Handing notes over was
  tested with Claude Code 2.1.296.

`py -3.11 tool\selftest.py` exercises the whole thing in a temp folder and prints one line per
step. Run it after any change.

## License

[MIT](LICENSE). three.js is vendored under its own MIT license (`tool/web/vendor/THREE-LICENSE.txt`).

NocStudio was written with [Claude Code](https://claude.com/claude-code).
