import json, re
from collections import Counter
from pathlib import Path

dec = Path("/opt/gemibot/logs/decisions.jsonl")
log = Path("/opt/gemibot/logs/bot.log")

ac_list = []
if dec.is_file():
    for l in dec.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not l.strip():
            continue
        try:
            d = json.loads(l)
            if d.get("aksiyon") == "AC":
                ac_list.append(d)
        except Exception:
            pass

print(f"=== TOPLAM ACILAN ISLEM: {len(ac_list)} ===")
sayac = Counter(d.get("kurulum", "bilinmiyor") for d in ac_list)
for k, v in sayac.most_common():
    print(f"  - {k:<24}: {v} islem")

print("\n=== SON 10 KAPANIS & MFE/MAE (SAAT/METRE) ===")
if log.is_file():
    hits = [l.strip() for l in log.read_text(encoding="utf-8", errors="ignore").splitlines()
            if any(x in l for x in ("Kapanan pozisyon", "KISMI KAR", "ZAMAN STOPU", "HIZLI IZ SUREN"))]
    for h in hits[-10:]:
        print(" ", h)
    if not hits:
        print("  (Henuz kapanan/iz suren kaydi yok)")
