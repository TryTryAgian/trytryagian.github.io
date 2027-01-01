#!/usr/bin/env python3
"""
Scrapes product listings from multiple supplier websites and writes
catalog-data.json in the multi-supplier format the inventory app expects:

  {
    "updatedAt": "YYYY-MM-DD",
    "suppliers": [
      {"supplierName": "...", "supplierWebsite": "...", "products": [...]},
      ...
    ]
  }

Handlers are per PLATFORM, not per supplier - "logate" works for any store
built on Logate's "virtual store" product, not just ברנד specifically, the
same way "magento" works for any Magento store, not just ERCO specifically:
  - "magento" : Magento 2 standard category pages (e.g. erco.co.il)
  - "logate"  : Logate Technologies' ASP-based "virtual store" platform,
                ProdId-driven (e.g. brandtools.co.il)
  - "konimbo" : Konimbo platform, /items/{id}-slug URLs (e.g. dror-tools.co.il)
  - "shopify" : Shopify stores - uses the public /products.json storefront
                feed (no HTML parsing needed, most reliable handler here).
                Point category URLs at "<collection-url>/products.json"
                instead of the normal page URL.
  - "woocommerce": WordPress + WooCommerce stores - uses the public Store API
                feed /wp-json/wc/store/v1/products (e.g. selaram.co.il).
  - "generic" : best-effort fallback for any other site - tries to read
                embedded JSON-LD Product schema (many modern e-commerce
                platforms include this for Google/SEO purposes). Use this
                handler as a starting point for a brand-new supplier; if a
                site has no JSON-LD, a dedicated platform handler needs to
                be added (same as "logate" and "konimbo" were added here).

PROTECTION: a supplier that comes back empty or much smaller than in the live
catalog-data.json (under 80%), or whose pages partly failed to load, keeps the
products it missed from that previous list, so one bad week never wipes a supplier.
Busy answers (503 etc.) are retried twice, and suppliers run side by side.

Run manually:  python scripts/update_catalog.py
Run automatically by: .github/workflows/update-catalog.yml

WHICH SUPPLIERS ARE SCRAPED IS NOT HARDCODED HERE - see suppliers-config.json
(repo root). Adding a new supplier whose platform matches one of the handlers
above is a config-only change - edit that JSON file (e.g. directly on GitHub's
web editor), no code changes needed. Adding a supplier on a genuinely new
platform (none of the existing handlers match, confirmed via the test_url
workflow input) DOES need a new handler function written below - that part
still needs someone who can code.

NOTE: neither the ERCO Magento logic nor the Brand/Konimbo/Shopify handlers
were verified against a live network connection while writing them (no
internet access was available in the coding environment). Each has already
needed at least one correction after its first real run (see git history) -
if a newly-added supplier or handler comes back with 0 products, or names/
prices look wrong, that's expected-possible on a first try; paste the
Action's log output back for a quick fix.
"""
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

# Force stdout to flush every line (like stderr already does by default). Without this,
# progress lines can get buffered and appear "late" relative to error lines in the GitHub
# Actions log, making the log look chronologically scrambled even though nothing is actually
# wrong with execution order.
sys.stdout.reconfigure(line_buffering=True)

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept-Language": "he-IL,he;q=0.9,en;q=0.8",
}

TOOL_KEYWORDS = ["כלי", "מברג", "פלייר", "מקדח", "משחזת", "רב מודד", "צבת",
                  "מד ", "בודק", "רולטקה", "פלס", "מפוח", "מסור", "פטיש",
                  "מברגה", "פטישון", "רתכת", "מדחס", "מכונת"]

SUPPLIERS_CONFIG_FILE = "suppliers-config.json"


def load_suppliers():
    """Suppliers live in suppliers-config.json (repo root), not hardcoded here, so
    adding one whose platform is already supported doesn't require touching this
    script at all - see that file's _readme for how."""
    with open(SUPPLIERS_CONFIG_FILE, encoding="utf-8") as f:
        data = json.load(f)
    return data["suppliers"]


# ---------------- shared helpers ----------------

def guess_category(name):
    return "tool" if any(k in name for k in TOOL_KEYWORDS) else "material"


def guess_unit(name):
    if "כבל" in name or ("חוט" in name and "יח" not in name):
        return "מ'"
    return "יח'"


def parse_price_text(text):
    if not text:
        return None
    cleaned = re.sub(r"[^\d.]", "", text)
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


class BudgetExceeded(Exception):
    """This supplier used up its share of the run's time (see SUPPLIER_TIME_BUDGET).
    Whatever was read so far is kept, and the rest comes from the previous catalog."""


# A busy server answers these ("try again later"). On Dec 27 2026 ERCO answered
# 503 to about half the requests, the pages were skipped, and its list fell from
# 3,604 products to 2,212 although nothing was removed from the site.
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_WAITS = [20, 60]  # seconds before the 2nd and 3rd try


def fetch(url, session):
    deadline = getattr(session, "deadline", None)
    last_err = None
    for attempt in range(len(RETRY_WAITS) + 1):
        if deadline and time.time() > deadline:
            raise BudgetExceeded(f"time budget used up before {url}")
        try:
            resp = session.get(url, headers={**HEADERS, **getattr(session, "extra_headers", {})}, timeout=25)
        except (requests.ConnectionError, requests.Timeout) as e:
            last_err = e
            resp = None
        if resp is not None and resp.status_code not in RETRY_STATUS:
            break
        if resp is not None:
            last_err = requests.HTTPError(f"{resp.status_code} for url: {url}", response=resp)
        session.busy_count = getattr(session, "busy_count", 0) + 1
        if attempt == len(RETRY_WAITS):
            raise last_err
        wait = RETRY_WAITS[attempt]
        ra = resp.headers.get("Retry-After", "") if resp is not None else ""
        if ra.isdigit():
            wait = min(max(wait, int(ra)), 120)
        time.sleep(wait)
    if attempt:
        session.recovered_count = getattr(session, "recovered_count", 0) + 1
    resp.raise_for_status()
    # Some sites (especially older/legacy platforms) don't declare their character
    # encoding correctly in the response headers, causing requests to guess wrong
    # and mangle Hebrew text. Sniff the real encoding from the content bytes instead
    # of trusting a missing/unreliable header - this fixes it for any such site,
    # not just a specific one.
    if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "ascii"):
        resp.encoding = resp.apparent_encoding
    return resp.text


