#!/usr/bin/env python3
import csv, glob, gzip, os
from array import array
from datetime import datetime, timezone

DATA_DIR = "/opt/tradingbot/data/raw_1h_80"
INIT_TL = 30000.0
RISK_PES = 0.005

def load_1h(path):
    ts, o, h, l, c, v = array("q"), array("d"), array("d"), array("d"), array("d"), array("d")
    with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as f:
        r = csv.reader(f); next(r, None)
        for row in r:
            if len(row) < 6: continue
            try:
                ts.append(int(float(row[0])))
                o.append(float(row[1])); h.append(float(row[2]))
                l.append(float(row[3])); c.append(float(row[4])); v.append(float(row[5]))
            except ValueError: continue
    return ts, o, h, l, c, v

def ema(vals, n):
    out = [vals[0]]*len(vals); k = 2.0/(n+1.0); e = vals[0]
    for i in range(1, len(vals)): e = vals[i]*k + e*(1.0-k); out[i] = e
    return out

def rsi(vals, n=14):
    L = len(vals); out = [50.0]*L
    if L <= n: return out
    ag = al = 0.0
    for i in range(1, n+1):
        d = vals[i]-vals[i-1]
        if d > 0: ag += d
        else: al -= d
    ag /= n; al /= n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0/(1.0 + ag/al)
    for i in range(n+1, L):
        d = vals[i]-vals[i-1]
        ag = (ag*(n-1) + (d if d > 0 else 0.0))/n
        al = (al*(n-1) + (-d if d < 0 else 0.0))/n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0/(1.0 + ag/al)
    return out

def atr(h, l, c, n=14):
    L = len(c); out = [0.0]*L
    if L < 2: return out
    tr = [h[0]-l[0]] + [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, L)]
    s = sum(tr[:n])/max(1, min(n, L))
    for i in range(min(n, L)): out[i] = s
    for i in range(n, L): s = (s*(n-1)+tr[i])/n; out[i] = s
    return out

