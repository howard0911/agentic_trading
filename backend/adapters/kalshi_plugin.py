"""US-compliant Kalshi v2 prediction market plugin (Demo play-money & Live) with RSA-PSS auth."""

from __future__ import annotations

import base64
import logging
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

KalshiSigningKey = rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey

from adapters.models import MarketType, PolymarketQuote, TradeRecord, TradeSide, utc_now_iso
from adapters.polymarket_plugin import (
    GOOGLE_NEWS_RSS_BASE,
    PolymarketMarketSnapshot,
    _build_news_query,
    _compute_hours_to_expiry,
)
from core.broker_base import TestnetResetResult
from core.live_broker import ExternalPosition

logger = logging.getLogger(__name__)

KALSHI_DEMO_HOST = "https://demo-api.kalshi.co"
KALSHI_LIVE_HOST = "https://api.elections.kalshi.com"
KALSHI_API_PREFIX = "/trade-api/v2"


def price_to_cents(price: float) -> int:
    """Convert a $0.01-$0.99 dollar price into Kalshi integer cents (1-99)."""
    return max(1, min(99, int(round(price * 100.0))))


def format_kalshi_price(price: float) -> str:
    """Format a $0.01-$0.99 dollar price to Kalshi V2 4-decimal fixed-point string aligned to $0.01."""
    clamped = max(0.01, min(0.99, round(price, 2)))
    return f"{clamped:.4f}"


def build_kalshi_v2_order_payload(
    ticker: str,
    book_side: Literal["bid", "ask"],
    contracts: int,
    yes_limit_price: float,
    client_order_id: str,
) -> dict[str, object]:
    """Build a Kalshi Create Order V2 payload using single-book bid/ask and fixed-point strings."""
    return {
        "ticker": ticker,
        "side": book_side,
        "count": f"{max(1, contracts)}.00",
        "price": format_kalshi_price(yes_limit_price),
        "time_in_force": "good_till_canceled",
        "self_trade_prevention_type": "taker_at_cross",
        "client_order_id": client_order_id[:64],
    }


def size_usd_to_contracts(size_usd: float, entry_price: float) -> int:
    """Compute integer Kalshi contract count from USD notional and per-contract price."""
    safe_price = max(0.01, min(0.99, entry_price))
    return max(1, int(size_usd / safe_price))


def sign_kalshi_request(
    private_key: KalshiSigningKey,
    timestamp_ms: str,
    method: str,
    path_without_query: str,
) -> str:
    """Produce a base64 Ed25519 or RSA-PSS SHA-256 signature for Kalshi v2 API auth."""
    message = f"{timestamp_ms}{method.upper()}{path_without_query}".encode("utf-8")
    if isinstance(private_key, ed25519.Ed25519PrivateKey):
        signature = private_key.sign(message)
    else:
        signature = private_key.sign(
            message,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.DIGEST_LENGTH,
            ),
            hashes.SHA256(),
        )
    return base64.b64encode(signature).decode("utf-8")


def _parse_dollar_field(item: dict[str, object], dollar_key: str, cent_key: str) -> float | None:
    raw_dollar = item.get(dollar_key)
    if raw_dollar is not None and str(raw_dollar).strip() != "":
        try:
            return float(str(raw_dollar))
        except ValueError:
            pass
    raw_cent = item.get(cent_key)
    if raw_cent is not None and str(raw_cent).strip() != "":
        try:
            return float(str(raw_cent)) / 100.0
        except ValueError:
            pass
    return None


