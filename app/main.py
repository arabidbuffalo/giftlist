from __future__ import annotations

import json
from typing import List
from urllib.parse import urlparse
import logging
import os
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import accounts, amazon_import, db, exchange, mailer, scraper, service

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("giftlist")

REFRESH_HOURS = float(os.environ.get("REFRESH_HOURS", "12"))
SITE_TITLE = os.environ.get("SITE_TITLE") or "Wishlists"  # heading on the landing page
HERE = os.path.dirname(__file__)

scheduler = BackgroundScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    os.makedirs(service.IMG_DIR, exist_ok=True)
    if REFRESH_HOURS > 0:
        scheduler.add_job(service.refresh_all, "interval", hours=REFRESH_HOURS, jitter=900,
                          id="refresh", max_instances=1, coalesce=True)
        scheduler.start()
        log.info("price refresh every %s hours", REFRESH_HOURS)
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Gift List", lifespan=lifespan)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    log.exception("unhandled error on %s", request.url.path)
    msg = str(exc)
    if "readonly database" in msg or isinstance(exc, PermissionError):
        msg = "The app can't write to its data folder. Check that the folder's owner matches the user: line in your compose file."
    return JSONResponse({"detail": f"Something went wrong: {msg}"}, status_code=500)


# ---------------------------------------------------------------- accounts

def current_user(request: Request) -> dict | None:
    return accounts.user_for_token(request.cookies.get(accounts.COOKIE))


def require_user(request: Request, allow_temp: bool = False) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(401, "Sign in first")
    if user.get("must_change_password") and not allow_temp:
        raise HTTPException(403, "Choose a new password first.")
    return user


def _set_session(response: Response, request: Request, user_id: int) -> None:
    response.set_cookie(accounts.COOKIE, accounts.start_session(user_id), max_age=60 * 60 * 24 * 365,
                        httponly=True, samesite="lax", secure=request.url.scheme == "https")


def _client(request: Request) -> str:
    return request.client.host if request.client else "?"


class SignUp(BaseModel):
    username: str
    display_name: str = ""
    password: str
    email: str = ""
    birthday: str = ""
    invite: str = ""
    group: str = ""     # a group's share-link code


class Profile(BaseModel):
    display_name: str | None = None
    email: str | None = None
    birthday: str | None = None


class Forgot(BaseModel):
    who: str


class Reset(BaseModel):
    token: str
    password: str


class Login(BaseModel):
    username: str
    password: str


class PasswordChange(BaseModel):
    current: str
    new: str


@app.post("/api/signup")
def signup(body: SignUp, request: Request, response: Response):
    key = "signup:" + _client(request)
    if accounts.too_many_attempts(key):
        raise HTTPException(429, "Too many tries. Wait a few minutes and try again.")
    try:
        user = accounts.create_account(body.username, body.display_name, body.password, body.email, body.birthday,
                                       body.invite, body.group)
    except accounts.AccountError as e:
        accounts.record_failure(key)
        raise HTTPException(400, str(e))
    _set_session(response, request, user["id"])
    return {"user": accounts.public(user)}


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    key = "login:" + _client(request)
    if accounts.too_many_attempts(key):
        raise HTTPException(429, "Too many wrong tries. Wait a few minutes and try again.")
    user = accounts.authenticate(body.username, body.password)
    if not user:
        accounts.record_failure(key)
        raise HTTPException(401, "Wrong username or password")
    _set_session(response, request, user["id"])
    return {"user": accounts.public(user)}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    accounts.end_session(request.cookies.get(accounts.COOKIE))
    response.delete_cookie(accounts.COOKIE)
    return {"ok": True}


@app.post("/api/account/password")
def change_password(body: PasswordChange, request: Request):
    user = require_user(request, allow_temp=True)
    try:
        accounts.change_password(user, body.current, body.new, keep_token=request.cookies.get(accounts.COOKIE))
    except accounts.AccountError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.patch("/api/account")
def update_account(body: Profile, request: Request):
    user = require_user(request)
    try:
        user = accounts.update_profile(user, body.display_name, body.email, body.birthday)
    except accounts.AccountError as e:
        raise HTTPException(400, str(e))
    return {"user": accounts.public(user)}


@app.get("/api/invites")
def my_invites(request: Request):
    return accounts.list_invites(require_user(request))


@app.post("/api/invites")
def new_invite(request: Request, list: str | None = None):
    user = list_owner_for(require_user(request), list)
    try:
        return accounts.create_invite(user)
    except accounts.AccountError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/invites/{code}")
