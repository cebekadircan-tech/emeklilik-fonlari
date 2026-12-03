"""Veri doğrulama: sitedeki verileri bağımsız kaynaklarla karşılaştırır.

1. Fon fiyatları (hist/*.csv)  ↔ TEFAS (pytefas) — son 10 iş günü, tüm emeklilik fonları
2. Eski fiyatlar               ↔ TEFAS — geçmişten 4 örnek gün, tüm fonlar
3. Pay sayısı / yatırımcı      ↔ TEFAS (akis/*.csv) — son günler
4. USD/TRY (market.json)       ↔ TCMB döviz alış kurları (son 10 iş günü)
5. Ons altın ve SPY            ↔ Stooq (Yahoo'dan bağımsız ikinci kaynak)
Sonuç dogrulama.json'a yazılır ve ekrana basılır. Siteye bir şey yazmaz.
"""
import csv
import io
import json
import os
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta

from pytefas import Crawler

ROOT = os.path.dirname(os.path.abspath(__file__))
R = {}


def load_hist(code):
    p = os.path.join(ROOT, "hist", f"{code}.csv")
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as fh:
        return {a: float(b) for a, b in (ln.strip().split(",") for ln in fh if "," in ln)}


def load_akis(code):
    p = os.path.join(ROOT, "akis", f"{code}.csv")
    if not os.path.exists(p):
        return {}
    out = {}
    with open(p, encoding="utf-8") as fh:
        for ln in fh:
            a = ln.strip().split(",")
            if len(a) == 5:
                out[a[0]] = (float(a[1]), int(float(a[2])), float(a[3]), float(a[4]))
    return out


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as ex:  # noqa: BLE001
            err = ex
            time.sleep(3 * (i + 1))
    raise err


def cmp_prices(df, label, hist_cache, akis=False):
    n = ok = miss = 0
    bad = []
    a_n = a_ok = 0
    a_bad = []
    for r in df.itertuples(index=False):
        code, d, p = str(r.fund_code), str(r.date)[:10], float(r.price)
        if code not in hist_cache:
            hist_cache[code] = load_hist(code)
        h = hist_cache[code]
        if not h:
            continue
        if d not in h:
            miss += 1
            continue
        n += 1
        if abs(h[d] / p - 1) < 1e-6:
            ok += 1
        else:
            bad.append([code, d, h[d], p])
        if akis:
            a = load_akis(code).get(d)
            if a:
                a_n += 1
                if abs(a[0] - float(r.shares_outstanding)) < 1 and a[1] == int(r.investor_count):
                    a_ok += 1
                else:
                    a_bad.append([code, d, a[0], float(r.shares_outstanding), a[1], int(r.investor_count)])
    mx = max([abs(x[2] / x[3] - 1) for x in bad] or [0])
    R[label] = {"karsilastirilan": n, "ayni": ok, "farkli": len(bad), "maks_goreli_fark": mx, "1e-4_ustu": sum(1 for x in bad if abs(x[2] / x[3] - 1) > 1e-4), "sitede_yok": miss, "ornek_farklar": sorted(bad, key=lambda x: -abs(x[2] / x[3] - 1))[:8]}
    if akis:
        R["pay_yatirimci_son_gunler"] = {"karsilastirilan": a_n, "ayni": a_ok, "farkli": len(a_bad), "ornek_farklar": a_bad[:10]}
    print(label, R[label], flush=True)


