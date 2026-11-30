import os
from pathlib import Path

BASE_DIR = Path("/opt/gemibot")
LOG_DIR = BASE_DIR / "logs"
STATE_FILE = BASE_DIR / "state.json"
DECISIONS_LOG = LOG_DIR / "decisions.jsonl"
BOT_LOG = LOG_DIR / "bot.log"
ISLEM_LOG = LOG_DIR / "islemler.jsonl"   # kapanan islemler ve komisyon sonrasi net sonuc (28 Kasim)

# SADECE DEMO HESAP - ASLA DEGISTIRMEYIN
BINGX_DEMO_BASE_URL = "https://open-api-vst.bingx.com"

SYMBOLS = ["BTC-USDT", "ETH-USDT", "SOL-USDT", "XRP-USDT", "BNB-USDT"]
# Tarayici (28 Kasim, Gemini 4. tur): her turda en likit TARAMA_EVREN USDT vadeli (24s islem hacmi) icinden BTC + en hareketli
# TARAMA_ADAY coin (|24s degisim|) + botun acik pozisyonlari Gemini'ye gider. Tarama olmazsa yukaridaki SYMBOLS kullanilir.
TARAMA_EVREN = 25
TARAMA_ADAY = 5
TARAMA_HARIC_ONEK = ("NCSK", "NCSI", "NCCO", "NCFX", "NCC")   # BingX hisse/endeks/emtia/doviz sentetikleri
TARAMA_HARIC = ("USDC-USDT", "FDUSD-USDT", "TUSD-USDT", "USDE-USDT", "DAI-USDT", "BUSD-USDT", "XAUT-USDT", "PAXG-USDT")
ANALIZ_ARALIGI_SN = 900  # 15 dakika
MAX_ACIK_POZISYON = 2
GUNLUK_MAX_ZARAR_YUZDE = 4.0
MAX_POZISYON_MARJIN_YUZDE = 15.0
MIN_POZISYON_MARJIN_YUZDE = 2.0
MAX_ISLEM_RISK_YUZDE = 2.0   # tek islemde stop calisirsa kasanin en fazla %2'si (kanaat 5)
KANAAT_RISK = {3: 1.0, 4: 1.5, 5: 2.0}   # boyutu kod belirler (Gemini 3. tur): kanaat 1-2 -> islem yok
ACIK_RISK_TAVANI_YUZDE = 4.0   # acik pozisyonlarin toplam stop riski (portfoy isisi) en fazla %4
KURULUMLAR = ("trend_geri_cekilme", "hacimli_kirilim", "bant_donusu", "haber_momentumu")
ILK_SAAT_KAPAT_KISITI = 3   # acilistan sonraki ilk 3 saatte KAPAT yalniz 4s kapanis gecersizligi / kritik haberle
BREAKEVEN_TETIK_YUZDE = 1.5

RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
]


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            os.environ.setdefault(k, v)


def load_config() -> dict:
    # Once /opt/gemibot/.env (varsa oncelikli), sonra /opt/tradingbot/.env
    _load_env_file(BASE_DIR / ".env")
    _load_env_file(Path("/opt/tradingbot/.env"))

    if "open-api-vst.bingx.com" not in BINGX_DEMO_BASE_URL:
        raise RuntimeError("GUVENLIK IHLALI: Sadece BingX DEMO (VST) adresi kullanilabilir.")

    bingx_key = os.environ.get("BINGX_API_KEY", "").strip()
    bingx_secret = os.environ.get("BINGX_API_SECRET", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip()

    try:
        max_kaldirac = int(float(os.environ.get("MAX_KALDIRAC", "5").strip()))
    except ValueError:
        max_kaldirac = 5
    max_kaldirac = max(1, min(max_kaldirac, 50))

    if not bingx_key or not bingx_secret:
        raise RuntimeError("BINGX_API_KEY veya BINGX_API_SECRET bulunamadi (/opt/tradingbot/.env).")
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY bulunamadi (/opt/tradingbot/.env veya /opt/gemibot/.env).")

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return {
        "bingx_key": bingx_key,
        "bingx_secret": bingx_secret,
        "gemini_key": gemini_key,
        "gemini_model": gemini_model,
        "max_kaldirac": max_kaldirac,
        "base_url": BINGX_DEMO_BASE_URL,
    }
