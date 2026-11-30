#!/usr/bin/env python3
"""Gemibot v5.1 Pro Kontrol & Grafik Merkezi (BingX/Binance Pro Koyu Tema — Port 8080)"""
import hashlib, hmac, json, os, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENV_PATH, BASE_DIR = "/opt/tradingbot/.env", "/opt/gemibot"
STATE_FILE, RADAR_FILE = os.path.join(BASE_DIR, "state.json"), os.path.join(BASE_DIR, "radar.json")
BOT_LOG, BEKCI_LOG, DECISIONS_LOG = os.path.join(BASE_DIR, "logs/bot.log"), os.path.join(BASE_DIR, "logs/manuel_bekci.log"), os.path.join(BASE_DIR, "logs/decisions.jsonl")
PUBLIC_BASE, DEMO_BASE = "https://open-api.bingx.com", "https://open-api-vst.bingx.com"
PORT = int(os.environ.get("PANEL_PORT", "8080"))

def load_env(path):
    env = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for l in f:
                l = l.strip()
                if l and not l.startswith("#") and "=" in l:
                    k, v = l.split("=", 1); env[k.strip()] = v.strip().strip('"').strip("'")
    return env

ENV = load_env(ENV_PATH)
API_KEY, API_SECRET = ENV.get("BINGX_API_KEY", ""), ENV.get("BINGX_API_SECRET", "")
_CACHE = {"live": (0.0, None), "klines": {}, "tickers": (0.0, [])}

def get_all_tickers():
    now = time.time(); ts, val = _CACHE["tickers"]
    if val and now - ts < 30: return val
    d = _http(PUBLIC_BASE, "/openApi/swap/v2/quote/ticker")
    out = []
    if d and d.get("code") == 0 and isinstance(d.get("data"), list):
        for t in d["data"]:
            sym = t.get("symbol", "")
            if not sym.endswith("-USDT"): continue
            try:
                lp = float(t.get("lastPrice", 0) or 0)
                cp = float(t.get("priceChangePercent", 0) or 0)
                qv = float(t.get("quoteVolume", 0) or 0)
                if lp > 0: out.append({"symbol": sym, "price": lp, "chg24": round(cp, 2), "qvol": round(qv, 0)})
            except Exception: pass
        out.sort(key=lambda x: x["qvol"], reverse=True)
    _CACHE["tickers"] = (now, out)
    return out

def _http(base, path, params=None, signed=False):
    p = dict(params or {})
    if signed:
        if not API_KEY or not API_SECRET: return None
        p["timestamp"] = str(int(time.time()*1000))
        qs = "&".join(f"{k}={urllib.parse.quote(str(v), safe='')}" for k, v in sorted(p.items()))
        sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url, hdr = f"{base}{path}?{qs}&signature={sig}", {"X-BX-APIKEY": API_KEY, "User-Agent": "gemibot-panel"}
    else:
        qs = urllib.parse.urlencode(p)
        url, hdr = (f"{base}{path}?{qs}" if qs else f"{base}{path}"), {"User-Agent": "gemibot-panel"}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=10) as r:
            return json.loads(r.read().decode("utf-8", errors="ignore"))
    except Exception: return None

def get_live_demo():
    now = time.time(); ts, val = _CACHE["live"]
    if val and now - ts < 10: return val
    bal_r = _http(DEMO_BASE, "/openApi/swap/v2/user/balance", signed=True)
    pos_r = _http(DEMO_BASE, "/openApi/swap/v2/user/positions", signed=True)
    ord_r = _http(DEMO_BASE, "/openApi/swap/v2/trade/openOrders", signed=True)
    bal = (bal_r or {}).get("data", {}).get("balance", {}) if (bal_r or {}).get("code") == 0 else {}
    pos = [p for p in ((pos_r or {}).get("data") or []) if abs(float(p.get("positionAmt", 0) or 0)) > 0] if (pos_r or {}).get("code") == 0 else []
    ords = ((ord_r or {}).get("data") or {}).get("orders", []) if (ord_r or {}).get("code") == 0 else []
    res = {"balance": bal, "positions": pos, "orders": ords}; _CACHE["live"] = (now, res); return res

