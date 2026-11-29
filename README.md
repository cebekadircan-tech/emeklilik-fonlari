# BES Fon Karnesi

Tüm emeklilik fonlarını 1, 3 ve 5 yıllık **Sharpe, Sortino ve Calmar** oranlarıyla karşılaştıran sayfa.
Arama kutusuna "altın", "yabancı", "dolar", "euro" yazınca o varlığı portföyünde tutan
(ya da ağırlıklı tutan) fonlar listelenir. Her iş günü GitHub Actions ile kendiliğinden güncellenir.

- `update.py`: fiyatları ve portföy dağılımını çeker, metrikleri hesaplar, `data.json` yazar
- `index.html`: sayfa (GitHub Pages, kök klasör)
- `.github/workflows/update.yml`: hafta içi her gün otomatik çalışma

Kaynak: TEFAS (fiyat: ofzorbaci.github.io/tefas-fon-api, dağılım: pytefas). Yatırım tavsiyesi değildir.
