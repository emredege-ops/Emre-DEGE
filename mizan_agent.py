"""
Mizan Kontrol Agenti

Muhasebe programlarının (Logo, Mikro, Netsis, Luca vb.) Excel mizan
çıktılarını okur, kontrolleri Python'da KESİN olarak yapar, ardından
(API anahtarı varsa) Claude'dan kısa bir yorum ister.

Okuyabildiği formatlar:
  - Üstte firma/dönem başlık satırları, araya boş satırlar
  - Tek veya iki satırlı başlık (TUTAR / BAKİYE altında BORÇ / ALACAK)
  - Kapak sayfası olan çok sayfalı dosyalar (mizan sayfasını kendisi bulur)
  - Sayılar metin olarak ("1.234.567,89", "(1.250,00)") veya sayı olarak
  - Hiyerarşik hesap kodları (100, 100.01, 100.01.001 / 100-01 / 100 01)
  - Dosyanın içindeki TOPLAM / GENEL TOPLAM satırları

Kontroller:
  - Borç toplamı = Alacak toplamı (ana hesaplar üzerinden, çift sayım yok)
  - Dosyadaki GENEL TOPLAM satırı hesaplanan toplamla tutuyor mu
  - Ana hesap = alt hesapların toplamı mı
  - Ters bakiye (ör. kasa alacak bakiyesi veriyor)

Komut satırından test:
    python mizan_agent.py <klasör veya .xlsx dosyası> [--yerel]
    (--yerel: Claude'a gönderme, sadece Python kontrol raporu)
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

from config import ANTHROPIC_API_KEY, MIZAN_KLASOR

TOLERANS = 0.05  # kuruş yuvarlama farkları

SISTEM_PROMPT = """\
Sen deneyimli bir muhasebe uzmanısın. Sana bir mizanın Python ile
yapılmış KESİN kontrol sonuçları ve hesap özetleri verilecek.
Sayıları yeniden hesaplama; verilen sonuçlara güven.

Görevin: bulguları yorumlamak ve önemine göre sıralamak.
- Kritik hataları (dengesizlik, ters bakiye, ana/alt hesap tutarsızlığı) önce yaz.
- Olası nedenleri ve yapılması gerekeni kısaca öner.
- Dikkat çeken bakiyeleri (olağandışı büyük, olmaması gereken) belirt.
- Her şey yolundaysa bunu açıkça söyle.

