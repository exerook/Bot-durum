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
        r = csv.reader(f)
        next(r, None)
        for row in r:
            if len(row) < 6: continue
            try:
                t = int(float(row[0]))
                op, hi, lo, cl, vo = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            except ValueError:
                continue
            ts.append(t); o.append(op); h.append(hi); l.append(lo); c.append(cl); v.append(vo)
    return ts, o, h, l, c, v

def calc_ema(vals, n):
    out = [0.0] * len(vals)
    if not vals: return out
    k = 2.0 / (n + 1.0)
    e = vals[0]; out[0] = e
    for i in range(1, len(vals)):
        e = vals[i] * k + e * (1.0 - k)
        out[i] = e
    return out

def calc_rsi(vals, n=14):
    L = len(vals); out = [50.0] * L
    if L <= n: return out
    ag = al = 0.0
    for i in range(1, n + 1):
        d = vals[i] - vals[i - 1]
        if d > 0: ag += d
        else: al -= d
    ag /= n; al /= n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(n + 1, L):
        d = vals[i] - vals[i - 1]
        ag = (ag * (n - 1) + (d if d > 0 else 0.0)) / n
        al = (al * (n - 1) + (-d if d < 0 else 0.0)) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out

def calc_atr(h, l, c, n=14):
    L = len(c); out = [0.0] * L
    if L < 2: return out
    tr = [0.0] * L; tr[0] = h[0] - l[0]
    for i in range(1, L):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    s = sum(tr[:n]) / max(1, min(n, L))
    for i in range(min(n, L)): out[i] = s
    for i in range(n, L):
        s = (s * (n - 1) + tr[i]) / n
        out[i] = s
    return out

def calc_adx(h, l, c, n=14):
    L = len(c); out = [0.0] * L
    if L <= n * 2: return out
    tr, pdm, mdm = [0.0] * L, [0.0] * L, [0.0] * L
    for i in range(1, L):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    atr, sp, sm = sum(tr[1:n+1]), sum(pdm[1:n+1]), sum(mdm[1:n+1])
    dx = [0.0] * L
    for i in range(n, L):
        if i > n:
            atr = atr - atr / n + tr[i]
            sp = sp - sp / n + pdm[i]
            sm = sm - sm / n + mdm[i]
        if atr > 0:
            pdi, mdi = 100.0 * sp / atr, 100.0 * sm / atr
            dx[i] = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
    adx = sum(dx[n:2*n]) / n; out[2*n - 1] = adx
    for i in range(2 * n, L):
        adx = (adx * (n - 1) + dx[i]) / n
        out[i] = adx
    return out

def build_coin_features(path):
    ts, o, h, l, c, v = load_coin(path)
    L = len(ts)
    if L < 300: return None
    ema9, ema21, rsi1, atr1 = calc_ema(c, 9), calc_ema(c, 21), calc_rsi(c, 14), calc_atr(h, l, c, 14)
    b4_h, b4_l, b4_c, bar4_of_1h = [], [], [], [-1] * L
    cur_b = -1
    for i in range(L):
        bk = ts[i] // 14400000
        if bk != cur_b:
            cur_b = bk; b4_h.append(h[i]); b4_l.append(l[i]); b4_c.append(c[i])
        else:
            if h[i] > b4_h[-1]: b4_h[-1] = h[i]
            if l[i] < b4_l[-1]: b4_l[-1] = l[i]
            b4_c[-1] = c[i]
        bar4_of_1h[i] = len(b4_c) - 2
    return {
        "ts": ts, "ts_map": {ts[i]: i for i in range(L)},
        "o": o, "h": h, "l": l, "c": c, "v": v,
        "ema9": ema9, "ema21": ema21, "rsi1": rsi1, "atr1": atr1,
        "b4_h": b4_h, "b4_l": b4_l, "b4_c": b4_c,
        "e20_4": calc_ema(b4_c, 20), "e50_4": calc_ema(b4_c, 50), "e200_4": calc_ema(b4_c, 200),
        "atr4": calc_atr(b4_h, b4_l, b4_c, 14), "adx4": calc_adx(b4_h, b4_l, b4_c, 14),
        "bar4_of_1h": bar4_of_1h,
    }

