import os, pathlib, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["REFRESH_HOURS"] = "0"
os.environ["REQUIRE_INVITE"] = "false"
os.environ["LINK_PREVIEW_FALLBACK"] = "false"   # don't call the real preview service in tests   # most tests sign up freely; test_invites turns it on

import pytest
from app import db, scraper, service

FX = pathlib.Path(__file__).parent / "fixtures"
PAGES = {
    "https://www.amazon.com/dp/B09XS7JWHH": "amazon.html",
    "https://www.bestbuy.com/site/sony-xm5/6505727.p": "bestbuy.html",
    "https://electronics.sony.com/audio/headphones/wh1000xm5": "sony.html",
    "https://www.rtings.com/headphones/reviews/sony/wh-1000xm5": "review.html",
    "https://blog.example.com/xm5-thoughts": "review.html",
}

def fake_fetch(url):
    if url not in PAGES:
        raise scraper.FetchError("nope")
    return url, (FX / PAGES[url]).read_text()

def signup(c, name, password="secret1"):
    r = c.post("/api/signup", json={"username": name, "display_name": name.title(), "password": password})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def test_price_parsing():
    assert scraper.parse_price("$1,299.99") == 1299.99
    assert scraper.parse_price("1.299,00 €") == 1299.0
    assert scraper.parse_price("19,99") == 19.99
    assert scraper.parse_price("0") is None

def test_amazon_url_cleanup():
    assert scraper.clean_amazon_url("https://www.amazon.com/Sony-WH-1000XM5/dp/B09XS7JWHH/ref=sr_1_3?th=1") == "https://www.amazon.com/dp/B09XS7JWHH"
    assert scraper.is_amazon_url("https://amzn.to/abc") and not scraper.is_amazon_url("https://notamazon.com/x")

def test_parse_amazon():
    p = scraper.parse((FX / "amazon.html").read_text(), "https://www.amazon.com/dp/B09XS7JWHH")
    assert p.name.startswith("Sony WH-1000XM5 Wireless")
    assert p.image.endswith("big.jpg")
    assert (p.price, p.list_price) == (328.0, 399.99)
    assert p.brand == "Sony" and p.mpn == "WH1000XM5/B" and p.gtin == "027242923232"
    assert p.in_stock is True

def test_parse_jsonld_and_meta():
    p = scraper.parse((FX / "bestbuy.html").read_text(), "https://www.bestbuy.com/site/x.p")
    assert (p.price, p.list_price, p.gtin, p.brand) == (299.99, 399.99, "0027242923232", "Sony")
    s = scraper.parse((FX / "sony.html").read_text(), "https://electronics.sony.com/x")
    assert s.price == 399.99 and s.image == "https://electronics.sony.com/img/xm5.png"
    e = scraper.parse((FX / "target_eu.html").read_text(), "https://x.test/p")
    assert (e.name, e.price, e.currency, e.image) == ("Lego Set 10497", 1299.0, "EUR", "https://x.test/lego.jpg")

def test_sale_detection_from_history():
    db.init()
    iid = db.insert_item({"source_url": "u", "track_url": "u", "price": 100.0})
    for p in (100, 100, 100):
        db.add_price(iid, p, None)
    assert not db.sale_info(db.get_item(iid))["on_sale"]
    db.update_item(iid, {"price": 80.0}); db.add_price(iid, 80, None)
    s = db.sale_info(db.get_item(iid))
    assert s["on_sale"] and s["was_price"] == 100 and s["percent_off"] == 20

def test_blocked_detection():
    assert scraper._looks_blocked("https://www.amazon.com/dp/X", 200, "<form action='/errors/validateCaptcha'>")
    assert scraper._looks_blocked("https://www.amazon.com/dp/X", 503, "")
    assert not scraper._looks_blocked("https://www.amazon.com/dp/X", 200, "<span id='productTitle'>x</span> captcha")
    assert not scraper._looks_blocked("https://bestbuy.com/x", 200, "captcha")