def ema_list(vals, n):
    if not vals: return []
    out = [vals[0]]*len(vals); k = 2.0/(n+1.0); e = vals[0]
    for i in range(1, len(vals)): e = vals[i]*k + e*(1.0-k); out[i] = e
    return out

def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def tail_lines(path, n=50):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f: return [l.rstrip("\n") for l in f.readlines()[-n:]]
    except Exception: return []

def build_state_payload():
    state = read_json(STATE_FILE, {"positions": {}, "gemini_plan": {}, "cooldown": {}, "recent_r": []})
    radar = read_json(RADAR_FILE, {}); live = get_live_demo(); bot_pos_map = state.get("positions") or {}
    sl_map = {f"{o.get('symbol')}:{o.get('positionSide')}": float(o.get("stopPrice") or 0) for o in live.get("orders", []) if "STOP" in str(o.get("type", ""))}
    enriched_pos = []
    for p in live.get("positions", []):
        sym, side = p.get("symbol", ""), p.get("positionSide", ""); key = f"{sym}:{side}"; binfo = bot_pos_map.get(key)
        is_bot = binfo is not None and not binfo.get("pending")
        entry, mark = float(p.get("avgPrice") or (binfo or {}).get("entry") or 0), float(p.get("markPrice") or 0)
        upnl, amt, lev = float(p.get("unrealizedProfit") or 0), abs(float(p.get("positionAmt") or 0)), int(float(p.get("leverage") or 1))
        sl = sl_map.get(key) or (float(binfo.get("sl")) if binfo and binfo.get("sl") else None)
        r_dist = float(binfo.get("r_dist") or 0) if binfo else 0.0
        cur_r = round(((mark - entry)/r_dist if side == "LONG" else (entry - mark)/r_dist), 2) if (r_dist > 0 and entry > 0 and mark > 0) else None
        enriched_pos.append({
            "key": key, "symbol": sym, "side": side, "owner": "BOT" if is_bot else "MANUEL",
            "setup": binfo.get("setup") if is_bot else "Manuel (Bekci Korumali)",
            "entry": entry, "mark": mark, "qty": amt, "lev": lev, "upnl": round(upnl, 2), "sl": sl, "cur_r": cur_r,
            "be_done": bool(binfo.get("be_done")) if is_bot else False,
            "en_iyi_r": binfo.get("en_iyi_r") if is_bot else None, "en_kotu_r": binfo.get("en_kotu_r") if is_bot else None,
        })
    decs = []
    for line in tail_lines(DECISIONS_LOG, 35):
        try: decs.append(json.loads(line))
        except Exception: pass
    decs.reverse()
    return {
        "now": time.time(),
        "live_balance": {"equity": round(float(live["balance"].get("equity", 0) or 0), 2), "avail": round(float(live["balance"].get("availableMargin", 0) or 0), 2), "upnl": round(float(live["balance"].get("unrealizedProfit", 0) or 0), 2)},
        "positions": enriched_pos, "radar": radar, "gemini": state.get("gemini_plan") or radar.get("gemini") or {},
        "all_coins": get_all_tickers(), "decisions": decs, "bot_log": tail_lines(BOT_LOG, 45), "bekci_log": tail_lines(BEKCI_LOG, 30),
    }

