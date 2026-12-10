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

ALLOW_SIGNUP = os.environ.get("ALLOW_SIGNUP", "true").lower() in ("1", "true", "yes")
# New accounts need an invite code from someone who already has one (except the very first account).
REQUIRE_INVITE = os.environ.get("REQUIRE_INVITE", "true").lower() in ("1", "true", "yes")
INVITE_DAYS = 7
MAX_OPEN_INVITES = 10
_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I mix-ups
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
    first = db.count_users() == 0
    state = {"open": ALLOW_SIGNUP or first, "invite_required": REQUIRE_INVITE and not first}
    if first:
        state["existing_items"] = db.count_unowned_items()   # list from before accounts, waiting for its owner
    return state


# ---------------------------------------------------------------- invites

def normalize_code(code: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def pretty_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


def create_invite(user: dict, email: str | None = None, group_id: int | None = None) -> dict:
    if not ALLOW_SIGNUP:
        raise AccountError("New accounts are turned off on this site, so invites can't be used right now.")
    open_invites = [i for i in db.user_invites(user["id"]) if not i["used_at"]]
    if len(open_invites) >= MAX_OPEN_INVITES:
        raise AccountError(f"You have {MAX_OPEN_INVITES} unused invites. Cancel one before making another.")
    code = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(8))
    expires = (datetime.now(timezone.utc) + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")
    db.add_invite(code, user["id"], expires, email, group_id)
    return {"code": pretty_code(code), "expires_at": expires}


# ---------------------------------------------------------------- people (connections)

def add_person(user: dict, email: str) -> dict:
    """Add someone to your people by email: connect now if they have an account, otherwise make an invite."""
    email = clean_email(email)
    if not email:
        raise AccountError("Type their email address.")
    matches = [u for u in db.users_by_email(email) if u["id"] != user["id"]]
    if matches:
        for u in matches:
            db.connect(user["id"], u["id"])
        return {"added": [public_person(u) for u in matches]}
    if user.get("email") and user["email"].lower() == email.lower():
        raise AccountError("That's your own email.")
    return {"invite": create_invite(user, email)}


def accept_invite(user: dict, code: str) -> dict | None:
    """A signed-in person opened an invite link: connect them to whoever sent it."""
    inv = db.get_invite(normalize_code(code))
    if not inv:
        return None
    if inv["created_by"] != user["id"]:
        db.connect(user["id"], inv["created_by"])
        db.use_invite(inv["code"], user["id"])
    return db.get_user(inv["created_by"])


# ---------------------------------------------------------------- groups

def _new_group_code() -> str:
    return "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(10))


def _group_for(user: dict, gid: int, manage: bool = False) -> dict:
    """The group, if this person may see it (member or admin) or manage it (creator or admin)."""
    g = db.get_group(gid)
    if not g or not (user["is_admin"] or db.is_member(gid, user["id"])):
        raise AccountError("That group doesn't exist or you're not in it.")
    if manage and not (user["is_admin"] or g["created_by"] == user["id"]):
        raise AccountError("Only the person who made the group (or the admin) can do that.")
    return g


def create_group(user: dict, name: str) -> dict:
    name = (name or "").strip()[:60]
    if not name:
        raise AccountError("Give the group a name, like “Trey's family”.")
    gid = db.create_group(name, user["id"], _new_group_code())
    return group_view(user, gid)


def group_view(user: dict, gid: int) -> dict:
    g = _group_for(user, gid)
    can_manage = bool(user["is_admin"] or g["created_by"] == user["id"])
    creator = db.get_user(g["created_by"]) if g["created_by"] else None
    with_invites = [i for i in db.user_invites(user["id"]) if not i["used_at"]]
    return {"id": g["id"], "name": g["name"], "code": pretty_group_code(g["join_code"]),
            "created_by": creator["display_name"] if creator else None, "can_manage": can_manage,
            "is_member": db.is_member(gid, user["id"]),
            "members": [{"username": m["username"], "display_name": m["display_name"], "items": m["items"],
                         "me": m["id"] == user["id"]} for m in db.group_members(gid)],
            "invites": [{**i, "code": pretty_code(i["code"])} for i in with_invites if i.get("group_id") == gid],
            "addable": _addable(user, gid)}


def _addable(user: dict, gid: int) -> list[dict]:
    """For the admin: every account that isn't in the group yet."""
    if not user["is_admin"]:
        return []
    inside = {m["username"] for m in db.group_members(gid)}
    return [{"username": u["username"], "display_name": u["display_name"]}
            for u in sorted(db.list_users(), key=lambda u: u["display_name"].lower()) if u["username"] not in inside]


def pretty_group_code(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


def invite_to_group(user: dict, gid: int, email: str | None) -> dict:
    """Add someone by email: existing accounts join now, others get an invite that joins them on sign-up."""
    _group_for(user, gid)
    email = clean_email(email)
    if not email:
        raise AccountError("Type their email address.")
    matches = db.users_by_email(email)
    if matches:
        added = [u for u in matches if db.add_member(gid, u["id"]) or True]
        return {"added": [public_person(u) for u in added]}
    return {"invite": create_invite(user, email, group_id=gid)}


def admin_add_to_group(user: dict, gid: int, username: str) -> dict:
    """The admin can put any existing account into a group."""
    if not user["is_admin"]:
        raise AccountError("Only the admin can add accounts directly.")
    _group_for(user, gid)
    u = db.user_by_name((username or "").strip())
    if not u:
        raise AccountError("There's no account with that username.")
    db.add_member(gid, u["id"])
    return {"added": [public_person(u)]}


def join_group(user: dict, code: str) -> dict | None:
    g = db.group_by_code(normalize_code(code))
    if not g:
        return None
    db.add_member(g["id"], user["id"])
    return g


def group_by_link(code: str) -> dict | None:
    return db.group_by_code(normalize_code(code))


def leave_group(user: dict, gid: int) -> None:
    _group_for(user, gid)
    db.remove_member(gid, user["id"])


def remove_from_group(user: dict, gid: int, username: str) -> None:
    _group_for(user, gid, manage=True)
    other = db.user_by_name(username)
    if not other or not db.remove_member(gid, other["id"]):
        raise AccountError("They're not in this group.")


def rename_group(user: dict, gid: int, name: str) -> None:
    _group_for(user, gid, manage=True)
    name = (name or "").strip()[:60]
    if not name:
        raise AccountError("Give the group a name.")
    db.update_group(gid, {"name": name})


def reset_group_link(user: dict, gid: int) -> None:
    _group_for(user, gid, manage=True)
    db.update_group(gid, {"join_code": _new_group_code()})


def delete_group(user: dict, gid: int) -> None:
    _group_for(user, gid, manage=True)
    db.delete_group(gid)


def visible_people(user: dict) -> list[dict]:
    """Front page: your people plus everyone in your groups, each tagged with where they come from."""
    out: dict[str, dict] = {}
    for p in db.people_of(user["id"]):
        out[p["username"]] = {**p, "via": ["people"]}
    for g in db.groups_of(user["id"]):
        for m in db.group_members(g["id"]):
            if m["id"] == user["id"]:
                continue
            e = out.setdefault(m["username"], {"username": m["username"], "display_name": m["display_name"],
                                                "items": m["items"], "via": []})
            e["via"].append(g["name"])
    return sorted(out.values(), key=lambda p: p["display_name"].lower())


def public_person(u: dict) -> dict:
    return {"username": u["username"], "display_name": u["display_name"]}


def list_invites(user: dict) -> list[dict]:
    return [{**i, "code": pretty_code(i["code"])} for i in db.user_invites(user["id"])]


def cancel_invite(user: dict, code: str) -> bool:
    return db.delete_invite(normalize_code(code), user["id"])


def check_invite(code: str) -> bool:
    return db.invite_valid(normalize_code(code))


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


def local_today() -> date:
    """Today in the server's time zone (TZ setting), so effects switch at local midnight."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(os.environ.get("TZ") or "UTC")).date()
    except Exception:
        return date.today()


EFFECTS = os.environ.get("EFFECTS", "auto").lower()   # auto / off / snow / confetti


def effect_for(user: dict | None, today: date | None = None) -> str | None:
    """Falling decoration for a page: confetti in someone's birthday month, snow in December.

    A December birthday gets confetti up to and including the birthday, then snow.
    Worked out on the server so viewers never learn anyone's birthday date."""
    if EFFECTS in ("off", "none", "false"):
        return None
    if EFFECTS in ("snow", "confetti"):
        return EFFECTS
    today = today or local_today()
    b = (user or {}).get("birthday")
    if b and len(b) >= 10 and int(b[5:7]) == today.month:
        if today.month != 12 or today.day <= int(b[8:10]):
            return "confetti"
    return "snow" if today.month == 12 else None


def birthday_month(user: dict) -> int | None:
    b = user.get("birthday")
    return int(b[5:7]) if b and len(b) >= 7 else None


def create_account(username: str, display_name: str, password: str,
                   email: str | None = None, birthday: str | None = None, invite: str | None = None,
                   group: str | None = None) -> dict:
    state = signup_state()
    if not state["open"]:
        raise AccountError("New accounts are turned off on this site.")
    grp = db.group_by_code(normalize_code(group)) if group else None   # a group's link counts as an invite
    code = normalize_code(invite) if invite else None
    if code and not db.invite_valid(code):
        code = None if not state["invite_required"] else code   # optional codes: a bad one is just ignored
    if grp and code and not db.invite_valid(code):
        code = None
    if state["invite_required"] and not grp and not (code and db.invite_valid(code)):
        raise AccountError("You need a valid invite code to sign up. Ask someone with an account to send you one.")
    username = clean_username(username)
    if not USERNAME_RE.match(username):
        raise AccountError("Usernames are 2–30 characters: letters, numbers, - or _.")
    if len(password or "") < MIN_PASSWORD:
        raise AccountError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if db.user_by_name(username):
        raise AccountError("That username is taken.")
    display_name = (display_name or "").strip()[:40] or username
    try:
        return db.create_user(username, display_name, hash_password(password), clean_email(email),
                              clean_birthday(birthday), invite_code=code, group_id=grp["id"] if grp else None)
    except ValueError:
        raise AccountError("That invite was just used or has expired. Ask for a new one.")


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

def _find(who: str) -> list[dict]:
    who = (who or "").strip()
    if not who:
        return []
    return db.users_by_email(who) if "@" in who else [u for u in [db.user_by_name(clean_username(who))] if u]


def request_reset(who: str) -> None:
    """Forgot password: ask the admin for a temporary password, and email a reset link too if email is set up.
    Says nothing about whether the account exists."""
    users = _find(who)
    for u in users:
        db.add_reset_request(u["id"])
    users = [u for u in users if u.get("email")]
    if not users or not mailer.enabled():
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


# ---------------------------------------------------------------- admin-granted temporary passwords

_TEMP_WORDS = ["apple", "maple", "river", "candle", "sparrow", "cedar", "comet", "harbor", "meadow", "pepper",
               "rocket", "willow", "acorn", "lantern", "otter", "pine", "ribbon", "cocoa", "tulip", "velvet",
               "biscuit", "cobalt", "ember", "frost", "garnet", "hazel", "juniper", "kettle", "lemon", "marble"]


def temp_password() -> str:
    """Easy to read out or text: two words and a number, e.g. maple-otter-47."""
    return f"{secrets.choice(_TEMP_WORDS)}-{secrets.choice(_TEMP_WORDS)}-{secrets.randbelow(90) + 10}"


def grant_reset(admin: dict, user_id: int) -> tuple[dict, str]:
    if not admin.get("is_admin"):
        raise AccountError("Only the site admin can do that.")
    user = db.get_user(user_id)
    if not user:
        raise AccountError("That account no longer exists.")
    pw = temp_password()
    db.update_user(user_id, {"password_hash": hash_password(pw), "must_change_password": 1})
    db.delete_user_sessions(user_id)
    db.close_reset_requests(user_id, "granted")
    return user, pw


def dismiss_reset(admin: dict, user_id: int) -> None:
    if not admin.get("is_admin"):
        raise AccountError("Only the site admin can do that.")
    db.close_reset_requests(user_id, "dismissed")


def reset_link_valid(token: str) -> bool:
    return bool(token) and db.peek_reset_token(_hash_token(token))


def finish_reset(token: str, new_password: str) -> dict:
    if len(new_password or "") < MIN_PASSWORD:
        raise AccountError(f"Use a password of at least {MIN_PASSWORD} characters.")
    user = db.take_reset_token(_hash_token(token or ""))
    if not user:
        raise AccountError("This reset link has expired or was already used. Ask for a new one.")
    db.update_user(user["id"], {"password_hash": hash_password(new_password), "must_change_password": 0})
    db.delete_user_sessions(user["id"])  # sign out everywhere
    db.close_reset_requests(user["id"], "dismissed")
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
    db.update_user(user["id"], {"password_hash": hash_password(new), "must_change_password": 0})
    db.delete_user_sessions(user["id"], keep=_hash_token(keep_token) if keep_token else None)  # sign out other devices
    db.close_reset_requests(user["id"], "dismissed")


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
            "email": user.get("email"), "birthday": user.get("birthday"),
            "must_change_password": bool(user.get("must_change_password"))}