def test_readonly_db_gives_readable_error(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    import sqlite3
    def boom(*a, **k): raise sqlite3.OperationalError("attempt to write a readonly database")
    monkeypatch.setattr(service, "add_item", boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        signup(c, "readonly")
        r = c.post("/api/items", json={"url": "https://x.com"})
        assert r.status_code == 500 and "data folder" in r.json()["detail"]

def test_target_embedded_and_api(monkeypatch):
    html = (FX / "target.html").read_text()
    url = "https://www.target.com/p/lego-orchid/-/A-83829876"
    assert scraper.target_tcin(url) == "83829876"
    # API unreachable -> embedded data fallback
    monkeypatch.setattr(scraper, "_target_api", lambda p, h: None)
    p = scraper.enrich(scraper.parse(html, url), html)
    assert (p.price, p.list_price, p.gtin) == (39.99, 49.99, "673419355889")
    assert p.name.startswith("LEGO Icons Orchid")

def test_target_api_response(monkeypatch):
    import curl_cffi.requests as creq
    seen = {}
    class R:
        status_code = 200
        def json(self):
            return {"data": {"product": {"price": {"current_retail": 34.99, "reg_retail": 49.99},
                    "item": {"product_description": {"title": "LEGO Icons Orchid &#38; Vase"}, "primary_barcode": "673419355889",
                             "enrichment": {"images": {"primary_image_url": "https://target.scene7.com/orchid.jpg"}},
                             "primary_brand": {"name": "LEGO"}}}}}
    def get(url, params=None, **k):
        seen.update(params); return R()
    monkeypatch.setattr(creq, "get", get)
    html = (FX / "target.html").read_text()
    p = scraper.Product(url="https://www.target.com/p/x/-/A-83829876", store="target.com")
    scraper._target_api(p, html)
    assert seen["key"] == "0123456789abcdef0123456789abcdef01234567" and seen["tcin"] == "83829876"
    assert (p.price, p.list_price, p.name, p.brand) == (34.99, 49.99, "LEGO Icons Orchid & Vase", "LEGO")

def test_api_end_to_end(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    with TestClient(app) as c:
        assert c.post("/api/items", json={"url": "x"}).status_code == 401
        signup(c, "e2e")
        it = c.post("/api/items", json={"url": "https://www.amazon.com/Sony/dp/B09XS7JWHH/ref=x"}).json()
        assert it["store"] == "amazon.com" and it["price"] == 328.0      # Amazon link is used as-is
        assert it["on_sale"] and it["was_price"] == 399.99
        bb = c.post("/api/items", json={"url": "https://www.bestbuy.com/site/sony-xm5/6505727.p"}).json()
        assert bb["store"] == "bestbuy.com" and bb["percent_off"] == 25
        bad = c.post("/api/items", json={"url": "https://shop.example.com/thing"}).json()
        assert bad["needs_details"] is True and bad["manual"] == 1 and not bad["last_error"]
        bad = c.patch(f"/api/items/{bad['id']}", json={"name": "Hand-made scarf", "price": 45}).json()
        assert bad["name"] == "Hand-made scarf" and bad["price"] == 45
        assert c.post(f"/api/items/{it['id']}/rematch").status_code in (404, 405)
        c.cookies.clear()
        assert len(c.get("/api/lists/e2e").json()["items"]) == 3   # guests can view
        assert c.get("/").status_code == 200

def test_amazon_blocked_adds_placeholder(monkeypatch):
    def fetch(url):
        raise scraper.BlockedError("Amazon showed a bot check (captcha).", url)
    monkeypatch.setattr(scraper, "fetch", fetch)
    it = service.add_item("https://www.amazon.com/Sony/dp/B09XS7JWHH?ref=abc")
    assert it["track_url"] == "https://www.amazon.com/dp/B09XS7JWHH" and it["needs_details"] and "bot check" in it["read_error"]

def test_multi_version_page(monkeypatch):
    monkeypatch.setattr(scraper, "_shopify", lambda p: None)  # use the JSON-LD path
    html = (FX / "band_store.html").read_text()
    base = "https://shop.lanterns.test/products/midnight-garden"
    lp = scraper.enrich(scraper.parse(html, base + "?variant=222"), html)
    cd = scraper.enrich(scraper.parse(html, base + "?variant=111"), html)
    assert (lp.price, scraper.display_name(lp), lp.variant_key) == (28.0, "Midnight Garden – Vinyl LP", "LAN-LP")
    assert (cd.price, scraper.display_name(cd), cd.variant_key) == (12.0, "Midnight Garden – CD", "LAN-CD")
    plain = scraper.parse(html, base)
    assert plain.price == 12.0 and len(plain.variants) == 2
    assert scraper.select_variant(plain, "LAN-LP") and plain.price == 28.0 and plain.url.endswith("variant=222")
    assert not scraper.select_variant(plain, "nope")

SHOPIFY = {"title": "Screwdriver", "vendor": "LTT", "featured_image": "//cdn.shopify.com/a.jpg", "variants": [
    {"id": 111, "public_title": "Black", "price": 6999, "compare_at_price": None, "available": False, "barcode": "111111111111"},
    {"id": 222, "public_title": "Orange", "price": 5999, "compare_at_price": 6999, "available": True, "barcode": "222222222222",
     "featured_image": {"src": "//cdn.shopify.com/orange.jpg"}}]}

def test_shopify_version_picker_end_to_end(monkeypatch):
    import curl_cffi.requests as creq
    from fastapi.testclient import TestClient
    from app.main import app
    class R:
        status_code = 200
        def json(self): return SHOPIFY
    monkeypatch.setattr(creq, "get", lambda url, **k: R())
    monkeypatch.setattr(scraper, "fetch", lambda url: (url, '<html><script src="https://cdn.shopify.com/x.js"></script><title>Screwdriver</title></html>'))
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    base = "https://www.lttstore.com/products/screwdriver"
    with TestClient(app) as c:
        signup(c, "shopper")
        # link without a version: first in-stock version, and the choice is remembered
        a = c.post("/api/items", json={"url": base}).json()
        assert (a["name"], a["price"], a["variant_key"]) == ("Screwdriver – Orange", 59.99, "222")
        assert a["on_sale"] and [v["title"] for v in a["variants"]] == ["Black", "Orange"]
        # link with a version
        b = c.post("/api/items", json={"url": base + "?variant=111"}).json()
        assert (b["name"], b["price"], b["in_stock"]) == ("Screwdriver – Black", 69.99, 0)
        # pick another version in the edit screen
        a2 = c.patch(f"/api/items/{a['id']}", json={"variant_key": "111"}).json()
        assert (a2["name"], a2["price"], a2["variant_key"]) == ("Screwdriver – Black", 69.99, "111")
        assert a2["track_url"].endswith("?variant=111") and not a2["on_sale"]
        # a later price check keeps the picked version even though Orange is the in-stock default
        a3 = c.post(f"/api/items/{a['id']}/refresh").json()
        assert (a3["price"], a3["variant_key"]) == (69.99, "111")

def test_old_database_is_upgraded(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "giftlist.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, source_url TEXT NOT NULL, track_url TEXT NOT NULL, name TEXT, price REAL, purchased INTEGER DEFAULT 0, sort_order INTEGER DEFAULT 0, priority INTEGER DEFAULT 0, created_at TEXT)")
    c.execute("INSERT INTO items (source_url, track_url, name) VALUES ('u','u','Old item')"); c.commit(); c.close()
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init()
    it = db.all_items()[0]
    assert it["name"] == "Old item" and "variant_key" in it and "variants" in it


def test_accounts_and_separate_lists(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    with TestClient(app) as alice, TestClient(app) as bob, TestClient(app) as guest:
        # username and password rules (no invite code needed)
        assert alice.post("/api/signup", json={"username": "a b!", "password": "secret1", "code": "ignored"}).status_code == 400
        assert alice.post("/api/signup", json={"username": "alice", "password": "123", "code": "ignored"}).status_code == 400
        signup(alice, "Alice")                                    # usernames are stored lowercase
        assert bob.post("/api/signup", json={"username": "ALICE", "password": "secret1", "code": "ignored"}).status_code == 400
        signup(bob, "bob")
        a_item = alice.post("/api/items", json={"url": "https://www.bestbuy.com/site/sony-xm5/6505727.p"}).json()
        bob.post("/api/items", json={"url": "https://electronics.sony.com/audio/headphones/wh1000xm5"})
        # each list only has its owner's items; guests can read both
        assert [i["store"] for i in guest.get("/api/lists/alice").json()["items"]] == ["bestbuy.com"]
        assert [i["store"] for i in guest.get("/api/lists/bob").json()["items"]] == ["electronics.sony.com"]
        assert guest.get("/api/lists/alice").json()["is_owner"] is False
        assert alice.get("/api/lists/alice").json()["is_owner"] is True
        assert guest.get("/api/lists/nobody").status_code == 404
        bob.get("/api/lists/alice")                                 # opening her link connects them
        names = {u["username"]: u["items"] for u in bob.get("/api/users").json()}
        assert names == {"alice": 1}                                 # your own list has its own button
        # nobody can change someone else's items
        iid = a_item["id"]
        for c in (bob, guest):
            assert c.patch(f"/api/items/{iid}", json={"priority": 2}).status_code in (401, 404)
            assert c.delete(f"/api/items/{iid}").status_code in (401, 404)
            assert c.post(f"/api/items/{iid}/refresh").status_code in (401, 404)
        assert alice.patch(f"/api/items/{iid}", json={"priority": 2}).json()["priority"] == 2
        # purchased items are hidden from everyone but the owner
        alice.patch(f"/api/items/{iid}", json={"purchased": True})
        assert guest.get("/api/lists/alice").json()["items"] == []
        assert len(alice.get("/api/lists/alice").json()["items"]) == 1
        # sign in / out, wrong password
        assert guest.post("/api/login", json={"username": "alice", "password": "wrong"}).status_code == 401
        assert guest.post("/api/login", json={"username": "Alice", "password": "secret1"}).status_code == 200
        assert guest.get("/api/me").json()["user"]["username"] == "alice"
        # changing the password signs out other devices but not this one
        assert alice.post("/api/account/password", json={"current": "secret1", "new": "newpass1"}).status_code == 200
        assert alice.get("/api/me").json()["user"]["username"] == "alice"
        assert guest.get("/api/me").json()["user"] is None
        alice.post("/api/logout")
        assert alice.get("/api/me").json()["user"] is None
        # pages are served for both addresses
        assert guest.get("/").status_code == 200 and guest.get("/u/alice").status_code == 200


def test_first_account_takes_over_existing_list(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "g.db"))
    db.init()
    db.insert_item({"source_url": "u", "track_url": "u", "name": "From before accounts"})
    from app import accounts
    first = accounts.create_account("trey", "Trey", "secret1")
    second = accounts.create_account("sam", "Sam", "secret1")
    assert first["is_admin"] == 1 and second["is_admin"] == 0
    assert [i["name"] for i in db.all_items(first["id"])] == ["From before accounts"]
    assert db.all_items(second["id"]) == []


def test_login_throttle():
    from app import accounts
    key = "test-throttle"
    for _ in range(accounts.MAX_FAILS):
        assert not accounts.too_many_attempts(key)
        accounts.record_failure(key)
    assert accounts.too_many_attempts(key)


def test_manage_reset_password(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "m.db"))
    from app import accounts, manage
    db.init()
    u = accounts.create_account("kim", "Kim", "secret1")
    tok = accounts.start_session(u["id"])
    assert manage.main(["reset-password", "kim", "brandnew1"]) == 0
    assert accounts.authenticate("kim", "brandnew1") and not accounts.authenticate("kim", "secret1")
    assert accounts.user_for_token(tok) is None          # signed out everywhere
    assert manage.main(["list"]) == 0 and "kim" in capsys.readouterr().out


def test_email_reset_flow(monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts, mailer
    from app.main import app
    sent = []
    monkeypatch.setattr(mailer, "HOST", "smtp.test"); monkeypatch.setattr(mailer, "FROM", "list@test")
    monkeypatch.setattr(mailer, "PUBLIC_URL", "http://nas:9090")
    monkeypatch.setattr(mailer, "send", lambda to, subj, body: sent.append((to, body)))
    with TestClient(app) as c, TestClient(app) as other:
        r = c.post("/api/signup", json={"username": "resetme", "password": "secret1", "code": "ignored",
                                        "email": "Reset.Me@Example.com", "birthday": "1990-03-14"})
        assert r.json()["user"]["birthday"] == "1990-03-14"
        other.post("/api/login", json={"username": "resetme", "password": "secret1"})
        assert c.get("/api/me").json()["email_reset"] is True
        # unknown account: same answer, no email
        msg = c.post("/api/password/forgot", json={"who": "nobody-here"}).json()["message"]
        assert sent == [] and "reset link" in msg
        # by email (case-insensitive) and by username
        c.post("/api/password/forgot", json={"who": "reset.me@example.com"})
        c.post("/api/password/forgot", json={"who": "resetme"})
        assert len(sent) == 2 and sent[0][0] == "Reset.Me@Example.com"
        token = sent[1][1].split("/reset?token=")[1].split()[0]
        assert sent[1][1].count("http://nas:9090/reset?token=") == 1
        assert c.get(f"/api/password/reset/{token}").json()["valid"] is True
        assert c.post("/api/password/reset", json={"token": token, "password": "123"}).status_code == 400
        r = c.post("/api/password/reset", json={"token": token, "password": "brandnew1"})
        assert r.status_code == 200 and r.json()["user"]["username"] == "resetme"
        assert c.get("/api/me").json()["user"]["username"] == "resetme"      # signed in by the reset
        assert other.get("/api/me").json()["user"] is None                    # other devices signed out
        assert c.post("/api/password/reset", json={"token": token, "password": "again123"}).status_code == 400  # one use
        assert accounts.authenticate("resetme", "brandnew1")
        # expired links don't work
        c.post("/api/password/forgot", json={"who": "resetme"})
        tok2 = sent[-1][1].split("/reset?token=")[1].split()[0]
        with db.conn() as cn:
            cn.execute("UPDATE reset_tokens SET expires_at='2000-01-01T00:00:00+00:00'")
        assert c.post("/api/password/reset", json={"token": tok2, "password": "brandnew2"}).status_code == 400
        assert c.get("/reset").status_code == 200


def test_reset_disabled_without_settings(monkeypatch):
    from fastapi.testclient import TestClient
    from app import mailer
    from app.main import app
    monkeypatch.setattr(mailer, "PUBLIC_URL", "")
    called = []
    monkeypatch.setattr(mailer, "send", lambda *a: called.append(a))
    with TestClient(app) as c:
        assert c.get("/api/me").json()["email_reset"] is False
        assert c.post("/api/password/forgot", json={"who": "resetme"}).status_code == 200 and called == []


def test_profile_and_birthday_month():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c, TestClient(app) as guest:
        signup(c, "bday")
        assert c.patch("/api/account", json={"email": "not-an-email"}).status_code == 400
        assert c.patch("/api/account", json={"birthday": "3000-01-01"}).status_code == 400
        u = c.patch("/api/account", json={"display_name": "Birthday Person", "email": "b@x.io", "birthday": "1985-07-04"}).json()["user"]
        assert (u["display_name"], u["email"], u["birthday"]) == ("Birthday Person", "b@x.io", "1985-07-04")
        owner = guest.get("/api/lists/bday").json()["owner"]
        assert "birthday" not in owner and "email" not in owner and "birthday_month" not in owner   # nothing about dates
        assert c.patch("/api/account", json={"birthday": ""}).json()["user"]["birthday"] is None
        assert "effect" in guest.get("/api/lists/bday").json()
        assert guest.patch("/api/account", json={"display_name": "x"}).status_code == 401


def test_signup_without_code_and_switch_off(monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts
    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/me").json()["signup"]["open"] is True
        assert c.post("/api/signup", json={"username": "nocode", "password": "secret1"}).status_code == 200
        monkeypatch.setattr(accounts, "ALLOW_SIGNUP", False)
        assert c.get("/api/me").json()["signup"]["open"] is False
        r = c.post("/api/signup", json={"username": "blocked", "password": "secret1"})
        assert r.status_code == 400 and "turned off" in r.json()["detail"]


def test_invites(monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts
    from app.main import app
    with TestClient(app) as host, TestClient(app) as newbie, TestClient(app) as guest:
        signup(host, "host")                      # (made while invites are off)
        monkeypatch.setattr(accounts, "REQUIRE_INVITE", True)
        assert guest.get("/api/me").json()["signup"]["invite_required"] is True
        # no code / bad code
        assert newbie.post("/api/signup", json={"username": "newbie", "password": "secret1"}).status_code == 400
        assert newbie.post("/api/signup", json={"username": "newbie", "password": "secret1", "invite": "AAAA-BBBB"}).status_code == 400
        assert guest.post("/api/invites").status_code == 401        # only signed-in people make invites
        inv = host.post("/api/invites").json()
        code = inv["code"]
        assert len(code) == 9 and code[4] == "-"
        assert guest.get(f"/api/invites/check/{code}").json()["valid"] is True
        # typed sloppily: lowercase, no dash, spaces
        r = newbie.post("/api/signup", json={"username": "newbie", "password": "secret1", "invite": " " + code.lower().replace("-", "") + " "})
        assert r.status_code == 200, r.text
        # single use
        assert guest.post("/api/signup", json={"username": "second", "password": "secret1", "invite": code}).status_code == 400
        lst = host.get("/api/invites").json()
        assert lst[0]["used_by_name"] == "Newbie" or lst[0]["used_by_name"] == "newbie"
        # cancel an unused one; can't cancel someone else's
        other = host.post("/api/invites").json()["code"]
        assert newbie.delete(f"/api/invites/{other}").status_code == 404
        assert host.delete(f"/api/invites/{other}").status_code == 200
        assert guest.post("/api/signup", json={"username": "third", "password": "secret1", "invite": other}).status_code == 400
        # expired
        late = host.post("/api/invites").json()["code"]
        with db.conn() as cn:
            cn.execute("UPDATE invites SET expires_at='2000-01-01T00:00:00+00:00' WHERE code=?", (late.replace("-", ""),))
        assert guest.post("/api/signup", json={"username": "fourth", "password": "secret1", "invite": late}).status_code == 400
        # limit on open invites
        for _ in range(accounts.MAX_OPEN_INVITES):
            host.post("/api/invites")
        assert host.post("/api/invites").status_code == 400
        # sign-ups off: no invites, no accounts
        monkeypatch.setattr(accounts, "ALLOW_SIGNUP", False)
        assert newbie.post("/api/invites").status_code == 400
        assert host.get("/join?code=X").status_code == 200


def test_first_account_needs_no_invite(tmp_path, monkeypatch):
    from app import accounts
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "f.db"))
    monkeypatch.setattr(accounts, "REQUIRE_INVITE", True)
    db.init()
    db.insert_item({"source_url": "u", "track_url": "u", "name": "old"})
    assert accounts.signup_state() == {"open": True, "invite_required": False, "existing_items": 1}
    owner = accounts.create_account("owner", "Owner", "secret1")
    assert accounts.signup_state() == {"open": True, "invite_required": True}
    assert [i["name"] for i in db.all_items(owner["id"])] == ["old"]


def test_admin_reset_requests(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts, mailer
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "r.db"))
    monkeypatch.setattr(mailer, "PUBLIC_URL", "")          # no email: requests go to the admin only
    with TestClient(app) as admin, TestClient(app) as kid, TestClient(app) as guest:
        signup(admin, "boss")                                 # first account = admin
        signup(kid, "kiddo")
        kid.post("/api/items", json={"url": "https://shop.example.com/x"})
        kid.post("/api/logout")
        # forgetful kid asks; unknown names give the same answer; repeat asks don't pile up
        m1 = guest.post("/api/password/forgot", json={"who": "kiddo"}).json()["message"]
        m2 = guest.post("/api/password/forgot", json={"who": "nobody"}).json()["message"]
        guest.post("/api/password/forgot", json={"who": "KIDDO"})
        assert m1 == m2 and "admin" in m1
        reqs = admin.get("/api/admin/reset-requests").json()
        assert [r["username"] for r in reqs] == ["kiddo"]
        # only the admin sees / handles requests
        assert kid.get("/api/admin/reset-requests").status_code == 401
        assert guest.post(f"/api/admin/reset-requests/{reqs[0]['id']}/grant").status_code == 401
        signup(guest, "other")
        assert guest.get("/api/admin/reset-requests").status_code == 403
        assert guest.post(f"/api/admin/reset-requests/{reqs[0]['id']}/grant").status_code == 403
        # grant -> temp password
        g = admin.post(f"/api/admin/reset-requests/{reqs[0]['id']}/grant").json()
        tmp = g["temp_password"]
        assert g["username"] == "kiddo" and tmp.count("-") == 2
        assert admin.get("/api/admin/reset-requests").json() == []
        assert kid.post("/api/login", json={"username": "kiddo", "password": "secret1"}).status_code == 401  # old one gone
        me = kid.post("/api/login", json={"username": "kiddo", "password": tmp}).json()["user"]
        assert me["must_change_password"] is True
        # can't do anything until a new password is picked
        assert kid.post("/api/items", json={"url": "https://shop.example.com/y"}).status_code == 403
        assert kid.post("/api/account/password", json={"current": tmp, "new": "mynewpw1"}).status_code == 200
        assert kid.get("/api/me").json()["user"]["must_change_password"] is False
        assert len(kid.get("/api/lists/kiddo").json()["items"]) == 1           # list untouched
        # dismiss
        guest.post("/api/password/forgot", json={"who": "kiddo"})
        rid = admin.get("/api/admin/reset-requests").json()[0]["id"]
        assert admin.post(f"/api/admin/reset-requests/{rid}/dismiss").status_code == 200
        assert admin.get("/api/admin/reset-requests").json() == []
        assert accounts.authenticate("kiddo", "mynewpw1")                      # dismissing changes nothing


def test_etsy_api(monkeypatch):
    import curl_cffi.requests as creq
    seen = {}
    class R:
        def __init__(self, code, data=None): self.status_code, self._d = code, data
        def json(self): return self._d
    def get(url, params=None, headers=None, **k):
        seen.update(url=url, params=params, headers=headers)
        if url.endswith("/999"): return R(404)
        return R(200, {"title": "Hand-thrown Mug &amp; Saucer", "price": {"amount": 4250, "divisor": 100, "currency_code": "USD"},
                       "state": "active", "quantity": 3,
                       "images": [{"url_fullxfull": "https://i.etsystatic.com/mug_full.jpg", "url_570xN": "https://i.etsystatic.com/mug.jpg"}]})
    monkeypatch.setattr(creq, "get", get)
    monkeypatch.setattr(scraper, "ETSY_API_KEY", "key:secret")
    monkeypatch.setattr(scraper, "fetch", lambda u: (_ for _ in ()).throw(AssertionError("should not scrape Etsy pages")))
    p = scraper.scrape("https://www.etsy.com/listing/1442569696/hand-thrown-mug?ref=shop_home&variation0=1")
    assert seen["url"].endswith("/listings/1442569696") and seen["headers"]["x-api-key"] == "key:secret"
    assert (p.name, p.price, p.currency, p.in_stock, p.image) == ("Hand-thrown Mug & Saucer", 42.5, "USD", True,
                                                                   "https://i.etsystatic.com/mug_full.jpg")
    assert p.url == "https://www.etsy.com/listing/1442569696" and p.store == "etsy.com"
    with pytest.raises(scraper.FetchError, match="doesn't exist"):
        scraper.scrape("https://www.etsy.com/listing/999/gone")


def test_blocked_site_without_key(monkeypatch):
    import curl_cffi.requests as creq
    tried = []
    class S:
        def __init__(self, impersonate): self.fp = impersonate; self.cookies = type("C", (), {"set": lambda *a, **k: None})()
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, url, **k):
            tried.append(self.fp)
            return type("R", (), {"status_code": 403, "text": "blocked", "url": url})()
    monkeypatch.setattr(creq, "Session", S)
    monkeypatch.setattr(scraper, "ETSY_API_KEY", "")
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    url = "https://www.etsy.com/listing/1442569696/bride-to-be-iced-coffee-glass"
    with pytest.raises(scraper.BlockedError, match="Etsy doesn't allow"):
        scraper.fetch(url)
    assert tried == []                                             # Etsy: no pointless retries
    it = service.add_item(url)
    assert it["name"] == "Bride To Be Iced Coffee Glass" and it["needs_details"] and "Etsy" in it["read_error"]


def test_name_from_url():
    assert scraper.name_from_url("https://www.walmart.com/ip/LEGO-Icons-Orchid-10311/123456789") == "LEGO Icons Orchid 10311"
    assert scraper.name_from_url("https://shop.test/products/cozy-wool-socks") == "Cozy Wool Socks"
    assert scraper.name_from_url("https://shop.test/p/12345") is None


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 600


def test_fill_in_by_hand_flow(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    calls = {"n": 0}
    def blocked(url):
        calls["n"] += 1
        raise scraper.BlockedError("www.etsy.com blocked the request (HTTP 403).", url)
    monkeypatch.setattr(scraper, "fetch", blocked)
    monkeypatch.setattr(scraper, "ETSY_API_KEY", "")
    with TestClient(app) as c, TestClient(app) as other:
        signup(c, "handy"); signup(other, "notmine")
        it = c.post("/api/items", json={"url": "https://www.etsy.com/listing/123456789/knitted-reindeer-sweater"}).json()
        assert it["needs_details"] and it["name"] == "Knitted Reindeer Sweater" and it["price"] is None
        # the box: name + price + photo
        it = c.patch(f"/api/items/{it['id']}", json={"name": "Reindeer sweater (size M)", "price": 64}).json()
        assert (it["name"], it["price"], it["manual"]) == ("Reindeer sweater (size M)", 64, 1)
        assert c.post(f"/api/items/{it['id']}/image", content=b"not an image", headers={"content-type": "image/png"}).status_code == 400
        assert c.post(f"/api/items/{it['id']}/image", content=b"x", headers={"content-type": "text/plain"}).status_code == 400
        assert other.post(f"/api/items/{it['id']}/image", content=PNG, headers={"content-type": "image/png"}).status_code == 404
        it = c.post(f"/api/items/{it['id']}/image", content=PNG, headers={"content-type": "image/png"}).json()
        assert it["image"].startswith(f"/images/{it['id']}.png")
        assert c.get(it["image"]).status_code == 200
        # automatic checks keep failing quietly and keep the typed-in price, name and photo
        it2 = c.post(f"/api/items/{it['id']}/refresh").json()
        assert calls["n"] >= 2 and it2["last_error"] is None and it2["price"] == 64 and it2["name"] == "Reindeer sweater (size M)"
        assert it2["image"] == it["image"]
        # if the site becomes readable again, prices go back to automatic
        monkeypatch.setattr(scraper, "fetch", fake_fetch)
        db.update_item(it["id"], {"track_url": "https://www.bestbuy.com/site/sony-xm5/6505727.p"})
        it3 = c.post(f"/api/items/{it['id']}/refresh").json()
        assert it3["manual"] == 0 and it3["price"] == 299.99
        # "Don't add" removes the placeholder
        monkeypatch.setattr(scraper, "fetch", blocked)
        tmp = c.post("/api/items", json={"url": "https://www.etsy.com/listing/555555555/oops"}).json()
        assert c.delete(f"/api/items/{tmp['id']}").status_code == 200


def test_page_without_price_asks_too(monkeypatch):
    monkeypatch.setattr(scraper, "fetch", lambda u: (u, (FX / "review.html").read_text()))
    it = service.add_item("https://blog.example.com/xm5-thoughts")
    assert it["needs_details"] and it["manual"] == 1 and not it["last_error"]


def test_admin_can_edit_other_lists(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "adm.db"))
    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    with TestClient(app) as admin, TestClient(app) as mom, TestClient(app) as kid:
        signup(admin, "boss"); signup(mom, "mom"); signup(kid, "kid")
        item = mom.post("/api/items", json={"url": "https://www.bestbuy.com/site/sony-xm5/6505727.p"}).json()
        mom.patch(f"/api/items/{item['id']}", json={"purchased": True})
        other = mom.post("/api/items", json={"url": "https://electronics.sony.com/audio/headphones/wh1000xm5"}).json()
        # admin sees Mom's list as editable, including purchased items
        lst = admin.get("/api/lists/mom").json()
        assert lst["can_edit"] is True and lst["is_owner"] is False and len(lst["items"]) == 2
        # admin edits, refreshes, deletes on Mom's list
        assert admin.patch(f"/api/items/{other['id']}", json={"priority": 2, "notes": "size M"}).json()["priority"] == 2
        assert admin.post(f"/api/items/{other['id']}/refresh").status_code == 200
        assert admin.post(f"/api/items/{other['id']}/image", content=PNG, headers={"content-type": "image/png"}).status_code == 200
        # admin adds to Mom's list (not their own)
        new = admin.post("/api/items", json={"url": "https://www.bestbuy.com/site/sony-xm5/6505727.p", "list": "mom"}).json()
        assert new["user_id"] == other["user_id"]
        assert admin.get("/api/lists/boss").json()["items"] == []
        assert admin.post("/api/refresh-all?list=mom").status_code == 200
        assert admin.delete(f"/api/items/{new['id']}").status_code == 200
        # everyone else still can't
        assert kid.get("/api/lists/mom").json()["can_edit"] is False
        assert len(kid.get("/api/lists/mom").json()["items"]) == 1          # purchased stays hidden
        assert kid.patch(f"/api/items/{other['id']}", json={"priority": 0}).status_code == 404
        assert kid.post("/api/items", json={"url": "https://x.com/y", "list": "mom"}).status_code == 403
        assert kid.post("/api/refresh-all?list=mom").status_code == 403
        assert mom.get("/api/lists/mom").json()["items"][0]["notes"] in ("size M", "")


def wishlist_fetch(log=None):
    def fetch(url):
        (log if log is not None else []).append(url)
        if "a.co/d/" in url:
            return "https://www.amazon.com/hz/wishlist/ls/3K1ABCDEF?ref_=wl_share", ""
        if "/hz/wishlist/ls/3K1ABCDEF" in url:
            return url, (FX / "amz_wishlist_p1.html").read_text()
        if "/hz/wishlist/slv/items" in url:
            return url, (FX / "amz_wishlist_p2.html").read_text()
        if "/hz/wishlist/ls/PRIVATE123" in url:
            return "https://www.amazon.com/ap/signin?openid=x", "<html><form name='signIn'>Sign in</form></html>"
        raise scraper.FetchError("nope")
    return fetch


def test_amazon_wishlist_reader(monkeypatch):
    from app import amazon_import
    calls = []
    monkeypatch.setattr(scraper, "fetch", wishlist_fetch(calls))
    data = amazon_import.read_list("https://www.amazon.com/hz/wishlist/ls/3K1ABCDEF?ref_=wl_share")
    assert data["list_name"] == "Christmas 2026"
    assert [i["asin"] for i in data["items"]] == ["B0BBBBBBB1", "B0CCCCCCC2", "B09XS7JWHH"]   # both pages
    first, second, third = data["items"]
    assert (first["name"], first["price"], first["image"]) == ("LEGO Icons Orchid Building Set 10311", 49.99,
                                                              "https://m.media-amazon.com/images/I/71abc.jpg")
    assert second["price"] is None and third["price"] == 328.0
    assert first["url"] == "https://www.amazon.com/dp/B0BBBBBBB1"
    assert len(calls) == 2 and "paginationToken=abc" in calls[1]
    # short share links are followed; other link shapes work too
    assert len(amazon_import.read_list("https://a.co/d/abc123")["items"]) == 3
    assert amazon_import.list_id("https://www.amazon.com/hz/wishlist/genericItemsPage/3K1ABCDEF?type=wishlist") == "3K1ABCDEF"
    # friendly errors
    for url, msg in [("https://www.target.com/x", "isn't an Amazon link"), ("https://www.amazon.com/dp/B0BBBBBBB1", "isn't a wish list"),
                     ("https://www.amazon.com/hz/wishlist/ls/PRIVATE123", "private")]:
        with pytest.raises(amazon_import.ImportError_, match=msg):
            amazon_import.read_list(url)
    def blocked(url): raise scraper.BlockedError("captcha", url)
    monkeypatch.setattr(scraper, "fetch", blocked)
    with pytest.raises(amazon_import.ImportError_, match="bot check"):
        amazon_import.read_list("https://www.amazon.com/hz/wishlist/ls/3K1ABCDEF")


def test_amazon_import_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "imp.db"))
    monkeypatch.setattr(scraper, "fetch", wishlist_fetch())
    saved = []
    monkeypatch.setattr(service, "_save_image", lambda i, u: saved.append(u) or u)
    with TestClient(app) as admin, TestClient(app) as me, TestClient(app) as kid:
        signup(admin, "boss"); signup(me, "shopper"); signup(kid, "kid")
        link = "https://www.amazon.com/hz/wishlist/ls/3K1ABCDEF"
        assert kid.post("/api/import/amazon/preview", json={"url": link, "list": "shopper"}).status_code == 403
        prev = me.post("/api/import/amazon/preview", json={"url": link}).json()
        assert [i["already"] for i in prev["items"]] == [False, False, False] and prev["host"] == "www.amazon.com"
        picked = [i for i in prev["items"] if i["asin"] != "B0CCCCCCC2"]
        evil = {"asin": "B000EVIL00", "name": "x", "price": 5, "image": "http://192.168.1.1/admin.png"}
        r = me.post("/api/import/amazon", json={"items": picked + [evil], "host": "www.amazon.com"}).json()
        assert r == {"added": 3, "skipped": 0}
        items = {i["name"]: i for i in me.get("/api/lists/shopper").json()["items"]}
        lego = items["LEGO Icons Orchid Building Set 10311"]
        assert lego["price"] == 49.99 and lego["track_url"] == "https://www.amazon.com/dp/B0BBBBBBB1" and lego["amazon_url"]
        assert items["x"]["image"] is None                     # only Amazon's image servers are trusted
        import time; time.sleep(0.3)
        assert "http://192.168.1.1/admin.png" not in saved
        # importing again skips what's already there
        prev2 = me.post("/api/import/amazon/preview", json={"url": link}).json()
        assert [i["already"] for i in prev2["items"]] == [True, False, True]
        assert me.post("/api/import/amazon", json={"items": prev2["items"]}).json() == {"added": 1, "skipped": 2}
        # bad data from the browser is ignored, not trusted
        bad = me.post("/api/import/amazon", json={"items": [{"asin": "../../etc", "name": "x"},
                                                            {"asin": "B0DDDDDDD3", "price": -4}], "host": "evil.com"}).json()
        assert bad == {"added": 1, "skipped": 1}
        odd = [i for i in me.get("/api/lists/shopper").json()["items"] if "B0DDDDDDD3" in i["track_url"]][0]
        assert odd["price"] is None and odd["track_url"].startswith("https://www.amazon.com/")
        # the admin can import into someone else's list
        assert admin.post("/api/import/amazon", json={"items": picked[:1], "list": "kid"}).json()["added"] == 1
        assert len(kid.get("/api/lists/kid").json()["items"]) == 1
        assert kid.post("/api/import/amazon", json={"items": picked[:1], "list": "shopper"}).status_code == 403


