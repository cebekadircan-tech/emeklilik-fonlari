"""Tüm emeklilik (BES/OKS) fonlarının günlük fiyatlarını çeker, 1/3/5 yıllık
risk-getiri metriklerini hesaplar ve docs/data.json dosyasına yazar.

Kaynak: TEFAS fiyatlarını yayınlayan açık statik API
  https://ofzorbaci.github.io/tefas-fon-api/
Yalnızca Python standart kütüphanesi kullanır.
"""
import json
import math
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

API = os.environ.get("FON_API", "https://ofzorbaci.github.io/tefas-fon-api/funds")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
HIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hist")
DAYS = 252               # yıllık işlem günü (formüllerdeki 252)
WINDOWS = (1, 3, 5)      # yıl
COVER = 0.9              # pencerenin en az %90'ı veriyle dolu olmalı

TR = str.maketrans("İIŞĞÜÖÇışğüöç", "IISGUOCisguoc")


def ascii_up(s):
    return s.translate(TR).upper()


# Sıra önemli: ilk eşleşen kategori kazanır.
RULES = [
    ("Altın", ["ALTIN"]),
    ("Para Piyasası", ["PARA PIYASASI"]),
    ("Kira Sertifikası", ["KIRA SERTIFIKA"]),
    ("Döviz Borçlanma", ["DIS BORCLANMA", "EUROBOND", "DOVIZ", "YABANCI PARA", "DOLAR", "EURO"]),
    ("Fon Sepeti", ["FON SEPETI"]),
    ("Hisse Senedi", ["HISSE SENEDI"]),
    ("Endeks", ["ENDEKS"]),
    ("TL Borçlanma", ["BORCLANMA ARAC", "BONO", "TAHVIL", "KAMU BORC", "OZEL SEKTOR"]),
    ("Karma", ["KARMA"]),
    ("Değişken", ["DEGISKEN"]),
    ("Katkı", ["KATKI"]),
    ("Standart", ["STANDART"]),
    ("Başlangıç", ["BASLANGIC"]),
]


def category(name):
    n = ascii_up(name)
    for cat, keys in RULES:
        if any(k in n for k in keys):
            return cat
    if "KATILIM" in n:
        return "Katılım"
    return "Diğer"


THEME_FOREIGN = ["YABANCI", "S&P", "GLOBAL", "TEKNOLOJI", "ABD ", "AMERIKA", "NASDAQ", "ULUSLARARASI", "YURT DISI", "YURTDISI"]


def theme(name):
    n = ascii_up(name)
    if "ALTIN" in n:
        return "Altın"
    if any(k in n for k in THEME_FOREIGN) and "BORCLANMA" not in n:
        return "Yabancı / Teknoloji"
    return ""


# --- Portföy dağılımı (TEFAS, pytefas ile) -------------------------------
# Kolon adları pytefas sürümüne göre değişebileceği için anahtar kelimeyle eşleştirilir.
GROUPS = {
    "altin": ["gold", "precious", "metal", "altin"],
    "yabanci": ["foreign_stock", "foreign_equity", "foreign_share", "foreign_etf", "foreign_security", "yabanci_hisse"],
    "doviz": ["eurobond", "fx", "foreign_currency", "foreign_debt", "foreign_bond", "external_debt", "foreign_lease",
              "foreign_government", "foreign_private", "doviz"],
}


def group_of(col):
    c = col.lower()
    for g, keys in GROUPS.items():
        if g != "doviz" and any(k in c for k in keys):
            return g
    if any(k in c for k in GROUPS["doviz"]) and not any(k in c for k in GROUPS["yabanci"]):
        return "doviz"
    return None


def fetch_allocation():
    """Son iş günlerinden ilk dolu günün EMK portföy dağılımı: {kod: {kolon: yüzde}}"""
    try:
        from pytefas import Crawler
    except Exception as e:  # noqa: BLE001
        print("pytefas yok, dağılım atlandı:", e)
        return {}
    cr = Crawler(timeout=90, max_retry=5)
    d = date.today()
    for _ in range(10):
        try:
            df = cr.fetch(d.isoformat(), kind="EMK", columns="breakdown")
        except Exception as e:  # noqa: BLE001
            print("dağılım alınamadı", d, e)
            df = None
        if df is not None and len(df):
            code_col = next((c for c in ("fund_code", "code", "FONKODU") if c in df.columns), None)
            pct_cols = [c for c in df.columns if c.endswith("_pct")]
            print("Dağılım tarihi:", d, "| kolonlar:", ", ".join(pct_cols))
            print("Eşleşme:", {c: group_of(c) for c in pct_cols if group_of(c)})
            out = {}
            for _, row in df.iterrows():
                vals = {c[:-4]: round(float(row[c]), 2) for c in pct_cols
                        if row[c] == row[c] and float(row[c]) > 0}
                out[str(row[code_col])] = vals
            return out
        d = d.fromordinal(d.toordinal() - 1)
    return {}


