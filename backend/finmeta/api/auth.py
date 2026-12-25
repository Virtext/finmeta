"""Authentication for Finmeta (SPEC S9 §A).

First run: set an admin password (bcrypt hash in ``config/auth.yml``). A session
cookie (HttpOnly, SameSite=Strict) authenticates subsequent requests. Every
``/api`` route except ``/api/health`` and the login/setup routes requires auth.
Login is rate-limited. ``FINMETA_AUTH=off`` disables auth (tests/dev only).
"""
from __future__ import annotations

import logging
import os
import secrets as _secrets
import time
from collections import deque
from pathlib import Path
from typing import Optional

import bcrypt
import yaml

from finmeta.api.atomic import write_private_text

logger = logging.getLogger(__name__)

COOKIE_NAME = "finmeta_session"
SESSION_TTL = 7 * 24 * 3600  # 7 days

#: Minimum admin password length, enforced on BOTH the first-run setup route
#: and later password changes (they disagreed -- 4 vs 8 -- until 2026-10-22,
#: with the weaker rule on the first-run path that actually matters; see
#: docs/SECURITY_REVIEW.md "M1").
MIN_PASSWORD_LENGTH = 8
#: bcrypt refuses more than this (bytes, so fewer characters for e.g. "å").
MAX_PASSWORD_BYTES = 72


def password_problem(password: str) -> Optional[str]:
    """Why ``password`` can not be the admin password, or None."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"new password must be at least {MIN_PASSWORD_LENGTH} characters"
    if len(password.encode("utf-8", "replace")) > MAX_PASSWORD_BYTES:
        return f"new password must be at most {MAX_PASSWORD_BYTES} characters (letters like æ, ø and å count as two)"
    return None


def cookie_name(request) -> str:
    """The session cookie's name for this request: ``finmeta_session_<port>``
    when the browser reached Finmeta on an explicit port.

    Browsers keep cookies per host, not per port, so two Finmeta installs on
    one host (e.g. :8675 and :8766) with one shared name overwrote each
    other's session and logged each other out. The port comes from the Host
    header, i.e. what the browser sees, so it stays the same across restarts
    and container recreates. No explicit port (default 80/443, a reverse
    proxy) keeps the plain name.
    """
    host = request.headers.get("host", "")
    port = host.rpartition(":")[2] if not host.endswith("]") else ""
    return f"{COOKIE_NAME}_{port}" if port.isdigit() and ":" in host else COOKIE_NAME


def cookie_secure() -> bool:
    """Whether the session cookie gets the ``Secure`` flag.

    Off by default because Finmeta is normally reached over plain HTTP on a
    LAN, where ``Secure`` would stop the cookie working entirely. Set
    ``FINMETA_COOKIE_SECURE=1`` when serving behind TLS so the session cookie
    can never be sent over an unencrypted hop (CLAUDE.md §5).
    """
    v = os.environ.get("FINMETA_COOKIE_SECURE", "").strip().lower()
    return v in ("1", "on", "true", "yes")


def auth_enabled() -> bool:
    """Whether authentication is enforced (FINMETA_AUTH=off disables it)."""
    v = os.environ.get("FINMETA_AUTH", "").strip().lower()
    return v not in ("off", "0", "false", "no")


class AuthStore:
    """Stores the admin password hash in ``config/auth.yml`` (mode 0600)."""

    def __init__(self, config_dir):
        self.path = Path(config_dir) / "auth.yml"
        self._hash: Optional[str] = None
        self._username: str = "admin"
        self._load()

    @property
    def username(self) -> str:
        return self._username

    def _load(self) -> None:
        self._hash = None
        self._username = "admin"
        self._unreadable = False
        if self.path.is_file():
            try:
                data = yaml.safe_load(self.path.read_text()) or {}
                if not isinstance(data, dict):
                    raise yaml.YAMLError("auth.yml must be a mapping")
            except (yaml.YAMLError, OSError) as exc:
                # An existing-but-unreadable auth.yml must NOT look like "no
                # password set": that flips first_run() on, and the setup
                # route is unauthenticated by necessity, so anyone who can
                # reach the port could claim the admin account. Fail closed
                # instead -- refuse logins AND refuse setup -- and say so
                # loudly. See docs/SECURITY_REVIEW.md "H2".
                self._unreadable = True
                logger.error(
                    "auth.yml exists but could not be read (%s): refusing every "
                    "login and refusing to re-run first-time setup. Fix or remove "
                    "%s to recover.", exc, self.path)
                return
            u = data.get("username")
            if isinstance(u, str) and u.strip():
                self._username = u.strip()
            h = data.get("password_hash")
            if isinstance(h, str) and h:
                self._hash = h

    @property
    def unreadable(self) -> bool:
        """True when auth.yml exists but could not be parsed (fail closed)."""
        return self._unreadable

    def has_password(self) -> bool:
        return self._hash is not None

    def first_run(self) -> bool:
        """Whether the unauthenticated setup route may set the first password.

        Never true while :attr:`unreadable` -- see :meth:`_load`.
        """
        return auth_enabled() and not self.has_password() and not self._unreadable

    def set_password(self, password: str) -> None:
        self._hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        self._persist()

    def verify(self, password: str, username: Optional[str] = None) -> bool:
        if not self._hash or self._unreadable:
            return False
        # Always run bcrypt, then combine the results, so a wrong USERNAME
        # costs the same as a wrong password. Returning early on a username
        # mismatch skipped the ~100 ms hash and made the login route a
        # username-enumeration oracle (SECURITY_REVIEW "M2").
        try:
            password_ok = bcrypt.checkpw(
                password.encode("utf-8"), self._hash.encode("utf-8"))
            # Bytes: compare_digest raises on a str with anything but ASCII.
            return password_ok and (username is None or _secrets.compare_digest(
                username.encode("utf-8"), self._username.encode("utf-8")))
        except ValueError:
            return False

    def set_username(self, username: str) -> None:
        """Change the account's login name (preserves the password hash)."""
        u = username.strip()
        if not u:
            raise ValueError("username must not be empty")
        self._username = u
        self._persist()

    update_password = set_password

    def _persist(self) -> None:
        data = {"username": self._username}
        if self._hash is not None:
            data["password_hash"] = self._hash
        # Atomic + 0600 from creation: a torn write used to lose the admin
        # password (which re-armed the unauthenticated setup route), and the
        # old write-then-chmod left the hash briefly world-readable.
        write_private_text(self.path, yaml.safe_dump(data, sort_keys=True))


