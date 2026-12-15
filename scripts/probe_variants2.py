"""One-off diagnostic, round 2: how ERCO (Magento) and Konimbo product pages show options."""
import json, re, sys, time
import requests
from bs4 import BeautifulSoup

sys.stdout.reconfigure(line_buffering=True)
sys.path.insert(0, "scripts")
from update_catalog import fetch, load_suppliers  # noqa

S = requests.Session()


def show_page(href):
    try:
        html = fetch(href, S)
    except Exception as e:
        print("  fail", href, e); return
    soup = BeautifulSoup(html, "html.parser")
    print(f"\n  PAGE {href[:140]} len={len(html)} title={soup.title.get_text(strip=True)[:80] if soup.title else ''}")
    for s in soup.select("select")[:6]:
        print("   SELECT", {k: s.get(k) for k in ("name", "id", "class", "data-role")}, [o.get_text(strip=True)[:40] + "|" + str(o.get("value"))[:20] + "|" + str({k: v for k, v in o.attrs.items() if k.startswith("data-")})[:120] for o in s.select("option")[:8]])
    for s in soup.select("script[type='text/x-magento-init']"):
        t = s.string or ""
        try:
            keys = list(json.loads(t).keys())
        except Exception:
            keys = t[:80]
        inner = re.findall(r'"([A-Za-z_/\-]+)"\s*:\s*\{', t)[:12]
        print("   INIT", keys, inner)
    for kw in ("לבחירה", "בחר ", "בחירת", "variation", "variant", "option_id", "sub_item", "child", "related_items"):
        i = html.find(kw)
        if i > 0:
            print(f"   KW {kw}:", re.sub(r"\s+", " ", html[max(0, i - 250):i + 350])[:600])
    # tables of sub-products
    for t in soup.select("table")[:3]:
        print("   TABLE", {k: t.get(k) for k in ("id", "class")}, len(t.select("tr")), re.sub(r"\s+", " ", t.get_text(" ", strip=True))[:300])
    time.sleep(1)


for sup in load_suppliers():
    if sup["handler"] not in ("magento", "konimbo"):
        continue
    print(f"\n=== {sup['name']} ({sup['handler']}) ===")
    base = re.match(r"(https?://[^/]+)", sup["website"].strip()).group(1)
    links = []
    for url in sup["categories"][:40]:
        try:
            html = fetch(url, S)
        except Exception as e:
            print("  fail", url, e); continue
        soup = BeautifulSoup(html, "html.parser")
        if sup["handler"] == "magento":
            for it in soup.select("li.product-item"):
                a = it.select_one("a.product-item-link")
                if a and a.get("href") and ("החל מ" in str(it) or "לבחירה" in a.get_text()):
                    links.append(a["href"].strip())
                    if len(links) == 1:
                        print("   LISTING ITEM:", re.sub(r"\s+", " ", str(it))[:1500])
        else:
            for a in soup.select('a[href*="/items/"]'):
                h = a["href"].strip()
                h = h if h.startswith("http") else base + h
                if h not in links:
                    links.append(h)
        if len(links) >= 30:
            break
        time.sleep(1)
    print("  candidate pages:", len(links))
    for h in links[:6]:
        show_page(h)
    if sup["handler"] == "konimbo":
        # count pages that have a select at all, over a larger sample
        n = has = 0
        for h in links[6:30]:
            try:
                html = fetch(h, S)
            except Exception:
                continue
            n += 1
            if BeautifulSoup(html, "html.parser").select("select"):
                has += 1
            time.sleep(0.5)
        print(f"  konimbo sample: {has}/{n} product pages have a select")
