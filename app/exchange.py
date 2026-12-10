"""White elephant gift exchanges, played inside a group.

Two ways to play:
  room   - everyone is together with real wrapped gifts; the app keeps turn order, who holds what,
           steal counts and locks. Whoever opens a gift can type what it was.
  online - each player adds a gift in the app (link, picture, a teaser). Gifts stay hidden until
           someone opens them, and who brought each one is shown only when the game ends.

Rules: players go in a random order. On your move you open a new gift or steal an opened one.
If yours gets stolen, you move next (open or steal), but you can't steal straight back the gift
just taken from you. A gift locks after `max_steals` steals. After everyone has gone, the first
player may swap once (`final_swap`). The host (whoever made it, or the admin) can act for anyone
and undo moves.
"""
from __future__ import annotations

import json
import random

from . import db


class GameError(Exception):
    pass


MODES = ("room", "online")
_EX_FIELDS = ("status", "play_order", "turn", "actor_id", "blocked_user", "blocked_gift", "log")
_GIFT_FIELDS = ("id", "giver_id", "number", "teaser", "title", "image", "url", "price", "opened", "holder_id", "steals")


# ---------------------------------------------------------------- storage helpers

def _row(c, eid: int) -> dict:
    r = c.execute("SELECT * FROM exchanges WHERE id=?", (eid,)).fetchone()
    if not r:
        raise GameError("That gift exchange doesn't exist anymore.")
    return dict(r)


def _gifts(c, eid: int) -> list[dict]:
    return [dict(r) for r in c.execute("SELECT * FROM exchange_gifts WHERE exchange_id=? ORDER BY number, id", (eid,))]


def _players(c, eid: int) -> list[int]:
    return [r[0] for r in c.execute("SELECT user_id FROM exchange_players WHERE exchange_id=?", (eid,))]


def _names(ids) -> dict[int, str]:
    out = {}
    for i in set(x for x in ids if x):
        u = db.get_user(i)
        out[i] = u["display_name"] if u else "Someone"
    return out


def _can_see(user: dict, ex: dict) -> None:
    if not (user["is_admin"] or db.is_member(ex["group_id"], user["id"])):
        raise GameError("That gift exchange doesn't exist or you're not in its group.")


def _is_host(user: dict, ex: dict) -> bool:
    return bool(user["is_admin"] or ex["created_by"] == user["id"])


def _host(user: dict, ex: dict) -> None:
    if not _is_host(user, ex):
        raise GameError("Only the host (whoever started this exchange) can do that.")


def _gift_name(g: dict) -> str:
    return g["title"] or f"Gift {g['number']}"


# ---------------------------------------------------------------- set up

def _settings(body: dict) -> dict:
    out = {}
    if "name" in body:
        name = (body["name"] or "").strip()[:60]
        if not name:
            raise GameError("Give the exchange a name, like “Christmas white elephant”.")
        out["name"] = name
    if "mode" in body:
        if body["mode"] not in MODES:
            raise GameError("Pick in person or online.")
        out["mode"] = body["mode"]
    if "price_limit" in body:
        p = body["price_limit"]
        out["price_limit"] = round(float(p), 2) if p not in (None, "") and float(p) > 0 else None
    if "max_steals" in body:
        out["max_steals"] = max(0, min(20, int(body["max_steals"] or 0)))
    if "final_swap" in body:
        out["final_swap"] = 1 if body["final_swap"] else 0
    return out


def create(user: dict, group_id: int, body: dict) -> int:
    g = db.get_group(group_id)
    if not g or not (user["is_admin"] or db.is_member(group_id, user["id"])):
        raise GameError("That group doesn't exist or you're not in it.")
    s = {"name": "White elephant", "mode": "room", "price_limit": None, "max_steals": 3, "final_swap": 1,
         **_settings({"name": "White elephant", "mode": "room", **body})}
    with db._lock, db.conn() as c:
        eid = c.execute("""INSERT INTO exchanges (group_id, name, mode, price_limit, max_steals, final_swap,
                           created_by, created_at) VALUES (?,?,?,?,?,?,?,?)""",
                        (group_id, s["name"], s["mode"], s["price_limit"], s["max_steals"], s["final_swap"],
                         user["id"], db.now())).lastrowid
        if db.is_member(group_id, user["id"]):
            c.execute("INSERT OR IGNORE INTO exchange_players VALUES (?,?)", (eid, user["id"]))
    return eid