# ---------------- handler: magento (ERCO) ----------------

def extract_image_magento(item):
    img_el = item.select_one("img.product-image-photo") or item.select_one(".product-image-photo img")
    if not img_el:
        bad_words = ["badge", "label", "ribbon", "sale", "discount", "promo", "popup", "banner"]
        for candidate in item.select("img"):
            cls = " ".join(candidate.get("class", [])).lower()
            alt = (candidate.get("alt") or "").lower()
            if any(w in cls or w in alt for w in bad_words):
                continue
            img_el = candidate
            break
    if not img_el:
        return ""
    return img_el.get("src") or img_el.get("data-src") or img_el.get("data-original") or ""


def extract_sku_magento(item, href, block_text):
    m = re.search(r'מק"?ט[:\s]*([A-Za-z0-9\-\._+]+)', block_text)
    if m:
        return m.group(1)
    m2 = re.search(r"/([A-Za-z0-9\-\._+]+)\.html", href or "")
    if m2:
        return m2.group(1)
    return ""


def scrape_magento(html, url):
    products = []
    soup = BeautifulSoup(html, "html.parser")

    items = soup.select("li.product-item")
    if not items:
        items = soup.select(".products.list.items .item.product")
    if not items:
        price_nodes = soup.select("[data-price-amount]")
        seen = set()
        items = []
        for node in price_nodes:
            parent = node.find_parent("li") or node.find_parent("div", class_=re.compile("product"))
            if parent and id(parent) not in seen:
                seen.add(id(parent))
                items.append(parent)

    for item in items:
        try:
            link_el = item.select_one("a.product-item-link") or item.select_one("a[href]")
            if not link_el:
                continue
            name = link_el.get_text(strip=True)
            href = link_el.get("href")
            if not name or not href:
                continue

            image = extract_image_magento(item)

            price = None
            price_el = item.select_one("[data-price-amount]")
            if price_el and price_el.has_attr("data-price-amount"):
                try:
                    price = float(price_el["data-price-amount"])
                except ValueError:
                    price = None
            if price is None:
                price_text_el = item.select_one(".price")
                price = parse_price_text(price_text_el.get_text() if price_text_el else None)

            block_text = item.get_text(" ", strip=True)
            sku = extract_sku_magento(item, href, block_text)

            prod = {
                "name": name,
                "sku": sku,
                "category": guess_category(name),
                "unit": guess_unit(name),
                "price": price,
                "imageUrl": image,
                "productUrl": href,
            }
            # "החל מ" (from) price = a product with options; its options are read
            # from its own page later (magento_fill_options), then this mark is dropped
            if "החל מ" in block_text or "לבחירה" in name:
                prod["_options"] = True
            products.append(prod)
        except Exception as e:
            print(f"  !! skipped one item: {e}", file=sys.stderr)
            continue
    return products


