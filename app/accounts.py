"""User accounts: password hashing, sessions, sign-up rules and login throttling."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone

from . import db, mailer

# Sign-ups need this code when it's set. ADMIN_PASSWORD from older versions doubles as the code,
# so an existing install stays locked down until the owner creates the first account.
SIGNUP_CODE = os.environ.get("SIGNUP_CODE") or os.environ.get("ADMIN_PASSWORD", "")
ALLOW_SIGNUP = os.environ.get("ALLOW_SIGNUP", "true").lower() in ("1", "true", "yes")
COOKIE = "gl_session"
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,29}$")
MIN_PASSWORD = 6
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
RESET_MINUTES = 60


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


def clean_email(email: str | None) -> str | None:
    email = (email or "").strip()
    if not email:
        return None
    if not EMAIL_RE.match(email) or len(email) > 200:
        raise AccountError("That email address doesn't look right.")
    return email


def clean_birthday(birthday: str | None) -> str | None:
    birthday = (birthday or "").strip()
    if not birthday:
        return None
    try:
        d = date.fromisoformat(birthday)
    except ValueError:
        raise AccountError("Pick your birthday from the date picker.")
    if not (1900 <= d.year <= date.today().year):
        raise AccountError("That birthday doesn't look right.")
    return d.isoformat()


def birthday_month(user: dict) -> int | None:
    b = user.get("birthday")
    return int(b[5:7]) if b and len(b) >= 7 else None


def create_account(username: str, display_name: str, password: str, code: str = "",
                   email: str | None = None, birthday: str | None = None) -> dict:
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
    return db.create_user(username, display_name, hash_password(password), clean_email(email), clean_birthday(birthday))


def update_profile(user: dict, display_name: str | None = None, email: str | None = None,
                   birthday: str | None = None) -> dict:
    upd = {}
    if display_name is not None:
        upd["display_name"] = display_name.strip()[:40] or user["username"]
    if email is not None:
        upd["email"] = clean_email(email)
    if birthday is not None:
        upd["birthday"] = clean_birthday(birthday)
    if upd:
        db.update_user(user["id"], upd)
    return db.get_user(user["id"])


# ---------------------------------------------------------------- email password reset

def request_reset(who: str) -> None:
    """Email reset links for the account(s) matching a username or email. Says nothing about whether any matched."""
    who = (who or "").strip()
    if not who or not mailer.enabled():
        return
    users = db.users_by_email(who) if "@" in who else [u for u in [db.user_by_name(clean_username(who))] if u]
    users = [u for u in users if u.get("email")]
    if not users:
        return
    expires = (datetime.now(timezone.utc) + timedelta(minutes=RESET_MINUTES)).isoformat(timespec="seconds")
    lines = []
    for u in users:
        token = secrets.token_urlsafe(32)
        db.add_reset_token(_hash_token(token), u["id"], expires)
        lines.append(f"{u['display_name']} ({u['username']}):\n{mailer.PUBLIC_URL}/reset?token={token}")
    body = ("Someone asked to reset the password for your wishlist account.\n\n"
            "Open this link to choose a new password:\n\n" + "\n\n".join(lines) +
            f"\n\nThe link works once and expires in {RESET_MINUTES} minutes. "
            "If you didn't ask for this, you can ignore this email; your password hasn't changed.\n")
    try:
        mailer.send(users[0]["email"], "Reset your wishlist password", body)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("couldn't send reset email")
        raise AccountError("The site couldn't send email right now. Ask the site owner to check the email settings.")


def reset_link_valid(token: str) -> bool:
    return bool(token) and db.peek_reset_token(_hash_token(token))


def finish_reset(token: str, new_password: str) -> dict:
    if len(new_password or "") < MIN_PASSWORD:
        raise AccountError(f"Use a password of at least {MIN_PASSWORD} characters.")
    user = db.take_reset_token(_hash_token(token or ""))
    if not user:
        raise AccountError("This reset link has expired or was already used. Ask for a new one.")
    db.update_user(user["id"], {"password_hash": hash_password(new_password)})
    db.delete_user_sessions(user["id"])  # sign out everywhere
    return db.get_user(user["id"])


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
    return {"username": user["username"], "display_name": user["display_name"], "is_admin": bool(user["is_admin"]),
            "email": user.get("email"), "birthday": user.get("birthday")}
