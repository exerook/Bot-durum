import argparse
import datetime
import json
import logging
import sys
import time
from pathlib import Path

from bingx_client import BingXDemoClient
from config import (
    ANALIZ_ARALIGI_SN,
    BOT_LOG,
    BREAKEVEN_TETIK_YUZDE,
    DECISIONS_LOG,
    GUNLUK_MAX_ZARAR_YUZDE,
    ISLEM_LOG,
    MAX_ACIK_POZISYON,
    MAX_ISLEM_RISK_YUZDE,
    KANAAT_RISK,
    ACIK_RISK_TAVANI_YUZDE,
    ILK_SAAT_KAPAT_KISITI,
    MAX_POZISYON_MARJIN_YUZDE,
    MIN_POZISYON_MARJIN_YUZDE,
    STATE_FILE,
    SYMBOLS,
    TARAMA_ADAY,
    TARAMA_EVREN,
    TARAMA_HARIC,
    TARAMA_HARIC_ONEK,
    load_config,
)
from gemini_engine import ask_gemini, validate_decision
from market_data import analyze_symbol, fetch_crypto_news


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("gemibot")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.FileHandler(BOT_LOG, encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(sh)
    return logger


def utc_today() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"gun": utc_today(), "gun_basi_equity": None, "bot_positions": {}}


