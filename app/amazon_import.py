"""Import a shared Amazon wish list.

The person pastes the list's share link. We read the list page (and the "load more" pages Amazon
uses for long lists), show the items for them to pick, then add the picked ones as Amazon items.
"""
from __future__ import annotations

import logging
import re
import threading
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from . import db, scraper, service
from .scraper import FetchError, parse_price

log = logging.getLogger(__name__)

MAX_PAGES = 25          # Amazon shows ~10-25 items per page
MAX_ITEMS = 500
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
LIST_ID_RE = re.compile(r"/(?:hz/wishlist/(?:ls|genericItemsPage)|wishlist(?:/ls)?|registry/wishlist)/([A-Z0-9]{8,20})", re.I)
IMAGE_HOSTS = ("m.media-amazon.com", "images-na.ssl-images-amazon.com", "images-eu.ssl-images-amazon.com",
               "images-fe.ssl-images-amazon.com", "images.amazon.com")


class ImportError_(Exception):
    pass


def list_id(url: str) -> str | None:
    m = LIST_ID_RE.search(urlparse(url).path)
    return m.group(1).upper() if m else None


def _asin_from(el) -> str | None:
    for a in el.select("a[href]"):
        m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", a["href"])
        if m:
            return m.group(1)
    params = el.get("data-reposition-action-params") or ""
    m = re.search(r"ASIN:([A-Z0-9]{10})", params)
    return m.group(1) if m else None


def _big_image(src: str | None) -> str | None:
    # Amazon thumbnails look like .../I/abc._SS135_.jpg; dropping the size code gives the full picture
    if not src or src.startswith("data:"):
        return None
    return re.sub(r"\._[^/]*_\.(jpg|jpeg|png|webp)$", r".\1", src)


def parse_page(html: str, base: str) -> tuple[list[dict], str | None, str | None]:
    """Items on one page, the next page's address (None at the end), and the list's name."""
    soup = BeautifulSoup(html, "lxml")
    name_el = soup.select_one("#profile-list-name, #listTitle, .wl-list-name")
    list_name = name_el.get_text(" ", strip=True) if name_el else None
    rows = soup.select("li[data-itemid], li.g-item-sortable, div.g-item-sortable")
    items, seen = [], set()
    for row in rows:
        asin = _asin_from(row)
        if not asin or asin in seen:
            continue
        seen.add(asin)
        title_el = row.select_one("a[id^=itemName_], h2 a, h3 a")
        title = (title_el.get("title") or title_el.get_text(" ", strip=True)) if title_el else None
        price = parse_price(row.get("data-price")) if row.get("data-price") not in (None, "-Infinity") else None
        if price is None:
            pe = row.select_one("[id^=itemPrice_] .a-offscreen, .a-price .a-offscreen")
            price = parse_price(pe.get_text(strip=True)) if pe else None
        img = row.select_one("[id^=itemImage_] img, img")
        items.append({
            "asin": asin,
            "name": re.sub(r"\s+", " ", title).strip() if title else None,
            "price": price,
            "image": _big_image(img.get("src") if img else None),
        })
    nxt = None
    more = soup.select_one("input[name=showMoreUrl]")
    if more and more.get("value") and not soup.select_one("#endOfListMarker"):
        nxt = urljoin(base, more["value"])
    return items, nxt, list_name


