"""Gerçekçi, karmaşık mizan Excel dosyaları üretir (Logo / Mikro / Netsis tarzı)."""
import random, sys
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
random.seed(42)

ANA = [("100","KASA"),("102","BANKALAR"),("120","ALICILAR"),("153","TİCARİ MALLAR"),
       ("191","İNDİRİLECEK KDV"),("255","DEMİRBAŞLAR"),("257","BİRİKMİŞ AMORTİSMANLAR"),
       ("320","SATICILAR"),("391","HESAPLANAN KDV"),("500","SERMAYE"),
       ("600","YURTİÇİ SATIŞLAR"),("621","SATILAN TİCARİ MAL MALİYETİ"),("770","GENEL YÖNETİM GİDERLERİ")]

def hesaplar(n_alt):
    """Dengeli mizan: her alt hesap için borç/alacak; toplam borç = toplam alacak."""
    satirlar = []  # (kod, ad, borc, alacak, seviye)
    for kod, ad in ANA:
        alts = []
        for i in range(1, n_alt + 1):
            b = round(random.uniform(1_000, 900_000), 2)
            a = round(random.uniform(1_000, 900_000), 2)
            alts.append((f"{kod}.{i:02d}", f"{ad} - ALT {i}", b, a, 2))
        tb = round(sum(x[2] for x in alts), 2); ta = round(sum(x[3] for x in alts), 2)
        satirlar.append((kod, ad, tb, ta, 1)); satirlar += alts
    # dengele: farkı 500 sermayeye ekle
    tb = round(sum(s[2] for s in satirlar if s[4] == 1), 2)
    ta = round(sum(s[3] for s in satirlar if s[4] == 1), 2)
    fark = round(tb - ta, 2)
    out_rows = []
    for s in satirlar:
        kod, ad, b, a, sv = s
        if kod in ("500", "500.01"):
            if fark > 0: a = round(a + fark, 2)
            else: b = round(b - fark, 2)
        out_rows.append((kod, ad, b, a, sv))
    return out_rows

def bakiye(b, a):
    return (round(b - a, 2), 0) if b >= a else (0, round(a - b, 2))

def tr(x):  # Türkçe sayı metni: 1.234.567,89
    s = f"{x:,.2f}"; return s.replace(",", "X").replace(".", ",").replace("X", ".")

# 1) LOGO tarzı: başlık satırları, hiyerarşi, ara toplam yok, genel toplam satırı, 600+ satır
rows = hesaplar(45)
wb = Workbook(); ws = wb.active; ws.title = "Mizan"
ws.append(["BETON ÖRNEK SAN. TİC. A.Ş."]); ws.append(["GENEL GEÇİCİ MİZAN"])
ws.append(["Dönem: 01.01.2026 - 30.11.2026"]); ws.append([])
ws.append(["Hesap Kodu","Hesap Adı","Borç","Alacak","Borç Bakiye","Alacak Bakiye"])
TB=TA=0
for kod, ad, b, a, sv in rows:
    bb, ab = bakiye(b, a); ws.append([kod, ad, b, a, bb, ab])
    if sv == 1: TB += b; TA += a
ws.append([]); ws.append(["", "GENEL TOPLAM", round(TB,2), round(TA,2), None, None])
wb.save(out / "1_logo_mizan.xlsx")
print("1 logo: gerçek borç", round(TB,2), "alacak", round(TA,2), "satır", len(rows))

# 2) MİKRO tarzı: iki satırlı başlık (Tutar / Bakiye altında Borç-Alacak), kapak sayfası
rows = hesaplar(5)
wb = Workbook(); kap = wb.active; kap.title = "Kapak"
kap.append(["Rapor: Mizan"]); kap.append(["Hazırlayan: Muhasebe"]); kap.append(["Tarih", "30.11.2026"])
kap.append(["Not", "Bu rapor otomatik üretilmiştir"])
ws = wb.create_sheet("Mizan Raporu")
ws.append(["MİZAN"]); ws.append([])
ws.append(["Hesap Kodu","Hesap Adı","TUTAR",None,"BAKİYE",None])
ws.append([None,None,"BORÇ","ALACAK","BORÇ","ALACAK"])
TB=TA=0
for kod, ad, b, a, sv in rows:
    bb, ab = bakiye(b, a); ws.append([kod, ad, b, a, bb, ab])
    if sv == 1: TB += b; TA += a
ws.append(["", "TOPLAM", round(TB,2), round(TA,2), None, None])
wb.save(out / "2_mikro_mizan.xlsx")
print("2 mikro: gerçek borç", round(TB,2), "alacak", round(TA,2))

# 3) NETSİS tarzı dışa aktarım: sayılar METİN ("1.234.567,89"), BÜYÜK HARF başlık
rows = hesaplar(5)
wb = Workbook(); ws = wb.active; ws.title = "Sayfa1"
ws.append(["NETSIS MIZAN LISTESI"]); ws.append([])
ws.append(["HESAP KODU","HESAP İSMİ","BORÇ TOPLAMI","ALACAK TOPLAMI","BORÇ BAKİYESİ","ALACAK BAKİYESİ"])
TB=TA=0
for kod, ad, b, a, sv in rows:
    bb, ab = bakiye(b, a); ws.append([kod, ad, tr(b), tr(a), tr(bb), tr(ab)])
    if sv == 1: TB += b; TA += a
wb.save(out / "3_netsis_mizan.xlsx")
print("3 netsis: gerçek borç", round(TB,2), "alacak", round(TA,2))

# 4) DENGESİZ mizan + negatif kasa (hata yakalama testi)
rows = hesaplar(3)
wb = Workbook(); ws = wb.active; ws.title = "Mizan"
ws.append(["Hesap Kodu","Hesap Adı","Borç","Alacak","Borç Bakiye","Alacak Bakiye"])
TB=TA=0
for kod, ad, b, a, sv in rows:
    if kod == "100.01": a = b + 25_000  # kasa alacak bakiyesi verir (negatif kasa)
    if kod == "100":    pass
    bb, ab = bakiye(b, a); ws.append([kod, ad, b, a, bb, ab])
    if sv == 1: TB += b; TA += a
wb.save(out / "4_hatali_mizan.xlsx")
print("4 hatalı: kasa 100.01 alacak bakiyeli, ana hesap 100 güncellenmedi -> alt/ana tutarsız")
