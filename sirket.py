"""Şirketler: emeklilik şirketlerinin fonlarının fon büyüklüğüyle ağırlıklı görünümü.

Girdi: akis/*.csv (günlük pay sayısı, yatırımcı, fon büyüklüğü, fiyat — TEFAS),
       flows.json (fon adı, şirket, kategori grubu, OKS), data.json (TEFAS portföy dağılımı),
       market.json (USD/TRY).
Çıktı: sirketler.json

- OKS fonları hariç. Devlet katkısı (Katkı) fonları ayrı tutulur, toplamlara girmez.
- Ağırlık: fon büyüklüğü (TL).
- Performans: her gün şirketin fonlarının getirileri, bir önceki günkü fon büyüklükleriyle
  ağırlıklandırılır (varlık ağırlıklı endeks). Oranlar Fonlar sekmesiyle aynı formüllerle.
"""
import bisect
import glob
import json
import os
from collections import defaultdict
from datetime import date, datetime, timezone

from update import metrics, WINDOWS, COVER

ROOT = os.path.dirname(os.path.abspath(__file__))
SPLIT = 0.25

NAMES = {
    "AGESA": "AgeSA", "ALLIANZ HAYAT": "Allianz Hayat", "ALLIANZ YAŞAM": "Allianz Yaşam", "ANADOLU": "Anadolu Hayat",
    "AXA": "AXA Hayat", "BEREKET": "Bereket", "BNP": "BNP Paribas Cardif", "GARANTİ": "Garanti Emeklilik",
    "HDI": "HDI Fiba", "KATILIM": "Katılım Emeklilik", "METLİFE": "MetLife", "QNB": "QNB Sağlık Hayat",
    "TÜRKİYE": "Türkiye Hayat", "VİENNALİFE": "Viennalife", "ZURICH": "Zurich Yaşam",
}

# TEFAS portföy kalemleri → okunur varlık grupları
ASSET = [
    ("Hisse senedi (yurt içi)", ["stock"]),
    ("Yabancı hisse / BYF", ["foreign_stock", "foreign_etf"]),
    ("Altın / kıymetli maden", ["precious_metals", "precious_metals_etf", "precious_metals_lease_certificate",
                                "precious_metals_government_debt", "participation_account_gold"]),
    ("Döviz borçlanma (eurobond)", ["fx_government_internal_debt", "government_lease_certificate_fx",
                                    "government_external_debt", "private_sector_external_debt", "foreign_government_debt",
                                    "private_sector_foreign_lease_certificate", "foreign_private_sector_debt"]),
    ("Devlet borçlanma (TL)", ["government_bond", "treasury_bill", "government_lease_certificate_tl"]),
    ("Özel sektör borçlanma", ["private_sector_bond", "private_sector_lease_certificate", "financing_bill",
                               "asset_backed_securities"]),
    ("Mevduat / repo / para piyasası", ["reverse_repo", "deposit_tl", "takasbank_money_market", "participation_account_tl",
                                        "bist_committed_sell", "futures_cash_collateral", "deposit_fx",
                                        "participation_account_fx"]),
    ("Diğer fonlar (yatırım fonu, BYF, GSYF, GYF)", ["investment_fund", "etf", "real_estate_fund", "venture_capital_fund"]),
]
ASSET_OF = {k: g for g, ks in ASSET for k in ks}


def co_key(co):
    w = co.upper().replace("  ", " ").split()
    return " ".join(w[:2]) if w[0] == "ALLIANZ" else w[0]


def load_akis():
    out = {}
    for p in glob.glob(os.path.join(ROOT, "akis", "*.csv")):
        rows = []
        with open(p, encoding="utf-8") as fh:
            for ln in fh:
                a = ln.strip().split(",")
                if len(a) == 5:
                    rows.append((a[0], float(a[3]), float(a[4]), int(float(a[2]))))  # tarih, büyüklük, fiyat, yatırımcı
        if rows:
            rows.sort()
            out[os.path.basename(p)[:-4]] = rows
    return out


def windows(dates, vals):
    """1/3/5 yıllık metrikler (Fonlar sekmesindeki pencere kuralıyla)."""
    end, res = dates[-1], {}
    for y in WINDOWS:
        try:
            start = end.replace(year=end.year - y)
        except ValueError:
            start = end.replace(year=end.year - y, day=28)
        i = bisect.bisect_right(dates, start) - 1
        if i < 0:
            if (end - dates[0]).days / (end - start).days < COVER:
                continue
            i = 0
        m = metrics(dates[i:], vals[i:])
        if m:
            res[str(y)] = m
    return res