def update(user: dict, eid: int, body: dict) -> None:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex); _host(user, ex)
        s = _settings(body)
        if ex["status"] != "setup":
            s = {k: v for k, v in s.items() if k == "name"}   # rules are fixed once the game starts
        if "mode" in s and s["mode"] != ex["mode"]:
            c.execute("DELETE FROM exchange_gifts WHERE exchange_id=?", (eid,))
        if s:
            c.execute(f"UPDATE exchanges SET {', '.join(k + '=?' for k in s)} WHERE id=?", [*s.values(), eid])


def delete(user: dict, eid: int) -> None:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex); _host(user, ex)
        c.execute("DELETE FROM exchanges WHERE id=?", (eid,))


def set_playing(user: dict, eid: int, username: str | None, playing: bool) -> None:
    """Join or leave (yourself), or as host add/remove someone from the group."""
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        target = user
        if username and username != user["username"]:
            _host(user, ex)
            r = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            target = dict(r) if r else None
        if not target or not db.is_member(ex["group_id"], target["id"]):
            raise GameError("Only people in the group can play.")
        if ex["status"] != "setup":
            raise GameError("The game has already started.")
        if playing:
            c.execute("INSERT OR IGNORE INTO exchange_players VALUES (?,?)", (eid, target["id"]))
        else:
            c.execute("DELETE FROM exchange_players WHERE exchange_id=? AND user_id=?", (eid, target["id"]))
            c.execute("DELETE FROM exchange_gifts WHERE exchange_id=? AND giver_id=?", (eid, target["id"]))


def save_gift(user: dict, eid: int, body: dict) -> None:
    """Online games: add or change your own gift before the game starts."""
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        if ex["mode"] != "online":
            raise GameError("In-person games use real gifts, so there's nothing to add here.")
        if ex["status"] != "setup":
            raise GameError("The game has started, so gifts can't be changed now.")
        if user["id"] not in _players(c, eid):
            c.execute("INSERT OR IGNORE INTO exchange_players VALUES (?,?)", (eid, user["id"]))
        title = (body.get("title") or "").strip()[:120]
        if not title:
            raise GameError("Give your gift a name (only shown once it's opened).")
        fields = {"title": title, "teaser": (body.get("teaser") or "").strip()[:140] or None,
                  "image": (body.get("image") or "").strip()[:800] or None,
                  "url": (body.get("url") or "").strip()[:800] or None,
                  "price": body.get("price") if isinstance(body.get("price"), (int, float)) else None}
        have = c.execute("SELECT id FROM exchange_gifts WHERE exchange_id=? AND giver_id=?", (eid, user["id"])).fetchone()
        if have:
            c.execute(f"UPDATE exchange_gifts SET {', '.join(k + '=?' for k in fields)} WHERE id=?",
                      [*fields.values(), have[0]])
        else:
            c.execute(f"INSERT INTO exchange_gifts (exchange_id, giver_id, {', '.join(fields)}) VALUES (?,?,{','.join('?' * len(fields))})",
                      [eid, user["id"], *fields.values()])


def remove_gift(user: dict, eid: int) -> None:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        if ex["status"] != "setup":
            raise GameError("The game has started, so gifts can't be changed now.")
        c.execute("DELETE FROM exchange_gifts WHERE exchange_id=? AND giver_id=?", (eid, user["id"]))


def rename_gift(user: dict, eid: int, gift_id: int, title: str) -> None:
    """In-person games: say what a gift turned out to be (whoever holds it, or the host)."""
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        g = c.execute("SELECT * FROM exchange_gifts WHERE id=? AND exchange_id=?", (gift_id, eid)).fetchone()
        if not g or not g["opened"]:
            raise GameError("That gift hasn't been opened.")
        if ex["mode"] != "room":
            raise GameError("Online gifts are named by whoever brought them.")
        if g["holder_id"] != user["id"] and not _is_host(user, ex):
            raise GameError("Only whoever has the gift (or the host) can name it.")
        c.execute("UPDATE exchange_gifts SET title=? WHERE id=?", ((title or "").strip()[:120] or None, gift_id))


