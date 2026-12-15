"""One-off diagnostic: how many products at each supplier have options (variants),
and how each platform exposes them. Reads only; writes nothing."""
import collections, json, random, re, sys, time
import requests
from bs4 import BeautifulSoup

sys.stdout.reconfigure(line_buffering=True)
sys.path.insert(0, "scripts")
from update_catalog import HEADERS, fetch, load_suppliers, shopify_page_url  # noqa

S = requests.Session()
random.seed(1)


def shopify(sup):
    seen, multi, opts, samples = set(), 0, collections.Counter(), []
    vcount = 0
    for url in sup["categories"]:
        for page in range(1, 40):
            u = shopify_page_url(url, page) if page > 1 else url
            try:
                d = json.loads(fetch(u, S))
            except Exception as e:
                print("  fail", u, e); break
            ps = d.get("products", [])
            new = 0
            for p in ps:
                if p["id"] in seen:
                    continue
                seen.add(p["id"]); new += 1
                vs = p.get("variants") or []
                if len(vs) > 1:
                    multi += 1; vcount += len(vs)
                    for o in p.get("options") or []:
                        opts[o.get("name")] += 1
                    if len(samples) < 8:
                        samples.append((p["title"], [(v.get("title"), v.get("price"), v.get("sku"), v.get("available")) for v in vs[:6]]))
            if len(ps) < 250 or not new:
                break
            time.sleep(1)
        time.sleep(1)
    print(f"  products {len(seen)}, with options {multi}, total option rows {vcount}")
    print("  option names:", opts.most_common(12))
    for t, vs in samples:
        print("   *", t, "->", vs)


def magento(sup):
    cats = sup["categories"][:]
    random.shuffle(cats)
    markers = collections.Counter()
    links = []
    for url in cats[:25]:
        try:
            html = fetch(url, S)
        except Exception as e:
            print("  fail", url, e); continue
        soup = BeautifulSoup(html, "html.parser")
        items = soup.select("li.product-item")
        markers["items"] += len(items)
        for it in items:
            t = str(it)
            for m in ("swatch-opt", "configurable", "price-from", "minimal-price", "החל מ", "grouped", "bundle", "data-price-type=\"minPrice\""):
                if m in t:
                    markers[m] += 1
            a = it.select_one("a.product-item-link")
            if a and a.get("href"):
                links.append((("swatch-opt" in t) or ("configurable" in t) or ("החל מ" in t), a["href"], a.get_text(strip=True)))
        time.sleep(1)
    print("  listing markers:", dict(markers))
    flagged = [l for l in links if l[0]][:10]
    rest = random.sample([l for l in links if not l[0]], min(12, len([l for l in links if not l[0]])))
    pm = collections.Counter()
    for flag, href, name in flagged + rest:
        try:
            html = fetch(href, S)
        except Exception as e:
            print("  fail", href, e); continue
        found = [m for m in ("jsonConfig", "spConfig", "super_attribute", "swatch-opt", "grouped-items", "bundle-options", "product-custom-option", "options-list") if m in html]
        for m in found:
            pm[m] += 1
        line = f"   {'F' if flag else '-'} {name[:50]} :: {found}"
        m = re.search(r'"jsonConfig"\s*:\s*(\{.*?\})\s*,\s*"jsonSwatchConfig"', html, re.S) or re.search(r'"spConfig"\s*:\s*(\{.*?"template".*?\})', html, re.S)
        if m:
            try:
                cfg = json.loads(m.group(1))
                attrs = [(a.get("label"), [o.get("label") for o in a.get("options", [])][:8]) for a in cfg.get("attributes", {}).values()]
                line += f" attrs={attrs}"
            except Exception as e:
                line += f" (cfg parse fail {e})"
        if "grouped-items" in html:
            g = BeautifulSoup(html, "html.parser").select("table.grouped tbody tr")
            line += f" grouped rows={len(g)}"
        print(line)
        time.sleep(1)
    print("  product page markers:", dict(pm))


def konimbo(sup):
    links = []
    for url in sup["categories"][:6]:
        try:
            html = fetch(url, S)
        except Exception as e:
            print("  fail", url, e); continue
        base = re.match(r"(https?://[^/]+)", url).group(1)
        for a in BeautifulSoup(html, "html.parser").select('a[href*="/items/"]'):
            h = a["href"]
            h = h if h.startswith("http") else base + h
            if h not in links:
                links.append(h)
        time.sleep(1)
    random.shuffle(links)
    pm = collections.Counter()
    shown = 0
    for h in links[:20]:
        try:
            html = fetch(h, S)
        except Exception as e:
            print("  fail", h, e); continue
        soup = BeautifulSoup(html, "html.parser")
        sels = soup.select("select")
        names = [(s.get("name"), s.get("id"), len(s.select("option"))) for s in sels]
        kw = [m for m in ("variation", "item_option", "options_values", "item_variations", "product_options", "sub_items", "\"options\"") if m in html]
        for m in kw:
            pm[m] += 1
        if sels:
            pm["has_select"] += 1
        print(f"   {h[-60:]} selects={names[:4]} kw={kw}")
        if sels and shown < 3:
            shown += 1
            print("     SNIP:", str(sels[0])[:500].replace("\n", " "))
            i = html.find("variation")
            if i > 0:
                print("     VAR:", html[max(0, i - 200):i + 400].replace("\n", " "))
        time.sleep(1)
    print("  product page markers:", dict(pm))


for sup in load_suppliers():
    print(f"\n=== {sup['name']} ({sup['handler']}) ===")
    fn = {"shopify": shopify, "magento": magento, "konimbo": konimbo}.get(sup["handler"])
    if fn:
        try:
            fn(sup)
        except Exception as e:
            print("  !! probe error", e)
