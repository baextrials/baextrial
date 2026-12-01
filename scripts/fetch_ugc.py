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
UA = {"User-Agent": "Mozilla/5.0 (BaexHub UGC Finder)", "Accept": "application/json"}

# Category Roblox: 11 = Accessories, 3 = Clothing (4 ditolak Roblox dengan HTTP 400). Bisa diubah lewat env CATEGORIES
CATEGORIES = [int(c) for c in os.environ.get("CATEGORIES", "11,3").split(",") if c.strip()]
PAGES_PER_CATEGORY = int(os.environ.get("PAGES", "6"))  # halaman per kombinasi kategori x urutan
MAX_RELEASED = 600
PAGE_DELAY = 4            # jeda antar halaman katalog (Roblox cepat membalas 429)
MODEL_BUDGET = int(os.environ.get("MODEL_BUDGET", "20"))  # maksimal item yang dicari model 3D-nya per jalan
MODEL_MAX_TRY = 3
KEEP_UPCOMING_DAYS = 60
NO_3D_TYPES = {2, 11, 12}  # t-shirt, shirt, pants: tidak punya model 3D
# SortType katalog: 3 = terbaru diperbarui, 2 = terlaris, 1 = terfavorit (urutan beda = jendela item beda, hasilnya digabung)
SORTS = [int(x) for x in os.environ.get("SORTS", "3,2,1").split(",") if x.strip()]
ECONOMY = "https://economy.roblox.com/v2/assets/{}/details"
VERIFY_BUDGET = int(os.environ.get("VERIFY_BUDGET", "30"))  # item lama yang dicek ulang harganya per jalan
CARRY_MAX_HOURS = 24   # item lama yang tidak terbukti gratis dalam 24 jam disembunyikan
BUNDLE_MAX_DAYS = 3
DEADLINE = time.time() + int(os.environ.get("MAX_SECONDS", "900"))  # batas waktu total satu jalan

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
    """Satu kali coba, untuk tahap 3D. 429 langsung dilaporkan supaya jalan berikutnya yang lanjut."""
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited()
        raise


def fetch_category(cat, sort):
    """Return (rows, lengkap). Kalau satu halaman gagal, halaman yang sudah didapat tetap dipakai."""
    out, cursor = [], None
    for n in range(PAGES_PER_CATEGORY):
        if time.time() > DEADLINE:
            log("batas waktu tercapai, berhenti mengambil katalog")
            return out, False
        p = {"Category": cat, "MaxPrice": 0, "SortType": sort, "Limit": 30}
        if cursor:
            p["Cursor"] = cursor
        try:
            d = get(CATALOG, p)
        except Exception as e:
            log(f"category {cat} sort {sort} halaman {n + 1} gagal: {e}")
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


def dump_fields(rows):
    """Opsi 1: cetak struktur data asli ke log supaya kelihatan ada/tidaknya field jadwal rilis."""
    if not rows:
        return
    log("FIELDS:", sorted(rows[0].keys()))
    log("SAMPLE:", json.dumps(rows[0], ensure_ascii=False)[:1200])
    log("priceStatus:", dict(Counter(str(r.get("priceStatus")) for r in rows)))
    log("itemStatus:", dict(Counter(json.dumps(r.get("itemStatus", [])) for r in rows)))
    hits = sorted({k for r in rows for k in r
                   if any(t in k.lower() for t in ("date", "time", "start", "release", "sale", "soon", "deadline"))})
    log("FIELD BERBAU JADWAL:", hits)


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


