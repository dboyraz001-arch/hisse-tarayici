"""
HİSSE TARAYICI (bağımsız)

GitHub Actions bu dosyayı her gece çalıştırır ve docs/index.html sayfasını üretir.
Sayfa telefonda uygulama gibi açılır.

Kural: net kâr 3 çeyrek üst üste artmış, toplam borç 3 çeyrek üst üste azalmış.
Not: Yatırım tavsiyesi değildir, sadece aday listesidir.
"""
import html
import io
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import pandas as pd
import requests
import yfinance as yf

# ----------------------------- AYARLAR -----------------------------
BORSA = os.environ.get("BORSA", "abd")    # "abd" veya "avrupa"
KAPSAM = os.environ.get("KAPSAM", "ana")  # sadece ABD için: "ana" = S&P 500 + Nasdaq-100 | "hepsi" = tüm ABD hisseleri
LISTE_BOYU = 5      # sabah listesinde kaç hisse
MAX_ADAY = 30       # sayfada en fazla kaç aday gösterilsin
ISCI_SAYISI = 6     # aynı anda kaç şirket sorgulansın
DESTEK_GUN = 126    # destek için bakılan süre (yaklaşık 6 ay)
CIKTI_KLASORU = "docs/avrupa" if BORSA == "avrupa" else "docs"
# --------------------------------------------------------------------

BASLIK = {"User-Agent": "Mozilla/5.0"}


def _metin_indir(url):
    r = requests.get(url, headers=BASLIK, timeout=30)
    r.raise_for_status()
    return r.text


def _duzelt(liste):
    # BRK.B -> BRK-B (Yahoo böyle yazıyor)
    return sorted({str(s).strip().replace(".", "-") for s in liste if isinstance(s, str)})


def sp500():
    t = pd.read_html(io.StringIO(_metin_indir("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")))[0]
    return _duzelt(t["Symbol"])


def nasdaq100():
    for t in pd.read_html(io.StringIO(_metin_indir("https://en.wikipedia.org/wiki/Nasdaq-100"))):
        for kolon in ("Ticker", "Symbol"):
            if kolon in t.columns and len(t) > 80:
                return _duzelt(t[kolon])
    return []


def tum_semboller():
    def oku(url):
        return pd.read_csv(io.StringIO(_metin_indir(url)), sep="|")
    n = oku("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt")
    o = oku("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt")
    n = n[(n["ETF"] == "N") & (n["Test Issue"] == "N")]
    o = o[(o["ETF"] == "N") & (o["Test Issue"] == "N")]
    s = list(n["Symbol"]) + list(o["ACT Symbol"])
    return [x for x in s if isinstance(x, str) and re.fullmatch(r"[A-Z]{1,5}", x)]


AVRUPA_ENDEKSLERI = [   # (ad, Vikipedi sayfası, Yahoo borsa eki, şirket sayısı)
    ("DAX", "https://en.wikipedia.org/wiki/DAX", ".DE", 40),
    ("CAC 40", "https://en.wikipedia.org/wiki/CAC_40", ".PA", 40),
    ("AEX", "https://en.wikipedia.org/wiki/AEX_index", ".AS", 25),
    ("IBEX 35", "https://en.wikipedia.org/wiki/IBEX_35", ".MC", 35),
    ("FTSE 100", "https://en.wikipedia.org/wiki/FTSE_100_Index", ".L", 100),
]
BILINEN_EKLER = {"DE", "PA", "AS", "MC", "L", "MI", "BR", "LS", "HE", "SW", "F", "VI", "CO", "ST", "OL", "IR"}


def yahoo_kod(ham, ek):
    """Vikipedi'deki kodu Yahoo biçimine çevirir: ADS.DE aynen kalır, BT.A -> BT-A.L, BA. -> BA.L"""
    v = re.sub(r"\[.*?\]", "", str(ham)).strip().upper()
    if ":" in v:
        v = v.split(":")[-1].strip()
    if v in ("NAN", "NONE", "-") or not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,11}", v):
        return None
    if "." in v and v.rsplit(".", 1)[1] in BILINEN_EKLER:
        return v
    return v.rstrip(".").replace(".", "-") + ek