def cancel_invite(code: str, request: Request, list: str | None = None):
    if not accounts.cancel_invite(list_owner_for(require_user(request), list), code):
        raise HTTPException(404, "That invite isn't yours or was already used.")
    return {"ok": True}


@app.get("/api/invites/check/{code}")
def check_invite(code: str, request: Request):
    key = "invite:" + _client(request)
    if accounts.too_many_attempts(key):
        raise HTTPException(429, "Too many tries. Wait a few minutes.")
    inv = db.get_invite(accounts.normalize_code(code))
    if not inv:
        accounts.record_failure(key)   # stops guessing codes
        return {"valid": False}
    sender = db.get_user(inv["created_by"])
    return {"valid": True, "from": sender["display_name"] if sender else None, "email": inv.get("email")}


@app.post("/api/password/forgot")
def forgot_password(body: Forgot, request: Request):
    key = "forgot:" + _client(request)
    if accounts.too_many_attempts(key):
        raise HTTPException(429, "Too many requests. Wait a few minutes and try again.")
    accounts.record_failure(key)  # counts every request, so this can't be used to spam someone's inbox
    try:
        accounts.request_reset(body.who)
    except accounts.AccountError as e:
        raise HTTPException(503, str(e))
    msg = "Your request was sent to the site admin, who can give you a temporary password."
    if mailer.enabled():
        msg += " If your account has an email address, a reset link is also on its way."
    return {"ok": True, "message": msg}


def require_admin(request: Request) -> dict:
    user = require_user(request)
    if not user["is_admin"]:
        raise HTTPException(403, "Only the site admin can do that.")
    return user


@app.get("/api/admin/reset-requests")
def reset_requests(request: Request):
    require_admin(request)
    return db.pending_reset_requests()


@app.post("/api/admin/reset-requests/{req_id}/grant")
def grant_reset(req_id: int, request: Request):
    admin = require_admin(request)
    req = db.get_reset_request(req_id)
    if not req:
        raise HTTPException(404, "That request is gone.")
    user, pw = accounts.grant_reset(admin, req["user_id"])
    return {"username": user["username"], "display_name": user["display_name"], "temp_password": pw}


@app.post("/api/admin/reset-requests/{req_id}/dismiss")
def dismiss_reset(req_id: int, request: Request):
    admin = require_admin(request)
    req = db.get_reset_request(req_id)
    if not req:
        raise HTTPException(404, "That request is gone.")
    accounts.dismiss_reset(admin, req["user_id"])
    return {"ok": True}


@app.get("/api/password/reset/{token}")
def reset_link_status(token: str):
    return {"valid": accounts.reset_link_valid(token)}


@app.post("/api/password/reset")
def reset_password(body: Reset, request: Request, response: Response):
    try:
        user = accounts.finish_reset(body.token, body.password)
    except accounts.AccountError as e:
        raise HTTPException(400, str(e))
    _set_session(response, request, user["id"])
    return {"user": accounts.public(user)}


@app.get("/api/me")
def me(request: Request):
    return {"user": accounts.public(current_user(request)), "title": SITE_TITLE, "effect": accounts.effect_for(None),
            "signup": accounts.signup_state(), "email_reset": mailer.enabled(), "refresh_hours": REFRESH_HOURS}


@app.get("/api/users")
def users(request: Request):
    """Lists on the front page: your people (the admin sees everyone). Guests get none; links still work."""
    viewer = current_user(request)
    if not viewer:
        return []
    mine = accounts.visible_people(viewer)
    if viewer["is_admin"]:                       # the admin sees everyone; tag the rest as "everyone else"
        known = {p["username"] for p in mine}
        mine += [{**u, "via": []} for u in db.list_users() if u["username"] not in known and u["username"] != viewer["username"]]
        mine.sort(key=lambda p: p["display_name"].lower())
    return mine


# ---------------------------------------------------------------- groups

class GroupName(BaseModel):
    name: str


class GroupInvite(BaseModel):
    email: str = ""
    username: str = ""      # admin: add an existing account


class GroupCode(BaseModel):
    code: str


def _group_call(fn, *args):
    try:
        return fn(*args)
    except accounts.AccountError as e:
        raise HTTPException(400, str(e))


@app.get("/api/groups")
def my_groups(request: Request):
    user = require_user(request)
    gs = db.groups_of(None if user["is_admin"] else user["id"])
    return [{"id": g["id"], "name": g["name"], "members": g["members"], "is_member": db.is_member(g["id"], user["id"])}
            for g in gs]


