# BES Fon Karnesi

Tüm emeklilik fonlarını 1, 3 ve 5 yıllık **Sharpe, Sortino ve Calmar** oranlarıyla karşılaştıran sayfa.
Arama kutusuna "altın", "yabancı", "dolar", "euro" yazınca o varlığı portföyünde tutan
(ya da ağırlıklı tutan) fonlar listelenir. Her iş günü GitHub Actions ile kendiliğinden güncellenir.

- `update.py`: fiyatları ve portföy dağılımını çeker, metrikleri hesaplar, `data.json` yazar
- `index.html`: sayfa (GitHub Pages, kök klasör)
- `akis.py`: pytefas ile pay sayısı, yatırımcı sayısı ve fon büyüklüğünü çeker (`akis/*.csv`, ilk çalışmada 400 gün geriye), net para girişini hesaplar, `flows.json` yazar — "Para nereye gidiyor?" sekmesi
- `.github/workflows/akis.yml`: para akışı verisini hafta içi her gün günceller
- "Strateji testi" sekmesi tarayıcıda `hist/*.csv` fiyatlarıyla çalışır (yıllık dengeleme, kazananı takip, düşeni alma, al-tut)
- `.github/workflows/update.yml`: hafta içi her gün otomatik çalışma

Kaynak: TEFAS (fiyat: ofzorbaci.github.io/tefas-fon-api, dağılım: pytefas). Yatırım tavsiyesi değildir.