def avrupa_semboller():
    """Endeks bileşenleri her çeyrek değişir; bu yüzden listeler her çalışmada Vikipedi'den okunur.
    Dönüş: (kod listesi, kod -> endeks adı, okunabilen endeksler)"""
    harita, kapsanan = {}, []
    for ad, url, ek, n in AVRUPA_ENDEKSLERI:
        alt, ust = round(0.7 * n), round(1.5 * n) + 5
        kodlar = []
        try:
            tablolar = pd.read_html(io.StringIO(_metin_indir(url)))
        except Exception as e:
            print(f"UYARI: {ad} listesi okunamadı ({e})", flush=True)
            continue
        for tablo in tablolar:
            kolonlar = [k for k in tablo.columns if any(a in str(k).lower() for a in ("ticker", "symbol"))]
            if not kolonlar or not (alt <= len(tablo) <= ust):
                continue
            seri = tablo[kolonlar[0]]
            if isinstance(seri, pd.DataFrame):
                seri = seri.iloc[:, 0]
            adaylar = [c for c in (yahoo_kod(v, ek) for v in seri.dropna()) if c]
            if len(adaylar) >= alt:
                kodlar = adaylar
                break
        if not kodlar:
            print(f"UYARI: {ad} şirket listesi bulunamadı, bu endeks atlandı.", flush=True)
            continue
        kapsanan.append(ad)
        for k in kodlar:
            harita.setdefault(k, ad)
    return sorted(harita), harita, kapsanan


def kontrol(kar, borc):
    """Dönüş: ('gecti', metrikler) / ('elendi', None) / ('veri_yok', None)"""
    kar = kar.dropna().sort_index().tail(4).tolist()      # eski -> yeni
    borc = borc.dropna().sort_index().tail(4).tolist()
    if len(kar) < 4 or len(borc) < 4:
        return "veri_yok", None
    kar_artiyor = kar[0] > 0 and all(kar[i] < kar[i + 1] for i in range(3))
    borc_azaliyor = all(borc[i] > borc[i + 1] for i in range(3))
    if not (kar_artiyor and borc_azaliyor):
        return "elendi", None
    return "gecti", {
        "kar_artis_pct": round((kar[3] / kar[0] - 1) * 100, 1),
        "borc_azalma_pct": round((1 - borc[3] / borc[0]) * 100, 1),
    }


def destek_bul(gecmis, pencere=5, tolerans=0.02):
    """Dip noktalarını bulur, yakın olanları birleştirir, fiyatın hemen altındaki
    (tercihen en az 2 kez test edilmiş) seviyeyi seçer."""
    dusuk = gecmis["Low"].values
    fiyat = float(gecmis["Close"].iloc[-1])
    dipler = [float(dusuk[i]) for i in range(pencere, len(dusuk) - pencere)
              if dusuk[i] == dusuk[i - pencere:i + pencere + 1].min()]
    kumeler = []
    for d in sorted(x for x in dipler if x < fiyat):
        if kumeler and d <= kumeler[-1][-1] * (1 + tolerans):
            kumeler[-1].append(d)
        else:
            kumeler.append([d])
    adaylar = [(sum(k) / len(k), len(k)) for k in kumeler]
    if not adaylar:
        return float(dusuk.min())
    guclu = [a for a in adaylar if a[1] >= 2]
    return (guclu or adaylar)[-1][0]


def para_bilgisi(t, sembol):
    """(para simgesi, bölen). Londra fiyatları Yahoo'da peni (GBp) olduğu için 100'e bölünüp sterline çevrilir."""
    try:
        kod = t.fast_info["currency"]
    except Exception:
        kod = "GBp" if sembol.endswith(".L") else ("EUR" if "." in sembol else "USD")
    if kod in ("GBp", "GBX"):
        return "£", 100.0
    return {"EUR": "€", "GBP": "£", "USD": "$", "CHF": "CHF "}.get(kod, f"{kod} "), 1.0


