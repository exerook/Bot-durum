#!/usr/bin/env python3
import csv, glob, gzip, os
from array import array
from datetime import datetime, timezone

DATA_DIR = "/opt/tradingbot/data/raw_1h_80"
FEE_SIDE = 0.0008
FUND_8H = 0.0001
INIT_TL = 30000.0
RISK_EV = 0.002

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

def atr(h, l, c, n=14):
    L = len(c); out = [0.0]*L
    if L < 2: return out
    tr = [h[0]-l[0]] + [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, L)]
    s = sum(tr[:n])/max(1, min(n, L))
    for i in range(min(n, L)): out[i] = s
    for i in range(n, L): s = (s*(n-1)+tr[i])/n; out[i] = s
    return out

def sim(coins, timeline, use_retest=True):
    eq = peak = INIT_TL; mdd = 0.0; pos = {}; cd = {}; pending = {}
    trades = wins = 0; r_tot = 0.0; yr_eq = {}; cur_y = None; ys = INIT_TL
    for t in timeline:
        yr = datetime.fromtimestamp(t/1000.0, tz=timezone.utc).year
        if cur_y is None: cur_y = yr
        elif yr != cur_y: yr_eq[cur_y] = (ys, eq); cur_y = yr; ys = eq
        to_close = []
        for sym, p in pos.items():
            d = coins[sym]; i = d["map"].get(t)
            if i is None: continue
            hi, lo, cl, a = d["h"][i], d["l"][i], d["c"][i], d["atr"][i]
            side, entry, rd = p["side"], p["entry"], p["rd"]
            if (lo <= p["sl"]) if side=="LONG" else (hi >= p["sl"]): to_close.append((sym, p["sl"])); continue
            cur_r = ((hi-entry)/rd) if side=="LONG" else ((entry-lo)/rd)
            cl_r = ((cl-entry)/rd) if side=="LONG" else ((entry-cl)/rd)
            if not p["tp1"] and cur_r >= 2.0:
                px = entry+2.0*rd if side=="LONG" else entry-2.0*rd
                part = p["orig_not"]*0.40
                net = part*(abs(px-entry)/entry) - part*FEE_SIDE*2.0
                eq += net; p["real"] += net; p["not"] -= part; p["tp1"] = True; p["sl"] = entry
            if not p["tp2"] and cur_r >= 3.0:
                px = entry+3.0*rd if side=="LONG" else entry-3.0*rd
                part = p["orig_not"]*0.30
                net = part*(abs(px-entry)/entry) - part*FEE_SIDE*2.0
                eq += net; p["real"] += net; p["not"] -= part; p["tp2"] = True
            if p["tp1"] and a > 0:
                if side=="LONG": p["sl"] = max(p["sl"], cl - 2.5*a)
                else: p["sl"] = min(p["sl"], cl + 2.5*a)
            p["bars"] += 1
            if p["bars"] >= 8 and cl_r < 0.5 and not p["tp1"]: to_close.append((sym, cl))
        for sym, ex in to_close:
            p = pos.pop(sym)
            pct = (ex-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-ex)/p["entry"]
            hrs = max(1.0, (t-p["open_ts"])/3600000.0)
            net = p["not"]*pct - p["not"]*(FEE_SIDE*2.0 + FUND_8H*hrs/8.0)
            eq += net; tot = p["real"] + net
            trades += 1; wins += (1 if tot > 0 else 0); r_tot += tot/p["risk_tl"]; cd[sym] = t + 8*3600*1000
        if eq > peak: peak = eq
        mdd = max(mdd, (peak-eq)/peak*100.0 if peak > 0 else 0.0)
        if eq <= 1000.0 or len(pos) >= 2: continue
        if use_retest:
            for sym in list(pending.keys()):
                if len(pos) >= 2: break
                pend = pending[sym]
                if t > pend["exp_t"] or sym in pos: pending.pop(sym, None); continue
                d = coins[sym]; i = d["map"].get(t)
                if i is None: continue
                hi, lo, cl, a = d["h"][i], d["l"][i], d["c"][i], d["atr"][i]
                lvl = pend["lvl"]; ok = False; rd = 0.0
                if pend["side"]=="LONG" and lo <= lvl*1.005 and cl > lvl: ok = True; rd = min(max(cl-(lo-0.5*a), cl*0.008), cl*0.06)
                elif pend["side"]=="SHORT" and hi >= lvl*0.995 and cl < lvl: ok = True; rd = min(max((hi+0.5*a)-cl, cl*0.008), cl*0.06)
                if ok and rd > 0:
                    pending.pop(sym, None); risk_tl = eq*RISK_EV
                    notional = min(risk_tl/(rd/cl), eq*3.0*0.25)
                    pos[sym] = {"side":pend["side"],"entry":cl,"sl":cl-rd if pend["side"]=="LONG" else cl+rd,"rd":rd,"not":notional,"orig_not":notional,"risk_tl":risk_tl,"open_ts":t,"tp1":False,"tp2":False,"real":0.0,"bars":0}
        if len(pos) >= 2: continue
        for sym, d in coins.items():
            if len(pos) >= 2: break
            if sym in pos or sym in pending or cd.get(sym, 0) > t: continue
            i = d["map"].get(t)
            if i is None or i < 65: continue
            cl, a = d["c"][i], d["atr"][i]
            if cl <= 0 or a <= 0: continue
            v_avg = sum(d["v"][i-20:i])/20.0
            if v_avg <= 0 or d["v"][i] < v_avg*2.0: continue
            hi12, lo12 = max(d["h"][i-12:i]), min(d["l"][i-12:i])
            hi48, lo48 = max(d["h"][i-60:i-12]), min(d["l"][i-60:i-12])
            if (hi12-lo12) >= 0.70*(hi48-lo48): continue
            side, lvl = ("LONG", hi12) if cl > hi12 else (("SHORT", lo12) if cl < lo12 else (None, 0.0))
            if not side: continue
            if use_retest: pending[sym] = {"side":side,"lvl":lvl,"exp_t":t+3*3600*1000}
            else:
                rd = min(max(2.0*a, cl*0.01), cl*0.06); risk_tl = eq*RISK_EV
                notional = min(risk_tl/(rd/cl), eq*3.0*0.25)
                pos[sym] = {"side":side,"entry":cl,"sl":cl-rd if side=="LONG" else cl+rd,"rd":rd,"not":notional,"orig_not":notional,"risk_tl":risk_tl,"open_ts":t,"tp1":False,"tp2":False,"real":0.0,"bars":0}
    if cur_y is not None: yr_eq[cur_y] = (ys, eq)
    return eq, mdd, trades, wins, r_tot, yr_eq

