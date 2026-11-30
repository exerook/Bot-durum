import hashlib
import hmac
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request

PUBLIC_BASE = "https://open-api.bingx.com"  # yalnız piyasa verisi (mum/fiyat, anahtarsız); hesap ve emirler DEMO adresinde


class BingXDemoClient:
    def __init__(self, api_key: str, api_secret: str, base_url: str):
        if "open-api-vst.bingx.com" not in base_url:
            raise RuntimeError("GUVENLIK IHLALI: Sadece DEMO URL kabul edilir.")
        self._api_key = api_key
        self._api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self._contracts_cache = {}
        self.is_hedge_mode = True

    def _sign(self, query_str: str) -> str:
        return hmac.new(
            self._api_secret.encode("utf-8"),
            query_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    _son_istek = 0.0
    ARALIK_SN = 0.2   # BingX hiz siniri (code 100410): istekler arasi en az 0,2 sn

    def _request(self, method: str, path: str, params: dict = None, signed: bool = True, host: str = None,
                 _tekrar: bool = False) -> dict:
        orijinal = dict(params or {})
        bekle = self.ARALIK_SN - (time.time() - BingXDemoClient._son_istek)
        if bekle > 0:
            time.sleep(bekle)
        BingXDemoClient._son_istek = time.time()
        params = dict(orijinal)
        if signed:
            params["timestamp"] = str(int(time.time() * 1000))
            params["recvWindow"] = "10000"

        sorted_items = sorted((k, str(v)) for k, v in params.items() if v is not None)
        query_str = urllib.parse.urlencode(sorted_items)
        if signed:
            sig = self._sign(query_str)
            full_query = f"{query_str}&signature={sig}" if query_str else f"signature={sig}"
        else:
            full_query = query_str

        url = f"{host or (self.base_url if signed else PUBLIC_BASE)}{path}"
        if full_query:
            url = f"{url}?{full_query}"

        headers = {"User-Agent": "gemibot/1.0"}
        if signed:
            headers["X-BX-APIKEY"] = self._api_key

        req = urllib.request.Request(url, method=method.upper(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:300]
            if e.code == 429 and method.upper() == "GET" and not _tekrar:
                time.sleep(1.5)
                return self._request(method, path, orijinal, signed, host, _tekrar=True)
            raise RuntimeError(f"BingX HTTP {e.code} ({path}): {body}") from None
        except Exception as e:
            raise RuntimeError(f"BingX baglanti hatasi ({path}): {type(e).__name__}") from None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise RuntimeError(f"BingX gecersiz JSON yaniti ({path})") from None

        if isinstance(data, dict) and data.get("code", 0) != 0:
            if str(data.get("code")) == "100410" and method.upper() == "GET" and not _tekrar:   # "sonra tekrar dene"
                time.sleep(1.5)
                return self._request(method, path, orijinal, signed, host, _tekrar=True)
            raise RuntimeError(f"BingX API hata ({path}): code={data.get('code')} msg={data.get('msg')}")
        return data

    def detect_position_mode(self) -> bool:
        try:
            res = self._request("GET", "/openApi/swap/v1/positionSide/dual", signed=True)
            val = res.get("data", {}).get("dualSidePosition", True)
            self.is_hedge_mode = str(val).lower() == "true"
        except Exception:
            self.is_hedge_mode = True
        return self.is_hedge_mode

    def load_contracts(self) -> dict:
        res = self._request("GET", "/openApi/swap/v2/quote/contracts", signed=False)
        contracts = {}
        for item in res.get("data", []):
            sym = item.get("symbol")
            if sym:
                contracts[sym] = {
                    "pricePrecision": int(item.get("pricePrecision", 2)),
                    "quantityPrecision": int(item.get("quantityPrecision", 4)),
                    "tradeMinQuantity": float(item.get("tradeMinQuantity", 0.001)),
                    "tradeMinUSDT": float(item.get("tradeMinUSDT", 5.0)),
                }
        self._contracts_cache = contracts
        return contracts

    def get_contract(self, symbol: str) -> dict:
        if symbol not in self._contracts_cache:
            self.load_contracts()
        c = self._contracts_cache.get(symbol)
        if c is None:   # tahmini hassasiyetle emir verilmez (kucuk fiyatli coinde SL/TP 0'a yuvarlanabilir)
            raise RuntimeError(f"Kontrat bilgisi yok: {symbol}")
        return c

    def format_price(self, symbol: str, price: float) -> str:
        prec = self.get_contract(symbol)["pricePrecision"]
        return f"{round(float(price), prec):.{prec}f}"

    def format_qty(self, symbol: str, qty: float) -> str:
        prec = self.get_contract(symbol)["quantityPrecision"]
        factor = 10 ** prec
        floored = math.floor(float(qty) * factor) / factor
        return f"{floored:.{prec}f}"

    def get_balance(self) -> dict:
        res = self._request("GET", "/openApi/swap/v2/user/balance", signed=True)
        bal = res.get("data", {}).get("balance", {})
        if isinstance(bal, list):
            bal = next((b for b in bal if b.get("asset") in ("VST", "USDT")), bal[0] if bal else {})
        return {
            "asset": bal.get("asset", "VST"),
            "balance": float(bal.get("balance", 0.0)),
            "equity": float(bal.get("equity", bal.get("balance", 0.0))),
            "availableMargin": float(bal.get("availableMargin", 0.0)),
            "unrealizedProfit": float(bal.get("unrealizedProfit", 0.0)),
        }

    def get_positions(self) -> list:
        res = self._request("GET", "/openApi/swap/v2/user/positions", signed=True)
        out = []
        for p in res.get("data", []) or []:
            amt = float(p.get("positionAmt", 0.0))
            if abs(amt) <= 0:
                continue
            pos_side = str(p.get("positionSide", "BOTH")).upper()
            if pos_side == "BOTH":
                yon = "LONG" if amt > 0 else "SHORT"
            else:
                yon = pos_side
            out.append({
                "symbol": p.get("symbol"),
                "yon": yon,
                "positionSide": pos_side,
                "quantity": abs(amt),
                "entryPrice": float(p.get("avgPrice", 0.0)),
                "markPrice": float(p.get("markPrice", 0.0)),
                "unrealizedProfit": float(p.get("unrealizedProfit", 0.0)),
                "leverage": int(float(p.get("leverage", 1))),
            })
        return out

    def get_klines(self, symbol: str, interval: str, limit: int = 210) -> list:
        res = self._request(
            "GET",
            "/openApi/swap/v3/quote/klines",
            {"symbol": symbol, "interval": interval, "limit": limit},
            signed=False,
        )
        raw = res.get("data", []) or []
        candles = []
        for c in raw:
            candles.append({
                "time": int(c.get("time", 0)),
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
                "volume": float(c["volume"]),
            })
        candles.sort(key=lambda x: x["time"])
        return candles

    def get_ticker(self, symbol: str) -> dict:
        res = self._request("GET", "/openApi/swap/v2/quote/ticker", {"symbol": symbol}, signed=False)
        d = res.get("data", {}) or {}
        return {
            "lastPrice": float(d.get("lastPrice", 0.0)),
            "priceChangePercent": float(d.get("priceChangePercent", 0.0)),
            "highPrice": float(d.get("highPrice", 0.0)),
            "lowPrice": float(d.get("lowPrice", 0.0)),
            "volume": float(d.get("volume", 0.0)),
        }

    def get_all_tickers(self) -> list:
        """Butun USDT vadelilerin 24 saatlik ozeti (tek istek): tarayici en likit coinleri ve en hareketlileri buradan secer."""
        res = self._request("GET", "/openApi/swap/v2/quote/ticker", signed=False)
        d = res.get("data", []) or []
        return d if isinstance(d, list) else []

    def get_funding(self, symbol: str) -> dict:
        res = self._request("GET", "/openApi/swap/v2/quote/premiumIndex", {"symbol": symbol}, signed=False)
        d = res.get("data", {}) or {}
        if isinstance(d, list):
            d = d[0] if d else {}
        return {
            "markPrice": float(d.get("markPrice", 0.0)),
            "lastFundingRate": float(d.get("lastFundingRate", 0.0)),
        }

    def get_income(self, symbol: str, start_ms: int) -> list:
        """Hesap hareketleri (REALIZED_PNL, TRADING_FEE, FUNDING_FEE ...): kapanan islemin komisyon sonrasi net sonucu icin."""
        res = self._request("GET", "/openApi/swap/v2/user/income",
                            {"symbol": symbol, "startTime": int(start_ms), "limit": 1000}, signed=True)
        d = res.get("data", []) or []
        return d if isinstance(d, list) else []

    def get_demo_mark(self, symbol: str) -> float:
        """DEMO borsasinin kendi isaret (mark) fiyati: SL/TP bu fiyata gore tetiklenir (Gemini uyarisi, 28 Kasim)."""
        res = self._request("GET", "/openApi/swap/v2/quote/premiumIndex", {"symbol": symbol}, signed=False, host=self.base_url)
        d = res.get("data", {}) or {}
        if isinstance(d, list):
            d = d[0] if d else {}
        return float(d.get("markPrice", 0.0))

    def set_margin_isolated(self, symbol: str) -> None:
        try:
            self._request(
                "POST",
                "/openApi/swap/v2/trade/marginType",
                {"symbol": symbol, "marginType": "ISOLATED"},
                signed=True,
            )
        except RuntimeError as e:
            if "No need to change" not in str(e) and "already" not in str(e).lower():
                pass

    def set_leverage(self, symbol: str, yon: str, leverage: int) -> None:
        side = yon.upper() if self.is_hedge_mode else "BOTH"
        self._request(
            "POST",
            "/openApi/swap/v2/trade/leverage",
            {"symbol": symbol, "side": side, "leverage": int(leverage)},
            signed=True,
        )

    def _order_sides(self, yon: str, is_close: bool) -> dict:
        yon = yon.upper()
        if not is_close:
            side = "BUY" if yon == "LONG" else "SELL"
        else:
            side = "SELL" if yon == "LONG" else "BUY"

        if self.is_hedge_mode:
            return {"side": side, "positionSide": yon}
        params = {"side": side, "positionSide": "BOTH"}
        if is_close:
            params["reduceOnly"] = "true"
        return params

    def place_market_order(self, symbol: str, yon: str, quantity: float, is_close: bool = False) -> dict:
        params = {
            "symbol": symbol,
            "type": "MARKET",
            "quantity": self.format_qty(symbol, quantity),
        }
        params.update(self._order_sides(yon, is_close=is_close))
        res = self._request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
        return res.get("data", {}).get("order", res.get("data", {}))

    def place_stop_order(self, symbol: str, yon: str, quantity: float, stop_price: float, order_type: str = "STOP_MARKET") -> dict:
        params = {
            "symbol": symbol,
            "type": order_type,
            "quantity": self.format_qty(symbol, quantity),
            "stopPrice": self.format_price(symbol, stop_price),
            "workingType": "MARK_PRICE",
        }
        params.update(self._order_sides(yon, is_close=True))
        res = self._request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
        return res.get("data", {}).get("order", res.get("data", {}))

    def get_open_orders(self, symbol: str) -> list:
        res = self._request("GET", "/openApi/swap/v2/trade/openOrders", {"symbol": symbol}, signed=True)
        return res.get("data", {}).get("orders", []) or []

    def cancel_order(self, symbol: str, order_id: str) -> None:
        self._request(
            "DELETE",
            "/openApi/swap/v2/trade/order",
            {"symbol": symbol, "orderId": str(order_id)},
            signed=True,
        )
