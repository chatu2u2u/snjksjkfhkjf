"""
Personal hardware sniper for OLX.ba (GPUs, AM4 CPUs, PS5, DDR4 RAM).

Independent from the SaaS filter pipeline: runs its own queries (OLX `q=` search),
keeps its own seen-state in hardware_seen.json and alerts ADMIN_CHAT_ID only.

CLI:
    python -m scrapers.hardware_watch --list     # print current matches, no state change
    python -m scrapers.hardware_watch --reset    # forget seen state
All prices are BAM (1 EUR ~= 1.96 BAM). Edit WATCHLIST below to tune.
"""
import json
import re
import sys
import time
from pathlib import Path

import httpx


def rprint(msg: str) -> None:
    print(re.sub(r"\[/?[a-z]+\]", "", msg), flush=True)

BASE_API = "https://api.olx.ba"
# OLX category IDs (api.olx.ba/categories): every search is restricted to one of these
CATEGORY_BY_KIND = {
    "gpu": 154,   # Kompjuteri > Kompjuterska oprema > Grafičke kartice
    "cpu": 167,   # ... > Procesori
    "ram": 161,   # ... > Memorije (RAM)
    "ps5": 292,   # Gaming > Konzole
}
SEEN_FILE = Path(__file__).resolve().parent / "hardware_seen.json"
WATCH_VERSION = 3            # bump after changing queries/filters -> silent re-seed, no alert flood
PAGES_PER_QUERY = 2          # 2 x 50 newest results per query
ALLOW_NO_PRICE = True        # alert on "cijena na upit" (price 0) listings too
PRICE_DROP_PCT = 10          # re-alert if a seen listing drops by this much
SKIP_PRICE_ABOVE = 1_000_000  # placeholder prices like 9999999

# Wanted-to-buy ads are not for sale
WANTED_RE = r"\b(trazim|tražim|kupujem|otkup|otkupljujem)\b"

# (legacy, unused now that searches are category-restricted) whole machines / laptops / parts we never want when hunting a single component
COMMON_EXCLUDE = (
    r"\b(pc|komplet|racunar|računar|laptop|notebook|desktop|konfiguracija|"
    r"gaming\s?pc|bundle|paket|kuciste|kućište|maticna|matična|ploca|ploča|"
    r"trazim|tražim|kupujem|otkup)\b"
)

# Words that suggest a broken / for-parts item (flagged in the alert, never excluded)
BROKEN_RE = re.compile(
    r"neispravn|kvar|ne radi|ne pali|defekt|dijelov|djelov|za dijel|artefakt|"
    r"greska|greška|oštećen|ostecen|puk|slomljen|hdmi|bez slike|mrtv|broken|"
    r"for parts|repair|popravk|servis",
    re.I,
)