def sirketi_incele(sembol):
    for deneme in range(3):
        try:
            t = yf.Ticker(sembol)
            kar = t.quarterly_income_stmt.loc["Net Income"]
            borc = t.quarterly_balance_sheet.loc["Total Debt"]
            durum, m = kontrol(kar, borc)
            if durum != "gecti":
                return durum, sembol, None
            gecmis = t.history(period="1y", auto_adjust=True).tail(DESTEK_GUN)
            if len(gecmis) < 30:
                return "veri_yok", sembol, None
            fiyat = float(gecmis["Close"].iloc[-1])
            destek = destek_bul(gecmis)
            para, bol = para_bilgisi(t, sembol)
            m.update({"sembol": sembol, "para": para, "fiyat": round(fiyat / bol, 2),
                      "destek": round(destek / bol, 2),
                      "destek_uzaklik_pct": round((fiyat / destek - 1) * 100, 1),
                      "hacim": round(float((gecmis["Close"] * gecmis["Volume"]).mean()) / bol),
                      "seri": [round(float(c) / bol, 2) for c in gecmis["Close"]]})
            return "gecti", sembol, m
        except KeyError:
            return "veri_yok", sembol, None
        except Exception:
            time.sleep(2 * (deneme + 1))
    return "hata", sembol, None


def puanla(adaylar):
    df = pd.DataFrame(adaylar)
    df["puan"] = (df["kar_artis_pct"].rank(ascending=False)
                  + df["borc_azalma_pct"].rank(ascending=False)
                  + df["destek_uzaklik_pct"].rank(ascending=True)) / 3
    return df.sort_values("puan").reset_index(drop=True)


# ----------------------------- SAYFA -----------------------------
CSS = """
:root{--bg:#f4f6fa;--kart:#fff;--yazi:#0f172a;--soluk:#64748b;--cizgi:#2563eb;--destek:#16a34a;--sinir:#e2e8f0}
@media (prefers-color-scheme:dark){:root{--bg:#0b1220;--kart:#141c2e;--yazi:#e8edf7;--soluk:#94a3b8;--cizgi:#60a5fa;--destek:#4ade80;--sinir:#243049}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--yazi);font:16px/1.4 system-ui,sans-serif;
padding:max(14px,env(safe-area-inset-top)) 14px 40px}
main{max-width:520px;margin:0 auto}
h1{font-size:22px;margin:8px 0 2px} h2{font-size:17px;margin:26px 0 10px}
.alt{color:var(--soluk);font-size:13px;margin:0}
.kart{background:var(--kart);border:1px solid var(--sinir);border-radius:14px;padding:12px;margin:10px 0}
.ust{display:flex;align-items:center;gap:10px}
.sira{background:var(--cizgi);color:#fff;border-radius:50%;width:26px;height:26px;display:grid;place-items:center;font-size:13px;font-weight:700}
.sembol{font-size:18px}.fiyat-yazi{margin-left:auto;font-weight:600}
svg{width:100%;height:auto;display:block;margin:8px 0}
.fiyat{fill:none;stroke:var(--cizgi);stroke-width:1.8}
.destek{stroke:var(--destek);stroke-width:1.5;stroke-dasharray:5 4}
.etiket{fill:var(--destek);font-size:11px}
.metrikler{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.metrikler small{display:block;color:var(--soluk);font-size:12px}
details summary{cursor:pointer;padding:10px 0;font-weight:600}
.uyari{color:var(--soluk);font-size:12px;margin-top:28px}
nav{display:flex;gap:8px;margin:6px 0 0}
nav a,nav b{padding:6px 16px;border-radius:999px;border:1px solid var(--sinir);font-size:14px;text-decoration:none;color:var(--yazi)}
nav b{background:var(--cizgi);color:#fff;border-color:var(--cizgi)}
.endeks{color:var(--soluk);font-size:12px;border:1px solid var(--sinir);border-radius:6px;padding:1px 6px}
"""


