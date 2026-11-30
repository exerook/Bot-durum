#!/usr/bin/env python3
"""Hibrit Bot v5.4 (B+A+T+P+M+F Fibonacci) — Tum BingX Paralel Tarama + B/A/T/P + Gemini Haber/Rejim (DEMO ONLY)"""
import hashlib, hmac, json, logging, math, os, re, threading, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

ENV_PATH, BASE_DIR = "/opt/tradingbot/.env", "/opt/gemibot"
STATE_FILE, RADAR_FILE = os.path.join(BASE_DIR, "state.json"), os.path.join(BASE_DIR, "radar.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
BOT_LOG, DECISIONS_LOG = os.path.join(LOG_DIR, "bot.log"), os.path.join(LOG_DIR, "decisions.jsonl")
PUBLIC_BASE, DEMO_BASE = "https://open-api.bingx.com", "https://open-api-vst.bingx.com"

RISK_MAP = {"B": 0.015, "A": 0.006, "T": 0.005, "P": 0.004, "M": 0.020, "F": 0.008}
MAX_TOTAL_SLOTS, MAX_SAME_SIDE, MAX_PORTFOLIO_RISK, DAILY_LOSS_LIMIT = 5, 3, 0.060, 0.02
TOP_COINS, SCAN_INTERVAL, TRAIL_INTERVAL, GEMINI_INTERVAL, COOLDOWN_SEC, FRESH_MAX_SEC = 500, 900, 120, 6*3600, 4*3600, 25*60
EXCLUDED = {"USDC-USDT", "FDUSD-USDT", "TUSD-USDT", "USDE-USDT", "DAI-USDT", "PAXG-USDT", "XAUT-USDT"}

os.makedirs(LOG_DIR, exist_ok=True)
log = logging.getLogger("hibrit_v5")
log.setLevel(logging.INFO)
if not log.handlers:
    _fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    _fh = logging.FileHandler(BOT_LOG, encoding="utf-8"); _fh.setFormatter(_fmt)
    _sh = logging.StreamHandler(); _sh.setFormatter(_fmt)
    log.addHandler(_fh); log.addHandler(_sh)
log.propagate = False

def load_env(path):
    env = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line: continue
                k, v = line.split("=", 1); env[k.strip()] = v.strip().strip('"').strip("'")
    return env

ENV = load_env(ENV_PATH)
API_KEY, API_SECRET = ENV.get("BINGX_API_KEY", ""), ENV.get("BINGX_API_SECRET", "")
GEMINI_API_KEY = ENV.get("GEMINI_API_KEY", "")
MAX_KALDIRAC = min(5, max(1, int(float(ENV.get("MAX_KALDIRAC", "5")))))
BOT_LEV = min(3, MAX_KALDIRAC)

def utc_iso(): return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def utc_day(): return datetime.now(timezone.utc).strftime("%Y-%m-%d")
def save_json_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f: s = json.load(f)
            if isinstance(s, dict):
                s.setdefault("positions", {}); s.setdefault("cooldown", {})
                s.setdefault("recent_r", []); s.setdefault("bot_day_realized", 0.0); s.setdefault("gemini_plan", {})
                return s
        except Exception: pass
    return {"positions": {}, "cooldown": {}, "recent_r": [], "bot_day_realized": 0.0, "gemini_plan": {}}

def save_state(state): save_json_atomic(STATE_FILE, state)

def log_decision(karar, coin=None, yon=None, setup=None, gerekce="", extra=None):
    rec = {"zaman": utc_iso(), "mod": "DEMO_CANLI", "karar": karar, "coin": coin, "yon": yon, "kurulum": setup, "gerekce": gerekce}
    if extra: rec.update(extra)
    with open(DECISIONS_LOG, "a", encoding="utf-8") as f: f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    log.info("KARAR [DEMO_CANLI]: %s | coin=%s | Sonuc: %s | Gerekce: %s", karar, coin, setup or karar, gerekce)

def _http_req(base, method, path, params=None, signed=False, retries=3):
    params = dict(params or {})
    for attempt in range(retries):
        p = dict(params)
        if signed:
            p["timestamp"] = str(int(time.time()*1000))
            qs = "&".join(f"{k}={urllib.parse.quote(str(v), safe='')}" for k, v in sorted(p.items()))
            sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
            url, headers = f"{base}{path}?{qs}&signature={sig}", {"X-BX-APIKEY": API_KEY, "User-Agent": "gemibot-v52"}
        else:
            qs = urllib.parse.urlencode(p)
            url, headers = (f"{base}{path}?{qs}" if qs else f"{base}{path}"), {"User-Agent": "gemibot-v52"}
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=headers), timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if data.get("code", 0) in (100410, 100421) and attempt < retries - 1:
                time.sleep(1.5*(attempt+1)); continue
            return data
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1.5*(attempt+1)); continue
            log.warning("HTTP %s (%s): %s", e.code, path, e.reason); return None
        except Exception as e:
            if attempt < retries - 1: time.sleep(1.0); continue
            log.warning("Baglanti hatasi (%s): %s", path, type(e).__name__); return None
    return None

def get_contracts():
    d = _http_req(PUBLIC_BASE, "GET", "/openApi/swap/v2/quote/contracts")
    if not d or d.get("code") != 0 or not isinstance(d.get("data"), list): return {}
    return {c["symbol"]: c for c in d["data"] if c.get("symbol", "").endswith("-USDT")}

def get_tickers(contracts):
    d = _http_req(PUBLIC_BASE, "GET", "/openApi/swap/v2/quote/ticker")
    if not d or d.get("code") != 0 or not isinstance(d.get("data"), list): return [], {}
    ranked, tmap = [], {}
    for t in d["data"]:
        sym = t.get("symbol", "")
        if sym not in contracts or sym in EXCLUDED: continue
        try:
            qv = float(t.get("quoteVolume", 0) or 0); lp = float(t.get("lastPrice", 0) or 0); cp = float(t.get("priceChangePercent", 0) or 0)
        except Exception: continue
        if qv >= 100_000 and lp > 0:
            ranked.append((qv, sym)); tmap[sym] = {"price": lp, "chg24": cp, "qvol": qv}
    ranked.sort(reverse=True)
    return [sym for _, sym in ranked], tmap