# ---------------------------------------------------------------- playing

def _snapshot(c, ex: dict) -> None:
    hist = json.loads(ex["history"] or "[]")
    hist.append({"ex": {k: ex[k] for k in _EX_FIELDS},
                 "gifts": [{k: g[k] for k in _GIFT_FIELDS} for g in _gifts(c, ex["id"])]})
    c.execute("UPDATE exchanges SET history=? WHERE id=?", (json.dumps(hist[-40:]), ex["id"]))


def _log(c, ex: dict, text: str) -> None:
    log = json.loads(ex["log"] or "[]")
    log.append(text)
    c.execute("UPDATE exchanges SET log=? WHERE id=?", (json.dumps(log), ex["id"]))


def start(user: dict, eid: int) -> None:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex); _host(user, ex)
        if ex["status"] != "setup":
            raise GameError("The game has already started.")
        players = _players(c, eid)
        if len(players) < 2:
            raise GameError("You need at least 2 players.")
        gifts = _gifts(c, eid)
        if ex["mode"] == "online":
            have = {g["giver_id"] for g in gifts}
            missing = [p for p in players if p not in have]
            if missing:
                raise GameError("Still waiting on a gift from " + ", ".join(_names(missing).values()) + ".")
            nums = list(range(1, len(gifts) + 1)); random.shuffle(nums)
            for g, n in zip(gifts, nums):
                c.execute("UPDATE exchange_gifts SET number=? WHERE id=?", (n, g["id"]))
        _snapshot(c, ex)
        order = players[:]; random.shuffle(order)
        c.execute("UPDATE exchanges SET status='playing', play_order=?, turn=0, actor_id=?, blocked_user=NULL, blocked_gift=NULL WHERE id=?",
                  (json.dumps(order), order[0], eid))
        ex = _row(c, eid)
        _log(c, ex, "The game started. " + " → ".join(_names(order)[p] for p in order))


def _check_actor(user: dict, ex: dict, as_user: int | None) -> int:
    if ex["status"] not in ("playing", "final"):
        raise GameError("The game isn't being played right now.")
    if user["id"] != ex["actor_id"] and not _is_host(user, ex):
        raise GameError("It's not your turn.")
    if as_user and as_user != ex["actor_id"]:
        raise GameError("The turn moved on. Take another look.")
    return ex["actor_id"]


def _after_open(c, ex: dict) -> None:
    order = json.loads(ex["play_order"])
    turn = ex["turn"] + 1
    if turn < len(order):
        c.execute("UPDATE exchanges SET turn=?, actor_id=?, blocked_user=NULL, blocked_gift=NULL WHERE id=?",
                  (turn, order[turn], ex["id"]))
    elif ex["final_swap"] and len(order) > 1:
        c.execute("UPDATE exchanges SET turn=?, status='final', actor_id=?, blocked_user=NULL, blocked_gift=NULL WHERE id=?",
                  (turn, order[0], ex["id"]))
    else:
        c.execute("UPDATE exchanges SET turn=?, status='done', actor_id=NULL WHERE id=?", (turn, ex["id"]))


def open_gift(user: dict, eid: int, gift_id: int | None = None, title: str = "", as_user: int | None = None) -> None:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        actor = _check_actor(user, ex, as_user)
        if ex["status"] != "playing":
            raise GameError("Everyone has opened a gift. It's time for the last swap.")
        names = _names([actor])
        if ex["mode"] == "room":
            _snapshot(c, ex)
            n = ex["turn"] + 1
            gid = c.execute("""INSERT INTO exchange_gifts (exchange_id, number, title, opened, holder_id)
                               VALUES (?,?,?,1,?)""", (eid, n, (title or "").strip()[:120] or None, actor)).lastrowid
            g = dict(c.execute("SELECT * FROM exchange_gifts WHERE id=?", (gid,)).fetchone())
        else:
            unopened = [g for g in _gifts(c, eid) if not g["opened"]]
            g = next((x for x in unopened if x["id"] == gift_id), None)
            if not g:
                raise GameError("Pick a wrapped gift to open.")
            if g["giver_id"] == actor and any(x["giver_id"] != actor for x in unopened):
                raise GameError("That's the gift you brought. Pick a different one.")
            _snapshot(c, ex)
            c.execute("UPDATE exchange_gifts SET opened=1, holder_id=? WHERE id=?", (actor, g["id"]))
        _log(c, ex, f"{names[actor]} opened {_gift_name(g)}." if ex["mode"] == "online" or g["title"]
                    else f"{names[actor]} opened Gift {g['number']}.")
        _after_open(c, _row(c, eid))