coins = {}
for p in sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz"))):
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    ts, o, h, l, c, v = load_1h(p)
    if len(ts) >= 200: coins[sym] = {"ts":ts,"map":{ts[i]:i for i in range(len(ts))},"o":o,"h":h,"l":l,"c":c,"v":v,"atr":atr(h,l,c,14)}
timeline = sorted(coins["BTC-USDT"]["ts"])[70:]
print(f"Coin: {len(coins)} | Donem: 2024-11 -> 2026-11 (2 Yil, %0.20 risk)\n")
for lbl, ret in [("1) EVENT_BREAKOUT (Retest Teyitli)", True), ("2) EVENT_BREAKOUT (Direkt Kirilim)", False)]:
    eq, mdd, tr, w, rt, yq = sim(coins, timeline, use_retest=ret)
    print("="*50); print(lbl); print("="*50)
    print(f"Islem: {tr} | WR: %{(w/tr*100 if tr else 0):.1f} | Net R: {rt:+.1f}R")
    print(f"30.000 TL -> {eq:,.0f} TL ({(eq-INIT_TL)/INIT_TL*100:+.1f}%) | MDD: %{mdd:.1f}")
    for y, (s, e) in sorted(yq.items()): print(f"  {y}: {s:,.0f} -> {e:,.0f} ({(e-s)/s*100:+.1f}%)")
    print()