def main():
    cr = Crawler(timeout=120, max_retry=6)
    today = date.today()
    cache = {}
    # 1+3: son 14 takvim günü
    df = cr.fetch((today - timedelta(days=14)).isoformat(), today.isoformat(), kind="EMK", columns="info")
    cmp_prices(df, "fiyat_son_10_is_gunu", cache, akis=True)
    R["tefas_fon_sayisi"] = int(df["fund_code"].nunique())
    with open(os.path.join(ROOT, "data.json"), encoding="utf-8") as fh:
        D = json.load(fh)
    site = {f["code"] for f in D["funds"]}
    tef = set(df["fund_code"].astype(str))
    R["fon_listesi"] = {"sitede": len(site), "tefasta": len(tef), "sitede_olmayan": sorted(tef - site)[:30], "tefasta_olmayan": sorted(site - tef)[:30]}
    # 2: geçmişten örnek günler
    for d in ["2022-06-15", "2023-09-14", "2024-12-16", "2025-08-14"]:
        try:
            dfo = cr.fetch(d, d, kind="EMK", columns="info")
            cmp_prices(dfo, f"fiyat_{d}", cache)
        except Exception as ex:  # noqa: BLE001
            R[f"fiyat_{d}"] = {"hata": str(ex)}
    with open(os.path.join(ROOT, "market.json"), encoding="utf-8") as fh:
        M = json.load(fh)
    usd = dict(M["usd"])
    # 4: TCMB
    rows = []
    d = today
    while len(rows) < 10 and (today - d).days < 25:
        if d.weekday() < 5:
            url = f"https://www.tcmb.gov.tr/kurlar/{d:%Y%m}/{d:%d%m%Y}.xml"
            try:
                x = ET.fromstring(get(url))
                for c in x.findall("Currency"):
                    if c.get("CurrencyCode") == "USD":
                        tc = float(c.findtext("ForexBuying"))
                        s = usd.get(d.isoformat())
                        rows.append([d.isoformat(), tc, s, None if s is None else round((s / tc - 1) * 100, 3)])
            except Exception:  # noqa: BLE001
                pass
        d -= timedelta(days=1)
    diffs = [abs(r[3]) for r in rows if r[3] is not None]
    R["usdtry_tcmb"] = {"gun": len(rows), "maks_fark_yuzde": max(diffs) if diffs else None, "ort_fark_yuzde": round(sum(diffs) / len(diffs), 3) if diffs else None, "satirlar": rows}
    print("usd", R["usdtry_tcmb"], flush=True)

    # 5: Stooq
    def stooq(sym):
        txt = get(f"https://stooq.com/q/d/l/?s={sym}&i=d").decode()
        out = {}
        for r in csv.DictReader(io.StringIO(txt)):
            try:
                out[r["Date"]] = float(r["Close"])
            except (KeyError, ValueError):
                pass
        return out

    def usd_at(dd):
        ks = sorted(k for k in usd if k <= dd)
        return usd[ks[-1]] if ks else None

    try:
        xau = stooq("xauusd")
        g = dict(M["gold"])
        rows = []
        for dd in sorted(g)[-12:]:
            if dd in xau and usd_at(dd):
                ref = xau[dd] * usd_at(dd) / 31.1035
                rows.append([dd, round(g[dd], 2), round(ref, 2), round((g[dd] / ref - 1) * 100, 3)])
        R["gram_altin_stooq"] = {"satirlar": rows, "maks_fark_yuzde": max(abs(r[3]) for r in rows) if rows else None}
    except Exception as ex:  # noqa: BLE001
        R["gram_altin_stooq"] = {"hata": str(ex)}
    try:
        spy = stooq("spy.us")
        s = dict(M["spx"])
        ds = [dd for dd in sorted(s) if dd in spy][-260:]
        if len(ds) > 20:
            # temettü dahil seri ile fiyat serisi: 1 yıllık getiri farkı ≈ temettü verimi (~%1,2)
            a, b = ds[0], ds[-1]
            site_ret = (s[b] / usd_at(b)) / (s[a] / usd_at(a)) - 1
            px_ret = spy[b] / spy[a] - 1
            R["spy_stooq_1y"] = {"baslangic": a, "bitis": b, "site_getiri_usd": round(site_ret * 100, 2), "stooq_fiyat_getirisi": round(px_ret * 100, 2), "fark_puan": round((site_ret - px_ret) * 100, 2), "not": "Site serisi temettü dahil; fark yaklaşık temettü verimi kadar olmalı"}
    except Exception as ex:  # noqa: BLE001
        R["spy_stooq_1y"] = {"hata": str(ex)}
    # ikinci kaynaklar: anlık ons altın (gold-api.com) ve S&P 500 endeksi (FRED)
    try:
        oz = float(json.loads(get("https://api.gold-api.com/price/XAU"))["price"])
        g = M["gold"][-1]
        gr = oz * usd[M["usd"][-1][0]] / 31.1035
        R["gram_altin_goldapi"] = {"site_tarih": g[0], "site": round(g[1], 2), "anlik_ons_usd": oz, "anlik_gram_tl": round(gr, 2), "fark_yuzde": round((g[1] / gr - 1) * 100, 2), "not": "Site son kapanış, karşılaştırma anlık fiyat"}
    except Exception as ex:  # noqa: BLE001
        R["gram_altin_goldapi"] = {"hata": str(ex)}
    try:
        txt = get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500").decode()
        sp = {}
        for r in csv.reader(io.StringIO(txt)):
            try:
                sp[r[0]] = float(r[1])
            except (ValueError, IndexError):
                pass
        s = dict(M["spx"])
        ds = [dd for dd in sorted(s) if dd in sp]
        b_ = ds[-1]
        a_ = [dd for dd in ds if dd <= (date.fromisoformat(b_) - timedelta(days=365)).isoformat()][-1]
        site_ret = (s[b_] / usd_at(b_)) / (s[a_] / usd_at(a_)) - 1
        idx_ret = sp[b_] / sp[a_] - 1
        R["sp500_fred_1y"] = {"baslangic": a_, "bitis": b_, "site_SPY_temettu_dahil_usd": round(site_ret * 100, 2), "FRED_SP500_endeks_fiyat": round(idx_ret * 100, 2), "fark_puan": round((site_ret - idx_ret) * 100, 2), "not": "Fark ≈ temettü verimi (~%1-1,5) olmalı"}
    except Exception as ex:  # noqa: BLE001
        R["sp500_fred_1y"] = {"hata": str(ex)}
    with open(os.path.join(ROOT, "dogrulama.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, ensure_ascii=False, indent=1)
    for k, v in R.items():
        print("SONUC", k, json.dumps(v, ensure_ascii=False)[:1500])


if __name__ == "__main__":
    main()
