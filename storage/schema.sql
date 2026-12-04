-- Store monitoring schema.
--
-- Replaces events/events.jsonl and events/reviews.json. The file-based store
-- could not survive two writers: appending from several camera workers
-- interleaves lines, and the dashboard had to keep reviews in a separate file
-- purely to avoid rewriting the log while the pipeline was appending to it.
-- Phase 2 introduces exactly those concurrent writers.
--
-- Only the tables with a current use are defined here. zones, users and
-- devices appear in the roadmap (tasks Q, R, U) and are deliberately absent:
-- a table designed before anything reads it tends to be wrong, and an empty
-- one invites code to assume a shape nobody has tested.

CREATE TABLE IF NOT EXISTS cameras (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    -- RTSP URL or file path. Credentials get encrypted in task P; until then
    -- this holds file paths only.
    source      TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id        TEXT PRIMARY KEY,
    camera_id       TEXT REFERENCES cameras(id),
    video           TEXT,
    -- seconds into the source video
    start_time      REAL NOT NULL,
    end_time        REAL NOT NULL,
    trigger_reason  TEXT,
    peak_motion     REAL,
    person_count    INTEGER,
    -- judgment layer output, flattened so it can be queried and indexed
    category        TEXT,
    confidence      REAL,
    visible_description TEXT,
    reasoning       TEXT,
    recommend_human_review INTEGER,
    -- set when the judge failed; the event is still recorded
    judge_error     TEXT,
    -- set when suppression skipped the judgment. The event is still recorded:
    -- the owner should be able to see that activity happened, even where it
    -- was deliberately not escalated. Excluded from the dashboard by default.
    suppressed_reason TEXT,
    alert           INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_frames (
    event_id    TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    path        TEXT NOT NULL,
    PRIMARY KEY (event_id, idx)
);

-- Append-only. The current state of an event is its most recent row; earlier
-- rows are never updated or deleted. This is what makes "a human decided"
-- verifiable rather than merely asserted, and it is already the shape task T
-- needs for the audit log.
CREATE TABLE IF NOT EXISTS reviews (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'dismissed')),
    reviewer    TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_camera_created ON events (camera_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_alert_created  ON events (alert, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_created        ON events (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_reviews_event         ON reviews (event_id, id DESC);

-- Task R. No sign-up route: accounts are made with scripts/create_user.py.
-- A surveillance tool that anyone can register for is not access control.
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT,
    password_hash TEXT NOT NULL,
    -- 'owner' may manage users; 'reviewer' may only review events
    role          TEXT NOT NULL DEFAULT 'reviewer' CHECK (role IN ('owner', 'reviewer')),
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    last_login_at TEXT
);

-- Task T. Append-only, and deliberately wider than reviews: it records sign-ins,
-- failures and retention purges as well as decisions. If a confirmed alert ever
-- leads to a consequence for a person, the question "who decided, and when" has
-- to have an answer that was not written after the fact.
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    actor      TEXT,              -- user id, or null for the system
    action     TEXT NOT NULL,     -- login, login_failed, logout, review, purge, ...
    subject    TEXT,              -- event id, user id, whatever the action acted on
    detail     TEXT,
    ip         TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_at     ON audit_log (at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor  ON audit_log (actor, at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log (action, at DESC);

-- Task Q. A region of a camera's view that the trigger should watch, or
-- ignore. Most false alerts come from movement in places that do not matter:
-- a doorway onto the street, a ceiling fan, a TV, the pavement outside. A
-- zone is the cheapest way to say "watch this shelf, not that".
--
-- Points are stored normalised (0-1) rather than in pixels, so a zone keeps
-- its meaning if the camera's resolution changes or the footage is rescaled.
CREATE TABLE IF NOT EXISTS zones (
    id          TEXT PRIMARY KEY,
    camera_id   TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    -- 'include': only what happens inside counts. 'exclude': what happens
    -- inside is ignored, and wins over any include.
    kind        TEXT NOT NULL DEFAULT 'include' CHECK (kind IN ('include', 'exclude')),
    -- JSON array of [x, y] pairs, each 0-1, at least 3 points
    polygon     TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_zones_camera ON zones (camera_id, enabled);