def verify_carried(carried, now_iso):
    """Cek ulang harga item lama (API ekonomi). Yang sudah tidak gratis dibuang."""
    drop, checked = set(), 0
    for x in carried:
        if checked >= VERIFY_BUDGET or time.time() > DEADLINE:
            break
        checked += 1
        try:
            d = get_once(ECONOMY.format(x["id"]))
            if bool(d.get("IsForSale")) and d.get("PriceInRobux") in (None, 0):
                x["checkedAt"] = now_iso
                x.pop("verifyFail", None)
            else:
                drop.add(x["key"])
        except RateLimited:
            log("cek harga: kena 429, dilanjutkan di jalan berikutnya")
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                drop.add(x["key"])
            else:
                x["verifyFail"] = x.get("verifyFail", 0) + 1
                if x["verifyFail"] >= 3:
                    drop.add(x["key"])
        except Exception as e:
            log(f"cek harga {x['id']} gagal: {e}")
            x["verifyFail"] = x.get("verifyFail", 0) + 1
            if x["verifyFail"] >= 3:
                drop.add(x["key"])
        time.sleep(1.5)
    log(f"cek harga: {checked} dicek, {len(drop)} dibuang (tidak gratis / hilang)")
    return [x for x in carried if x["key"] not in drop]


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
            prev_data = json.load(open(OUT, encoding="utf-8"))
            for x in prev_data.get("items", []):
                x.setdefault("checkedAt", prev_data.get("updated") or x.get("firstSeen", ""))
                x.setdefault("lastSeen", x["checkedAt"])
                old[x["key"]] = x
        except Exception as e:
            log("ugc.json lama tidak terbaca:", e)

    raw, partial = {}, False
    for cat in CATEGORIES:
        for sort in SORTS:
            if time.time() > DEADLINE:
                partial = True
                break
            rows, ok = fetch_category(cat, sort)
            partial = partial or not ok
            log(f"category {cat} sort {sort}: {len(rows)} item" + ("" if ok else " (parsial)"))
            for d in rows:
                if d.get("id") is not None:
                    raw.setdefault(f"{d.get('itemType', 'Asset')}:{d['id']}", d)
            time.sleep(PAGE_DELAY)
    log(f"total unik dari katalog: {len(raw)}")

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
            "verified": bool(d.get("hasVerifiedBadge")), "firstSeen": first,
            "lastSeen": now_iso, "checkedAt": now_iso,
        }
        for k in ("image", "imageHd", "model", "modelTry"):  # jangan ambil ulang yang sudah ada
            if k in prev:
                rec[k] = prev[k]
        recs[key] = rec

    # upcoming lama yang belum muncul sebagai released: pertahankan sementara
    today = now.date().isoformat()
    cutoff = (now - timedelta(days=KEEP_UPCOMING_DAYS)).isoformat()
    for key, x in old.items():
        if key not in recs and x.get("status") == "upcoming" and x.get("firstSeen", "") >= cutoff \
                and (x.get("releaseDate") or "9999") >= today:
            recs[key] = revive(x)

    # akumulasi: item lama yang tidak terlihat kali ini tetap disimpan, tapi harganya dicek ulang bertahap
    cut_carry = (now - timedelta(hours=CARRY_MAX_HOURS)).isoformat()
    cut_bundle = (now - timedelta(days=BUNDLE_MAX_DAYS)).isoformat()
    carried = []
    for key, x in old.items():
        if key in recs or x.get("status") == "upcoming":
            continue
        x = revive(x)
        if x["type"] == "Bundle":
            if x.get("lastSeen", "") >= cut_bundle:
                recs[key] = x
        elif x.get("checkedAt", "") >= cut_carry:
            carried.append(x)
    carried.sort(key=lambda r: r.get("checkedAt", ""))
    carried = verify_carried(carried, now_iso)
    for x in carried:
        recs[x["key"]] = x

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

    add_models(final)

    data = {
        "updated": now_iso,
        "source": "catalog.roblox.com",
        "counts": {"upcoming": len(upcoming), "released": len(released), "free": len(released),
                   "with3d": sum(1 for r in final if r.get("model")), "carried": len(carried)},
        "notes": NOTES,
        "items": final,
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    log(f"selesai: {len(upcoming)} belum hadir, {len(released)} sudah hadir")


if __name__ == "__main__":
    main()
           