class SessionManager:
    """In-memory session tokens (single-instance dev tool; not multi-process safe)."""

    def __init__(self):
        self._sessions = {}

    def _prune(self) -> None:
        now = time.time()
        # Snapshot first: the auth middleware (event loop) and the login route
        # (worker thread) touch this dict at the same time.
        for t, ts in list(self._sessions.items()):
            if now - ts > SESSION_TTL:
                self._sessions.pop(t, None)

    def create(self) -> str:
        self._prune()
        token = _secrets.token_urlsafe(32)
        self._sessions[token] = time.time()
        return token

    def valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        self._prune()
        return token in self._sessions

    def destroy(self, token: str) -> None:
        self._sessions.pop(token, None)

    def destroy_all(self, except_token: Optional[str] = None) -> None:
        """End every session but ``except_token`` (after a password change)."""
        for t in list(self._sessions):
            if t != except_token:
                self._sessions.pop(t, None)


class LoginRateLimiter:
    """Fail-count rate limiter for login attempts, bucketed per client.

    Counts are kept per ``key`` (the client IP) rather than globally. With a
    single shared counter, five failures from anywhere locked out *everyone*
    including the real admin, so an attacker who could reach the port could
    keep the operator permanently locked out by failing a login every minute
    -- a trivial denial of service. Per-client buckets keep the brute-force
    protection while confining the lockout to whoever is failing
    (SECURITY_REVIEW "M3").

    Still in-memory and single-process, like :class:`SessionManager`: both
    reset on restart, which is documented and acceptable for a
    single-instance tool.
    """

    #: Don't let an attacker rotating source addresses grow this unbounded.
    MAX_KEYS = 2048

    def __init__(self, max_attempts: int = 5, window: float = 300.0):
        self.max = max_attempts
        self.window = window
        self._fails: dict = {}

    def _prune(self, key: str) -> deque:
        now = time.time()
        q = self._fails.get(key)
        if q is None:
            if len(self._fails) >= self.MAX_KEYS:
                # Drop whatever is already fully expired before giving up on
                # tracking a new client; failing open here is the lesser evil
                # (a wrong lockout is worse than a missed count).
                for k in [k for k, v in self._fails.items()
                          if not v or now - v[-1] > self.window]:
                    del self._fails[k]
            q = self._fails.setdefault(key, deque())
        while q and now - q[0] > self.window:
            q.popleft()
        if not q:
            self._fails.pop(key, None)
        return q

    def blocked(self, key: str = "") -> bool:
        return len(self._prune(key)) >= self.max

    def record_failure(self, key: str = "") -> None:
        self._prune(key)
        self._fails.setdefault(key, deque()).append(time.time())

    def reset(self, key: str = "") -> None:
        """Clear one client's failures (called after a successful login)."""
        self._fails.pop(key, None)


def client_key(request) -> str:
    """Rate-limit bucket for a request: the peer address, or "" if unknown.

    Deliberately NOT ``X-Forwarded-For``: that header is attacker-controlled
    unless a trusted proxy sets it, and trusting it would hand an attacker an
    unlimited supply of fresh buckets. Behind a reverse proxy every request
    therefore shares the proxy's bucket -- correct but coarse; revisit with an
    explicit trusted-proxy setting if that becomes a problem.
    """
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or ""


__all__ = [
    "COOKIE_NAME", "cookie_name", "SESSION_TTL", "MIN_PASSWORD_LENGTH",
    "auth_enabled", "cookie_secure", "client_key",
    "AuthStore", "SessionManager", "LoginRateLimiter",
]