def main():
    F = json.load(open(os.path.join(ROOT, "flows.json"), encoding="utf-8"))
    D = json.load(open(os.path.join(ROOT, "data.json"), encoding="utf-8"))
    M = json.load(open(os.path.join(ROOT, "market.json"), encoding="utf-8"))
    alloc = {f["code"]: f.get("alloc") or {} for f in D["funds"]}
    meta = {}
    for f in F["funds"]:
        if f["oks"]:
            continue
        k = co_key(f["co"])
        meta[f["c"]] = {"co": k, "grp": f["grp"], "dk": f["cat"] == "Katkı", "n": f["n"]}
    A = {c: r for c, r in load_akis().items() if c in meta}
    alld = sorted({d for r in A.values() for d, *_ in r})
    last = alld[-1]
    usd_d = [d for d, _ in M["usd"]]
    usd_v = [float(v) for _, v in M["usd"]]

    def usd(d):
        i = bisect.bisect_right(usd_d, d) - 1
        return usd_v[i] if i >= 0 else None

    # günlük: şirket → tarih → [Σ önceki büyüklük × getiri, Σ önceki büyüklük]
    acc = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    # aylık son değerler: şirket → ay → grup → büyüklük
    monthly = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for c, rows in A.items():
        m = meta[c]
        tags = ["DK:" + m["co"], "DK:Sektör"] if m["dk"] else [m["co"], "Sektör"]
        prev = None
        last_of_month = {}
        for d, aum, px, inv in rows:
            last_of_month[d[:7]] = (aum, d)
            if prev and prev[1] > 0 and prev[2] > 0:
                r = px / prev[2] - 1
                if abs(r) <= SPLIT:
                    for t in tags:
                        a = acc[t][d]
                        a[0] += prev[1] * r
                        a[1] += prev[1]
            prev = (d, aum, px)
        for mo, (aum, d) in last_of_month.items():
            # fon o ayın sonunda hâlâ yaşıyorsa say (kapanan fonların eski büyüklüğü sonraki aylara taşınmaz)
            for t in tags:
                monthly[t][mo]["Devlet katkısı" if m["dk"] else m["grp"]] += aum

    def index(t):
        ds = sorted(acc[t])
        v, out_d, out_v = 1.0, [], []
        for d in ds:
            s, w = acc[t][d]
            if w > 0:
                v *= 1 + s / w
            out_d.append(date.fromisoformat(d))
            out_v.append(v)
        # başlangıç noktası: ilk günden bir önceki gün = 1
        return out_d, out_v

    cur = {}  # şirket → grup → büyüklük (son gün)
    inv = defaultdict(int)
    nf = defaultdict(int)
    look = defaultdict(lambda: defaultdict(float))
    lookw = defaultdict(float)
    for c, rows in A.items():
        d, aum, px, iv = rows[-1]
        if d < alld[-1] and (date.fromisoformat(alld[-1]) - date.fromisoformat(d)).days > 7:
            continue  # kapanmış fon
        m = meta[c]
        ts = ["DK:" + m["co"], "DK:Sektör"] if m["dk"] else [m["co"], "Sektör"]
        for t in ts:
            cur.setdefault(t, defaultdict(float))[m["grp"] if not m["dk"] else "Devlet katkısı"] += aum
            inv[t] += iv
            nf[t] += 1
            al = alloc.get(c) or {}
            tot = sum(al.values())
            if tot > 0:
                lookw[t] += aum
                for k, pct in al.items():
                    look[t][ASSET_OF.get(k, "Diğer")] += aum * pct / tot

    months = sorted({mo for t in monthly for mo in monthly[t]})
    out_co = []
    keys = sorted({t for t in cur if not t.startswith("DK:")}, key=lambda t: (t == "Sektör", -sum(cur[t].values())))
    sector_total = sum(cur["Sektör"].values())
    for t in keys:
        ds, vs = index(t)
        dsu, vsu = [], []
        for d, v in zip(ds, vs):
            u = usd(d.isoformat())
            if u:
                dsu.append(d)
                vsu.append(v / u)
        dk = "DK:" + t
        dkd = {}
        if dk in acc:
            dd, dv = index(dk)
            dkd = {"aum": round(sum(cur.get(dk, {}).values())), "n": nf.get(dk, 0), "w": windows(dd, dv)}
        tot = sum(cur[t].values())
        # aylık seri: ay sonu toplam büyüklük ve gruplar; endeks ay sonu değeri
        mi = {}
        for d, v in zip(ds, vs):
            mi[d.isoformat()[:7]] = v
        out_co.append({
            "k": t, "ad": NAMES.get(t, t.title()) if t != "Sektör" else "Sektör toplamı",
            "aum": round(tot), "pay": round(tot / sector_total, 6), "n": nf[t], "inv": inv[t],
            "mix": {g: round(v) for g, v in sorted(cur[t].items(), key=lambda x: -x[1])},
            "look": {g: round(v / lookw[t], 5) for g, v in sorted(look[t].items(), key=lambda x: -x[1])} if lookw[t] else {},
            "lookCover": round(lookw[t] / tot, 4) if tot else 0,
            "w": windows(ds, vs), "wu": windows(dsu, vsu),
            "dk": dkd,
            "m": [[mo, round(sum(v for g, v in monthly[t][mo].items())), {g: round(v) for g, v in monthly[t][mo].items()},
                   round(mi.get(mo, 0), 6)] for mo in months if mo in monthly[t]],
        })
    out = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "dataDate": last, "from": alld[0],
        "allocDate": D.get("dataDate"),
        "groups": [g for g, _ in ASSET],
        "companies": out_co,
    }
    with open(os.path.join(ROOT, "sirketler.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    print(len(out_co) - 1, "şirket ->", "sirketler.json", "| veri", alld[0], "→", last)


if __name__ == "__main__":
    main()