# name, queries, include (matched against compact title), exclude (matched on spaced title),
# max_price (BAM, alert threshold), great_price (BAM, flagged as "SNIPE"), min_price
WATCHLIST = [
    # ── GPUs (upgrade path from RX 5700 XT) ──────────────────────────────
    dict(name="RX 6800 XT", queries=["6800 xt", "6800xt", "rx 6800 xt", "rx6800xt"],
         include=[r"6800xt"], max_price=900, great_price=700, min_price=150, kind="gpu"),
    dict(name="RX 6900 XT", queries=["6900 xt", "6900xt", "rx 6900 xt", "rx6900xt"],
         include=[r"6900xt"], max_price=1000, great_price=800, min_price=150, kind="gpu"),
    dict(name="RX 6950 XT", queries=["6950 xt", "6950xt", "rx 6950 xt", "rx6950xt"],
         include=[r"6950xt"], max_price=1100, great_price=900, min_price=150, kind="gpu"),
    dict(name="RX 6800", queries=["6800", "rx 6800", "rx6800"],
         include=[r"6800(?!xt)"], max_price=750, great_price=600, min_price=150, kind="gpu"),
    dict(name="RX 6700 XT", queries=["6700 xt", "6700xt", "rx 6700 xt", "rx6700xt"],
         include=[r"6700xt"], max_price=600, great_price=480, min_price=100, kind="gpu"),
    dict(name="RX 7800 XT", queries=["7800 xt", "7800xt", "rx 7800 xt", "rx7800xt"],
         include=[r"7800xt"], max_price=1100, great_price=900, min_price=200, kind="gpu"),
    dict(name="RTX 3080", queries=["3080", "rtx 3080", "rtx3080"],
         include=[r"3080(?!ti)"], max_price=850, great_price=650, min_price=150, kind="gpu"),
    dict(name="RTX 3080 Ti", queries=["3080 ti", "3080ti", "rtx 3080 ti", "rtx3080ti"],
         include=[r"3080ti"], max_price=1000, great_price=800, min_price=150, kind="gpu"),
    dict(name="RTX 3070 Ti", queries=["3070 ti", "3070ti", "rtx 3070 ti", "rtx3070ti"],
         include=[r"3070ti"], max_price=700, great_price=550, min_price=150, kind="gpu"),
    dict(name="RTX 4070", queries=["4070", "rtx 4070", "rtx4070"],
         include=[r"4070(?!ti|s)"], exclude=r"laptop|notebook", max_price=1200, great_price=1000, min_price=300, kind="gpu"),

    # ── AM4 CPUs ─────────────────────────────────────────────────────────
    dict(name="Ryzen 7 5800X3D", queries=["5800x3d", "5800 x3d"],
         include=[r"5800x3d"], max_price=500, great_price=380, min_price=100, kind="cpu"),
    dict(name="Ryzen 7 5700X3D", queries=["5700x3d", "5700 x3d"],
         include=[r"5700x3d"], max_price=420, great_price=330, min_price=100, kind="cpu"),
    # Only X3D chips are a worthwhile upgrade from a 5600 (gaming); the rest is <10% gain.

    # ── PS5 (any edition except Pro; broken OK) ──────────────────────────
    dict(name="PS5",
         queries=["ps5", "playstation 5", "ps5 neispravan"],
         include=[r"ps5", r"playstation5"],
         # must look like a console, not a game/accessory/service ad
         require=r"konzol|console|slim|digital|disc|825|1tb|2tb|sony|neispravn|kvar|ne radi|"
                 r"dijelov|defekt|ne pali",
         exclude=r"\bpro\b|ps5pro|portal|dualsense|gamepad|poklopac|kabel|torba|naljepnica|iznajmljivanje|"
                 r"\brent\b|igrica|\bigra\b|igre\b|slusalice|slušalice|stalak|punjac|punjač|maska|futrola|"
                 r"kamera|pulse|\bvr2?\b|ssd|nvme|servis|popravk|cipovan|čipovan|jailbreak|psn|plus|"
                 r"gift|nadopuna|dijagnostik|otkup|kupujem|trazim|tražim|za ps5|disk za|"
                 r"\bgta\b|fifa|ea sports|call of duty|\bcod\b|god of war",
         # market is ~1500-1700 KM for a Slim, so 'cheap' is relative
         max_price=1300, great_price=1000, min_price=300, broken_min=80,
         allow_no_price=False, kind="ps5"),

    # ── DDR4 desktop RAM (AM4) ───────────────────────────────────────────
    dict(name="DDR4 8GB", queries=["ddr4 8gb", "ddr4 8 gb"], pages=3,
         include=[r"ddr4|pc4"], capacity=8,
         exclude=r"sodimm|so-dimm|so dimm|laptop|ddr3|ddr5|\b2\s?x\s?8|\b4\s?x\s?8",
         max_price=60, great_price=35, min_price=5, kind="ram"),
    dict(name="DDR4 16GB",
         queries=["ddr4 16gb", "ddr4 16 gb", "ddr4 2x8gb", "ddr4 2x8 gb"],
         pages=3, include=[r"ddr4|pc4"], capacity=16,
         exclude=r"sodimm|so-dimm|so dimm|laptop|ddr3|ddr5|\b2\s?x\s?16|\b4\s?x\s?8",
         # used desktop kits run ~140-250 KM, new ~330-440 KM
         max_price=220, great_price=110, min_price=30, kind="ram"),
    dict(name="DDR4 32GB", queries=["ddr4 32gb", "ddr4 32 gb", "ddr4 2x16gb"], pages=3,
         include=[r"ddr4|pc4"], capacity=32,
         exclude=r"sodimm|so-dimm|so dimm|laptop|ddr3|ddr5|\b2\s?x\s?32|\b4\s?x\s?16",
         max_price=260, great_price=180, min_price=20, kind="ram"),
]


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _ram_capacity_ok(title: str, capacity: int) -> bool:
    """Title must mention the target total capacity (e.g. '16gb' or '2x8gb')."""
    t = title.lower().replace(" ", "")
    if re.search(rf"(?<!\d){capacity}\s?gb", t):
        return True
    m = re.search(r"(\d)x(\d{1,2})\s?gb?", t)
    return bool(m and int(m.group(1)) * int(m.group(2)) == capacity)


