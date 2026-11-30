#!/usr/bin/env python3
import csv, glob, gzip, math, os
from array import array
from datetime import datetime, timezone

DATA_DIR = "/opt/tradingbot/data/raw_1h_2yil"
COST_SIDE, FUND_DAY = 0.0013, 0.0003

def load_1h(path):
    ts, h, l, c = array("q"), array("d"), array("d"), array("d")
    with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as f:
        r = csv.reader(f); next(r, None)
        for row in r:
            if len(row) < 5: continue
            try: ts.append(int(float(row[0]))); h.append(float(row[2])); l.append(float(row[3])); c.append(float(row[4]))
            except ValueError: continue
    return ts, h, l, c

def sim_csm(coins, timeline, n_side=4, lb_h=336, rebal_h=168, offset_h=0, lev=2.0, sl_pct=0.15, exclude=set(), dca=False):
    eq = inv = peak = (30000.0 if dca else 10000.0)
    mdd = 0.0; lm = 0; t0 = timeline[0]; pos = {}; coin_pnl = {}; q_ret = {}; trades = wins = 0; gp = gl = 0.0
    for step, t in enumerate(timeline):
        if dca:
            m = (t - t0) // (30*24*3600*1000)
            if m > lm: add = 20000.0*(m-lm); eq += add; inv += add; lm = m; peak = max(peak, eq)
        for sym in list(pos.keys()):
            p = pos[sym]; d = coins[sym]; idx = d["map"].get(t)
            if idx is None: continue
            if (d["l"][idx] <= p["sl"]) if p["side"]=="LONG" else (d["h"][idx] >= p["sl"]):
                pos.pop(sym); ex = p["sl"]
                pct = (ex-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-ex)/p["entry"]
                days = max(1/24.0, (t-p["open_ts"])/86400000.0)
                net = p["notional"]*pct - p["notional"]*(COST_SIDE*2.0 + FUND_DAY*days)
                eq += net; trades += 1; coin_pnl[sym] = coin_pnl.get(sym, 0.0) + net
                if net > 0: wins += 1; gp += net
                else: gl += abs(net)
                dt = datetime.fromtimestamp(t/1000.0, tz=timezone.utc); qk = f"{dt.year}Q{(dt.month-1)//3+1}"
                q_ret[qk] = q_ret.get(qk, 0.0) + net
        u = sum(p["notional"]*((coins[s]["c"][coins[s]["map"][t]]-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-coins[s]["c"][coins[s]["map"][t]])/p["entry"])
                for s, p in pos.items() if t in coins[s]["map"])
        cur_eq = eq + u
        if cur_eq > peak: peak = cur_eq
        mdd = max(mdd, (peak-cur_eq)/peak*100.0 if peak > 0 else 0.0)
        if cur_eq <= 500.0: break
        if (step - offset_h) % rebal_h != 0 or step < offset_h: continue
        for sym, p in list(pos.items()):
            d = coins[sym]; idx = d["map"].get(t)
            if idx is None: continue
            cl = d["c"][idx]; pct = (cl-p["entry"])/p["entry"] if p["side"]=="LONG" else (p["entry"]-cl)/p["entry"]
            days = max(1/24.0, (t-p["open_ts"])/86400000.0)
            net = p["notional"]*pct - p["notional"]*(COST_SIDE*2.0 + FUND_DAY*days)
            eq += net; trades += 1; coin_pnl[sym] = coin_pnl.get(sym, 0.0) + net
            if net > 0: wins += 1; gp += net
            else: gl += abs(net)
            dt = datetime.fromtimestamp(t/1000.0, tz=timezone.utc); qk = f"{dt.year}Q{(dt.month-1)//3+1}"
            q_ret[qk] = q_ret.get(qk, 0.0) + net
        pos.clear()
        if eq <= 500.0: break
        scored = []
        for sym, d in coins.items():
            if sym in exclude: continue
            idx = d["map"].get(t)
            if idx is None or idx < lb_h + 5: continue
            c0, c1 = d["c"][idx-lb_h], d["c"][idx]
            if c0 <= 0 or c1 <= 0: continue
            rets = [(d["c"][k]-d["c"][k-4])/d["c"][k-4] for k in range(idx-lb_h+4, idx+1, 4) if d["c"][k-4] > 0]
            if len(rets) < 5: continue
            mr = sum(rets)/len(rets); vol = math.sqrt(sum((x-mr)**2 for x in rets)/len(rets))
            if vol > 1e-6: scored.append(((c1-c0)/c0/vol, sym, c1))
        if len(scored) < n_side*2: continue
        scored.sort(reverse=True); leg_not = eq*lev/(n_side*2)
        for _, sym, cl in scored[:n_side]: pos[sym] = {"side":"LONG","entry":cl,"sl":cl*(1-sl_pct),"notional":leg_not,"open_ts":t}
        for _, sym, cl in scored[-n_side:]: pos[sym] = {"side":"SHORT","entry":cl,"sl":cl*(1+sl_pct),"notional":leg_not,"open_ts":t}
    return eq, inv, mdd, (gp/gl if gl > 0 else 9.9), trades, sum(1 for v in q_ret.values() if v > 0), len(q_ret), coin_pnl