def build_klines_payload(sym, interval):
    ck = f"{sym}:{interval}"; now = time.time(); cached = _CACHE["klines"].get(ck)
    if cached and now - cached[0] < 20: return cached[1]
    d = _http(PUBLIC_BASE, "/openApi/swap/v3/quote/klines", {"symbol": sym, "interval": interval, "limit": 140})
    rows = []
    if d and d.get("code") == 0 and isinstance(d.get("data"), list):
        for k in d["data"]:
            try:
                t = int(k["time"])//1000 if isinstance(k, dict) else int(k[0])//1000
                o, h, l, c = (float(k[x]) for x in ("open","high","low","close")) if isinstance(k, dict) else (float(k[1]), float(k[2]), float(k[3]), float(k[4]))
                rows.append({"time": t, "open": o, "high": h, "low": l, "close": c})
            except Exception: pass
    rows.sort(key=lambda x: x["time"]); closes = [r["close"] for r in rows]
    e9, e21, e50 = ema_list(closes, 9), ema_list(closes, 21), ema_list(closes, 50)
    win = 20 if interval == "4h" else 48
    res_lvl = max((r["high"] for r in rows[-win-1:-1]), default=None) if len(rows) > win + 1 else None
    sup_lvl = min((r["low"] for r in rows[-win-1:-1]), default=None) if len(rows) > win + 1 else None
    out = {"symbol": sym, "interval": interval, "candles": rows,
           "ema9": [{"time": rows[i]["time"], "value": round(e9[i], 6)} for i in range(len(rows))],
           "ema21": [{"time": rows[i]["time"], "value": round(e21[i], 6)} for i in range(len(rows))],
           "ema50": [{"time": rows[i]["time"], "value": round(e50[i], 6)} for i in range(len(rows))],
           "channel": {"window": win, "res": res_lvl, "sup": sup_lvl}}
    _CACHE["klines"][ck] = (now, out); return out

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>Gemibot v5.1 Pro</title>
<script src="https://unpkg.com/lightweight-charts@4.2.1/dist/lightweight-charts.standalone.production.js"></script>
<style>
:root{--bg:#0b0e11;--card:#14181f;--card2:#1a2029;--bd:#232933;--txt:#eaecef;--mut:#848e9c;--grn:#0ecb81;--red:#f6465d;--gld:#f0b90b;}
*{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",sans-serif;}
body{background:var(--bg);color:var(--txt);font-size:13px;padding-bottom:36px;-webkit-font-smoothing:antialiased;}
header{position:sticky;top:0;z-index:20;background:#0b0e11f2;backdrop-filter:blur(10px);border-bottom:1px solid var(--bd);padding:10px 14px;display:flex;justify-content:space-between;align-items:center;}
.brand{font-weight:700;font-size:15px;letter-spacing:.3px;color:var(--txt);display:flex;align-items:center;gap:8px;}
.dot{width:8px;height:8px;border-radius:50%;background:var(--grn);display:inline-block;}
.tag{display:inline-block;padding:2px 7px;border-radius:4px;font-size:11px;font-weight:600;background:var(--card2);color:var(--mut);}
.tg{background:#0ecb811a;color:var(--grn);}.tr{background:#f6465d1a;color:var(--red);}.ty{background:#f0b90b1a;color:var(--gld);}
nav{display:flex;gap:0;border-bottom:1px solid var(--bd);background:var(--bg);overflow-x:auto;padding:0 8px;}
nav button{background:none;color:var(--mut);border:none;border-bottom:2px solid transparent;padding:11px 13px;font-weight:600;font-size:12.5px;white-space:nowrap;cursor:pointer;}
nav button.act{color:var(--txt);border-bottom-color:var(--gld);}
.wrap{max-width:1100px;margin:0 auto;padding:12px;}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-bottom:10px;}
@media(min-width:700px){.grid{grid-template-columns:repeat(3,1fr);}}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:12px;margin-bottom:10px;}
.kl{color:var(--mut);font-size:11px;margin-bottom:4px;}.kv{font-size:17px;font-weight:700;font-variant-numeric:tabular-nums;}
.ks{color:var(--mut);font-size:11px;margin-top:3px;font-variant-numeric:tabular-nums;}
.bar{height:4px;background:#232933;border-radius:99px;overflow:hidden;margin-top:7px;}.bar>div{height:100%;}
.st{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.5px;color:var(--mut);margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;}
.tab{display:none;}.tab.act{display:block;}.tw{overflow-x:auto;}
table{width:100%;border-collapse:collapse;font-size:12px;font-variant-numeric:tabular-nums;}
th,td{padding:8px 6px;border-bottom:1px solid #1c222b;text-align:left;white-space:nowrap;}
th{color:var(--mut);font-size:11px;font-weight:600;}
tr.clk{cursor:pointer;}tr.clk:active,tr.clk:hover{background:var(--card2);}
.news-li{padding:7px 0;border-bottom:1px solid #1c222b;font-size:12.5px;color:#cbd5e1;line-height:1.4;}
.news-li:last-child{border-bottom:none;}
.c-bar{display:flex;gap:6px;align-items:center;margin-bottom:8px;flex-wrap:nowrap;overflow-x:auto;}
.c-bar select,.c-bar button{background:var(--card2);color:var(--txt);border:1px solid var(--bd);border-radius:6px;padding:6px 10px;font-size:12px;font-weight:600;white-space:nowrap;cursor:pointer;}
.c-bar button.act{background:var(--gld);color:#0b0e11;border-color:var(--gld);}
.c-meta{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;font-size:11.5px;color:var(--mut);margin-bottom:8px;padding:0 2px;font-variant-numeric:tabular-nums;}
.chart-box{width:100%;height:420px;background:#0b0e11;border-radius:8px;border:1px solid #1c222b;overflow:hidden;}
.chk-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;margin-top:10px;}
.chk-box{background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:9px;}
.log-box{background:#080a0d;border:1px solid var(--bd);border-radius:8px;padding:10px;font-family:ui-monospace,Menlo,monospace;font-size:11px;line-height:1.5;max-height:420px;overflow:auto;white-space:pre-wrap;word-break:break-word;color:#b7c1ce;}
.flt-row{display:flex;gap:6px;margin-bottom:8px;flex-wrap:wrap;}
.flt-row input,.flt-row select{background:var(--bg);color:var(--txt);border:1px solid var(--bd);border-radius:6px;padding:7px 10px;font-size:12px;}
</style></head><body>
<header>
  <div class="brand"><span class="dot"></span>Gemibot v5.1 <span class="tag tg">DEMO</span></div>
  <div style="display:flex;gap:8px;align-items:center;">
    <span id="upd" style="font-size:11px;color:var(--mut)">...</span>
    <button onclick="loadAll()" style="background:var(--card2);color:var(--txt);border:1px solid var(--bd);border-radius:6px;padding:5px 10px;font-size:11px;font-weight:600;cursor:pointer;">Yenile</button>
  </div>
</header>
<nav>
  <button class="act" onclick="showTab('ozet',this)">Ozet</button>
  <button onclick="showTab('grafik',this)">Grafik</button>
  <button onclick="showTab('radar',this)">Radar</button>
  <button onclick="showTab('karar',this)">Kararlar</button>
  <button onclick="showTab('loglar',this)">Loglar</button>
</nav>
<div class="wrap">
  <div id="tab-ozet" class="tab act">
    <div id="kpis" class="grid"></div>
    <div id="gemini-card" class="card"></div>
    <div class="card">
      <div class="st"><span>Acik Pozisyonlar</span><span id="pos-cnt" class="tag">0</span></div>
      <div class="tw"><table><thead><tr><th>Coin</th><th>Tip</th><th>Yon</th><th>Giris</th><th>Canli</th><th>SL</th><th>PnL</th><th>MFE/MAE</th></tr></thead><tbody id="pos-tb"></tbody></table></div>
    </div>
    <div class="card">
      <div class="st"><span>Gemini Haber Akisi</span><span id="news-cnt" class="tag">0</span></div>
      <div id="news-list"></div>
    </div>
  </div>

  <div id="tab-grafik" class="tab">
    <div class="card" style="padding:10px;">
      <div class="c-bar">
        <select id="sym-sel" onchange="loadChart()"></select>
        <button id="tf-1h" class="act" onclick="setTf('1h')">1s</button>
        <button id="tf-4h" onclick="setTf('4h')">4s</button>
        <button id="btn-ema" onclick="toggleOpt('ema')">EMA</button>
        <button id="btn-ch" class="act" onclick="toggleOpt('ch')">Kanal</button>
      </div>
      <div id="ch-info" class="c-meta"></div>
      <div id="chart-el" class="chart-box"></div>
      <div id="coin-detail" class="chk-grid"></div>
    </div>
  </div>

  <div id="tab-radar" class="tab">
    <div class="card">
      <div class="flt-row">
        <input id="q-sym" placeholder="Coin ara..." oninput="renderRadar()" style="flex:1;min-width:120px;">
        <select id="flt-st" onchange="renderRadar()"><option value="ALL">Tumu</option><option value="YAKIN">Kirilima Yakin</option><option value="ACIK">Acik / Sinyal</option><option value="COOL">Cooldown</option></select>
        <span id="rad-meta" class="tag" style="align-self:center;"></span>
      </div>
      <div class="tw"><table><thead><tr><th>Coin</th><th>Fiyat</th><th>24s</th><th>Durum</th><th>1g/4s</th><th>ADX</th><th>RSI</th><th>Destek / Direnc</th><th>B (4s)</th><th>A (1s)</th><th>T</th><th>P</th></tr></thead><tbody id="rad-tb"></tbody></table></div>
    </div>
  </div>

  <div id="tab-karar" class="tab"><div class="card"><div class="st"><span>Karar Gecmisi</span></div><div class="tw"><table><thead><tr><th>Zaman</th><th>Karar</th><th>Coin</th><th>Yon</th><th>Kurulum</th><th>Gerekce</th></tr></thead><tbody id="dec-tb"></tbody></table></div></div></div>
  <div id="tab-loglar" class="tab"><div class="card"><div class="st"><span>bot.log</span></div><div id="bot-log" class="log-box"></div></div><div class="card"><div class="st"><span>manuel_bekci.log</span></div><div id="bekci-log" class="log-box"></div></div></div>
</div>
<script>
let DATA=null, CUR_SYM='BTC-USDT', CUR_TF='1h', OPT={ema:false, ch:true};
function showTab(id,btn){document.querySelectorAll('.tab').forEach(x=>x.classList.remove('act'));document.querySelectorAll('nav button').forEach(x=>x.classList.remove('act'));document.getElementById('tab-'+id).classList.add('act');if(btn)btn.classList.add('act');if(id==='grafik')loadChart();}
function openCoinChart(sym){CUR_SYM=sym;const sel=document.getElementById('sym-sel');if(sel){if(![...sel.options].some(o=>o.value===sym)){const o=document.createElement('option');o.value=sym;o.textContent=sym;sel.appendChild(o);}sel.value=sym;}showTab('grafik',document.querySelectorAll('nav button')[1]);}
function setTf(tf){CUR_TF=tf;document.getElementById('tf-1h').classList.toggle('act',tf==='1h');document.getElementById('tf-4h').classList.toggle('act',tf==='4h');loadChart();}
function toggleOpt(k){OPT[k]=!OPT[k];document.getElementById('btn-'+k).classList.toggle('act',OPT[k]);loadChart();}
function fmtP(v){if(v===null||v===undefined||isNaN(v))return '-';const a=Math.abs(v);return a>=100?v.toFixed(2):(a>=1?v.toFixed(4):v.toFixed(6));}
function trT(t){return t===1?'<span style="color:var(--grn)">▲</span>':(t===-1?'<span style="color:var(--red)">▼</span>':'<span style="color:var(--mut)">•</span>');}
function renderAll(){
  if(!DATA)return;const lb=DATA.live_balance||{},rad=DATA.radar||{},acc=rad.account||{},gp=DATA.gemini||{};
  document.getElementById('upd').textContent=rad.updated_at?rad.updated_at.slice(11,16)+' UTC':'...';
  const dL=acc.daily_loss_pct||0,dM=acc.daily_loss_limit||2,uR=acc.used_risk_pct||0,mR=acc.max_risk_pct||4.5;
  document.getElementById('kpis').innerHTML=`
    <div class="card" style="margin:0"><div class="kl">DEMO Bakiye</div><div class="kv">${(lb.equity||0).toLocaleString('tr-TR')} $</div><div class="ks">Bosta ${(lb.avail||0).toLocaleString('tr-TR')} $</div></div>
    <div class="card" style="margin:0"><div class="kl">Acik PnL</div><div class="kv" style="color:${(lb.upnl||0)>=0?'var(--grn)':'var(--red)'}">${(lb.upnl||0)>=0?'+':''}${(lb.upnl||0).toFixed(2)} $</div><div class="ks">Bot gunluk ${(acc.bot_day_pnl||0)>=0?'+':''}${(acc.bot_day_pnl||0).toFixed(2)} $</div></div>
    <div class="card" style="margin:0"><div class="kl">Gunluk Fren</div><div class="kv">${dL.toFixed(2)}% / ${dM}%</div><div class="bar"><div style="width:${Math.min(100,dL/dM*100)}%;background:${dL>1.2?'var(--red)':'var(--grn)'}"></div></div></div>
    <div class="card" style="margin:0"><div class="kl">Acik Risk</div><div class="kv">${uR.toFixed(2)}% / ${mR}%</div><div class="bar"><div style="width:${Math.min(100,uR/mR*100)}%;background:var(--gld)"></div></div></div>
    <div class="card" style="margin:0"><div class="kl">Slot (${acc.bot_lev||3}x)</div><div class="kv">${acc.slots_used||0} / ${acc.slots_max||5}</div><div class="ks">L:${acc.long_cnt||0}/${acc.max_side||3}  S:${acc.short_cnt||0}/${acc.max_side||3}</div></div>
    <div class="card" style="margin:0"><div class="kl">Kalkan</div><div class="kv" style="color:${acc.btc_shock?'var(--red)':'var(--grn)'}">${acc.btc_shock?'SOK':'NORMAL'}</div><div class="ks">Carpan x${acc.total_mult||1}</div></div>`;
  const st=(gp.aktif_stratejiler||[]).join(', ')||'BEKLE',bx=gp.btc_ctx||{};
  document.getElementById('gemini-card').innerHTML=`<div class="st"><span>Gemini Gunluk Plan</span><span class="tag">${gp.kaynak||'-'}</span></div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;"><span class="tag ty">Strateji: ${st}</span><span class="tag ${gp.izinli_yon==='LONG'?'tg':(gp.izinli_yon==='SHORT'?'tr':'')}">Yon: ${gp.izinli_yon||'-'}</span><span class="tag">Risk x${gp.risk_carpani||1}</span><span class="tag">BTC ${bx.btc_chg||0}% | ADX ${bx.adx4||0} | ${bx.greens||0}/30 yesil</span></div>
    <div style="color:#d1d5db;line-height:1.45;">${gp.gerekce||'-'}</div>`;
  const pos=DATA.positions||[];document.getElementById('pos-cnt').textContent=pos.length;
  document.getElementById('pos-tb').innerHTML=pos.length?pos.map(p=>`<tr class="clk" onclick="openCoinChart('${p.symbol}')"><td><b>${p.symbol}</b><div style="font-size:10px;color:var(--mut)">${p.setup||''}</div></td><td><span class="tag ${p.owner==='BOT'?'ty':''}">${p.owner}</span></td><td><span class="tag ${p.side==='LONG'?'tg':'tr'}">${p.side} ${p.lev}x</span></td><td>${fmtP(p.entry)}</td><td>${fmtP(p.mark)}</td><td style="color:var(--gld)">${p.sl?fmtP(p.sl):'-'}</td><td style="color:${p.upnl>=0?'var(--grn)':'var(--red)'}"><b>${p.upnl>=0?'+':''}${p.upnl}$</b>${p.cur_r!==null?' ('+p.cur_r+'R)':''}</td><td>${p.en_iyi_r!==null?p.en_iyi_r+' / '+p.en_kotu_r:'-'}</td></tr>`).join(''):'<tr><td colspan="8" style="color:var(--mut)">Acik pozisyon yok.</td></tr>';
  const news=gp.news||[];document.getElementById('news-cnt').textContent=news.length;
  document.getElementById('news-list').innerHTML=news.length?news.map((n,i)=>`<div class="news-li"><span style="color:var(--mut)">${i+1}.</span> ${n}</div>`).join(''):'<div style="color:var(--mut)">Haber bekleniyor...</div>';
  const coins=rad.coins||[],allc=DATA.all_coins||[],sel=document.getElementById('sym-sel');
  if(sel.options.length<50&&(allc.length||coins.length||pos.length)){const list=[...new Set([...pos.map(p=>p.symbol),...coins.map(c=>c.symbol),...allc.map(c=>c.symbol)])];sel.innerHTML=list.map(s=>`<option value="${s}">${s}</option>`).join('');if(!CUR_SYM||!list.includes(CUR_SYM))CUR_SYM=pos[0]?.symbol||list[0]||'BTC-USDT';sel.value=CUR_SYM;}
  renderRadar();
  document.getElementById('dec-tb').innerHTML=(DATA.decisions||[]).map(d=>`<tr><td>${(d.zaman||'').slice(5,16).replace('T',' ')}</td><td><span class="tag ${d.karar==='ISLEM_ACILDI'?'tg':(d.karar==='GEMINI_PLAN'?'ty':'')}">${d.karar}</span></td><td>${d.coin||'-'}</td><td>${d.yon||'-'}</td><td>${d.kurulum||'-'}</td><td style="white-space:normal;min-width:200px;">${d.gerekce||''}</td></tr>`).join('');
  document.getElementById('bot-log').textContent=(DATA.bot_log||[]).join('\n');
  document.getElementById('bekci-log').textContent=(DATA.bekci_log||[]).join('\n');
}
function renderRadar(){
  if(!DATA)return;const rmap=new Map(((DATA.radar||{}).coins||[]).map(c=>[c.symbol,c]));const coins=[...((DATA.radar||{}).coins||[])];for(const a of (DATA.all_coins||[])){if(!rmap.has(a.symbol))coins.push({symbol:a.symbol,price:a.price,chg24:a.chg24,status:'PIYASA',tr1d:0,tr4h:0,adx4:0,adx1:0,rsi1:'-',checks:{B:'Top30 disi',A:'Top30 disi',T:'Top30 disi',P:'-'}});}const q=(document.getElementById('q-sym').value||'').toUpperCase(),flt=document.getElementById('flt-st').value;
  const fl=coins.filter(c=>(!q||c.symbol.includes(q))&&(flt==='ALL'||(flt==='YAKIN'&&(c.status==='YAKIN'||c.status==='SINYAL'))||(flt==='ACIK'&&['ACIK_POZ','ACILDI','SINYAL'].includes(c.status))||(flt==='COOL'&&c.status==='COOLDOWN')));
  document.getElementById('rad-meta').textContent=`${fl.length}/${coins.length}`;
  document.getElementById('rad-tb').innerHTML=fl.map(c=>{const st=['ACIK_POZ','ACILDI','SINYAL'].includes(c.status)?'tg':(c.status==='YAKIN'?'ty':'');const sup=c.a_sup||c.b_sup,res=c.a_res||c.b_res,ch=c.checks||{};
    return `<tr class="clk" onclick="openCoinChart('${c.symbol}')"><td><b>${c.symbol}</b></td><td>${fmtP(c.price)}</td><td style="color:${c.chg24>=0?'var(--grn)':'var(--red)'}">${c.chg24>=0?'+':''}${c.chg24}%</td><td><span class="tag ${st}">${c.status}</span></td><td>${trT(c.tr1d)} ${trT(c.tr4h)}</td><td>${c.adx4||0}/${c.adx1||0}</td><td>${c.rsi1||'-'}</td><td><span style="color:var(--grn)">${fmtP(sup)}</span> / <span style="color:var(--red)">${fmtP(res)}</span></td><td>${ch.B||'-'}</td><td>${ch.A||'-'}</td><td>${ch.T||'-'}</td><td>${ch.P||'-'}</td></tr>`;}).join('');
}
async function loadChart(){
  const sel=document.getElementById('sym-sel');if(sel&&sel.value)CUR_SYM=sel.value;
  const r=await fetch(`/api/klines?symbol=${encodeURIComponent(CUR_SYM)}&interval=${CUR_TF}`);const d=await r.json();
  const el=document.getElementById('chart-el');el.innerHTML='';const ch=d.channel||{};
  const openP=(DATA?.positions||[]).find(p=>p.symbol===CUR_SYM);
  document.getElementById('ch-info').innerHTML=`<span>Destek <b style="color:var(--grn)">${fmtP(ch.sup)}</b> · Direnc <b style="color:var(--red)">${fmtP(ch.res)}</b></span>`+(openP?`<span>Giris <b>${fmtP(openP.entry)}</b> · SL <b style="color:var(--gld)">${fmtP(openP.sl)}</b></span>`:'');
  if(window.LightweightCharts&&d.candles&&d.candles.length){
    const chart=LightweightCharts.createChart(el,{width:el.clientWidth,height:420,layout:{background:{color:'#0b0e11'},textColor:'#848e9c'},grid:{vertLines:{color:'#161b22'},horzLines:{color:'#161b22'}},timeScale:{timeVisible:true,secondsVisible:false,borderColor:'#232933'},rightPriceScale:{borderColor:'#232933'}});
    const cs=chart.addCandlestickSeries({upColor:'#0ecb81',downColor:'#f6465d',borderVisible:false,wickUpColor:'#0ecb81',wickDownColor:'#f6465d'});
    cs.setData(d.candles);
    if(OPT.ema){
      chart.addLineSeries({color:'rgba(240,185,11,0.7)',lineWidth:1,priceLineVisible:false,lastValueVisible:false}).setData(d.ema21);
      chart.addLineSeries({color:'rgba(148,163,184,0.55)',lineWidth:1,priceLineVisible:false,lastValueVisible:false}).setData(d.ema50);
    }
    if(OPT.ch&&ch.res)cs.createPriceLine({price:ch.res,color:'rgba(246,70,93,0.75)',lineWidth:1,lineStyle:2,axisLabelVisible:true,title:'Dir'});
    if(OPT.ch&&ch.sup)cs.createPriceLine({price:ch.sup,color:'rgba(14,203,129,0.75)',lineWidth:1,lineStyle:2,axisLabelVisible:true,title:'Des'});
    if(openP){
      cs.createPriceLine({price:openP.entry,color:'#eaecef',lineWidth:1,lineStyle:0,axisLabelVisible:true,title:'Giris'});
      if(openP.sl)cs.createPriceLine({price:openP.sl,color:'#f0b90b',lineWidth:1,lineStyle:0,axisLabelVisible:true,title:'SL'});
    }
    const n=d.candles.length;
    chart.timeScale().setVisibleLogicalRange({from:Math.max(0,n-65),to:n+4});
  }
  const cinfo=(DATA?.radar?.coins||[]).find(c=>c.symbol===CUR_SYM),cd=document.getElementById('coin-detail');
  if(cinfo){const ck=cinfo.checks||{};cd.innerHTML=`<div class="chk-box"><div class="kl">B · 4s Trend</div><div>${ck.B}</div><div class="ks">ADX4h ${cinfo.adx4} · Kanal ${fmtP(cinfo.b_sup)} - ${fmtP(cinfo.b_res)}</div></div><div class="chk-box"><div class="kl">A · 1s Kirilim</div><div>${ck.A}</div><div class="ks">ADX1h ${cinfo.adx1} · Kanal ${fmtP(cinfo.a_sup)} - ${fmtP(cinfo.a_res)}</div></div><div class="chk-box"><div class="kl">T · Geri Cekilme</div><div>${ck.T}</div><div class="ks">RSI ${cinfo.rsi1} · Hacim ${cinfo.vol_r1}x</div></div><div class="chk-box"><div class="kl">P · Parabolik</div><div>${ck.P}</div><div class="ks">24s ${cinfo.chg24}%</div></div>`;}else cd.innerHTML='';
}
async function loadAll(){try{const r=await fetch('/api/state');DATA=await r.json();renderAll();}catch(e){}}
loadAll();setInterval(loadAll,15000);
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass
    def _send(self, code, body, ctype):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/state": return self._send(200, json.dumps(build_state_payload(), ensure_ascii=False), "application/json; charset=utf-8")
        if u.path == "/api/klines":
            qs = urllib.parse.parse_qs(u.query); sym = (qs.get("symbol") or ["BTC-USDT"])[0]; tf = (qs.get("interval") or ["1h"])[0]
            if tf not in ("1h", "4h", "15m", "1d"): tf = "1h"
            return self._send(200, json.dumps(build_klines_payload(sym, tf), ensure_ascii=False), "application/json; charset=utf-8")
        return self._send(200, HTML_PAGE, "text/html; charset=utf-8")

if __name__ == "__main__": ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