def magento_options_from_page(html):
    """ERCO shows a product's options on its page as a "בחירת דגם" table
    (.configurable-list): one row per option with its SKU, name, attribute
    values (current, colour, depth...), price and stock."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for row in soup.select(".configurable-list .row-config"):
        sku_el = row.select_one(".conf-sku")
        sku = re.sub(r"^\s*מקט:\s*", "", sku_el.get_text(" ", strip=True)) if sku_el else ""
        sku = sku.replace("מקט:", "").strip()
        name_a = row.select_one(".conf-name a")
        name = name_a.get_text(" ", strip=True) if name_a else ""
        attrs = [re.sub(r"^[.\s]+|[.\s]+$", "", v.get_text(" ", strip=True)) for v in row.select(".conf-attr .att-value")]
        attrs = [a for a in attrs if a]
        title = " / ".join(attrs) or name
        if not title:
            continue
        price = None
        pe = row.select_one(".price-final_price .price") or row.select_one(".price")
        if pe:
            price = parse_price_text(pe.get_text())
        v = {"t": title}
        if sku:
            v["s"] = sku
        if price:
            v["p"] = price
        if row.select_one(".stock.unavailable"):
            v["a"] = 0
        if name and name != title:
            v["n"] = name
        if name_a and name_a.get("href"):
            v["u"] = name_a["href"].strip()
        out.append(v)
    # the same attribute value on two rows (e.g. two boxes both 150mm) can't tell
    # them apart, so those options go by their own full names
    titles = [v["t"] for v in out]
    if len(set(titles)) < len(titles):
        for v in out:
            if v.get("n"):
                v["t"] = v["n"]
    return out


def magento_fill_options(products, session, max_pages=1200):
    marked = [p for p in products if p.pop("_options", False)]
    done = 0
    for p in marked[:max_pages]:
        try:
            opts = magento_options_from_page(fetch(p["productUrl"], session))
        except BudgetExceeded:
            for q in marked[marked.index(p):]:
                q["_opt_failed"] = True
            break
        except Exception as e:
            print(f"  !! options page failed {p['productUrl']}: {e}", file=sys.stderr)
            p["_opt_failed"] = True
            opts = []
        if len(opts) > 1:
            p["variants"] = opts
            done += 1
        elif len(opts) == 1 and not p.get("price") and opts[0].get("p"):
            p["price"] = opts[0]["p"]
        time.sleep(0.6)
    print(f"  options read for {done} of {len(marked)} products marked 'from' price")


# ---------------- handler: logate (Logate Technologies' "virtual store" platform) ----------------

def scrape_logate(html, url):
    soup = BeautifulSoup(html, "html.parser")
    groups = {}  # ProdId -> accumulated fields

    for a in soup.select('a[href*="ProductInfo.asp"]'):
        href = a.get("href", "")
        m = re.search(r"ProdId=(\d+)", href)
        if not m:
            continue
        pid = m.group(1)
        g = groups.setdefault(pid, {
            "name": None, "image": None, "price": None, "model": None,
            "productUrl": f"https://www.brandtools.co.il/ProductInfo.asp?ProdId={pid}",
        })

        img = a.find("img")
        if img and not g["image"]:
            src = img.get("src") or img.get("data-src") or ""
            if "ProductsImages/s250/" in src:
                g["image"] = src if src.startswith("http") else "https://www.brandtools.co.il" + src

        text = a.get_text(strip=True)
        if text and text != "פרטים נוספים" and not g["name"]:
            g["name"] = text

        if g["price"] is None or g["model"] is None:
            parent = a.find_parent(["div", "li", "td", "tr"]) or a.parent
            block_text = parent.get_text(" ", strip=True) if parent else ""
            if g["model"] is None:
                mm = re.search(r"דגם:\s*([^\s₪]+(?:\s[^\s₪]+)*?)(?:\s{2,}|₪|$)", block_text)
                if mm:
                    g["model"] = mm.group(1).strip()
            if g["price"] is None:
                pm = re.search(r"₪\s*([\d,]+)", block_text)
                if pm:
                    try:
                        g["price"] = float(pm.group(1).replace(",", ""))
                    except ValueError:
                        pass

    products = []
    for pid, g in groups.items():
        if not g["name"]:
            continue
        products.append({
            "name": g["name"],
            "sku": g["model"] or pid,
            "category": guess_category(g["name"]),
            "unit": "יח'",
            "price": g["price"],
            "imageUrl": g["image"] or "",
            "productUrl": g["productUrl"],
        })
    return products


# ---------------- handler: konimbo (Konimbo platform) ----------------

def scrape_konimbo(html, url):
    soup = BeautifulSoup(html, "html.parser")
    groups = {}  # product id (from /items/{id}-slug) -> accumulated fields
    base_match = re.match(r"(https?://[^/]+)", url)
    base = base_match.group(1) if base_match else ""

    # this hidden data blob (sku + stock flag + price + another flag, no separators when
    # concatenated) sometimes ends up inside the same anchor as the product name - strip it
    # out wherever it appears rather than trusting anchor text as-is
    JUNK_RE = re.compile(r"[A-Za-z0-9._\-]{2,24}\s*out_of_stock\s*(?:true|false)?\s*[\d.]*\s*(?:true|false)?", re.I)

    for a in soup.select('a[href*="/items/"]'):
        # Konimbo pads the link with spaces and a newline ("site.co.il  /items/..\n");
        # left in, the browser can't open it
        href = re.sub(r"\s+", "", a.get("href", ""))
        m = re.search(r"/items/(\d+)-", href)
        if not m:
            continue
        pid = m.group(1)
        full_href = href if href.startswith("http") else (base + href)
        g = groups.setdefault(pid, {"name": None, "image": None, "price": None, "sku": None, "productUrl": full_href})

        img = a.find("img")
        if img:
            if not g["image"]:
                src = img.get("src") or img.get("data-src") or ""
                if src:
                    g["image"] = src if src.startswith("http") else (base + src)
            # the image's alt text is the most reliable source for the real product name -
            # it doesn't carry the hidden data-blob text that anchor.get_text() picks up
            alt = (img.get("alt") or "").strip()
            if alt and not g["name"]:
                g["name"] = alt

        if not g["name"]:
            raw_text = a.get_text(" ", strip=True)
            cleaned = JUNK_RE.sub(" ", raw_text)
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" -")
            if cleaned and len(cleaned) > 2:
                g["name"] = cleaned

        if g["price"] is None or g["sku"] is None:
            parent = a.find_parent(["div", "li", "article"]) or a.parent
            block_text = parent.get_text(" ", strip=True) if parent else ""
            if g["price"] is None:
                pm = re.search(r"מחיר\s*([\d,]+)\s*₪", block_text)
                if pm:
                    try:
                        g["price"] = float(pm.group(1).replace(",", ""))
                    except ValueError:
                        pass
            if g["sku"] is None:
                # Konimbo tends to render a SKU-like code right before an "out_of_stock" flag
                sm = re.search(r"\b([A-Za-z0-9._\-]{3,24})\s+out_of_stock\b", block_text)
                if sm:
                    g["sku"] = sm.group(1)

    products = []
    for pid, g in groups.items():
        name = g["name"]
        if not name:
            continue
        # final safety net in case any junk still slipped through into the chosen name
        name = JUNK_RE.sub(" ", name)
        name = re.sub(r"\s+", " ", name).strip(" -")
        if not name or len(name) < 2:
            continue
        products.append({
            "name": name,
            "sku": g["sku"] or pid,
            "category": guess_category(name),
            "unit": "יח'",
            "price": g["price"],
            "imageUrl": g["image"] or "",
            "productUrl": g["productUrl"],
        })
    return products


# ---------------- handler: shopify (public /products.json feed) ----------------
# Point category URLs at "<collection-url>/products.json" instead of the normal
# page URL - Shopify exposes this storefront JSON feed publicly on most stores,
# with no parsing needed at all. This is the most reliable handler here.

def scrape_shopify(raw_text, url):
    try:
        data = json.loads(raw_text)
    except Exception as e:
        print(f"  !! not valid JSON (is this really a /products.json URL?): {e}", file=sys.stderr)
        return []
    base_match = re.match(r"(https?://[^/]+)", url)
    base = base_match.group(1) if base_match else ""

    products = []
    for p in data.get("products", []):
        name = p.get("title", "")
        if not name:
            continue
        variants = p.get("variants") or [{}]
        first = variants[0] if variants else {}
        price = None
        if first.get("price") is not None:
            try:
                price = float(first["price"])
            except (TypeError, ValueError):
                price = None
        sku = first.get("sku") or ""
        images = p.get("images") or []
        image = ""
        if images and images[0].get("src"):
            image = images[0]["src"]
        elif p.get("image") and p["image"].get("src"):
            image = p["image"]["src"]
        handle = p.get("handle", "")
        product_url = f"{base}/products/{handle}" if base and handle else ""
        item = {
            "name": name,
            "sku": sku or str(p.get("id", "")),
            "category": guess_category(name),
            "unit": "יח'",
            "price": price,
            "imageUrl": image,
            "productUrl": product_url,
        }
        # products with options (current rating, poles, colour, size...): keep every
        # option with its own name, SKU, price and stock, so the app can let him pick
        if len(variants) > 1:
            item["variants"] = [v for v in (_shopify_variant(v, image) for v in variants) if v]
            if len(item["variants"]) < 2:
                del item["variants"]
        products.append(item)
    return products


def _shopify_variant(v, product_image):
    title = (v.get("title") or "").strip()
    if not title or title.lower() == "default title":
        return None
    out = {"t": title}
    if v.get("sku"):
        out["s"] = str(v["sku"]).strip()
    try:
        pr = float(v.get("price")) if v.get("price") is not None else None
    except (TypeError, ValueError):
        pr = None
    if pr:
        out["p"] = pr
    if v.get("available") is False:
        out["a"] = 0
    if v.get("id"):
        out["id"] = v["id"]
    img = (v.get("featured_image") or {}).get("src") if isinstance(v.get("featured_image"), dict) else None
    if img and img != product_image:
        out["i"] = img
    return out


def shopify_page_url(url, page):
    """Same /products.json URL with page=N set (Shopify returns at most `limit`
    products per call, max 250)."""
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query) if k != "page"]
    q.append(("page", str(page)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))


def shopify_more_pages(url, first_count, session, max_pages=20, delay=2):
    """A Shopify collection with more products than `limit` used to be silently
    cut at the first page. Keep asking for page 2, 3... while pages come back full."""
    m = re.search(r"[?&]limit=(\d+)", url)
    limit = int(m.group(1)) if m else 30  # Shopify's default page size
    extra = []
    count, page = first_count, 2
    while count >= limit and page <= max_pages:
        time.sleep(delay)
        page_url = shopify_page_url(url, page)
        try:
            more = scrape_shopify(fetch(page_url, session), page_url)
        except BudgetExceeded:
            raise
        except Exception as e:
            print(f"  !! failed to fetch page {page} of {url}: {e}", file=sys.stderr)
            session.failed_pages = getattr(session, "failed_pages", 0) + 1
            break
        print(f"  ... page {page}: {len(more)} more")
        extra += more
        count, page = len(more), page + 1
    return extra


# ---------------- handler: woocommerce (WordPress + WooCommerce Store API) ----------------
# WooCommerce stores expose a public JSON feed of their catalog, the way Shopify
# does: /wp-json/wc/store/v1/products. Point category URLs at
#   <site>/wp-json/wc/store/v1/products?category=<category id>&per_page=100
# (the category's subcategories are included). Category ids are listed at
#   <site>/wp-json/wc/store/v1/products/categories?parent=0
# selaram.co.il moved from Konimbo to WooCommerce in Dec 2026.

def _wc_money(value, minor):
    if value in (None, ""):
        return None
    try:
        v = float(value) / (10 ** int(minor or 0))
    except (TypeError, ValueError):
        return None
    return round(v, 2) if v > 0 else None


def scrape_woocommerce(raw_text, url):
    try:
        data = json.loads(raw_text)
    except Exception as e:
        snippet = re.sub(r"\s+", " ", raw_text[:400])
        print(f"  !! not valid JSON (is this really a /wp-json/wc/store/v1/products URL?): {e} | the site sent: {snippet}", file=sys.stderr)
        return []
    if not isinstance(data, list):
        print(f"  !! unexpected reply (not a product list): {str(data)[:200]}", file=sys.stderr)
        return []
    products = []
    for p in data:
        if not isinstance(p, dict):
            continue
        name = BeautifulSoup(p.get("name") or "", "html.parser").get_text(" ", strip=True)
        if not name:
            continue
        prices = p.get("prices") or {}
        minor = prices.get("currency_minor_unit", 2)
        price = _wc_money(prices.get("price"), minor)
        images = p.get("images") or []
        image = images[0].get("src", "") if images and isinstance(images[0], dict) else ""
        cats = " ".join(c.get("name", "") for c in (p.get("categories") or []) if isinstance(c, dict))
        item = {
            "name": name,
            "sku": (p.get("sku") or "").strip() or str(p.get("id", "")),
            "category": "tool" if "כלי עבודה" in cats else guess_category(name),
            "unit": guess_unit(name),
            "price": price,
            "imageUrl": image,
            "productUrl": p.get("permalink") or "",
        }
        vars_ = p.get("variations") or []
        if p.get("type") == "variable" and len(vars_) > 1:
            # options are read afterwards (woocommerce_fill_variants); keep what's needed
            terms = {}
            for a in p.get("attributes") or []:
                for t in a.get("terms") or []:
                    if t.get("slug"):
                        terms[t["slug"]] = t.get("name") or t["slug"]
            item["_wc"] = {"id": p.get("id"), "minor": minor, "image": image,
                           "vars": [(v.get("id"), " / ".join(
                               terms.get(a.get("value"), a.get("value") or "")
                               for a in (v.get("attributes") or []) if a.get("value")))
                               for v in vars_ if isinstance(v, dict)]}
        products.append(item)
    return products


def woocommerce_page_url(url, page):
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query) if k != "page"] + [("page", str(page))]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))


def woocommerce_more_pages(url, first_count, session, max_pages=60, delay=2):
    m = re.search(r"[?&]per_page=(\d+)", url)
    per_page = int(m.group(1)) if m else 10  # the Store API's default page size
    extra = []
    count, page = first_count, 2
    while count >= per_page and page <= max_pages:
        time.sleep(delay)
        page_url = woocommerce_page_url(url, page)
        try:
            more = scrape_woocommerce(fetch(page_url, session), page_url)
        except BudgetExceeded:
            raise
        except Exception as e:
            print(f"  !! failed to fetch page {page} of {url}: {e}", file=sys.stderr)
            session.failed_pages = getattr(session, "failed_pages", 0) + 1
            break
        print(f"  ... page {page}: {len(more)} more")
        extra += more
        count, page = len(more), page + 1
    return extra


def woocommerce_fill_variants(products, website, session, delay=2, max_products=800):
    """A variable product (sizes, colours...) shows only its lowest price in the
    list. Read its options with their own SKU, price and stock."""
    marked = [p for p in products if p.get("_wc")]
    base = website.rstrip("/")
    done = 0
    for p in marked[:max_products]:
        info = p.pop("_wc")
        url = f"{base}/wp-json/wc/store/v1/products?type=variation&parent={info['id']}&per_page=100"
        try:
            rows = json.loads(fetch(url, session))
        except BudgetExceeded:
            p["_opt_failed"] = True
            break
        except Exception as e:
            print(f"  !! options failed for {p['productUrl']}: {e}", file=sys.stderr)
            p["_opt_failed"] = True
            time.sleep(delay)
            continue
        by_id = {r.get("id"): r for r in rows if isinstance(r, dict)}
        out = []
        for vid, title in info["vars"]:
            r = by_id.get(vid)
            if not r:
                continue
            if not title:
                title = (r.get("variation") or "").strip() if isinstance(r.get("variation"), str) else ""
            if not title:
                continue
            v = {"t": title}
            if (r.get("sku") or "").strip():
                v["s"] = r["sku"].strip()
            pr = _wc_money((r.get("prices") or {}).get("price"), info["minor"])
            if pr:
                v["p"] = pr
            if r.get("is_in_stock") is False:
                v["a"] = 0
            imgs = r.get("images") or []
            img = imgs[0].get("src") if imgs and isinstance(imgs[0], dict) else None
            if img and img != info["image"]:
                v["i"] = img
            out.append(v)
        if len(out) > 1:
            p["variants"] = out
            done += 1
        time.sleep(delay)
    for p in products:
        p.pop("_wc", None)
    print(f"  options read for {done} of {len(marked)} products with options")


def magento_more_pages(url, first_page, session, max_pages=30, delay=2):
    """Magento category pages show one page of products (ERCO: 40), so every
    bigger category was cut at 40 before. Walk ?p=2, 3... until a page adds no
    new products (Magento repeats the last page when p goes past the end)."""
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    if len(first_page) < 12:
        return []
    seen = {p["sku"] or p["name"] for p in first_page}
    extra = []
    for page in range(2, max_pages + 1):
        parts = urlsplit(url)
        q = [(k, v) for k, v in parse_qsl(parts.query) if k != "p"] + [("p", str(page))]
        page_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))
        time.sleep(delay)
        try:
            more = scrape_magento(fetch(page_url, session), page_url)
        except BudgetExceeded:
            raise
        except Exception as e:
            print(f"  !! failed to fetch page {page} of {url}: {e}", file=sys.stderr)
            session.failed_pages = getattr(session, "failed_pages", 0) + 1
            break
        new = [p for p in more if (p["sku"] or p["name"]) not in seen]
        if not new:
            break
        seen.update(p["sku"] or p["name"] for p in new)
        print(f"  ... page {page}: {len(new)} more")
        extra += new
        if len(more) < len(first_page):
            break
    return extra


def konimbo_more_pages(url, first_page, session, max_pages=40, delay=1.5):
    """Konimbo category pages show one page of products (dror-tools: 40,
    etzhaoren: 12) and the rest sit behind ?page=2, 3... Walk them until a page
    adds no new products."""
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    if len(first_page) < 8:
        return []
    seen = {p["sku"] or p["name"] for p in first_page}
    extra = []
    for page in range(2, max_pages + 1):
        parts = urlsplit(url)
        q = [(k, v) for k, v in parse_qsl(parts.query) if k != "page"] + [("page", str(page))]
        page_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))
        time.sleep(delay)
        try:
            more = scrape_konimbo(fetch(page_url, session), page_url)
        except BudgetExceeded:
            raise
        except Exception as e:
            print(f"  !! failed to fetch page {page} of {url}: {e}", file=sys.stderr)
            session.failed_pages = getattr(session, "failed_pages", 0) + 1
            break
        new = [p for p in more if (p["sku"] or p["name"]) not in seen]
        if not new:
            break
        seen.update(p["sku"] or p["name"] for p in new)
        print(f"  ... page {page}: {len(new)} more")
        extra += new
    return extra


# ---------------- handler: generic (JSON-LD fallback, for future suppliers) ----------------

def _ldjson_to_product(p):
    offers = p.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    price = offers.get("price")
    try:
        price = float(price) if price is not None else None
    except (TypeError, ValueError):
        price = None
    image = p.get("image")
    if isinstance(image, list):
        image = image[0] if image else ""
    name = p.get("name") or ""
    return {
        "name": name,
        "sku": p.get("sku") or p.get("mpn") or "",
        "category": guess_category(name),
        "unit": "יח'",
        "price": price,
        "imageUrl": image or "",
        "productUrl": p.get("url") or "",
    }


def scrape_generic(html, url):
    products = []
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "{}")
        except Exception:
            continue
        entries = data if isinstance(data, list) else [data]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            items = entry.get("itemListElement")
            if items:
                for it in items:
                    p = it.get("item", it) if isinstance(it, dict) else None
                    if isinstance(p, dict) and p.get("@type") == "Product":
                        products.append(_ldjson_to_product(p))
            elif entry.get("@type") == "Product":
                products.append(_ldjson_to_product(entry))
    if not products:
        print(f"  (generic handler found no JSON-LD product data at {url} - "
              f"this site likely needs a dedicated platform handler, the way \"logate\" was added)", file=sys.stderr)
    return products


HANDLERS = {
    "magento": scrape_magento,
    "logate": scrape_logate,
    "konimbo": scrape_konimbo,
    "shopify": scrape_shopify,
    "woocommerce": scrape_woocommerce,
    "generic": scrape_generic,
}


# ---------------- main ----------------

# ---------------- platform fingerprinting (for test mode) ----------------
# Telltale signatures that reveal which underlying platform a site runs on,
# even when neither the generic nor a specific handler matched. A platform
# match here doesn't guarantee a handler will work with zero changes, but
# it's a strong hint - most stores on the same platform share very similar
# markup, the way "magento" already generalizes beyond ERCO.
PLATFORM_FINGERPRINTS = {
    "konimbo": ["konimbo.co.il", "konimbo"],
    "logate": ["logate.co.il", "לוגייט טכנולוגיות"],
    "magento": ["Magento", "mage/cookies", "/static/version"],
    "shopify": ["cdn.shopify.com", "Shopify.theme", "myshopify.com"],
    "woocommerce": ["wp-content/plugins/woocommerce", "woocommerce-", "wc-block"],
}


def fingerprint_platform(html):
    found = []
    for platform, needles in PLATFORM_FINGERPRINTS.items():
        if any(n in html for n in needles):
            found.append(platform)
    return found


def run_discover_mode(url):
    print(f"=== DISCOVER MODE: {url} ===")
    print("(purely informational - lists candidate category URLs for you to review and add")
    print(" to suppliers-config.json yourself; doesn't write or commit anything)\n")
    session = requests.Session()
    base_match = re.match(r"(https?://[^/]+)", url)
    base = base_match.group(1) if base_match else url.rstrip("/")

    try:
        html = fetch(url, session)
    except Exception as e:
        print(f"!! failed to fetch {url}: {e}", file=sys.stderr)
        return

    fp = fingerprint_platform(html)
    print(f"Detected platform signals: {fp or 'none'}\n")
    found_any = False

    if "shopify" in fp:
        collections_url = base + "/collections.json?limit=250"
        print(f"--- Trying Shopify collections feed: {collections_url} ---")
        try:
            raw = fetch(collections_url, session)
            data = json.loads(raw)
            cols = data.get("collections", [])
            if cols:
                found_any = True
                print(f"Found {len(cols)} collections:\n")
                for c in cols:
                    handle = c.get("handle", "")
                    title = c.get("title", "")
                    print(f"  {title}")
                    print(f"    -> {base}/collections/{handle}/products.json?limit=200")
            else:
                print("  (feed responded but listed no collections)")
        except Exception as e:
            print(f"  (collections.json attempt failed: {e})", file=sys.stderr)

    for sitemap_path in ["/sitemap.xml", "/sitemap_index.xml"]:
        sitemap_url = base + sitemap_path
        try:
            raw = fetch(sitemap_url, session)
            urls = re.findall(r"<loc>([^<]+)</loc>", raw)
            if not urls:
                continue

            generic_match = [u for u in urls if re.search(
                r"(category|categories|collections|productslist|catid|/items/\d|catalog)", u, re.I)]

            konimbo_match = []
            if "konimbo" in fp:
                # Konimbo categories are bare "/{numeric-id}-{slug}" at the root path, with no
                # keyword to key off - product detail pages use "/items/{id}-slug" instead, so
                # exclude those specifically to avoid listing individual products as "categories"
                konimbo_match = [u for u in urls
                                  if re.search(r"^" + re.escape(base) + r"/\d+-[^/]+/?$", u)
                                  and "/items/" not in u]

            category_like = sorted(set(generic_match) | set(konimbo_match))
            if category_like:
                found_any = True
                label = " (Konimbo-style numeric-id URLs)" if konimbo_match and not generic_match else ""
                print(f"\n--- Candidate URLs from {sitemap_url}{label} "
                      f"({len(category_like)} of {len(urls)} total URLs look category-like) ---")
                for u in category_like[:40]:
                    print(f"  {u}")
                if len(category_like) > 40:
                    print(f"  ... and {len(category_like)-40} more (showing first 40)")
            break  # stop after the first sitemap that actually responds
        except Exception:
            continue

    if not found_any:
        print("No automatic discovery method worked for this site (no Shopify collections feed,")
        print("no usable sitemap.xml with recognizable category URLs). You'll need to browse the")
        print("site yourself - open a few product category pages and copy their URLs by hand -")
        print("or ask Claude to investigate the site directly.")
    else:
        print("\nReview the candidates above, pick the ones relevant to your actual work, and")
        print("add them to suppliers-config.json yourself. Always confirm with test mode")
        print("(test_url input) before adding any of them for real.")


def run_test_mode(url):
    print(f"=== TEST MODE: {url} ===")
    print("(this does not touch or commit catalog-data.json - it's just a diagnostic report)\n")
    session = requests.Session()
    try:
        html = fetch(url, session)
    except Exception as e:
        print(f"!! failed to fetch: {e}", file=sys.stderr)
        return

    print("--- trying generic handler (looks for built-in JSON-LD product data) ---")
    generic_products = scrape_generic(html, url)
    print(f"generic handler found: {len(generic_products)} products")
    if generic_products:
        for p in generic_products[:5]:
            print(f"  - {p['name']}  |  sku={p['sku']}  |  price={p['price']}  |  image={'yes' if p['imageUrl'] else 'no'}")
        print("\n[RESULT] This site has usable structured data - it can likely be added with")
        print("         handler: \"generic\" and NO custom code. Add it to suppliers-config.json")
        print("         (copy an existing supplier's entry, set handler to \"generic\") and it")
        print("         should just work - no script changes needed.")
        return

    print("\n--- trying magento handler (in case it happens to be Magento-based, like ERCO) ---")
    magento_products = scrape_magento(html, url)
    print(f"magento handler found: {len(magento_products)} products")
    if magento_products:
        for p in magento_products[:5]:
            print(f"  - {p['name']}  |  sku={p['sku']}  |  price={p['price']}  |  image={'yes' if p['imageUrl'] else 'no'}")
        print("\n[RESULT] This looks like a Magento-based site - it can likely be added with")
        print("         handler: \"magento\" and NO custom code. Add it to suppliers-config.json.")
        return

    print("\n[RESULT] Neither the generic (JSON-LD) nor the magento pattern matched this page.")
    fp = fingerprint_platform(html)
    known_handlers = set(HANDLERS.keys())
    fp_with_handler = [p for p in fp if p in known_handlers]
    fp_without_handler = [p for p in fp if p not in known_handlers]
    if fp_with_handler:
        print(f"         BUT this site looks like it's running on: {', '.join(fp_with_handler)}")
        print(f"         A handler for that platform already exists (built from a different")
        print(f"         supplier) - it will likely work here too with little or no change.")
        for p in fp_with_handler:
            if p == "shopify":
                json_url = url.rstrip("/") + "/products.json?limit=5"
                print(f"         Shopify needs the .json feed, not this page - trying: {json_url}")
                try:
                    json_text = fetch(json_url, requests.Session())
                    test_products = scrape_shopify(json_text, url)
                    print(f"         Trying \"shopify\" handler on the .json feed: found {len(test_products)} products")
                    for prod in test_products[:5]:
                        print(f"           - {prod['name']}  |  sku={prod['sku']}  |  price={prod['price']}")
                except Exception as e:
                    print(f"         Fetching the .json feed failed: {e}")
                continue
            if p == "woocommerce":
                base_m = re.match(r"(https?://[^/]+)", url)
                base = base_m.group(1) if base_m else url.rstrip("/")
                json_url = base + "/wp-json/wc/store/v1/products?per_page=5"
                print(f"         WooCommerce needs its Store API feed, not this page - trying: {json_url}")
                try:
                    test_products = scrape_woocommerce(fetch(json_url, requests.Session()), json_url)
                    print(f"         Trying \"woocommerce\" handler on the feed: found {len(test_products)} products")
                    for prod in test_products[:5]:
                        print(f"           - {prod['name']}  |  sku={prod['sku']}  |  price={prod['price']}")
                    print(f"         Category ids: {base}/wp-json/wc/store/v1/products/categories?parent=0")
                except Exception as e:
                    print(f"         Fetching the Store API feed failed: {e}")
                continue
            handler_fn = HANDLERS[p]
            try:
                test_products = handler_fn(html, url)
                print(f"         Trying \"{p}\" handler directly: found {len(test_products)} products")
                for prod in test_products[:5]:
                    print(f"           - {prod['name']}  |  sku={prod['sku']}  |  price={prod['price']}")
            except Exception as e:
                print(f"         Trying \"{p}\" handler directly failed: {e}")
    elif fp_without_handler:
        print(f"         This site looks like it's running on: {', '.join(fp_without_handler)}")
        print(f"         No handler exists for that platform yet - it needs one built,")
        print(f"         same as \"logate\" was built for Logate's platform.")
    else:
        print("         This site most likely needs its own dedicated handler written for it,")
        print("         the same way \"logate\" was built for Brand's platform. Report this URL")
        print("         back (and ideally one or two real product-listing category URLs on the")
        print("         same site) to get a handler built for it.")


def main():
    test_url = os.environ.get("TEST_URL", "").strip()
    if test_url:
        run_test_mode(test_url)
        return

    discover_url = os.environ.get("DISCOVER_URL", "").strip()
    if discover_url:
        run_discover_mode(discover_url)
        return

    try:
        suppliers_list = load_suppliers()
    except Exception as e:
        print(f"!! could not load {SUPPLIERS_CONFIG_FILE}: {e}", file=sys.stderr)
        print(f"   Check that the file exists at the repo root and is valid JSON.", file=sys.stderr)
        sys.exit(1)

    # SUPPLIERS_ONLY="name1,name2" runs just those suppliers and writes
    # catalog-trial.json instead, so a trial of new suppliers never replaces the
    # live catalog-data.json the apps read
    only = [n.strip() for n in os.environ.get("SUPPLIERS_ONLY", "").split(",") if n.strip()]
    out_file = "catalog-data.json"
    if only:
        suppliers_list = [s for s in suppliers_list if s["name"] in only]
        out_file = "catalog-trial.json"
        print(f"TRIAL RUN: only {[s['name'] for s in suppliers_list]} -> {out_file}")

    previous = load_previous_catalog()

    # suppliers are different sites, so they are read side by side; the run used
    # to take 5.5 hours one after another, close to GitHub's 6-hour cut-off
    results = [None] * len(suppliers_list)
    logs_lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=len(suppliers_list) or 1) as pool:
        futs = {pool.submit(_run_supplier_logged, sup, previous, logs_lock): i
                for i, sup in enumerate(suppliers_list)}
        for fut in futs:
            i = futs[fut]
            try:
                results[i] = fut.result()
            except Exception as e:
                sup = suppliers_list[i]
                print(f"!! {sup['name']} crashed: {e}", file=sys.stderr)
                prev = previous.get(sup["name"], [])
                results[i] = ({"supplierName": sup["name"], "supplierWebsite": sup["website"],
                               "products": prev}, f"crashed, kept previous {len(prev)}")

    output_suppliers = [r[0] for r in results]
    output = {
        "updatedAt": time.strftime("%Y-%m-%d"),
        "suppliers": output_suppliers,
    }

    with open(out_file, "w", encoding="utf-8") as f:
        # compact: the catalog grew to thousands of products, and the indent
        # spaces alone were a big part of the file the phone downloads
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

    if not only:
        write_split_catalog(output, SPLIT_DIR)

    print("\n=== summary ===")
    total = 0
    for (s, note) in results:
        prev_n = len(previous.get(s["supplierName"], []))
        print(f"  {s['supplierName']}: {len(s['products'])} products (previous run: {prev_n}) - {note}")
        prices = sorted(p["price"] for p in s["products"] if isinstance(p.get("price"), (int, float)) and p["price"] > 0)
        if prices:
            print(f"     priced {len(prices)}, min {prices[0]}, median {prices[len(prices)//2]}, max {prices[-1]}")
            for p in s["products"][:3]:
                print(f"     e.g. {p.get('name','')[:60]} | {p.get('price')} | {p.get('productUrl','')[:80]}")
        total += len(s["products"])
    print(f"Total products written: {total}")
    if total == 0:
        print("WARNING: zero products scraped across all suppliers.", file=sys.stderr)


# ---------------- the catalog split by supplier (for the price list app) ----------------
# The price list app reads catalog/index.json (small: one line per supplier with a
# version), then each supplier's own file. A phone downloads again only the
# suppliers whose file changed, and can show the first suppliers while the rest
# load. catalog-data.json (everything in one file) is still written as before,
# for the apps that read it.
SPLIT_DIR = "catalog"


def _split_file_name(supplier_name):
    import hashlib
    return "s-" + hashlib.sha1(supplier_name.encode("utf-8")).hexdigest()[:10] + ".json"


def write_split_catalog(output, out_dir):
    import hashlib
    os.makedirs(out_dir, exist_ok=True)
    index = {"updatedAt": output["updatedAt"], "suppliers": []}
    keep = {"index.json"}
    for s in output["suppliers"]:
        name = _split_file_name(s["supplierName"])
        body = json.dumps(s, ensure_ascii=False, separators=(",", ":"))
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            f.write(body)
        keep.add(name)
        index["suppliers"].append({
            "name": s["supplierName"], "website": s.get("supplierWebsite", ""),
            "file": name, "count": len(s.get("products", [])),
            "v": hashlib.sha1(body.encode("utf-8")).hexdigest()[:12],
        })
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    for old in os.listdir(out_dir):
        if old not in keep and old.startswith("s-") and old.endswith(".json"):
            os.remove(os.path.join(out_dir, old))
    print(f"split catalog written to {out_dir}/ ({len(index['suppliers'])} supplier files)")


# ---------------- running one supplier ----------------

# a supplier whose fresh list is smaller than this share of its previous list,
# or whose pages partly failed to load, keeps the previous products it missed
KEEP_PREVIOUS_BELOW = 0.8
# each supplier gets at most this long (GitHub stops a job at 6 hours)
SUPPLIER_TIME_BUDGET = float(os.environ.get("SUPPLIER_TIME_BUDGET_MIN", "270")) * 60


def product_key(p):
    return p.get("sku") or p.get("name")


def load_previous_catalog():
    """The live catalog-data.json as it stands before this run, by supplier name."""
    try:
        with open("catalog-data.json", encoding="utf-8") as f:
            data = json.load(f)
        return {s["supplierName"]: s.get("products", []) for s in data.get("suppliers", [])}
    except Exception as e:
        print(f"(no previous catalog to fall back on: {e})", file=sys.stderr)
        return {}


def protect_with_previous(name, fresh, prev, failures):
    """Returns (products, note). A supplier that came back empty or much smaller
    than last time, or whose pages partly failed, keeps the products it missed
    from the previous list (with their previous prices), instead of losing them."""
    prev_by_key = {product_key(p): p for p in prev}
    # an options page that failed: keep the options the product had last time
    for p in fresh:
        if p.pop("_opt_failed", False) and "variants" not in p:
            old = prev_by_key.get(product_key(p))
            if old and old.get("variants"):
                p["variants"] = old["variants"]
    shrunk = prev and len(fresh) < KEEP_PREVIOUS_BELOW * len(prev)
    if not prev or not (shrunk or failures):
        return fresh, "fresh list"
    fresh_keys = {product_key(p) for p in fresh}
    kept = [p for p in prev if product_key(p) not in fresh_keys]
    why = []
    if shrunk:
        why.append(f"only {len(fresh)} of {len(prev)} came back")
    if failures:
        why.append(f"{failures} pages failed to load")
    note = f"KEPT {len(kept)} products from the previous list ({', '.join(why)})"
    print(f"  !! {name}: {note}", file=sys.stderr)
    return fresh + kept, note


def scrape_supplier(sup, previous):
    # seconds between requests to this supplier; set "delay" in the config when
    # the site's robots.txt asks for a Crawl-delay (many Konimbo stores ask 10)
    delay = float(sup.get("delay", 2))
    print(f"\n=== {sup['name']} ({sup['handler']}) ===")
    handler_fn = HANDLERS.get(sup["handler"], scrape_generic)
    session = requests.Session()
    session.deadline = time.time() + SUPPLIER_TIME_BUDGET
    if sup["handler"] == "woocommerce":
        # the Store API answers JSON; say so, only for this handler (the others are proven with the plain headers)
        session.extra_headers = {"Accept": "application/json"}
    all_products = {}
    failures = 0
    out_of_time = False

    # visit the homepage first to pick up any session cookie some sites require
    # before allowing access to inner pages - only for suppliers that need it
    # (opt-in per supplier, since it's unnecessary risk for ones that already work fine)
    if sup.get("warmup"):
        try:
            fetch(sup["website"], session)
            time.sleep(1)
        except Exception as e:
            print(f"  (homepage warm-up failed, continuing anyway: {e})", file=sys.stderr)

    for n, url in enumerate(sup["categories"]):
        print(f"Scraping {url} ...")
        try:
            html = fetch(url, session)
        except BudgetExceeded:
            out_of_time = True
            failures += len(sup["categories"]) - n
            break
        except Exception as e:
            print(f"  !! failed to fetch {url}: {e}", file=sys.stderr)
            failures += 1
            continue
        try:
            prods = handler_fn(html, url)
        except Exception as e:
            print(f"  !! handler error on {url}: {e}", file=sys.stderr)
            prods = []
        try:
            if sup["handler"] == "shopify":
                prods += shopify_more_pages(url, len(prods), session, delay=delay)
            elif sup["handler"] == "woocommerce":
                prods += woocommerce_more_pages(url, len(prods), session, delay=delay)
            elif sup["handler"] == "magento":
                prods += magento_more_pages(url, prods, session, delay=delay)
            elif sup["handler"] == "konimbo":
                prods += konimbo_more_pages(url, prods, session, delay=delay if "delay" in sup else 1.5)
        except BudgetExceeded:
            out_of_time = True
        print(f"  -> {len(prods)} products found")
        for p in prods:
            key = product_key(p)
            # the same product in two categories: keep the copy that carries options
            if key in all_products and all_products[key].get("_wc") and not p.get("_wc"):
                continue
            all_products[key] = p
        if out_of_time:
            failures += len(sup["categories"]) - n - 1
            break
        time.sleep(delay)  # be polite to their server

    products = list(all_products.values())
    if sup["handler"] == "magento":
        magento_fill_options(products, session)
    elif sup["handler"] == "woocommerce":
        woocommerce_fill_variants(products, sup["website"], session, delay=delay)
    for p in products:
        p.pop("_options", None)
        p.pop("_wc", None)

    failures += getattr(session, "failed_pages", 0)
    if out_of_time:
        print(f"  !! {sup['name']}: ran out of its time budget; the rest comes from the previous list", file=sys.stderr)
    busy = getattr(session, "busy_count", 0)
    if busy:
        print(f"  ({busy} busy/failed answers from the site, {getattr(session, 'recovered_count', 0)} pages loaded on a retry)")
    products, note = protect_with_previous(sup["name"], products, previous.get(sup["name"], []), failures)
    if out_of_time:
        note += " [out of time]"
    return {
        "supplierName": sup["name"],
        "supplierWebsite": sup["website"],
        "products": products,
    }, note


class _ThreadLog:
    """Sends each thread's printed lines to the real stdout/stderr with the
    supplier's name in front, so parallel suppliers don't mix their lines."""
    def __init__(self, real):
        self.real = real
        self.local = threading.local()

    def write(self, text):
        prefix = getattr(self.local, "prefix", None)
        if prefix is None:
            return self.real.write(text)
        buf = getattr(self.local, "buf", "") + text
        *lines, rest = buf.split("\n")
        self.local.buf = rest
        for line in lines:
            self.real.write(f"[{prefix}] {line}\n" if line else "\n")
        self.real.flush()
        return len(text)

    def flush(self):
        self.real.flush()

    def set_prefix(self, prefix):
        self.local.prefix = prefix
        self.local.buf = ""


def _run_supplier_logged(sup, previous, lock):
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, _ThreadLog):
            stream.set_prefix(sup["name"])
    try:
        return scrape_supplier(sup, previous)
    finally:
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, _ThreadLog):
                if stream.local.buf:
                    stream.write("\n")
                stream.set_prefix(None)


if __name__ == "__main__":
    sys.stdout = _ThreadLog(sys.stdout)
    sys.stderr = _ThreadLog(sys.stderr)
    main()
