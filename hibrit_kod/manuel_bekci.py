#!/usr/bin/env python3
import json, logging, os, sys, time
sys.path.insert(0, "/opt/gemibot")
import hibrit_bot as hb

LOG_PATH, BEKCI_STATE = "/opt/gemibot/logs/manuel_bekci.log", "/opt/gemibot/manuel_bekci_state.json"
INIT_SL_PCT, BE_TRIGGER, BE_LOCK, TRAIL_TRIGGER, TRAIL_DIST, POLL_SEC = 0.030, 0.025, 0.003, 0.040, 0.020, 20

os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
log = logging.getLogger("manuel_bekci")
log.setLevel(logging.INFO)
if not log.handlers:
    _fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    _fh = logging.FileHandler(LOG_PATH, encoding="utf-8"); _fh.setFormatter(_fmt)
    _sh = logging.StreamHandler(); _sh.setFormatter(_fmt)
    log.addHandler(_fh); log.addHandler(_sh)
log.propagate = False

def load_json(p, d):
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f: return json.load(f)
        except Exception: pass
    return d

def save_json(p, d):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)

def get_bot_keys(): return set((load_json(hb.STATE_FILE, {}).get("positions") or {}).keys())

def has_exchange_stop(sym, side):
    for o in hb.get_open_orders(sym):
        if o.get("positionSide") == side and "STOP" in str(o.get("type", "")):
            try: return float(o.get("stopPrice") or 0)
            except Exception: return -1.0
    return 0.0

def main():
    log.info("Manuel Kar Bekcisi v2 baslatildi (Race-Safe + Ayri Log | DEMO ONLY).")
    mstate, contracts, last_c = load_json(BEKCI_STATE, {}), hb.get_contracts(), time.time()
    while True:
        try:
            now = time.time()
            if now - last_c > 3600 or not contracts:
                c = hb.get_contracts()
                if c: contracts = c; last_c = now
            live_pos = hb.get_positions()
            if live_pos is None: time.sleep(POLL_SEC); continue
            bot_keys = get_bot_keys()
            all_live_keys = {f"{p['symbol']}:{p['positionSide']}" for p in live_pos}
            live_manual = {f"{p['symbol']}:{p['positionSide']}": p for p in live_pos if f"{p['symbol']}:{p['positionSide']}" not in bot_keys}
            for key in list(mstate.keys()):
                if key in bot_keys:
                    mstate.pop(key, None); save_json(BEKCI_STATE, mstate); continue
                if key not in all_live_keys:
                    info = mstate.pop(key); sym, side = key.split(":")
                    for o in hb.get_open_orders(sym):
                        if o.get("positionSide") == side and "STOP" in str(o.get("type", "")): hb.cancel_order(sym, o.get("orderId"))
                    log.info("[TEMIZLIK] Manuel pozisyon kapandi: %s (en iyi=%s)", key, info.get("best_px"))
                    save_json(BEKCI_STATE, mstate)
            for key, p in live_manual.items():
                sym, side = p["symbol"], p["positionSide"]
                entry, mark, qty = float(p.get("avgPrice") or 0), float(p.get("markPrice") or 0), abs(float(p.get("positionAmt") or 0))
                if entry <= 0 or mark <= 0 or qty <= 0: continue
                spec = contracts.get(sym, {})
                pprec, qprec = int(spec.get("pricePrecision", 4)), int(spec.get("quantityPrecision", 4))
                qty_str = hb.fmt_num(qty, qprec)
                info = mstate.get(key)
                if not info or abs(float(info.get("entry", 0)) - entry)/entry > 0.005:
                    info = {"entry": entry, "best_px": mark, "sl": 0.0}; mstate[key] = info
                if side == "LONG": info["best_px"] = max(float(info["best_px"]), mark); best_pct = (info["best_px"]-entry)/entry
                else: info["best_px"] = min(float(info["best_px"]), mark); best_pct = (entry-info["best_px"])/entry
                cur_sl = float(info.get("sl") or 0.0)
                if cur_sl <= 0:
                    ex_sl = has_exchange_stop(sym, side)
                    if ex_sl > 0: cur_sl = ex_sl; info["sl"] = cur_sl
                target_sl, reason = None, ""
                if cur_sl <= 0:
                    target_sl = min(entry*(1-INIT_SL_PCT), mark*0.985) if side=="LONG" else max(entry*(1+INIT_SL_PCT), mark*1.015)
                    reason = "KORUMA %3"
                if best_pct >= TRAIL_TRIGGER:
                    cand = info["best_px"]*(1-TRAIL_DIST) if side=="LONG" else info["best_px"]*(1+TRAIL_DIST)
                    if (cur_sl <= 0) or ((cand > cur_sl*1.003) if side=="LONG" else (cand < cur_sl*0.997)):
                        target_sl, reason = cand, f"IZ SUREN (+%{best_pct*100:.1f})"
                elif best_pct >= BE_TRIGGER:
                    cand = entry*(1+BE_LOCK) if side=="LONG" else entry*(1-BE_LOCK)
                    if (cur_sl <= 0) or ((cand > cur_sl*1.002) if side=="LONG" else (cand < cur_sl*0.998)):
                        target_sl, reason = cand, f"KAR KILIDI BE+ (+%{best_pct*100:.1f})"
                if target_sl is not None and ((target_sl < mark*0.997) if side=="LONG" else (target_sl > mark*1.003)):
                    sl_str = hb.fmt_num(target_sl, pprec)
                    if hb.replace_sl(sym, side, qty_str, sl_str):
                        info["sl"] = target_sl; save_json(BEKCI_STATE, mstate)
                        log.info("[%s] %s | Giris=%s Simdi=%s -> SL=%s", reason, key, entry, mark, sl_str)
            save_json(BEKCI_STATE, mstate)
        except Exception as e: log.exception("Bekci hatasi: %s", e)
        time.sleep(POLL_SEC)

if __name__ == "__main__":
    main()
