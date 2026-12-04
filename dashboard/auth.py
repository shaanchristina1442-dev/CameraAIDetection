"""
Sign-in, sessions and CSRF for the review dashboard.

Task R. This dashboard shows footage of identifiable people and lets a person
make decisions that get recorded against them, so it cannot sit open on a
network. There is deliberately no sign-up route: accounts are created with
scripts/create_user.py by someone with shell access.

Everything here is standard and boring on purpose. Passwords go through
werkzeug's scrypt, sessions are Flask's signed cookies, and CSRF is a token
compared in constant time. The one judgement call is rate limiting, which is
held in memory: it is lost on restart and not shared between processes, which
is fine for the single-process deployment in deploy/ and noted in the runbook
rather than pretended away.
"""
import functools
import os
import secrets
import time
import threading

from flask import (abort, current_app, g, redirect, render_template, request,
                   session, url_for)

from pipeline import config
from storage import repository

SESSION_USER_KEY = "uid"
CSRF_SESSION_KEY = "csrf"
CSRF_HEADER = "X-CSRF-Token"


# ----------------------------------------------------------- secret key

def load_secret_key() -> bytes:
    """
    Read the session signing key, creating it on first run.

    It has to survive restarts or every session is invalidated whenever the
    server bounces. Written 0600 and git-ignored.
    """
    path = config.SECRET_KEY_FILE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, "rb") as f:
            key = f.read().strip()
        if len(key) >= 32:
            return key
    key = secrets.token_bytes(48)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


# --------------------------------------------------------- rate limiting

class LoginLimiter:
    """Failed sign-ins per (address, account), with a lockout."""

    def __init__(self):
        self._fails = {}
        self._lock = threading.Lock()

    def _key(self, ip, email):
        return (ip or "?", (email or "").strip().lower())

    def locked_for(self, ip, email) -> float:
        """Seconds remaining on a lockout, 0 if not locked."""
        now = time.time()
        with self._lock:
            times = [t for t in self._fails.get(self._key(ip, email), [])
                     if now - t < config.LOGIN_WINDOW_SECONDS]
            self._fails[self._key(ip, email)] = times
            if len(times) >= config.LOGIN_MAX_ATTEMPTS:
                return max(0.0, config.LOGIN_LOCKOUT_SECONDS - (now - times[-1]))
        return 0.0

    def record_failure(self, ip, email) -> None:
        with self._lock:
            self._fails.setdefault(self._key(ip, email), []).append(time.time())

    def clear(self, ip, email) -> None:
        with self._lock:
            self._fails.pop(self._key(ip, email), None)


limiter = LoginLimiter()


# ------------------------------------------------------------------ CSRF

def csrf_token() -> str:
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def check_csrf() -> None:
    """Abort unless the request carries this session's token."""
    sent = request.headers.get(CSRF_HEADER) or (
        request.form.get("csrf_token") if request.form else None)
    expected = session.get(CSRF_SESSION_KEY)
    if not expected or not sent or not secrets.compare_digest(str(sent), str(expected)):
        abort(403, "CSRF token missing or invalid")


# ---------------------------------------------------------------- guards

def current_user() -> dict | None:
    if "user" not in g:
        uid = session.get(SESSION_USER_KEY)
        g.user = repository.get_user(uid) if uid else None
        if g.user and not g.user["active"]:
            g.user = None
    return g.user


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                abort(401)
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def owner_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            abort(401)
        if user["role"] != "owner":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# ---------------------------------------------------------------- routes

def register(app):
    """Attach session config, the sign-in routes and the CSRF hook."""
    app.secret_key = load_secret_key()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # a Secure cookie is never sent back over plain http, so this follows
        # the deployment rather than being on by default
        SESSION_COOKIE_SECURE=config.REQUIRE_HTTPS,
        PERMANENT_SESSION_LIFETIME=int(config.SESSION_HOURS * 3600),
    )

    from flask import Blueprint
    bp = Blueprint("auth", __name__)

    @bp.route("/login", methods=["GET", "POST"])
    def login():
        if current_user():
            return redirect(url_for("index"))
        error = None
        email = ""
        if request.method == "POST":
            email = (request.form.get("email") or "").strip()
            password = request.form.get("password") or ""
            ip = request.remote_addr

            wait = limiter.locked_for(ip, email)
            if wait > 0:
                repository.audit("login_blocked", subject=email,
                                 detail=f"locked for {wait:.0f}s", ip=ip)
                error = f"Too many attempts. Try again in {int(wait) + 1} seconds."
            else:
                user = repository.verify_login(email, password)
                if user:
                    limiter.clear(ip, email)
                    session.clear()
                    session.permanent = True
                    session[SESSION_USER_KEY] = user["id"]
                    csrf_token()
                    repository.touch_login(user["id"])
                    repository.audit("login", actor=user["id"], ip=ip)
                    nxt = request.args.get("next") or url_for("index")
                    # only ever redirect inside this site
                    if not nxt.startswith("/") or nxt.startswith("//"):
                        nxt = url_for("index")
                    return redirect(nxt)
                limiter.record_failure(ip, email)
                repository.audit("login_failed", subject=email, ip=ip)
                # deliberately vague: do not reveal which addresses exist
                error = "Those details were not recognised."
        return render_template("login.html", error=error, email=email), (
            200 if request.method == "GET" or not error else 401)

    @bp.route("/logout", methods=["POST"])
    def logout():
        user = current_user()
        check_csrf()
        if user:
            repository.audit("logout", actor=user["id"], ip=request.remote_addr)
        session.clear()
        return redirect(url_for("auth.login"))

    app.register_blueprint(bp)

    @app.before_request
    def _csrf_guard():
        # every state-changing request must carry the session's token
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.endpoint == "auth.login":
                return None
            check_csrf()
        return None

    @app.context_processor
    def _inject():
        return {"current_user": current_user(), "csrf_token": csrf_token()}