class KalshiPlugin:
    """Async US-compliant Kalshi v2 prediction market adapter (Demo & Live)."""

    def __init__(
        self,
        env: Literal["demo", "live"],
        api_key_id: str,
        private_key_path: str,
        live_trading_confirm: str,
        timeout_sec: float,
    ) -> None:
        if env == "live" and live_trading_confirm.strip().upper() != "YES":
            raise RuntimeError(
                "Safety lock: KALSHI_ENV=live requires LIVE_TRADING_CONFIRM=YES in backend/.env."
            )
        self._env = env
        self._host = KALSHI_LIVE_HOST if env == "live" else KALSHI_DEMO_HOST
        self._api_key_id = api_key_id.strip()
        self._private_key: KalshiSigningKey | None = None

        key_path = private_key_path.strip()
        if key_path:
            pem_file = Path(key_path)
            if not pem_file.exists():
                raise FileNotFoundError(f"Kalshi private key file not found: {pem_file}")
            loaded = serialization.load_pem_private_key(pem_file.read_bytes(), password=None)
            if not isinstance(loaded, (rsa.RSAPrivateKey, ed25519.Ed25519PrivateKey)):
                raise ValueError("Kalshi private key must be an RSA or Ed25519 key in PEM format.")
            self._private_key = loaded

        self._client = httpx.AsyncClient(
            base_url=self._host,
            timeout=timeout_sec,
            headers={"User-Agent": "agentic-trading-desk/0.4", "Accept": "application/json"},
            follow_redirects=True,
        )
        self._quote_cache: dict[str, PolymarketQuote] = {}

    @property
    def env(self) -> str:
        return self._env

    @property
    def can_trade(self) -> bool:
        return bool(self._api_key_id and self._private_key is not None)

    @property
    def label(self) -> str:
        return "Kalshi 實盤" if self._env == "live" else "Kalshi 模擬盤"

    async def close(self) -> None:
        await self._client.aclose()

    def _auth_headers(self, method: str, full_path: str) -> dict[str, str]:
        if not self._api_key_id or self._private_key is None:
            raise RuntimeError(
                "Kalshi trading requires KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH in backend/.env."
            )
        ts_ms = str(int(time.time() * 1000))
        sig = sign_kalshi_request(self._private_key, ts_ms, method, full_path)
        return {
            "KALSHI-ACCESS-KEY": self._api_key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts_ms,
            "KALSHI-ACCESS-SIGNATURE": sig,
        }

    def _extract_prices(self, item: dict[str, object]) -> tuple[float, float, float]:
        """Return (yes_price, no_price, spread) in $0.01-$0.99 range."""
        yes_bid = _parse_dollar_field(item, "yes_bid_dollars", "yes_bid")
        yes_ask = _parse_dollar_field(item, "yes_ask_dollars", "yes_ask")
        last_p = _parse_dollar_field(item, "last_price_dollars", "last_price")

        if (
            yes_bid is not None
            and yes_ask is not None
            and yes_ask >= yes_bid
            and 0.01 <= yes_bid <= 0.98
            and 0.02 <= yes_ask <= 0.99
        ):
            yes_p = (yes_bid + yes_ask) / 2.0
            spread = yes_ask - yes_bid
        elif last_p is not None and 0.02 <= last_p <= 0.98:
            yes_p = last_p
            spread = (
                (yes_ask - yes_bid)
                if (yes_bid is not None and yes_ask is not None and yes_ask >= yes_bid)
                else 0.05
            )
        elif yes_bid is not None and 0.02 <= yes_bid <= 0.98:
            yes_p = yes_bid
            spread = (yes_ask - yes_bid) if (yes_ask is not None and yes_ask >= yes_bid) else 0.05
        elif yes_ask is not None and 0.02 <= yes_ask <= 0.98:
            yes_p = yes_ask
            spread = 0.05
        else:
            yes_p = 0.50
            spread = 0.05

        yes_p = round(max(0.01, min(0.99, yes_p)), 4)
        no_p = round(max(0.01, min(0.99, 1.0 - yes_p)), 4)
        return yes_p, no_p, round(max(0.0, min(0.99, spread)), 4)

    async def fetch_top_quotes(
        self,
        limit: int,
        min_liquidity_usd: float,
    ) -> list[PolymarketQuote]:
        """Fetch active binary Kalshi events via /events (excluding parlays and <6h expiries)."""
        resp = await self._client.get(
            f"{KALSHI_API_PREFIX}/events",
            params={"status": "open", "with_nested_markets": "true", "limit": 60},
        )
        resp.raise_for_status()
        events = resp.json().get("events") or []
        now = utc_now_iso()

        live_book_candidates: list[PolymarketQuote] = []
        candidates: list[PolymarketQuote] = []
        fallback: list[PolymarketQuote] = []
        seen_events: set[str] = set()

        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev_ticker = str(ev.get("event_ticker") or "")
            if ev_ticker in seen_events:
                continue
            markets = ev.get("markets") or []
            if not isinstance(markets, list):
                continue

            for item in markets:
                if not isinstance(item, dict):
                    continue
                ticker = str(item.get("ticker") or "").strip()
                if not ticker or ticker.startswith("KXMVE"):
                    continue
                if str(item.get("status") or "").lower() not in ("open", "active", ""):
                    continue

                title = str(item.get("title") or ev.get("title") or ticker).strip()
                yes_bid = _parse_dollar_field(item, "yes_bid_dollars", "yes_bid")
                yes_ask = _parse_dollar_field(item, "yes_ask_dollars", "yes_ask")
                has_real_book = (
                    (yes_bid is not None and 0.01 <= yes_bid <= 0.98)
                    or (yes_ask is not None and 0.02 <= yes_ask <= 0.99)
                )
                yes_p, no_p, spread = self._extract_prices(item)
                end_date = item.get("close_time") or item.get("expected_expiration_time")
                hours_left = _compute_hours_to_expiry(str(end_date)) if end_date else None
                if hours_left is not None and hours_left < 6.0:
                    continue

                vol_24h = float(item.get("volume_24h") or item.get("volume") or 0.0)
                liq_raw = item.get("liquidity_dollars") or item.get("open_interest") or 0.0
                try:
                    liquidity = float(str(liq_raw))
                except ValueError:
                    liquidity = 0.0

                quote = PolymarketQuote(
                    market_id=ticker,
                    slug=ev_ticker or ticker,
                    question=f"[Kalshi] {title}",
                    yes_token_id=f"{ticker}:YES",
                    no_token_id=f"{ticker}:NO",
                    yes_price=yes_p,
                    no_price=no_p,
                    spread=spread,
                    volume_24h=round(vol_24h, 2),
                    liquidity=round(max(liquidity, min_liquidity_usd), 2),
                    end_date=str(end_date) if end_date else None,
                    updated_at=now,
                )
                if has_real_book and 0.10 <= yes_p <= 0.90:
                    live_book_candidates.append(quote)
                    seen_events.add(ev_ticker)
                    break
                if 0.10 <= yes_p <= 0.90:
                    candidates.append(quote)
                    seen_events.add(ev_ticker)
                    break
                fallback.append(quote)

        live_book_candidates.sort(key=lambda q: (q.volume_24h, -q.spread), reverse=True)
        candidates.sort(key=lambda q: (q.volume_24h, -q.spread), reverse=True)
        fallback.sort(key=lambda q: (q.volume_24h, -q.spread), reverse=True)
        selected = live_book_candidates[:limit]
        if len(selected) < limit:
            selected.extend(candidates[: limit - len(selected)])
        if len(selected) < limit:
            selected.extend(fallback[: limit - len(selected)])

        self._quote_cache = {q.market_id: q for q in selected}
        return selected

    async def fetch_market_prices(self, market_id: str) -> tuple[float, float]:
        """Fetch live (yes_price, no_price) for a single Kalshi ticker without news RSS."""
        resp = await self._client.get(f"{KALSHI_API_PREFIX}/markets/{market_id}")
        resp.raise_for_status()
        item = resp.json().get("market") or resp.json()
        yes_p, no_p, _ = self._extract_prices(item)
        return yes_p, no_p

    async def fetch_news_headlines(self, question: str, limit: int) -> list[str]:
        """Fetch recent news headlines via free Google News RSS for Superforecasting context."""
        cleaned_q = question.removeprefix("[Kalshi]").strip()
        query = _build_news_query(cleaned_q)
        url = f"{GOOGLE_NEWS_RSS_BASE}?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            resp = await self._client.get(
                url,
                timeout=8.0,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if resp.status_code != 200:
                return []
            root = ET.fromstring(resp.text)
            headlines: list[str] = []
            for item in root.findall(".//item/title"):
                if item.text and item.text.strip():
                    headlines.append(item.text.strip())
                if len(headlines) >= limit:
                    break
            return headlines
        except Exception as exc:
            logger.debug("Google News RSS lookup skipped", extra={"query": query, "error": str(exc)})
            return []

    async def fetch_market_snapshot(self, market_id: str) -> PolymarketMarketSnapshot:
        """Build a full Kalshi market snapshot (live prices + news) for the PM Analyst Agent."""
        resp = await self._client.get(f"{KALSHI_API_PREFIX}/markets/{market_id}")
        resp.raise_for_status()
        item = resp.json().get("market") or resp.json()
        yes_p, no_p, spread = self._extract_prices(item)
        title = str(item.get("title") or market_id).strip()
        end_date = item.get("close_time") or item.get("expected_expiration_time")
        vol_24h = float(item.get("volume_24h") or item.get("volume") or 0.0)
        liq_raw = item.get("liquidity_dollars") or item.get("open_interest") or 10000.0
        try:
            liquidity = max(float(str(liq_raw)), 10000.0)
        except ValueError:
            liquidity = 10000.0

        headlines = await self.fetch_news_headlines(title, limit=5)
        return PolymarketMarketSnapshot(
            market_id=market_id,
            slug=str(item.get("event_ticker") or market_id),
            question=f"[Kalshi] {title}",
            yes_token_id=f"{market_id}:YES",
            no_token_id=f"{market_id}:NO",
            yes_price=yes_p,
            no_price=no_p,
            spread=spread,
            volume_24h=round(vol_24h, 2),
            liquidity=round(liquidity, 2),
            end_date=str(end_date) if end_date else None,
            hours_to_expiry=_compute_hours_to_expiry(str(end_date)) if end_date else None,
            news_headlines=headlines,
            updated_at=utc_now_iso(),
        )

    async def fetch_balance_usd(self) -> float:
        """Fetch real Kalshi Demo/Live portfolio cash balance in USD."""
        path = f"{KALSHI_API_PREFIX}/portfolio/balance"
        headers = self._auth_headers("GET", path)
        resp = await self._client.get(path, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        return round(float(data.get("balance") or 0.0) / 100.0, 2)

    async def fetch_resting_order_tickers(self) -> set[str]:
        """Return set of PM-<ticker> symbols that currently have resting orders on Kalshi."""
        if not self.can_trade:
            return set()
        path = f"{KALSHI_API_PREFIX}/portfolio/orders"
        headers = self._auth_headers("GET", path)
        try:
            resp = await self._client.get(path, headers=headers, params={"status": "resting"})
            if resp.status_code != 200:
                return set()
            orders = resp.json().get("orders") or []
            result: set[str] = set()
            for item in orders:
                if not isinstance(item, dict):
                    continue
                ticker = str(item.get("ticker") or "").strip()
                if ticker:
                    result.add(f"PM-{ticker}")
            return result
        except Exception as exc:
            logger.debug("Kalshi resting orders lookup skipped", extra={"error": str(exc)})
            return set()

    async def reset_demo_account(self) -> TestnetResetResult:
        """Cancel all resting orders AND close all open positions on Kalshi Demo."""
        if self._env != "demo":
            raise RuntimeError(
                "Safety lock: reset_demo_account is strictly forbidden on Kalshi Live."
            )
        if not self.can_trade:
            return TestnetResetResult(closed_positions=0, canceled_orders=0, cash_usd=0.0, equity_usd=0.0)

        canceled = 0
        list_path = f"{KALSHI_API_PREFIX}/portfolio/orders"
        resp = await self._client.get(
            list_path,
            headers=self._auth_headers("GET", list_path),
            params={"status": "resting"},
        )
        if resp.status_code == 200:
            for item in resp.json().get("orders") or []:
                order_id = str(item.get("order_id") or "").strip()
                if not order_id:
                    continue
                del_path = f"{KALSHI_API_PREFIX}/portfolio/events/orders/{order_id}"
                del_resp = await self._client.delete(
                    del_path, headers=self._auth_headers("DELETE", del_path)
                )
                if del_resp.status_code < 400:
                    canceled += 1

        closed_count = 0
        open_positions = await self.fetch_open_positions_detail()
        for idx, pos in enumerate(open_positions):
            ticker = pos.symbol.removeprefix("PM-")
            res = await self.close_binary_position(
                ticker=ticker,
                side=pos.side,
                size_usd=pos.size_usd,
                entry_price=pos.entry_price,
                exit_price=pos.current_price,
                client_order_id=f"reset_{int(time.time())}_{idx}",
            )
            if res:
                closed_count += 1

        fresh_cash = await self.fetch_balance_usd()
        rem_positions = await self.fetch_open_positions_detail()
        rem_value = sum(p.size_usd + p.pnl_usd for p in rem_positions)
        fresh_equity = round(fresh_cash + rem_value, 2)
        return TestnetResetResult(
            closed_positions=closed_count,
            canceled_orders=canceled,
            cash_usd=fresh_cash,
            equity_usd=fresh_equity,
        )

    async def cancel_all_demo_orders(self) -> tuple[int, float]:
        """Backwards-compatible wrapper around reset_demo_account()."""
        res = await self.reset_demo_account()
        return res.canceled_orders, res.cash_usd

    async def fetch_recent_sell_fills(self, limit: int = 20) -> list[TradeRecord]:
        """Fetch recent Kalshi sell fills as idempotent CLOSE TradeRecords."""
        if not self.can_trade:
            return []
        path = f"{KALSHI_API_PREFIX}/portfolio/fills"
        headers = self._auth_headers("GET", path)
        try:
            resp = await self._client.get(path, headers=headers, params={"limit": str(limit)})
            if resp.status_code != 200:
                return []
            fills = resp.json().get("fills") or []
            result: list[TradeRecord] = []
            for item in fills:
                if not isinstance(item, dict):
                    continue
                if str(item.get("action") or "").lower() != "sell":
                    continue
                fill_id = str(item.get("trade_id") or item.get("fill_id") or item.get("order_id") or "").strip()
                ticker = str(item.get("ticker") or "").strip()
                if not fill_id or not ticker:
                    continue
                side_str = str(item.get("side") or "yes").lower()
                side = TradeSide.YES if side_str == "yes" else TradeSide.NO
                count = float(item.get("count") or 0.0)
                price = _parse_dollar_field(
                    item,
                    "yes_price_dollars" if side == TradeSide.YES else "no_price_dollars",
                    "yes_price" if side == TradeSide.YES else "no_price",
                )
                if count <= 0 or price is None or price <= 0:
                    continue
                size_usd = round(count * price, 2)
                created_at = str(item.get("created_time") or utc_now_iso())
                result.append(
                    TradeRecord(
                        id=f"trd_kalshi_{fill_id}",
                        client_order_id=str(item.get("order_id") or f"kalshi_{fill_id[:12]}"),
                        position_id=f"ext_kalshi_{fill_id[:12]}",
                        market=MarketType.POLYMARKET,
                        symbol=f"PM-{ticker}",
                        title=f"Kalshi 外部平倉 {ticker} ({side.value} x{count:g})",
                        side=side,
                        action="CLOSE",
                        price=round(price, 4),
                        size_usd=size_usd,
                        pnl_usd=None,
                        pnl_pct=None,
                        reason="Kalshi 交易所平倉成交同步",
                        executed_at=created_at,
                    )
                )
            return result
        except Exception as exc:
            logger.debug("Kalshi fills lookup skipped", extra={"error": str(exc)})
            return []

    async def fetch_open_positions_detail(self) -> list[ExternalPosition]:
        """Fetch real open Kalshi binary contract positions for local SQLite sync."""
        if not self.can_trade:
            return []
        path = f"{KALSHI_API_PREFIX}/portfolio/positions"
        headers = self._auth_headers("GET", path)
        resp = await self._client.get(path, headers=headers)
        if resp.status_code != 200:
            return []

        result: list[ExternalPosition] = []
        for item in resp.json().get("market_positions") or []:
            pos_count = int(item.get("position") or 0)
            if pos_count == 0:
                continue
            ticker = str(item.get("ticker") or "").strip()
            if not ticker:
                continue
            side = TradeSide.YES if pos_count > 0 else TradeSide.NO
            contracts = abs(pos_count)
            exposure_cents = float(item.get("market_exposure") or 0.0)
            size_usd = round(exposure_cents / 100.0, 2) if exposure_cents > 0 else round(contracts * 0.50, 2)
            entry_price = round(max(0.01, min(0.99, size_usd / max(contracts, 1))), 4)
            try:
                yes_p, no_p = await self.fetch_market_prices(ticker)
                current_price = yes_p if side == TradeSide.YES else no_p
            except Exception:
                current_price = entry_price
            pnl_pct = round(((current_price - entry_price) / entry_price) * 100.0, 2)
            pnl_usd = round(size_usd * (pnl_pct / 100.0), 2)
            result.append(
                ExternalPosition(
                    market=MarketType.POLYMARKET,
                    symbol=f"PM-{ticker}",
                    title=f"Kalshi 同步持倉 {ticker} ({side.value} x{contracts})",
                    side=side,
                    entry_price=entry_price,
                    current_price=current_price,
                    size_usd=size_usd,
                    pnl_usd=pnl_usd,
                    pnl_pct=pnl_pct,
                    stop_loss=round(max(0.01, entry_price - 0.15), 3),
                    take_profit=round(min(0.99, entry_price + 0.15), 3),
                    expires_at=None,
                )
            )
        return result

    async def place_binary_order(
        self,
        ticker: str,
        side: TradeSide,
        size_usd: float,
        entry_price: float,
        client_order_id: str,
    ) -> dict[str, object]:
        """Submit a real Kalshi V2 YES/NO buy limit order with client_order_id."""
        path = f"{KALSHI_API_PREFIX}/portfolio/events/orders"
        headers = self._auth_headers("POST", path)
        contracts = size_usd_to_contracts(size_usd, entry_price)

        if side == TradeSide.YES:
            book_side: Literal["bid", "ask"] = "bid"
            yes_limit_price = min(0.99, entry_price + 0.02)
        else:
            # Buying NO at entry_price is equivalent to selling YES (ask) at (1 - entry_price)
            book_side = "ask"
            yes_limit_price = max(0.01, (1.0 - entry_price) - 0.02)

        payload = build_kalshi_v2_order_payload(
            ticker=ticker,
            book_side=book_side,
            contracts=contracts,
            yes_limit_price=yes_limit_price,
            client_order_id=client_order_id,
        )

        resp = await self._client.post(path, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Kalshi order rejected HTTP {resp.status_code}: {resp.text[:240]}")
        return dict(resp.json())

    async def close_binary_position(
        self,
        ticker: str,
        side: TradeSide,
        size_usd: float,
        entry_price: float,
        exit_price: float,
        client_order_id: str,
    ) -> dict[str, object]:
        """Submit a real Kalshi V2 YES/NO close limit order for an open position."""
        path = f"{KALSHI_API_PREFIX}/portfolio/events/orders"
        headers = self._auth_headers("POST", path)
        contracts = size_usd_to_contracts(size_usd, entry_price)

        if side == TradeSide.YES:
            book_side: Literal["bid", "ask"] = "ask"
            yes_limit_price = max(0.01, exit_price - 0.02)
        else:
            # Selling NO at exit_price is equivalent to buying YES (bid) at (1 - exit_price)
            book_side = "bid"
            yes_limit_price = min(0.99, (1.0 - exit_price) + 0.02)

        payload = build_kalshi_v2_order_payload(
            ticker=ticker,
            book_side=book_side,
            contracts=contracts,
            yes_limit_price=yes_limit_price,
            client_order_id=f"{client_order_id}_close",
        )

        resp = await self._client.post(path, headers=headers, json=payload)
        if resp.status_code >= 400:
            logger.warning(
                "Kalshi close order non-200",
                extra={"ticker": ticker, "status": resp.status_code, "body": resp.text[:200]},
            )
            return {}
        return dict(resp.json())
