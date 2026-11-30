"""User accounts: password hashing, sessions, sign-up rules and login throttling."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque

from . import db

# Sign-ups need this code when it's set. ADMIN_PASSWORD from older versions doubles as the code,
# so an existing install stays locked down until the owner creates the first account.
SIGNUP_CODE = os.environ.get("SIGNUP_CODE") or os.environ.get("ADMIN_PASSWORD", "")
ALLOW_SIGNUP = os.environ.get("ALLOW_SIGNUP", "true").lower() in ("1", "true", "yes")
COOKIE = "gl_session"
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,29}$")
MIN_PASSWORD = 6


class AccountError(Exception):
    pass


# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------- sign up / sign in

def signup_state() -> dict:
    return {"open": ALLOW_SIGNUP or db.count_users() == 0, "code_required": bool(SIGNUP_CODE)}


def clean_username(username: str) -> str:
    return (username or "").strip().lower()


def create_account(username: str, display_name: str, password: str, code: str = "") -> dict:
    if not signup_state()["open"]:
        raise AccountError("New accounts are turned off on this site.")
    if SIGNUP_CODE and not hmac.compare_digest((code or "").strip(), SIGNUP_CODE):
        raise AccountError("That invite code isn't right.")
    username = clean_username(username)
    if not USERNAME_RE.match(username):
        raise AccountError("Usernames are 2–30 characters: letters, numbers, - or _.")
    if len(password or "") < MIN_PASSWORD:
        raise AccountError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if db.user_by_name(username):
        raise AccountError("That username is taken.")
    display_name = (display_name or "").strip()[:40] or username
    return db.create_user(username, display_name, hash_password(password))


def authenticate(username: str, password: str) -> dict | None:
    user = db.user_by_name(clean_username(username))
    if user and check_password(password or "", user["password_hash"]):
        return user
    if not user:
        hash_password(password or "x")  # same work either way, so timing doesn't reveal which usernames exist
    return None


def change_password(user: dict, current: str, new: str, keep_token: str | None = None) -> None:
    if not check_password(current or "", user["password_hash"]):
        raise AccountError("Your current password isn't right.")
    if len(new or "") < MIN_PASSWORD:
        raise AccountError(f"Use a password of at least {MIN_PASSWORD} characters.")
    db.update_user(user["id"], {"password_hash": hash_password(new)})
    db.delete_user_sessions(user["id"], keep=_hash_token(keep_token) if keep_token else None)  # sign out other devices


# ---------------------------------------------------------------- sessions

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    db.add_session(_hash_token(token), user_id)
    return token


def user_for_token(token: str | None) -> dict | None:
    return db.session_user(_hash_token(token)) if token else None


def end_session(token: str | None) -> None:
    if token:
        db.delete_session(_hash_token(token))


# ---------------------------------------------------------------- throttling

_fails: dict[str, deque] = defaultdict(deque)
MAX_FAILS, WINDOW = 10, 600  # 10 wrong attempts per 10 minutes per address


def too_many_attempts(key: str) -> bool:
    q = _fails[key]
    while q and q[0] < time.time() - WINDOW:
        q.popleft()
    return len(q) >= MAX_FAILS


def record_failure(key: str) -> None:
    _fails[key].append(time.time())


def public(user: dict | None) -> dict | None:
    if not user:
        return None
    return {"username": user["username"], "display_name": user["display_name"], "is_admin": bool(user["is_admin"])}
