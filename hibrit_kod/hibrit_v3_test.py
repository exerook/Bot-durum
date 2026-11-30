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
    out = [0.0] * len(vals)
    if not vals: return out
    k = 2.0 / (n + 1.0); e = vals[0]; out[0] = e
    for i in range(1, len(vals)):
        e = vals[i] * k + e * (1.0 - k); out[i] = e
    return out

def calc_atr(h, l, c, n=14):
    L = len(c); out = [0.0] * L
    if L < 2: return out
    tr = [0.0] * L; tr[0] = h[0] - l[0]
    for i in range(1, L): tr[i] = max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1]))
    s = sum(tr[:n]) / max(1, min(n, L))
    for i in range(min(n, L)): out[i] = s
    for i in range(n, L): s = (s*(n-1)+tr[i])/n; out[i] = s
    return out

def calc_adx(h, l, c, n=14):
    L = len(c); out = [0.0] * L
    if L <= n * 2: return out
    tr, pdm, mdm = [0.0]*L, [0.0]*L, [0.0]*L
    for i in range(1, L):
        tr[i] = max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1]))
        up, dn = h[i]-h[i-1], l[i-1]-l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    atr, sp, sm = sum(tr[1:n+1]), sum(pdm[1:n+1]), sum(mdm[1:n+1])
    dx = [0.0] * L
    for i in range(n, L):
        if i > n:
            atr = atr - atr/n + tr[i]; sp = sp - sp/n + pdm[i]; sm = sm - sm/n + mdm[i]
        if atr > 0:
            pdi, mdi = 100.0*sp/atr, 100.0*sm/atr
            dx[i] = 100.0*abs(pdi-mdi)/(pdi+mdi) if (pdi+mdi) > 0 else 0.0
    adx = sum(dx[n:2*n])/n; out[2*n-1] = adx
    for i in range(2*n, L): adx = (adx*(n-1)+dx[i])/n; out[i] = adx
    return out

def build_features(path):
    ts, o, h, l, c, v = load_coin(path)
    L = len(ts)
    if L < 300: return None
    atr1 = calc_atr(h, l, c, 14)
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
        "o": o, "h": h, "l": l, "c": c, "v": v, "atr1": atr1,
        "b4_h": b4_h, "b4_l": b4_l, "b4_c": b4_c,
        "e200_4": calc_ema(b4_c, 200), "atr4": calc_atr(b4_h, b4_l, b4_c, 14),
        "adx4": calc_adx(b4_h, b4_l, b4_c, 14), "bar4_of_1h": bar4_of_1h, "is_new4": is_new4,
    }

