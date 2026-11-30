#!/usr/bin/env python3
import csv, glob, gzip, os
from array import array
from datetime import datetime, timezone

DATA_DIR = "/opt/tradingbot/data/raw_15m_2y"
FEE_SIDE = 0.0008
INIT_TL = 30000.0
RISK_C = 0.003

def load_15m(path):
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

coins = {}
for p in sorted(glob.glob(os.path.join(DATA_DIR, "*_15m.csv.gz"))):
    sym = os.path.basename(p).replace("_15m.csv.gz", "")
    ts, o, h, l, c, v = load_15m(p)
    if len(ts) >= 200:
        coins[sym] = {"ts":ts,"map":{ts[i]:i for i in range(len(ts))},"o":o,"h":h,"l":l,"c":c,"v":v,
                      "e9":ema(c,9),"e21":ema(c,21),"rsi":rsi(c,14),"atr":atr(h,l,c,14)}

timeline = sorted(coins["BTC-USDT"]["ts"])[60:]
btc = coins["BTC-USDT"]
eq = peak = INIT_TL; mdd = 0.0; pos = {}; cd = {}; trades = wins = 0; r_tot = 0.0

for t in timeline:
    bi = btc["map"].get(t)
    shock = bool(bi and bi >= 1 and btc["c"][bi-1] > 0 and abs(btc["c"][bi]-btc["c"][bi-1])/btc["c"][bi-1] >= 0.03)
    to_close = []
    for sym, p in pos.items():
        d = coins[sym]; i = d["map"].get(t)
        if i is None: continue
        hi, lo, cl, a = d["h"][i], d["l"][i], d["c"][i], d["atr"][i]
        side, entry, rd = p["side"], p["entry"], p["rd"]
        if (lo <= p["sl"]) if side=="LONG" else (hi >= p["sl"]): to_close.append((sym, p["sl"])); continue
        cur_r = ((hi-entry)/rd) if side=="LONG" else ((entry-lo)/rd)
        cl_r = ((cl-entry)/rd) if side=="LONG" else ((entry-cl)/rd)
        if not p["tp1"] and cur_r >= 1.5:
            px = entry+1.5*rd if side=="LONG" else entry-1.5*rd
            part = p["orig_not"]*0.40
            net = part*(abs(px-entry)/entry) - part*FEE_SIDE*2.0
            eq += net; p["real"] += net; p["not"] -= part; p["tp1"] = True; p["sl"] = entry
        if not p["tp2"] and cur_r >= 2.5:
            px = entry+2.5*rd if side=="LONG" else entry-2.5*rd
            part = p["orig_not"]*0.30
            net = part*(abs(px-entry)/entry) - part*FEE_SIDE*2.0
            eq += net; p["real"] += net; p["not"] -= part; p["tp2"] = True
        if p["tp1"] and a > 0:
            if side=="LONG": p["sl"] = max(p["sl"], cl - 2.0*a)
            else: p["sl"] = min(p["sl"], cl + 2.0*a)
        p["bars"] += 1
        if p["bars"] >= 6 and cl_r < 0.5 and not p["tp1"]: to_close.append((sym, cl))
    for sym, ex in to_close:
        p = pos.pop(sym)
        pct = (ex-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-ex)/p["entry"]
        net = p["not"]*pct - p["not"]*FEE_SIDE*2.0
        eq += net; tot = p["real"] + net
        trades += 1; wins += (1 if tot > 0 else 0); r_tot += tot/p["risk_tl"]; cd[sym] = t + 4*3600*1000
    if eq > peak: peak = eq
    mdd = max(mdd, (peak-eq)/peak*100.0 if peak > 0 else 0.0)
    if shock or len(pos) >= 2: continue
    for sym, d in coins.items():
        if len(pos) >= 2: break
        if sym in pos or cd.get(sym, 0) > t: continue
        i = d["map"].get(t)
        if i is None or i < 30: continue
        cl, a = d["c"][i], d["atr"][i]
        if a <= 0 or cl <= 0: continue
        v_avg = sum(d["v"][i-20:i])/20.0
        if v_avg <= 0 or d["v"][i] < v_avg*1.8: continue
        hh, ll, rv = max(d["h"][i-12:i]), min(d["l"][i-12:i]), d["rsi"][i]
        side = "LONG" if (cl > hh and d["e9"][i] > d["e21"][i] and 52 <= rv <= 70 and (cl-hh) <= 0.3*a) else (
               "SHORT" if (cl < ll and d["e9"][i] < d["e21"][i] and 30 <= rv <= 48 and (ll-cl) <= 0.3*a) else None)
        if side:
            rd = min(max(1.8*a, cl*0.008), cl*0.05)
            risk_tl = eq*RISK_C; notional = min(risk_tl/(rd/cl), eq*3.0*0.35)
            pos[sym] = {"side":side,"entry":cl,"sl":cl-rd if side=="LONG" else cl+rd,"rd":rd,"not":notional,"orig_not":notional,"risk_tl":risk_tl,"tp1":False,"tp2":False,"real":0.0,"bars":0}

d0 = datetime.fromtimestamp(timeline[0]/1000, tz=timezone.utc).strftime("%Y-%m-%d")
d1 = datetime.fromtimestamp(timeline[-1]/1000, tz=timezone.utc).strftime("%Y-%m-%d")
print(f"C_MOMENTUM_HUNTER | {len(coins)} coin | {d0} -> {d1}")
print(f"Islem: {trades} | WR: %{(wins/trades*100 if trades else 0):.1f} | Net R: {r_tot:+.1f}R")
print(f"30.000 TL -> {eq:,.0f} TL ({(eq-INIT_TL)/INIT_TL*100:+.1f}%) | MDD: %{mdd:.1f}")