_KCACHE, _KLOCK = {}, threading.Lock()
def get_klines(sym, interval, limit=250):
    bucket = int(time.time() // (86400 if interval == "1d" else 14400)) if interval in ("1d", "4h") else 0
    ck = (sym, interval, limit, bucket)
    if bucket:
        with _KLOCK:
            if ck in _KCACHE: return _KCACHE[ck]
    d = _http_req(PUBLIC_BASE, "GET", "/openApi/swap/v3/quote/klines", {"symbol": sym, "interval": interval, "limit": limit})
    if not d or d.get("code") != 0 or not isinstance(d.get("data"), list): return []
    rows = []
    for k in d["data"]:
        try:
            rows.append((int(k["time"]), float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"]), float(k.get("volume", 0))) if isinstance(k, dict)
                        else (int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])))
        except Exception: continue
    rows.sort(key=lambda x: x[0])
    res = rows[:-1] if len(rows) > 2 else rows
    if bucket and res:
        with _KLOCK:
            if len(_KCACHE) > 1200: _KCACHE.clear()
            _KCACHE[ck] = res
    return res

def get_balance():
    d = _http_req(DEMO_BASE, "GET", "/openApi/swap/v2/user/balance", signed=True)
    if not d or d.get("code") != 0: return None
    bal = d.get("data", {}).get("balance", {})
    try: return float(bal.get("equity", 0)), float(bal.get("availableMargin", 0))
    except Exception: return None

def get_positions():
    d = _http_req(DEMO_BASE, "GET", "/openApi/swap/v2/user/positions", signed=True)
    if not d or d.get("code") != 0 or not isinstance(d.get("data"), list): return None
    return [p for p in d["data"] if abs(float(p.get("positionAmt", 0) or 0)) > 0]

def get_open_orders(sym=None):
    d = _http_req(DEMO_BASE, "GET", "/openApi/swap/v2/trade/openOrders", {"symbol": sym} if sym else {}, signed=True)
    if not d or d.get("code") != 0: return []
    return d.get("data", {}).get("orders", []) or []

def cancel_order(sym, oid): return _http_req(DEMO_BASE, "DELETE", "/openApi/swap/v2/trade/order", {"symbol": sym, "orderId": str(oid)}, signed=True)
def set_leverage(sym, side, lev): return _http_req(DEMO_BASE, "POST", "/openApi/swap/v2/trade/leverage", {"symbol": sym, "side": side, "leverage": str(lev)}, signed=True)
def round_step(val, step): return math.floor(val / step) * step if step > 0 else val
def fmt_num(val, prec): return f"{val:.{max(0, int(prec))}f}"
def place_order(params): return _http_req(DEMO_BASE, "POST", "/openApi/swap/v2/trade/order", params, signed=True)
def emergency_close(sym, pos_side, qty_str): return place_order({"symbol": sym, "side": "SELL" if pos_side == "LONG" else "BUY", "positionSide": pos_side, "type": "MARKET", "quantity": qty_str})

def replace_sl(sym, pos_side, qty_str, new_sl_str):
    old_ids = [o.get("orderId") for o in get_open_orders(sym) if o.get("positionSide") == pos_side and "STOP" in str(o.get("type", ""))]
    res = place_order({"symbol": sym, "side": "SELL" if pos_side == "LONG" else "BUY", "positionSide": pos_side, "type": "STOP_MARKET", "quantity": qty_str, "stopPrice": new_sl_str, "workingType": "MARK_PRICE"})
    if not (res and res.get("code") == 0): return False
    new_id = str((res.get("data", {}).get("order") or res.get("data") or {}).get("orderId", ""))
    for oid in old_ids:
        if oid and str(oid) != new_id: cancel_order(sym, oid)
    return True

def ema_list(vals, n):
    out = [vals[0]]*len(vals); k = 2.0/(n+1.0); e = vals[0]
    for i in range(1, len(vals)): e = vals[i]*k + e*(1.0-k); out[i] = e
    return out

def rsi_last(vals, n=14):
    if len(vals) <= n: return 50.0
    ag = al = 0.0
    for i in range(1, n+1):
        d = vals[i]-vals[i-1]
        if d > 0: ag += d
        else: al -= d
    ag /= n; al /= n
    for i in range(n+1, len(vals)):
        d = vals[i]-vals[i-1]
        ag = (ag*(n-1) + (d if d > 0 else 0.0))/n; al = (al*(n-1) + (-d if d < 0 else 0.0))/n
    return 100.0 if al == 0 else 100.0 - 100.0/(1.0 + ag/al)

def atr_list(h, l, c, n=14):
    L = len(c)
    tr = [h[0]-l[0]] + [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, L)]
    out = [0.0]*L; s = sum(tr[:n])/max(1, min(n, L))
    for i in range(min(n, L)): out[i] = s
    for i in range(n, L): s = (s*(n-1)+tr[i])/n; out[i] = s
    return out

def adx_last(h, l, c, n=14):
    L = len(c)
    if L <= n*2 + 2: return 0.0
    tr, pdm, mdm = [0.0]*L, [0.0]*L, [0.0]*L
    for i in range(1, L):
        tr[i] = max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1]))
        up, dn = h[i]-h[i-1], l[i-1]-l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0; mdm[i] = dn if (dn > up and dn > 0) else 0.0
    atr_s, sp, sm = sum(tr[1:n+1]), sum(pdm[1:n+1]), sum(mdm[1:n+1])
    dx = [0.0]*L
    for i in range(n, L):
        if i > n: atr_s = atr_s - atr_s/n + tr[i]; sp = sp - sp/n + pdm[i]; sm = sm - sm/n + mdm[i]
        if atr_s > 0:
            pdi, mdi = 100.0*sp/atr_s, 100.0*sm/atr_s
            dx[i] = 100.0*abs(pdi-mdi)/(pdi+mdi) if (pdi+mdi) > 0 else 0.0
    adx = sum(dx[n:2*n])/n
    for i in range(2*n, L): adx = (adx*(n-1)+dx[i])/n
    return adx

