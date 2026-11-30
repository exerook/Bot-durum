import argparse
import datetime
import hashlib
import hmac
import json
import logging
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BASE_DIR = Path("/opt/gemibot")
LOG_DIR = BASE_DIR / "logs"
STATE_FILE = BASE_DIR / "state.json"
DECISIONS_LOG = LOG_DIR / "decisions.jsonl"
BOT_LOG = LOG_DIR / "bot.log"

REAL_DATA_URL = "https://open-api.bingx.com"
DEMO_TRADE_URL = "https://open-api-vst.bingx.com"

FALLBACK_SYMBOLS = ["BTC-USDT", "ETH-USDT", "SOL-USDT", "XRP-USDT", "BNB-USDT", "DOGE-USDT", "SUI-USDT", "LINK-USDT"]
EXCLUDED_BASES = {"USDC", "USDT", "USDE", "FDUSD", "DAI", "TUSD", "XAUT", "PAXG", "EUR"}

ANALIZ_ARALIGI_SN = 900       # 15 dk
COOLDOWN_SN = 14400           # 4 saat (stop/kapanis sonrasi ayni coine hemen tekrar girme)
MAX_STOP_YUZDE = 0.06         # %6 ustu asiri oynak stoplu coinleri pas gec
MAX_ACIK_POZISYON = 2
MAX_RUNNER_POZISYON = 1
ISLEM_BASI_RISK_YUZDE = 1.0
RUNNER_RISK_YUZDE = 0.5
RUNNER_MAX_KASA_ORANI = 0.10
GUNLUK_MAX_ZARAR_YUZDE = 4.0
PORTFOY_KALDIRAC_TAVAN = 2.0
BREAKEVEN_R = 1.5

RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
]


def utc_now_z() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_env():
    for path in (BASE_DIR / ".env", Path("/opt/tradingbot/.env")):
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

    if "open-api-vst.bingx.com" not in DEMO_TRADE_URL:
        raise RuntimeError("GUVENLIK IHLALI: Sadece DEMO adresine emir gonderilebilir.")

    bk = os.environ.get("BINGX_API_KEY", "").strip()
    bs = os.environ.get("BINGX_API_SECRET", "").strip()
    gk = os.environ.get("GEMINI_API_KEY", "").strip()
    gm = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip()
    try:
        max_lev = max(1, min(int(float(os.environ.get("MAX_KALDIRAC", "5"))), 20))
    except ValueError:
        max_lev = 5
    if not bk or not bs:
        raise RuntimeError("BINGX_API_KEY veya BINGX_API_SECRET eksik.")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return {"bk": bk, "bs": bs, "gk": gk, "gm": gm, "max_lev": max_lev}


def setup_logger():
    lg = logging.getLogger("hibrit_bot")
    lg.setLevel(logging.INFO)
    if not lg.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        for h in (logging.FileHandler(BOT_LOG, encoding="utf-8"), logging.StreamHandler(sys.stdout)):
            h.setFormatter(fmt)
            lg.addHandler(h)
    return lg