def test_unwrap_redirect_links(monkeypatch):
    from app import amazon_import
    g = ("https://www.google.com/url?q=https://www.amazon.com/hz/wishlist/ls/259CZAROJDX8W?ref_%3Dwl_share"
         "&sa=D&source=editors&ust=1796685402103208&usg=AOvVaw07cPABp3MiWupR7Fhb1Rzq")
    assert scraper.unwrap_redirect(g) == "https://www.amazon.com/hz/wishlist/ls/259CZAROJDX8W?ref_=wl_share"
    assert scraper.unwrap_redirect("https://l.facebook.com/l.php?u=https%3A%2F%2Fwww.etsy.com%2Flisting%2F1%2Fx&h=AT0") == "https://www.etsy.com/listing/1/x"
    assert scraper.unwrap_redirect("https://www.target.com/p/x") == "https://www.target.com/p/x"
    assert scraper.unwrap_redirect("https://www.google.com/url?q=javascript:alert(1)") == "https://www.google.com/url?q=javascript:alert(1)"
    seen = []
    def fetch(url):
        seen.append(url)
        return url, (FX / "amz_wishlist_p2.html").read_text()
    monkeypatch.setattr(scraper, "fetch", fetch)
    data = amazon_import.read_list(g)
    assert "/hz/wishlist/ls/259CZAROJDX8W" in seen[0] and data["items"][0]["asin"] == "B09XS7JWHH"
    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    it = service.add_item("https://www.google.com/url?q=https://www.bestbuy.com/site/sony-xm5/6505727.p&sa=D")
    assert it["store"] == "bestbuy.com" and it["price"] == 299.99


