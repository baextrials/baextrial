#!/usr/bin/env python3
"""BaexHub UGC fetcher. Jalan di GitHub Actions, menulis ugc.json di root repo.
Hanya pakai library bawaan Python (tanpa pip install)."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "ugc.json")

CATALOG = "https://catalog.roblox.com/v1/search/items/details"
THUMBS = "https://thumbnails.roblox.com/v1/assets"
UA = {"User-Agent": "Mozilla/5.0 (BaexHub UGC Finder)", "Accept": "application/json"}

# Category Roblox: 11 = Accessories, 3 = Clothing (4 ditolak Roblox dengan HTTP 400). Bisa diubah lewat env CATEGORIES
CATEGORIES = [int(c) for c in os.environ.get("CATEGORIES", "11,3").split(",") if c.strip()]
PAGES_PER_CATEGORY = int(os.environ.get("PAGES", "4"))
MAX_RELEASED = 300
PAGE_DELAY = 4  # detik jeda antar halaman, Roblox cepat membalas 429
KEEP_UPCOMING_DAYS = 60

NOTES = ("Bagian belum hadir hanya berisi item yang sudah terlihat di sistem Roblox sebelum dijual. "
         "Hadiah event dalam game yang belum diumumkan tidak punya data publik, jadi jumlahnya bisa kecil atau nol.")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get(url, params=None, retries=4):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429:
                try:
                    wait = int(e.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                time.sleep(min(wait or 10 * (i + 1), 45))
                continue
            if e.code >= 500:
                time.sleep(3)
                continue
            raise
        except Exception as e:  # jaringan / timeout
            last = e
            time.sleep(3)
    raise RuntimeError(f"gagal ambil {url}: {last}")


def fetch_category(cat):
    """Return (rows, lengkap). Kalau satu halaman gagal, halaman yang sudah didapat tetap dipakai."""
    out, cursor = [], None
    for n in range(PAGES_PER_CATEGORY):
        p = {"Category": cat, "MaxPrice": 0, "SortType": 3, "Limit": 30}
        if cursor:
            p["Cursor"] = cursor
        try:
            d = get(CATALOG, p)
        except Exception as e:
            log(f"category {cat} halaman {n + 1} gagal: {e}")
            return out, False
        out += d.get("data", [])
        cursor = d.get("nextPageCursor")
        if not cursor:
            break
        time.sleep(PAGE_DELAY)
    return out, True


def parse_iso(v):
    try:
        v = v.strip().replace("Z", "+00:00")
        v = re.sub(r"\.(\d{6})\d+", r".\1", v)  # potong pecahan detik > 6 digit
        dt = datetime.fromisoformat(v)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def future_start(d, now):
    """Cari tanda 'belum mulai dijual' di data item (defensif, nama field bisa berbeda)."""
    if "ComingSoon" in json.dumps(d.get("itemStatus", [])):
        return now  # status coming soon tanpa tanggal
    for k, v in d.items():
        kl = k.lower()
        if isinstance(v, str) and any(s in kl for s in ("salestart", "releasetime", "availablefrom", "onsaledate")):
            dt = parse_iso(v)
            if dt and dt > now:
                return dt
    return None


def is_free_ugc(d):
    if int(d.get("creatorTargetId") or 0) == 1 or d.get("creatorName") == "Roblox":
        return False
    return d.get("price") == 0 or d.get("priceStatus") == "Free"


def thumbnails(ids):
    m = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        try:
            d = get(THUMBS, {"assetIds": ",".join(map(str, chunk)), "returnPolicy": "PlaceHolder",
                             "size": "150x150", "format": "Png"})
            for t in d.get("data", []):
                if t.get("state") == "Completed" and t.get("imageUrl"):
                    m[t["targetId"]] = t["imageUrl"]
        except Exception as e:
            log("thumbnail gagal:", e)
        time.sleep(1)
    return m


def main():
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")

    old = {}
    if os.path.exists(OUT):
        try:
            for x in json.load(open(OUT, encoding="utf-8")).get("items", []):
                old[x["key"]] = x
        except Exception as e:
            log("ugc.json lama tidak terbaca:", e)

    raw, partial = {}, False
    for cat in CATEGORIES:
        rows, ok = fetch_category(cat)
        partial = partial or not ok
        log(f"category {cat}: {len(rows)} item" + ("" if ok else " (parsial)"))
        for d in rows:
            if d.get("id") is not None:
                raw[f"{d.get('itemType', 'Asset')}:{d['id']}"] = d
        time.sleep(PAGE_DELAY)

    if not raw:
        log("tidak ada data sama sekali, ugc.json lama dipertahankan")
        sys.exit(1)

    recs = {}
    for key, d in raw.items():
        if not is_free_ugc(d):
            continue
        typ, iid = d.get("itemType", "Asset"), d["id"]
        start = future_start(d, now)
        first = old.get(key, {}).get("firstSeen", now_iso)
        cid, ctype = d.get("creatorTargetId"), d.get("creatorType", "User")
        item_url = f"https://www.roblox.com/{'bundles' if typ == 'Bundle' else 'catalog'}/{iid}"
        creator_url = (f"https://www.roblox.com/communities/{cid}" if ctype == "Group"
                       else f"https://www.roblox.com/users/{cid}/profile")
        recs[key] = {
            "key": key, "name": d.get("name") or "Untitled UGC",
            "creator": d.get("creatorName") or "", "creatorType": "Grup" if ctype == "Group" else "Pengguna",
            "status": "upcoming" if start else "released", "price": "0 Robux",
            "releaseDate": start.date().isoformat() if start else first[:10],
            "image": "", "emoji": "🎁", "itemUrl": item_url, "creatorUrl": creator_url,
            "verified": bool(d.get("hasVerifiedBadge")), "firstSeen": first, "_type": typ, "_id": iid,
        }

    # upcoming lama yang belum muncul sebagai released: pertahankan sementara
    today = now.date().isoformat()
    cutoff = (now - timedelta(days=KEEP_UPCOMING_DAYS)).isoformat()
    for key, x in old.items():
        if key not in recs and x.get("status") == "upcoming" and x.get("firstSeen", "") >= cutoff \
                and (x.get("releaseDate") or "9999") >= today:
            recs[key] = {**x, "_type": x.get("_type", "Asset"), "_id": x.get("_id")}

    if partial:  # Roblox membatasi request: jangan buang item lama
        for key, x in old.items():
            if key not in recs and x.get("status") != "upcoming":
                recs[key] = {**x, "_type": x.get("_type", "Asset"), "_id": x.get("_id")}

    released = sorted((r for r in recs.values() if r["status"] != "upcoming"),
                      key=lambda r: r["firstSeen"], reverse=True)[:MAX_RELEASED]
    upcoming = [r for r in recs.values() if r["status"] == "upcoming"]
    final = upcoming + released

    ids = [r["_id"] for r in final if r["_type"] == "Asset" and r.get("_id") and not r.get("image")]
    thumbs = thumbnails(ids) if ids else {}
    for r in final:
        if not r.get("image") and r.get("_id") in thumbs:
            r["image"] = thumbs[r["_id"]]
        r.pop("_type", None)
        r.pop("_id", None)

    data = {
        "updated": now_iso,
        "source": "catalog.roblox.com",
        "counts": {"upcoming": len(upcoming), "released": len(released), "free": len(released)},
        "notes": NOTES,
        "items": final,
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log(f"selesai: {len(upcoming)} belum hadir, {len(released)} sudah hadir")


if __name__ == "__main__":
    main()
