import json, re, sys, time
sys.stdout.reconfigure(line_buffering=True)
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, unquote
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
     "Accept-Language": "he-IL,he;q=0.9,en;q=0.8"}
s = requests.Session()
def get(u):
    try:
        r = s.get(u, headers=H, timeout=30)
        if not r.encoding or r.encoding.lower() in ("iso-8859-1","ascii"): r.encoding = r.apparent_encoding
        return r
    except Exception as e:
        print("   ERR", u, e); return None
TERMS_KW = ["רובוט","סריק","זחל","scrap","crawl","איסוף אוטומטי","כלים אוטומטיים","אוטומטי","בינה מלאכותית","העתק","שכפול"]
def terms_check(base, html):
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for a in soup.find_all("a", href=True):
        t = a.get_text(" ", strip=True)
        if any(k in t for k in ["תקנון","תנאי שימוש","תנאי ה","Terms"]):
            links.append(urljoin(base, a["href"]))
    links = list(dict.fromkeys(links))[:2]
    print("  terms links:", [unquote(l) for l in links])
    for l in links:
        time.sleep(2); r = get(l)
        if r is None: continue
        txt = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
        print("   terms", r.status_code, len(txt))
        for k in TERMS_KW:
            for m in list(re.finditer(re.escape(k), txt))[:2]:
                print("    [%s] ...%s..." % (k, txt[max(0,m.start()-160):m.start()+160]))
def konimbo(base):
    print("\n=====", base)
    r = get(base + "/"); html = r.text
    soup = BeautifulSoup(html, "html.parser")
    cats = {}
    for a in soup.find_all("a", href=True):
        h = urljoin(base, a["href"]).split("?")[0].split("#")[0]
        if re.match(re.escape(base) + r"/\d+-[^/]+/?$", h) and "/items/" not in h:
            t = a.get_text(" ", strip=True)
            if t and h not in cats: cats[h] = t[:40]
    print("  %d category links" % len(cats))
    for h, t in list(cats.items())[:150]: print("   ", t, "|", unquote(h))
    terms_check(base, html)
    time.sleep(3)
for b in ["https://www.selaram.co.il","https://www.nisanihashmal.co.il","https://www.orot.biz","https://www.technoavi.co.il","https://www.mazuz-center.co.il","https://www.aknin.co.il","https://www.bb-center.co.il"]:
    konimbo(b)
# woocommerce orshy
print("\n===== orshy")
r = get("https://www.orshy.co.il/wp-json/wc/store/v1/products/categories?per_page=100")
try:
    for c in json.loads(r.text): print("   ", c.get("id"), c.get("name"), c.get("count"), c.get("parent"))
except Exception as e: print("  cats err", e, r.text[:200])
r = get("https://www.orshy.co.il/wp-json/wc/store/v1/products?per_page=1")
print(r.text[:1500])
terms_check("https://www.orshy.co.il", get("https://www.orshy.co.il/").text)
# shopify ledmarket
print("\n===== ledmarket")
r = get("https://ledmarket.co.il/collections.json?limit=250")
try:
    for c in json.loads(r.text)["collections"]: print("   ", c["handle"], "|", c["title"], c.get("products_count"))
except Exception as e: print("  err", e)
terms_check("https://ledmarket.co.il", get("https://ledmarket.co.il/").text)
r = get("https://ledmarket.co.il/pages/ai-info"); print("  ai-info", r.status_code if r else None, BeautifulSoup(r.text,"html.parser").get_text(" ",strip=True)[:1500] if r else "")
# custom sites: JSON-LD + structure
for u in ["https://www.galil-tools.com/","https://www.shrikilight.co.il/Catalog.asp","https://www.ledmaster.co.il/"]:
    print("\n=====", u)
    r = get(u); html = r.text; soup = BeautifulSoup(html, "html.parser")
    print("  ldjson blocks:", len(soup.select('script[type="application/ld+json"]')))
    links = {}
    for a in soup.find_all("a", href=True):
        h = urljoin(u, a["href"]); t = a.get_text(" ", strip=True)
        if t and h not in links and len(links) < 80: links[h] = t[:40]
    for h, t in links.items(): print("   ", t, "|", unquote(h)[:120])
    terms_check(u, html)
