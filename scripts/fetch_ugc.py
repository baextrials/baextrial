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
from collections import Counter
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "ugc.json")

CATALOG = "https://catalog.roblox.com/v1/search/items/details"
THUMBS = "https://thumbnails.roblox.com/v1/assets"
THUMB3D = "https://thumbnails.roblox.com/v1/assets-thumbnail-3d"
ECONOMY = "https://economy.roblox.com/v2/assets/{}/details"
GAMES = "https://games.roblox.com/v1/games"
UA = {"User-Agent": "Mozilla/5.0 (BaexHub UGC Finder)", "Accept": "application/json"}

# Category Roblox: 11 = Accessories, 3 = Clothing (4 ditolak Roblox dengan HTTP 400). Bisa diubah lewat env CATEGORIES
CATEGORIES = [int(c) for c in os.environ.get("CATEGORIES", "11,3").split(",") if c.strip()]
PAGES_PER_CATEGORY = int(os.environ.get("PAGES", "4"))
MAX_RELEASED = 300
PAGE_DELAY = 4            # jeda antar halaman katalog (Roblox cepat membalas 429)
MODEL_BUDGET = int(os.environ.get("MODEL_BUDGET", "20"))  # maksimal item yang dicari model 3D-nya per jalan
MODEL_MAX_TRY = 3
DETAIL_BUDGET = int(os.environ.get("DETAIL_BUDGET", "30"))  # maksimal item yang diambil detailnya per jalan
DETAIL_MAX_TRY = 3
KEEP_UPCOMING_DAYS = 60
NO_3D_TYPES = {2, 11, 12}  # t-shirt, shirt, pants: tidak punya model 3D

# assetType (Enum.AssetType) -> (type, placement). Nilai angka dari dokumentasi Roblox,
# teks type/placement adalah pengelompokan situs ini (bukan teks resmi marketplace).
ASSET_TYPES = {
    2: ("Classic Clothing", "Clothing | T-Shirt"),
    8: ("Head Accessories", "Accessories | Head"),
    11: ("Classic Clothing", "Clothing | Shirt"),
    12: ("Classic Clothing", "Clothing | Pants"),
    17: ("Body", "Body | Head"),
    18: ("Body", "Body | Face"),
    19: ("Gear", "Gear"),
    41: ("Hair Accessories", "Accessories | Hair"),
    42: ("Face Accessories", "Accessories | Face"),
    43: ("Neck Accessories", "Accessories | Neck"),
    44: ("Shoulder Accessories", "Accessories | Shoulder"),
    45: ("Front Accessories", "Accessories | Front"),
    46: ("Back Accessories", "Accessories | Back"),
    47: ("Waist Accessories", "Accessories | Waist"),
    57: ("Ear Accessories", "Accessories | Ear"),
    58: ("Eye Accessories", "Accessories | Eye"),
    61: ("Emote", "Animation | Emote"),
    64: ("Layered Clothing", "Clothing | T-Shirt"),
    65: ("Layered Clothing", "Clothing | Shirt"),
    66: ("Layered Clothing", "Clothing | Pants"),
    67: ("Layered Clothing", "Clothing | Jacket"),
    68: ("Layered Clothing", "Clothing | Sweater"),
    69: ("Layered Clothing", "Clothing | Shorts"),
    70: ("Layered Clothing", "Clothing | Left Shoe"),
    71: ("Layered Clothing", "Clothing | Right Shoe"),
    72: ("Layered Clothing", "Clothing | Dress/Skirt"),
    76: ("Face Accessories", "Accessories | Eyebrow"),
    77: ("Face Accessories", "Accessories | Eyelash"),
    79: ("Body", "Body | Dynamic Head"),
}

NOTES = ("Bagian belum hadir hanya berisi item yang sudah terlihat di sistem Roblox sebelum dijual. "
         "Hadiah event dalam game yang belum diumumkan tidak punya data publik, jadi jumlahnya bisa kecil atau nol.")


class RateLimited(Exception):
    pass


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


def get_once(url, params=None):
    """Satu kali coba, untuk tahap pengayaan. 429 langsung dilaporkan supaya jalan berikutnya yang lanjut."""
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited()
        raise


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
        # samakan pecahan detik menjadi 6 digit
        v = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), v)
        dt = datetime.fromisoformat(v)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def iso_or_none(v):
    dt = parse_iso(v) if isinstance(v, str) else None
    return dt.isoformat(timespec="seconds") if dt else None


