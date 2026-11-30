import math
import urllib.request
import xml.etree.ElementTree as ET
from config import RSS_FEEDS


def _ema_series(values: list, period: int) -> list:
    if len(values) < period:
        return []
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    out = [ema]
    for v in values[period:]:
        ema = v * k + ema * (1.0 - k)
        out.append(ema)
    return out


def _rsi(closes: list, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def _atr(candles: list, period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def _macd(closes: list) -> dict:
    if len(closes) < 35:
        return {"macd": 0.0, "signal": 0.0, "hist": 0.0}
    e12 = _ema_series(closes, 12)
    e26 = _ema_series(closes, 26)
    offset = len(e12) - len(e26)
    macd_line = [e12[i + offset] - e26[i] for i in range(len(e26))]
    sig_line = _ema_series(macd_line, 9)
    if not sig_line:
        return {"macd": 0.0, "signal": 0.0, "hist": 0.0}
    m = macd_line[-1]
    s = sig_line[-1]
    return {"macd": round(m, 6), "signal": round(s, 6), "hist": round(m - s, 6)}


def _bollinger(closes: list, period: int = 20) -> dict:
    if len(closes) < period:
        return {"ust": 0.0, "orta": 0.0, "alt": 0.0}
    win = closes[-period:]
    mid = sum(win) / period
    var = sum((x - mid) ** 2 for x in win) / period
    std = math.sqrt(var)
    return {"ust": round(mid + 2 * std, 6), "orta": round(mid, 6), "alt": round(mid - 2 * std, 6)}


def analyze_symbol(client, symbol: str) -> dict:
    c4h = client.get_klines(symbol, "4h", 210)
    c1h = client.get_klines(symbol, "1h", 120)
    c15m = client.get_klines(symbol, "15m", 60)
    ticker = client.get_ticker(symbol)
    funding = client.get_funding(symbol)

    cl4 = [c["close"] for c in c4h]
    cl1 = [c["close"] for c in c1h]
    cl15 = [c["close"] for c in c15m]

    e20_4h = _ema_series(cl4, 20)[-1] if len(cl4) >= 20 else cl4[-1]
    e50_4h = _ema_series(cl4, 50)[-1] if len(cl4) >= 50 else cl4[-1]
    e200_4h = _ema_series(cl4, 200)[-1] if len(cl4) >= 200 else cl4[-1]

    e9_15m = _ema_series(cl15, 9)[-1] if len(cl15) >= 9 else cl15[-1]
    e21_15m = _ema_series(cl15, 21)[-1] if len(cl15) >= 21 else cl15[-1]

    # son mum henuz kapanmadi (saat basinda hacmi ~0): oran son KAPANMIS mumla hesaplanir (Gemini tespiti, 28 Kasim)
    vols_1h = [c["volume"] for c in c1h[-22:-2]]
    avg_vol_1h = (sum(vols_1h) / len(vols_1h)) if vols_1h else 1.0
    vol_ratio_1h = round(c1h[-2]["volume"] / avg_vol_1h, 2) if avg_vol_1h > 0 and len(c1h) >= 2 else 1.0

    son_6_15m = [
        {
            "o": c["open"],
            "h": c["high"],
            "l": c["low"],
            "c": c["close"],
            "v": round(c["volume"], 2),
        }
        for c in c15m[-6:]
    ]

    fiyat = ticker["lastPrice"] or cl15[-1]
    atr15 = _atr(c15m, 14)
    atr4h = _atr(c4h, 14)

    return {
        "symbol": symbol,
        "fiyat": fiyat,
        "markPrice": funding["markPrice"] or fiyat,
        "degisim_24s_yuzde": ticker["priceChangePercent"],
        "yuksek_24s": ticker["highPrice"],
        "dusuk_24s": ticker["lowPrice"],
        "fonlama_orani": funding["lastFundingRate"],
        "tf_4h": {
            "ema20": round(e20_4h, 6),
            "ema50": round(e50_4h, 6),
            "ema200": round(e200_4h, 6),
            "rsi14": _rsi(cl4, 14),
            "atr14": round(atr4h, 6),
            "son_20_yuksek": max(c["high"] for c in c4h[-20:]),
            "son_20_dusuk": min(c["low"] for c in c4h[-20:]),
        },
        "tf_1h": {
            "rsi14": _rsi(cl1, 14),
            "macd": _macd(cl1),
            "bollinger": _bollinger(cl1, 20),
            "hacim_orani": vol_ratio_1h,
        },
        "tf_15m": {
            "ema9": round(e9_15m, 6),
            "ema21": round(e21_15m, 6),
            "rsi14": _rsi(cl15, 14),
            "atr14": round(atr15, 6),
            "atr_yuzde": round((atr15 / fiyat) * 100, 3) if fiyat > 0 else 0.0,
            "son_6_mum": son_6_15m,
        },
    }


def fetch_crypto_news(max_items: int = 12) -> list:
    news = []
    for source_name, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "gemibot/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
            count = 0
            for item in root.iter("item"):
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    news.append({"kaynak": source_name, "baslik": title[:180], "tarih": pub[:40]})
                    count += 1
                if count >= 3:
                    break
        except Exception:
            continue
    return news[:max_items]