class _MLResp:
    def __init__(self, code, body): self.status_code, self._b = code, body
    def json(self): return self._b


def test_link_preview_fallback(monkeypatch):
    import curl_cffi.requests as creq
    calls = []
    answers = {}
    def get(url, params=None, headers=None, **k):
        calls.append(params["url"])
        return answers.get(params["url"], _MLResp(200, {"status": "fail", "message": "blocked"}))
    monkeypatch.setattr(creq, "get", get)
    monkeypatch.setattr(scraper, "_preview_used", {})
    monkeypatch.setattr(scraper, "_preview_refused", set())
    monkeypatch.setattr(scraper, "PREVIEW_ENABLED", True)
    def blocked(url): raise scraper.BlockedError("www.etsy.com blocked the request (HTTP 403).", url)
    monkeypatch.setattr(scraper, "fetch", blocked)
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    full = "https://www.etsy.com/listing/111111111/reindeer-mug"
    answers[full] = _MLResp(200, {"status": "success", "data": {"title": "Reindeer Mug - Etsy",
        "image": {"url": "https://i.etsystatic.com/mug.jpg"}, "price": "24.00", "currency": "USD"}})
    it = service.add_item(full)
    assert (it["name"], it["price"], it["image"], it["manual"]) == ("Reindeer Mug", 24.0, "https://i.etsystatic.com/mug.jpg", 2)
    assert "needs_details" not in it                    # nothing left to ask
    # name + photo but no price -> the box still opens, pre-filled
    part = "https://www.etsy.com/listing/222222222/wool-socks"
    answers[part] = _MLResp(200, {"status": "success", "data": {"title": "Cozy Wool Socks | Etsy", "image": {"url": "https://i.etsystatic.com/s.jpg"}}})
    it2 = service.add_item(part)
    assert it2["needs_details"] and it2["name"] == "Cozy Wool Socks" and it2["image"] and it2["manual"] == 1
    # the preview service got a block page too -> ignored
    bad = "https://www.etsy.com/listing/333333333/blocked-thing"
    answers[bad] = _MLResp(200, {"status": "success", "data": {"title": "Access Denied"}})
    it3 = service.add_item(bad)
    assert it3["needs_details"] and it3["name"] == "Blocked Thing" and it3["price"] is None
    # later price checks use the preview too, and pick up price changes
    answers[full] = _MLResp(200, {"status": "success", "data": {"title": "Reindeer Mug - Etsy", "price": "19.50"}})
    r = service.refresh_item(it["id"])
    assert r["price"] == 19.5 and r["manual"] == 2 and r["last_error"] is None
    # hand-typed items get upgraded when the preview finds a price
    answers[part] = _MLResp(200, {"status": "success", "data": {"title": "Cozy Wool Socks | Etsy", "price": "12"}})
    db.update_item(it2["id"], {"price": 15, "manual": 1})
    assert service.refresh_item(it2["id"])["price"] == 12
    # daily allowance: refreshes stop early, leaving room for new links
    monkeypatch.setattr(scraper, "PREVIEW_DAILY_LIMIT", len(calls) + 5)
    n = len(calls); service.refresh_item(it["id"]); assert len(calls) == n
    assert scraper.link_preview(full) is not None
    monkeypatch.setattr(scraper, "PREVIEW_ENABLED", False)
    assert scraper.link_preview(full) is None