def match_entry(entry: dict, title: str, price: int | None) -> bool:
    t = title.lower()
    c = _compact(title)
    if not any(re.search(p, c) for p in entry["include"]):
        return False
    if entry["kind"] == "ram":
        # "za racunar" is fine for RAM; reject whole PCs/laptops/servers instead
        if re.search(r"ryzen|intel|\bi[3579]\b|\bi[3579]-|xeon|gtx|rtx|\brx\s?\d|ssd|hdd|"
                     r"procesor|matičn|maticn|gaming pc|rdimm|\becc\b|server|reg\b|"
                     r"m393a|mta18|pc4-\d+p\b|notebook|lap\s?top|macbook|imac|mac mini|mini pc|\bnb\b|so\s?dimm|260\s?pin|204\s?pin|ddr4l|rbr\d+#|\b1\.2v\b.*\bso", t, re.I):
            return False
    elif re.search(WANTED_RE, t, re.I):
        return False
    if entry.get("exclude") and re.search(entry["exclude"], t, re.I):
        return False
    if entry["kind"] == "gpu" and len(set(re.findall(r"(?<!\d)[2-7]\d{3}(?!\d)", t))) >= 3:
        return False  # spam title listing many cards
    if entry["kind"] == "cpu" and re.search(
            r"\b(rx|rtx|gtx)\b|/|\+|combo|a520|b450|b550|x570|ddr4", t, re.I):
        return False  # prebuilt / bundle, not a loose CPU
    if entry["kind"] == "ram" and re.search(r"\b[1-4]\s?gb\b", t) and entry.get("capacity", 0) > 4 \
            and not re.search(r"\d\s?x\s?\d", t):
        return False  # e.g. "4GB DDR4 (8-16 gb)"
    if entry.get("require") and not re.search(entry["require"], t, re.I):
        return False
    if entry.get("capacity") and not _ram_capacity_ok(title, entry["capacity"]):
        return False
    if price is None or price == 0:
        return entry.get("allow_no_price", ALLOW_NO_PRICE and entry["kind"] in ("gpu", "cpu"))
    if price >= SKIP_PRICE_ABOVE:
        return False
    lo = entry["min_price"]
    if entry.get("broken_min") and BROKEN_RE.search(title):
        lo = entry["broken_min"]
    return lo <= price <= entry["max_price"]