def svg_grafik(seri, destek, w=340, h=150):
    alt, ust = min(min(seri), destek), max(seri)
    pay = (ust - alt) * 0.08 or 1.0
    alt, ust = alt - pay, ust + pay
    x = lambda i: 6 + i * (w - 12) / max(len(seri) - 1, 1)
    y = lambda v: h - 6 - (v - alt) / (ust - alt) * (h - 12)
    noktalar = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(seri))
    yd = y(destek)
    ty = yd + 13 if yd < 16 else yd - 5
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="6 aylık fiyat grafiği">'
            f'<line class="destek" x1="0" x2="{w}" y1="{yd:.1f}" y2="{yd:.1f}"/>'
            f'<polyline class="fiyat" points="{noktalar}"/>'
            f'<text class="etiket" x="{w - 4}" y="{ty:.1f}" text-anchor="end">Destek {destek:.2f}</text></svg>')


def hacim_yazi(v, para="$"):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "-"
    if v != v:
        return "-"
    if v >= 1e9:
        return f"{para}{v / 1e9:.1f} mlr"
    if v >= 1e6:
        return f"{para}{v / 1e6:.0f} mn"
    return f"{para}{v / 1e3:.0f} bin"


def kart(sira, r):
    p = r.get("para") or "$"
    endeks = r.get("endeks") or ""
    etiket = f'<span class="endeks">{html.escape(str(endeks))}</span>' if endeks else ""
    return (f'<section class="kart"><div class="ust"><span class="sira">{sira}</span>'
            f'<b class="sembol">{html.escape(str(r["sembol"]))}</b>{etiket}'
            f'<span class="fiyat-yazi">{p}{r["fiyat"]:.2f}</span></div>'
            f'{svg_grafik(r["seri"], r["destek"])}'
            f'<div class="metrikler">'
            f'<div><small>Kâr artışı (3 çeyrek)</small><b>%{r["kar_artis_pct"]:.0f}</b></div>'
            f'<div><small>Borç azalışı (3 çeyrek)</small><b>%{r["borc_azalma_pct"]:.0f}</b></div>'
            f'<div><small>Destek seviyesi</small><b>{p}{r["destek"]:.2f}</b></div>'
            f'<div><small>Destekten uzaklık</small><b>%{r["destek_uzaklik_pct"]:.1f}</b></div>'
            f'<div style="grid-column:1/-1"><small>Ortalama günlük işlem hacmi</small>'
            f'<b>{hacim_yazi(r.get("hacim"), p)}</b></div>'
            f'</div></section>')