def test_link_preview_retries_plain_when_rules_refused(monkeypatch):
    import curl_cffi.requests as creq
    seen = []
    def get(url, params=None, headers=None, **k):
        seen.append(dict(params))
        if any(key.startswith("data.") for key in params):
            return _MLResp(400, {"status": "fail", "code": "EINVALPARAMS", "message": "The request has been not processed."})
        return _MLResp(200, {"status": "success", "data": {"title": "Twisty Glass Straw: Handmade Eco-Friendly Reusable Straw - Etsy",
                                                          "image": {"url": "https://i.etsystatic.com/x/il_1080xN.jpg"}}})
    monkeypatch.setattr(creq, "get", get)
    monkeypatch.setattr(scraper, "_preview_used", {})
    monkeypatch.setattr(scraper, "_preview_refused", set())
    monkeypatch.setattr(scraper, "PREVIEW_ENABLED", True)
    p = scraper.link_preview("https://www.etsy.com/listing/1510349756/handmade-twisty-glass-straw-eco-friendly?ref=share_ios_native_control")
    assert len(seen) == 2 and "data.price.selector" in seen[0] and not any(k.startswith("data.") for k in seen[1])
    assert p.name == "Twisty Glass Straw: Handmade Eco-Friendly Reusable Straw" and p.image.endswith("il_1080xN.jpg") and p.price is None


