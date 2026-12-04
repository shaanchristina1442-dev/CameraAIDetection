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
import io

import cv2
from flask import (Flask, abort, jsonify, render_template, request,
                   send_file, send_from_directory)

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


# ------------------------------------------------------------------ zones
#
# Task Q. Most false alerts come from movement in places that do not matter.
# A zone says "watch this shelf, ignore the street" - and because it stops
# the event being generated at all, it cuts cost as well as noise.

@app.route('/zones')
@auth.login_required
def zones_page():
    return render_template('zones.html')


@app.route('/api/cameras')
@auth.login_required
def api_cameras():
    cams = repository.list_cameras()
    for c in cams:
        c["zones"] = len(repository.list_zones(c["id"]))
    return jsonify(cams)


@app.route('/api/cameras/<path:camera_id>/snapshot')
@auth.login_required
def api_snapshot(camera_id):
    """One frame to draw zones on. Taken part-way in, so it is not a blank opening shot."""
    cams = {c["id"]: c for c in repository.list_cameras()}
    cam = cams.get(camera_id)
    if not cam or not cam.get("source"):
        abort(404)
    cap = cv2.VideoCapture(cam["source"])
    if not cap.isOpened():
        abort(409, "camera source could not be opened")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    if total:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * 0.4))
    ok, frame = cap.read()
    cap.release()
    if not ok:
        abort(409, "no frame could be read")
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        abort(500)
    return send_file(io.BytesIO(buf.tobytes()), mimetype="image/jpeg")


@app.route('/api/cameras/<path:camera_id>/zones', methods=['GET', 'POST'])
@auth.login_required
def api_zones(camera_id):
    if request.method == 'GET':
        return jsonify(repository.list_zones(camera_id))
    body = request.get_json(silent=True) or {}
    try:
        zone_id = repository.create_zone(
            camera_id, (body.get("name") or "zone").strip()[:60],
            body.get("polygon") or [], body.get("kind") or "include")
    except (ValueError, TypeError) as e:
        abort(400, str(e))
    user = auth.current_user()
    repository.audit("zone_created", actor=user["id"], subject=zone_id,
                     detail=f"{camera_id}: {body.get('name')}", ip=request.remote_addr)
    return jsonify({"id": zone_id}), 201


@app.route('/api/zones/<zone_id>', methods=['DELETE', 'PATCH'])
@auth.login_required
def api_zone(zone_id):
    user = auth.current_user()
    if request.method == 'DELETE':
        if not repository.delete_zone(zone_id):
            abort(404)
        repository.audit("zone_deleted", actor=user["id"], subject=zone_id,
                         ip=request.remote_addr)
        return jsonify({"deleted": zone_id})
    enabled = bool((request.get_json(silent=True) or {}).get("enabled", True))
    repository.set_zone_enabled(zone_id, enabled)
    repository.audit("zone_enabled" if enabled else "zone_disabled",
                     actor=user["id"], subject=zone_id, ip=request.remote_addr)
    return jsonify({"id": zone_id, "enabled": enabled})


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