def save_state(state: dict) -> None:
    tmp = Path(str(STATE_FILE) + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def append_decision_log(record: dict) -> None:
    with DECISIONS_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def pos_key(symbol: str, yon: str) -> str:
    return f"{symbol}:{yon.upper()}"


def islem_kaydi(client, meta: dict, neden: str) -> dict:
    """Kapanan islem: komisyon ve fonlama dahil net sonuc borsanin hesap hareketlerinden (5 Aralik degerlendirmesi icin:
    ortalama kazanc / ortalama kayip, iz suren stopun kar korumasi)."""
    kayit = {"kapanis": utc_now_iso(), "coin": meta.get("symbol"), "yon": meta.get("yon"), "kaldirac": meta.get("kaldirac"),
             "acilis": meta.get("acilis_zamani"), "giris_tahmini": meta.get("giris_tahmini"), "sl_son": meta.get("sl_fiyat"),
             "tp": meta.get("tp_fiyat"), "neden": neden}
    try:
        t0 = datetime.datetime.strptime(meta["acilis_zamani"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        kalem = {}
        for g in client.get_income(meta["symbol"], int(t0.timestamp() * 1000) - 60_000):
            tip = str(g.get("incomeType", "?"))
            kalem[tip] = round(kalem.get(tip, 0.0) + float(g.get("income", 0) or 0), 4)
        kayit["kalemler"] = kalem
        kayit["net_usdt"] = round(sum(kalem.values()), 4)
    except Exception as e:  # noqa: BLE001
        kayit["net_usdt"] = None
        kayit["hata"] = str(e)[:150]
    with ISLEM_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(kayit, ensure_ascii=False) + "\n")
    return kayit


def acik_risk_yuzde(active_bot: dict, equity: float) -> float:
    """Portfoy isisi: acik bot pozisyonlarinin stopa kadar toplam riski (kasa %). Stop kara cekildiyse risk 0."""
    toplam = 0.0
    for p in active_bot.values():
        e, sl, q = float(p.get("entryPrice") or 0), float(p.get("sl_fiyat") or 0), float(p.get("quantity") or 0)
        if e <= 0 or sl <= 0:
            continue
        toplam += max(0.0, (e - sl) if p.get("yon") == "LONG" else (sl - e)) * q
    return toplam / max(equity, 1e-9) * 100


def saat_gecti(zaman: str) -> float:
    try:
        t = datetime.datetime.strptime(zaman, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return 1e9
    return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() / 3600


def son_kayitlar(path, n: int) -> list:
    """Trader hafizasi: son n karar / kapanan islem (Gemini her turda kendi gecmisini gorur)."""
    try:
        satirlar = path.read_text(encoding="utf-8").splitlines()[-n:]
    except OSError:
        return []
    out = []
    for line in satirlar:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def tara(client, active_bot: dict, logger=None) -> list:
    """Gemini 4. tur (28 Kasim): 5 sabit coin yerine her turda en likit TARAMA_EVREN USDT vadeli (24s islem hacmi) icinden
    BTC + en hareketli TARAMA_ADAY coin (|24s degisim|) + botun acik pozisyonlari. Tarama yapilamazsa sabit SYMBOLS."""
    acik = [p["symbol"] for p in active_bot.values()]
    try:
        kontrat = getattr(client, "_contracts_cache", None) or {}
        satir = []
        for t in client.get_all_tickers():
            sym = str(t.get("symbol", ""))
            if (not sym.endswith("-USDT") or sym.startswith(TARAMA_HARIC_ONEK) or sym in TARAMA_HARIC
                    or (kontrat and sym not in kontrat)):
                continue
            fiyat = float(t.get("lastPrice", 0) or 0)
            hacim = float(t.get("quoteVolume", 0) or 0) or float(t.get("volume", 0) or 0) * fiyat
            degisim = float(str(t.get("priceChangePercent", 0)).replace("%", "") or 0)
            if fiyat > 0 and hacim > 0:
                satir.append((sym, hacim, degisim))
        evren = sorted(satir, key=lambda x: -x[1])[:TARAMA_EVREN]
        if len(evren) < TARAMA_ADAY + 1:
            raise RuntimeError(f"evren cok kucuk ({len(evren)} coin)")
    except Exception as e:  # noqa: BLE001
        if logger:
            logger.warning(f"Tarama yapilamadi, sabit liste kullaniliyor: {e}")
        return list(dict.fromkeys(SYMBOLS + acik))
    sabit = ["BTC-USDT"] + acik
    adaylar = [sym for sym, _, _ in sorted(evren, key=lambda x: -abs(x[2])) if sym not in sabit][:TARAMA_ADAY]
    return list(dict.fromkeys(sabit + adaylar))


def sync_bot_positions(state: dict, exchange_positions: list, client=None, dry_run: bool = False) -> tuple:
    ex_map = {pos_key(p["symbol"], p["yon"]): p for p in exchange_positions}
    bot_tracked = state.get("bot_positions", {})
    active_bot = {}
    for k, meta in list(bot_tracked.items()):
        if k in ex_map:
            merged = dict(meta)
            merged.update(ex_map[k])
            active_bot[k] = merged
        else:
            # Pozisyon SL/TP ile kapandi: kalan SL/TP emrini iptal et (sonra ayni coinde acilan yeni pozisyonu kapatmasin)
            if client is not None and not dry_run:
                for oid_key in ("sl_order_id", "tp_order_id"):
                    if meta.get(oid_key):
                        try:
                            client.cancel_order(meta["symbol"], meta[oid_key])
                        except Exception:
                            pass
                islem_kaydi(client, meta, "borsada SL/TP")
            bot_tracked.pop(k, None)

    manual_keys = [k for k in ex_map if k not in active_bot]
    return active_bot, manual_keys


def replace_stop_order(client: BingXDemoClient, symbol: str, yon: str, qty: float, new_sl: float, old_order_id: str = None) -> str:
    new_order = client.place_stop_order(symbol, yon, qty, new_sl, order_type="STOP_MARKET")
    new_id = str(new_order.get("orderId", ""))
    if not new_id:
        raise RuntimeError("Yeni SL emri orderId dondurmedi.")
    if old_order_id:
        try:
            client.cancel_order(symbol, old_order_id)
        except Exception:
            pass
    return new_id


def check_trailing_stops(client: BingXDemoClient, state: dict, active_bot: dict, logger: logging.Logger, dry_run: bool) -> None:
    for k, pos in active_bot.items():
        if not pos.get("iz_suren_aktif"):
            continue
        entry = pos["entryPrice"]
        mark = pos["markPrice"]
        yon = pos["yon"]
        cur_sl = float(pos.get("sl_fiyat", 0.0))
        trail_pct = float(pos.get("iz_suren_yuzde") or 1.5)
        if entry <= 0 or mark <= 0:
            continue

        pnl_pct = ((mark - entry) / entry * 100.0) if yon == "LONG" else ((entry - mark) / entry * 100.0)
        if pnl_pct < BREAKEVEN_TETIK_YUZDE:
            continue

        if yon == "LONG":
            hedef_sl = max(entry * 1.001, mark * (1.0 - trail_pct / 100.0))
            iyilesme = hedef_sl > cur_sl * 1.002 and hedef_sl < mark
        else:
            hedef_sl = min(entry * 0.999, mark * (1.0 + trail_pct / 100.0))
            iyilesme = (cur_sl == 0 or hedef_sl < cur_sl * 0.998) and hedef_sl > mark

        if iyilesme:
            logger.info(f"[IZ SUREN] {k} karda (%{pnl_pct:.2f}). SL {cur_sl} -> {hedef_sl:.4f}")
            if not dry_run:
                try:
                    new_id = replace_stop_order(client, pos["symbol"], yon, pos["quantity"], hedef_sl, pos.get("sl_order_id"))
                    state["bot_positions"][k]["sl_fiyat"] = float(client.format_price(pos["symbol"], hedef_sl))
                    state["bot_positions"][k]["sl_order_id"] = new_id
                    save_state(state)
                except Exception as e:
                    logger.warning(f"[IZ SUREN HATA] {k}: {e}")


def run_cycle(client: BingXDemoClient, cfg: dict, logger: logging.Logger, dry_run: bool = False) -> None:
    state = load_state()
    bal = client.get_balance()
    equity = bal["equity"]
    today = utc_today()

    if state.get("gun") != today or not state.get("gun_basi_equity"):
        state["gun"] = today
        state["gun_basi_equity"] = equity
        save_state(state)

    gun_basi = float(state["gun_basi_equity"])
    gunluk_pnl_yuzde = ((equity - gun_basi) / gun_basi * 100.0) if gun_basi > 0 else 0.0
    gunluk_kilit = gunluk_pnl_yuzde <= -GUNLUK_MAX_ZARAR_YUZDE

    ex_positions = client.get_positions()
    active_bot, manual_keys = sync_bot_positions(state, ex_positions, client, dry_run)
    save_state(state)

    check_trailing_stops(client, state, active_bot, logger, dry_run)

    semboller = tara(client, active_bot, logger)
    piyasa = []
    prices = {}
    for sym in semboller:
        try:
            info = analyze_symbol(client, sym)
            piyasa.append(info)
            prices[sym] = info["fiyat"]
        except Exception as e:
            logger.warning(f"Veri alinamadi ({sym}): {e}")

    if not piyasa:
        logger.error("Hicbir coinden piyasa verisi alinamadi, dongu atlandi.")
        return

    haberler = fetch_crypto_news(12)
    if not haberler:   # RSS kaynaklari sessizce bos donerse gorunsun (Gemini onerisi, 28 Kasim)
        logger.warning("RSS haber cekilemedi: 4 kaynagin hicbirinden baslik gelmedi")

    context_payload = {
        "zaman_utc": utc_now_iso(),
        "hesap": {
            "varlik": bal["asset"],
            "equity": round(equity, 2),
            "kullanilabilir_marjin": round(bal["availableMargin"], 2),
            "gunluk_pnl_yuzde": round(gunluk_pnl_yuzde, 2),
            "gunluk_zarar_kilidi_aktif": gunluk_kilit,
            "max_kaldirac": cfg["max_kaldirac"],
            "max_acik_pozisyon": MAX_ACIK_POZISYON,
            "hedge_modu": client.is_hedge_mode,
        },
        "bot_pozisyonlari": list(active_bot.values()),
        "manuel_pozisyon_anahtarlari_dokunma": manual_keys,
        "tarama": f"BTC + en likit {TARAMA_EVREN} USDT vadeli icinden 24 saatte en cok hareket eden {TARAMA_ADAY} coin "
                  "+ botun acik pozisyonlari (her turda yeniden secilir)",
        "piyasa_verileri": piyasa,
        "guncel_haberler": haberler,
        "son_kararlar": [{"zaman": k.get("zaman"), "aksiyon": k.get("aksiyon") or k.get("durum"), "coin": k.get("coin"),
                          "yon": k.get("yon"), "kanaat": k.get("kanaat"), "gerekce": (k.get("gerekce") or "")[:160],
                          "sonuc": (k.get("sonuc") or "")[:80]} for k in son_kayitlar(DECISIONS_LOG, 8)],
        "son_islemler": [{"kapanis": k.get("kapanis"), "coin": k.get("coin"), "yon": k.get("yon"), "kaldirac": k.get("kaldirac"),
                          "net_usdt": k.get("net_usdt"), "neden": k.get("neden")} for k in son_kayitlar(ISLEM_LOG, 10)],
    }

    try:
        decision = ask_gemini(cfg["gemini_key"], cfg["gemini_model"], context_payload)
    except Exception as e:
        logger.error(f"Gemini karari alinamadi: {e}")
        append_decision_log({"zaman": utc_now_iso(), "durum": "GEMINI_HATA", "hata": str(e)})
        return

    ok, reason = validate_decision(decision, semboller, prices, cfg["max_kaldirac"])
    if not ok:
        logger.warning(f"Gecersiz Gemini JSON/karari reddedildi: {reason}")
        append_decision_log({
            "zaman": utc_now_iso(),
            "durum": "GECERSIZ_KARAR",
            "neden": reason,
            "ham_karar": decision,
        })
        return

    aksiyon = str(decision["aksiyon"]).upper()
    sonuc_notu = "DRY_RUN" if dry_run else "BEKLE"

    if aksiyon == "AC":
        coin = decision["coin"]
        yon = str(decision["yon"]).upper()
        k = pos_key(coin, yon)
        kaldirac = min(max(1, int(decision["kaldirac"])), cfg["max_kaldirac"])
        sl = float(decision["sl_fiyat"])
        tp = float(decision["tp_fiyat"])
        kanaat = int(decision["kanaat"])
        risk_yuzde = min(KANAAT_RISK.get(kanaat, 0.0), MAX_ISLEM_RISK_YUZDE)
        acik_risk = acik_risk_yuzde(active_bot, equity)
        risk_yuzde = min(risk_yuzde, ACIK_RISK_TAVANI_YUZDE - acik_risk)
        btc = next((x for x in piyasa if x.get("symbol") == "BTC-USDT" and "tf_4h" in x), None)
        btc_ters = bool(btc and coin != "BTC-USDT" and ((btc["tf_4h"]["ema20"] > btc["tf_4h"]["ema50"]) != (yon == "LONG")))

        if gunluk_kilit:
            sonuc_notu = f"ENGELLENDI: Gunluk zarar limiti (%{gunluk_pnl_yuzde:.2f}) asildi."
        elif k in manual_keys or (not client.is_hedge_mode and any(m.startswith(coin + ":") for m in manual_keys)):
            sonuc_notu = "ENGELLENDI: Bu coinde manuel pozisyon var."
        elif k in active_bot or len(active_bot) >= MAX_ACIK_POZISYON:
            sonuc_notu = "ENGELLENDI: Pozisyon zaten acik veya max pozisyon limitine ulasildi."
        elif btc_ters and kanaat < 4:
            sonuc_notu = f"ENGELLENDI: BTC 4s yonune ters altcoin islemi, kanaat {kanaat} < 4."
        elif risk_yuzde < 0.25:
            sonuc_notu = f"ENGELLENDI: acik islemlerin toplam stop riski %{acik_risk:.2f}, tavan %{ACIK_RISK_TAVANI_YUZDE:g} dolu."
        elif not dry_run:
            try:   # borsa hatasi (ornegin coin demoda yok) donguyu kirmasin, karar loguna yazilsin
                sonuc_notu = _execute_open(client, state, coin, yon, kaldirac, risk_yuzde, sl, tp, decision, bal, prices[coin], logger)
            except Exception as e:  # noqa: BLE001
                sonuc_notu = f"ACMA_HATA: {e}"
        else:
            sonuc_notu = f"DRY_RUN: {coin} {yon} {kaldirac}x risk=%{risk_yuzde:.2f} SL={sl} TP={tp}"

    elif aksiyon == "KAPAT":
        coin = decision["coin"]
        yon = str(decision["yon"]).upper()
        k = pos_key(coin, yon)
        if k not in active_bot:
            sonuc_notu = "ENGELLENDI: Pozisyon bot tarafindan acilmamis (manuel pozisyona dokunulmaz)."
        elif (saat_gecti(active_bot[k].get("acilis_zamani")) < ILK_SAAT_KAPAT_KISITI
              and decision.get("kapat_nedeni") not in ("4s_kapanis", "kritik_haber")):
            sonuc_notu = (f"ENGELLENDI: acilistan sonraki ilk {ILK_SAAT_KAPAT_KISITI} saatte KAPAT yalniz 4s kapanis gecersizligi "
                          "ya da kritik haberle (15dk gurultusu borsadaki stopa birakilir).")
        elif not dry_run:
            pos = active_bot[k]
            try:
                client.place_market_order(coin, yon, pos["quantity"], is_close=True)
                for oid_key in ("sl_order_id", "tp_order_id"):
                    if pos.get(oid_key):
                        try:
                            client.cancel_order(coin, pos[oid_key])
                        except Exception:
                            pass
                meta = state["bot_positions"].pop(k, None) or {}
                save_state(state)
                time.sleep(2)   # borsa gerceklesen K/Z kaydini yazsin
                islem_kaydi(client, meta, "Gemini KAPAT")
                sonuc_notu = f"KAPATILDI: {k}"
            except Exception as e:
                sonuc_notu = f"KAPATMA_HATA: {e}"
        else:
            sonuc_notu = f"DRY_RUN: {k} kapatilacakti."

    elif aksiyon == "SL_GUNCELLE":
        coin = decision["coin"]
        yon = str(decision["yon"]).upper()
        k = pos_key(coin, yon)
        yeni_sl = float(decision["sl_fiyat"])
        if k not in active_bot:
            sonuc_notu = "ENGELLENDI: Pozisyon bot tarafindan acilmamis."
        elif (yon == "LONG" and yeni_sl < float(active_bot[k].get("sl_fiyat") or 0)) or \
                (yon == "SHORT" and yeni_sl > float(active_bot[k].get("sl_fiyat") or 1e18)):
            sonuc_notu = "ENGELLENDI: SL yalniz daha guvenli/kara cekilebilir (gevsetme riski buyutur)."
        elif not dry_run:
            pos = active_bot[k]
            try:
                new_id = replace_stop_order(client, coin, yon, pos["quantity"], yeni_sl, pos.get("sl_order_id"))
                state["bot_positions"][k]["sl_fiyat"] = float(client.format_price(coin, yeni_sl))
                state["bot_positions"][k]["sl_order_id"] = new_id
                save_state(state)
                sonuc_notu = f"SL_GUNCELLENDI: {k} -> {yeni_sl}"
            except Exception as e:
                sonuc_notu = f"SL_GUNCELLE_HATA: {e}"
        else:
            sonuc_notu = f"DRY_RUN: {k} SL -> {yeni_sl}"

    log_entry = {
        "zaman": utc_now_iso(),
        "mod": "DRY_RUN" if dry_run else "DEMO_CANLI",
        "equity": round(equity, 2),
        "gunluk_pnl_yuzde": round(gunluk_pnl_yuzde, 2),
        "aksiyon": aksiyon,
        "coin": decision.get("coin"),
        "yon": decision.get("yon"),
        "kaldirac": min(int(decision["kaldirac"]), cfg["max_kaldirac"]) if decision.get("kaldirac") else None,
        "sl_fiyat": decision.get("sl_fiyat"),
        "tp_fiyat": decision.get("tp_fiyat"),
        "kanaat": decision.get("kanaat"),
        "kurulum": decision.get("kurulum"),
        "kapat_nedeni": decision.get("kapat_nedeni"),
        "gerekce": decision.get("gerekce"),
        "kullanilan_haberler": decision.get("kullanilan_haberler", []),
        "sonuc": sonuc_notu,
        # sonradan "BEKLE dedigi anda fiyat ne yapti" olcmek icin (Gemini onerisi, 28 Kasim)
        "fiyatlar": {k: round(v, 6) for k, v in prices.items()},
        "haber_sayisi": len(haberler),
    }
    append_decision_log(log_entry)
    logger.info(
        f"KARAR [{log_entry['mod']}]: {aksiyon} | coin={log_entry['coin']} yon={log_entry['yon']} "
        f"lev={log_entry['kaldirac']} SL={log_entry['sl_fiyat']} TP={log_entry['tp_fiyat']} | "
        f"Sonuc: {sonuc_notu} | Gerekce: {log_entry['gerekce']}"
    )


def _execute_open(client, state, coin, yon, kaldirac, risk_yuzde, sl, tp, decision, bal, price, logger) -> str:
    contract = client.get_contract(coin)
    # Boyutu kod belirler (Gemini 3. tur): stop calisirsa kasanin risk_yuzde'si gider (kanaat 3/4/5 -> %1/1,5/2; portfoy isisi <= %4)
    notional = bal["equity"] * risk_yuzde / 100 / (abs(price - sl) / price)
    marjin_usdt = notional / kaldirac
    tavan = min(bal["equity"] * MAX_POZISYON_MARJIN_YUZDE / 100, bal["availableMargin"] * 0.90)
    kucultme = f" risk %{risk_yuzde:.2f}"
    if marjin_usdt > tavan:
        marjin_usdt = tavan
        kucultme += f" (teminat tavani %{MAX_POZISYON_MARJIN_YUZDE:g}: risk %{marjin_usdt * kaldirac * abs(price - sl) / price / bal['equity'] * 100:.2f})"
    notional = marjin_usdt * kaldirac
    if notional < contract["tradeMinUSDT"]:
        return f"ENGELLENDI: Islem tutari ({notional:.2f}) minimumun ({contract['tradeMinUSDT']}) altinda."

    qty = float(client.format_qty(coin, notional / price))
    if qty < contract["tradeMinQuantity"]:
        return f"ENGELLENDI: Miktar ({qty}) minimumun ({contract['tradeMinQuantity']}) altinda."

    # Analiz gercek BingX fiyatiyla, emir DEMO'da: demo fiyati saparsa SL/TP "hemen tetiklenir" diye reddedilip
    # pozisyon aninda kapanabilir (Gemini uyarisi). Demo fiyati okunamazsa kontrol atlanir.
    try:
        demo = client.get_demo_mark(coin)
    except Exception:
        demo = 0.0
    if demo > 0:
        sapma = abs(demo / price - 1)
        if sapma > 0.002:
            return f"ENGELLENDI: demo fiyati ({demo}) gercek fiyattan %{sapma * 100:.2f} sapmis, SL/TP hemen tetiklenebilir."
        if not ((sl < demo < tp) if yon == "LONG" else (tp < demo < sl)):
            return f"ENGELLENDI: SL/TP demo fiyatina ({demo}) gore ters tarafta."

    client.set_margin_isolated(coin)
    client.set_leverage(coin, yon, kaldirac)

    order = client.place_market_order(coin, yon, qty, is_close=False)
    order_id = str(order.get("orderId", ""))
    if not order_id:
        return "HATA: Piyasa emri orderId dondurmedi."

    # ZORUNLU GUVENLIK KURALI 3: Hemen SL koy, konamazsa pozisyonu aninda kapat!
    try:
        sl_order = client.place_stop_order(coin, yon, qty, sl, order_type="STOP_MARKET")
        sl_order_id = str(sl_order.get("orderId", ""))
        if not sl_order_id:
            raise RuntimeError("SL orderId bos dondu.")
    except Exception as sl_err:
        logger.error(f"KRITIK: {coin} {yon} icin SL konamadi ({sl_err}). Pozisyon ANINDA kapatiliyor!")
        try:
            client.place_market_order(coin, yon, qty, is_close=True)
            return f"ACIL_KAPATILDI: SL konamadi ({sl_err}), pozisyon aninda kapatildi."
        except Exception as close_err:
            return f"KRITIK_HATA: SL konamadi ({sl_err}) ve acil kapatma basarisiz ({close_err})!"

    tp_order_id = ""
    try:
        tp_order = client.place_stop_order(coin, yon, qty, tp, order_type="TAKE_PROFIT_MARKET")
        tp_order_id = str(tp_order.get("orderId", ""))
    except Exception as tp_err:
        logger.warning(f"TP emri konamadi ({coin}): {tp_err}")

    k = pos_key(coin, yon)
    state["bot_positions"][k] = {
        "symbol": coin,
        "yon": yon,
        "quantity": qty,
        "kaldirac": kaldirac,
        "sl_fiyat": float(client.format_price(coin, sl)),
        "tp_fiyat": float(client.format_price(coin, tp)),
        "sl_order_id": sl_order_id,
        "tp_order_id": tp_order_id,
        "iz_suren_aktif": bool(decision.get("iz_suren_aktif", True)),
        "iz_suren_yuzde": float(decision.get("iz_suren_yuzde") or 1.5),
        "acilis_zamani": utc_now_iso(),
        "giris_tahmini": price,
    }
    save_state(state)
    return f"ACILDI: {k} qty={qty} {kaldirac}x SL_ID={sl_order_id} TP_ID={tp_order_id or 'YOK'}{kucultme}"


def main():
    parser = argparse.ArgumentParser(description="Gemini BingX DEMO Vadeli Islem Botu")
    parser.add_argument("--once", action="store_true", help="Tek dongu calistir ve cik")
    parser.add_argument("--dry-run", action="store_true", help="Islem acmadan sadece analiz yap")
    args = parser.parse_args()

    cfg = load_config()
    logger = setup_logger()
    client = BingXDemoClient(cfg["bingx_key"], cfg["bingx_secret"], cfg["base_url"])

    hedge = client.detect_position_mode()
    client.load_contracts()
    logger.info(
        f"Gemibot baslatildi | DEMO={cfg['base_url']} | HedgeMod={hedge} | "
        f"MaxKaldirac={cfg['max_kaldirac']}x | Model={cfg['gemini_model']} | DryRun={args.dry_run}"
    )

    if args.once:
        run_cycle(client, cfg, logger, dry_run=args.dry_run)
        return

    while True:
        try:
            run_cycle(client, cfg, logger, dry_run=args.dry_run)
        except Exception as e:
            logger.error(f"Dongu hatasi: {e}")
        time.sleep(ANALIZ_ARALIGI_SN)


if __name__ == "__main__":
    main()