def fetch_crypto_news(limit=8):
    url = "https://news.google.com/rss/search?q=bitcoin+OR+crypto+OR+fed+rate+when:1d&hl=en-US&gl=US&ceid=US:en"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp: xml_data = resp.read()
        root = ET.fromstring(xml_data)
        return [item.findtext("title").strip() for item in root.findall(".//item")[:limit] if item.findtext("title")]
    except Exception as e:
        log.warning("Haber RSS okunamadi: %s", type(e).__name__); return []

def get_btc_context(tmap):
    k1d = get_klines("BTC-USDT", "1d", 80); k4h = get_klines("BTC-USDT", "4h", 80)
    tr1d = 0; adx4 = 0.0; btc_chg = tmap.get("BTC-USDT", {}).get("chg24", 0.0)
    if len(k1d) >= 55:
        c = [x[4] for x in k1d]; e20, e50 = ema_list(c, 20)[-1], ema_list(c, 50)[-1]
        tr1d = 1 if (c[-1] > e50 and e20 > e50) else (-1 if (c[-1] < e50 and e20 < e50) else 0)
    if len(k4h) >= 40: adx4 = adx_last([x[2] for x in k4h], [x[3] for x in k4h], [x[4] for x in k4h], 14)
    greens = sum(1 for v in list(tmap.values())[:30] if v["chg24"] > 0)
    return tr1d, round(adx4, 1), round(btc_chg, 2), greens