TÜRKÇE yaz, kısa ve maddeler halinde. WhatsApp'tan okunacak: en fazla ~15 satır.
"""

# --------------------------------------------------------------------------- #
# Sayı okuma                                                                  #
# --------------------------------------------------------------------------- #

def sayi(deger) -> Optional[float]:
    """Excel hücresini sayıya çevirir. Türkçe ve İngilizce formatları tanır."""
    if deger is None:
        return None
    if isinstance(deger, bool):
        return None
    if isinstance(deger, (int, float)):
        return None if pd.isna(deger) else float(deger)
    s = str(deger).strip().replace("\u00a0", "").replace(" ", "")
    s = s.replace("TL", "").replace("₺", "")
    if not s or s in ("-", "--"):
        return None
    negatif = False
    if s.startswith("(") and s.endswith(")"):
        negatif, s = True, s[1:-1]
    if s.endswith("-"):  # bazı programlar "1.250,00-" yazar
        negatif, s = True, s[:-1]
    if s.startswith("-"):
        negatif, s = not negatif, s[1:]
    if not re.fullmatch(r"[\d.,]+", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):      # 1.234.567,89
            s = s.replace(".", "").replace(",", ".")
        else:                                 # 1,234,567.89
            s = s.replace(",", "")
    elif "," in s:
        if re.fullmatch(r"\d{1,3}(,\d{3}){2,}", s):  # 1,234,567
            s = s.replace(",", "")
        else:                                 # 1234,56
            s = s.replace(",", ".")
    elif s.count(".") > 1 or re.fullmatch(r"\d{1,3}\.\d{3}", s):
        s = s.replace(".", "")                # 1.234.567 / 1.234
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if negatif else v


def _metin(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return str(v).strip()


def _kucuk(s: str) -> str:
    return (s.replace("İ", "i").replace("I", "ı").lower()
             .replace("ç", "c").replace("ı", "i").replace("ş", "s")
             .replace("ğ", "g").replace("ü", "u").replace("ö", "o"))


KOD_RE = re.compile(r"^\d{3}(?:[.\-\s]\d+)*$")


def _kod(v) -> Optional[str]:
    if isinstance(v, float) and not pd.isna(v) and v.is_integer():
        v = int(v)
    s = _metin(v)
    if not KOD_RE.match(s):
        return None
    return re.sub(r"[\-\s]", ".", s)

# --------------------------------------------------------------------------- #
# Tablo yapısını bulma                                                        #
# --------------------------------------------------------------------------- #

@dataclass
class Hesap:
    kod: str
    ad: str
    borc: float = 0.0
    alacak: float = 0.0
    borc_bakiye: Optional[float] = None
    alacak_bakiye: Optional[float] = None

    @property
    def seviye(self) -> int:
        return self.kod.count(".") + 1

    @property
    def bakiye(self) -> float:
        """+ borç bakiye, - alacak bakiye."""
        if self.borc_bakiye is not None or self.alacak_bakiye is not None:
            return (self.borc_bakiye or 0.0) - (self.alacak_bakiye or 0.0)
        return self.borc - self.alacak


@dataclass
class MizanVeri:
    dosya: str
    sayfa: str
    hesaplar: list[Hesap] = field(default_factory=list)
    dosya_toplamlari: list[tuple[str, Optional[float], Optional[float]]] = field(default_factory=list)
    sutunlar: dict = field(default_factory=dict)
    uyarilar: list[str] = field(default_factory=list)


def _baslik_bul(ham: pd.DataFrame) -> Optional[tuple[int, list[str]]]:
    """Başlık satırını (pozisyon) ve birleşik sütun adlarını döner."""
    for i in range(min(40, len(ham))):
        satir = [_kucuk(_metin(v)) for v in ham.iloc[i].tolist()]
        if not any(("borc" in h or "debit" in h) for h in satir):
            continue
        if not any(("alacak" in h or "credit" in h) for h in satir):
            # "BORÇ" var ama "ALACAK" yoksa: belki bir alt satırdadır
            pass
        adlar = list(satir)
        # İki satırlı başlık: alt satırda da borç/alacak varsa birleştir
        if i + 1 < len(ham):
            alt = [_kucuk(_metin(v)) for v in ham.iloc[i + 1].tolist()]
            if sum(("borc" in h or "alacak" in h) for h in alt) >= 2:
                ust, onceki = [], ""
                for h in satir:
                    onceki = h or onceki
                    ust.append(onceki)
                adlar = [f"{u} {a}".strip() for u, a in zip(ust, alt)]
                return i + 1, adlar
        # Üst satırda grup adı (TUTAR/BAKİYE) varsa ileri doldur
        if i > 0:
            ust_satir = [_kucuk(_metin(v)) for v in ham.iloc[i - 1].tolist()]
            if any(("bakiye" in h or "tutar" in h) for h in ust_satir):
                ust, onceki = [], ""
                for h in ust_satir:
                    onceki = h or onceki
                    ust.append(onceki)
                adlar = [f"{u} {a}".strip() if a else u for u, a in zip(ust, satir)]
        return i, adlar
    return None


def _sutun_esle(adlar: list[str]) -> dict:
    es: dict = {}
    for j, h in enumerate(adlar):
        borc = "borc" in h or "debit" in h
        alacak = "alacak" in h or "credit" in h
        bakiye = "bakiye" in h or "balance" in h
        if "kod" in h or h in ("hesap no", "hesap", "account"):
            es.setdefault("kod", j)
        elif any(k in h for k in ("ad", "isim", "ismi", "aciklama", "unvan", "name")) and not (borc or alacak):
            es.setdefault("ad", j)
        elif borc and bakiye:
            es.setdefault("borc_bakiye", j)
        elif alacak and bakiye:
            es.setdefault("alacak_bakiye", j)
        elif borc and not alacak:
            es.setdefault("borc", j)
        elif alacak and not borc:
            es.setdefault("alacak", j)
    return es


def _sayfa_oku(ham: pd.DataFrame, dosya: str, sayfa: str) -> Optional[MizanVeri]:
    bulunan = _baslik_bul(ham)
    if bulunan is None:
        return None
    bas, adlar = bulunan
    es = _sutun_esle(adlar)
    if "borc" not in es or "alacak" not in es:
        # Sadece bakiye sütunları varsa onları hareket gibi kullan
        if "borc_bakiye" in es and "alacak_bakiye" in es:
            es["borc"], es["alacak"] = es.pop("borc_bakiye"), es.pop("alacak_bakiye")
        else:
            return None
    veri = MizanVeri(dosya=dosya, sayfa=sayfa,
                     sutunlar={k: adlar[v] for k, v in es.items()})

    kod_j = es.get("kod")
    for i in range(bas + 1, len(ham)):
        r = ham.iloc[i].tolist()
        kod = None
        if kod_j is not None:
            kod = _kod(r[kod_j])
        else:  # kod sütunu adı yoksa satırdaki ilk kod biçimli hücreyi kullan
            for v in r[:3]:
                kod = _kod(v)
                if kod:
                    break
        b = sayi(r[es["borc"]]) if es["borc"] < len(r) else None
        a = sayi(r[es["alacak"]]) if es["alacak"] < len(r) else None
        satir_metni = _kucuk(" ".join(_metin(v) for v in r))
        if kod is None:
            if "toplam" in satir_metni and (b is not None or a is not None):
                ad = next((_metin(v) for v in r if "toplam" in _kucuk(_metin(v))), "TOPLAM")
                veri.dosya_toplamlari.append((ad, b, a))
            continue
        ad = _metin(r[es["ad"]]) if "ad" in es else ""
        h = Hesap(kod=kod, ad=ad, borc=b or 0.0, alacak=a or 0.0)
        if "borc_bakiye" in es:
            h.borc_bakiye = sayi(r[es["borc_bakiye"]])
        if "alacak_bakiye" in es:
            h.alacak_bakiye = sayi(r[es["alacak_bakiye"]])
        veri.hesaplar.append(h)
    return veri if veri.hesaplar else None


def mizan_oku(dosya: Path) -> MizanVeri:
    """Dosyadaki tüm sayfaları dener, en çok hesap içeren mizan sayfasını seçer."""
    xl = pd.ExcelFile(dosya)
    adaylar = []
    for sayfa in xl.sheet_names:
        ham = pd.read_excel(xl, sheet_name=sayfa, header=None, dtype=object)
        v = _sayfa_oku(ham, dosya.name, sayfa)
        if v:
            adaylar.append(v)
    if not adaylar:
        raise ValueError(
            "Mizan tablosu bulunamadı (Borç/Alacak başlıklı bir sayfa yok). "
            f"Sayfalar: {', '.join(xl.sheet_names)}"
        )
    return max(adaylar, key=lambda v: len(v.hesaplar))

# --------------------------------------------------------------------------- #
# Kontroller                                                                  #
# --------------------------------------------------------------------------- #

# Normalde ALACAK bakiyesi veren aktif (düzenleyici) hesaplar
AKTIF_TERS = {"103", "119", "122", "124", "129", "137", "139", "158", "199",
              "222", "224", "229", "237", "239", "241", "243", "244", "246",
              "247", "249", "257", "268", "278", "298", "299"}
# Normalde BORÇ bakiyesi veren pasif (düzenleyici) hesaplar
PASIF_TERS = {"302", "308", "322", "337", "371", "402", "408", "422", "437",
              "471", "501", "503", "580", "591"}


def _normal_taraf(ana_kod: str) -> Optional[str]:
    """'B' (borç), 'A' (alacak) veya None (kontrol edilmez)."""
    g = ana_kod[0]
    if g in "12":
        return "A" if ana_kod in AKTIF_TERS else "B"
    if g in "345":
        if ana_kod in ("590", "591", "570", "580"):
            return None  # dönem kâr/zarar hesapları iki yönlü olabilir
        return "B" if ana_kod in PASIF_TERS else "A"
    if g == "6":
        if ana_kod[:2] in ("60", "64", "67"):
            return "A"
        if ana_kod[:2] in ("61", "62", "63", "65", "66", "68"):
            return "B"
        return None
    if g == "7":
        return "B" if not ana_kod.endswith("8") and not ana_kod.endswith("9") else None
    return None


def _tl(x: float) -> str:
    s = f"{x:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


@dataclass
class KontrolSonucu:
    veri: MizanVeri
    borc_toplam: float
    alacak_toplam: float
    hesap_sayisi: int
    bulgular: list[str]
    kritik: int

    @property
    def dengeli(self) -> bool:
        return abs(self.borc_toplam - self.alacak_toplam) <= TOLERANS


def kontrol_et(veri: MizanVeri) -> KontrolSonucu:
    hs = veri.hesaplar
    kodlar = {h.kod for h in hs}

    def ebeveyn(kod: str) -> Optional[str]:
        parca = kod.split(".")
        for n in range(len(parca) - 1, 0, -1):
            p = ".".join(parca[:n])
            if p in kodlar:
                return p
        return None

    # Toplama tabanı: ebeveyni listede olmayan hesaplar (çift sayımı önler)
    kokler = [h for h in hs if ebeveyn(h.kod) is None]
    tb = round(sum(h.borc for h in kokler), 2)
    ta = round(sum(h.alacak for h in kokler), 2)

    bulgular: list[str] = []
    kritik = 0

    # 1) Denge
    if abs(tb - ta) > TOLERANS:
        kritik += 1
        bulgular.append(f"🔴 DENGESİZ: Borç {_tl(tb)} ≠ Alacak {_tl(ta)} (fark {_tl(tb - ta)})")
    else:
        bulgular.append(f"✅ Denge tamam: Borç = Alacak = {_tl(tb)}")

    # 2) Dosyadaki toplam satırları
    for ad, b, a in veri.dosya_toplamlari:
        if b is not None and abs(b - tb) > TOLERANS or a is not None and abs(a - ta) > TOLERANS:
            kritik += 1
            bulgular.append(
                f"🔴 Dosyadaki '{ad}' satırı ({_tl(b or 0)} / {_tl(a or 0)}) "
                f"hesaplanan toplamla tutmuyor ({_tl(tb)} / {_tl(ta)})")

    # 3) Ana hesap = alt hesaplar toplamı
    cocuklar: dict[str, list[Hesap]] = {}
    for h in hs:
        p = ebeveyn(h.kod)
        if p:
            cocuklar.setdefault(p, []).append(h)
    hesap_map = {h.kod: h for h in hs}
    tutarsiz = []
    for p, cs in cocuklar.items():
        ph = hesap_map[p]
        sb, sa = sum(c.borc for c in cs), sum(c.alacak for c in cs)
        if abs(sb - ph.borc) > TOLERANS or abs(sa - ph.alacak) > TOLERANS:
            tutarsiz.append(f"{p} {ph.ad}: ana {_tl(ph.borc)}/{_tl(ph.alacak)}, "
                            f"altlar {_tl(sb)}/{_tl(sa)}")
    if tutarsiz:
        kritik += 1
        bulgular.append(f"🔴 Ana hesap ≠ alt hesaplar toplamı ({len(tutarsiz)} hesap):")
        bulgular += [f"   • {t}" for t in tutarsiz[:10]]

    # 4) Ters bakiye (yaprak hesaplar ve tek seviyeli ana hesaplar)
    ters = []
    for h in hs:
        if h.kod in cocuklar:
            continue  # ana hesabı değil, alt hesapları kontrol et
        taraf = _normal_taraf(h.kod.split(".")[0])
        bk = h.bakiye
        if taraf == "B" and bk < -TOLERANS:
            ters.append((h, f"alacak bakiyesi {_tl(-bk)} (borç vermeli)"))
        elif taraf == "A" and bk > TOLERANS:
            ters.append((h, f"borç bakiyesi {_tl(bk)} (alacak vermeli)"))
    if ters:
        kasa = [t for t in ters if t[0].kod.startswith("100")]
        if kasa:
            kritik += 1
        bulgular.append(f"⚠️ Ters bakiyeli hesap: {len(ters)} adet")
        ters.sort(key=lambda t: (not t[0].kod.startswith("100"), -abs(t[0].bakiye)))
        bulgular += [f"   • {h.kod} {h.ad}: {m}" for h, m in ters[:10]]
        if len(ters) > 10:
            bulgular.append(f"   … ve {len(ters) - 10} hesap daha")

    return KontrolSonucu(veri=veri, borc_toplam=tb, alacak_toplam=ta,
                         hesap_sayisi=len(hs), bulgular=bulgular, kritik=kritik)


def yerel_rapor(s: KontrolSonucu) -> str:
    v = s.veri
    satirlar = [
        f"Dosya: {v.dosya} (sayfa: {v.sayfa})",
        f"Okunan hesap: {s.hesap_sayisi} (ana hesap: {sum(1 for h in v.hesaplar if h.seviye == 1)})",
        *s.bulgular,
    ]
    return "\n".join(satirlar)


def _claude_icin_ozet(s: KontrolSonucu) -> str:
    """Claude'a gidecek kompakt veri: kontrol sonuçları + ana hesap bakiyeleri."""
    ana = [h for h in s.veri.hesaplar if h.seviye == 1] or s.veri.hesaplar
    tablo = "\n".join(f"{h.kod} {h.ad}: borç {_tl(h.borc)} | alacak {_tl(h.alacak)} | "
                      f"bakiye {_tl(h.bakiye)}" for h in ana[:150])
    return f"KONTROL SONUÇLARI:\n{yerel_rapor(s)}\n\nANA HESAP BAKİYELERİ:\n{tablo}"

