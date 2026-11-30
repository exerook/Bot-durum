import time
from hibrit_bot import load_env, BingXClient, REAL_DATA_URL, adx, ema_series

cfg = load_env()
c = BingXClient(cfg["bk"], cfg["bs"])
c.init_exchange()
core, _ = c.scan_tickers(10, 0)

def calc_vwap_24h(candles_1h):
    win = candles_1h[-25:-1]
    pv = sum(((x["h"] + x["l"] + x["c"]) / 3.0) * x["v"] for x in win)
    tv = sum(x["v"] for x in win)
    return (pv / tv) if tv > 0 else candles_1h[-1]["c"]

rows = []
for sym in core:
    try:
        c4 = c.get_klines(sym, "4h", 60)
        c1 = c.get_klines(sym, "1h", 30)
        prem = c._req(REAL_DATA_URL, "GET", "/openApi/swap/v2/quote/premiumIndex", {"symbol": sym}).get("data", {})
        if isinstance(prem, list):
            prem = prem[0] if prem else {}
        oi_d = c._req(REAL_DATA_URL, "GET", "/openApi/swap/v2/quote/openInterest", {"symbol": sym}).get("data", {})
        time.sleep(0.35)

        price = c1[-1]["c"]
        vwap = calc_vwap_24h(c1)
        vwap_pct = (price - vwap) / vwap * 100.0
        cl4 = [x["c"] for x in c4[:-1]]
        a4 = adx(c4[:-1], 14)
        don_hi = max(x["h"] for x in c4[-22:-2])
        don_lo = min(x["l"] for x in c4[-22:-2])
        dist_hi = (don_hi - price) / price * 100.0
        dist_lo = (price - don_lo) / price * 100.0

        fund_pct = float(prem.get("lastFundingRate") or 0.0) * 100.0
        oi_qty = float(oi_d.get("openInterest") or 0.0)
        oi_m = (oi_qty * price) / 1e6

        etiket = "YATAY"
        if price > don_hi and a4 >= 20:
            etiket = "LONG_KIRILIM"
        elif price < don_lo and a4 >= 20:
            etiket = "SHORT_KIRILIM"
        elif fund_pct <= -0.02 and vwap_pct > 0.3:
            etiket = "SHORT_SQUEEZE"
        elif fund_pct >= 0.03 and vwap_pct < -0.3:
            etiket = "LONG_SQUEEZE"
        elif min(dist_hi, dist_lo) <= 1.0:
            etiket = "KIRILIMA_YAKIN"

        rows.append((a4, sym.replace("-USDT", ""), vwap_pct, a4, fund_pct, oi_m, min(dist_hi, dist_lo), etiket))
    except Exception as e:
        print(f"{sym}: hata ({e})")

rows.sort(reverse=True)
print(f"{'COIN':<8} {'VWAP%':>6} {'ADX':>5} {'FUND%':>7} {'OI(M$)':>7} {'KIR%':>5}  DURUM")
print("-" * 58)
for _, name, vp, a4, fp, oi_m, kir, etk in rows:
    print(f"{name:<8} {vp:+6.2f} {a4:5.1f} {fp:+7.4f} {oi_m:7.1f} {kir:5.1f}  {etk}")