def read_list(url: str, fetch=None) -> dict:
    """Read a shared wish list. Raises ImportError_ with a friendly message on problems."""
    fetch = fetch or scraper.fetch
    url = (url or "").strip()
    if not url.startswith("http"):
        url = "https://" + url
    url = scraper.unwrap_redirect(url)
    if not scraper.is_amazon_url(url):
        raise ImportError_("That isn't an Amazon link. Paste the share link of your Amazon wish list.")
    try:
        lid = list_id(url)
        if not lid and urlparse(url).netloc.lower() in ("a.co", "amzn.to", "amzn.eu", "amzn.asia"):
            final, _ = fetch(url)  # short share links: follow them to the real address first
            lid = list_id(final)
            url = final
        if not lid:
            raise ImportError_("That link isn't a wish list. On Amazon, open the list, tap Share, and copy that link.")
        p = urlparse(url)
        page = f"{p.scheme}://{p.netloc}/hz/wishlist/ls/{lid}?filter=unpurchased&sort=default&viewType=list"
        items, list_name, pages = [], None, 0
        seen = set()
        while page and pages < MAX_PAGES and len(items) < MAX_ITEMS:
            final, html = fetch(page)
            got, page, name = parse_page(html, final)
            list_name = list_name or name
            pages += 1
            if pages == 1 and not got and ("ap/signin" in final or "signin" in html[:5000].lower()):
                raise ImportError_("That list is private. On Amazon, change the list to Shared or Public, then try again.")
            for it in got:
                if it["asin"] not in seen:
                    seen.add(it["asin"])
                    items.append(it)
    except scraper.BlockedError:
        raise ImportError_("Amazon showed a bot check, so the list couldn't be read right now. "
                           "Try again in a few minutes.")
    except FetchError as e:
        raise ImportError_(f"Couldn't read the list: {e}")
    if not items:
        raise ImportError_("No items found. Check that the list is Shared or Public and has items on it.")
    host = urlparse(url).netloc
    for it in items:
        it["url"] = f"https://{host}/dp/{it['asin']}"
    return {"list_name": list_name, "items": items[:MAX_ITEMS]}


def existing_asins(user_id: int) -> set[str]:
    out = set()
    for it in db.all_items(user_id):
        for u in (it.get("amazon_url"), it.get("track_url"), it.get("source_url")):
            m = re.search(r"/dp/([A-Z0-9]{10})", u or "")
            if m:
                out.add(m.group(1))
    return out


def _safe_image(url: str | None) -> str | None:
    """Only download pictures from Amazon's own image servers (the item list comes back from the browser)."""
    if not url:
        return None
    p = urlparse(url)
    return url if p.scheme == "https" and p.netloc in IMAGE_HOSTS else None


def import_items(user_id: int, picked: list[dict], host: str = "www.amazon.com") -> dict:
    have = existing_asins(user_id)
    if not re.fullmatch(r"(www\.)?amazon\.[a-z.]{2,10}", host or ""):
        host = "www.amazon.com"
    added, skipped, new_ids = 0, 0, []
    for it in picked[:MAX_ITEMS]:
        asin = str(it.get("asin") or "").upper()
        if not ASIN_RE.match(asin) or asin in have:
            skipped += 1
            continue
        have.add(asin)
        url = f"https://{host}/dp/{asin}"
        try:
            price = float(it["price"]) if it.get("price") not in (None, "") else None
        except (TypeError, ValueError):
            price = None
        if price is not None and not (0 < price < 1_000_000):
            price = None
        name = str(it.get("name") or "").strip()[:300] or f"Amazon item {asin}"
        item_id = db.insert_item({
            "user_id": user_id, "source_url": url, "track_url": url, "amazon_url": url,
            "store": scraper.store_name(url), "name": name, "price": price, "currency": "USD",
            "image": _safe_image(it.get("image")), "last_checked": db.now(),
            "notes": "", "manual": 0,
        })
        if price:
            db.add_price(item_id, price, None)
        new_ids.append(item_id)
        added += 1
    # Save pictures in the background so a big import doesn't make the person wait
    def save_pictures():
        for iid in new_ids:
            item = db.get_item(iid)
            if item and item.get("image") and not item["image"].startswith("/images/"):
                local = service._save_image(iid, item["image"])
                if local != item["image"]:
                    db.update_item(iid, {"image": local})
    if new_ids:
        threading.Thread(target=save_pictures, daemon=True).start()
    return {"added": added, "skipped": skipped}