def test_protected_sites_skip_straight_to_fill_in(monkeypatch):
    import curl_cffi.requests as creq
    calls = []
    def get(url, params=None, headers=None, **k):
        calls.append(params["url"])
        return _MLResp(400, {"status": "fail", "code": "EPROXYNEEDED", "message": "uses antibot protection"})
    monkeypatch.setattr(creq, "get", get)
    monkeypatch.setattr(scraper, "_preview_used", {})
    monkeypatch.setattr(scraper, "_preview_refused", {"etsy.com"})
    monkeypatch.setattr(scraper, "PREVIEW_ENABLED", True)
    monkeypatch.setattr(scraper, "ETSY_API_KEY", "")
    import time
    t = time.time()
    it = service.add_item("https://www.etsy.com/listing/1510349756/handmade-twisty-glass-straw-eco-friendly?ref=share_ios_native_control")
    assert it["needs_details"] and it["name"] == "Handmade Twisty Glass Straw Eco Friendly"
    assert calls == [] and time.time() - t < 1                     # no retries, no preview calls: instant
    # another protected site: one preview attempt, then remembered for next time
    def blocked(url): raise scraper.BlockedError("blocked", url)
    monkeypatch.setattr(scraper, "fetch", blocked)
    service.add_item("https://www.walmart.com/ip/cozy-blanket/123456789")
    service.add_item("https://www.walmart.com/ip/other-thing/987654321")
    assert len(calls) == 1


def test_snow_and_confetti_rules(monkeypatch):
    from datetime import date
    from app import accounts
    monkeypatch.setattr(accounts, "EFFECTS", "auto")
    fx = accounts.effect_for
    june, march = {"birthday": "1990-06-14"}, {"birthday": "1988-03-02"}
    dec = {"birthday": "1995-12-15"}
    assert fx(june, date(2026, 6, 1)) == "confetti" and fx(june, date(2026, 6, 30)) == "confetti"
    assert fx(june, date(2026, 7, 1)) is None and fx(march, date(2026, 6, 10)) is None
    assert fx(june, date(2026, 12, 5)) == "snow" and fx(None, date(2026, 12, 5)) == "snow"   # December: snow
    assert fx(None, date(2026, 11, 30)) is None                                               # no Christmas in November
    # December birthday: confetti until and including the day, then snow
    assert fx(dec, date(2026, 12, 1)) == "confetti" and fx(dec, date(2026, 12, 15)) == "confetti"
    assert fx(dec, date(2026, 12, 16)) == "snow" and fx(dec, date(2026, 12, 31)) == "snow"
    assert fx({"birthday": None}, date(2026, 3, 3)) is None
    monkeypatch.setattr(accounts, "EFFECTS", "off")
    assert fx(dec, date(2026, 12, 1)) is None
    monkeypatch.setattr(accounts, "EFFECTS", "confetti")
    assert fx(None, date(2026, 5, 5)) == "confetti"


def test_list_reports_effect(monkeypatch):
    from fastapi.testclient import TestClient
    from datetime import date
    from app import accounts
    from app.main import app
    monkeypatch.setattr(accounts, "EFFECTS", "auto")
    monkeypatch.setattr(accounts, "local_today", lambda: date(2026, 12, 10))
    with TestClient(app) as c, TestClient(app) as guest:
        signup(c, "decbaby")
        c.patch("/api/account", json={"birthday": "2001-12-20"})
        assert guest.get("/api/lists/decbaby").json()["effect"] == "confetti"
        assert guest.get("/api/me").json()["effect"] == "snow"                    # sign-in page
        monkeypatch.setattr(accounts, "local_today", lambda: date(2026, 12, 21))
        assert guest.get("/api/lists/decbaby").json()["effect"] == "snow"


def test_im_getting_this(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "claims.db"))
    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    monkeypatch.setattr(service, "_save_image", lambda i, u: u)
    with TestClient(app) as admin, TestClient(app) as me, TestClient(app) as mom, TestClient(app) as sis, TestClient(app) as guest:
        signup(admin, "boss"); signup(me, "trey"); signup(mom, "mom"); signup(sis, "sis")
        item = me.post("/api/items", json={"url": "https://www.bestbuy.com/site/sony-xm5/6505727.p"}).json()
        other = me.post("/api/items", json={"url": "https://electronics.sony.com/audio/headphones/wh1000xm5"}).json()
        iid = item["id"]
        # guests can look but not claim
        assert "claim" not in guest.get("/api/lists/trey").json()["items"][0]
        assert guest.get("/api/lists/trey").json()["can_claim"] is False
        assert guest.post(f"/api/items/{iid}/claim").status_code == 401
        # can't claim your own
        assert me.post(f"/api/items/{iid}/claim").status_code == 400
        # Mom claims; sister sees who; second claim refused
        assert mom.post(f"/api/items/{iid}/claim").json()["claim"] == {"mine": True, "by": "Mom"}
        seen = {i["id"]: i["claim"] for i in sis.get("/api/lists/trey").json()["items"]}
        assert seen[iid] == {"mine": False, "by": "Mom"} and seen[other["id"]] is None
        assert {i["id"]: i["claim"] for i in mom.get("/api/lists/trey").json()["items"]}[iid]["mine"] is True
        assert sis.post(f"/api/items/{iid}/claim").status_code == 409
        assert sis.delete(f"/api/items/{iid}/claim").status_code == 403          # only Mom (or the admin) can undo
        # the owner never receives anything about it, from any endpoint
        mine = me.get("/api/lists/trey").json()
        assert all("claim" not in i for i in mine["items"]) and mine["can_claim"] is False
        assert "claim" not in me.post(f"/api/items/{iid}/refresh").json()
        assert "Mom" not in me.get("/api/lists/trey").text
        assert me.delete(f"/api/items/{iid}/claim").status_code == 404           # can't peek by un-claiming either
        # Mom changes her mind; sister can then claim
        assert mom.delete(f"/api/items/{iid}/claim").json() == {"claim": None}
        assert sis.post(f"/api/items/{iid}/claim").status_code == 200
        # the admin can clear a claim (e.g. someone forgot)
        assert admin.delete(f"/api/items/{iid}/claim").status_code == 200
        assert {i["id"]: i["claim"] for i in sis.get("/api/lists/trey").json()["items"]}[iid] is None
        # deleting the item removes its claim
        mom.post(f"/api/items/{other['id']}/claim")
        me.delete(f"/api/items/{other['id']}")
        assert db.get_claim(other["id"]) is None


def test_guests_get_no_directory(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "dir.db"))
    with TestClient(app) as c, TestClient(app) as guest:
        signup(c, "dirperson")
        assert guest.get("/api/users").json() == []
        assert c.get("/api/users").json() == []                     # nobody connected yet (and you are not listed)
        assert guest.get("/api/lists/dirperson").status_code == 200          # links still work