def steal(user: dict, eid: int, gift_id: int, as_user: int | None = None) -> None:
    """During play: take an opened gift. In the final round: the first player's swap."""
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        actor = _check_actor(user, ex, as_user)
        g = c.execute("SELECT * FROM exchange_gifts WHERE id=? AND exchange_id=?", (gift_id, eid)).fetchone()
        if not g or not g["opened"] or not g["holder_id"]:
            raise GameError("That gift hasn't been opened yet.")
        g = dict(g)
        if g["holder_id"] == actor:
            raise GameError("That one's already yours.")
        if ex["max_steals"] and g["steals"] >= ex["max_steals"]:
            raise GameError(f"{_gift_name(g)} is locked. It's been stolen {ex['max_steals']} times.")
        if ex["status"] == "playing" and ex["blocked_user"] == actor and ex["blocked_gift"] == g["id"]:
            raise GameError("No stealing straight back. Pick another gift or open a new one.")
        victim = g["holder_id"]
        names = _names([actor, victim])
        _snapshot(c, ex)
        steals = g["steals"] + 1
        lock_note = " It's locked now." if ex["max_steals"] and steals >= ex["max_steals"] else ""
        if ex["status"] == "final":
            mine = c.execute("SELECT * FROM exchange_gifts WHERE exchange_id=? AND holder_id=?", (eid, actor)).fetchone()
            c.execute("UPDATE exchange_gifts SET holder_id=?, steals=? WHERE id=?", (actor, steals, g["id"]))
            if mine:
                c.execute("UPDATE exchange_gifts SET holder_id=? WHERE id=?", (victim, mine["id"]))
            _log(c, ex, f"{names[actor]} swapped with {names[victim]} and took {_gift_name(g)}"
                        + (f", giving them {_gift_name(dict(mine))}." if mine else "."))
            c.execute("UPDATE exchanges SET status='done', actor_id=NULL WHERE id=?", (eid,))
            return
        c.execute("UPDATE exchange_gifts SET holder_id=?, steals=? WHERE id=?", (actor, steals, g["id"]))
        c.execute("UPDATE exchanges SET actor_id=?, blocked_user=?, blocked_gift=? WHERE id=?", (victim, victim, g["id"], eid))
        _log(c, _row(c, eid), f"{names[actor]} stole {_gift_name(g)} from {names[victim]}.{lock_note}")


def keep(user: dict, eid: int, as_user: int | None = None) -> None:
    """Final round: the first player keeps what they have."""
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        actor = _check_actor(user, ex, as_user)
        if ex["status"] != "final":
            raise GameError("You can only keep your gift at the end.")
        _snapshot(c, ex)
        c.execute("UPDATE exchanges SET status='done', actor_id=NULL WHERE id=?", (eid,))
        _log(c, ex, f"{_names([actor])[actor]} kept their gift. That's the game!")


def undo(user: dict, eid: int) -> None:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex); _host(user, ex)
        hist = json.loads(ex["history"] or "[]")
        if not hist:
            raise GameError("There's nothing to undo.")
        snap = hist.pop()
        c.execute(f"UPDATE exchanges SET {', '.join(k + '=?' for k in _EX_FIELDS)}, history=? WHERE id=?",
                  [*(snap["ex"][k] for k in _EX_FIELDS), json.dumps(hist), eid])
        c.execute("DELETE FROM exchange_gifts WHERE exchange_id=?", (eid,))
        for g in snap["gifts"]:
            c.execute(f"INSERT INTO exchange_gifts (exchange_id, {', '.join(_GIFT_FIELDS)}) VALUES (?,{','.join('?' * len(_GIFT_FIELDS))})",
                      [eid, *(g[k] for k in _GIFT_FIELDS)])


