#!/usr/bin/env python3
import csv, glob, gzip, os
from array import array
from datetime import datetime, timezone

DATA_DIR = "/opt/tradingbot/data/raw_1h_80"
FEE_SIDE = 0.0008
FUND_8H = 0.0001
INIT_TL = 30000.0
MONTHLY_ADD_TL = 20000.0

def load_coin(path):
    ts, o, h, l, c, v = array("q"), array("d"), array("d"), array("d"), array("d"), array("d")
    with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as f:
        r = csv.reader(f); next(r, None)
        for row in r:
            if len(row) < 6: continue
            try:
                t = int(float(row[0]))
                op, hi, lo, cl, vo = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            except ValueError: continue
            ts.append(t); o.append(op); h.append(hi); l.append(lo); c.append(cl); v.append(vo)
    return ts, o, h, l, c, v

def calc_ema(vals, n):
    out = [0.0]*len(vals)
    if not vals: return out
    k = 2.0/(n+1.0); e = vals[0]; out[0] = e
    for i in range(1, len(vals)): e = vals[i]*k + e*(1.0-k); out[i] = e
    return out

def calc_atr(h, l, c, n=14):
    L = len(c); out = [0.0]*L
    if L < 2: return out
    tr = [0.0]*L; tr[0] = h[0]-l[0]
    for i in range(1, L): tr[i] = max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1]))
    s = sum(tr[:n])/max(1, min(n, L))
    for i in range(min(n, L)): out[i] = s
    for i in range(n, L): s = (s*(n-1)+tr[i])/n; out[i] = s
    return out

def build_coin(path):
    ts, o, h, l, c, v = load_coin(path)
    L = len(ts)
    if L < 400: return None
    b4_h, b4_l, b4_c, bar4_of_1h, is_new4 = [], [], [], [-1]*L, [False]*L
    cur_b = -1
    for i in range(L):
        bk = ts[i] // 14400000
        if bk != cur_b:
            cur_b = bk; b4_h.append(h[i]); b4_l.append(l[i]); b4_c.append(c[i]); is_new4[i] = True
        else:
            if h[i] > b4_h[-1]: b4_h[-1] = h[i]
            if l[i] < b4_l[-1]: b4_l[-1] = l[i]
            b4_c[-1] = c[i]
        bar4_of_1h[i] = len(b4_c) - 2
    return {
        "ts": ts, "ts_map": {ts[i]: i for i in range(L)},
        "o": o, "h": h, "l": l, "c": c, "v": v, "atr1": calc_atr(h, l, c, 14),
        "b4_h": b4_h, "b4_l": b4_l, "b4_c": b4_c,
        "e50_4": calc_ema(b4_c, 50), "e200_4": calc_ema(b4_c, 200),
        "atr4": calc_atr(b4_h, b4_l, b4_c, 14), "bar4_of_1h": bar4_of_1h, "is_new4": is_new4,
    }