class HardwareWatcher:
    SOURCE = "olx_hardware"

    def __init__(self):
        self.client = httpx.Client(timeout=30, follow_redirects=True, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "bs-BA,bs;q=0.9,en;q=0.6",
            "Origin": "https://olx.ba",
            "Referer": "https://olx.ba/",
        })

    # ── state ────────────────────────────────────────────────────────────
    @staticmethod
    def _load_seen() -> dict | None:
        if not SEEN_FILE.exists():
            return None
        try:
            data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
            return data if data.get("_v") == WATCH_VERSION else None
        except Exception:
            return None

    @staticmethod
    def _save_seen(seen: dict) -> None:
        seen["_v"] = WATCH_VERSION
        SEEN_FILE.write_text(json.dumps(seen), encoding="utf-8")

    # ── fetch ────────────────────────────────────────────────────────────
    def _get_with_retry(self, url: str, params: dict, tries: int = 4):
        for i in range(tries):
            try:
                r = self.client.get(url, params=params)
                if r.status_code == 429:
                    time.sleep(3 * (i + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:
                rprint(f"[red][Hardware] {params.get('q')}: {e}[/red]")
                return None
        rprint(f"[yellow][Hardware] rate-limited, skipped '{params.get('q')}'[/yellow]")
        return None

    def _search(self, q: str, category_id: int, pages: int = PAGES_PER_QUERY) -> list[dict]:
        out = []
        for page in range(1, pages + 1):
            data = self._get_with_retry(
                f"{BASE_API}/search",
                {"q": q, "category_id": category_id, "page": page, "per_page": 50, "sort": "newest"})
            if not isinstance(data, dict):
                break
            items = data.get("data", [])
            out.extend(items)
            if not items or page >= data.get("meta", {}).get("last_page", 1):
                break
            time.sleep(1.0)
        return out

    def collect(self, deep: bool = True) -> list[dict]:
        """Run every query, return deduped list of matching listings."""
        found: dict[str, dict] = {}
        for entry in WATCHLIST:
            for q in entry["queries"]:
                # steady state: page 1 only (sorted newest, <50 new per cycle); deep on seeding
                pages = entry.get("pages", PAGES_PER_QUERY) if deep else 1
                for item in self._search(q, CATEGORY_BY_KIND[entry["kind"]], pages):
                    # used only for GPU / CPU / PS5 (OLX 'state' field: new | used | none)
                    if entry["kind"] in ("gpu", "cpu", "ps5", "ram") and item.get("state") == "new":
                        continue
                    title = item.get("title", "") or ""
                    raw = item.get("price", 0)
                    try:
                        price = int(float(raw)) if raw not in (None, "") else 0
                    except (ValueError, TypeError):
                        price = 0
                    if not match_entry(entry, title, price):
                        continue
                    lid = str(item["id"])
                    if lid in found:
                        continue
                    slug = item.get("slug", "")
                    found[lid] = {
                        "id": lid,
                        "title": title,
                        "price": price,
                        "name": entry["name"],
                        "kind": entry["kind"],
                        "great": bool(price and price <= entry["great_price"]),
                        "broken": bool(BROKEN_RE.search(title)),
                        "url": f"https://olx.ba/artikal/{item['id']}",
                    }
                time.sleep(1.0)
        return list(found.values())

    # ── run ──────────────────────────────────────────────────────────────
    def run(self) -> list[str]:
        """Returns Telegram HTML messages for new matches / price drops."""
        seen = self._load_seen()
        first_run = seen is None
        results = self.collect(deep=first_run)
        seen = seen or {}
        messages = []

        for r in results:
            prev = seen.get(r["id"])
            reason = None
            if prev is None:
                reason = "NEW"
            elif prev and r["price"] and prev > 0 and r["price"] <= prev * (1 - PRICE_DROP_PCT / 100):
                reason = f"PRICE DROP {prev} → {r['price']} KM"
            seen[r["id"]] = r["price"]
            if reason and not first_run:
                messages.append(format_message(r, reason))

        self._save_seen(seen)
        if first_run:
            rprint(f"[cyan][Hardware] Seeded {len(results)} existing matches (no alerts on first run)[/cyan]")
        elif messages:
            rprint(f"[cyan][Hardware] {len(messages)} alert(s)[/cyan]")
        return messages

def format_message(r: dict, reason: str) -> str:
    icon = {"gpu": "🎮", "cpu": "🧠", "ps5": "🕹️", "ram": "💾"}.get(r["kind"], "🔧")
    tags = []
    if r["great"]:
        tags.append("🔥 <b>SNIPE</b>")
    if r["broken"]:
        tags.append("🛠 <b>BROKEN?</b>")
    price = f"{r['price']} KM" if r["price"] else "cijena na upit"
    head = " ".join(tags)
    title = r["title"].replace("<", "&lt;").replace(">", "&gt;")
    lines = [f"{icon} <b>{r['name']}</b> — {reason}"]
    if head:
        lines.append(head)
    lines += [title, f"💰 <b>{price}</b>", r["url"]]
    return "\n".join(lines)


if __name__ == "__main__":
    w = HardwareWatcher()
    if "--reset" in sys.argv:
        SEEN_FILE.unlink(missing_ok=True)
        print("seen state cleared")
    else:
        for r in sorted(w.collect(), key=lambda x: (x["name"], x["price"] or 10**9)):
            flags = ("SNIPE " if r["great"] else "") + ("BROKEN? " if r["broken"] else "")
            print(f"{r['name']:<16} {r['price']:>6} KM  {flags}{r['title'][:70]}  {r['url']}")