def summarize(alloc):
    g = {"altin": 0.0, "yabanci": 0.0, "doviz": 0.0}
    for col, v in alloc.items():
        k = group_of(col + "_pct")
        if k:
            g[k] += v
    return {k: round(v, 1) for k, v in g.items()}


def company(name):
    for sep in (" A.Ş.", " A.S.", " AŞ "):
        i = name.find(sep)
        if i > 0:
            return name[:i + len(sep)].strip()
    return name.split(" EMEKL")[0].strip()


def get(url, tries=4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "bes-risk/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            if k == tries - 1:
                print("HATA", url, e, file=sys.stderr)
                return None
            time.sleep(2 * (k + 1))


def metrics(dates, prices):
    """Tweet/Excel'deki yöntemle aynı: basit günlük getiri, *252, KAREKÖK(252)."""
    r = [prices[i] / prices[i - 1] - 1 for i in range(1, len(prices))]
    n = len(r)
    if n < 20:
        return None
    mean = sum(r) / n
    var = sum((x - mean) ** 2 for x in r) / (n - 1)
    down = math.sqrt(sum(x * x for x in r if x < 0) / n)
    peak, mdd, peak_i, dd_peak_i, dd_i = prices[0], 0.0, 0, 0, 0
    for i, p in enumerate(prices):
        if p > peak:
            peak, peak_i = p, i
        dd = p / peak - 1
        if dd < mdd:
            mdd, dd_i, dd_peak_i = dd, i, peak_i
    yrs = (dates[-1] - dates[0]).days / 365.25
    cagr = (prices[-1] / prices[0]) ** (1 / yrs) - 1 if yrs > 0 else None
    return {
        "mu": round(mean * DAYS, 6),                 # yıllık ortalama getiri
        "sd": round(math.sqrt(var) * math.sqrt(DAYS), 6),
        "dd": round(down * math.sqrt(DAYS), 6),      # aşağı yönlü sapma
        "cagr": round(cagr, 6) if cagr is not None else None,
        "mdd": round(mdd, 6),
        "mddFrom": dates[dd_peak_i].isoformat(),
        "mddTo": dates[dd_i].isoformat(),
        "tot": round(prices[-1] / prices[0] - 1, 6),
        "yrs": round(yrs, 2),
        "from": dates[0].isoformat(),
    }


# --- Dolar bazında metrikler (fiyat / USDTRY), Fonlar sekmesindeki "Dolar" görünümü için ---
def usd_rate():
    """market.json'daki USD/TRY serisi: (tarihler, kurlar)"""
    try:
        with open(os.path.join(os.path.dirname(OUT), "market.json"), encoding="utf-8") as fh:
            u = json.load(fh).get("usd") or []
    except Exception:  # noqa: BLE001
        return None
    return ([d for d, _ in u], [float(v) for _, v in u]) if u else None


def add_usd(rows):
    """Her fon için hist/*.csv fiyatlarını dolara çevirip 1/3/5 yıllık metrikleri r["wu"] içine yazar."""
    import bisect
    U = usd_rate()
    if not U:
        print("USD/TRY yok, dolar bazlı metrikler atlandı")
        return
    ud, uv = U
    for r in rows:
        hp = os.path.join(HIST, f"{r['code']}.csv")
        if not os.path.exists(hp):
            continue
        dates, prices = [], []
        with open(hp, encoding="utf-8") as fh:
            for ln in fh:
                d, p = ln.rstrip("\n").split(",")
                i = bisect.bisect_right(ud, d) - 1
                if i < 0 or float(p) <= 0:
                    continue
                dates.append(date.fromisoformat(d))
                prices.append(float(p) / uv[i])
        if len(prices) < 30:
            continue
        end, wu = dates[-1], {}
        for y in WINDOWS:
            try:
                start = end.replace(year=end.year - y)
            except ValueError:
                start = end.replace(year=end.year - y, day=28)
            before = [i for i, d in enumerate(dates) if d <= start]
            if before:
                s = before[-1]
            else:
                s = 0
                if (end - dates[0]).days / (end - start).days < COVER:
                    continue
            m = metrics(dates[s:], prices[s:])
            if m:
                wu[str(y)] = m
        r["wu"] = wu
        r["curU"] = round(prices[-1] / max(prices) - 1, 6)


def fund_row(f):
    h = get(f"{API}/history/{f['code']}.json")
    if not h or not h.get("prices"):
        return None
    pts = []
    for d, p in h["prices"]:
        if p and p > 0:
            pts.append((date.fromisoformat(d), float(p)))
    pts.sort()
    if len(pts) < 30:
        return None
    dates = [d for d, _ in pts]
    prices = [p for _, p in pts]
    # Portföy sekmesi için günlük fiyat dosyası (satır bazlı: git farkları küçük kalır)
    os.makedirs(HIST, exist_ok=True)
    hp = os.path.join(HIST, f"{f['code']}.csv")
    older = []
    if os.path.exists(hp):  # 5 yıldan eski (geriye doğru doldurulmuş) satırları koru
        first = pts[0][0].isoformat()
        with open(hp, encoding="utf-8") as fh:
            older = [ln for ln in fh if ln[:10] < first]
    with open(hp, "w", encoding="utf-8") as fh:
        fh.write("".join(older) + "".join(f"{d.isoformat()},{p:g}\n" for d, p in pts))
    end = dates[-1]
    row = {
        "code": f["code"],
        "name": f["name"],
        "co": company(f["name"]),
        "cat": category(f["name"]),
        "tema": theme(f["name"]),
        "oks": "OKS" in ascii_up(f["name"]).split(),
        "kat": "KATILIM" in ascii_up(f["name"]),
        "aum": f.get("aum"),
        "inv": f.get("investors"),
        "last": end.isoformat(),
        "cur": round(prices[-1] / max(prices) - 1, 6),   # güncel zirveden uzaklık
        "w": {},
    }
    for y in WINDOWS:
        try:
            start = end.replace(year=end.year - y)
        except ValueError:  # 29 Şubat
            start = end.replace(year=end.year - y, day=28)
        # başlangıç fiyatı: pencere başındaki ya da ondan önceki son fiyat (TEFAS dönem getirisi gibi)
        before = [i for i, d in enumerate(dates) if d <= start]
        if before:
            s = before[-1]
        else:
            s = 0
            if (end - dates[0]).days / (end - start).days < COVER:
                continue
        m = metrics(dates[s:], prices[s:])
        if m:
            row["w"][str(y)] = m
    return row if row["w"] else None


def main():
    latest = get(f"{API}/latest.json")
    if not latest:
        sys.exit("latest.json alınamadı; mevcut veri korunuyor.")
    funds = [f for f in latest["funds"] if f.get("kind") == "EMK"]
    print(len(funds), "emeklilik fonu")
    with ThreadPoolExecutor(max_workers=8) as ex:
        rows = [r for r in ex.map(fund_row, funds) if r]
    alloc = fetch_allocation()
    for r in rows:
        a = alloc.get(r["code"])
        if a is not None:
            r["alloc"] = a
            r["g"] = summarize(a)
    if len(rows) < 0.5 * len(funds):
        sys.exit(f"Sadece {len(rows)} fon hesaplanabildi; mevcut veri korunuyor.")
    rows.sort(key=lambda r: r["code"])
    out = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "dataDate": max(r["last"] for r in rows),
        "days": DAYS,
        "source": "TEFAS (fiyat: ofzorbaci.github.io/tefas-fon-api, dağılım: pytefas)",
        "allocOk": bool(alloc),
        "funds": rows,
    }
    add_usd(rows)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    print(len(rows), "fon yazıldı ->", OUT)


def usd_only():
    """Ağ olmadan: mevcut data.json'a dolar bazlı metrikleri ekler."""
    with open(OUT, encoding="utf-8") as fh:
        out = json.load(fh)
    add_usd(out["funds"])
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    print(sum(1 for r in out["funds"] if r.get("wu")), "fona dolar metrikleri eklendi")


if __name__ == "__main__":
    usd_only() if "--usd" in sys.argv else main()
