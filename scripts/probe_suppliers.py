import json, re, sys, time
sys.stdout.reconfigure(line_buffering=True)
import requests
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
     "Accept-Language": "he-IL,he;q=0.9,en;q=0.8"}
SITES = ["ksp.co.il","otomatic.co.il","kligal.co.il","selaram.co.il","mazuz-center.co.il","nisanihashmal.co.il",
 "orot.biz","shrikilight.co.il","lightshop.co.il","technoavi.co.il","hetzroni.co.il","mazuze.com","galil-tools.com",
 "amrusi.co.il","topirzul.co.il","dibble.co.il","ledmarket.co.il","dealteora.co.il","rozenfeld.co.il",
 "barak-lighting.co.il","ledmaster.co.il","led4light.co.il","maor-led.co.il","aknin.co.il","bb-center.co.il","orshy.co.il"]
FP = {"konimbo":["konimbo"],"shopify":["cdn.shopify.com","Shopify.theme"],"woocommerce":["woocommerce","wp-content"],
      "magento":["Magento","mage/cookies","/static/version"],"wix":["wixstatic","_wix"],"logate":["logate"],"nextjs":["__NEXT_DATA__"]}
s = requests.Session()
def get(u, **kw):
    try:
        r = s.get(u, headers=kw.pop("headers", H), timeout=25, **kw); return r
    except Exception as e:
        print("   ERR", u, type(e).__name__, str(e)[:120]); return None
for d in SITES:
    base = "https://" + (d if d.count(".")>1 and not d.startswith("www") and d.split(".")[0] in ("m",) else "www."+d)
    print("\n=====", d)
    r = get(base + "/")
    if r is None:
        base = "https://" + d; r = get(base + "/")
    if r is None: continue
    html = r.text
    print("  home", r.status_code, r.url, len(html), "fp=", [k for k,v in FP.items() if any(n in html for n in v)])
    low = html.lower()
    for kw in ["scrap","crawl","bot ","ai agent","artificial intelligence","בינה מלאכותית","סריקה","זחילה"]:
        i = low.find(kw)
        if i >= 0: print("  home mentions", repr(kw), ":", re.sub(r"\s+"," ",html[max(0,i-150):i+150]))
    rb = get(base + "/robots.txt")
    if rb is not None and rb.status_code == 200:
        lines = [l.strip() for l in rb.text.splitlines() if l.strip()]
        ua = None; out=[]
        for l in lines:
            ll=l.lower()
            if ll.startswith("user-agent"): ua=l.split(":",1)[1].strip()
            if ua in ("*",) or "claude" in ll or "anthropic" in ll or "gpt" in ll or "ai" in (ua or "").lower() or l.startswith("#") or "content-signal" in ll:
                out.append(l)
        print("  robots (%d lines):" % len(lines)); [print("    ", l) for l in out[:40]]
    else:
        print("  robots", rb.status_code if rb is not None else None)
    w = get(base + "/wp-json/wc/store/v1/products?per_page=2")
    if w is not None:
        print("  wc-store", w.status_code, "total=", w.headers.get("X-WP-Total"), "pages=", w.headers.get("X-WP-TotalPages"), w.text[:200].replace("\n"," "))
    if "shopify" in str([k for k,v in FP.items() if any(n in html for n in v)]):
        p = get(base + "/products.json?limit=1")
        if p is not None: print("  products.json", p.status_code, p.text[:150])
    time.sleep(1)
# KSP specifics
print("\n===== KSP extra")
for u in ["https://ksp.co.il/web/cat/","https://ksp.co.il/m_action/api/category/1","https://ksp.co.il/m_action/api/mlmenu","https://ksp.co.il/web/","https://ksp.co.il/terms"]:
    r = get(u, headers={**H, "Accept":"application/json, text/plain, */*"})
    if r is not None: print(" ", u, r.status_code, r.headers.get("content-type"), r.text[:400].replace("\n"," "))
