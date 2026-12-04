# Running the dashboard safely

Covers accounts, serving, retention and the audit log (roadmap tasks R, S, T).
The full deployment runbook — boot, logs, backup, restore — is task Z.

## First run

```bash
python scripts/create_user.py you@example.com --role owner
python -m dashboard.app
```

The first account is always made an owner, so somebody can read the audit log.
Passwords are typed at a prompt, never passed as an argument: an argument ends
up in your shell history and in the process list.

Add your partner as a reviewer:

```bash
python scripts/create_user.py mate@example.com --name "Shaan"
```

`--list`, `--disable`, `--enable` and `--reset-password` manage accounts after
that. There is no sign-up page and there should not be one: a surveillance
tool anyone can register for is not access control.

## Serving it

`python -m dashboard.app` runs waitress — a real WSGI server — on
`127.0.0.1:5000`. There is no debug mode anywhere in the project. Werkzeug's
debugger is a remote shell for whoever reaches the port, which is survivable
on localhost and not survivable anywhere else.

**Do not expose port 5000 directly.** Put a TLS terminator in front of it
(Caddy, nginx, Cloudflare Tunnel, Tailscale) and keep the app bound to
localhost:

```bash
python -m dashboard.app                      # localhost only
python -m dashboard.app --host 127.0.0.1 --port 5000 --threads 8
```

Caddy is the shortest route to a real certificate:

```
monitor.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

Then set `REQUIRE_HTTPS=1` in `.env`. That marks the session cookie `Secure`
and sends HSTS. Leave it unset on localhost, where a `Secure` cookie would
never be sent back and you would not be able to sign in.

## What protects what

| | |
|---|---|
| Passwords | werkzeug scrypt. Minimum 12 characters — a passphrase, not punctuation |
| Sessions | Flask signed cookies, `HttpOnly`, `SameSite=Lax`, `Secure` with `REQUIRE_HTTPS` |
| Signing key | `events/secret_key`, created on first run, mode 0600, git-ignored |
| CSRF | Token per session, required on every POST/PUT/PATCH/DELETE |
| Sign-in attempts | 8 per address+account per 5 minutes, then a 5-minute lockout |
| Footage | `/frames/...` is behind the sign-in like everything else |
| Headers | CSP, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `Cache-Control: no-store` |

Failed sign-ins give the same message whether or not the account exists, so
the page cannot be used to find out who has one.

**Known limitation:** rate limiting is held in memory. It resets when the
process restarts and is not shared across processes, so it does not survive a
multi-worker deployment. Fine for one waitress process; move it into the
database before running several.

## Retention

A written retention policy that nothing enforces is an intention. This makes
it real, and limits what a breach exposes — footage that no longer exists
cannot leak.

```bash
python scripts/purge_expired.py --dry-run     # always first
python scripts/purge_expired.py
```

Default window is `RETENTION_DAYS` in `.env` (30). Events a reviewer
**confirmed** are kept regardless: someone acted on those. `--include-confirmed`
overrides that, deliberately awkwardly.

Nightly, via launchd on macOS or cron on Linux:

```
17 3 * * *  cd /path/to/CameraAIDetection && .venv/bin/python scripts/purge_expired.py >> events/purge.log 2>&1
```

Pick the retention window to suit your obligations, not the default.

## The audit log

Append-only, never updated. Sign-ins, failed sign-ins, lockouts, review
decisions, account changes and purges.

If a confirmed alert ever leads to a consequence for a person, the question
"who decided, and when" needs an answer that already existed rather than one
reconstructed afterwards. That is what this is for.

Owners read it at `/api/audit`, or directly:

```bash
sqlite3 -header -column events/store_monitor.db \
  "SELECT at, actor, action, subject, detail FROM audit_log ORDER BY id DESC LIMIT 40"
```

Review decisions are also kept on the event itself, in `reviews`, which is
append-only too: changing a decision adds a row rather than replacing one, so
the history of a reversed call survives.

## Things to decide that are not software

- Notice to customers and staff where cameras operate, per local law
- How long footage is kept, and who agreed to that number
- Who may review alerts, and what they may do with a confirmed one
- Whether employee monitoring where you are needs separate notice or consent