# ---------------------------------------------------------------- reading

def list_for_group(user: dict, group_id: int) -> list[dict]:
    with db._lock, db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM exchanges WHERE group_id=? ORDER BY id DESC", (group_id,))]
    return [_summary(r) for r in rows]


def active_for(user: dict) -> list[dict]:
    """Exchanges in your groups that haven't finished (plus ones that ended in the last week)."""
    groups = {g["id"]: g["name"] for g in db.groups_of(user["id"])}
    if not groups:
        return []
    with db._lock, db.conn() as c:
        q = f"SELECT * FROM exchanges WHERE group_id IN ({','.join('?' * len(groups))}) ORDER BY id DESC"
        rows = [dict(r) for r in c.execute(q, list(groups))]
    recent = _days_ago(14)
    return [{**_summary(r), "group": groups[r["group_id"]]} for r in rows
            if r["status"] != "done" or r["created_at"] >= recent]


def _days_ago(n: int) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat(timespec="seconds")


def _summary(r: dict) -> dict:
    return {"id": r["id"], "name": r["name"], "mode": r["mode"], "status": r["status"], "price_limit": r["price_limit"]}


def view(user: dict, eid: int) -> dict:
    with db._lock, db.conn() as c:
        ex = _row(c, eid)
        _can_see(user, ex)
        players = _players(c, eid)
        gifts = _gifts(c, eid)
    group = db.get_group(ex["group_id"])
    order = json.loads(ex["play_order"]) if ex["play_order"] else []
    names = _names(players + order + [g["giver_id"] for g in gifts] + [g["holder_id"] for g in gifts] + [ex["created_by"]])
    done = ex["status"] == "done"
    members = db.group_members(ex["group_id"])
    host = _is_host(user, ex)

    def gift_out(g: dict) -> dict:
        mine = g["giver_id"] == user["id"]
        show = g["opened"] or mine
        out = {"id": g["id"], "number": g["number"], "opened": bool(g["opened"]), "teaser": g["teaser"],
               "mine": mine, "steals": g["steals"],
               "locked": bool(ex["max_steals"] and g["steals"] >= ex["max_steals"]),
               "holder": g["holder_id"] and {"id": g["holder_id"], "name": names.get(g["holder_id"])}}
        if show:
            out.update({"title": g["title"], "image": g["image"], "url": g["url"]})
            if mine:
                out["price"] = g["price"]
        if done and g["giver_id"]:
            out["from"] = names.get(g["giver_id"])
        return out

    if ex["mode"] == "online" and ex["status"] == "setup":
        # before the game: others only see that a gift is in, not what it is
        shown = [gift_out(g) for g in gifts if g["giver_id"] == user["id"]]
    else:
        shown = [gift_out(g) for g in gifts]
    can_act = ex["status"] in ("playing", "final") and (user["id"] == ex["actor_id"] or host)
    return {
        "id": ex["id"], "name": ex["name"], "mode": ex["mode"], "status": ex["status"],
        "price_limit": ex["price_limit"], "max_steals": ex["max_steals"], "final_swap": bool(ex["final_swap"]),
        "group": {"id": group["id"], "name": group["name"]} if group else None,
        "host": names.get(ex["created_by"]), "is_host": host, "me": user["id"],
        "players": [{"id": p, "name": names[p], "username": (db.get_user(p) or {}).get("username"), "has_gift": any(g["giver_id"] == p for g in gifts)}
                    for p in sorted(players, key=lambda p: names[p].lower())],
        "joined": user["id"] in players,
        "not_playing": [{"username": m["username"], "name": m["display_name"]} for m in members if m["id"] not in players],
        "order": [{"id": p, "name": names[p]} for p in order],
        "turn": ex["turn"], "actor": ex["actor_id"] and {"id": ex["actor_id"], "name": names.get(ex["actor_id"])},
        "blocked_gift": ex["blocked_gift"] if ex["blocked_user"] == ex["actor_id"] else None,
        "can_act": can_act, "can_undo": host and bool(json.loads(ex["history"] or "[]")),
        "gifts": shown, "log": json.loads(ex["log"] or "[]")[::-1],
    }