def sayfa_yaz(df, toplam, veri_yok, kapsam_metni=""):
    zaman = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    gosterilen = df.head(MAX_ADAY).to_dict("records")
    ilk = gosterilen[:LISTE_BOYU]
    gerisi = gosterilen[LISTE_BOYU:]
    baslik = "Avrupa Tarayıcı" if BORSA == "avrupa" else "Hisse Tarayıcı"
    if BORSA == "avrupa":
        nav = '<nav><a href="../">ABD</a><b>Avrupa</b></nav>'
    else:
        nav = '<nav><b>ABD</b><a href="avrupa/">Avrupa</a></nav>'
    parcalar = [f'{nav}<h1>{baslik}</h1><p class="alt">Güncelleme: {zaman}<br>'
                f'{toplam} şirket tarandı, {len(df)} şirket kurala uydu'
                f'{f", {veri_yok} şirkette veri yoktu" if veri_yok else ""}.</p>']
    if not ilk:
        parcalar.append('<h2>Bugün kurala uyan şirket yok</h2>')
    else:
        parcalar.append(f'<h2>Sabah listesi (ilk {len(ilk)})</h2>')
        parcalar += [kart(i, r) for i, r in enumerate(ilk, 1)]
    if gerisi:
        parcalar.append(f'<details><summary>Diğer adaylar ({len(gerisi)})</summary>')
        parcalar += [kart(i, r) for i, r in enumerate(gerisi, LISTE_BOYU + 1)]
        parcalar.append('</details>')
    notu = ('Kural: net kâr 3 çeyrek üst üste artmış, toplam borç 3 çeyrek üst üste azalmış. '
            'Destek: son ~6 ayın dip noktalarından hesaplanır. Veri ücretsiz kaynaktan gelir, '
            'hatalı veya eksik olabilir. Yatırım tavsiyesi değildir, sadece aday listesidir.')
    if BORSA == "avrupa":
        notu += (f' Kapsam: {kapsam_metni}. Fiyatlar her hissenin kendi para birimindedir. '
                 'Avrupa\'daki birçok şirket bilançosunu 6 ayda bir açıklar; çeyreklik verisi eksik olanlar '
                 '"veri yok" sayılır, bu yüzden ABD\'ye göre daha az şirket değerlendirilebilir.')
    parcalar.append(f'<p class="uyari">{notu}</p>')
    sayfa = ('<!doctype html><html lang="tr"><head><meta charset="utf-8">'
             '<meta name="viewport" content="width=device-width,initial-scale=1">'
             f'<meta name="color-scheme" content="light dark"><title>{baslik}</title>'
             f'<style>{CSS}</style></head><body><main>{"".join(parcalar)}</main></body></html>')
    os.makedirs(CIKTI_KLASORU, exist_ok=True)
    with open(os.path.join(CIKTI_KLASORU, "index.html"), "w", encoding="utf-8") as f:
        f.write(sayfa)


def main():
    harita, kapsanan = {}, []
    if BORSA == "avrupa":
        semboller, harita, kapsanan = avrupa_semboller()
        if len(kapsanan) < 3:
            print("HATA: en az 3 endeksin şirket listesi okunamadı.")
            sys.exit(1)
    else:
        semboller = sorted(set(sp500()) | set(nasdaq100()))
        if KAPSAM == "hepsi":
            semboller = sorted(set(semboller) | set(tum_semboller()))
    toplam = len(semboller)
    if toplam == 0:
        print("HATA: şirket listesi alınamadı.")
        sys.exit(1)
    print(f"{toplam} şirket taranacak (borsa: {BORSA}, kapsam: {KAPSAM}).", flush=True)

    sayac = {"gecti": 0, "elendi": 0, "veri_yok": 0, "hata": 0}
    adaylar = []
    with ThreadPoolExecutor(max_workers=ISCI_SAYISI) as havuz:
        isler = [havuz.submit(sirketi_incele, s) for s in semboller]
        for i, is_ in enumerate(as_completed(isler), 1):
            durum, _, sonuc = is_.result()
            sayac[durum] += 1
            if durum == "gecti":
                sonuc["endeks"] = harita.get(sonuc["sembol"], "")
                adaylar.append(sonuc)
            if i % 50 == 0:
                print(f"{i}/{toplam} tarandı...", flush=True)
    print(sayac, flush=True)

    # Yahoo veri vermediyse boş sayfa yayınlama: işlem hata verir, eski sayfa yerinde kalır.
    veri_alinan = sayac["gecti"] + sayac["elendi"]
    hata_esigi, veri_esigi = (0.3, 0.25) if BORSA == "avrupa" else (0.2, 0.5)
    kontrol_gerekli = BORSA == "avrupa" or KAPSAM == "ana"
    if sayac["hata"] > hata_esigi * toplam or (kontrol_gerekli and veri_alinan < veri_esigi * toplam):
        print("HATA: Yahoo yeterli veri vermedi, sayfa güncellenmedi.")
        sys.exit(1)

    df = puanla(adaylar) if adaylar else pd.DataFrame(columns=["sembol"])
    sayfa_yaz(df, toplam, sayac["veri_yok"], ", ".join(kapsanan))
    print("docs/index.html hazır.")


if __name__ == "__main__":
    main()
