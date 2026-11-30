#!/usr/bin/env python3
import csv, glob, gzip, os
from array import array
from datetime import datetime, timezone

DATA_DIR = "/opt/tradingbot/data/raw_1h_80"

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

def med(arr):
    if not arr: return 0.0
    s = sorted(arr); m = len(s)//2
    return s[m] if len(s)%2 else (s[m-1]+s[m])/2.0

def feat(h, l, c, v, i):
    cl = c[i-1]
    if cl <= 0: return None
    r12 = (max(h[i-12:i]) - min(l[i-12:i]))/cl
    r72 = (max(h[i-84:i-12]) - min(l[i-84:i-12]))/cl
    comp = r12/r72 if r72 > 0 else 1.0
    v6, v72 = sum(v[i-6:i])/6.0, sum(v[i-78:i-6])/72.0
    v_rat = v6/v72 if v72 > 0 else 1.0
    prev24 = (cl - c[i-25])/c[i-25]*100.0 if c[i-25] > 0 else 0.0
    e20 = sum(c[i-20:i])/20.0
    ema_d = (cl - e20)/e20*100.0 if e20 > 0 else 0.0
    hi72, lo72 = max(h[i-72:i]), min(l[i-72:i])
    pos72 = (cl - lo72)/(hi72 - lo72)*100.0 if hi72 > lo72 else 50.0
    return comp, v_rat, prev24, ema_d, pos72

ups, dns, base = [], [], []
for p in sorted(glob.glob(os.path.join(DATA_DIR, "*_1h.csv.gz"))):
    sym = os.path.basename(p).replace("_1h.csv.gz", "")
    ts, o, h, l, c, v = load_1h(p); L = len(ts)
    if L < 200: continue
    lu, ld = [], []
    for i in range(90, L - 25):
        if c[i-1] <= 0: continue
        ret24 = (c[i+23] - c[i-1])/c[i-1]*100.0
        if ret24 >= 20.0: lu.append((ret24, i, ts[i], sym))
        elif ret24 <= -18.0: ld.append((ret24, i, ts[i], sym))
        if i % 97 == 0:
            f = feat(h, l, c, v, i)
            if f: base.append(f)
    lu.sort(reverse=True); used = []
    for ret24, i, t, s in lu:
        if all(abs(i-u) >= 168 for u in used):
            f = feat(h, l, c, v, i)
            if f: used.append(i); ups.append((ret24, s, t, f))
    ld.sort(); used = []
    for ret24, i, t, s in ld:
        if all(abs(i-u) >= 168 for u in used):
            f = feat(h, l, c, v, i)
            if f: used.append(i); dns.append((ret24, s, t, f))

ups.sort(reverse=True); ups100 = ups[:100]
dns.sort(); dns100 = dns[:100]

def summ(lbl, items, is_b=False):
    fs = items if is_b else [x[3] for x in items]
    ar = 0.0 if is_b else sum(x[0] for x in items)/max(1, len(items))
    wk = 0.0 if is_b else sum(1 for x in items if datetime.fromtimestamp(x[2]/1000, tz=timezone.utc).weekday()>=5)/max(1, len(items))*100
    print(f"{lbl:21s} | n={len(fs):4d} | 24s:{ar:+5.1f}% | Sik:{med([x[0] for x in fs]):.2f} | Hac6s:{med([x[1] for x in fs]):.2f}x | Onc24s:{med([x[2] for x in fs]):+5.1f}% | EMA20:{med([x[3] for x in fs]):+5.1f}% | Bant:{med([x[4] for x in fs]):4.1f}% | HS:%{wk:4.1f}")

print("80 COIN FORENSIK ANALIZ (2024-11 -> 2026-11) — MEDYAN IZLER\n")
summ("NORMAL PIYASA (Baz)", base, True)
summ("TOP 100 YUKSELIS ONC.", ups100)
summ("TOP 100 DUSUS ONC.", dns100)
print("\nOrnek En Buyuk 5 Yukselis:")
for r, s, t, f in ups100[:5]:
    print(f"  {datetime.fromtimestamp(t/1000, tz=timezone.utc).strftime('%Y-%m-%d %H:00')} {s:13s} {r:+5.1f}% | Sik={f[0]:.2f} Hac={f[1]:.2f}x Onc24s={f[2]:+.1f}% Bant={f[4]:.0f}%")
print("\nOrnek En Buyuk 5 Dusus:")
for r, s, t, f in dns100[:5]:
    print(f"  {datetime.fromtimestamp(t/1000, tz=timezone.utc).strftime('%Y-%m-%d %H:00')} {s:13s} {r:+5.1f}% | Sik={f[0]:.2f} Hac={f[1]:.2f}x Onc24s={f[2]:+.1f}% Bant={f[4]:.0f}%")