class BingXClient:
    def __init__(self, key: str, secret: str):
        self._key = key
        self._secret = secret
        self.contracts = {}
        self.is_hedge = True

    def _sign(self, qs: str) -> str:
        return hmac.new(self._secret.encode(), qs.encode(), hashlib.sha256).hexdigest()

    def _req(self, base_url: str, method: str, path: str, params: dict = None, signed: bool = False):
        params = dict(params or {})
        if signed:
            if "open-api-vst.bingx.com" not in base_url:
                raise RuntimeError("GUVENLIK IHLALI: Imzali istek sadece DEMO adresine gidebilir.")
            params["timestamp"] = str(int(time.time() * 1000))
            params["recvWindow"] = "10000"

        for attempt in range(2):
            qs = urllib.parse.urlencode(sorted((k, str(v)) for k, v in params.items() if v is not None))
            if signed:
                sig = self._sign(qs)
                qs = f"{qs}&signature={sig}" if qs else f"signature={sig}"
            url = f"{base_url}{path}" + (f"?{qs}" if qs else "")
            headers = {"User-Agent": "hibritbot/2.0"}
            if signed:
                headers["X-BX-APIKEY"] = self._key
            req = urllib.request.Request(url, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")[:250]
                raise RuntimeError(f"BingX HTTP {e.code} ({path}): {body}") from None
            except Exception as e:
                if attempt == 0:
                    time.sleep(1.5)
                    continue
                raise RuntimeError(f"BingX baglanti hatasi ({path}): {type(e).__name__}") from None

            if isinstance(data, dict) and data.get("code", 0) == 100410 and attempt == 0:
                time.sleep(1.5)
                continue
            if isinstance(data, dict) and data.get("code", 0) != 0:
                raise RuntimeError(f"BingX API hata ({path}): code={data.get('code')} msg={data.get('msg')}")
            return data

    def init_exchange(self):
        try:
            r = self._req(DEMO_TRADE_URL, "GET", "/openApi/swap/v1/positionSide/dual", signed=True)
            self.is_hedge = str(r.get("data", {}).get("dualSidePosition", True)).lower() == "true"
        except Exception:
            self.is_hedge = True

        r = self._req(DEMO_TRADE_URL, "GET", "/openApi/swap/v2/quote/contracts", signed=False)
        for c in r.get("data", []) or []:
            sym = c.get("symbol")
            if sym:
                self.contracts[sym] = {
                    "pricePrecision": int(c.get("pricePrecision", 2)),
                    "quantityPrecision": int(c.get("quantityPrecision", 4)),
                    "tradeMinQuantity": float(c.get("tradeMinQuantity", 0.001)),
                    "tradeMinUSDT": float(c.get("tradeMinUSDT", 5.0)),
                }

    def fmt_price(self, sym: str, val: float) -> str:
        p = self.contracts[sym]["pricePrecision"]
        return f"{round(float(val), p):.{p}f}"

    def fmt_qty(self, sym: str, val: float) -> str:
        p = self.contracts[sym]["quantityPrecision"]
        f = 10 ** p
        return f"{math.floor(float(val) * f) / f:.{p}f}"

    def scan_tickers(self, core_limit: int = 15) -> tuple:
        try:
            r = self._req(REAL_DATA_URL, "GET", "/openApi/swap/v2/quote/ticker", signed=False)
            items = r.get("data", []) or []
            ranked = []
            for t in items:
                sym = str(t.get("symbol", ""))
                if not sym.endswith("-USDT") or sym not in self.contracts:
                    continue
                base = sym.split("-")[0]
                if base in EXCLUDED_BASES or len(base) > 10:
                    continue
                qvol = float(t.get("quoteVolume") or t.get("volume") or 0.0)
                chg = float(t.get("priceChangePercent") or 0.0)
                ranked.append((qvol, chg, sym))
            ranked.sort(key=lambda x: x[0], reverse=True)
            core = [sym for _, _, sym in ranked[:core_limit]]

            pool = [(q, chg, sym) for q, chg, sym in ranked[core_limit:180] if q >= 5_000_000]
            up = sorted([(chg, sym) for _, chg, sym in pool if 4.0 <= chg <= 30.0], reverse=True)
            dn = sorted([(abs(chg), sym) for _, chg, sym in pool if -30.0 <= chg <= -4.0], reverse=True)
            para = sorted([(abs(chg), sym) for q, chg, sym in ranked[:180] if q >= 5_000_000 and abs(chg) >= 30.0], reverse=True)

            chg_map = {sym: chg for _, chg, sym in ranked}
            ordered = list(dict.fromkeys([s for _, s in up[:4]] + [s for _, s in dn[:4]] + [s for _, s in para[:3]]))
            runners = [(sym, chg_map.get(sym, 0.0)) for sym in ordered]
            return (core if core else FALLBACK_SYMBOLS), runners
        except Exception:
            return FALLBACK_SYMBOLS, []

    def get_klines(self, sym: str, interval: str, limit: int = 210) -> list:
        r = self._req(REAL_DATA_URL, "GET", "/openApi/swap/v3/quote/klines", {"symbol": sym, "interval": interval, "limit": limit})
        out = [
            {"t": int(c["time"]), "o": float(c["open"]), "h": float(c["high"]), "l": float(c["low"]), "c": float(c["close"]), "v": float(c["volume"])}
            for c in (r.get("data") or [])
        ]
        out.sort(key=lambda x: x["t"])
        return out

    def get_demo_mark_price(self, sym: str) -> float:
        r = self._req(DEMO_TRADE_URL, "GET", "/openApi/swap/v2/quote/premiumIndex", {"symbol": sym})
        d = r.get("data", {})
        if isinstance(d, list):
            d = d[0] if d else {}
        return float(d.get("markPrice") or 0.0)

    def get_balance(self) -> dict:
        r = self._req(DEMO_TRADE_URL, "GET", "/openApi/swap/v2/user/balance", signed=True)
        b = r.get("data", {}).get("balance", {})
        if isinstance(b, list):
            b = next((x for x in b if x.get("asset") in ("VST", "USDT")), b[0] if b else {})
        return {
            "equity": float(b.get("equity", b.get("balance", 0.0))),
            "available": float(b.get("availableMargin", 0.0)),
        }

    def get_positions(self) -> list:
        r = self._req(DEMO_TRADE_URL, "GET", "/openApi/swap/v2/user/positions", signed=True)
        out = []
        for p in r.get("data") or []:
            amt = float(p.get("positionAmt", 0.0))
            if abs(amt) <= 0:
                continue
            ps = str(p.get("positionSide", "BOTH")).upper()
            yon = ("LONG" if amt > 0 else "SHORT") if ps == "BOTH" else ps
            out.append({
                "symbol": p["symbol"],
                "yon": yon,
                "qty": abs(amt),
                "entry": float(p.get("avgPrice", 0.0)),
                "mark": float(p.get("markPrice", 0.0)),
                "notional": abs(amt) * float(p.get("markPrice", 0.0)),
            })
        return out

    def _sides(self, yon: str, close: bool) -> dict:
        yon = yon.upper()
        side = ("BUY" if yon == "LONG" else "SELL") if not close else ("SELL" if yon == "LONG" else "BUY")
        if self.is_hedge:
            return {"side": side, "positionSide": yon}
        d = {"side": side, "positionSide": "BOTH"}
        if close:
            d["reduceOnly"] = "true"
        return d

    def set_isolated_and_leverage(self, sym: str, yon: str, lev: int):
        try:
            self._req(DEMO_TRADE_URL, "POST", "/openApi/swap/v2/trade/marginType", {"symbol": sym, "marginType": "ISOLATED"}, signed=True)
        except Exception:
            pass
        side = yon.upper() if self.is_hedge else "BOTH"
        self._req(DEMO_TRADE_URL, "POST", "/openApi/swap/v2/trade/leverage", {"symbol": sym, "side": side, "leverage": lev}, signed=True)

    def place_market(self, sym: str, yon: str, qty: float, close: bool = False) -> dict:
        p = {"symbol": sym, "type": "MARKET", "quantity": self.fmt_qty(sym, qty)}
        p.update(self._sides(yon, close))
        r = self._req(DEMO_TRADE_URL, "POST", "/openApi/swap/v2/trade/order", p, signed=True)
        return r.get("data", {}).get("order", r.get("data", {}))

    def place_stop(self, sym: str, yon: str, qty: float, stop_price: float, otype: str = "STOP_MARKET") -> dict:
        p = {
            "symbol": sym,
            "type": otype,
            "quantity": self.fmt_qty(sym, qty),
            "stopPrice": self.fmt_price(sym, stop_price),
            "workingType": "MARK_PRICE",
        }
        p.update(self._sides(yon, close=True))
        r = self._req(DEMO_TRADE_URL, "POST", "/openApi/swap/v2/trade/order", p, signed=True)
        return r.get("data", {}).get("order", r.get("data", {}))

    def cancel_order(self, sym: str, order_id: str):
        if order_id:
            try:
                self._req(DEMO_TRADE_URL, "DELETE", "/openApi/swap/v2/trade/order", {"symbol": sym, "orderId": str(order_id)}, signed=True)
            except Exception:
                pass


def ema_series(vals: list, period: int) -> list:
    if len(vals) < period:
        return []
    k = 2.0 / (period + 1)
    e = sum(vals[:period]) / period
    out = [e]
    for v in vals[period:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi(closes: list, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    g = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    l = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = sum(g[:period]) / period, sum(l[:period]) / period
    for i in range(period, len(g)):
        ag = (ag * (period - 1) + g[i]) / period
        al = (al * (period - 1) + l[i]) / period
    return 100.0 if al == 0 else round(100.0 - 100.0 / (1.0 + ag / al), 2)


def atr(candles: list, period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    trs = [max(candles[i]["h"] - candles[i]["l"], abs(candles[i]["h"] - candles[i - 1]["c"]), abs(candles[i]["l"] - candles[i - 1]["c"])) for i in range(1, len(candles))]
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a


def adx(candles: list, period: int = 14) -> float:
    if len(candles) < period * 2 + 2:
        return 0.0
    trs, pdm, mdm = [], [], []
    for i in range(1, len(candles)):
        up = candles[i]["h"] - candles[i - 1]["h"]
        dn = candles[i - 1]["l"] - candles[i]["l"]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        trs.append(max(candles[i]["h"] - candles[i]["l"], abs(candles[i]["h"] - candles[i - 1]["c"]), abs(candles[i]["l"] - candles[i - 1]["c"])))
    atr_s, p_s, m_s = sum(trs[:period]), sum(pdm[:period]), sum(mdm[:period])
    dxs = []
    for i in range(period, len(trs)):
        atr_s = atr_s - atr_s / period + trs[i]
        p_s = p_s - p_s / period + pdm[i]
        m_s = m_s - m_s / period + mdm[i]
        if atr_s <= 0:
            continue
        pdi, mdi = 100.0 * p_s / atr_s, 100.0 * m_s / atr_s
        dxs.append(0.0 if (pdi + mdi) == 0 else 100.0 * abs(pdi - mdi) / (pdi + mdi))
    if len(dxs) < period:
        return 0.0
    val = sum(dxs[:period]) / period
    for x in dxs[period:]:
        val = (val * (period - 1) + x) / period
    return round(val, 2)


def fetch_news() -> list:
    out = []
    for src, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hibritbot/2.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                root = ET.fromstring(r.read())
            for i, item in enumerate(root.iter("item")):
                if i >= 3:
                    break
                t = (item.findtext("title") or "").strip()
                if t:
                    out.append(f"[{src}] {t[:150]}")
        except Exception:
            continue
    return out[:10]


def gemini_news_veto(api_key: str, model: str, signal: dict, headlines: list) -> tuple:
    if not api_key or not headlines:
        return False, "Haber yok/API yok -> ONAYLA"
    prompt = (
        "Sen sadece KRITIK HABER VETO filtresisin. Matematiksel sinyal zaten dogrulandi. "
        "Yalnizca asagidaki haberlerde bu coin veya piyasa icin ACIL TERS SOK "
        "(borsa hack, delist, SEC davasi, ani makro kriz) varsa VETO et; aksi halde ONAYLA. "
        'Sadece JSON dondur: {"veto": false, "neden": "kisa"}\n'
        f"Sinyal: {json.dumps(signal, ensure_ascii=False)}\n"
        f"Haberler: {json.dumps(headlines, ensure_ascii=False)}"
    )
    models = list(dict.fromkeys(["gemini-2.5-flash-lite", "gemini-2.5-flash", model]))
    last_err = "bilinmiyor"
    for m in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        body = json.dumps({
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json", "x-goog-api-key": api_key})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.loads(r.read().decode("utf-8", errors="replace"))
            txt_out = res["candidates"][0]["content"]["parts"][0]["text"].strip().strip("`")
            if txt_out.lower().startswith("json"):
                txt_out = txt_out[4:].strip()
            j = json.loads(txt_out)
            return bool(j.get("veto", False)), f"[{m}] {j.get('neden', 'ONAYLA')}"
        except urllib.error.HTTPError as e:
            last_err = f"{m}:HTTP{e.code}"
        except Exception as e:
            last_err = f"{m}:{type(e).__name__}"
    return False, f"Gemini veto atlandi ({last_err}) -> ONAYLA"


def evaluate_coin(client: BingXClient, sym: str) -> tuple:
    c4 = client.get_klines(sym, "4h", 210)
    time.sleep(0.12)
    c1 = client.get_klines(sym, "1h", 60)
    time.sleep(0.12)
    c15 = client.get_klines(sym, "15m", 40)
    if len(c4) < 205 or len(c1) < 25 or len(c15) < 25:
        return None, 0.0

    price = c15[-1]["c"]
    cl4 = [c["c"] for c in c4[:-1]]
    cl1 = [c["c"] for c in c1[:-1]]
    cl15 = [c["c"] for c in c15[:-1]]

    e20_4 = ema_series(cl4, 20)[-1]
    e50_4 = ema_series(cl4, 50)[-1]
    e200_4 = ema_series(cl4, 200)[-1]
    adx4 = adx(c4[:-1], 14)
    atr4 = atr(c4[:-1], 14)
    don20_hi = max(c["h"] for c in c4[-22:-2])
    don20_lo = min(c["l"] for c in c4[-22:-2])
    last4 = cl4[-1]

    rsi1 = rsi(cl1, 14)
    avg_vol1 = sum(c["v"] for c in c1[-22:-2]) / 20.0
    vol_ratio1 = round(c1[-2]["v"] / avg_vol1, 2) if avg_vol1 > 0 else 1.0

    e9_15 = ema_series(cl15, 9)
    e21_15 = ema_series(cl15, 21)
    cross_up = (e9_15[-2] <= e21_15[-2] and e9_15[-1] > e21_15[-1]) or (e9_15[-3] <= e21_15[-3] and e9_15[-2] > e21_15[-2] and e9_15[-1] > e21_15[-1])
    cross_dn = (e9_15[-2] >= e21_15[-2] and e9_15[-1] < e21_15[-1]) or (e9_15[-3] >= e21_15[-3] and e9_15[-2] < e21_15[-2] and e9_15[-1] < e21_15[-1])
    atr15 = atr(c15[:-1], 14)

    # 4s kirilim: fiyat kirilim seviyesinden %3'ten fazla uzaklasmadiysa gir
    if last4 > don20_hi and last4 > e200_4 and adx4 >= 20 and (price - don20_hi) / don20_hi <= 0.03:
        return {"symbol": sym, "yon": "LONG", "kurulum": "hacimli_kirilim", "slot": "core", "skor": adx4 + 20, "fiyat": price, "sl_dist": 2.5 * atr4, "tp_mult": 0.0}, price
    if last4 < don20_lo and last4 < e200_4 and adx4 >= 20 and (don20_lo - price) / don20_lo <= 0.03:
        return {"symbol": sym, "yon": "SHORT", "kurulum": "hacimli_kirilim", "slot": "core", "skor": adx4 + 20, "fiyat": price, "sl_dist": 2.5 * atr4, "tp_mult": 0.0}, price
    if last4 > e50_4 and e20_4 > e50_4 and 38 <= rsi1 <= 56 and cross_up and vol_ratio1 >= 0.85:
        return {"symbol": sym, "yon": "LONG", "kurulum": "trend_geri_cekilme", "slot": "core", "skor": adx4 + vol_ratio1 * 5, "fiyat": price, "sl_dist": max(2.2 * atr15, 0.008 * price), "tp_mult": 2.5}, price
    if last4 < e50_4 and e20_4 < e50_4 and 44 <= rsi1 <= 62 and cross_dn and vol_ratio1 >= 0.85:
        return {"symbol": sym, "yon": "SHORT", "kurulum": "trend_geri_cekilme", "slot": "core", "skor": adx4 + vol_ratio1 * 5, "fiyat": price, "sl_dist": max(2.2 * atr15, 0.008 * price), "tp_mult": 2.5}, price

    return None, price


def evaluate_runner(client: BingXClient, sym: str, chg_24h: float) -> tuple:
    c1 = client.get_klines(sym, "1h", 40)
    if len(c1) < 25:
        return None, 0.0
    price = c1[-1]["c"]
    prev = c1[-2]
    avg_vol = sum(c["v"] for c in c1[-22:-2]) / 20.0
    vol_ratio = (prev["v"] / avg_vol) if avg_vol > 0 else 0.0
    don20_hi = max(c["h"] for c in c1[-22:-2])
    don20_lo = min(c["l"] for c in c1[-22:-2])
    atr1 = atr(c1[:-1], 14)

    body = max(abs(prev["c"] - prev["o"]), price * 0.0005)
    u_wick_1h = prev["h"] - max(prev["o"], prev["c"])
    l_wick_1h = min(prev["o"], prev["c"]) - prev["l"]

    # 1) Erken kirilim (yalnizca +%4..+%30 ve guclu kapanis -> tepeden kovalama yok!)
    if 4.0 <= chg_24h <= 30.0 and vol_ratio >= 2.2 and prev["c"] > don20_hi and prev["c"] > prev["o"] and u_wick_1h <= body * 0.6 and atr1 > 0:
        return {"symbol": sym, "yon": "LONG", "kurulum": "firsat_cebi_runner", "slot": "runner", "skor": round(vol_ratio * 10, 2), "fiyat": price, "sl_dist": max(2.2 * atr1, 0.025 * price), "tp_mult": 0.0}, price

    # 2) Erken dusus kirilimi (yalnizca -%4..-%30 ve guclu kirmizi kapanis -> dipten kovalama yok!)
    if -30.0 <= chg_24h <= -4.0 and vol_ratio >= 2.2 and prev["c"] < don20_lo and prev["c"] < prev["o"] and l_wick_1h <= body * 0.6 and atr1 > 0:
        return {"symbol": sym, "yon": "SHORT", "kurulum": "firsat_cebi_runner", "slot": "runner", "skor": round(vol_ratio * 10, 2), "fiyat": price, "sl_dist": max(2.2 * atr1, 0.025 * price), "tp_mult": 0.0}, price

    # 3) Parabolik fitil donusu (YALNIZCA gercek parabolik +-%30+ coinlerde!)
    if abs(chg_24h) >= 30.0:
        try:
            c15 = client.get_klines(sym, "15m", 20)
            if len(c15) >= 16:
                p15 = c15[-2]
                pr15 = c15[-1]["c"]
                b15 = max(abs(p15["c"] - p15["o"]), pr15 * 0.001)
                uw = p15["h"] - max(p15["o"], p15["c"])
                lw = min(p15["o"], p15["c"]) - p15["l"]
                r_hi = max(x["h"] for x in c15[-14:-2])
                r_lo = min(x["l"] for x in c15[-14:-2])
                sl_hi = p15["h"] * 1.005
                sl_lo = p15["l"] * 0.995
                if chg_24h >= 30.0 and p15["h"] >= r_hi and uw >= 2.0 * b15 and p15["c"] < p15["o"] and 0.004 <= (sl_hi - pr15) / pr15 <= 0.045:
                    return {"symbol": sym, "yon": "SHORT", "kurulum": "parabolik_fitil_donusu", "slot": "runner", "skor": 35.0, "fiyat": pr15, "sl_dist": sl_hi - pr15, "tp_mult": 0.0}, pr15
                if chg_24h <= -30.0 and p15["l"] <= r_lo and lw >= 2.0 * b15 and p15["c"] > p15["o"] and 0.004 <= (pr15 - sl_lo) / pr15 <= 0.045:
                    return {"symbol": sym, "yon": "LONG", "kurulum": "parabolik_fitil_donusu", "slot": "runner", "skor": 35.0, "fiyat": pr15, "sl_dist": pr15 - sl_lo, "tp_mult": 0.0}, pr15
        except Exception:
            pass
    return None, price


def load_state():
    if STATE_FILE.is_file():
        try:
            st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            st.setdefault("bot_positions", {})
            st.setdefault("cooldowns", {})
            return st
        except Exception:
            pass
    return {"gun": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"), "gun_basi_equity": None, "bot_positions": {}, "cooldowns": {}}


def save_state(st):
    tmp = Path(str(STATE_FILE) + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def write_decision(dry_run, equity, pnl_pct, aksiyon, coin, yon, kaldirac, sl, tp, kanaat, kurulum, gerekce, haberler, sonuc, fiyatlar, haber_sayisi):
    rec = {
        "zaman": utc_now_z(),
        "mod": "DRY_RUN" if dry_run else "DEMO_CANLI",
        "equity": round(equity, 2),
        "gunluk_pnl_yuzde": round(pnl_pct, 2),
        "aksiyon": aksiyon,
        "coin": coin,
        "yon": yon,
        "kaldirac": kaldirac,
        "sl_fiyat": sl,
        "tp_fiyat": tp,
        "kanaat": kanaat,
        "kurulum": kurulum,
        "gerekce": gerekce,
        "kullanilan_haberler": haberler,
        "sonuc": sonuc,
        "fiyatlar": fiyatlar,
        "haber_sayisi": haber_sayisi,
    }
    with DECISIONS_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def run_cycle(client: BingXClient, cfg: dict, lg: logging.Logger, dry_run: bool):
    st = load_state()
    now_ts = time.time()
    st["cooldowns"] = {s: ts for s, ts in st.get("cooldowns", {}).items() if now_ts - ts < COOLDOWN_SN}

    bal = client.get_balance()
    equity = bal["equity"]
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if st.get("gun") != today or not st.get("gun_basi_equity"):
        st["gun"] = today
        st["gun_basi_equity"] = equity
        save_state(st)

    pnl_pct = ((equity - st["gun_basi_equity"]) / st["gun_basi_equity"] * 100.0) if st["gun_basi_equity"] > 0 else 0.0
    gunluk_kilit = pnl_pct <= -GUNLUK_MAX_ZARAR_YUZDE

    ex_pos = client.get_positions()
    ex_map = {f"{p['symbol']}:{p['yon']}": p for p in ex_pos}

    for k in list(st["bot_positions"].keys()):
        if k not in ex_map:
            meta = st["bot_positions"].pop(k)
            st["cooldowns"][meta["symbol"]] = now_ts
            if not dry_run:
                client.cancel_order(meta["symbol"], meta.get("sl_id"))
                client.cancel_order(meta["symbol"], meta.get("tp_id"))
            lg.info(f"Kapanan pozisyon temizlendi (4s soguma basladi): {k}")

    for k, meta in st["bot_positions"].items():
        p = ex_map[k]
        r_dist = meta["r_dist"]
        if r_dist <= 0:
            continue
        trail_mult = 1.5 if meta.get("slot") == "runner" else 1.2
        if p["yon"] == "LONG":
            gain_r = (p["mark"] - p["entry"]) / r_dist
            hedef_sl = max(p["entry"] * 1.001, p["mark"] - trail_mult * r_dist) if gain_r >= BREAKEVEN_R else meta["sl"]
            better = hedef_sl > meta["sl"] * 1.002 and hedef_sl < p["mark"]
        else:
            gain_r = (p["entry"] - p["mark"]) / r_dist
            hedef_sl = min(p["entry"] * 0.999, p["mark"] + trail_mult * r_dist) if gain_r >= BREAKEVEN_R else meta["sl"]
            better = hedef_sl < meta["sl"] * 0.998 and hedef_sl > p["mark"]
        if better and not dry_run:
            try:
                no = client.place_stop(p["symbol"], p["yon"], p["qty"], hedef_sl, "STOP_MARKET")
                nid = str(no.get("orderId", ""))
                if nid:
                    client.cancel_order(p["symbol"], meta.get("sl_id"))
                    meta["sl"] = float(client.fmt_price(p["symbol"], hedef_sl))
                    meta["sl_id"] = nid
                    lg.info(f"[IZ SUREN] {k} SL -> {meta['sl']}")
            except Exception as e:
                lg.warning(f"[IZ SUREN HATA] {k}: {e}")

    save_state(st)
    headlines = fetch_news()

    core_count = sum(1 for m in st["bot_positions"].values() if m.get("slot") != "runner")
    runner_count = sum(1 for m in st["bot_positions"].values() if m.get("slot") == "runner")

    if gunluk_kilit or (core_count >= MAX_ACIK_POZISYON and runner_count >= MAX_RUNNER_POZISYON):
        gerekce = f"Gunluk kilit={gunluk_kilit} (%{pnl_pct:.2f}) veya tum slotlar dolu (ana={core_count}/{MAX_ACIK_POZISYON}, firsat={runner_count}/{MAX_RUNNER_POZISYON})."
        write_decision(dry_run, equity, pnl_pct, "BEKLE", None, None, None, None, None, 2, "yok", gerekce, [], "BEKLE", {}, len(headlines))
        lg.info(f"KARAR [{'DRY_RUN' if dry_run else 'DEMO_CANLI'}]: BEKLE | {gerekce}")
        return

    core_syms, runner_items = client.scan_tickers(15)
    btc_1h_chg = 0.0
    try:
        bc1 = client.get_klines("BTC-USDT", "1h", 3)
        if len(bc1) >= 2 and bc1[-2]["o"] > 0:
            btc_1h_chg = (bc1[-1]["c"] - bc1[-2]["o"]) / bc1[-2]["o"] * 100.0
    except Exception:
        pass
    signals = []
    fiyatlar = {}

    if core_count < MAX_ACIK_POZISYON:
        for sym in core_syms:
            if sym in st["cooldowns"]:
                continue
            try:
                sig, pr = evaluate_coin(client, sym)
                if pr > 0:
                    fiyatlar[sym] = pr
                if sig:
                    signals.append(sig)
            except Exception as e:
                lg.warning(f"Tarama hatasi ({sym}): {e}")
            time.sleep(0.2)

    if runner_count < MAX_RUNNER_POZISYON:
        for sym, chg_24h in runner_items:
            if sym in st["cooldowns"]:
                continue
            try:
                sig, pr = evaluate_runner(client, sym, chg_24h)
                if pr > 0:
                    fiyatlar[sym] = pr
                if sig:
                    signals.append(sig)
            except Exception as e:
                lg.warning(f"Runner tarama hatasi ({sym}): {e}")
            time.sleep(0.15)

    if not signals:
        gerekce = f"Ana {len(core_syms)} + firsat cebi {len(runner_items)} coin tarandi; kurulum olusmadi."
        write_decision(dry_run, equity, pnl_pct, "BEKLE", None, None, None, None, None, 2, "yok", gerekce, [], "BEKLE", fiyatlar, len(headlines))
        lg.info(f"KARAR [{'DRY_RUN' if dry_run else 'DEMO_CANLI'}]: BEKLE | coin=None | Sonuc: BEKLE | Gerekce: {gerekce}")
        return

    signals.sort(key=lambda x: x["skor"], reverse=True)
    total_notional = sum(p["notional"] for p in ex_pos)
    opened = False

    for sig in signals:
        is_runner = sig["slot"] == "runner"
        if is_runner and runner_count >= MAX_RUNNER_POZISYON:
            continue
        if not is_runner and core_count >= MAX_ACIK_POZISYON:
            continue

        k = f"{sig['symbol']}:{sig['yon']}"
        if k in ex_map or sig["symbol"] in st["cooldowns"]:
            continue
        if sig["symbol"] != "BTC-USDT":
            if sig["yon"] == "SHORT" and btc_1h_chg >= 1.2:
                lg.info(f"BTC ters akinti (+%{btc_1h_chg:.2f}): {k} atlandi.")
                continue
            if sig["yon"] == "LONG" and btc_1h_chg <= -1.2:
                lg.info(f"BTC ters akinti (%{btc_1h_chg:.2f}): {k} atlandi.")
                continue

        demo_price = client.get_demo_mark_price(sig["symbol"]) or sig["fiyat"]
        sl_dist = sig["sl_dist"]
        sl_price = (demo_price - sl_dist) if sig["yon"] == "LONG" else (demo_price + sl_dist)
        stop_pct = abs(demo_price - sl_price) / demo_price
        if stop_pct > MAX_STOP_YUZDE or stop_pct < 0.004:
            lg.info(f"Atlandi ({k}): stop mesafesi sinir disi (%{stop_pct*100:.2f})")
            continue

        veto, neden = gemini_news_veto(cfg["gk"], cfg["gm"], sig, headlines)
        if veto:
            write_decision(dry_run, equity, pnl_pct, "BEKLE", sig["symbol"], sig["yon"], None, None, None, 2, sig["kurulum"], f"Gemini haber vetosu: {neden}", headlines[:3], f"VETO: {neden}", fiyatlar, len(headlines))
            lg.info(f"KARAR [{'DRY_RUN' if dry_run else 'DEMO_CANLI'}]: VETO | coin={sig['symbol']} yon={sig['yon']} | {neden}")
            continue

        tp_price = ((demo_price + sl_dist * sig["tp_mult"]) if sig["yon"] == "LONG" else (demo_price - sl_dist * sig["tp_mult"])) if sig["tp_mult"] > 0 else None
        risk_pct = RUNNER_RISK_YUZDE if is_runner else ISLEM_BASI_RISK_YUZDE
        risk_usdt = equity * (risk_pct / 100.0)
        max_cap = (equity * RUNNER_MAX_KASA_ORANI) if is_runner else (equity * 0.9)
        notional = min(risk_usdt / stop_pct, max_cap, max(0.0, equity * PORTFOY_KALDIRAC_TAVAN - total_notional))

        c_info = client.contracts[sig["symbol"]]
        if notional < c_info["tradeMinUSDT"]:
            continue
        qty = float(client.fmt_qty(sig["symbol"], notional / demo_price))
        if qty < c_info["tradeMinQuantity"]:
            continue

        lev = min(2 if is_runner else 3, cfg["max_lev"])
        sl_fmt = float(client.fmt_price(sig["symbol"], sl_price))
        tp_fmt = float(client.fmt_price(sig["symbol"], tp_price)) if tp_price else None

        if dry_run:
            sonuc = f"DRY_RUN: {k} ({sig['kurulum']}) qty={qty} {lev}x SL={sl_fmt} TP={tp_fmt or 'IZ_SUREN'}"
            write_decision(dry_run, equity, pnl_pct, "AC", sig["symbol"], sig["yon"], lev, sl_fmt, tp_fmt, 4, sig["kurulum"], f"Matematiksel sinyal ({sig['kurulum']}) + Haber: {neden}", [], sonuc, fiyatlar, len(headlines))
            lg.info(f"KARAR [DRY_RUN]: AC | {sonuc}")
            opened = True
            break

        try:
            client.set_isolated_and_leverage(sig["symbol"], sig["yon"], lev)
            ord_res = client.place_market(sig["symbol"], sig["yon"], qty, close=False)
            if not ord_res.get("orderId"):
                raise RuntimeError("Piyasa emri orderId dondurmedi.")
            time.sleep(0.6)
            live_pos = next((x for x in client.get_positions() if x["symbol"] == sig["symbol"] and x["yon"] == sig["yon"]), None)
            if live_pos and live_pos["qty"] > 0:
                qty = live_pos["qty"]
            try:
                sl_res = client.place_stop(sig["symbol"], sig["yon"], qty, sl_price, "STOP_MARKET")
                sl_id = str(sl_res.get("orderId", ""))
                if not sl_id:
                    raise RuntimeError("SL orderId bos.")
            except Exception as sl_err:
                client.place_market(sig["symbol"], sig["yon"], qty, close=True)
                st["cooldowns"][sig["symbol"]] = time.time()
                save_state(st)
                sonuc = f"ACIL_KAPATILDI: SL konamadi ({sl_err})"
                write_decision(dry_run, equity, pnl_pct, "AC", sig["symbol"], sig["yon"], lev, sl_fmt, tp_fmt, 4, sig["kurulum"], f"SL konamadigi icin acil kapatildi: {sl_err}", [], sonuc, fiyatlar, len(headlines))
                lg.error(f"KARAR [DEMO_CANLI]: {sonuc}")
                continue

            tp_id = ""
            if tp_price:
                try:
                    tp_res = client.place_stop(sig["symbol"], sig["yon"], qty, tp_price, "TAKE_PROFIT_MARKET")
                    tp_id = str(tp_res.get("orderId", ""))
                except Exception:
                    pass

            st["bot_positions"][k] = {
                "symbol": sig["symbol"], "yon": sig["yon"], "qty": qty, "kurulum": sig["kurulum"],
                "slot": sig["slot"], "sl": sl_fmt, "sl_id": sl_id, "tp_id": tp_id, "r_dist": sl_dist,
                "open_ts": time.time(), "partial_done": False,
            }
            save_state(st)
            sonuc = f"ACILDI: {k} ({sig['kurulum']}) qty={qty} {lev}x SL_ID={sl_id} TP_ID={tp_id or 'IZ_SUREN'}"
            write_decision(dry_run, equity, pnl_pct, "AC", sig["symbol"], sig["yon"], lev, sl_fmt, tp_fmt, 4, sig["kurulum"], f"Matematiksel sinyal ({sig['kurulum']}) + Haber onayi: {neden}", [], sonuc, fiyatlar, len(headlines))
            lg.info(f"KARAR [DEMO_CANLI]: AC | coin={sig['symbol']} yon={sig['yon']} lev={lev} SL={sl_fmt} TP={tp_fmt} | {sonuc}")
            opened = True
            break
        except Exception as e:
            lg.error(f"Emir hatasi ({k}): {e}")

    if not opened:
        gerekce = "Sinyal adaylari filtre veya pozisyon siniri nedeniyle acilmadi."
        write_decision(dry_run, equity, pnl_pct, "BEKLE", None, None, None, None, None, 2, "yok", gerekce, [], "BEKLE", fiyatlar, len(headlines))
        lg.info(f"KARAR [{'DRY_RUN' if dry_run else 'DEMO_CANLI'}]: BEKLE | {gerekce}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    cfg = load_env()
    lg = setup_logger()
    client = BingXClient(cfg["bk"], cfg["bs"])
    client.init_exchange()
    lg.info(f"Hibrit Bot v2 baslatildi | DEMO={DEMO_TRADE_URL} | Hedge={client.is_hedge} | MaxLev={cfg['max_lev']}x | DryRun={args.dry_run}")

    if args.once:
        run_cycle(client, cfg, lg, args.dry_run)
        return
    def _quick_trail():
        st = load_state()
        if not st.get("bot_positions"):
            return
        ex_pos = client.get_positions()
        ex_map = {f"{x['symbol']}:{x['yon']}": x for x in ex_pos}
        changed = False
        now_ts = time.time()
        for k in list(st["bot_positions"].keys()):
            if k not in ex_map:
                meta = st["bot_positions"].pop(k)
                st.setdefault("cooldowns", {})[meta["symbol"]] = now_ts
                if not args.dry_run:
                    client.cancel_order(meta["symbol"], meta.get("sl_id"))
                    client.cancel_order(meta["symbol"], meta.get("tp_id"))
                lg.info(f"[HIZLI KONTROL] Kapanan pozisyon temizlendi: {k} | EnYuksek={meta.get('en_yuksek')} EnDusuk={meta.get('en_dusuk')} EnIyiR={meta.get('en_iyi_r')} EnKotuR={meta.get('en_kotu_r')}")
                changed = True
        for k, meta in list(st["bot_positions"].items()):
            pos = ex_map[k]
            r_dist = meta.get("r_dist", 0)
            if r_dist <= 0:
                continue
            gr = ((pos["mark"] - pos["entry"]) / r_dist) if pos["yon"] == "LONG" else ((pos["entry"] - pos["mark"]) / r_dist)
            age_h = (now_ts - float(meta.get("open_ts") or now_ts)) / 3600.0
            mk = pos["mark"]
            if mk > 0:
                prev_hi, prev_lo = meta.get("en_yuksek"), meta.get("en_dusuk")
                meta["en_yuksek"] = mk if prev_hi is None else max(prev_hi, mk)
                meta["en_dusuk"] = mk if prev_lo is None else min(prev_lo, mk)
                meta["en_iyi_r"] = round(gr if meta.get("en_iyi_r") is None else max(meta["en_iyi_r"], gr), 2)
                meta["en_kotu_r"] = round(gr if meta.get("en_kotu_r") is None else min(meta["en_kotu_r"], gr), 2)
                if meta["en_yuksek"] != prev_hi or meta["en_dusuk"] != prev_lo:
                    changed = True

            # A) 24 saat zaman stopu (olu pozisyon temizligi)
            if age_h >= 24.0 and gr < 0.3 and not args.dry_run:
                try:
                    client.place_market(pos["symbol"], pos["yon"], pos["qty"], close=True)
                    client.cancel_order(pos["symbol"], meta.get("sl_id"))
                    client.cancel_order(pos["symbol"], meta.get("tp_id"))
                    st["bot_positions"].pop(k, None)
                    st.setdefault("cooldowns", {})[pos["symbol"]] = now_ts
                    lg.info(f"[ZAMAN STOPU] {k} 24 saatte ilerlemedi (R={gr:.2f}), kapatildi.")
                    changed = True
                    continue
                except Exception as e:
                    lg.warning(f"[ZAMAN STOPU HATA] {k}: {e}")

            # B) +1.0R'de %50 kismi kar al + stopu girise cek + kalanini serbest kosucu yap
            if gr >= 1.0 and not meta.get("partial_done") and not args.dry_run:
                half_qty = float(client.fmt_qty(pos["symbol"], pos["qty"] * 0.5))
                min_q = client.contracts.get(pos["symbol"], {}).get("tradeMinQuantity", 0.001)
                if half_qty >= min_q and (pos["qty"] - half_qty) >= min_q:
                    try:
                        client.place_market(pos["symbol"], pos["yon"], half_qty, close=True)
                        rem_qty = float(client.fmt_qty(pos["symbol"], pos["qty"] - half_qty))
                        be_sl = (pos["entry"] * 1.001) if pos["yon"] == "LONG" else (pos["entry"] * 0.999)
                        no = client.place_stop(pos["symbol"], pos["yon"], rem_qty, be_sl, "STOP_MARKET")
                        nid = str(no.get("orderId", ""))
                        if nid:
                            client.cancel_order(pos["symbol"], meta.get("sl_id"))
                            client.cancel_order(pos["symbol"], meta.get("tp_id"))
                            meta["sl_id"] = nid
                            meta["tp_id"] = ""
                            meta["sl"] = float(client.fmt_price(pos["symbol"], be_sl))
                            meta["qty"] = rem_qty
                            meta["partial_done"] = True
                            pos["qty"] = rem_qty
                            lg.info(f"[KISMI KAR %50] {k} (+{gr:.2f}R) yarisi kapatildi, SL girise cekildi -> {meta['sl']}")
                            changed = True
                    except Exception as e:
                        lg.warning(f"[KISMI KAR HATA] {k}: {e}")

            # C) Kademeli iz suren stop (+0.6R'de risk yarilanir, +1.0R'de breakeven, +1.5R'de tam iz suren)
            tm = 1.5 if meta.get("slot") == "runner" else 1.2
            if pos["yon"] == "LONG":
                if gr >= BREAKEVEN_R:
                    hsl = max(pos["entry"] * 1.001, pos["mark"] - tm * r_dist)
                elif gr >= 1.0:
                    hsl = pos["entry"] * 1.001
                elif gr >= 0.6:
                    hsl = pos["entry"] - 0.4 * r_dist
                else:
                    hsl = meta["sl"]
                ok = hsl > meta["sl"] * 1.002 and hsl < pos["mark"]
            else:
                if gr >= BREAKEVEN_R:
                    hsl = min(pos["entry"] * 0.999, pos["mark"] + tm * r_dist)
                elif gr >= 1.0:
                    hsl = pos["entry"] * 0.999
                elif gr >= 0.6:
                    hsl = pos["entry"] + 0.4 * r_dist
                else:
                    hsl = meta["sl"]
                ok = hsl < meta["sl"] * 0.998 and hsl > pos["mark"]

            if ok and not args.dry_run:
                try:
                    no = client.place_stop(pos["symbol"], pos["yon"], pos["qty"], hsl, "STOP_MARKET")
                    nid = str(no.get("orderId", ""))
                    if nid:
                        client.cancel_order(pos["symbol"], meta.get("sl_id"))
                        meta["sl"] = float(client.fmt_price(pos["symbol"], hsl))
                        meta["sl_id"] = nid
                        lg.info(f"[HIZLI IZ SUREN] {k} (+{gr:.2f}R) SL -> {meta['sl']}")
                        changed = True
                except Exception as e:
                    lg.warning(f"[HIZLI IZ SUREN HATA] {k}: {e}")
        if changed:
            save_state(st)

    while True:
        try:
            run_cycle(client, cfg, lg, args.dry_run)
        except Exception as e:
            lg.error(f"Dongu hatasi: {e}")
        for _ in range(ANALIZ_ARALIGI_SN // 120):
            time.sleep(120)
            try:
                _quick_trail()
            except Exception as e:
                lg.warning(f"Hizli kontrol hatasi: {e}")
        rem = ANALIZ_ARALIGI_SN % 120
        if rem > 0:
            time.sleep(rem)


if __name__ == "__main__":
    main()
