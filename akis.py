"""Para nereye gidiyor? — emeklilik fonlarına net para girişi/çıkışı.

TEFAS'tan (pytefas, columns="info") her fonun günlük pay sayısı, yatırımcı sayısı,
fon büyüklüğü ve fiyatını çeker, akis/<KOD>.csv dosyalarına yazar:
    tarih,pay_sayisi,yatirimci,buyukluk,fiyat
İlk çalışmada ~5 yılı geriye doldurur; sonraki çalışmalarda yalnızca son günleri ekler.
Ardından flows.json üretir (sayfadaki "Para nereye gidiyor?" sekmesi bunu okur).

Net giriş (bir gün) = (bugünkü pay sayısı − dünkü pay sayısı) × bugünkü fiyat.
"""
import bisect
import glob
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

from update import category, company, theme  # aynı kategori kuralları

ROOT = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(ROOT, "akis")
OUT = os.path.join(ROOT, "flows.json")
BACK_DAYS = 5 * 365 + 75  # 5 yıl + tampon (strateji testi için)
CHUNK = 28               # TEFAS tek istekte en çok 28 gün veriyor
REFRESH = 7              # her gün son 7 günü yeniden çek (TEFAS düzeltmeleri için)
SPLIT = 0.25             # günlük fiyat değişimi bundan büyükse bölünme/birleşme say
PERIODS = {"1h": ("1 hafta", 7), "1a": ("1 ay", 1), "3a": ("3 ay", 3), "1y": ("1 yıl", 12)}


# ---------------------------------------------------------------- depolama
def load():
    data = {}
    for p in glob.glob(os.path.join(DIR, "*.csv")):
        code = os.path.basename(p)[:-4]
        rows = {}
        with open(p, encoding="utf-8") as fh:
            for ln in fh:
                a = ln.rstrip("\n").split(",")
                if len(a) == 5:
                    rows[a[0]] = (float(a[1]), int(float(a[2])), float(a[3]), float(a[4]))
        data[code] = rows
    return data


def save(data, codes=None):
    os.makedirs(DIR, exist_ok=True)
    for code in codes if codes is not None else data:
        rows = data[code]
        with open(os.path.join(DIR, f"{code}.csv"), "w", encoding="utf-8") as fh:
            for d in sorted(rows):
                s, i, a, p = rows[d]
                fh.write(f"{d},{s:.0f},{i},{a:.0f},{p:g}\n")


# ---------------------------------------------------------------- çekme
NAMES = {}


def fetch(cr, a, b, data):
    """[a, b] aralığını 28 günlük parçalarla çeker; hata olursa parçayı ikiye böler."""
    todo = []
    s = a
    while s <= b:
        e = min(s + timedelta(days=CHUNK - 1), b)
        todo.append((s, e))
        s = e + timedelta(days=1)
    touched = set()
    while todo:
        s, e = todo.pop(0)
        try:
            df = cr.fetch(s.isoformat(), e.isoformat(), kind="EMK", columns="info")
        except Exception as ex:  # noqa: BLE001
            print(f"{s} – {e}: hata {ex}", flush=True)
            if "Baslang" in str(ex):   # TEFAS bu kadar eski tarihi vermiyor: tekrar deneme
                continue
            if (e - s).days >= 2:
                m = s + (e - s) / 2
                todo[:0] = [(s, m), (m + timedelta(days=1), e)]
            time.sleep(11)
            continue
        n = 0
        for r in df.itertuples(index=False):
            try:
                sh, p = float(r.shares_outstanding), float(r.price)
                inv = int(float(r.investor_count or 0))
                aum = float(r.portfolio_size or 0)
            except (TypeError, ValueError):
                continue
            if not (p > 0) or sh != sh or sh < 0:
                continue
            code = str(r.fund_code)
            NAMES[code] = str(r.fund_name or "")
            data.setdefault(code, {})[str(r.date)[:10]] = (sh, inv, aum, p)
            touched.add(code)
            n += 1
        print(f"{s} – {e}: {n} satır ({time.strftime('%H:%M:%S')})", flush=True)
    return touched


# ---------------------------------------------------------------- hesap
def months_back(d, k):
    m = d.month - k
    y = d.year + (m - 1) // 12
    m = (m - 1) % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return d.replace(year=y, month=m, day=day)
        except ValueError:
            continue


def daily(rows, first_global, last_global):
    """Fonun günlük net akışı: [(tarih, akış TL)]. Yeni fonun ilk payları giriş,
    kapanan/birleşen fonun kalan payları çıkış sayılır (birleşmeler toplamda sıfırlanır)."""
    ds = sorted(rows)
    out, splits = [], 0
    prev = None
    if ds[0] > (first_global + timedelta(days=5)).isoformat():
        prev = (0.0, 0, 0.0, rows[ds[0]][3])        # yeni fon: sıfırdan başladı
    for d in ds:
        sh, _, _, p = rows[d]
        if prev is not None:
            if prev[0] > 0 and abs(p / prev[3] - 1) > SPLIT:
                splits += 1                            # pay bölünmesi: akış değil
            else:
                out.append((d, (sh - prev[0]) * p))
        prev = rows[d]
    if ds[-1] < (last_global - timedelta(days=7)).isoformat():
        nd = (date.fromisoformat(ds[-1]) + timedelta(days=1)).isoformat()
        out.append((nd, -prev[0] * prev[3]))          # fon kapandı / birleşti
    return out, splits


def at(rows, ds, d):
    """d tarihindeki ya da öncesindeki son kayıt."""
    lo, hi, r = 0, len(ds) - 1, None
    while lo <= hi:
        m = (lo + hi) // 2
        if ds[m] <= d:
            r, lo = ds[m], m + 1
        else:
            hi = m - 1
    return rows[r] if r else None


