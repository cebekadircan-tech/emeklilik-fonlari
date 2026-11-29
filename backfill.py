"""Bir kerelik: emeklilik fonlarının fiyat geçmişini TEFAS'tan (pytefas) 10 yıla tamamlar.
hist/*.csv dosyalarının başına eski satırları ekler. Zaten 10 yıla yakınsa hiçbir şey yapmaz."""
import csv
import glob
import os
import subprocess
import time
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(ROOT, "hist")
TARGET = date.today() - timedelta(days=int(365.25 * 10) + 45)


def earliest():
    p = os.path.join(HIST, "AMZ.csv")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return date.fromisoformat(fh.readline()[:10])


def main():
    e = earliest()
    if e is None or e <= TARGET + timedelta(days=60):
        print("Geriye doldurma gerekmiyor:", e)
        return
    from pytefas import Crawler
    cr = Crawler(timeout=120, max_retry=5)
    data = {}
    windows = []
    b = e - timedelta(days=1)
    while b > TARGET:
        windows.append((max(b - timedelta(days=89), TARGET), b))
        b -= timedelta(days=90)
    print(len(windows), "parça çekilecek:", TARGET, "→", e, flush=True)
    done = 0
    while windows:
        a, b = windows.pop(0)
        try:
            df = cr.fetch(a.isoformat(), b.isoformat(), kind="EMK", columns="info")
            n = 0
            for _, r in df.iterrows():
                p = float(r["price"])
                if p > 0:
                    data.setdefault(str(r["fund_code"]), {})[str(r["date"])[:10]] = p
                    n += 1
            print(f"{a} – {b}: {n} fiyat ({time.strftime('%H:%M:%S')})", flush=True)
            done += 1
            if done % 4 == 0:
                save(data)
                data = {}
        except Exception as ex:  # noqa: BLE001
            print(f"{a} – {b}: hata {ex}", flush=True)
            if (b - a).days > 14:  # pencereyi ikiye böl, tekrar dene
                m = a + (b - a) / 2
                windows[:0] = [(a, m), (m + timedelta(days=1), b)]
        time.sleep(11)  # TEFAS: dakikada ~6 istek
    save(data)


def save(data):
    added = 0
    for path in glob.glob(os.path.join(HIST, "*.csv")):
        code = os.path.basename(path)[:-4]
        if code not in data:
            continue
        with open(path, encoding="utf-8") as fh:
            rows = fh.read()
        first = rows[:10] if rows else "9999"
        older = sorted((d, p) for d, p in data[code].items() if d < first)
        if older:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("".join(f"{d},{p:g}\n" for d, p in older) + rows)
            added += len(older)
    print("Eklenen eski fiyat:", added, flush=True)
    if added:
        for cmd in (["git", "config", "user.name", "github-actions[bot]"],
                    ["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"],
                    ["git", "add", "hist"], ["git", "commit", "-qm", "Eski fiyatlar eklendi"],
                    ["git", "pull", "-q", "--rebase", "origin", "main"], ["git", "push", "-q"]):
            subprocess.run(cmd, cwd=ROOT, check=False)

if __name__ == "__main__":
    main()