@app.post("/api/groups")
def new_group(body: GroupName, request: Request):
    return _group_call(accounts.create_group, require_user(request), body.name)


@app.get("/api/groups/{gid}")
def get_group(gid: int, request: Request):
    return _group_call(accounts.group_view, require_user(request), gid)


@app.patch("/api/groups/{gid}")
def rename_group(gid: int, body: GroupName, request: Request):
    user = require_user(request)
    _group_call(accounts.rename_group, user, gid, body.name)
    return accounts.group_view(user, gid)


@app.delete("/api/groups/{gid}")
def delete_group(gid: int, request: Request):
    _group_call(accounts.delete_group, require_user(request), gid)
    return {"ok": True}


@app.post("/api/groups/{gid}/invite")
def invite_to_group(gid: int, body: GroupInvite, request: Request):
    user = require_user(request)
    if body.username:
        return _group_call(accounts.admin_add_to_group, user, gid, body.username)
    key = "people:" + _client(request)
    if accounts.too_many_attempts(key) and not user["is_admin"]:
        raise HTTPException(429, "Too many tries. Wait a few minutes.")
    accounts.record_failure(key)
    return _group_call(accounts.invite_to_group, user, gid, body.email)


@app.post("/api/groups/{gid}/reset-link")
def reset_group_link(gid: int, request: Request):
    user = require_user(request)
    _group_call(accounts.reset_group_link, user, gid)
    return accounts.group_view(user, gid)


@app.post("/api/groups/{gid}/leave")
def leave_group(gid: int, request: Request):
    _group_call(accounts.leave_group, require_user(request), gid)
    return {"ok": True}


@app.delete("/api/groups/{gid}/members/{username}")
def remove_from_group(gid: int, username: str, request: Request):
    user = require_user(request)
    _group_call(accounts.remove_from_group, user, gid, username)
    return accounts.group_view(user, gid)


@app.post("/api/groups/join")
def join_group(body: GroupCode, request: Request):
    g = accounts.join_group(require_user(request), body.code)
    if not g:
        raise HTTPException(400, "That group link doesn't work anymore. Ask for a new one.")
    return {"id": g["id"], "name": g["name"]}


@app.get("/api/groups/link/{code}")
def group_link_info(code: str, request: Request):
    key = "invite:" + _client(request)
    if accounts.too_many_attempts(key):
        raise HTTPException(429, "Too many tries. Wait a few minutes.")
    g = accounts.group_by_link(code)
    if not g:
        accounts.record_failure(key)
        return {"valid": False}
    return {"valid": True, "name": g["name"], "members": len(db.group_members(g["id"]))}


# ---------------------------------------------------------------- white elephant

