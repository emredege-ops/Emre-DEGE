"""
Mizan okuma/kontrol testleri ve WhatsApp akışı testi (Twilio sahte).

Çalıştırma:  python -m pytest tests -q
"""
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mizan_agent as m  # noqa: E402


@pytest.fixture(scope="session")
def ornekler(tmp_path_factory):
    d = tmp_path_factory.mktemp("mizanlar")
    cikti = subprocess.run([sys.executable, str(Path(__file__).parent / "ornek_mizan_uret.py"), str(d)],
                           capture_output=True, text=True, check=True).stdout
    gercek = {}
    for satir in cikti.splitlines():
        if "gerçek borç" in satir:
            no = satir.split()[0]
            gercek[no] = float(satir.split("gerçek borç")[1].split()[0])
    return d, gercek


# --------------------------------------------------------------- sayı okuma
@pytest.mark.parametrize("girdi,beklenen", [
    ("1.234.567,89", 1234567.89), ("1,234,567.89", 1234567.89),
    ("1234,5", 1234.5), ("1.234", 1234.0), ("(1.250,00)", -1250.0),
    ("1.250,00-", -1250.0), ("-12,30", -12.3), ("₺ 5.000,00", 5000.0),
    (1500, 1500.0), (12.5, 12.5), ("", None), ("abc", None), ("-", None),
])
def test_sayi(girdi, beklenen):
    assert m.sayi(girdi) == beklenen


# --------------------------------------------------------------- formatlar
@pytest.mark.parametrize("dosya,no", [
    ("1_logo_mizan.xlsx", "1"),     # başlık üstü boş satır, 600 satır, GENEL TOPLAM
    ("2_mikro_mizan.xlsx", "2"),    # kapak sayfası, iki satırlı başlık
    ("3_netsis_mizan.xlsx", "3"),   # sayılar metin "1.234.567,89"
])
def test_formatlar_dogru_toplam(ornekler, dosya, no):
    d, gercek = ornekler
    s = m.kontrol_et(m.mizan_oku(d / dosya))
    assert s.borc_toplam == pytest.approx(gercek[no], abs=0.01)
    assert s.dengeli
    assert s.veri.hesaplar[0].ad  # hesap adı okunmuş olmalı
    assert not any("GENEL TOPLAM" in b and "tutmuyor" in b for b in s.bulgular)


def test_logo_tum_satirlar_okunur(ornekler):
    d, _ = ornekler
    v = m.mizan_oku(d / "1_logo_mizan.xlsx")
    assert len(v.hesaplar) == 598


def test_mikro_kapak_atlanir(ornekler):
    d, _ = ornekler
    v = m.mizan_oku(d / "2_mikro_mizan.xlsx")
    assert v.sayfa == "Mizan Raporu"
    assert {"borc", "alacak", "borc_bakiye", "alacak_bakiye"} <= set(v.sutunlar)


def test_ana_alt_tutarsizlik_ve_negatif_kasa(ornekler):
    d, _ = ornekler
    s = m.kontrol_et(m.mizan_oku(d / "4_hatali_mizan.xlsx"))
    metin = "\n".join(s.bulgular)
    assert "Ana hesap ≠ alt hesaplar" in metin and "100 KASA" in metin
    assert "100.01" in metin and "alacak bakiyesi 25.000,00" in metin
    assert s.kritik >= 2


def _basit_mizan(yol, satirlar, toplam=None):
    wb = Workbook(); ws = wb.active
    ws.append(["Hesap Kodu", "Hesap Adı", "Borç", "Alacak"])
    for r in satirlar:
        ws.append(r)
    if toplam:
        ws.append(["", "GENEL TOPLAM", *toplam])
    wb.save(yol)


def test_dengesizlik_yakalanir(tmp_path):
    f = tmp_path / "mizan.xlsx"
    _basit_mizan(f, [["100", "KASA", 1000, 0], ["600", "SATIŞ", 0, 900]])
    s = m.kontrol_et(m.mizan_oku(f))
    assert not s.dengeli
    assert any("DENGESİZ" in b and "100,00" in b for b in s.bulgular)


def test_genel_toplam_satiri_tutmazsa(tmp_path):
    f = tmp_path / "mizan.xlsx"
    _basit_mizan(f, [["100", "KASA", 1000, 0], ["600", "SATIŞ", 0, 1000]], toplam=[1500, 1000])
    s = m.kontrol_et(m.mizan_oku(f))
    assert s.dengeli
    assert any("tutmuyor" in b for b in s.bulgular)


def test_mizan_olmayan_dosya(tmp_path):
    f = tmp_path / "liste.xlsx"
    wb = Workbook(); wb.active.append(["Ad", "Telefon"]); wb.save(f)
    assert "okunamadı" in m.mizan_kontrol_et(str(f), claude_kullan=False)


def test_claude_yoksa_yerel_rapor(ornekler, monkeypatch):
    d, _ = ornekler
    monkeypatch.setattr(m, "ANTHROPIC_API_KEY", "")
    out = m.mizan_kontrol_et(str(d / "4_hatali_mizan.xlsx"))
    assert "Mizan Raporu" in out and "ANTHROPIC_API_KEY yok" in out


def test_claude_cagrisi(ornekler, monkeypatch):
    """Claude'a giden içerik kontrol sonuçlarını içermeli; yanıt rapora eklenmeli."""
    d, _ = ornekler
    monkeypatch.setattr(m, "ANTHROPIC_API_KEY", "test")
    sahte = mock.MagicMock()
    sahte.messages.create.return_value.content = [mock.Mock(text="Kasa negatif, düzeltin.")]
    with mock.patch("anthropic.Anthropic", return_value=sahte):
        out = m.mizan_kontrol_et(str(d / "4_hatali_mizan.xlsx"))
    gonderilen = sahte.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Ana hesap ≠ alt hesaplar" in gonderilen
    assert "Kasa negatif, düzeltin." in out


# --------------------------------------------------------------- WhatsApp akışı
def test_whatsapp_mizan_akisi(ornekler, monkeypatch):
    d, _ = ornekler
    monkeypatch.setenv("OWNER_WHATSAPP", "whatsapp:+900000000000")
    import importlib, config
    importlib.reload(config)
    with mock.patch("twilio.rest.Client") as tw, mock.patch("openai.OpenAI"):
        import whatsapp_server as ws
        importlib.reload(ws)
        monkeypatch.setattr(ws, "mizan_kontrol_et",
                            lambda: m.mizan_kontrol_et(str(d / "4_hatali_mizan.xlsx"), claude_kullan=False))
        gonderilen = []
        ws.twilio.messages.create.side_effect = lambda **k: gonderilen.append(k["body"])

        bes = []
        monkeypatch.setattr(ws.threading, "Thread",
                            lambda target, daemon: mock.Mock(start=lambda: (target(), bes.append(1))))
        c = ws.app.test_client()

        r = c.post("/webhook", data={"From": "whatsapp:+911111111111", "Body": "mizan"})
        assert r.status_code == 403 and not gonderilen  # yabancı numara reddedilir

        r = c.post("/webhook", data={"From": "whatsapp:+900000000000", "Body": "Mizanı kontrol et"})
        assert r.status_code == 200
    assert "analiz ediliyor" in gonderilen[0]
    assert "Ana hesap ≠ alt hesaplar" in "".join(gonderilen[1:])
    assert all(len(g) <= 1600 for g in gonderilen)