def sim_trend_turtle(coins, timeline, lev=1.5, risk_pct=0.015, top_n=12, max_slots=4, use_dca=False):
    eq = inv = peak = INIT_TL; mdd = 0.0; last_m = 0
    pos = {}; yr_eq = {}; trades = wins = 0; cur_y = None; ys = INIT_TL; ya = 0.0
    start_ts = timeline[0]; vol_cache = []
    for step, t in enumerate(timeline):
        yr = datetime.fromtimestamp(t/1000.0, tz=timezone.utc).year
        if cur_y is None: cur_y = yr
        elif yr != cur_y: yr_eq[cur_y] = (ys, eq, ya); cur_y = yr; ys = eq; ya = 0.0
        if use_dca:
            m = (t - start_ts)//(30*24*3600*1000)
            if m > last_m:
                a = MONTHLY_ADD_TL*(m-last_m); eq += a; inv += a; ya += a; last_m = m
                if eq > peak: peak = eq
        to_close = []
        for sym, p in pos.items():
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None: continue
            hi, lo = d["h"][idx], d["l"][idx]
            if (lo <= p["sl"]) if p["side"] == "LONG" else (hi >= p["sl"]):
                to_close.append((sym, p["sl"])); continue
            if d["is_new4"][idx]:
                b4 = d["bar4_of_1h"][idx]
                if b4 >= 12:
                    c4 = d["b4_c"][b4]
                    if p["side"] == "LONG" and c4 < min(d["b4_l"][b4-10:b4]): to_close.append((sym, c4))
                    elif p["side"] == "SHORT" and c4 > max(d["b4_h"][b4-10:b4]): to_close.append((sym, c4))
        for sym, ex in to_close:
            p = pos.pop(sym)
            pct = (ex-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-ex)/p["entry"]
            hrs = max(1.0, (t-p["open_ts"])/3600000.0)
            net = p["notional"]*pct - p["notional"]*(FEE_SIDE*2.0 + FUND_8H*hrs/8.0)
            eq += net; trades += 1; wins += (1 if net > 0 else 0)
        if eq > peak: peak = eq
        mdd = max(mdd, (peak-eq)/peak*100.0 if peak > 0 else 0.0)
        if eq <= 1000.0: break
        if step % 24 == 0 or not vol_cache:
            vl = []
            for sym, d in coins.items():
                idx = d["ts_map"].get(t)
                if idx is None or idx < 220: continue
                uv = sum(d["v"][k]*d["c"][k] for k in range(idx-23, idx+1, 4))*4.0
                vl.append((uv, sym))
            vl.sort(reverse=True); vol_cache = vl
        if len(pos) >= max_slots: continue
        for _, sym in vol_cache[:top_n]:
            if len(pos) >= max_slots: break
            if sym in pos: continue
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None or not d["is_new4"][idx]: continue
            b4 = d["bar4_of_1h"][idx]
            if b4 < 205: continue
            cl, atr4, e50, e200 = d["b4_c"][b4], d["atr4"][b4], d["e50_4"][b4], d["e200_4"][b4]
            if atr4 <= 0 or e200 <= 0: continue
            d_hi, d_lo = max(d["b4_h"][b4-20:b4]), min(d["b4_l"][b4-20:b4])
            side = "LONG" if (cl > d_hi and cl > e200 and e50 > e200) else ("SHORT" if (cl < d_lo and cl < e200 and e50 < e200) else None)
            if side:
                r_dist = 3.0*atr4
                if r_dist/cl >= 0.015:
                    notional = min((eq*risk_pct)/(r_dist/cl), eq*lev/max_slots)
                    pos[sym] = {"side":side,"entry":cl,"sl":cl-r_dist if side=="LONG" else cl+r_dist,"notional":notional,"open_ts":t}
    if cur_y is not None: yr_eq[cur_y] = (ys, eq, ya)
    return eq, inv, mdd, trades, wins, yr_eq

