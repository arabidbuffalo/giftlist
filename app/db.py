from __future__ import annotations

import os
import sqlite3
import statistics
import threading
from datetime import datetime, timedelta, timezone

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "giftlist.db")
SALE_DROP_PCT = float(os.environ.get("SALE_DROP_PERCENT", "5"))

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_url TEXT NOT NULL,          -- what the user pasted
    amazon_url TEXT,                   -- set when the source was Amazon
    track_url TEXT NOT NULL,           -- the listing whose price we track
    store TEXT,
    name TEXT,
    image TEXT,
    price REAL,
    list_price REAL,
    currency TEXT,
    brand TEXT,
    gtin TEXT,
    mpn TEXT,
    in_stock INTEGER,
    notes TEXT DEFAULT '',
    priority INTEGER DEFAULT 0,
    purchased INTEGER DEFAULT 0,
    name_locked INTEGER DEFAULT 0,     -- user edited the name; don't overwrite on refresh
    match_status TEXT,                 -- (unused; kept for older databases)
    variant_key TEXT,                  -- which version of the page is tracked
    variants TEXT,                     -- JSON list of the versions the page sells
    last_checked TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    price REAL NOT NULL,
    list_price REAL,
    checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hist_item ON price_history(item_id, checked_at);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,     -- lowercase, used in the list's address (/u/<username>)
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    join_code TEXT NOT NULL UNIQUE,     -- the group's share link (/join?group=CODE)
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS group_members (
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    joined_at TEXT NOT NULL,
    PRIMARY KEY (group_id, user_id)
);
CREATE TABLE IF NOT EXISTS exchanges (          -- white elephant games, one group each
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,                  -- 'room' (played in person) or 'online' (gifts added in the app)
    price_limit REAL,
    max_steals INTEGER DEFAULT 3,        -- a gift locks after this many steals (0 = no limit)
    final_swap INTEGER DEFAULT 1,        -- the first player gets one last swap at the end
    status TEXT NOT NULL DEFAULT 'setup',-- setup, playing, final, done
    play_order TEXT,                     -- JSON list of user ids
    turn INTEGER DEFAULT 0,              -- how many gifts have been opened
    actor_id INTEGER,                    -- whose move it is
    blocked_user INTEGER, blocked_gift INTEGER,   -- no stealing back the gift just taken from you
    log TEXT DEFAULT '[]',
    history TEXT DEFAULT '[]',           -- snapshots for undo
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exchange_players (
    exchange_id INTEGER NOT NULL REFERENCES exchanges(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (exchange_id, user_id)
);
CREATE TABLE IF NOT EXISTS exchange_gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exchange_id INTEGER NOT NULL REFERENCES exchanges(id) ON DELETE CASCADE,
    giver_id INTEGER,                    -- online: who brought it
    number INTEGER,                      -- "Gift 3"
    teaser TEXT, title TEXT, image TEXT, url TEXT, price REAL,
    opened INTEGER DEFAULT 0,
    holder_id INTEGER,
    steals INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS connections (      -- two people who see each other's lists (a < b)
    a INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS removals (         -- someone removed someone: opening a link won't reconnect them
    a INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS claims (           -- "I'm getting this": never shown to the list's owner
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    claimed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY,             -- normalized (uppercase, no dash)
    created_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    used_at TEXT
);
CREATE TABLE IF NOT EXISTS reset_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending / granted / dismissed
    handled_at TEXT
);
CREATE TABLE IF NOT EXISTS reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def init() -> None:
    with _lock, conn() as c:
        had_connections = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='connections'").fetchone())
        c.executescript(SCHEMA)
        have = {r["name"] for r in c.execute("PRAGMA table_info(items)")}
        for col, typ in (("variant_key", "TEXT"), ("variants", "TEXT"), ("user_id", "INTEGER"),
                         ("manual", "INTEGER DEFAULT 0")):   # manual = price typed in because the site couldn't be read
            if col not in have:  # database created by an older version
                c.execute(f"ALTER TABLE items ADD COLUMN {col} {typ}")
        c.execute("CREATE INDEX IF NOT EXISTS idx_items_user ON items(user_id)")
        have = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
        if "invited_by" not in have:
            c.execute("ALTER TABLE users ADD COLUMN invited_by INTEGER")
        if "must_change_password" not in have:   # set when an admin hands out a temporary password
            c.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER DEFAULT 0")
        for col in ("email", "birthday"):   # birthday is YYYY-MM-DD
            if col not in have:
                c.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
        have = {r["name"] for r in c.execute("PRAGMA table_info(invites)")}
        if "email" not in have:   # invites made for a specific email address
            c.execute("ALTER TABLE invites ADD COLUMN email TEXT")
        if "group_id" not in have:   # invites to join a group
            c.execute("ALTER TABLE invites ADD COLUMN group_id INTEGER")
        if not had_connections:
            # First run with connections: connect everyone to whoever invited them, so nobody starts empty.
            for r in c.execute("SELECT id, invited_by FROM users WHERE invited_by IS NOT NULL").fetchall():
                lo, hi = sorted((r["id"], r["invited_by"]))
                if lo != hi:
                    c.execute("INSERT OR IGNORE INTO connections (a, b, created_at) VALUES (?,?,?)", (lo, hi, now()))


def insert_item(fields: dict) -> int:
    fields = {**fields, "created_at": now()}
    cols = ",".join(fields)
    qs = ",".join("?" for _ in fields)
    with _lock, conn() as c:
        cur = c.execute(f"INSERT INTO items ({cols}) VALUES ({qs})", list(fields.values()))
        return cur.lastrowid


def update_item(item_id: int, fields: dict) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    with _lock, conn() as c:
        c.execute(f"UPDATE items SET {sets} WHERE id=?", [*fields.values(), item_id])


def delete_item(item_id: int) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM claims WHERE item_id=?", (item_id,))
        c.execute("DELETE FROM items WHERE id=?", (item_id,))


def claims_for(user_id: int) -> dict[int, dict]:
    """Claims on one person's list: item id -> who's getting it."""
    with _lock, conn() as c:
        rows = c.execute("""SELECT c.item_id, c.user_id, c.claimed_at, u.display_name FROM claims c
                            JOIN items i ON i.id=c.item_id JOIN users u ON u.id=c.user_id
                            WHERE i.user_id=?""", (user_id,)).fetchall()
    return {r["item_id"]: dict(r) for r in rows}


def add_claim(item_id: int, user_id: int) -> bool:
    """Claim an item. False if someone else already has."""
    with _lock, conn() as c:
        r = c.execute("SELECT user_id FROM claims WHERE item_id=?", (item_id,)).fetchone()
        if r:
            return r["user_id"] == user_id
        c.execute("INSERT INTO claims (item_id, user_id, claimed_at) VALUES (?,?,?)", (item_id, user_id, now()))
        return True


def get_claim(item_id: int) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM claims WHERE item_id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def remove_claim(item_id: int) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM claims WHERE item_id=?", (item_id,))


def get_item(item_id: int) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def all_items(user_id: int | None = None) -> list[dict]:
    """Every item, or one person's list when user_id is given."""
    q, args = "SELECT * FROM items", ()
    if user_id is not None:
        q, args = q + " WHERE user_id=?", (user_id,)
    with _lock, conn() as c:
        rows = c.execute(q + " ORDER BY purchased, priority DESC, id DESC", args).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- users

def count_unowned_items() -> int:
    with _lock, conn() as c:
        return c.execute("SELECT COUNT(*) FROM items WHERE user_id IS NULL").fetchone()[0]


def count_users() -> int:
    with _lock, conn() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def create_user(username: str, display_name: str, password_hash: str,
                email: str | None = None, birthday: str | None = None, invite_code: str | None = None,
                group_id: int | None = None) -> dict:
    """Create an account. The first account becomes the admin and takes over any list made before accounts existed.
    With invite_code, the invite is used up in the same step (so one code can't make two accounts)."""
    with _lock, conn() as c:
        first = c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        inviter, inv = None, None
        if invite_code:
            inv = c.execute("SELECT * FROM invites WHERE code=? AND used_by IS NULL AND expires_at>=?",
                            (invite_code, now())).fetchone()
            if not inv:
                raise ValueError("invite")
            inviter = inv["created_by"]
        cur = c.execute("INSERT INTO users (username, display_name, password_hash, is_admin, created_at, email, birthday, "
                        "invited_by) VALUES (?,?,?,?,?,?,?,?)",
                        (username, display_name, password_hash, int(first), now(), email, birthday, inviter))
        uid = cur.lastrowid
        if invite_code:
            c.execute("UPDATE invites SET used_by=?, used_at=? WHERE code=?", (uid, now(), invite_code))
            if inv["group_id"]:        # a group invite: join the group (everyone there sees each other)
                c.execute("INSERT OR IGNORE INTO group_members (group_id, user_id, joined_at) VALUES (?,?,?)",
                          (inv["group_id"], uid, now()))
            else:
                lo, hi = sorted((uid, inviter))
                c.execute("INSERT OR IGNORE INTO connections (a, b, created_at) VALUES (?,?,?)", (lo, hi, now()))
        if group_id:
            c.execute("INSERT OR IGNORE INTO group_members (group_id, user_id, joined_at) VALUES (?,?,?)",
                      (group_id, uid, now()))
        if first:
            c.execute("UPDATE items SET user_id=? WHERE user_id IS NULL", (uid,))
    return get_user(uid)


def get_user(user_id: int) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(r) if r else None


def user_by_name(username: str) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM users WHERE username=?", ((username or "").lower(),)).fetchone()
    return dict(r) if r else None


def users_by_email(email: str) -> list[dict]:
    with _lock, conn() as c:
        rows = c.execute("SELECT * FROM users WHERE LOWER(email)=?", ((email or "").strip().lower(),)).fetchall()
    return [dict(r) for r in rows]


def add_invite(code: str, user_id: int, expires_at: str, email: str | None = None, group_id: int | None = None) -> None:
    with _lock, conn() as c:
        c.execute("INSERT INTO invites (code, created_by, created_at, expires_at, email, group_id) VALUES (?,?,?,?,?,?)",
                  (code, user_id, now(), expires_at, email, group_id))


def get_invite(code: str) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM invites WHERE code=? AND used_by IS NULL AND expires_at>=?", (code, now())).fetchone()
    return dict(r) if r else None


def use_invite(code: str, user_id: int) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE invites SET used_by=?, used_at=? WHERE code=? AND used_by IS NULL", (user_id, now(), code))


def invite_valid(code: str) -> bool:
    with _lock, conn() as c:
        r = c.execute("SELECT 1 FROM invites WHERE code=? AND used_by IS NULL AND expires_at>=?", (code, now())).fetchone()
    return bool(r)


def user_invites(user_id: int) -> list[dict]:
    """Someone's invites that are still waiting to be used, plus the ones that were used."""
    with _lock, conn() as c:
        rows = c.execute("""SELECT i.code, i.created_at, i.expires_at, i.used_at, u.display_name AS used_by_name
                            FROM invites i LEFT JOIN users u ON u.id=i.used_by
                            WHERE i.created_by=? AND (i.used_by IS NOT NULL OR i.expires_at>=?)
                            ORDER BY i.created_at DESC""", (user_id, now())).fetchall()
    return [dict(r) for r in rows]


def delete_invite(code: str, user_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM invites WHERE code=? AND created_by=? AND used_by IS NULL",
                         (code, user_id)).rowcount > 0


def add_reset_request(user_id: int) -> bool:
    """Queue a request for the admin. One pending request per person; returns False if one is already waiting."""
    with _lock, conn() as c:
        if c.execute("SELECT 1 FROM reset_requests WHERE user_id=? AND status='pending'", (user_id,)).fetchone():
            return False
        c.execute("INSERT INTO reset_requests (user_id, requested_at) VALUES (?,?)", (user_id, now()))
        return True


def pending_reset_requests() -> list[dict]:
    with _lock, conn() as c:
        rows = c.execute("""SELECT r.id, r.requested_at, u.username, u.display_name, u.id AS user_id
                            FROM reset_requests r JOIN users u ON u.id=r.user_id
                            WHERE r.status='pending' ORDER BY r.requested_at""").fetchall()
    return [dict(r) for r in rows]


def get_reset_request(req_id: int) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM reset_requests WHERE id=?", (req_id,)).fetchone()
    return dict(r) if r else None


def close_reset_requests(user_id: int, status: str) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE reset_requests SET status=?, handled_at=? WHERE user_id=? AND status='pending'",
                  (status, now(), user_id))


def add_reset_token(token_hash: str, user_id: int, expires_at: str) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM reset_tokens WHERE expires_at < ?", (now(),))
        c.execute("INSERT INTO reset_tokens (token_hash, user_id, expires_at) VALUES (?,?,?)", (token_hash, user_id, expires_at))


def take_reset_token(token_hash: str) -> dict | None:
    """Use up a reset link: returns its user if the link is valid and unexpired, and deletes it either way."""
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM reset_tokens WHERE token_hash=?", (token_hash,)).fetchone()
        c.execute("DELETE FROM reset_tokens WHERE token_hash=?", (token_hash,))
    if not r or r["expires_at"] < now():
        return None
    return get_user(r["user_id"])


def peek_reset_token(token_hash: str) -> bool:
    with _lock, conn() as c:
        r = c.execute("SELECT expires_at FROM reset_tokens WHERE token_hash=?", (token_hash,)).fetchone()
    return bool(r and r["expires_at"] >= now())


# ---------------------------------------------------------------- connections

def connect(x: int, y: int) -> bool:
    """Connect two people (both ways). Clears any earlier removal between them. True if newly connected."""
    if x == y:
        return False
    lo, hi = sorted((x, y))
    with _lock, conn() as c:
        c.execute("DELETE FROM removals WHERE (a=? AND b=?) OR (a=? AND b=?)", (x, y, y, x))
        return c.execute("INSERT OR IGNORE INTO connections (a, b, created_at) VALUES (?,?,?)",
                         (lo, hi, now())).rowcount > 0


def disconnect(remover: int, other: int) -> bool:
    lo, hi = sorted((remover, other))
    with _lock, conn() as c:
        c.execute("INSERT OR IGNORE INTO removals (a, b) VALUES (?,?)", (remover, other))
        return c.execute("DELETE FROM connections WHERE a=? AND b=?", (lo, hi)).rowcount > 0


def connected(x: int, y: int) -> bool:
    lo, hi = sorted((x, y))
    with _lock, conn() as c:
        return bool(c.execute("SELECT 1 FROM connections WHERE a=? AND b=?", (lo, hi)).fetchone())


def removed_between(x: int, y: int) -> bool:
    with _lock, conn() as c:
        return bool(c.execute("SELECT 1 FROM removals WHERE (a=? AND b=?) OR (a=? AND b=?)", (x, y, y, x)).fetchone())


# ---------------------------------------------------------------- groups

def create_group(name: str, user_id: int, join_code: str) -> int:
    with _lock, conn() as c:
        gid = c.execute("INSERT INTO groups (name, created_by, join_code, created_at) VALUES (?,?,?,?)",
                        (name, user_id, join_code, now())).lastrowid
        c.execute("INSERT INTO group_members (group_id, user_id, joined_at) VALUES (?,?,?)", (gid, user_id, now()))
    return gid


def get_group(gid: int) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
    return dict(r) if r else None


def group_by_code(code: str) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM groups WHERE join_code=?", (code,)).fetchone()
    return dict(r) if r else None


def update_group(gid: int, fields: dict) -> None:
    sets = ",".join(f"{k}=?" for k in fields)
    with _lock, conn() as c:
        c.execute(f"UPDATE groups SET {sets} WHERE id=?", [*fields.values(), gid])


def delete_group(gid: int) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        c.execute("DELETE FROM invites WHERE group_id=? AND used_by IS NULL", (gid,))
        c.execute("DELETE FROM groups WHERE id=?", (gid,))


def add_member(gid: int, user_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("INSERT OR IGNORE INTO group_members (group_id, user_id, joined_at) VALUES (?,?,?)",
                         (gid, user_id, now())).rowcount > 0


def remove_member(gid: int, user_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM group_members WHERE group_id=? AND user_id=?", (gid, user_id)).rowcount > 0


def is_member(gid: int, user_id: int) -> bool:
    with _lock, conn() as c:
        return bool(c.execute("SELECT 1 FROM group_members WHERE group_id=? AND user_id=?", (gid, user_id)).fetchone())


def groups_of(user_id: int | None) -> list[dict]:
    """A person's groups (or every group when user_id is None), with member counts."""
    q = """SELECT g.*, (SELECT COUNT(*) FROM group_members m WHERE m.group_id=g.id) AS members
           FROM groups g {} ORDER BY LOWER(g.name)"""
    with _lock, conn() as c:
        if user_id is None:
            rows = c.execute(q.format("")).fetchall()
        else:
            rows = c.execute(q.format("JOIN group_members gm ON gm.group_id=g.id AND gm.user_id=?"), (user_id,)).fetchall()
    return [dict(r) for r in rows]


def group_members(gid: int) -> list[dict]:
    with _lock, conn() as c:
        rows = c.execute("""SELECT u.id, u.username, u.display_name,
                                   (SELECT COUNT(*) FROM items i WHERE i.user_id=u.id AND i.purchased=0) AS items
                            FROM users u JOIN group_members m ON m.user_id=u.id WHERE m.group_id=?
                            ORDER BY LOWER(u.display_name)""", (gid,)).fetchall()
    return [dict(r) for r in rows]


def shares_group(x: int, y: int) -> bool:
    with _lock, conn() as c:
        return bool(c.execute("""SELECT 1 FROM group_members a JOIN group_members b ON a.group_id=b.group_id
                                 WHERE a.user_id=? AND b.user_id=?""", (x, y)).fetchone())


def people_of(user_id: int) -> list[dict]:
    """Everyone connected to this person, with how many open items they have."""
    with _lock, conn() as c:
        rows = c.execute("""SELECT u.username, u.display_name,
                                   (SELECT COUNT(*) FROM items i WHERE i.user_id=u.id AND i.purchased=0) AS items
                            FROM users u JOIN connections k ON (k.a=? AND k.b=u.id) OR (k.b=? AND k.a=u.id)
                            ORDER BY LOWER(u.display_name)""", (user_id, user_id)).fetchall()
    return [dict(r) for r in rows]


def users_with_email(email: str) -> list[dict]:
    return users_by_email(email)


def list_users() -> list[dict]:
    """Directory for the landing page: everyone with how many open items they have."""
    with _lock, conn() as c:
        rows = c.execute("""SELECT u.username, u.display_name,
                                   (SELECT COUNT(*) FROM items i WHERE i.user_id=u.id AND i.purchased=0) AS items
                            FROM users u ORDER BY LOWER(u.display_name)""").fetchall()
    return [dict(r) for r in rows]


def update_user(user_id: int, fields: dict) -> None:
    sets = ",".join(f"{k}=?" for k in fields)
    with _lock, conn() as c:
        c.execute(f"UPDATE users SET {sets} WHERE id=?", [*fields.values(), user_id])


def delete_user(user_id: int) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM claims WHERE user_id=? OR item_id IN (SELECT id FROM items WHERE user_id=?)", (user_id, user_id))
        c.execute("DELETE FROM items WHERE user_id=?", (user_id,))
        c.execute("DELETE FROM users WHERE id=?", (user_id,))


def add_session(token_hash: str, user_id: int) -> None:
    with _lock, conn() as c:
        c.execute("INSERT INTO sessions (token_hash, user_id, created_at) VALUES (?,?,?)", (token_hash, user_id, now()))


def session_user(token_hash: str) -> dict | None:
    with _lock, conn() as c:
        r = c.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?",
                      (token_hash,)).fetchone()
    return dict(r) if r else None


def delete_session(token_hash: str) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))


def delete_user_sessions(user_id: int, keep: str | None = None) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM sessions WHERE user_id=? AND token_hash IS NOT ?", (user_id, keep))


def add_price(item_id: int, price: float, list_price: float | None) -> None:
    with _lock, conn() as c:
        c.execute(
            "INSERT INTO price_history (item_id, price, list_price, checked_at) VALUES (?,?,?,?)",
            (item_id, price, list_price, now()),
        )


def history(item_id: int, days: int = 120) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with _lock, conn() as c:
        rows = c.execute(
            "SELECT price, list_price, checked_at FROM price_history WHERE item_id=? AND checked_at>=? ORDER BY checked_at",
            (item_id, since),
        ).fetchall()
    return [dict(r) for r in rows]


def sale_info(item: dict, hist: list[dict] | None = None) -> dict:
    """Decide whether an item is on sale.

    On sale if either:
      * the store itself shows a higher "was"/list price, or
      * the current price is SALE_DROP_PERCENT% or more below its usual price
        (the median of the last 60 days of checks, needs at least 2 earlier checks).
    """
    price = item.get("price")
    hist = hist if hist is not None else history(item["id"], 60)
    out = {"on_sale": False, "was_price": None, "percent_off": 0, "reason": None,
           "lowest_price": min([h["price"] for h in hist], default=price)}
    if not price:
        return out
    lp = item.get("list_price")
    if lp and lp > price * 1.01:
        out.update(on_sale=True, was_price=lp, reason="store")
    else:
        earlier = [h["price"] for h in hist[:-1]] if len(hist) > 1 else []
        if len(earlier) >= 2:
            usual = statistics.median(earlier)
            if price <= usual * (1 - SALE_DROP_PCT / 100):
                out.update(on_sale=True, was_price=round(usual, 2), reason="drop")
    if out["on_sale"]:
        out["percent_off"] = round((1 - price / out["was_price"]) * 100)
    return out