# --------------------------------------------------------------------------- #
# Dosya seçimi ve ana giriş                                                   #
# --------------------------------------------------------------------------- #

def _en_guncel_xlsx(klasor: str) -> Optional[Path]:
    """Önce 'mizan' içeren, yoksa en son değiştirilen Excel dosyasını döner."""
    p = Path(klasor)
    if p.is_file():
        return p
    if not p.exists():
        return None
    dosyalar = [d for d in p.iterdir()
                if d.suffix.lower() in (".xlsx", ".xlsm", ".xls") and not d.name.startswith("~$")]
    if not dosyalar:
        return None
    mizan = [d for d in dosyalar if "mizan" in d.name.lower()]
    return max(mizan or dosyalar, key=lambda d: d.stat().st_mtime)


def mizan_kontrol_et(klasor: Optional[str] = None, claude_kullan: bool = True) -> str:
    """Mizanı okur, kontrol eder, (varsa) Claude ile yorumlar. WhatsApp metni döner."""
    hedef = klasor or MIZAN_KLASOR
    if not hedef:
        return ("⚠️ Mizan klasörü ayarlanmamış.\n"
                ".env dosyasına MIZAN_KLASOR=C:\\...\\mizan_klasoru ekleyin.")

    dosya = _en_guncel_xlsx(hedef)
    if dosya is None:
        return f"⚠️ '{hedef}' içinde Excel dosyası bulunamadı."

    try:
        sonuc = kontrol_et(mizan_oku(dosya))
    except Exception as exc:
        return f"❌ {dosya.name} okunamadı: {exc}"

    rapor = f"📊 *Mizan Raporu* — {dosya.name}\n\n{yerel_rapor(sonuc)}"

    if not claude_kullan:
        return rapor
    if not ANTHROPIC_API_KEY:
        return rapor + "\n\n(ℹ️ ANTHROPIC_API_KEY yok — yorum eklenmedi.)"

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        mesaj = client.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=1024,
            system=SISTEM_PROMPT,
            messages=[{"role": "user", "content": _claude_icin_ozet(sonuc)}],
        )
        yorum = mesaj.content[0].text
    except Exception as exc:
        return rapor + f"\n\n(❌ Claude yorumu alınamadı: {exc})"

    return f"{rapor}\n\n🧠 *Yorum*\n{yorum}"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Kullanım: python mizan_agent.py <klasör veya dosya> [--yerel]")
        sys.exit(1)
    print(mizan_kontrol_et(sys.argv[1], claude_kullan="--yerel" not in sys.argv))