coins = {}
for p in sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz"))):
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    ts, h, l, c = load_1h(p)
    if len(ts) >= 500: coins[sym] = {"ts":ts,"map":{ts[i]:i for i in range(len(ts))},"h":h,"l":l,"c":c}
timeline = sorted(coins["BTC-USDT"]["ts"])[400:]
print(f"v5.0 2F PIYASA-NOTR CSM STRES TESTI | {len(coins)} coin | %0.13/taraf + %0.03/g + %15 SL\n")
eq, inv, mdd, pf, tr, pq, tq, cpnl = sim_csm(coins, timeline, 4, 336, 168, 0, 2.0, 0.15)
print(f"BAZ (4L+4S, 14g, 2x, %15 SL): 10k->{eq:,.0f} ({(eq-inv)/inv*100:+.1f}%) | PF {pf:.2f} | MDD %{mdd:.1f} | Ceyrek {pq}/{tq}")
print("\n(a) PARAMETRE PLATOSU:")
for ns, lb in [(3,336),(5,336),(4,240),(4,504)]:
    e,i,m,p,_,pq2,tq2,_ = sim_csm(coins, timeline, ns, lb, 168, 0, 2.0, 0.15)
    print(f"  {ns}L+{ns}S, {lb//24:2d}g : {(e-i)/i*100:+6.1f}% | PF {p:.2f} | MDD %{m:.1f} | Ceyrek {pq2}/{tq2}")
print("\n(b) 7 FARKLI HAFTA GUNU:")
dr = []
for d_off in range(7):
    e,i,m,p,_,_,_,_ = sim_csm(coins, timeline, 4, 336, 168, d_off*24, 2.0, 0.15)
    rp = (e-i)/i*100; dr.append(rp); print(f"  Gun+{d_off}: {rp:+6.1f}% | PF {p:.2f} | MDD %{m:.1f}")
print(f"  -> Pozitif gun: {sum(1 for x in dr if x > 0)}/7 | Ort: {sum(dr)/7:+.1f}%")
top2 = [k for k,_ in sorted(cpnl.items(), key=lambda x: x[1], reverse=True)[:2]]
e2,i2,m2,p2,_,pq3,tq3,_ = sim_csm(coins, timeline, 4, 336, 168, 0, 2.0, 0.15, exclude=set(top2))
print(f"\n(c) EN IYI 2 COIN ({', '.join(top2)}) SILININCE:")
print(f"  10k->{e2:,.0f} ({(e2-i2)/i2*100:+.1f}%) | PF {p2:.2f} | MDD %{m2:.1f} | Ceyrek {pq3}/{tq3}")
print("\n(d) SENIN PLANIN (30k + 20k/ay, %15 SL):")
for lv in (1.0, 1.5, 2.0):
    ed,idc,md,_,_,_,_,_ = sim_csm(coins, timeline, 4, 336, 168, 0, lv, 0.15, dca=True)
    print(f"  Lev {lv:.1f}x : {ed:9,.0f} / {idc:,.0f} TL ({(ed-idc)/idc*100:+.1f}%) | MDD %{md:.1f}")