def test_people_connections(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "people.db"))
    monkeypatch.setattr(accounts, "REQUIRE_INVITE", True)
    def names(c): return sorted(u["username"] for u in c.get("/api/users").json())
    with TestClient(app) as admin, TestClient(app) as trey, TestClient(app) as mom, \
         TestClient(app) as gf, TestClient(app) as bro, TestClient(app) as guest:
        signup(admin, "boss")                                                     # first account, no code needed
        def invited(client, name, by, email=""):
            code = by.post("/api/invites").json()["code"]
            r = client.post("/api/signup", json={"username": name, "display_name": name.title(), "password": "secret1",
                                                 "invite": code, "email": email})
            assert r.status_code == 200, r.text
        invited(trey, "trey", admin, "trey@x.io")
        invited(mom, "mom", trey, "mom@x.io")                                     # signing up with Trey's invite connects them
        invited(gf, "gf", trey, "gf@x.io")
        invited(bro, "bro", gf)                                                   # girlfriend's brother
        assert names(mom) == ["trey"]                                             # Mom doesn't see the girlfriend's brother
        assert names(bro) == ["gf"] and names(gf) == ["bro", "trey"]
        assert names(trey) == ["boss", "gf", "mom"]
        assert len(names(admin)) == 4                                             # the admin sees everyone
        assert guest.get("/api/users").json() == []
        # add by email: existing account -> connected right away (both ways)
        r = mom.post("/api/people", json={"email": "GF@x.io"}).json()
        assert r["added"][0]["username"] == "gf" and "mom" in names(gf)
        # add by email: no account -> invite tied to that email, prefilled, connects on sign-up
        r = mom.post("/api/people", json={"email": "aunt@x.io"}).json()
        code = r["invite"]["code"]
        chk = guest.get(f"/api/invites/check/{code}").json()
        assert chk == {"valid": True, "from": "Mom", "email": "aunt@x.io"}
        assert mom.post("/api/people", json={"email": "not-an-email"}).status_code == 400
        assert mom.post("/api/people", json={"email": "mom@x.io"}).status_code == 400   # yourself
        r = guest.post("/api/signup", json={"username": "aunt", "password": "secret1", "invite": code, "email": "aunt@x.io"})
        assert r.status_code == 200 and "aunt" in names(mom)
        # an existing account opening an invite link just connects
        code2 = bro.post("/api/invites").json()["code"]
        assert trey.post("/api/invites/accept", json={"code": code2}).json()["from"]["username"] == "bro"
        assert "trey" in names(bro)
        assert trey.post("/api/invites/accept", json={"code": code2}).status_code == 400   # used up
        # opening someone's list link connects you
        lst = bro.get("/api/lists/mom").json()
        assert lst["just_connected"] is True and "bro" in names(mom)
        assert bro.get("/api/lists/mom").json()["just_connected"] is False
        # removing: either side; opening the link again doesn't reconnect
        assert mom.delete("/api/people/bro").status_code == 200
        assert "bro" not in names(mom) and "mom" not in names(bro)
        assert bro.get("/api/lists/mom").json()["just_connected"] is False and "bro" not in names(mom)
        assert mom.delete("/api/people/bro").status_code == 404
        # leaving someone else's list works the same way
        assert gf.delete("/api/people/mom").status_code == 200 and "gf" not in names(mom)
        # adding them back on purpose reconnects
        mom.post("/api/people", json={"email": "gf@x.io"})
        assert "gf" in names(mom)
        people = mom.get("/api/people").json()
        assert {p["username"] for p in people["people"]} == set(names(mom)) and isinstance(people["invites"], list)


def test_existing_accounts_connected_to_their_inviter(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init()
    with db.conn() as c:   # pretend this database is from before connections existed
        c.execute("DROP TABLE connections")
        for i, (name, inv) in enumerate([("boss", None), ("trey", 1), ("mom", 2), ("stranger", 1)], start=1):
            c.execute("INSERT INTO users (id, username, display_name, password_hash, created_at, invited_by) VALUES (?,?,?,?,?,?)",
                      (i, name, name, "x", db.now(), inv))
    db.init()
    assert [p["username"] for p in db.people_of(2)] == ["boss", "mom"]
    assert [p["username"] for p in db.people_of(3)] == ["trey"]
    assert [p["username"] for p in db.people_of(4)] == ["boss"]


def test_admin_manages_anyones_people(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "admpeople.db"))
    monkeypatch.setattr(accounts, "REQUIRE_INVITE", False)
    accounts._fails.clear()
    with TestClient(app) as admin, TestClient(app) as mom, TestClient(app) as gf, TestClient(app) as bro, TestClient(app) as guest:
        signup(admin, "boss"); signup(mom, "mom"); signup(gf, "gf"); signup(bro, "bro")
        def names(c): return sorted(u["username"] for u in c.get("/api/users").json())
        admin.get("/api/lists/mom")
        assert names(mom) == []                                   # the admin opening a list doesn't connect them
        r = admin.get("/api/people?list=mom").json()
        assert r["owner"]["username"] == "mom" and r["people"] == []
        assert {u["username"] for u in r["others"]} == {"boss", "gf", "bro"}
        # connect Mom and the girlfriend from the admin's screen
        assert admin.post("/api/people", json={"username": "gf", "list": "mom"}).json()["added"][0]["username"] == "gf"
        assert names(mom) == ["gf"] and names(gf) == ["mom"]
        assert "gf" not in {u["username"] for u in admin.get("/api/people?list=mom").json()["others"]}
        # invite made for Mom connects the new person to Mom
        inv = admin.post("/api/people", json={"email": "aunt@x.io", "list": "mom"}).json()["invite"]
        guest.post("/api/signup", json={"username": "aunt", "password": "secret1", "invite": inv["code"]})
        assert "aunt" in names(mom)
        code = admin.post("/api/invites?list=mom").json()["code"]
        assert any(i["code"] == code for i in admin.get("/api/people?list=mom").json()["invites"])
        assert admin.delete(f"/api/invites/{code}?list=mom").status_code == 200
        # remove for her
        assert admin.delete("/api/people/gf?list=mom").status_code == 200 and names(mom) == ["aunt"]
        # nobody else can do this
        assert mom.get("/api/people?list=gf").status_code == 403
        assert mom.post("/api/people", json={"username": "bro"}).status_code == 403
        assert mom.post("/api/people", json={"username": "bro", "list": "gf"}).status_code == 403
        assert bro.delete("/api/people/aunt?list=mom").status_code == 403
        assert "others" not in mom.get("/api/people").json()


def test_groups(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import accounts
    from app.main import app
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "groups.db"))
    monkeypatch.setattr(accounts, "REQUIRE_INVITE", True)
    def names(c): return sorted(u["username"] for u in c.get("/api/users").json())
    def via(c): return {u["username"]: u["via"] for u in c.get("/api/users").json()}
    with TestClient(app) as admin, TestClient(app) as trey, TestClient(app) as mom, TestClient(app) as sam, \
         TestClient(app) as bro, TestClient(app) as guest, TestClient(app) as outsider:
        signup(admin, "boss")
        code = admin.post("/api/invites").json()["code"]
        trey.post("/api/signup", json={"username": "trey", "display_name": "Trey", "password": "secret1", "invite": code})
        g = trey.post("/api/groups", json={"name": "Trey's family"}).json()
        gid, link = g["id"], g["code"]
        assert g["can_manage"] and [m["username"] for m in g["members"]] == ["trey"]
        assert trey.post("/api/groups", json={"name": "  "}).status_code == 400
        # sign up straight from the group link: no other invite needed, joins the group
        assert guest.get(f"/api/groups/link/{link}").json() == {"valid": True, "name": "Trey's family", "members": 1}
        r = mom.post("/api/signup", json={"username": "mom", "display_name": "Mom", "password": "secret1", "group": link})
        assert r.status_code == 200, r.text
        assert names(mom) == ["trey"] and via(mom)["trey"] == ["Trey's family"]
        # any member can invite by email; no account -> invite that joins the group on sign-up
        inv = mom.post(f"/api/groups/{gid}/invite", json={"email": "aunt@x.io"}).json()["invite"]
        guest.post("/api/signup", json={"username": "aunt", "password": "secret1", "invite": inv["code"], "email": "aunt@x.io"})
        assert sorted(m["username"] for m in trey.get(f"/api/groups/{gid}").json()["members"]) == ["aunt", "mom", "trey"]
        assert names(guest) == ["mom", "trey"]                  # guest client is now aunt (signed in); sees the group
        # a second group: Sam's family (Trey is in both, Mom is not)
        code2 = trey.post("/api/invites").json()["code"]
        sam.post("/api/signup", json={"username": "sam", "display_name": "Sam", "password": "secret1", "invite": code2, "email": "sam@x.io"})
        g2 = sam.post("/api/groups", json={"name": "Sam's family"}).json()
        bro.post("/api/signup", json={"username": "bro", "display_name": "Bro", "password": "secret1", "group": g2["code"]})
        assert sam.post(f"/api/groups/{g2['id']}/invite", json={"email": "SAM@x.io"}).json()["added"]   # existing account: added
        trey.post("/api/groups/join", json={"code": g2["code"]})            # existing account opens the group link
        assert set(names(trey)) == {"aunt", "boss", "bro", "mom", "sam"}   # boss: Trey signed up with the admin's invite
        assert names(mom) == ["aunt", "trey"]                                # Mom doesn't see Sam's brother
        assert names(bro) == ["sam", "trey"] and "mom" not in names(bro)
        assert set(via(trey)["sam"]) == {"Sam's family", "people"}          # connected directly and via the group
        # only members (or the admin) can see a group; only its creator (or the admin) can manage it
        assert outsider.get(f"/api/groups/{gid}").status_code == 401
        assert bro.get(f"/api/groups/{gid}").status_code == 400
        assert mom.delete(f"/api/groups/{gid}/members/aunt").status_code == 400
        assert mom.patch(f"/api/groups/{gid}", json={"name": "x"}).status_code == 400
        assert admin.get(f"/api/groups/{gid}").json()["can_manage"] is True
        assert {x["name"] for x in admin.get("/api/groups").json()} == {"Trey's family", "Sam's family"}
        assert [x["name"] for x in mom.get("/api/groups").json()] == ["Trey's family"]
        # creator manages: rename, remove someone, new link (old one stops working)
        assert trey.patch(f"/api/groups/{gid}", json={"name": "Hall family"}).json()["name"] == "Hall family"
        trey.delete(f"/api/groups/{gid}/members/aunt")
        assert "aunt" not in names(mom)
        new = trey.post(f"/api/groups/{gid}/reset-link").json()["code"]
        assert new != link and guest.get(f"/api/groups/link/{link}").json()["valid"] is False
        assert outsider.post("/api/signup", json={"username": "late", "password": "secret1", "group": link}).status_code == 400
        # leaving
        assert bro.post(f"/api/groups/{g2['id']}/leave").status_code == 200 and "bro" not in names(trey)
        # deleting a group leaves everyone's lists alone
        assert sam.delete(f"/api/groups/{g2['id']}").status_code == 200
        assert "sam" in names(trey) and via(trey)["sam"] == ["people"]       # still connected directly
        assert sam.get(f"/api/groups/{g2['id']}").status_code == 400


