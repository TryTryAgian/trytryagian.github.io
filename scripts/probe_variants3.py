"""One-off diagnostic, round 3: ERCO configurable-box structure."""
import re, sys
import requests
from bs4 import BeautifulSoup
sys.stdout.reconfigure(line_buffering=True)
sys.path.insert(0, "scripts")
from update_catalog import fetch  # noqa
S = requests.Session()
for u in ["https://www.erco.co.il/b2c/99760011-main.html", "https://www.erco.co.il/b2c/1640267-main.html"]:
    html = fetch(u, S)
    soup = BeautifulSoup(html, "html.parser")
    box = soup.select_one(".configurable-box")
    print("\nPAGE", u, "box" if box else "NO BOX")
    if box:
        print(re.sub(r"\s+", " ", str(box))[:9000])
    for s in soup.find_all("script"):
        t = s.string or ""
        if "configurable" in t.lower() and len(t) < 20000:
            print("SCRIPT:", re.sub(r"\s+", " ", t)[:1500])
