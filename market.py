"""'Ne kadar olurdu?' sekmesi için piyasa verisi: market.json

- Dolar/TL, gram altın, S&P 500 (SPY, temettü dahil), Nasdaq 100 (QQQ, temettü dahil): Yahoo Finance
- TÜFE ve TL mevduat faizi: TCMB EVDS (EVDS_KEY gizli anahtarı varsa)
- Mevduat yedeği (anahtar yoksa): TL para piyasası emeklilik fonlarının eşit ağırlıklı endeksi
- Devlet katkısı fonları: DK emeklilik fonlarının eşit ağırlıklı endeksi
Hata olursa eski market.json korunur (ilgili seri eski hâliyle kalır).
"""
import csv
import glob
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "market.json")
HIST = os.path.join(ROOT, "hist")
START = date.today().replace(year=date.today().year - 11)
UA = {"User-Agent": "Mozilla/5.0 (bes-fon-karnesi)"}
TR = str.maketrans("İIŞĞÜÖÇışğüöç", "IISGUOCisguoc")


def get(url, headers=None, tries=4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # noqa: BLE001
            if k == tries - 1:
                print("HATA", url.split("?")[0], e, file=sys.stderr)
                return None
            time.sleep(3 * (k + 1))


def yahoo(sym, adj=False):
    t1 = int(time.time())
    t0 = int(datetime(START.year, START.month, START.day, tzinfo=timezone.utc).timestamp())
    for host in ("query1", "query2"):
        txt = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?period1={t0}&period2={t1}"
                  f"&interval=1d&events=div%2Csplit&includeAdjustedClose=true")
        if not txt:
            continue
        try:
            r = json.loads(txt)["chart"]["result"][0]
            ts = r["timestamp"]
            vals = (r["indicators"]["adjclose"][0]["adjclose"] if adj else r["indicators"]["quote"][0]["close"])
            out = {}
            for t, v in zip(ts, vals):
                if v and v > 0:
                    out[datetime.fromtimestamp(t, timezone.utc).date().isoformat()] = float(v)
            if len(out) > 500:
                print(f"{sym}: {len(out)} gün, {min(out)} – {max(out)}")
                return clean(out)
        except Exception as e:  # noqa: BLE001
            print("Yahoo çözümlenemedi", sym, e)
    return None


def clean(s):
    """Tek günlük hatalı sıçramaları at (ör. kurda %20 zıplayıp ertesi gün geri dönen kayıtlar)."""
    ks = sorted(s)
    bad = set()
    for i in range(1, len(ks) - 1):
        a, b, c = s[ks[i - 1]], s[ks[i]], s[ks[i + 1]]
        if (b / a > 1.15 and c / b < 0.87) or (b / a < 0.87 and c / b > 1.15):
            bad.add(ks[i])
    if bad:
        print("  hatalı kayıt atıldı:", sorted(bad)[:10])
    return {k: v for k, v in s.items() if k not in bad}


def evds(codes, freq=None):
    key = os.environ.get("EVDS_KEY", "").strip()
    if not key:
        return None
    for code in codes:
        url = (f"https://evds2.tcmb.gov.tr/service/evds/series={code}&startDate={START:%d-%m-%Y}"
               f"&endDate={date.today():%d-%m-%Y}&type=json" + (f"&frequency={freq}" if freq else ""))
        txt = get(url, {"key": key})
        if not txt:
            continue
        try:
            items = json.loads(txt)["items"]
            col = code.replace(".", "_")
            out = []
            for it in items:
                v = it.get(col)
                if v not in (None, "", "ND"):
                    out.append((it["Tarih"], float(v)))
            if out:
                print(f"EVDS {code}: {len(out)} kayıt, {out[0][0]} – {out[-1][0]}")
                return code, out
        except Exception as e:  # noqa: BLE001
            print("EVDS çözümlenemedi", code, e, txt[:200])
    return None