def count_or_none(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def item_details(d):
    """Detail tambahan. None = Roblox tidak mengirim datanya (beda dengan angka 0 asli)."""
    if d.get("itemType") == "Bundle":
        type_name, placement = "Bundle", None
    else:
        type_name, placement = ASSET_TYPES.get(d.get("assetType"), (None, None))
    total = count_or_none(d.get("totalQuantity"))
    left = count_or_none(d.get("unitsAvailableForConsumption"))
    sold = total - left if total and left is not None and left <= total else None
    return {
        "typeName": type_name,
        "placement": placement,
        "totalQty": total or None,
        "sold": sold,
        "maxPerUser": count_or_none(d.get("quantityLimitPerUser")) or None,
        "favorites": count_or_none(d.get("favoriteCount")),
        "units": left,
        "originalPrice": count_or_none(d.get("price")),
        "bestPrice": count_or_none(d.get("lowestResalePrice")) or count_or_none(d.get("lowestPrice")) or None,
        "hasResellers": d.get("hasResellers") if isinstance(d.get("hasResellers"), bool) else None,
        "saleLocation": d.get("saleLocationType") if isinstance(d.get("saleLocationType"), str) else None,
    }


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


def dump_fields(rows):
    """Opsi 1: cetak struktur data asli ke log supaya kelihatan ada/tidaknya field jadwal rilis."""
    if not rows:
        return
    log("FIELDS:", sorted({k for r in rows for k in r}))
    log("SAMPLE:", json.dumps(rows[0], ensure_ascii=False)[:1200])
    log("priceStatus:", dict(Counter(str(r.get("priceStatus")) for r in rows)))
    log("itemStatus:", dict(Counter(json.dumps(r.get("itemStatus", [])) for r in rows)))
    hits = sorted({k for r in rows for k in r
                   if any(t in k.lower() for t in ("date", "time", "start", "release", "sale", "soon", "deadline",
                                                   "created", "quantity", "units"))})
    log("FIELD BERBAU JADWAL/JUMLAH:", hits)


def thumbnails(ids, size):
    m = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        try:
            d = get(THUMBS, {"assetIds": ",".join(map(str, chunk)), "returnPolicy": "PlaceHolder",
                             "size": size, "format": "Png"})
            for t in d.get("data", []):
                if t.get("state") == "Completed" and t.get("imageUrl"):
                    m[t["targetId"]] = t["imageUrl"]
        except Exception as e:
            log(f"thumbnail {size} gagal:", e)
        time.sleep(1)
    return m


def add_details(final):
    """Waktu dibuat + game tempat item dijual, dari economy API (satu request per item).
    SaleLocation.UniverseIds belum terverifikasi: cek baris 'SaleLocation contoh' di log."""
    todo = [r for r in final if r.get("type") == "Asset" and r.get("id")
            and (not r.get("createdAt") or "universes" not in r)
            and r.get("detailTry", 0) < DETAIL_MAX_TRY]
    todo.sort(key=lambda r: r.get("detailTry", 0))  # yang belum pernah dicoba didahulukan
    logged = False
    for r in todo[:DETAIL_BUDGET]:
        try:
            d = get_once(ECONOMY.format(r["id"]))
            if not logged:
                log("SaleLocation contoh:", json.dumps(d.get("SaleLocation")), "| keys:", sorted(d))
                logged = True
            created = iso_or_none(d.get("Created"))
            if created and not r.get("createdAt"):
                r["createdAt"] = created
            updated = iso_or_none(d.get("Updated"))
            if updated:
                r["updatedAt"] = updated
            sale = d.get("SaleLocation")
            ids = sale.get("UniverseIds") if isinstance(sale, dict) else None
            if isinstance(ids, list):
                r["universes"] = [i for i in ids if isinstance(i, int) and i > 0][:5]
            if not r.get("createdAt") or "universes" not in r:
                r["detailTry"] = r.get("detailTry", 0) + 1
        except RateLimited:
            log("detail: kena 429, dilanjutkan di jalan berikutnya")
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                log(f"detail: ditolak HTTP {e.code}, tahap ini dihentikan")
                break
            r["detailTry"] = r.get("detailTry", 0) + 1
            log(f"detail {r['id']} gagal: {e}")
        except Exception as e:
            r["detailTry"] = r.get("detailTry", 0) + 1
            log(f"detail {r['id']} gagal: {e}")
        time.sleep(2)
    log(f"detail: {sum(1 for r in final if r.get('createdAt'))} punya waktu dibuat, "
        f"{sum(1 for r in final if r.get('universes'))} punya game")


def add_games(final):
    """Ubah universe ID menjadi link halaman game."""
    todo = [r for r in final if r.get("universes") and not r.get("games")]
    ids = sorted({u for r in todo for u in r["universes"]})
    found = {}
    for i in range(0, len(ids), 50):
        try:
            d = get(GAMES, {"universeIds": ",".join(map(str, ids[i:i + 50]))})
            for g in d.get("data", []):
                place = g.get("rootPlaceId")
                if isinstance(place, int) and place > 0:
                    found[g.get("id")] = {"name": g.get("name") or "Game",
                                          "url": f"https://www.roblox.com/games/{place}"}
        except Exception as e:
            log("data game gagal:", e)
        time.sleep(1)
    for r in todo:
        games = [found[u] for u in r["universes"] if u in found]
        if games:
            r["games"] = games
    log(f"game: {sum(1 for r in final if r.get('games'))} item punya link game")


def add_models(final):
    """Ambil manifest model 3D (obj + tekstur) bertahap, maksimal MODEL_BUDGET item per jalan."""
    todo = [r for r in final if r.get("type") == "Asset" and "model" not in r
            and r.get("modelTry", 0) < MODEL_MAX_TRY and r.get("at") not in NO_3D_TYPES]
    done = 0
    for r in todo:
        if done >= MODEL_BUDGET:
            break
        done += 1
        try:
            d = get_once(THUMB3D, {"assetId": r["id"]})
            st = d.get("state")
            if st == "Completed" and d.get("imageUrl"):
                m = get_once(d["imageUrl"])
                r["model"] = {"obj": m["obj"], "tex": m.get("textures") or [],
                              "cam": m.get("camera"), "aabb": m.get("aabb")}
            elif st in ("Error", "Blocked", "NotAvailable"):
                r["model"] = False
            else:  # Pending dsb
                r["modelTry"] = r.get("modelTry", 0) + 1
        except RateLimited:
            log("3D: kena 429, dilanjutkan di jalan berikutnya")
            break
        except Exception as e:
            r["modelTry"] = r.get("modelTry", 0) + 1
            log(f"3D {r['id']} gagal: {e}")
        time.sleep(2)
    log(f"3D: dicoba {done}, total punya model {sum(1 for r in final if r.get('model'))}")


def revive(x):
    x = dict(x)
    t, _, i = x.get("key", "").partition(":")
    x.setdefault("type", t or "Asset")
    x.setdefault("id", int(i) if i.isdigit() else i)
    return x


def main():
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")

    old = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                for x in json.load(f).get("items", []):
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

    dump_fields(list(raw.values()))

    recs = {}
    for key, d in raw.items():
        if not is_free_ugc(d):
            continue
        typ, iid = d.get("itemType", "Asset"), d["id"]
        start = future_start(d, now)
        prev = old.get(key, {})
        first = prev.get("firstSeen", now_iso)
        cid, ctype = d.get("creatorTargetId"), d.get("creatorType", "User")
        item_url = f"https://www.roblox.com/{'bundles' if typ == 'Bundle' else 'catalog'}/{iid}"
        creator_url = (f"https://www.roblox.com/communities/{cid}" if ctype == "Group"
                       else f"https://www.roblox.com/users/{cid}/profile")
        rec = {
            "key": key, "id": iid, "type": typ, "at": d.get("assetType"),
            "name": d.get("name") or "Untitled UGC",
            "creator": d.get("creatorName") or "", "creatorType": "Grup" if ctype == "Group" else "Pengguna",
            "status": "upcoming" if start else "released", "price": "0 Robux",
            "releaseDate": start.date().isoformat() if start else first[:10],
            "emoji": "🎁", "itemUrl": item_url, "creatorUrl": creator_url,
            "verified": bool(d.get("hasVerifiedBadge") or d.get("creatorHasVerifiedBadge")), "firstSeen": first,
        }
        rec.update(item_details(d))
        for k in ("image", "imageHd", "model", "modelTry", "createdAt", "detailTry", "universes", "games", "updatedAt"):  # jangan ambil ulang
            if k in prev:
                rec[k] = prev[k]
        created = iso_or_none(d.get("itemCreatedUtc"))
        if created:
            rec["createdAt"] = created
        recs[key] = rec

    # upcoming lama yang belum muncul sebagai released: pertahankan sementara
    today = now.date().isoformat()
    cutoff = (now - timedelta(days=KEEP_UPCOMING_DAYS)).isoformat()
    for key, x in old.items():
        if key not in recs and x.get("status") == "upcoming" and x.get("firstSeen", "") >= cutoff \
                and (x.get("releaseDate") or "9999") >= today:
            recs[key] = revive(x)

    if partial:  # Roblox membatasi request: jangan buang item lama
        for key, x in old.items():
            if key not in recs and x.get("status") != "upcoming":
                recs[key] = revive(x)

    released = sorted((r for r in recs.values() if r["status"] != "upcoming"),
                      key=lambda r: r["firstSeen"], reverse=True)[:MAX_RELEASED]
    upcoming = [r for r in recs.values() if r["status"] == "upcoming"]
    final = upcoming + released

    assets = [r for r in final if r.get("type") == "Asset" and r.get("id")]
    t150 = thumbnails([r["id"] for r in assets if not r.get("image")], "150x150")
    t420 = thumbnails([r["id"] for r in assets if not r.get("imageHd")], "420x420")
    for r in assets:
        if not r.get("image") and r["id"] in t150:
            r["image"] = t150[r["id"]]
        if not r.get("imageHd") and r["id"] in t420:
            r["imageHd"] = t420[r["id"]]

    add_details(final)
    add_games(final)
    add_models(final)

    data = {
        "updated": now_iso,
        "source": "catalog.roblox.com",
        "counts": {"upcoming": len(upcoming), "released": len(released), "free": len(released),
                   "with3d": sum(1 for r in final if r.get("model"))},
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
