"""Audit: how many products each supplier's site has vs. what our config covers.
Run via DISCOVER_URL=AUDIT. Prints only; never writes catalog-data.json."""
import json, re, sys, time
from urllib.parse import urljoin, urlparse, urlencode, parse_qsl, urlunparse

def set_q(url, **kw):
    p = urlparse(url); q = dict(parse_qsl(p.query)); q.update({k: str(v) for k, v in kw.items()})
    return urlunparse(p._replace(query=urlencode(q)))

def audit(load_suppliers, fetch, session):
    from bs4 import BeautifulSoup
    for sup in load_suppliers():
        base = sup["website"].rstrip("/")
        print(f"\n##### {sup['name']} ({sup['handler']}) {base}")
        try:
            if sup["handler"] == "shopify":
                total = 0; page = 1
                while page <= 60:
                    d = json.loads(fetch(f"{base}/products.json?limit=250&page={page}", session))
                    n = len(d.get("products", [])); total += n
                    if n < 250: break
                    page += 1; time.sleep(1)
                print(f"  STORE TOTAL products.json: {total}")
                cols = []; page = 1
                while page <= 10:
                    d = json.loads(fetch(f"{base}/collections.json?limit=250&page={page}", session))
                    c = d.get("collections", []); cols += c
                    if len(c) < 250: break
                    page += 1
                cols.sort(key=lambda c: -(c.get("products_count") or 0))
                print(f"  collections: {len(cols)}")
                for c in cols[:120]:
                    print(f"   COL {c.get('products_count')}\t{c.get('handle')}\t{c.get('title')}")
            elif sup["handler"] == "konimbo":
                html = fetch(base + "/", session)
                soup = BeautifulSoup(html, "html.parser")
                seen = set()
                for a in soup.select("a[href]"):
                    h = urljoin(base + "/", a["href"])
                    if urlparse(h).netloc != urlparse(base).netloc: continue
                    path = urlparse(h).path
                    if re.match(r"^/\d{5,7}-[^/]+/?$", path) and path not in seen:
                        seen.add(path); print(f"   CAT {a.get_text(' ', strip=True)[:40]}\t{h}")
                for url in sup["categories"]:
                    h = fetch(url, session); m = re.search(r"תוצאות:?\s*(\d+)", h)
                    ids1 = set(re.findall(r"/items/(\d+)-", h))
                    h2 = fetch(set_q(url, page=2), session); ids2 = set(re.findall(r"/items/(\d+)-", h2))
                    print(f"  CFG {url}\n     results={m.group(1) if m else '?'} page1_ids={len(ids1)} page2_new={len(ids2 - ids1)}")
                    time.sleep(1)
            elif sup["handler"] == "magento":
                html = fetch(base + "/b2c/", session)
                soup = BeautifulSoup(html, "html.parser"); seen = set()
                for a in soup.select("a[href]"):
                    h = a["href"]
                    if "/b2c/" in h and h.endswith(".html") and h not in seen:
                        seen.add(h); print(f"   CAT {a.get_text(' ', strip=True)[:40]}\t{h}")
                for url in sup["categories"]:
                    h = fetch(url, session)
                    m = re.search(r'toolbar-number">\s*(\d+)\s*<[^>]*>\s*(?:\D{0,40}?)<span class="toolbar-number">\s*(\d+)', h)
                    nums = re.findall(r'toolbar-number">\s*([\d,]+)', h)
                    print(f"  CFG {url}\n     toolbar numbers={nums[:4]}")
                    time.sleep(1)
        except Exception as e:
            print(f"  !! audit error: {e}", file=sys.stderr)
