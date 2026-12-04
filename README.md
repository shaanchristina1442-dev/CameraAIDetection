# store-monitor-prototype

Prototype retail store monitoring system that watches for security events in video clips, classifies them with Claude, and surfaces results on a local dashboard.

## Project layout

```
pipeline/
  config.py          # thresholds, paths, Claude model; loads .env
  trigger.py         # motion + YOLO + tracking; StreamingTrigger is fed frames
  zones.py           # which parts of a camera's view to watch, or ignore
  judge.py           # sends event frames to Claude, returns a classification
  framebuffer.py     # rolling buffer of recent frames, so events can reach back
  dedup.py           # decides what is worth judging; the alert-fatigue defence
  supervisor.py      # starts the workers for a camera and keeps them alive
  workers/
    capture.py       # reads frames; never blocks on anything slow
    trigger.py       # runs the trigger over captured frames
    judge.py         # pool: suppress, crop, call Claude, record
  run_pipeline.py    # one clip, as a thin entry point over the workers
  watcher.py         # watches footage/ and runs the pipeline on each new clip

dashboard/
  app.py             # Flask app serving the event log + review actions
  auth.py            # sign-in, sessions, CSRF, rate limiting
  templates/
    zones.html       # draw detection zones on a camera snapshot
  templates/
    index.html       # event feed UI (auto-refreshes every 5s)

sample_clips/
  make_synthetic_clip.py   # generate a test .mp4 with people walking through
  seed_mock_events.py      # write fake rows into events.jsonl (no YOLO/Claude)

footage/             # drop store footage here (git-ignored)
storage/
  schema.sql         # tables: cameras, events, event_frames, reviews
  db.py              # connections, WAL mode, schema init
  repository.py      # the only place that touches SQL

scripts/
  migrate_jsonl_to_sqlite.py   # one-off: old events.jsonl -> database
  create_user.py               # make dashboard accounts (no sign-up page)
  purge_expired.py             # apply the retention policy

docs/
  runbook.md         # accounts, serving it safely, retention, audit log

events/
  store_monitor.db   # SQLite database (git-ignored)
  clips/             # saved frames for each event (git-ignored)
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # add ANTHROPIC_API_KEY
```

The dashboard requires a sign-in. Create the first account with
`python scripts/create_user.py you@example.com --role owner`; there is no
sign-up page. Before exposing it beyond localhost, read
[docs/runbook.md](docs/runbook.md) — it covers TLS, retention and the audit
log.

On Ubuntu/WSL, if `venv` fails run `sudo apt install python3.12-venv` first.

## Running

Run everything from the project root, with the venv active. Use `python -m`
(not `python pipeline/xyz.py`) because the pipeline modules use package imports.

```bash
# 1. Check the dashboard works with fake data (no API calls)
python sample_clips/seed_mock_events.py
python scripts/create_user.py you@example.com --role owner   # first account
python -m dashboard.app                     # -> http://127.0.0.1:5000

# 2. Tune the trigger on your footage first - YOLO only, no Claude cost
python -m pipeline.run_pipeline footage/store_cam.mp4 --dry-run

# 3. Full run on one clip (calls Claude for each event)
python -m pipeline.run_pipeline footage/store_cam.mp4

# 4. Or leave the watcher running and copy clips into footage/
python -m pipeline.watcher

# 5. The same pipeline, driven directly (one camera, live or from a file)
python -m pipeline.supervisor footage/store_cam.mp4
python -m pipeline.supervisor footage/store_cam.mp4 --realtime   # paced to the clock
```

Remove the mock events again with `python sample_clips/seed_mock_events.py --clear`.

If you have an `events/events.jsonl` from before the database existed:

```bash
python scripts/migrate_jsonl_to_sqlite.py --dry-run   # see what it would do
python scripts/migrate_jsonl_to_sqlite.py
```

## Testing on store footage

- Export clips as `.mp4`/`.avi`/`.mov`/`.mkv`. Proprietary DVR formats (`.dav`,
  `.264`, etc.) must be converted first, e.g.
  `ffmpeg -i input.dav -c:v libx264 footage/out.mp4`.
- Start with a short clip (a few minutes) and `--dry-run`. Each candidate event
  costs one Claude call with 5 frames.
- Too many events (fans, screens, lighting flicker): raise `MOTION_THRESHOLD`.
  Missing people in wide shots: lower it, or set `YOLO_MODEL=yolov8s.pt`.
- Scanning is CPU-bound. Quiet footage is fast because YOLO only runs when
  something moves; busy footage runs at roughly real time or slower on a laptop
  CPU. Raise `FRAME_SKIP` (e.g. 10) to go faster.
- All of these can be set in `.env` without editing code.

## Architecture

    capture  ->  trigger  ->  judge pool  ->  SQLite
             queue      queue

Reading a file is forgiving: a slow Claude call just makes the loop wait, and
the file waits with it. A camera does not wait - it produces frames whether or
not anything is ready, so a loop that blocks on inference drops frames or
falls further behind every shift. Capture therefore never blocks on anything
slow, and keeps a rolling buffer of recent frames so an event can reach
*backwards* in time; for concealment the informative footage is usually just
before the motion that fired the trigger.

A file and a camera run the same code with different sources. `--realtime`
paces capture to the source's frame rate and keeps running; without it a file
is scanned as fast as it decodes, applying backpressure rather than dropping
frames, because dropping from a file means scanning something other than the
footage.

## Detection zones

Most false alerts come from movement in places that do not matter: a doorway
onto the street, a ceiling fan, a television. Draw a zone at `/zones` and the
trigger only watches inside it — which stops the event being created at all,
so it cuts cost as well as noise.

Measured on the sample CCTV clip, one zone around the seating area took it
from 6 events to 3, and from 1 alert to 0.

A camera with no zones watches the whole frame, deliberately: a zone nobody
drew must never silently hide an incident. The same cuts both ways, so draw
them around what you need watched rather than what is convenient.

## How it works

1. `trigger.py` checks every `FRAME_SKIP`th frame for motion. When something
   moves it runs YOLO; a person plus motion opens an event, which closes after
   `MIN_SECONDS_BETWEEN_EVENTS` of quiet (or after `MAX_EVENT_SECONDS`).
2. `run_pipeline.py` picks 5 frames spread across each event, saves them, and
   calls `judge.py`.
3. `judge.py` asks Claude to describe and classify the frames into one of the
   categories in `config.DETECTION_CATEGORIES`, with a confidence score.
   Frames are cropped around the people the trigger found, so the detail that
   decides the category is not lost to downscaling.
4. Events that aren't `nothing_notable` and meet `ALERT_CONFIDENCE_FLOOR` are
   marked as alerts, and everything is written to the SQLite database through
   `storage/repository.py`. The dashboard shows them for a human to confirm or
   dismiss; review decisions are appended, never overwritten, so the record of
   who decided what survives.

This is a human-in-the-loop review tool: every result is "worth a look", not a
confirmed incident.