def run_sim(coins, timeline, cfg, use_dca=False):
    eq = invested = peak_eq = INIT_TL
    max_dd = 0.0; last_add_month = 0
    positions, cooldown, stats = {}, {}, {}
    btc = coins.get("BTC-USDT"); start_ts = timeline[0]; vol_cache = []

    for step, t in enumerate(timeline):
        if use_dca:
            m_idx = (t - start_ts) // (30 * 24 * 3600 * 1000)
            if m_idx > last_add_month:
                add_amt = MONTHLY_ADD_TL * (m_idx - last_add_month)
                eq += add_amt; invested += add_amt; last_add_month = m_idx
                if eq > peak_eq: peak_eq = eq

        to_close = []
        for sym, p in positions.items():
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None: continue
            hi, lo, cl = d["h"][idx], d["l"][idx], d["c"][idx]
            side, entry, r_dist = p["side"], p["entry"], p["r_dist"]
            if (lo <= p["sl"]) if side == "LONG" else (hi >= p["sl"]):
                to_close.append((sym, p["sl"])); continue
            cur_r = ((hi - entry)/r_dist) if side == "LONG" else ((entry - lo)/r_dist)
            if not p["be_done"] and cur_r >= 1.5:
                p["sl"] = max(p["sl"], entry) if side == "LONG" else min(p["sl"], entry)
                p["be_done"] = True
            if p["pool"] == "core" and d["is_new4"][idx]:
                b4 = d["bar4_of_1h"][idx]
                if b4 >= 12 and p["be_done"] and d["atr4"][b4] > 0:
                    atr4 = d["atr4"][b4]
                    if side == "LONG":
                        p["sl"] = max(p["sl"], min(d["b4_l"][b4-10:b4]), d["b4_c"][b4] - 3.0*atr4)
                    else:
                        p["sl"] = min(p["sl"], max(d["b4_h"][b4-10:b4]), d["b4_c"][b4] + 3.0*atr4)
            elif p["pool"] == "runner" and p["be_done"] and d["atr1"][idx] > 0:
                atr1 = d["atr1"][idx]
                if side == "LONG": p["sl"] = max(p["sl"], cl - 2.5*atr1)
                else: p["sl"] = min(p["sl"], cl + 2.5*atr1)

        for sym, exit_px in to_close:
            p = positions.pop(sym)
            side, entry = p["side"], p["entry"]
            pct = (exit_px - entry)/entry if side == "LONG" else (entry - exit_px)/entry
            hrs = max(1.0, (t - p["open_ts"])/3600000.0)
            net = p["notional"]*pct - p["notional"]*(FEE_SIDE*2.0 + FUND_8H*hrs/8.0)
            eq += net
            r_val = ((exit_px - entry)/p["r_dist"]) if side == "LONG" else ((entry - exit_px)/p["r_dist"])
            st = stats.setdefault(p["setup"], [0, 0, 0.0, 0.0])
            st[0] += 1; st[1] += (1 if net > 0 else 0); st[2] += r_val; st[3] += net
            cooldown[sym] = t + 8 * 3600 * 1000

        if eq > peak_eq: peak_eq = eq
        max_dd = max(max_dd, (peak_eq - eq)/peak_eq*100.0 if peak_eq > 0 else 0.0)
        if eq <= 1000.0: break

        if step % 4 == 0 or not vol_cache:
            vl = []
            for sym, d in coins.items():
                idx = d["ts_map"].get(t)
                if idx is None or idx < 220: continue
                uv = sum(d["v"][k]*d["c"][k] for k in range(idx-23, idx+1, 4))*4.0
                vl.append((uv, sym))
            vl.sort(reverse=True); vol_cache = vl

        core_open = sum(1 for p in positions.values() if p["pool"] == "core")
        run_open = sum(1 for p in positions.values() if p["pool"] == "runner")
        if core_open >= cfg["core_slots"] and run_open >= cfg["run_slots"]: continue

        btc_chg1 = 0.0
        if btc is not None:
            bi = btc["ts_map"].get(t)
            if bi is not None and bi >= 2 and btc["c"][bi-1] > 0:
                btc_chg1 = (btc["c"][bi] - btc["c"][bi-1])/btc["c"][bi-1]*100.0

        if core_open < cfg["core_slots"] and cfg["use_core"]:
            for _, sym in vol_cache[:15]:
                if core_open >= cfg["core_slots"]: break
                if sym in positions or cooldown.get(sym, 0) > t: continue
                d = coins[sym]; idx = d["ts_map"].get(t)
                if idx is None or not d["is_new4"][idx]: continue
                b4 = d["bar4_of_1h"][idx]
                if b4 < 205: continue
                cl = d["b4_c"][b4]; adx4, atr4, e200 = d["adx4"][b4], d["atr4"][b4], d["e200_4"][b4]
                if adx4 >= cfg["adx_min"] and atr4 > 0 and e200 > 0:
                    d_hi, d_lo = max(d["b4_h"][b4-20:b4]), min(d["b4_l"][b4-20:b4])
                    side = None
                    if cl > d_hi and cl > e200 and (cl - d_hi)/d_hi <= 0.03 and btc_chg1 > -1.5: side = "LONG"
                    elif cl < d_lo and cl < e200 and (d_lo - cl)/d_lo <= 0.03 and btc_chg1 < 1.5: side = "SHORT"
                    if side:
                        r_dist = min(2.5*atr4, cl*0.07)
                        if r_dist/cl >= 0.01:
                            notional = min((eq*cfg["core_risk"])/(r_dist/cl), eq*cfg["core_lev"]/cfg["core_slots"])
                            positions[sym] = {"pool":"core","setup":"4h_trend_kirilim","side":side,"entry":cl,
                                "sl":cl-r_dist if side=="LONG" else cl+r_dist,"r_dist":r_dist,"notional":notional,"open_ts":t,"be_done":False}
                            core_open += 1

        if run_open < cfg["run_slots"]:
            for uv24, sym in vol_cache[15:]:
                if run_open >= cfg["run_slots"]: break
                if uv24 < 5_000_000.0 or sym in positions or cooldown.get(sym, 0) > t: continue
                d = coins[sym]; idx = d["ts_map"].get(t)
                if idx is None or idx < 25: continue
                cl, op, hi, lo, c24 = d["c"][idx], d["o"][idx], d["h"][idx], d["l"][idx], d["c"][idx-24]
                if c24 <= 0 or d["atr1"][idx] <= 0: continue
                chg24 = (cl - c24)/c24*100.0; body = abs(cl - op)
                if abs(chg24) >= cfg["para_pct"] and body > 0:
                    up_w, dn_w = hi - max(op, cl), min(op, cl) - lo
                    side = None; r_dist = 0.0
                    if chg24 >= cfg["para_pct"] and cl < op and up_w >= 2.0*body and 0.4 <= (hi-cl)/hi*100 <= 4.5:
                        side = "SHORT"; r_dist = min(hi*1.005 - cl, cl*0.06)
                    elif chg24 <= -cfg["para_pct"] and cl > op and dn_w >= 2.0*body and 0.4 <= (cl-lo)/lo*100 <= 4.5:
                        side = "LONG"; r_dist = min(cl - lo*0.995, cl*0.06)
                    if side and r_dist > 0:
                        notional = min((eq*cfg["para_risk"])/(r_dist/cl), eq*cfg["para_cap"])
                        positions[sym] = {"pool":"runner","setup":"parabolik_fitil","side":side,"entry":cl,
                            "sl":cl-r_dist if side=="LONG" else cl+r_dist,"r_dist":r_dist,"notional":notional,"open_ts":t,"be_done":False}
                        run_open += 1

    return eq, invested, max_dd, stats

files = sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz")))
coins = {}
for p in files:
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    f = build_features(p)
    if f: coins[sym] = f
timeline = sorted(coins["BTC-USDT"]["ts"])[220:]
print(f"Coin: {len(coins)} | 2024-11-12 -> 2026-11-22\n")

for name, cfg in [
    ("V3-A: 4h Trend (ADX22, %1) + Parabolik (%30, %1)", dict(
        use_core=True, core_slots=3, core_risk=0.01, core_lev=2.0, adx_min=22.0,
        run_slots=2, para_pct=30.0, para_risk=0.01, para_cap=0.35)),
    ("V3-B: 4h Trend (ADX25, %1.5) + Parabolik (%25, %1.5)", dict(
        use_core=True, core_slots=3, core_risk=0.015, core_lev=3.0, adx_min=25.0,
        run_slots=2, para_pct=25.0, para_risk=0.015, para_cap=0.45)),
    ("V3-C: Sadece Parabolik Fitil (%25, %2 risk, 3 slot)", dict(
        use_core=False, core_slots=0, core_risk=0.0, core_lev=1.0, adx_min=25.0,
        run_slots=3, para_pct=25.0, para_risk=0.02, para_cap=0.50)),
]:
    e1, i1, m1, st1 = run_sim(coins, timeline, cfg, use_dca=False)
    e2, i2, m2, _ = run_sim(coins, timeline, cfg, use_dca=True)
    print("=" * 54)
    print(name)
    print("=" * 54)
    print(f"  30k Eklemesiz : {e1:9,.0f} TL ({(e1-i1)/i1*100:+6.1f}%) | MDD %{m1:.1f}")
    print(f"  30k + 20k/ay  : {e2:9,.0f} TL / 510k ({(e2-i2)/i2*100:+6.1f}%) | MDD %{m2:.1f}")
    for k, (cnt, w, rs, pnl) in sorted(st1.items()):
        wr = (w/cnt*100) if cnt else 0
        print(f"    - {k:18s}: {cnt:4d} isl | WR %{wr:4.1f} | {rs:+6.1f}R | {pnl:+9,.0f} TL")
    print()