def update_gemini_plan(state, tmap):
    now = time.time(); gp = state.get("gemini_plan") or {}
    if gp and (now - float(gp.get("ts") or 0)) < GEMINI_INTERVAL and gp.get("news") is not None: return gp
    tr1d, adx4, btc_chg, greens = get_btc_context(tmap); news = fetch_crypto_news(8)
    btc_ctx = {"tr1d": tr1d, "adx4": adx4, "btc_chg": btc_chg, "greens": greens}
    default_dir = "LONG" if tr1d == 1 else ("SHORT" if tr1d == -1 else "BOTH")
    fallback = {"ts": now - GEMINI_INTERVAL + 900, "aktif_stratejiler": ["B", "A", "M"], "izinli_yon": default_dir,
                "risk_carpani": 1.0, "gerekce": f"Varsayilan plan (BTC1d={tr1d}, ADX4h={adx4})", "kaynak": "fallback", "news": news, "btc_ctx": btc_ctx}
    if not GEMINI_API_KEY: state["gemini_plan"] = fallback; save_state(state); return fallback
    prompt = (
        "Sen profesyonel bir kripto vadeli islem portfoy yoneticisisin. Bugunku piyasa ozeti ve haber basliklarina bakarak strateji sec.\n"
        f"Piyasa: BTC_1d_trend={tr1d} (1=yukselis,-1=dusus,0=notr), BTC_24s={btc_chg:+.2f}%, BTC_4h_ADX={adx4}, Top30_yesil={greens}/30.\n"
        f"Son haberler:\n- " + ("\n- ".join(news) if news else "Haber bulunamadi") + "\n\n"
        "Stratejiler: B (4h trend), A (1h kirilim), T (trend geri cekilme), P (parabolik fitil), M (patlayan oynak coinlerde gevsek hizli momentum, buyuk pozisyon, iz suren stop), F (Fibonacci 0.50-0.618 altin oran geri cekilme).\n"
        'SADECE JSON yaz: {"aktif_stratejiler":["B","A"],"izinli_yon":"BOTH","risk_carpani":1.0,"gerekce":"kisa Turkce aciklama"}'
    )
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2}}).encode("utf-8")
    for model in ("gemini-flash-lite-latest", "gemini-3-flash-preview", "gemini-flash-latest", "gemini-3.5-flash-lite", "gemini-3.8-flash"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        try:
            req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as resp: raw = json.loads(resp.read().decode("utf-8", errors="ignore"))
            m = re.search(r"\{.*\}", raw["candidates"][0]["content"]["parts"][0]["text"], re.S)
            if not m: continue
            j = json.loads(m.group(0))
            strats = [s for s in j.get("aktif_stratejiler", []) if s in ("A", "B", "T", "P", "M", "F")]
            yon = str(j.get("izinli_yon", "BOTH")).upper()
            if yon not in ("LONG", "SHORT", "BOTH", "NONE"): yon = default_dir
            rc = max(0.5, min(1.2, float(j.get("risk_carpani", 1.0))))
            ger = str(j.get("gerekce", ""))[:220]
            plan = {"ts": now, "aktif_stratejiler": strats, "izinli_yon": yon, "risk_carpani": rc, "gerekce": ger, "kaynak": model, "news": news, "btc_ctx": btc_ctx}
            state["gemini_plan"] = plan; save_state(state)
            log_decision("GEMINI_PLAN", setup=",".join(strats) or "BEKLE", yon=yon, gerekce=f"[{model}] x{rc:.2f} | {ger}")
            return plan
        except Exception as e:
            log.warning("Gemini plan hatasi (%s): %s", model, type(e).__name__)
    state["gemini_plan"] = fallback; save_state(state); return fallback

def equity_curve_mult(state):
    rr = state.get("recent_r") or []
    return 1.0 if len(rr) < 10 else (0.60 if sum(rr[-10:]) < 0.0 else 1.15)

def is_btc_shock():
    k15 = get_klines("BTC-USDT", "15m", 6)
    if len(k15) >= 2 and k15[-2][4] > 0:
        chg = abs(k15[-1][4] - k15[-2][4]) / k15[-2][4]
        if chg >= 0.03: return True, f"BTC 15m %{chg*100:.2f} sok hareketi"
    return False, ""

def is_fresh(bar_open_ms, tf_sec): return 0 <= (time.time() - (bar_open_ms/1000.0 + tf_sec)) <= FRESH_MAX_SEC

def analyze_coin_full(sym, tinfo, aktif):
    rec = {
        "symbol": sym, "price": tinfo["price"], "chg24": round(tinfo["chg24"], 2), "qvol": round(tinfo["qvol"], 0),
        "tr1d": 0, "tr4h": 0, "adx4": 0.0, "adx1": 0.0, "rsi1": 50.0, "vol_r1": 0.0, "vol_r4": 0.0,
        "b_res": None, "b_sup": None, "a_res": None, "a_sup": None, "e20_4": None, "e50_4": None, "e200_4": None,
        "checks": {"B": "Taranmadi", "A": "Taranmadi", "T": "Taranmadi", "P": f"24s %{tinfo['chg24']:+.1f} (<25%)"},
        "dist_pct": 99.0, "status": "ELENDI", "sig": None,
    }
    k1d = get_klines(sym, "1d", 80); time.sleep(0.02)
    k4 = get_klines(sym, "4h", 230); time.sleep(0.02)
    k1 = get_klines(sym, "1h", 90); time.sleep(0.02)
    tr1d = 0
    if len(k1d) >= 55:
        c1d = [x[4] for x in k1d]; e20d, e50d = ema_list(c1d, 20)[-1], ema_list(c1d, 50)[-1]
        tr1d = 1 if (c1d[-1] > e50d and e20d > e50d) else (-1 if (c1d[-1] < e50d and e20d < e50d) else 0)
    rec["tr1d"] = tr1d; sig = None
    if len(k4) >= 40:
        h4, l4, c4, v4 = [x[2] for x in k4], [x[3] for x in k4], [x[4] for x in k4], [x[5] for x in k4]
        adx4 = adx_last(h4, l4, c4, 14); atr4 = atr_list(h4, l4, c4, 14)[-1]
        v4_ma = sum(v4[-21:-1])/20.0 if len(v4) >= 21 else 0.0
        b_res, b_sup = max(h4[-21:-1]), min(l4[-21:-1])
        rec["adx4"], rec["vol_r4"], rec["b_res"], rec["b_sup"] = round(adx4, 1), (round(v4[-1]/v4_ma, 2) if v4_ma > 0 else 0.0), b_res, b_sup
        if len(k4) >= 205:
            e20_4, e50_4, e200_4 = ema_list(c4, 20)[-1], ema_list(c4, 50)[-1], ema_list(c4, 200)[-1]
            rec["e20_4"], rec["e50_4"], rec["e200_4"] = e20_4, e50_4, e200_4
            rec["tr4h"] = 1 if (c4[-1] > e200_4 and e50_4 > e200_4) else (-1 if (c4[-1] < e200_4 and e50_4 < e200_4) else 0)
        dr = (b_res - tinfo["price"]) / tinfo["price"] * 100.0; ds = (tinfo["price"] - b_sup) / tinfo["price"] * 100.0
        if "B" not in aktif: rec["checks"]["B"] = f"Gemini kapali (Dir {dr:+.1f}% / Des -{ds:.1f}%)"
        elif tr1d == 0: rec["checks"]["B"] = "1g trend notr"
        elif adx4 < 20.0: rec["checks"]["B"] = f"ADX4h {adx4:.1f} < 20"
        elif v4_ma <= 0 or v4[-1] < v4_ma: rec["checks"]["B"] = f"Hacim {rec['vol_r4']:.2f}x < 1.0x"
        elif not is_fresh(k4[-1][0], 14400): rec["checks"]["B"] = f"4s mum taze degil"
        elif tr1d == 1 and c4[-1] > b_res: sig = {"code":"B","setup":"B_4s_trend","side":"LONG","price":c4[-1],"atr":atr4,"adx":round(adx4,1)}; rec["checks"]["B"] = "SINYAL LONG"
        elif tr1d == -1 and c4[-1] < b_sup: sig = {"code":"B","setup":"B_4s_trend","side":"SHORT","price":c4[-1],"atr":atr4,"adx":round(adx4,1)}; rec["checks"]["B"] = "SINYAL SHORT"
        else: rec["checks"]["B"] = f"Kirilim yok (Dir {dr:+.1f}% / Des -{ds:.1f}%)"; rec["dist_pct"] = min(rec["dist_pct"], abs(dr) if tr1d == 1 else abs(ds))
    if len(k1) >= 55 and len(k4) >= 205:
        h1, l1, c1, v1 = [x[2] for x in k1], [x[3] for x in k1], [x[4] for x in k1], [x[5] for x in k1]
        adx1 = adx_last(h1, l1, c1, 14); atr1 = atr_list(h1, l1, c1, 14)[-1]; rv1 = rsi_last(c1, 14)
        v1_ma = sum(v1[-21:-1])/20.0 if len(v1) >= 21 else 0.0
        a_res, a_sup = max(h1[-49:-1]), min(l1[-49:-1])
        rec["adx1"], rec["rsi1"], rec["vol_r1"], rec["a_res"], rec["a_sup"] = round(adx1, 1), round(rv1, 1), (round(v1[-1]/v1_ma, 2) if v1_ma > 0 else 0.0), a_res, a_sup
        dr1 = (a_res - tinfo["price"]) / tinfo["price"] * 100.0; ds1 = (tinfo["price"] - a_sup) / tinfo["price"] * 100.0
        fresh1, trA = is_fresh(k1[-1][0], 3600), rec["tr4h"]
        if "A" not in aktif: rec["checks"]["A"] = f"Gemini kapali (Dir {dr1:+.1f}% / Des -{ds1:.1f}%)"
        elif trA == 0: rec["checks"]["A"] = "4s trend notr"
        elif adx1 < 25.0: rec["checks"]["A"] = f"ADX1h {adx1:.1f} < 25"
        elif v1_ma <= 0 or v1[-1] < v1_ma * 1.2: rec["checks"]["A"] = f"Hacim {rec['vol_r1']:.2f}x < 1.2x"
        elif not fresh1: rec["checks"]["A"] = "1s mum taze degil"
        elif trA == 1 and c1[-1] > a_res:
            if not sig: sig = {"code":"A","setup":"A_1s_kirilim","side":"LONG","price":c1[-1],"atr":atr1,"adx":round(adx1,1)}
            rec["checks"]["A"] = "SINYAL LONG"
        elif trA == -1 and c1[-1] < a_sup:
            if not sig: sig = {"code":"A","setup":"A_1s_kirilim","side":"SHORT","price":c1[-1],"atr":atr1,"adx":round(adx1,1)}
            rec["checks"]["A"] = "SINYAL SHORT"
        else: rec["checks"]["A"] = f"Kirilim yok (Dir {dr1:+.1f}% / Des -{ds1:.1f}%)"; rec["dist_pct"] = min(rec["dist_pct"], abs(dr1) if trA == 1 else abs(ds1))
        e9, e21 = ema_list(c1, 9), ema_list(c1, 21)
        cu, cd = (e9[-1] > e21[-1] and e9[-2] <= e21[-2]), (e9[-1] < e21[-1] and e9[-2] >= e21[-2])
        if "T" not in aktif: rec["checks"]["T"] = f"Gemini kapali (RSI {rv1:.1f})"
        elif v1_ma <= 0 or v1[-1] < v1_ma * 0.85: rec["checks"]["T"] = f"Hacim {rec['vol_r1']:.2f}x < 0.85x"
        elif not fresh1: rec["checks"]["T"] = "1s mum taze degil"
        elif rec["e20_4"] > rec["e50_4"] and 38.0 <= rv1 <= 56.0 and cu:
            if not sig: sig = {"code":"T","setup":"T_trend_geri_cekilme","side":"LONG","price":c1[-1],"atr":atr1,"adx":round(rv1,1)}
            rec["checks"]["T"] = "SINYAL LONG"
        elif rec["e20_4"] < rec["e50_4"] and 44.0 <= rv1 <= 62.0 and cd:
            if not sig: sig = {"code":"T","setup":"T_trend_geri_cekilme","side":"SHORT","price":c1[-1],"atr":atr1,"adx":round(rv1,1)}
            rec["checks"]["T"] = "SINYAL SHORT"
        else: rec["checks"]["T"] = f"Kesisim yok (RSI {rv1:.1f})"
    if abs(tinfo["chg24"]) >= 25.0 and len(k1) >= 20:
        op, hi, lo, cl = k1[-1][1], k1[-1][2], k1[-1][3], k1[-1][4]
        body = abs(cl - op); atr_p = atr_list([x[2] for x in k1], [x[3] for x in k1], [x[4] for x in k1], 14)[-1]
        psig = None; pmsg = f"24s %{tinfo['chg24']:+.1f} fitil yok"
        if body > 0 and atr_p > 0 and is_fresh(k1[-1][0], 3600):
            if tinfo["chg24"] >= 25.0 and cl < op and (hi - max(op, cl)) >= 1.8*body and 0.004 <= (hi - cl)/hi <= 0.045:
                psig = {"code":"P","setup":"P_parabolik_fitil","side":"SHORT","price":cl,"atr":atr_p,"adx":round(tinfo["chg24"],1),"sl_ov":hi*1.005}; pmsg = "SINYAL SHORT"
            elif tinfo["chg24"] <= -25.0 and cl > op and (min(op, cl) - lo) >= 1.8*body and 0.004 <= (cl - lo)/lo <= 0.045:
                psig = {"code":"P","setup":"P_parabolik_fitil","side":"LONG","price":cl,"atr":atr_p,"adx":round(tinfo["chg24"],1),"sl_ov":lo*0.995}; pmsg = "SINYAL LONG"
        rec["checks"]["P"] = pmsg if "P" in aktif else f"Gemini kapali ({pmsg})"
        if "P" in aktif and psig and not sig: sig = psig
    m_msg = f"24s %{tinfo['chg24']:+.1f} (<8%)"
    if len(k1) >= 25 and (abs(tinfo["chg24"]) >= 8.0 or abs(k1[-1][4]-k1[-1][1])/max(k1[-1][1],1e-9) >= 0.02):
        h1m, l1m, c1m, v1m = [x[2] for x in k1], [x[3] for x in k1], [x[4] for x in k1], [x[5] for x in k1]
        adx1m = adx_last(h1m, l1m, c1m, 14); atr1m = atr_list(h1m, l1m, c1m, 14)[-1]
        v1m_ma = sum(v1m[-21:-1])/20.0 if len(v1m) >= 21 else 0.0
        e9m, e21m = ema_list(c1m, 9)[-1], ema_list(c1m, 21)[-1]
        hi12, lo12 = max(h1m[-13:-1]), min(l1m[-13:-1])
        if "M" not in aktif: m_msg = "Gemini kapali"
        elif adx1m < 15.0: m_msg = f"ADX1h {adx1m:.1f} < 15"
        elif v1m_ma <= 0 or v1m[-1] < v1m_ma * 1.1: m_msg = f"Hacim {(v1m[-1]/v1m_ma if v1m_ma>0 else 0):.2f}x < 1.1x"
        elif not is_fresh(k1[-1][0], 3600): m_msg = "1s mum taze degil"
        elif e9m > e21m and c1m[-1] > hi12 and c1m[-1] > k1[-1][1]:
            if not sig: sig = {"code":"M","setup":"M_patlama_oynak","side":"LONG","price":c1m[-1],"atr":atr1m,"adx":round(adx1m,1)}
            m_msg = "SINYAL LONG"
        elif e9m < e21m and c1m[-1] < lo12 and c1m[-1] < k1[-1][1]:
            if not sig: sig = {"code":"M","setup":"M_patlama_oynak","side":"SHORT","price":c1m[-1],"atr":atr1m,"adx":round(adx1m,1)}
            m_msg = "SINYAL SHORT"
        else: m_msg = f"12m kirilim yok (EMA {'UST' if e9m>e21m else 'ALT'})"
    rec["checks"]["M"] = m_msg
    f_msg = "Veri yetersiz"
    if len(k1) >= 62 and rec.get("e20_4") and rec.get("e50_4"):
        h1f, l1f, c1f, v1f = [x[2] for x in k1], [x[3] for x in k1], [x[4] for x in k1], [x[5] for x in k1]
        s_hi, s_lo = max(h1f[-61:-1]), min(l1f[-61:-1]); rng = s_hi - s_lo
        v1f_ma = sum(v1f[-21:-1])/20.0 if len(v1f) >= 21 else 0.0
        if "F" not in aktif: f_msg = "Gemini kapali"
        elif s_lo <= 0 or rng / s_lo < 0.03: f_msg = "Salinim < %3"
        elif not is_fresh(k1[-1][0], 3600): f_msg = "1s mum taze degil"
        elif v1f_ma <= 0 or v1f[-1] < v1f_ma * 0.9: f_msg = "Hacim < 0.9x"
        elif rec["e20_4"] > rec["e50_4"]:
            f50, f618, f786 = s_hi - 0.50*rng, s_hi - 0.618*rng, s_hi - 0.786*rng
            lo2 = min(l1f[-1], l1f[-2])
            if f786 <= lo2 <= f50*1.003 and c1f[-1] > k1[-1][1] and c1f[-1] > f618:
                atr_f = atr_list(h1f, l1f, c1f, 14)[-1]
                if not sig: sig = {"code":"F","setup":"F_fibonacci","side":"LONG","price":c1f[-1],"atr":atr_f,"adx":61.8,"sl_ov":f786*0.996}
                f_msg = "SINYAL LONG (0.618)"
            else: f_msg = f"0.50-0.618 bekleniyor ({f618:.4g}-{f50:.4g})"
        elif rec["e20_4"] < rec["e50_4"]:
            f50, f618, f786 = s_lo + 0.50*rng, s_lo + 0.618*rng, s_lo + 0.786*rng
            hi2 = max(h1f[-1], h1f[-2])
            if f50*0.997 <= hi2 <= f786 and c1f[-1] < k1[-1][1] and c1f[-1] < f618:
                atr_f = atr_list(h1f, l1f, c1f, 14)[-1]
                if not sig: sig = {"code":"F","setup":"F_fibonacci","side":"SHORT","price":c1f[-1],"atr":atr_f,"adx":61.8,"sl_ov":f786*1.004}
                f_msg = "SINYAL SHORT (0.618)"
            else: f_msg = f"0.50-0.618 bekleniyor ({f50:.4g}-{f618:.4g})"
        else: f_msg = "4s trend notr"
    rec["checks"]["F"] = f_msg
    rec["sig"] = sig
    if sig: rec["status"] = "SINYAL"
    elif rec["dist_pct"] <= 1.5: rec["status"] = "YAKIN"
    rec["dist_pct"] = round(rec["dist_pct"], 2) if rec["dist_pct"] < 90 else None
    return rec

def record_close_r(state, close_r, close_pnl):
    rr = state.setdefault("recent_r", []); rr.append(round(float(close_r), 3))
    if len(rr) > 30: state["recent_r"] = rr[-30:]
    state["bot_day_realized"] = float(state.get("bot_day_realized") or 0.0) + float(close_pnl)

def manage_open_positions(state, contracts):
    if not state["positions"]: return
    live_pos = get_positions()
    if live_pos is None: return
    live_map = {f"{p['symbol']}:{p['positionSide']}": p for p in live_pos}
    for key in list(state["positions"].keys()):
        if key not in live_map:
            info = state["positions"].pop(key)
            if info.get("pending"): save_state(state); continue
            sym, pside = info.get("symbol", key.split(":")[0]), info.get("side", key.split(":")[1])
            for o in get_open_orders(sym):
                if o.get("positionSide") == pside: cancel_order(sym, o.get("orderId"))
            entry, r_dist, sl = float(info.get("entry") or 0), float(info.get("r_dist") or 0), float(info.get("sl") or 0)
            if info.get("bot_closed_r") is not None: close_r = float(info["bot_closed_r"])
            elif entry > 0 and r_dist > 0 and sl > 0: close_r = (sl-entry)/r_dist if pside=="LONG" else (entry-sl)/r_dist
            else: close_r = -1.0
            record_close_r(state, close_r, float(info.get("risk_usdt") or 0.0) * close_r)
            log.info("[KAPANIS] %s | KapanisR=%.2f | EnIyiR=%s EnKotuR=%s | Fren=%.2fx", key, close_r, info.get("en_iyi_r"), info.get("en_kotu_r"), equity_curve_mult(state))
            state["cooldown"][sym] = time.time() + COOLDOWN_SEC; save_state(state)
    now = time.time()
    for key, info in list(state["positions"].items()):
        lp = live_map.get(key)
        if not lp or info.get("pending"): continue
        sym, side, setup = info.get("symbol", key.split(":")[0]), info.get("side", key.split(":")[1]), info.get("setup", "")
        entry, mark = float(info.get("entry") or lp.get("avgPrice") or 0), float(lp.get("markPrice") or 0)
        spec = contracts.get(sym, {}); pprec, qprec = int(spec.get("pricePrecision", 4)), int(spec.get("quantityPrecision", 4))
        qty_str = fmt_num(abs(float(lp.get("positionAmt", 0))), qprec)
        r_dist, sl = float(info.get("r_dist") or 0), float(info.get("sl") or 0)
        if entry <= 0 or r_dist <= 0 or mark <= 0: continue
        cur_r = (mark - entry)/r_dist if side == "LONG" else (entry - mark)/r_dist
        info["en_yuksek"] = max(float(info.get("en_yuksek") or mark), mark)
        info["en_dusuk"] = min(float(info.get("en_dusuk") or mark), mark)
        info["en_iyi_r"] = round(max(float(info.get("en_iyi_r") or cur_r), cur_r), 2)
        info["en_kotu_r"] = round(min(float(info.get("en_kotu_r") or cur_r), cur_r), 2)
        hrs_held = (now - float(info.get("open_ts") or now)) / 3600.0
        if setup == "B_4s_trend":
            if hrs_held >= 480.0:
                info["bot_closed_r"] = round(cur_r, 3); save_state(state); emergency_close(sym, side, qty_str); log.info("[ZAMAN 20g] %s (%.2fR)", key, cur_r); continue
            k4h = get_klines(sym, "4h", 30)
            if len(k4h) >= 16:
                atr4 = atr_list([x[2] for x in k4h], [x[3] for x in k4h], [x[4] for x in k4h], 14)[-1]
                if atr4 > 0:
                    cand = (mark - 3.0*atr4) if side == "LONG" else (mark + 3.0*atr4)
                    if (cand > sl*1.003) if side == "LONG" else (cand < sl*0.997):
                        ns = fmt_num(cand, pprec)
                        if replace_sl(sym, side, qty_str, ns): info["sl"] = cand; log.info("[IZ SUREN] %s -> %s", key, ns)
        elif setup == "M_patlama_oynak":
            if not info.get("be_done") and cur_r >= 1.0:
                be_px = entry * (1.0025 if side == "LONG" else 0.9975); ns = fmt_num(be_px, pprec)
                if replace_sl(sym, side, qty_str, ns): info["sl"] = be_px; info["be_done"] = True; log.info("[M BE+ +1R] %s -> %s", key, ns)
            k1h = get_klines(sym, "1h", 30)
            if len(k1h) >= 16 and cur_r >= 1.2:
                atr1 = atr_list([x[2] for x in k1h], [x[3] for x in k1h], [x[4] for x in k1h], 14)[-1]
                if atr1 > 0:
                    cand = (mark - 2.0*atr1) if side == "LONG" else (mark + 2.0*atr1)
                    if (cand > sl*1.003) if side == "LONG" else (cand < sl*0.997):
                        ns = fmt_num(cand, pprec)
                        if replace_sl(sym, side, qty_str, ns): info["sl"] = cand; log.info("[M IZ SUREN] %s -> %s", key, ns)
        else:
            tp_r, max_h = (3.0, 48.0) if setup == "A_1s_kirilim" else (2.5, 24.0)
            if cur_r >= tp_r:
                info["bot_closed_r"] = round(cur_r, 3); save_state(state); emergency_close(sym, side, qty_str); log.info("[KAR AL +%.1fR] %s", tp_r, key); continue
            if hrs_held >= max_h and cur_r < 0.5:
                info["bot_closed_r"] = round(cur_r, 3); save_state(state); emergency_close(sym, side, qty_str); log.info("[ZAMAN %.0fs] %s (%.2fR)", max_h, key, cur_r); continue
            if not info.get("be_done") and cur_r >= 1.0:
                be_px = entry * (1.0025 if side == "LONG" else 0.9975); ns = fmt_num(be_px, pprec)
                if replace_sl(sym, side, qty_str, ns): info["sl"] = be_px; info["be_done"] = True; log.info("[BE+ +1R] %s -> %s", key, ns)
    save_state(state)

def open_trade(sig, equity, avail, contracts, state, mult, live_px):
    sym, side, setup, price, atr = sig["symbol"], sig["side"], sig["setup"], sig["price"], sig["atr"]
    ref_px = live_px or price
    if abs(ref_px - price) / price > 0.015: return 0.0
    spec = contracts.get(sym)
    if not spec: return 0.0
    try:
        pprec, qprec = int(spec["pricePrecision"]), int(spec["quantityPrecision"])
        min_qty = float(spec.get("tradeMinQuantity", 0) or spec.get("size", 0) or 0); step = 10.0 ** (-qprec)
    except Exception: return 0.0
    r_dist = min(abs(ref_px - sig["sl_ov"]), ref_px * 0.06) if sig.get("sl_ov") else min(2.5 * atr, ref_px * (0.07 if setup == "B_4s_trend" else 0.06))
    if r_dist / ref_px < 0.008: return 0.0
    eff_risk = RISK_MAP.get(sig["code"], 0.005) * mult
    notional = min((equity * eff_risk)/(r_dist/ref_px), equity * (min(BOT_LEV*0.50, 1.50) if setup == "M_patlama_oynak" else min(BOT_LEV*0.40, 1.20)), avail * BOT_LEV * 0.85)
    qty = round_step(notional / ref_px, step)
    if qty <= 0 or qty < min_qty: return 0.0
    real_notional = qty * ref_px; real_risk_usdt = real_notional * (r_dist/ref_px); real_risk_pct = real_risk_usdt / equity if equity > 0 else eff_risk
    key = f"{sym}:{side}"; state["positions"][key] = {"symbol": sym, "side": side, "setup": setup, "pending": True}; save_state(state)
    set_leverage(sym, side, BOT_LEV); time.sleep(0.15)
    res = place_order({"symbol": sym, "side": "BUY" if side == "LONG" else "SELL", "positionSide": side, "type": "MARKET", "quantity": fmt_num(qty, qprec)})
    if not res or res.get("code") != 0: state["positions"].pop(key, None); save_state(state); return 0.0
    time.sleep(0.6); filled_qty, entry_px = qty, ref_px
    for p in (get_positions() or []):
        if p.get("symbol") == sym and p.get("positionSide") == side:
            filled_qty = abs(float(p.get("positionAmt", qty))); entry_px = float(p.get("avgPrice") or ref_px); break
    sl_px = entry_px - r_dist if side == "LONG" else entry_px + r_dist; sl_str, fq_str = fmt_num(sl_px, pprec), fmt_num(filled_qty, qprec)
    if not replace_sl(sym, side, fq_str, sl_str):
        emergency_close(sym, side, fq_str); state["positions"].pop(key, None); state["cooldown"][sym] = time.time() + COOLDOWN_SEC; save_state(state); return 0.0
    state["positions"][key] = {
        "symbol": sym, "side": side, "setup": setup, "pending": False, "risk_pct": real_risk_pct, "risk_usdt": real_risk_usdt,
        "entry": entry_px, "sl": sl_px, "r_dist": r_dist, "qty": filled_qty, "open_ts": time.time(), "be_done": False,
        "en_yuksek": entry_px, "en_dusuk": entry_px, "en_iyi_r": 0.0, "en_kotu_r": 0.0,
    }
    save_state(state); log_decision("ISLEM_ACILDI", coin=sym, yon=side, setup=setup, gerekce=f"{setup} | Giris={entry_px} SL={sl_str} Risk=%{real_risk_pct*100:.2f}")
    return real_notional / BOT_LEV

def run_scan(state, contracts):
    shock, s_msg = is_btc_shock(); bal = get_balance()
    if not bal: log_decision("BEKLE", gerekce="Bakiye okunamadi."); return
    equity, avail = bal; today = utc_day()
    if state.get("day") != today: state["day"] = today; state["day_start_eq"] = equity; state["bot_day_realized"] = 0.0; save_state(state)
    live_pos = get_positions()
    if live_pos is None: log_decision("BEKLE", gerekce="Acik pozisyonlar okunamadi."); return
    bot_unreal = sum(float(p.get("unrealizedProfit") or 0) for p in live_pos if f"{p['symbol']}:{p['positionSide']}" in state["positions"])
    bot_day_pnl = float(state.get("bot_day_realized") or 0.0) + bot_unreal; day_eq0 = float(state.get("day_start_eq") or equity)
    daily_brake = day_eq0 > 0 and (-bot_day_pnl / day_eq0) >= DAILY_LOSS_LIMIT
    ranked, tmap = get_tickers(contracts)
    if not ranked: log_decision("BEKLE", gerekce="Ticker okunamadi."); return
    plan = update_gemini_plan(state, tmap); aktif = set(plan.get("aktif_stratejiler") or []); izin_yon = plan.get("izinli_yon", "BOTH")
    eq_mult = equity_curve_mult(state); mult = eq_mult * float(plan.get("risk_carpani", 1.0))
    live_syms = {p["symbol"] for p in live_pos}
    bot_live = [p for p in live_pos if f"{p['symbol']}:{p['positionSide']}" in state["positions"]]
    can_trade = (not shock) and (not daily_brake) and bool(aktif) and (izin_yon != "NONE") and (len(state["positions"]) < MAX_TOTAL_SLOTS)

    def ok_side_risk(side, code):
        if izin_yon != "BOTH" and side != izin_yon: return False
        if sum(1 for p in bot_live if p.get("positionSide") == side) >= MAX_SAME_SIDE: return False
        cur_risk = sum(float(v.get("risk_pct", 0.01)) for v in state["positions"].values() if not v.get("pending") and not v.get("be_done"))
        return (cur_risk + RISK_MAP.get(code, 0.005) * mult) <= MAX_PORTFOLIO_RISK

    now_ts, opened, radar_coins, t0 = time.time(), 0, [], time.time()
    scan_list = ranked[:TOP_COINS]
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda s: analyze_coin_full(s, tmap[s], aktif), scan_list))
    log.info("Tum BingX taramasi tamamlandi: %d coin | %.1f sn", len(results), time.time() - t0)
    for rec in results:
        sym = rec["symbol"]; sig = rec.pop("sig", None)
        if sym in live_syms: rec["status"] = "ACIK_POZ"
        elif state["cooldown"].get(sym, 0) > now_ts: rec["status"] = "COOLDOWN"; rec["cooldown_min"] = int((state["cooldown"][sym] - now_ts) / 60)
        elif sig and can_trade and len(state["positions"]) < MAX_TOTAL_SLOTS:
            if ok_side_risk(sig["side"], sig["code"]):
                sig["symbol"] = sym; um = open_trade(sig, equity, avail, contracts, state, mult, tmap[sym]["price"])
                if um > 0: avail = max(0.0, avail - um); opened += 1; live_syms.add(sym); bot_live.append({"symbol": sym, "positionSide": sig["side"]}); rec["status"] = "ACILDI"
            else: rec["status"] = "ENGEL_RISK"; rec["checks"][sig["code"]] += f" (Yon/Risk engeli: {izin_yon})"
        radar_coins.append(rec)

    cur_risk = sum(float(v.get("risk_pct", 0.01)) for v in state["positions"].values() if not v.get("pending") and not v.get("be_done"))
    save_json_atomic(RADAR_FILE, {
        "updated_at": utc_iso(), "updated_ts": time.time(), "next_scan_ts": time.time() + SCAN_INTERVAL, "version": "v5.4",
        "account": {
            "equity": round(equity, 2), "avail": round(avail, 2), "day_start_eq": round(day_eq0, 2), "bot_day_pnl": round(bot_day_pnl, 2),
            "daily_loss_pct": round(max(0.0, -bot_day_pnl / day_eq0 * 100.0), 2) if day_eq0 > 0 else 0.0,
            "daily_loss_limit": DAILY_LOSS_LIMIT * 100.0, "daily_brake": daily_brake,
            "used_risk_pct": round(cur_risk * 100.0, 2), "max_risk_pct": MAX_PORTFOLIO_RISK * 100.0,
            "slots_used": len(state["positions"]), "slots_max": MAX_TOTAL_SLOTS,
            "long_cnt": sum(1 for p in bot_live if p.get("positionSide") == "LONG"),
            "short_cnt": sum(1 for p in bot_live if p.get("positionSide") == "SHORT"),
            "max_side": MAX_SAME_SIDE, "eq_mult": eq_mult, "total_mult": round(mult, 2),
            "recent_r": state.get("recent_r", [])[-10:], "btc_shock": shock, "btc_shock_msg": s_msg, "bot_lev": BOT_LEV,
        },
        "gemini": plan, "coins": radar_coins,
        "cooldowns": {k: int((v - time.time())/60) for k, v in state.get("cooldown", {}).items() if v > time.time()},
    })
    if shock: log_decision("BEKLE", gerekce=f"Sok kalkani: {s_msg}")
    elif daily_brake: log_decision("BEKLE", gerekce=f"Bot gunluk zarar freni aktif ({bot_day_pnl:+.2f} USDT).")
    elif not aktif or izin_yon == "NONE": log_decision("BEKLE", gerekce=f"Gemini bugun bekle dedi: {plan.get('gerekce','')}")
    elif opened == 0: log_decision("BEKLE", gerekce=f"Gemini Plan [{','.join(sorted(aktif))}|{izin_yon}|x{mult:.2f}] tum piyasa ({len(radar_coins)} coin) tarandi; taze kurulum yok.")

def main():
    if not API_KEY or not API_SECRET: log.error("API anahtarlari bulunamadi!"); return
    log.info("Hibrit Bot v5.2 (Tum BingX Paralel + B+A+T+P + Gemini Haber/Rejim | DEMO | Lev %dx) baslatildi.", BOT_LEV)
    state, contracts, last_scan, last_c = load_state(), get_contracts(), 0.0, time.time()
    while True:
        try:
            now = time.time()
            if now - last_c > 3600 or not contracts:
                c = get_contracts()
                if c: contracts = c; last_c = now
            manage_open_positions(state, contracts)
            if now - last_scan >= SCAN_INTERVAL: run_scan(state, contracts); last_scan = time.time()
        except Exception as e: log.exception("Ana dongu hatasi: %s", e)
        time.sleep(TRAIL_INTERVAL)

if __name__ == "__main__": main()