def sim_mom_rotation(coins, timeline, rebal_h=168, n_long=3, n_short=3, lev=1.0, use_dca=False):
    eq = inv = peak = INIT_TL; mdd = 0.0; last_m = 0
    pos = {}; yr_eq = {}; trades = wins = 0; cur_y = None; ys = INIT_TL; ya = 0.0
    start_ts = timeline[0]
    for step, t in enumerate(timeline):
        yr = datetime.fromtimestamp(t/1000.0, tz=timezone.utc).year
        if cur_y is None: cur_y = yr
        elif yr != cur_y: yr_eq[cur_y] = (ys, eq, ya); cur_y = yr; ys = eq; ya = 0.0
        if use_dca:
            m = (t - start_ts)//(30*24*3600*1000)
            if m > last_m:
                a = MONTHLY_ADD_TL*(m-last_m); eq += a; inv += a; ya += a; last_m = m
                if eq > peak: peak = eq
        if step % rebal_h != 0:
            u = 0.0
            for sym, p in pos.items():
                d = coins[sym]; idx = d["ts_map"].get(t)
                if idx is None: continue
                cl = d["c"][idx]
                u += p["notional"]*((cl-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-cl)/p["entry"])
            cur_eq = eq + u
            if cur_eq > peak: peak = cur_eq
            mdd = max(mdd, (peak-cur_eq)/peak*100.0 if peak > 0 else 0.0)
            continue
        for sym, p in list(pos.items()):
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None: continue
            cl = d["c"][idx]
            pct = (cl-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-cl)/p["entry"]
            hrs = max(1.0, (t-p["open_ts"])/3600000.0)
            net = p["notional"]*pct - p["notional"]*(FEE_SIDE*2.0 + FUND_8H*hrs/8.0)
            eq += net; trades += 1; wins += (1 if net > 0 else 0)
        pos.clear()
        if eq <= 1000.0: break
        cands = []
        for sym, d in coins.items():
            idx = d["ts_map"].get(t)
            if idx is None or idx < 360: continue
            uv = sum(d["v"][k]*d["c"][k] for k in range(idx-23, idx+1, 4))*4.0
            c0 = d["c"][idx-336]
            if c0 > 0: cands.append((uv, (d["c"][idx]-c0)/c0, sym, d["c"][idx]))
        cands.sort(reverse=True)
        top_liq = sorted(cands[:25], key=lambda x: x[1], reverse=True)
        tot = n_long + n_short
        if len(top_liq) < tot: continue
        pn = eq*lev/tot
        for _, _, sym, cl in top_liq[:n_long]: pos[sym] = {"side":"LONG","entry":cl,"notional":pn,"open_ts":t}
        for _, _, sym, cl in top_liq[-n_short:]: pos[sym] = {"side":"SHORT","entry":cl,"notional":pn,"open_ts":t}
    if cur_y is not None: yr_eq[cur_y] = (ys, eq, ya)
    return eq, inv, mdd, trades, wins, yr_eq

def sim_parabolic_tp1(coins, timeline, risk_pct=0.015, para_pct=28.0, use_dca=False):
    eq = inv = peak = INIT_TL; mdd = 0.0; last_m = 0
    pos = {}; cd = {}; yr_eq = {}; trades = wins = 0; cur_y = None; ys = INIT_TL; ya = 0.0
    start_ts = timeline[0]; vol_cache = []
    for step, t in enumerate(timeline):
        yr = datetime.fromtimestamp(t/1000.0, tz=timezone.utc).year
        if cur_y is None: cur_y = yr
        elif yr != cur_y: yr_eq[cur_y] = (ys, eq, ya); cur_y = yr; ys = eq; ya = 0.0
        if use_dca:
            m = (t - start_ts)//(30*24*3600*1000)
            if m > last_m:
                a = MONTHLY_ADD_TL*(m-last_m); eq += a; inv += a; ya += a; last_m = m
                if eq > peak: peak = eq
        to_close = []
        for sym, p in pos.items():
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None: continue
            hi, lo, cl = d["h"][idx], d["l"][idx], d["c"][idx]
            side, entry, r_dist = p["side"], p["entry"], p["r_dist"]
            if (lo <= p["sl"]) if side=="LONG" else (hi >= p["sl"]): to_close.append((sym, p["sl"])); continue
            cur_r = ((hi-entry)/r_dist) if side=="LONG" else ((entry-lo)/r_dist)
            if not p["p_done"] and cur_r >= 1.0:
                tp1 = entry+r_dist if side=="LONG" else entry-r_dist
                half = p["notional"]*0.5
                net = half*(abs(tp1-entry)/entry) - half*FEE_SIDE*2.0
                eq += net; p["real_tl"] += net; p["notional"] *= 0.5; p["p_done"] = True; p["sl"] = entry
            if p["p_done"] and d["atr1"][idx] > 0:
                if side=="LONG": p["sl"] = max(p["sl"], cl - 2.0*d["atr1"][idx])
                else: p["sl"] = min(p["sl"], cl + 2.0*d["atr1"][idx])
        for sym, ex in to_close:
            p = pos.pop(sym)
            pct = (ex-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-ex)/p["entry"]
            hrs = max(1.0, (t-p["open_ts"])/3600000.0)
            net = p["notional"]*pct - p["notional"]*(FEE_SIDE*2.0 + FUND_8H*hrs/8.0)
            eq += net; trades += 1; wins += (1 if (p["real_tl"]+net) > 0 else 0); cd[sym] = t + 6*3600*1000
        if eq > peak: peak = eq
        mdd = max(mdd, (peak-eq)/peak*100.0 if peak > 0 else 0.0)
        if eq <= 1000.0: break
        if step % 4 == 0 or not vol_cache:
            vl = []
            for sym, d in coins.items():
                idx = d["ts_map"].get(t)
                if idx is None or idx < 30: continue
                uv = sum(d["v"][k]*d["c"][k] for k in range(idx-23, idx+1, 4))*4.0
                if uv >= 5_000_000.0: vl.append((uv, sym))
            vl.sort(reverse=True); vol_cache = vl
        if len(pos) >= 3: continue
        for _, sym in vol_cache:
            if len(pos) >= 3: break
            if sym in pos or cd.get(sym, 0) > t: continue
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None or idx < 25: continue
            cl, op, hi, lo, c24 = d["c"][idx], d["o"][idx], d["h"][idx], d["l"][idx], d["c"][idx-24]
            if c24 <= 0: continue
            chg24 = (cl-c24)/c24*100.0; body = abs(cl-op)
            if abs(chg24) >= para_pct and body > 0:
                up_w, dn_w = hi-max(op, cl), min(op, cl)-lo
                side = None; r_dist = 0.0
                if chg24 >= para_pct and cl < op and up_w >= 2.0*body and 0.4 <= (hi-cl)/hi*100 <= 4.5:
                    side = "SHORT"; r_dist = min(hi*1.005-cl, cl*0.06)
                elif chg24 <= -para_pct and cl > op and dn_w >= 2.0*body and 0.4 <= (cl-lo)/lo*100 <= 4.5:
                    side = "LONG"; r_dist = min(cl-lo*0.995, cl*0.06)
                if side and r_dist/cl >= 0.012:
                    notional = min((eq*risk_pct)/(r_dist/cl), eq*0.40)
                    pos[sym] = {"side":side,"entry":cl,"sl":cl-r_dist if side=="LONG" else cl+r_dist,"r_dist":r_dist,"notional":notional,"open_ts":t,"p_done":False,"real_tl":0.0}
    if cur_y is not None: yr_eq[cur_y] = (ys, eq, ya)
    return eq, inv, mdd, trades, wins, yr_eq

files = sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz")))
coins = {}
for p in files:
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    f = build_coin(p)
    if f: coins[sym] = f
timeline = sorted(coins["BTC-USDT"]["ts"])[360:]
print(f"Coin: {len(coins)} | Donem: 2024-11 -> 2026-11\n")

for name, fn in [
    ("1) Saf 4h Trend (Donchian 20/10, BE YOK, 1.5x)", lambda d: sim_trend_turtle(coins, timeline, 1.5, 0.015, use_dca=d)),
    ("2) Haftalik Momentum Rotasyon (3L+3S, 1x)", lambda d: sim_mom_rotation(coins, timeline, 168, 3, 3, 1.0, use_dca=d)),
    ("3) Parabolik Fitil (+1R %50 TP + BE, %1.5 risk)", lambda d: sim_parabolic_tp1(coins, timeline, 0.015, 28.0, use_dca=d)),
]:
    e1, i1, m1, tr, w, y1 = fn(False)
    e2, i2, m2, _, _, _ = fn(True)
    wr = (w/tr*100) if tr else 0
    print("="*54); print(name); print("="*54)
    print(f"  30k Eklemesiz : {e1:9,.0f} TL ({(e1-i1)/i1*100:+6.1f}%) | MDD %{m1:.1f} | {tr} isl (WR %{wr:.1f})")
    print(f"  30k + 20k/ay  : {e2:9,.0f} TL / 510k ({(e2-i2)/i2*100:+6.1f}%) | MDD %{m2:.1f}")
    for yr, (s, e, a) in sorted(y1.items()):
        print(f"    {yr}: {s:,.0f} -> {e:,.0f} ({(e-s)/s*100:+.1f}%)")
    print()