def run_pes(coins, timeline, mode, fee_side=0.0008):
    eq = peak = INIT_TL; mdd = 0.0; pos = {}; cd = {}
    trades = wins = 0; gp = gl = r_tot = 0.0; yr_eq = {}; cur_y = None; ys = INIT_TL
    for t in timeline:
        yr = datetime.fromtimestamp(t/1000.0, tz=timezone.utc).year
        if cur_y is None: cur_y = yr
        elif yr != cur_y: yr_eq[cur_y] = (ys, eq); cur_y = yr; ys = eq
        to_close = []
        for sym, p in pos.items():
            d = coins[sym]; i = d["map"].get(t)
            if i is None: continue
            hi, lo, cl, a = d["h"][i], d["l"][i], d["c"][i], d["atr"][i]
            entry, rd = p["entry"], p["rd"]
            if hi >= p["sl"]: to_close.append((sym, p["sl"])); continue
            best_r = (entry - lo)/rd; cl_r = (entry - cl)/rd
            if not p["tp1"] and best_r >= 2.0:
                px = entry - 2.0*rd; part = p["orig_not"]*0.40
                net = part*((entry-px)/entry) - part*fee_side*2.0
                eq += net; p["real"] += net; p["not"] -= part; p["tp1"] = True; p["sl"] = entry
            if not p["tp2"] and best_r >= 3.0:
                px = entry - 3.0*rd; part = p["orig_not"]*0.30
                net = part*((entry-px)/entry) - part*fee_side*2.0
                eq += net; p["real"] += net; p["not"] -= part; p["tp2"] = True
            if not p["tp3"] and best_r >= 4.0:
                px = entry - 4.0*rd; part = p["orig_not"]*0.20
                net = part*((entry-px)/entry) - part*fee_side*2.0
                eq += net; p["real"] += net; p["not"] -= part; p["tp3"] = True
            if p["tp1"] and a > 0: p["sl"] = min(p["sl"], cl + 2.0*a)
            p["bars"] += 1
            if p["bars"] >= 6 and cl_r < 0.5 and not p["tp1"]: to_close.append((sym, cl))
        for sym, ex in to_close:
            p = pos.pop(sym)
            net = p["not"]*((p["entry"]-ex)/p["entry"]) - p["not"]*fee_side*2.0
            eq += net; tot = p["real"] + net; trades += 1
            if tot > 0: wins += 1; gp += tot
            else: gl += abs(tot)
            r_tot += tot/p["risk_tl"]; cd[sym] = t + 8*3600*1000
        if eq > peak: peak = eq
        mdd = max(mdd, (peak-eq)/peak*100.0 if peak > 0 else 0.0)
        if eq <= 1000.0 or len(pos) >= 3: continue
        for sym, d in coins.items():
            if len(pos) >= 3: break
            if sym in pos or cd.get(sym, 0) > t: continue
            i = d["map"].get(t)
            if i is None or i < 80: continue
            op, hi, lo, cl, a = d["o"][i], d["h"][i], d["l"][i], d["c"][i], d["atr"][i]
            if cl <= 0 or a <= 0 or hi <= lo: continue
            c24, c48, c72 = d["c"][i-24], d["c"][i-48], d["c"][i-72]
            if c24 <= 0 or c48 <= 0 or c72 <= 0: continue
            if mode in ("PES-1", "PES-5") and (hi-c24)/c24*100 < 20.0: continue
            if mode in ("PES-2", "PES-3") and (hi-c48)/c48*100 < 35.0: continue
            if mode == "PES-4" and (hi-c72)/c72*100 < 50.0: continue
            rng = hi - lo; v_avg = sum(d["v"][i-20:i])/20.0
            wick_ok = any((d["h"][k]-d["l"][k])>0 and (d["h"][k]-max(d["o"][k],d["c"][k]))/(d["h"][k]-d["l"][k])>=0.40 and v_avg>0 and d["v"][k]>=v_avg*1.3 for k in range(i-3, i+1))
            struct_brk = cl < min(d["l"][i-3:i])
            ema_brk = d["e9"][i] < d["e21"][i]
            rsi_div = (max(d["rsi"][i-6:i]) >= 75.0 and d["rsi"][i] < max(d["rsi"][i-6:i]) - 4.0)
            ok = (wick_ok and struct_brk) if mode in ("PES-1","PES-2","PES-4") else ((rsi_div and struct_brk) if mode=="PES-3" else (wick_ok and ema_brk))
            if not ok: continue
            sl = max(d["h"][i-3:i+1]) + 0.5*a; rd = sl - cl
            if rd <= 0 or rd/cl > 0.08 or rd/cl < 0.008: continue
            risk_tl = eq*RISK_PES; notional = min(risk_tl/(rd/cl), eq*3.0*0.30)
            pos[sym] = {"entry":cl,"sl":sl,"rd":rd,"not":notional,"orig_not":notional,"risk_tl":risk_tl,"tp1":False,"tp2":False,"tp3":False,"real":0.0,"bars":0}
    if cur_y is not None: yr_eq[cur_y] = (ys, eq)
    return eq, mdd, trades, wins, (gp/gl if gl > 0 else 9.9), r_tot, yr_eq

coins = {}
for p in sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz"))):
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    ts, o, h, l, c, v = load_1h(p)
    if len(ts) >= 200:
        coins[sym] = {"ts":ts,"map":{ts[i]:i for i in range(len(ts))},"o":o,"h":h,"l":l,"c":c,"v":v,
                      "e9":ema(c,9),"e21":ema(c,21),"rsi":rsi(c,14),"atr":atr(h,l,c,14)}
timeline = sorted(coins["BTC-USDT"]["ts"])[85:]
print(f"PES TESTI | {len(coins)} coin | 2024-11 -> 2026-11 (%0.5 risk)\n")
for mode in ("PES-1", "PES-2", "PES-3", "PES-4", "PES-5"):
    eq, mdd, tr, w, pf, rt, yq = run_pes(coins, timeline, mode, 0.0008)
    _, _, _, _, pf_s, _, _ = run_pes(coins, timeline, mode, 0.0012)
    y25 = ((yq[2025][1]-yq[2025][0])/yq[2025][0]*100) if 2025 in yq else 0
    y26 = ((yq[2026][1]-yq[2026][0])/yq[2026][0]*100) if 2026 in yq else 0
    print(f"{mode} | {tr:3d} isl | WR %{(w/tr*100 if tr else 0):4.1f} | PF {pf:.2f} (1.5x:{pf_s:.2f}) | {rt:+5.1f}R | 30k->{eq:7,.0f} | MDD %{mdd:4.1f} | 2025:{y25:+5.1f}% 2026:{y26:+5.1f}%")
