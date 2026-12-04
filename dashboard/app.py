"""
Review dashboard: judged events with their frames, for a human to confirm or
dismiss.

Everything behind a sign-in, including the frames themselves. This page shows
footage of identifiable people and records decisions against them, so an open
port is not an option (task R). Reads and writes go through
storage.repository - no SQL here.

Usage:
    python -m dashboard.app          # 127.0.0.1:5000, production server
    python -m dashboard.app --host 0.0.0.0 --port 8000

There is no debug mode. Werkzeug's debugger is a remote shell for anyone who
reaches the port, which is survivable on localhost and not survivable anywhere
else - and the whole point of task S is that this stops being localhost-only.
"""
import argparse

from flask import (Flask, abort, jsonify, render_template, request,
                   send_from_directory)

from pipeline import config
from storage import repository
from . import auth

app = Flask(__name__)
repository.init()
auth.register(app)


@app.after_request
def security_headers(resp):
    # the page loads nothing from anywhere else, so the policy can be strict.
    # 'unsafe-inline' is needed only because the styles and script live in the
    # template; moving them to files would let it go.
    resp.headers.setdefault("Content-Security-Policy",
                            "default-src 'self'; img-src 'self' data:; "
                            "style-src 'self' 'unsafe-inline'; "
                            "script-src 'self' 'unsafe-inline'; "
                            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Permissions-Policy",
                            "camera=(), microphone=(), geolocation=(), interest-cohort=()")
    # footage and judgments should not sit in a shared cache
    resp.headers.setdefault("Cache-Control", "no-store")
    if config.REQUIRE_HTTPS:
        resp.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    return resp


@app.route('/')
@auth.login_required
def index():
    return render_template('index.html')


@app.route('/api/events')
@auth.login_required
def api_events():
    return jsonify(repository.list_events())


@app.route('/api/stats')
@auth.login_required
def api_stats():
    return jsonify(repository.stats())


@app.route('/api/events/<event_id>/review', methods=['POST'])
@auth.login_required
def api_review(event_id):
    status = (request.get_json(silent=True) or {}).get('status')
    if status not in repository.REVIEW_STATES:
        abort(400, f"status must be one of {sorted(repository.REVIEW_STATES)}")
    if not repository.event_exists(event_id):
        abort(404)
    user = auth.current_user()
    # the review row carries who decided; the audit log records that it happened
    result = repository.set_review(event_id, status, reviewer=user["id"])
    repository.audit("review", actor=user["id"], subject=event_id,
                     detail=status, ip=request.remote_addr)
    return jsonify(result)


@app.route('/api/events/<event_id>/history')
@auth.login_required
def api_history(event_id):
    if not repository.event_exists(event_id):
        abort(404)
    return jsonify(repository.review_history(event_id))


@app.route('/api/audit')
@auth.owner_required
def api_audit():
    """Owner only: who did what, and when."""
    return jsonify(repository.audit_entries(
        limit=min(1000, request.args.get("limit", 200, type=int)),
        action=request.args.get("action")))


@app.route('/frames/<path:filename>')
@auth.login_required
def frames(filename):
    # behind the sign-in like everything else: these ARE the footage
    return send_from_directory(config.EVENTS_DIR, filename)


def main():
    ap = argparse.ArgumentParser(description="Serve the review dashboard.")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (default localhost; only expose it behind TLS)")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--threads", type=int, default=8)
    args = ap.parse_args()

    if repository.count_users() == 0:
        print("No accounts exist yet. Create one first:\n"
              "    python scripts/create_user.py you@example.com --role owner\n")

    if args.host != "127.0.0.1" and not config.REQUIRE_HTTPS:
        print("WARNING: binding beyond localhost without REQUIRE_HTTPS=1.\n"
              "         Sign-ins and footage would travel in the clear. Put a TLS\n"
              "         terminator in front and set REQUIRE_HTTPS=1 in .env.\n")

    from waitress import serve
    print(f"[dashboard] http://{args.host}:{args.port}")
    serve(app, host=args.host, port=args.port, threads=args.threads)


if __name__ == '__main__':
    main()