def evds_date(s):
    s = s.strip()
    for fmt in ("%d-%m-%Y", "%Y-%m", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    if "-" in s and len(s.split("-")) == 2:  # "2024-1"
        y, m = s.split("-")
        return date(int(y), int(m), 1)
    raise ValueError(s)


def read_hist(code):
    p = os.path.join(HIST, f"{code}.csv")
    with open(p, encoding="utf-8") as fh:
        return {r[0]: float(r[1]) for r in csv.reader(fh) if len(r) == 2}


def eq_index(codes):
    """Eşit ağırlıklı günlük getiri endeksi (fon kurulunca endekse katılır)."""
    ser = {c: read_hist(c) for c in codes}
    days = sorted(set().union(*[set(s) for s in ser.values()])) if ser else []
    idx, v, last = [], 100.0, {}
    for d in days:
        rs = []
        for c, s in ser.items():
            if d in s:
                if c in last and last[c] > 0:
                    rs.append(s[d] / last[c] - 1)
                last[c] = s[d]
        if rs:
            v *= 1 + sum(rs) / len(rs)
        idx.append([d, round(v, 6)])
    return idx


def emk_names():
    try:
        with open(os.path.join(ROOT, "data.json"), encoding="utf-8") as fh:
            return {f["code"]: f["name"] for f in json.load(fh)["funds"]}
    except Exception:  # noqa: BLE001
        return {}


def main():
    try:
        with open(OUT, encoding="utf-8") as fh:
            old = json.load(fh)
    except Exception:  # noqa: BLE001
        old = {}
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "src": {}}

    usd = yahoo("TRY=X")
    gold = yahoo("GC=F")
    spy = yahoo("SPY", adj=True)
    qqq = yahoo("QQQ", adj=True)
    if usd:
        out["usd"] = [[d, round(v, 5)] for d, v in sorted(usd.items())]
        out["src"]["usd"] = "Yahoo Finance (USD/TRY)"
        # USD bazlı serileri TL'ye çevir (o günün ya da en son bilinen kurla)
        ks = sorted(usd)

        def to_tl(s, mult=1.0):
            res, j = [], 0
            for d in sorted(s):
                while j + 1 < len(ks) and ks[j + 1] <= d:
                    j += 1
                if ks[j] <= d:
                    res.append([d, round(s[d] * usd[ks[j]] * mult, 5)])
            return res
        if gold:
            out["gold"] = to_tl(gold, 1 / 31.1035)
            out["src"]["gold"] = "Yahoo Finance ons altın (GC=F) × USD/TRY ÷ 31,1035"
        if spy:
            out["spx"] = to_tl(spy)
            out["src"]["spx"] = "SPY ETF, temettü dahil (Yahoo) × USD/TRY"
        if qqq:
            out["ndx"] = to_tl(qqq)
            out["src"]["ndx"] = "QQQ ETF, temettü dahil (Yahoo) × USD/TRY"

    # TÜFE (2003=100)
    cpi = evds(["TP.FG.J0"])
    if cpi:
        out["cpi"] = [[evds_date(d).strftime("%Y-%m"), v] for d, v in cpi[1]]
        out["src"]["cpi"] = f"TCMB EVDS {cpi[0]} (TÜFE)"

    # Mevduat: EVDS TL mevduat faizi (ağırlıklı ortalama, yıllık %) → günlük faiz endeksi
    dep = evds(["TP.TRY.MT02", "TP.TRY.MT03", "TP.TRY.MT06"])
    if dep:
        rates = sorted((evds_date(d), v) for d, v in dep[1])
        d, end, v, j, idx = rates[0][0], date.today(), 100.0, 0, []
        while d <= end:
            while j + 1 < len(rates) and rates[j + 1][0] <= d:
                j += 1
            v *= 1 + rates[j][1] / 100 / 365
            if d.weekday() < 5:
                idx.append([d.isoformat(), round(v, 6)])
            d += timedelta(days=1)
        out["dep"] = idx
        out["src"]["dep"] = f"TCMB EVDS {dep[0]} TL mevduat faizi (brüt, vade sonunda yenilenmiş)"
    else:
        names = emk_names()
        pp = [c for c, n in names.items() if "PARA PIYASASI" in n.translate(TR).upper()
              and os.path.exists(os.path.join(HIST, f"{c}.csv"))]
        if pp:
            out["dep"] = eq_index(pp)
            out["src"]["dep"] = f"Yaklaşık: {len(pp)} TL para piyasası emeklilik fonunun ortalaması (EVDS anahtarı yok)"
            out["depProxy"] = True

    # Devlet katkısı fonları endeksi
    names = emk_names()
    dk = [c for c, n in names.items() if "KATKI" in n.translate(TR).upper()
          and os.path.exists(os.path.join(HIST, f"{c}.csv"))]
    if dk:
        out["dk"] = eq_index(dk)
        out["src"]["dk"] = f"{len(dk)} devlet katkısı fonunun eşit ağırlıklı ortalaması"

    for k in ("usd", "gold", "spx", "ndx", "cpi", "dep", "dk"):
        if k not in out and k in old:
            out[k] = old[k]
            out["src"][k] = old.get("src", {}).get(k, "") + " (eski veri)"
            print("Uyarı:", k, "alınamadı, eski veri kullanıldı")
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    print("market.json:", {k: len(v) for k, v in out.items() if isinstance(v, list)})


if __name__ == "__main__":
    main()