def build(data):
    meta = {}
    try:
        with open(os.path.join(ROOT, "data.json"), encoding="utf-8") as fh:
            for f in json.load(fh)["funds"]:
                meta[f["code"]] = f
    except Exception:  # noqa: BLE001
        pass
    data = {c: r for c, r in data.items() if r}
    alld = sorted({d for r in data.values() for d in r})
    first_g, last_g = date.fromisoformat(alld[0]), date.fromisoformat(alld[-1])
    # haftalar: son tarihten geriye 7'şer gün; sayfa grafiği son 52 haftayı, strateji testi hepsini kullanır
    n_wk = (last_g - first_g).days // 7
    all_wk = [last_g - timedelta(days=7 * k) for k in range(n_wk)][::-1]
    all_iso = [w.isoformat() for w in all_wk]
    wk_ends = all_wk[-52:]
    WK = {}
    starts = {k: (last_g - timedelta(days=7)) if k == "1h" else months_back(last_g, m)
              for k, (_, m) in PERIODS.items()}
    funds, total_splits = [], 0
    for code in sorted(data):
        rows = data[code]
        ds = sorted(rows)
        fl, sp = daily(rows, first_g, last_g)
        total_splits += sp
        name = (meta.get(code) or {}).get("name") or NAMES.get(code) or code
        m = meta.get(code) or {}
        cat = m.get("cat") or category(name)
        g = m.get("g") or {}
        grp = cat
        if (m.get("tema") or theme(name)) == "Yabancı / Teknoloji" or (g.get("yabanci") or 0) >= 50:
            grp = "Yabancı hisse"
        elif cat in ("Hisse Senedi", "Endeks"):
            grp = "Hisse (yurt içi)"
        alive = ds[-1] >= (last_g - timedelta(days=7)).isoformat()
        end = rows[ds[-1]] if alive else (0, 0, 0, 0)
        per = {}
        for k, s in starts.items():
            si = s.isoformat()
            if si < alld[0]:
                continue
            if not alive and ds[-1] <= si:     # dönemden önce kapanmış
                per[k] = [0, 0, 0]
                continue
            f = sum(v for d, v in fl if si < d <= last_g.isoformat())
            b = at(rows, ds, si) or (0, 0, 0, 0)
            per[k] = [round(f), end[1] - b[1], round(b[2])]
        full = [0.0] * len(all_iso)
        for d, v in fl:
            i = bisect.bisect_left(all_iso, d)
            if i < len(all_iso) and (i > 0 or d > (all_wk[0] - timedelta(days=7)).isoformat()):
                full[i] += v
        aum_w, j = [], -1
        for z in all_iso:                      # hafta sonundaki fon büyüklüğü
            while j + 1 < len(ds) and ds[j + 1] <= z:
                j += 1
            aum_w.append(round(rows[ds[j]][2] / 1e6) if j >= 0 and (alive or ds[-1] >= z) else 0)
        first_i = bisect.bisect_left(all_iso, ds[0])
        WK[code] = [first_i, [round(x / 1e3) for x in full[first_i:]], aum_w[first_i:]]
        wk = [round(x / 1e3) for x in full[-len(wk_ends):]]
        funds.append({
            "c": code, "n": name, "co": m.get("co") or company(name), "cat": cat, "grp": grp,
            "oks": "OKS" in name.upper().split(), "aum": round(end[2]), "inv": end[1], "p": per, "wk": wk,
        })
    out = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "dataDate": last_g.isoformat(),
        "from": alld[0],
        "periods": {k: {"ad": PERIODS[k][0], "from": starts[k].isoformat()} for k in PERIODS if starts[k].isoformat() >= alld[0]},
        "weeks": [w.isoformat() for w in wk_ends],
        "splits": total_splits,
        "source": "TEFAS (pytefas): pay sayısı, yatırımcı sayısı, fon büyüklüğü, fiyat",
        "funds": funds,
    }
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    # strateji testi için tüm haftalar: {kod: [ilk hafta no, haftalık net giriş (bin TL), hafta sonu büyüklük (mn TL)]}
    with open(os.path.join(ROOT, "flows_wk.json"), "w", encoding="utf-8") as fh:
        json.dump({"weeks": all_iso, "f": WK}, fh, separators=(",", ":"))
    print(len(funds), "fon ->", OUT, "| veri:", alld[0], "→", alld[-1], "| bölünme:", total_splits)


def main():
    only_build = "--build" in sys.argv
    data = load()
    if not only_build:
        from pytefas import Crawler
        cr = Crawler(timeout=120, max_retry=6)
        today = date.today()
        target = today - timedelta(days=BACK_DAYS)
        firsts = [min(r) for r in data.values() if r]
        lasts = [max(r) for r in data.values() if r]
        touched = set()
        if not firsts:
            print("İlk doldurma:", target, "→", today, flush=True)
            touched |= fetch(cr, target, today, data)
        else:
            first = date.fromisoformat(min(firsts))
            if first > target + timedelta(days=5):
                print("Geriye doldurma:", target, "→", first - timedelta(days=1), flush=True)
                touched |= fetch(cr, target, first - timedelta(days=1), data)
            a = date.fromisoformat(max(lasts)) - timedelta(days=REFRESH)
            touched |= fetch(cr, a, today, data)
        if not touched and not firsts:
            sys.exit("TEFAS'tan veri alınamadı; mevcut veri korunuyor.")
        # 400 günden eski satırları at (dosyalar büyümesin)
        cut = (today - timedelta(days=BACK_DAYS + 10)).isoformat()
        for code, rows in data.items():
            for d in [d for d in rows if d < cut]:
                del rows[d]
                touched.add(code)
        save(data, touched)
    build(data)


if __name__ == "__main__":
    main()