def simulate(coins, timeline, use_dca=False):
    eq = invested = peak_eq = yr_peak = yr_start_eq = INIT_TL
    max_dd = yr_mdd = yr_added = 0.0
    yr_trades = last_add_month = 0
    cur_year = None
    positions, cooldown, stats, yearly = {}, {}, {}, {}
    btc = coins.get("BTC-USDT")
    start_ts = timeline[0]

    for t in timeline:
        yr = datetime.fromtimestamp(t / 1000.0, tz=timezone.utc).year
        if cur_year is None:
            cur_year = yr
        elif yr != cur_year:
            yearly[cur_year] = (yr_start_eq, eq, yr_added, yr_trades, yr_mdd)
            cur_year = yr; yr_start_eq = yr_peak = eq; yr_mdd = yr_added = 0.0; yr_trades = 0

        if use_dca:
            m_idx = (t - start_ts) // (30 * 24 * 3600 * 1000)
            if m_idx > last_add_month:
                add_amt = MONTHLY_ADD_TL * (m_idx - last_add_month)
                eq += add_amt; invested += add_amt; yr_added += add_amt; last_add_month = m_idx
                if eq > peak_eq: peak_eq = eq
                if eq > yr_peak: yr_peak = eq

        to_close = []
        for sym, p in positions.items():
            d = coins[sym]; idx = d["ts_map"].get(t)
            if idx is None: continue
            hi, lo, cl, atr_now = d["h"][idx], d["l"][idx], d["c"][idx], d["atr1"][idx]
            entry, r_dist, side = p["entry"], p["r_dist"], p["side"]
            if (lo <= p["sl"]) if side == "LONG" else (hi >= p["sl"]):
                to_close.append((sym, p["sl"])); continue
            if p["tp"] is not None and ((hi >= p["tp"]) if side == "LONG" else (lo <= p["tp"])):
                to_close.append((sym, p["tp"])); continue
            cur_r = ((hi - entry) / r_dist) if side == "LONG" else ((entry - lo) / r_dist)
            close_r = ((cl - entry) / r_dist) if side == "LONG" else ((entry - cl) / r_dist)
            if not p["partial_done"] and cur_r >= 1.0:
                tp1 = entry + r_dist if side == "LONG" else entry - r_dist
                half = p["notional"] * 0.5
                net = half * (abs(tp1 - entry) / entry) - half * FEE_SIDE * 2.0
                eq += net; p["realized_tl"] += net; p["realized_r"] += 0.5
                p["notional"] *= 0.5; p["partial_done"] = True; p["sl"] = entry
                st = stats.setdefault(p["setup"], [0, 0, 0.0, 0.0]); st[3] += net
            elif not p["shield_done"] and cur_r >= 0.6:
                p["sl"] = entry - 0.5 * r_dist if side == "LONG" else entry + 0.5 * r_dist
                p["shield_done"] = True
            if p["partial_done"] and atr_now > 0:
                if side == "LONG": p["sl"] = max(p["sl"], cl - 2.0 * atr_now)
                else: p["sl"] = min(p["sl"], cl + 2.0 * atr_now)
            if (t - p["open_ts"]) >= 24 * 3600 * 1000 and close_r < 0.3 and not p["partial_done"]:
                to_close.append((sym, cl))

        for sym, exit_px in to_close:
            p = positions.pop(sym)
            side, entry = p["side"], p["entry"]
            pct = (exit_px - entry) / entry if side == "LONG" else (entry - exit_px) / entry
            hrs = max(1.0, (t - p["open_ts"]) / 3600000.0)
            net = p["notional"] * pct - p["notional"] * (FEE_SIDE * 2.0 + FUND_8H * hrs / 8.0)
            eq += net
            rem_r = ((exit_px - entry) / p["r_dist"]) if side == "LONG" else ((entry - exit_px) / p["r_dist"])
            tot_r = p["realized_r"] + (0.5 * rem_r if p["partial_done"] else rem_r)
            tot_tl = p["realized_tl"] + net
            st = stats.setdefault(p["setup"], [0, 0, 0.0, 0.0])
            st[0] += 1; st[1] += (1 if tot_tl > 0 else 0); st[2] += tot_r; st[3] += net
            yr_trades += 1; cooldown[sym] = t + 4 * 3600 * 1000

        if eq > peak_eq: peak_eq = eq
        max_dd = max(max_dd, (peak_eq - eq) / peak_eq * 100.0 if peak_eq > 0 else 0.0)
        if eq > yr_peak: yr_peak = eq
        yr_mdd = max(yr_mdd, (yr_peak - eq) / yr_peak * 100.0 if yr_peak > 0 else 0.0)
        if eq <= 1000.0: break

        core_open = sum(1 for p in positions.values() if p["pool"] == "core")
        run_open = sum(1 for p in positions.values() if p["pool"] == "runner")
        if core_open >= 2 and run_open >= 1: continue

        btc_chg1 = 0.0
        if btc is not None:
            bi = btc["ts_map"].get(t)
            if bi is not None and bi >= 2 and btc["c"][bi - 1] > 0:
                btc_chg1 = (btc["c"][bi] - btc["c"][bi - 1]) / btc["c"][bi - 1] * 100.0

        vol_list = []
        for sym, d in coins.items():
            idx = d["ts_map"].get(t)
            if idx is None or idx < 220: continue
            uv = sum(d["v"][k] * d["c"][k] for k in range(idx - 23, idx + 1, 4)) * 4.0
            vol_list.append((uv, sym, idx))
        vol_list.sort(reverse=True)

        if core_open < 2:
            for _, sym, idx in vol_list[:15]:
                if core_open >= 2: break
                if sym in positions or cooldown.get(sym, 0) > t: continue
                d = coins[sym]; b4 = d["bar4_of_1h"][idx]
                if b4 < 205: continue
                cl = d["c"][idx]
                adx4, atr4, e200 = d["adx4"][b4], d["atr4"][b4], d["e200_4"][b4]
                if adx4 >= 20.0 and atr4 > 0 and e200 > 0:
                    d_hi, d_lo = max(d["b4_h"][b4-20:b4]), min(d["b4_l"][b4-20:b4])
                    side = None
                    if cl > d_hi and cl > e200 and (cl - d_hi) / d_hi <= 0.03 and btc_chg1 > -1.2: side = "LONG"
                    elif cl < d_lo and cl < e200 and (d_lo - cl) / d_lo <= 0.03 and btc_chg1 < 1.2: side = "SHORT"
                    if side:
                        r_dist = min(2.5 * atr4, cl * 0.06)
                        if r_dist / cl >= 0.008:
                            notional = min((eq * 0.01) / (r_dist / cl), eq * 3.0 * 0.45)
                            positions[sym] = {"pool":"core","setup":"hacimli_kirilim","side":side,"entry":cl,
                                "sl":cl-r_dist if side=="LONG" else cl+r_dist,"tp":None,"r_dist":r_dist,
                                "notional":notional,"open_ts":t,"partial_done":False,"shield_done":False,"realized_tl":0.0,"realized_r":0.0}
                            core_open += 1; continue
                e20, e50, rsi = d["e20_4"][b4], d["e50_4"][b4], d["rsi1"][idx]
                v_avg = sum(d["v"][idx-20:idx]) / 20.0
                if v_avg > 0 and (d["v"][idx] / v_avg) >= 0.85 and d["atr1"][idx] > 0:
                    cu = d["ema9"][idx] > d["ema21"][idx] and d["ema9"][idx-1] <= d["ema21"][idx-1]
                    cd = d["ema9"][idx] < d["ema21"][idx] and d["ema9"][idx-1] >= d["ema21"][idx-1]
                    side = None
                    if e20 > e50 and 38.0 <= rsi <= 56.0 and cu and btc_chg1 > -1.2: side = "LONG"
                    elif e20 < e50 and 44.0 <= rsi <= 62.0 and cd and btc_chg1 < 1.2: side = "SHORT"
                    if side:
                        r_dist = min(max(1.5 * d["atr1"][idx], cl * 0.008), cl * 0.06)
                        notional = min((eq * 0.01) / (r_dist / cl), eq * 3.0 * 0.45)
                        positions[sym] = {"pool":"core","setup":"trend_geri_cekilme","side":side,"entry":cl,
                            "sl":cl-r_dist if side=="LONG" else cl+r_dist,"tp":cl+2.5*r_dist if side=="LONG" else cl-2.5*r_dist,
                            "r_dist":r_dist,"notional":notional,"open_ts":t,"partial_done":False,"shield_done":False,"realized_tl":0.0,"realized_r":0.0}
                        core_open += 1

        if run_open < 1:
            for uv24, sym, idx in vol_list[15:]:
                if run_open >= 1: break
                if uv24 < 5_000_000.0 or sym in positions or cooldown.get(sym, 0) > t: continue
                d = coins[sym]
                cl, op, hi, lo, c24 = d["c"][idx], d["o"][idx], d["h"][idx], d["l"][idx], d["c"][idx-24]
                if c24 <= 0 or d["atr1"][idx] <= 0: continue
                chg24 = (cl - c24) / c24 * 100.0
                v_avg = sum(d["v"][idx-20:idx]) / 20.0
                v_rat = d["v"][idx] / v_avg if v_avg > 0 else 0.0
                body = abs(cl - op)
                if v_rat >= 2.2 and 4.0 <= abs(chg24) <= 30.0 and body > 0:
                    hi20, lo20 = max(d["h"][idx-20:idx]), min(d["l"][idx-20:idx])
                    side = None
                    if chg24 > 0 and cl > hi20 and cl > op and (hi - cl) <= 0.6 * body and btc_chg1 > -1.2: side = "LONG"
                    elif chg24 < 0 and cl < lo20 and cl < op and (cl - lo) <= 0.6 * body and btc_chg1 < 1.2: side = "SHORT"
                    if side:
                        r_dist = min(max(1.8 * d["atr1"][idx], cl * 0.012), cl * 0.06)
                        notional = min((eq * 0.005) / (r_dist / cl), eq * 0.10)
                        positions[sym] = {"pool":"runner","setup":"firsat_cebi_runner","side":side,"entry":cl,
                            "sl":cl-r_dist if side=="LONG" else cl+r_dist,"tp":None,"r_dist":r_dist,
                            "notional":notional,"open_ts":t,"partial_done":False,"shield_done":False,"realized_tl":0.0,"realized_r":0.0}
                        run_open += 1; continue
                if abs(chg24) >= 30.0 and body > 0:
                    up_w, dn_w = hi - max(op, cl), min(op, cl) - lo
                    side = None; r_dist = 0.0
                    if chg24 >= 30.0 and cl < op and up_w >= 2.0 * body and 0.4 <= (hi - cl)/hi*100 <= 4.5:
                        side = "SHORT"; r_dist = min(hi * 1.005 - cl, cl * 0.06)
                    elif chg24 <= -30.0 and cl > op and dn_w >= 2.0 * body and 0.4 <= (cl - lo)/lo*100 <= 4.5:
                        side = "LONG"; r_dist = min(cl - lo * 0.995, cl * 0.06)
                    if side and r_dist > 0:
                        notional = min((eq * 0.005) / (r_dist / cl), eq * 0.10)
                        positions[sym] = {"pool":"runner","setup":"parabolik_fitil_donusu","side":side,"entry":cl,
                            "sl":cl-r_dist if side=="LONG" else cl+r_dist,"tp":None,"r_dist":r_dist,
                            "notional":notional,"open_ts":t,"partial_done":False,"shield_done":False,"realized_tl":0.0,"realized_r":0.0}
                        run_open += 1

    if cur_year is not None:
        yearly[cur_year] = (yr_start_eq, eq, yr_added, yr_trades, yr_mdd)
    return eq, invested, max_dd, stats, yearly

files = sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz")))
coins = {}
for p in files:
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    f = build_coin_features(p)
    if f: coins[sym] = f
timeline = sorted(coins["BTC-USDT"]["ts"])[220:]
d0 = datetime.fromtimestamp(timeline[0]/1000, tz=timezone.utc).strftime("%Y-%m-%d")
d1 = datetime.fromtimestamp(timeline[-1]/1000, tz=timezone.utc).strftime("%Y-%m-%d")
print(f"Coin: {len(coins)} | Donem: {d0} -> {d1} ({len(timeline)} saat)\n")

for label, dca in [
    ("SENARYO 1: 30.000 TL (Eklemesiz - Saf Strateji)", False),
    ("SENARYO 2: 30.000 TL + Her Ay 20.000 TL Ekleme", True),
]:
    eq, inv, mdd, stats, yearly = simulate(coins, timeline, use_dca=dca)
    print("=" * 50)
    print(label)
    print("=" * 50)
    print(f"Toplam Yatirilan : {inv:,.0f} TL")
    print(f"Final Bakiye     : {eq:,.0f} TL")
    print(f"Net Kar / Zarar  : {eq-inv:+,.0f} TL ({(eq-inv)/inv*100:+.1f}%)")
    print(f"Max Dusus (MDD)  : %{mdd:.1f}")
    print("Yillik:")
    for yr, (s, e, a, tr, ym) in sorted(yearly.items()):
        print(f"  {yr}: Bas={s:,.0f} + Ek={a:,.0f} -> Son={e:,.0f} | Kar={e-s-a:+,.0f} | {tr} isl | MDD=%{ym:.1f}")
    if not dca:
        print("Kurulum Karnesi:")
        for k, (cnt, w, rs, pnl) in sorted(stats.items()):
            wr = (w/cnt*100) if cnt else 0
            print(f"  {k:22s}: {cnt:4d} isl | WR %{wr:4.1f} | {rs:+6.1f}R | {pnl:+9,.0f} TL")
    print()