def _game_setup(tmp_path, monkeypatch, dbname):
    from app import accounts
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / dbname))
    monkeypatch.setattr(accounts, "REQUIRE_INVITE", False)


def test_white_elephant_in_person(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    _game_setup(tmp_path, monkeypatch, "we1.db")
    with TestClient(app) as a, TestClient(app) as b, TestClient(app) as c, TestClient(app) as out:
        ua, ub, uc = signup(a, "ann"), signup(b, "ben"), signup(c, "cat")
        signup(out, "zed")
        g = a.post("/api/groups", json={"name": "Fam"}).json()
        b.post("/api/groups/join", json={"code": g["code"]}); c.post("/api/groups/join", json={"code": g["code"]})
        x = a.post(f"/api/groups/{g['id']}/exchanges", json={"name": "Xmas", "mode": "room", "price_limit": 25,
                                                           "max_steals": 2, "final_swap": True}).json()
        eid = x["id"]
        assert x["joined"] and x["is_host"] and x["price_limit"] == 25
        assert out.get(f"/api/exchanges/{eid}").status_code == 400             # not in the group
        assert b.post(f"/api/exchanges/{eid}/start").status_code == 400         # only the host starts
        b.post(f"/api/exchanges/{eid}/players", json={"playing": True})
        a.post(f"/api/exchanges/{eid}/players", json={"username": "cat", "playing": True})   # host adds Cat
        x = a.post(f"/api/exchanges/{eid}/start").json()
        assert x["status"] == "playing" and len(x["order"]) == 3
        ids = {p["name"]: p["id"] for p in x["order"]}
        cl = {ids["Ann"]: a, ids["Ben"]: b, ids["Cat"]: c}
        o = [p["id"] for p in x["order"]]
        p1, p2, p3 = (cl[i] for i in o)
        bystander = next(cl[i] for i in o[1:] if cl[i] is not a)                   # not the host, not up
        assert bystander.post(f"/api/exchanges/{eid}/open", json={}).status_code == 400   # not your turn
        x = p1.post(f"/api/exchanges/{eid}/open", json={"title": "Socks"}).json()
        assert x["actor"]["id"] == o[1] and x["gifts"][0]["title"] == "Socks"
        socks = x["gifts"][0]["id"]
        x = p2.post(f"/api/exchanges/{eid}/steal", json={"gift_id": socks}).json()   # steal: p1 moves again
        assert x["actor"]["id"] == o[0] and x["blocked_gift"] == socks
        assert p1.post(f"/api/exchanges/{eid}/steal", json={"gift_id": socks}).status_code == 400   # no steal-back
        x = p1.post(f"/api/exchanges/{eid}/open", json={}).json()             # opened, name it later
        assert x["actor"]["id"] == o[2] and x["turn"] == 2
        mug = next(gg for gg in x["gifts"] if gg["id"] != socks)["id"]
        assert p1.post(f"/api/exchanges/{eid}/name", json={"gift_id": mug, "title": "Mug"}).status_code == 200
        x = p3.post(f"/api/exchanges/{eid}/steal", json={"gift_id": socks}).json()   # 2nd steal: locked
        assert next(gg for gg in x["gifts"] if gg["id"] == socks)["locked"]
        assert x["actor"]["id"] == o[1]
        x = p2.post(f"/api/exchanges/{eid}/open", json={"title": "Candle"}).json()
        assert x["status"] == "final" and x["actor"]["id"] == o[0]
        assert p1.post(f"/api/exchanges/{eid}/steal", json={"gift_id": socks}).status_code == 400   # locked
        x = a.post(f"/api/exchanges/{eid}/undo").json()                        # host undoes the last open
        assert x["status"] == "playing" and len(x["gifts"]) == 2
        x = p2.post(f"/api/exchanges/{eid}/open", json={"title": "Candle"}).json()
        candle = next(gg for gg in x["gifts"] if gg["title"] == "Candle")["id"]
        x = p1.post(f"/api/exchanges/{eid}/steal", json={"gift_id": candle}).json()   # final swap
        assert x["status"] == "done"
        held = {gg["title"]: gg["holder"]["id"] for gg in x["gifts"]}
        assert held == {"Candle": o[0], "Mug": o[1], "Socks": o[2]}
        assert any(e["id"] == eid for e in b.get("/api/exchanges").json())


def test_white_elephant_online(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    _game_setup(tmp_path, monkeypatch, "we2.db")
    with TestClient(app) as a, TestClient(app) as b:
        ua, ub = signup(a, "ann"), signup(b, "ben")
        g = a.post("/api/groups", json={"name": "Fam"}).json()
        b.post("/api/groups/join", json={"code": g["code"]})
        eid = a.post(f"/api/groups/{g['id']}/exchanges", json={"mode": "online", "final_swap": False}).json()["id"]
        a.put(f"/api/exchanges/{eid}/gift", json={"title": "Lego set", "teaser": "Something to build", "price": 20})
        b.post(f"/api/exchanges/{eid}/players", json={"playing": True})
        assert "Still waiting on a gift from" in a.post(f"/api/exchanges/{eid}/start").json()["detail"]
        b.put(f"/api/exchanges/{eid}/gift", json={"title": "Puzzle", "teaser": "1000 pieces of fun"})   # adding a gift joins
        assert [gg["title"] for gg in b.get(f"/api/exchanges/{eid}").json()["gifts"]] == ["Puzzle"]   # can't see Ann's
        x = a.post(f"/api/exchanges/{eid}/start").json()
        first = a if x["order"][0]["name"] == "Ann" else b
        x = first.get(f"/api/exchanges/{eid}").json()
        others = [gg for gg in x["gifts"] if not gg["mine"]]
        assert others[0].get("title") is None and others[0]["teaser"] and "from" not in others[0]   # still wrapped
        mine = next(gg for gg in x["gifts"] if gg["mine"])
        assert first.post(f"/api/exchanges/{eid}/open", json={"gift_id": mine["id"]}).status_code == 400   # not your own
        x = first.post(f"/api/exchanges/{eid}/open", json={"gift_id": others[0]["id"]}).json()
        second = b if first is a else a
        x = second.post(f"/api/exchanges/{eid}/open", json={"gift_id": mine["id"]}).json()   # the last wrapped gift
        assert x["status"] == "done" and all(gg.get("from") for gg in x["gifts"])


def test_admin_adds_account_to_group(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    _game_setup(tmp_path, monkeypatch, "adm.db")
    with TestClient(app) as admin, TestClient(app) as a, TestClient(app) as b:
        signup(admin, "boss"); signup(a, "ann"); signup(b, "ben")
        g = a.post("/api/groups", json={"name": "Fam"}).json()
        assert a.get(f"/api/groups/{g['id']}").json()["addable"] == []          # only the admin gets the picker
        assert a.post(f"/api/groups/{g['id']}/invite", json={"username": "ben"}).status_code == 400
        v = admin.get(f"/api/groups/{g['id']}").json()
        assert {u["username"] for u in v["addable"]} == {"boss", "ben"}
        admin.post(f"/api/groups/{g['id']}/invite", json={"username": "ben"})
        assert "ann" in [u["username"] for u in b.get("/api/users").json()]
