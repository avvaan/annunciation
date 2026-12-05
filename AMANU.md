# Recording parish meetings with amanu

The parish records its council meetings with **[amanu](https://github.com/gsamat/amanu)**
— a free, open-source macOS application — and this site receives each finished
meeting automatically: a transcript with the speakers named, amanu's own
summary, and a **draft protocol** in the parish's usual format, waiting
unpublished for somebody to read and correct.

This file is the whole of the setup: what to install on the Mac, what to put in
`deploy/.env.prod` on the home server, and what to do when something does not
arrive. The site is https://annon.citrustack.com; the portal pages are in
Russian, this note is in English because amanu's own documentation is.

---

## What is actually being connected

amanu is **not a web service**. There is no amanu account, no amanu server and
no hosted meeting library. It is an application that runs on one Mac and leaves
each meeting in an ordinary folder:

```text
~/Recordings/2026.09.15-1900 Council/
├── audio.m4a          optional — amanu discards it after a good transcript
├── transcript.md      readable, with names
├── transcript.json    the canonical timed segments
├── speakers.json      which label is which person, and the evidence
├── summary.md         amanu's own summary
├── meta.json          when it started, how long it ran, the calendar entry
└── transcribe.log
```

So "connecting it to the site" means one small bridge in two halves:

- **On the Mac** — `scripts/amanu-upload.sh` from this repository. amanu runs
  it after each meeting (its `on_stop` hook) and hands it the folder.
- **On the site** — `POST /council/amanu/ingest/`, guarded by a token. It
  reads the folder, stores the transcript, and drafts the protocol.

**The audio stays on the Mac by default.** What the minute book needs is the
transcript; an hour of meeting is a large upload over a parish line, and a
recording of people speaking freely in council is better not copied around
without a reason. `AMANU_SEND_AUDIO=1` sends it when a particular meeting is
worth keeping in full.

### Why not just record in the browser, as before?

That still works and is not going away — the **Начать запись** button on
every meeting page (council members only) does it. The difference is where the hard part
happens. A laptop microphone picking up eight people round a table, half of
them speaking Russian, is the weak link in the browser route: it is why the
site's transcription tries AssemblyAI first, then Modulate, then Whisper. amanu records on the machine already in the room, keeps the
microphone and the room on separate tracks, cleans the echo, and names the
speakers from what they call each other — and only then does the site see it.

What the site does with it is exactly what it does with a browser recording:
`ai_minutes.draft_minutes` writes the parish's own protocol, in Russian by
default (`COUNCIL_MINUTES_LANGUAGE=ru`, or `en`), in the format
`protocol_detail.html` styles. amanu's own summary is kept beside it as
a second reading of the same meeting, not as the protocol.

---

## Part 1 — the server (once)

1. Generate a token. It is the whole of the endpoint's authentication, so make
   it long and random:

   ```sh
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Put it and the AssemblyAI key in `deploy/.env.prod` on the server (see
   `deploy/env.prod.example`), plus `OPENAI_API_KEY` for the drafted minutes:

   ```ini
   AMANU_INGEST_TOKEN=<the long random string>
   ASSEMBLYAI_API_KEY=<from assemblyai.com>
   ASSEMBLYAI_LANGUAGES=ru,en
   OPENAI_API_KEY=<from platform.openai.com>
   ```

3. Restart the site so it reads the file: `docker compose up -d` in the
   checkout. The migration (`council/0003`) runs on start like every other.

Leaving `AMANU_INGEST_TOKEN` blank switches the endpoint **off** — it answers
503 rather than accepting anything. That is the safe default, so nothing is
open on a site that is not using this.

### About the AssemblyAI key

AssemblyAI is the site's preferred recogniser too, ahead of Modulate and
Whisper (`council/assemblyai.py`, and the ladder in `ai_minutes.transcribe`).
The same key can be used on the Mac, so the parish has **one transcription
account** and both routes into the minute book hear a meeting the same way.

Languages are **expected, never pinned**. `language_code` is a hard pin, and a
pin on the wrong language is where this API returns fluent phonetic nonsense
instead of failing — a meeting that happened to be held in English would come
back as Russian-shaped gibberish. `ru,en` means "expect these, you decide which
you heard".

---

## Part 2 — the Mac (once)

This is the machine that sits in the room — the secretary's laptop. macOS 14.2
or later; Apple Silicon for the local engines.

1. **Install amanu.**

   ```sh
   brew install --cask gsamat/tap/amanu
   ```

   Or download the disk image from
   <https://github.com/gsamat/amanu/releases/latest> and drag it to
   Applications. Open it once: first-run setup asks for microphone,
   system-audio and (optionally) calendar permission.

2. **Put the site's token where the hook can read it, and nobody else can.**

   ```sh
   mkdir -p ~/.config/amanu
   printf '%s' '<the same long random string>' > ~/.config/amanu/annunciation-token
   chmod 600 ~/.config/amanu/annunciation-token
   ```

3. **Install the hook.** It lives in this repository as
   `scripts/amanu-upload.sh`; copy it out of a checkout (the site's repository
   is private, so there is no public URL to curl):

   ```sh
   mkdir -p ~/bin
   cp <checkout>/scripts/amanu-upload.sh ~/bin/amanu-upload.sh
   chmod +x ~/bin/amanu-upload.sh
   ```

   Emailing the file to the secretary is fine too — it is a page of curl
   and holds no secret. It posts to https://annon.citrustack.com unless
   `AMANU_SITE_URL` says otherwise. The token is a separate file, and that one is not
   emailed.

4. **Tell amanu about it,** in `~/.config/amanu/config.json`. A whole file for
   this parish:

   ```json
   {
     "recordings_dir": "~/Recordings",
     "keep_audio": false,
     "interface_language": "ru",
     "transcription": {
       "enabled": true,
       "engine": "assemblyai",
       "cloud": "assemblyai",
       "language": "ru",
       "assemblyai": { "api_key_path": "~/.config/amanu/keys/assemblyai" }
     },
     "summary": { "enabled": true, "language": "ru" },
     "auto_record": { "enabled": false },
     "on_stop": "/Users/<you>/bin/amanu-upload.sh"
   }
   ```

   Put the AssemblyAI key in `~/.config/amanu/keys/assemblyai` (`chmod 600`),
   or set it in amanu's own Settings window.

   Three of those values are deliberate:

   - **`auto_record` is off.** amanu can start by itself when a call app opens
     the microphone, which is right for a day of Zoom calls and wrong for a
     secretary's laptop: a council meeting is a thing somebody decides to record.
     Press Record.
   - **`keep_audio: false`** — the transcript is what is kept. Turn it on for a
     season if the parish wants the recordings as well; they stay on the Mac
     either way unless `AMANU_SEND_AUDIO=1` is set.
   - **`language: "ru"`** means *expect* Russian — amanu, like the site, adds
     English alongside it and lets the model decide.

5. **Check it.**

   ```sh
   amanu doctor
   ```

---

## Using it

Press **Record** in amanu at the start of the meeting and **Stop** at the end.
Then nothing: amanu transcribes, names the speakers, writes its summary, and
runs the hook. A few minutes later the meeting is on the site under its date,
with a draft protocol («ЧЕРНОВИК протокола — …») — unpublished and
council-only — to read, correct and publish.

The draft is a draft. Nothing published to the parish has ever been written by
a model alone, and this does not change that.

### Sending an old meeting

The hook is safe to run by hand on any folder:

```sh
~/bin/amanu-upload.sh ~/Recordings/2026.09.01-1900\ Council
```

Posting the same meeting twice is harmless — the site knows a session by the
moment it started and answers `"created": false` the second time. That is what
makes the hook safe to run unattended.

### On the server

Inside the web container (`docker compose exec web python manage.py …`):

```sh
python manage.py import_amanu <folder>            # one session copied up
python manage.py import_amanu <root> --all        # a whole backlog
python manage.py import_amanu <folder> --dry-run  # read it, write nothing
python manage.py import_amanu <folder> --meeting 42   # attach to one meeting
```

---

## Which meeting a recording lands on

By **date**, because that is the one fact both sides agree on: the parish holds
one council meeting on a day, and the title the Mac's calendar carries is
rarely the title the site uses. A meeting already planned for that day is used
and marked *held*. Where there is none, one is created — minutes with nowhere
to live are worse than a row nobody added by hand. Use `--meeting <id>` to
override.

---

## When something does not arrive

**The hook writes its own log,** inside the session folder:

```sh
cat ~/Recordings/<the meeting>/upload.log
```

Every line is either `ok: {...}` with the site's answer, or the reason it
failed. The commonest ones:

| What it says | What it means |
|---|---|
| `skipped — no transcript yet` | amanu had not finished. Run `amanu process <folder>`, then the hook again. |
| `Bad token` (HTTP 403) | The token on the Mac and the one in `deploy/.env.prod` differ. |
| `switched off` (HTTP 503) | `AMANU_INGEST_TOKEN` is not set on the server, or the site was not restarted after setting it. |
| `The session has no transcript yet` | Same as the first, from the site's side. |
| `no token` | `~/.config/amanu/annunciation-token` is missing or unreadable. |

**On the site,** a meeting that arrived shows on the meeting page (section
«Запись и черновик протокола») with an `amanu` badge, its length, and the people amanu could name, plus links to the
transcript and the summary. A row that says *failed* names the reason; fix it
and re-run:

```sh
python manage.py process_audio --retry-failed
```

That is safe for an amanu recording: a row that already carries its transcript
is **not** transcribed again, so a redraft costs nothing and needs no audio.
A session imported while no drafting model was configured carries amanu's own
summary («Сводка amanu — …»); once `OPENAI_API_KEY` is set,
`python manage.py redraft_minutes <recording id>` writes the real minutes.

---

## What this does not do

- **It does not record anything by itself.** Somebody presses Record.
- **It does not publish anything.** Every protocol it makes is unpublished and
  council-only until a person publishes it.
- **It does not read ministry meetings.** The endpoint files everything as a
  council meeting.
- **It sends no audio** unless asked (`AMANU_SEND_AUDIO=1`).
- **It is not a login.** The token identifies the Mac, not a person, so an
  imported recording has no `uploaded_by`. Treat the token as a key to the
  minute book and keep it off shared machines.

---

## The files, on this side

| File | What it is |
|---|---|
| `council/amanu.py` | Reads a session folder; creates the recording and the draft protocol. |
| `council/views.py` → `amanu_ingest` | The endpoint the Mac posts to (mounted outside the language prefix by `council/api_urls.py`). |
| `council/assemblyai.py` | The recogniser, for the site's own recordings. |
| `council/management/commands/import_amanu.py` | The server-side route. |
| `scripts/amanu-upload.sh` | The hook that runs on the Mac. |
| `council/migrations/0003_audio_profile_reminders.py` | The recording table, including the columns a transcribed-elsewhere recording needs. |