def _game(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except exchange.GameError as e:
        raise HTTPException(400, str(e))
    except (TypeError, ValueError):
        raise HTTPException(400, "Something in that wasn't filled in right.")


class GameMove(BaseModel):
    gift_id: int | None = None
    title: str = ""
    as_user: int | None = None      # whose move the screen showed (stops double taps acting twice)


class GiftIn(BaseModel):
    title: str = ""
    teaser: str = ""
    url: str = ""
    image: str = ""
    price: float | None = None


class Playing(BaseModel):
    username: str | None = None
    playing: bool = True


class LinkIn(BaseModel):
    url: str


@app.get("/api/exchanges")
def my_exchanges(request: Request):
    return exchange.active_for(require_user(request))


@app.get("/api/groups/{gid}/exchanges")
def group_exchanges(gid: int, request: Request):
    user = require_user(request)
    _group_call(accounts.group_view, user, gid)        # must be able to see the group
    return exchange.list_for_group(user, gid)


@app.post("/api/groups/{gid}/exchanges")
def new_exchange(gid: int, body: dict, request: Request):
    user = require_user(request)
    eid = _game(exchange.create, user, gid, body)
    return exchange.view(user, eid)


@app.get("/api/exchanges/{eid}")
def get_exchange(eid: int, request: Request):
    return _game(exchange.view, require_user(request), eid)


@app.patch("/api/exchanges/{eid}")
def edit_exchange(eid: int, body: dict, request: Request):
    user = require_user(request)
    _game(exchange.update, user, eid, body)
    return exchange.view(user, eid)


@app.delete("/api/exchanges/{eid}")
def delete_exchange(eid: int, request: Request):
    _game(exchange.delete, require_user(request), eid)
    return {"ok": True}


@app.post("/api/exchanges/{eid}/players")
def exchange_players(eid: int, body: Playing, request: Request):
    user = require_user(request)
    _game(exchange.set_playing, user, eid, body.username, body.playing)
    return exchange.view(user, eid)


@app.put("/api/exchanges/{eid}/gift")
def exchange_gift(eid: int, body: GiftIn, request: Request):
    user = require_user(request)
    _game(exchange.save_gift, user, eid, body.model_dump())
    return exchange.view(user, eid)


@app.delete("/api/exchanges/{eid}/gift")
def exchange_gift_remove(eid: int, request: Request):
    user = require_user(request)
    _game(exchange.remove_gift, user, eid)
    return exchange.view(user, eid)


@app.post("/api/exchanges/lookup")
def exchange_lookup(body: LinkIn, request: Request):
    """Fill in a gift from a product link (name, picture, price). Empty fields if the site can't be read."""
    require_user(request)
    url = body.url.strip()
    if not url.startswith("http"):
        url = "https://" + url
    url = scraper.unwrap_redirect(url)
    try:
        p = scraper.scrape(url)
        return {"url": url, "title": scraper.display_name(p) or "", "image": p.image, "price": p.price}
    except Exception:
        pv = scraper.link_preview(url)
        return {"url": url, "title": (pv and pv.name) or scraper.name_from_url(url) or "",
                "image": pv and pv.image, "price": pv and pv.price}


@app.post("/api/exchanges/{eid}/{action}")
def exchange_action(eid: int, action: str, request: Request, body: GameMove | None = None):
    user = require_user(request)
    body = body or GameMove()
    if action == "start":
        _game(exchange.start, user, eid)
    elif action == "open":
        _game(exchange.open_gift, user, eid, body.gift_id, body.title, body.as_user)
    elif action == "steal":
        if not body.gift_id:
            raise HTTPException(400, "Pick a gift.")
        _game(exchange.steal, user, eid, body.gift_id, body.as_user)
    elif action == "keep":
        _game(exchange.keep, user, eid, body.as_user)
    elif action == "undo":
        _game(exchange.undo, user, eid)
    elif action == "name":
        if not body.gift_id:
            raise HTTPException(400, "Pick a gift.")
        _game(exchange.rename_gift, user, eid, body.gift_id, body.title)
    else:
        raise HTTPException(404, "Not found")
    return exchange.view(user, eid)


class AddPerson(BaseModel):
    email: str = ""
    username: str = ""          # admin: pick an existing account
    list: str | None = None     # admin: manage this person's people


class AcceptInvite(BaseModel):
    code: str


@app.get("/api/people")
def people(request: Request, list: str | None = None):
    viewer = require_user(request)
    user = list_owner_for(viewer, list)            # yours, or (admin) anyone's
    out = {"people": db.people_of(user["id"]), "owner": accounts.public_person(user),
           "invites": [i for i in accounts.list_invites(user) if not i["used_at"]]}
    if viewer["is_admin"]:                         # the admin can connect any two accounts
        taken = {p["username"] for p in out["people"]} | {user["username"]}
        out["others"] = [u for u in db.list_users() if u["username"] not in taken]
    return out


@app.post("/api/people")
def add_person(body: AddPerson, request: Request):
    viewer = require_user(request)
    user = list_owner_for(viewer, body.list)
    if body.username:
        if not viewer["is_admin"]:
            raise HTTPException(403, "Add people by email.")
        other = db.user_by_name(body.username)
        if not other or other["id"] == user["id"]:
            raise HTTPException(404, "There's no account with that name.")
        db.connect(user["id"], other["id"])
        return {"added": [accounts.public_person(other)]}
    key = "people:" + _client(request)
    if accounts.too_many_attempts(key) and not viewer["is_admin"]:
        raise HTTPException(429, "Too many tries. Wait a few minutes.")
    accounts.record_failure(key)   # counts every lookup, so emails can't be checked in bulk
    try:
        return accounts.add_person(user, body.email)
    except accounts.AccountError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/people/{username}")
def remove_person(username: str, request: Request, list: str | None = None):
    user = list_owner_for(require_user(request), list)
    other = db.user_by_name(username)
    if not other or not db.disconnect(user["id"], other["id"]):
        raise HTTPException(404, "You're not connected to them.")
    return {"ok": True}


@app.post("/api/invites/accept")
def accept_invite(body: AcceptInvite, request: Request):
    user = require_user(request)
    sender = accounts.accept_invite(user, body.code)
    if not sender:
        raise HTTPException(400, "That invite has expired or was already used.")
    return {"from": accounts.public_person(sender)}


# ---------------------------------------------------------------- items

def _present(item: dict) -> dict:
    hist = db.history(item["id"], 60)
    try:
        item = {**item, "variants": json.loads(item.get("variants") or "[]")}
    except ValueError:
        item = {**item, "variants": []}
    return {**item, **db.sale_info(item, hist),
            "history": [{"p": h["price"], "t": h["checked_at"]} for h in hist[-30:]]}


@app.get("/api/lists/{username}")
def get_list(username: str, request: Request):
    owner = db.user_by_name(username)
    if not owner:
        raise HTTPException(404, "There's no list with that name.")
    viewer = current_user(request)
    is_owner = bool(viewer and viewer["id"] == owner["id"])
    just_connected = False
    if viewer and not is_owner and not viewer["is_admin"] and not viewer.get("must_change_password") \
            and not db.connected(viewer["id"], owner["id"]) and not db.removed_between(viewer["id"], owner["id"]):
        just_connected = db.connect(viewer["id"], owner["id"])   # opened their link: you now see each other
        # (not for the admin, who opens lists to manage them and already sees everyone)
    can_edit = is_owner or bool(viewer and viewer["is_admin"] and not viewer.get("must_change_password"))
    items = db.all_items(owner["id"])
    if not can_edit:
        items = [i for i in items if not i["purchased"]]  # purchased items are only for whoever manages the list
    out = [_present(i) for i in items]
    # "I'm getting this": shown to other signed-in people, and never sent to the list's owner at all
    if viewer and not is_owner:
        claims = db.claims_for(owner["id"])
        for it in out:
            cl = claims.get(it["id"])
            it["claim"] = None if not cl else {"mine": cl["user_id"] == viewer["id"], "by": cl["display_name"]}
    return {"owner": {"username": owner["username"], "display_name": owner["display_name"]},
            "effect": accounts.effect_for(owner),   # snow / confetti / None
            "is_owner": is_owner, "can_edit": can_edit, "can_claim": bool(viewer) and not is_owner,
            "just_connected": just_connected,
            "items": out}


@app.post("/api/items/{item_id}/claim")
def claim_item(item_id: int, request: Request):
    user = require_user(request)
    item = db.get_item(item_id)
    if not item or item["purchased"]:
        raise HTTPException(404, "That item isn't on the list anymore.")
    if item.get("user_id") == user["id"]:
        raise HTTPException(400, "That's on your own list.")
    if not db.add_claim(item_id, user["id"]):
        raise HTTPException(409, "Someone else is already getting this.")
    return {"claim": {"mine": True, "by": user["display_name"]}}


@app.delete("/api/items/{item_id}/claim")
def unclaim_item(item_id: int, request: Request):
    user = require_user(request)
    item, cl = db.get_item(item_id), db.get_claim(item_id)
    if not item or item.get("user_id") == user["id"]:
        raise HTTPException(404, "Not found.")
    if cl and cl["user_id"] != user["id"] and not user["is_admin"]:
        raise HTTPException(403, "Only the person who's getting it can undo that.")
    db.remove_claim(item_id)
    return {"claim": None}


def own_item(item_id: int, request: Request) -> dict:
    """The item, if the signed-in person may change it (their own, or anyone's for the admin); otherwise 401/404."""
    user = require_user(request)
    item = db.get_item(item_id)
    if not item or (item.get("user_id") != user["id"] and not user["is_admin"]):
        raise HTTPException(404, "That item isn't on your list.")
    return item


def list_owner_for(user: dict, username: str | None) -> dict:
    """Whose list to add to / refresh: your own, or (admin only) someone else's."""
    if not username or username.lower() == user["username"]:
        return user
    if not user["is_admin"]:
        raise HTTPException(403, "You can only change your own list.")
    owner = db.user_by_name(username)
    if not owner:
        raise HTTPException(404, "There's no list with that name.")
    return owner


class NewItem(BaseModel):
    url: str
    notes: str = ""
    list: str | None = None   # admin: add to this person's list


@app.post("/api/items")
def add_item(body: NewItem, request: Request):
    owner = list_owner_for(require_user(request), body.list)
    if not body.url.strip():
        raise HTTPException(400, "Paste a product link")
    return _present(service.add_item(body.url, body.notes, user_id=owner["id"]))


class ItemPatch(BaseModel):
    name: str | None = None
    notes: str | None = None
    price: float | None = None
    image: str | None = None
    track_url: str | None = None
    priority: int | None = None
    purchased: bool | None = None
    use_amazon: bool | None = None
    variant_key: str | None = None


@app.patch("/api/items/{item_id}")
def edit_item(item_id: int, body: ItemPatch, request: Request):
    item = own_item(item_id, request)
    upd: dict = {}
    if body.name is not None:
        upd.update(name=body.name.strip(), name_locked=1)
    if body.notes is not None:
        upd["notes"] = body.notes
    if body.priority is not None:
        upd["priority"] = max(0, min(2, body.priority))
    if body.purchased is not None:
        upd["purchased"] = int(body.purchased)
    if body.image is not None:
        upd["image"] = body.image.strip() or None
    if body.price is not None:
        upd.update(price=body.price, list_price=None, last_error=None, manual=1)
        db.add_price(item_id, body.price, None)
    if upd:
        db.update_item(item_id, upd)

    new_url = None
    if body.use_amazon and item["amazon_url"]:
        new_url = item["amazon_url"]
    elif body.track_url and body.track_url.strip() != item["track_url"]:
        new_url = body.track_url.strip()
    if new_url:
        db.update_item(item_id, {"track_url": new_url, "variant_key": None, "variants": None})
        service.refresh_item(item_id)
    elif body.variant_key and body.variant_key != item.get("variant_key"):
        service.set_variant(item_id, body.variant_key)
    return _present(db.get_item(item_id))


class ImportPreview(BaseModel):
    url: str
    list: str | None = None


class ImportPick(BaseModel):
    asin: str
    name: str | None = None
    price: float | None = None
    image: str | None = None


class ImportItems(BaseModel):
    items: List[ImportPick]
    host: str = "www.amazon.com"
    list: str | None = None


@app.post("/api/import/amazon/preview")
def amazon_preview(body: ImportPreview, request: Request):
    owner = list_owner_for(require_user(request), body.list)
    try:
        data = amazon_import.read_list(body.url)
    except amazon_import.ImportError_ as e:
        raise HTTPException(400, str(e))
    have = amazon_import.existing_asins(owner["id"])
    for it in data["items"]:
        it["already"] = it["asin"] in have
    data["host"] = urlparse(data["items"][0]["url"]).netloc if data["items"] else "www.amazon.com"
    return data


@app.post("/api/import/amazon")
def amazon_import_items(body: ImportItems, request: Request):
    owner = list_owner_for(require_user(request), body.list)
    return amazon_import.import_items(owner["id"], [i.model_dump() for i in body.items], body.host)


@app.post("/api/items/{item_id}/image")
async def upload_image(item_id: int, request: Request):
    own_item(item_id, request)
    data = await request.body()
    try:
        service.save_uploaded_image(item_id, data, request.headers.get("content-type", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _present(db.get_item(item_id))


@app.post("/api/items/{item_id}/refresh")
def refresh(item_id: int, request: Request):
    own_item(item_id, request)
    return _present(service.refresh_item(item_id))


@app.delete("/api/items/{item_id}")
def remove(item_id: int, request: Request):
    own_item(item_id, request)
    db.delete_item(item_id)
    return {"ok": True}


@app.post("/api/refresh-all")
def refresh_all(request: Request, list: str | None = None):
    owner = list_owner_for(require_user(request), list)
    if scheduler.running:
        scheduler.add_job(service.refresh_all, args=[owner["id"]], id=f"refresh-now-{owner['id']}", replace_existing=True)
    else:
        service.refresh_all(owner["id"])
    return {"ok": True, "message": "Checking prices in the background"}


@app.get("/healthz")
def health():
    return {"ok": True}


# ---------------------------------------------------------------- static

try:
    os.makedirs(os.path.join(db.DATA_DIR, "images"), exist_ok=True)
except PermissionError:
    raise SystemExit(
        f"\n*** Can't write to {db.DATA_DIR}. The app runs as user {os.getuid()}:{os.getgid()}; "
        f"make the data folder on the host owned by that user (chown -R {os.getuid()}:{os.getgid()} <folder>). ***\n")
app.mount("/images", StaticFiles(directory=os.path.join(db.DATA_DIR, "images")), name="images")
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")


@app.get("/")
@app.get("/u/{username}")
@app.get("/reset")
@app.get("/join")
@app.get("/x/{eid}")
def index(username: str | None = None, eid: str | None = None):
    return FileResponse(os.path.join(HERE, "static", "index.html"), headers={"Cache-Control": "no-cache"})
