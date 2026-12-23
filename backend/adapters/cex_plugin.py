"""Isolated async CEX market data plugin using ccxt.async_support (default: binanceus)."""

from __future__ import annotations

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote_plus

import ccxt.async_support as ccxt_async
import httpx

from adapters.models import MarketQuote, utc_now_iso

logger = logging.getLogger(__name__)

FEAR_GREED_API_URL = "https://api.alternative.me/fng/?limit=1"
GOOGLE_NEWS_RSS_BASE = "https://news.google.com/rss/search"

COIN_NEWS_NAMES: dict[str, str] = {
    "BTC": "Bitcoin BTC crypto",
    "ETH": "Ethereum ETH crypto",
    "SOL": "Solana SOL crypto",
    "DOGE": "Dogecoin DOGE crypto",
    "AVAX": "Avalanche AVAX crypto",
    "LINK": "Chainlink LINK crypto",
}

TrendDirection = Literal["UPTREND", "DOWNTREND", "SIDEWAYS"]


@dataclass(frozen=True)
class CexMarketSnapshot:
    """Normalized CEX multi-timeframe + microstructure + sentiment snapshot."""

    exchange: str
    symbol: str
    price: float
    change_15m_pct: float
    change_24h_pct: float
    ema20: float
    ema50: float
    rsi14: float
    volume_ratio: float
    min_notional_usd: float
    change_1h_pct: float = 0.0
    change_4h_pct: float = 0.0
    trend_4h: TrendDirection = "SIDEWAYS"
    support_4h: float = 0.0
    resistance_4h: float = 0.0
    atr_14_pct: float = 0.0
    spread_pct: float | None = None
    orderbook_bid_ratio: float | None = None
    btc_change_1h_pct: float | None = None
    btc_trend_4h: TrendDirection | None = None
    fear_greed_value: int | None = None
    fear_greed_label: str | None = None
    news_headlines: tuple[str, ...] = field(default_factory=tuple)


def compute_ema(values: list[float], period: int) -> float:
    """Compute exponential moving average for a price series."""
    if not values:
        raise ValueError("Cannot compute EMA of empty series")
    k = 2.0 / (period + 1)
    ema = values[0]
    for price in values[1:]:
        ema = price * k + ema * (1.0 - k)
    return round(ema, 4)


def compute_rsi(values: list[float], period: int) -> float:
    """Compute Wilder-style RSI(14) from closing prices."""
    if len(values) <= period:
        return 50.0
    deltas = [values[i] - values[i - 1] for i in range(1, len(values))]
    recent = deltas[-period:]
    gains = [d for d in recent if d > 0]
    losses = [-d for d in recent if d < 0]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_atr_pct(ohlcv: list[list[float]], period: int) -> float:
    """Compute Average True Range as a percentage of latest close."""
    if len(ohlcv) < 2:
        return 0.0
    true_ranges: list[float] = []
    for i in range(1, len(ohlcv)):
        high = float(ohlcv[i][2])
        low = float(ohlcv[i][3])
        prev_close = float(ohlcv[i - 1][4])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        true_ranges.append(tr)
    window = true_ranges[-period:]
    latest_close = float(ohlcv[-1][4])
    if not window or latest_close <= 0:
        return 0.0
    atr = sum(window) / len(window)
    return round((atr / latest_close) * 100.0, 2)


def classify_trend(price: float, ema20: float) -> TrendDirection:
    """Classify 4h directional bias relative to EMA20 with a 0.35% deadband."""
    if ema20 <= 0:
        return "SIDEWAYS"
    diff_pct = ((price - ema20) / ema20) * 100.0
    if diff_pct >= 0.35:
        return "UPTREND"
    if diff_pct <= -0.35:
        return "DOWNTREND"
    return "SIDEWAYS"


def compute_orderbook_metrics(
    bids: list[list[float]],
    asks: list[list[float]],
) -> tuple[float | None, float | None]:
    """Compute (spread_pct, bid_volume_ratio) from top orderbook levels."""
    if not bids or not asks:
        return None, None
    best_bid = float(bids[0][0])
    best_ask = float(asks[0][0])
    spread_pct: float | None = None
    if best_bid > 0 and best_ask >= best_bid:
        mid = (best_bid + best_ask) / 2.0
        spread_pct = round(((best_ask - best_bid) / mid) * 100.0, 4)

    bid_notional = sum(float(lvl[0]) * float(lvl[1]) for lvl in bids[:10])
    ask_notional = sum(float(lvl[0]) * float(lvl[1]) for lvl in asks[:10])
    total = bid_notional + ask_notional
    bid_ratio = round(bid_notional / total, 3) if total > 0 else None
    return spread_pct, bid_ratio


class CexPlugin:
    """Async public market-data connector for a single configured CEX exchange."""

    def __init__(self, exchange_id: str) -> None:
        self._exchange_id = exchange_id.strip().lower()
        exchange_cls = getattr(ccxt_async, self._exchange_id, None)
        if exchange_cls is None:
            raise ValueError(f"Unsupported CCXT exchange id: {self._exchange_id}")
        self._client: ccxt_async.Exchange = exchange_cls(
            {"enableRateLimit": True, "timeout": 15000}
        )
        self._http = httpx.AsyncClient(
            timeout=8.0,
            headers={"User-Agent": "Mozilla/5.0 (compatible; AgenticTradingDesk/0.5)"},
            follow_redirects=True,
        )
        self._markets_loaded = False
        self._fng_cache: tuple[float, int, str] | None = None
        self._btc_cache: tuple[float, float, TrendDirection] | None = None

    @property
    def exchange_id(self) -> str:
        return self._exchange_id

    async def ensure_markets(self) -> None:
        """Load exchange market metadata once for min_notional lookup."""
        if not self._markets_loaded:
            await self._client.load_markets()
            self._markets_loaded = True

    async def close(self) -> None:
        """Close underlying aiohttp and httpx sessions cleanly."""
        await self._client.close()
        await self._http.aclose()

    async def fetch_last_price(self, symbol: str) -> float:
        """Fetch latest spot price for a symbol without API keys."""
        ticker = await self._client.fetch_ticker(symbol)
        last = ticker.get("last") or ticker.get("close")
        if last is None:
            raise RuntimeError(f"No last price returned by {self._exchange_id} for {symbol}")
        return float(last)

    async def fetch_1h_closes(self, symbol: str, limit: int = 48) -> list[float]:
        """Fetch recent 1h closing prices for realized volatility calculation."""
        ohlcv = await self._client.fetch_ohlcv(symbol, timeframe="1h", limit=limit)
        return [float(c[4]) for c in ohlcv if len(c) >= 5]

    async def fetch_ticker_quote(self, symbol: str) -> MarketQuote:
        """Fetch live spot ticker quote (price, 24h change, 24h high/low)."""
        ticker = await self._client.fetch_ticker(symbol)
        return self._ticker_to_quote(symbol, ticker)

    async def fetch_ticker_quotes(self, symbols: list[str]) -> list[MarketQuote]:
        """Fetch live spot ticker quotes in a single batch call when supported by CCXT."""
        if not symbols:
            return []
        try:
            tickers = await self._client.fetch_tickers(symbols)
        except Exception as exc:
            logger.warning(
                "Batch fetch_tickers failed, falling back to sequential fetch",
                extra={"exchange": self._exchange_id, "error": str(exc)},
            )
            quotes: list[MarketQuote] = []
            for sym in symbols:
                try:
                    quotes.append(await self.fetch_ticker_quote(sym))
                except Exception as inner_exc:
                    logger.warning(
                        "Market ticker failed",
                        extra={"symbol": sym, "error": str(inner_exc)},
                    )
            return quotes

        quotes = []
        for sym in symbols:
            ticker = tickers.get(sym)
            if ticker is None:
                continue
            try:
                quotes.append(self._ticker_to_quote(sym, ticker))
            except Exception as exc:
                logger.warning("Invalid batch ticker payload", extra={"symbol": sym, "error": str(exc)})
        return quotes

    def _ticker_to_quote(self, symbol: str, ticker: dict[str, object]) -> MarketQuote:
        """Normalize a raw CCXT ticker dictionary into a MarketQuote."""
        last = ticker.get("last") or ticker.get("close")
        if last is None:
            raise RuntimeError(f"No last price returned by {self._exchange_id} for {symbol}")
        price = float(last)
        return MarketQuote(
            exchange=self._exchange_id,
            symbol=symbol,
            price=price,
            change_24h_pct=round(float(ticker.get("percentage") or 0.0), 2),
            high_24h=float(ticker.get("high") or price),
            low_24h=float(ticker.get("low") or price),
            updated_at=utc_now_iso(),
        )

    async def _fetch_fear_and_greed(self) -> tuple[int | None, str | None]:
        """Fetch free crypto Fear & Greed Index with a 15-minute memory cache."""
        now = time.monotonic()
        if self._fng_cache is not None and (now - self._fng_cache[0]) < 900.0:
            return self._fng_cache[1], self._fng_cache[2]
        try:
            resp = await self._http.get(FEAR_GREED_API_URL, timeout=6.0)
            if resp.status_code != 200:
                return None, None
            items = resp.json().get("data") or []
            if not items:
                return None, None
            val = int(items[0]["value"])
            label = str(items[0].get("value_classification") or "Neutral")
            self._fng_cache = (now, val, label)
            return val, label
        except Exception as exc:
            logger.debug("Fear & Greed lookup skipped", extra={"error": str(exc)})
            return None, None

    async def _fetch_crypto_news(self, symbol: str, limit: int) -> tuple[str, ...]:
        """Fetch recent coin-specific headlines via free Google News RSS."""
        base_coin = symbol.split("/")[0].upper()
        query = COIN_NEWS_NAMES.get(base_coin, f"{base_coin} crypto")
        url = f"{GOOGLE_NEWS_RSS_BASE}?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            resp = await self._http.get(url, timeout=6.0)
            if resp.status_code != 200:
                return ()
            root = ET.fromstring(resp.text)
            headlines: list[str] = []
            for item in root.findall(".//item/title"):
                if item.text and item.text.strip():
                    headlines.append(item.text.strip())
                if len(headlines) >= limit:
                    break
            return tuple(headlines)
        except Exception as exc:
            logger.debug("Crypto RSS lookup skipped", extra={"symbol": symbol, "error": str(exc)})
            return ()

    async def _fetch_btc_regime(self) -> tuple[float | None, TrendDirection | None]:
        """Fetch BTC/USDT 1h change and 4h trend with a 60-second cache."""
        now = time.monotonic()
        if self._btc_cache is not None and (now - self._btc_cache[0]) < 60.0:
            return self._btc_cache[1], self._btc_cache[2]
        try:
            ohlcv_1h, ohlcv_4h = await asyncio.gather(
                self._client.fetch_ohlcv("BTC/USDT", timeframe="1h", limit=5),
                self._client.fetch_ohlcv("BTC/USDT", timeframe="4h", limit=25),
            )
            c1h = [float(c[4]) for c in ohlcv_1h]
            c4h = [float(c[4]) for c in ohlcv_4h]
            btc_1h = round(((c1h[-1] - c1h[-2]) / c1h[-2]) * 100.0, 2) if len(c1h) >= 2 else 0.0
            btc_trend = classify_trend(c4h[-1], compute_ema(c4h[-20:], 20)) if len(c4h) >= 20 else "SIDEWAYS"
            self._btc_cache = (now, btc_1h, btc_trend)
            return btc_1h, btc_trend
        except Exception as exc:
            logger.debug("BTC regime lookup skipped", extra={"error": str(exc)})
            return None, None

    async def _fetch_orderbook_safe(self, symbol: str) -> tuple[float | None, float | None]:
        """Fetch top-10 orderbook spread and bid/ask imbalance safely."""
        try:
            ob = await self._client.fetch_order_book(symbol, limit=10)
            return compute_orderbook_metrics(ob.get("bids") or [], ob.get("asks") or [])
        except Exception as exc:
            logger.debug("Orderbook lookup skipped", extra={"symbol": symbol, "error": str(exc)})
            return None, None

    async def fetch_market_snapshot(self, symbol: str) -> CexMarketSnapshot:
        """Fetch 15m/1h/4h OHLCV, orderbook depth, BTC regime, Fear & Greed, and news."""
        await self.ensure_markets()
        ticker, ohlcv_15m, ohlcv_1h, ohlcv_4h, ob_metrics, fng, headlines, btc_regime = await asyncio.gather(
            self._client.fetch_ticker(symbol),
            self._client.fetch_ohlcv(symbol, timeframe="15m", limit=60),
            self._client.fetch_ohlcv(symbol, timeframe="1h", limit=30),
            self._client.fetch_ohlcv(symbol, timeframe="4h", limit=30),
            self._fetch_orderbook_safe(symbol),
            self._fetch_fear_and_greed(),
            self._fetch_crypto_news(symbol, limit=3),
            self._fetch_btc_regime() if symbol.upper() != "BTC/USDT" else asyncio.sleep(0, result=(None, None)),
        )

        if len(ohlcv_15m) < 20:
            raise RuntimeError(
                f"Insufficient 15m candles ({len(ohlcv_15m)}) from {self._exchange_id} for {symbol}"
            )

        closes_15m = [float(c[4]) for c in ohlcv_15m]
        volumes_15m = [float(c[5]) for c in ohlcv_15m]
        last_price = float(ticker.get("last") or closes_15m[-1])
        prev_close = closes_15m[-2]
        change_15m_pct = round(((last_price - prev_close) / prev_close) * 100.0, 3)
        change_24h_pct = round(float(ticker.get("percentage") or 0.0), 2)

        ema20 = compute_ema(closes_15m[-30:], 20)
        ema50 = compute_ema(closes_15m, 50)
        rsi14 = compute_rsi(closes_15m, 14)

        avg_vol = sum(volumes_15m[-20:-1]) / max(1, len(volumes_15m[-20:-1]))
        volume_ratio = round(volumes_15m[-1] / avg_vol, 2) if avg_vol > 0 else 1.0

        # 1h & 4h multi-timeframe structure + 4h support/resistance + ATR
        closes_1h = [float(c[4]) for c in ohlcv_1h]
        change_1h_pct = (
            round(((last_price - closes_1h[-2]) / closes_1h[-2]) * 100.0, 2)
            if len(closes_1h) >= 2 and closes_1h[-2] > 0
            else 0.0
        )
        closes_4h = [float(c[4]) for c in ohlcv_4h]
        change_4h_pct = (
            round(((last_price - closes_4h[-2]) / closes_4h[-2]) * 100.0, 2)
            if len(closes_4h) >= 2 and closes_4h[-2] > 0
            else 0.0
        )
        trend_4h: TrendDirection = (
            classify_trend(last_price, compute_ema(closes_4h[-20:], 20))
            if len(closes_4h) >= 20
            else "SIDEWAYS"
        )
        recent_4h = ohlcv_4h[-20:] if ohlcv_4h else ohlcv_15m[-20:]
        support_4h = round(min(float(c[3]) for c in recent_4h), 4)
        resistance_4h = round(max(float(c[2]) for c in recent_4h), 4)
        atr_14_pct = compute_atr_pct(ohlcv_4h if len(ohlcv_4h) >= 15 else ohlcv_15m, 14)

        market_info = self._client.markets.get(symbol, {})
        limits = market_info.get("limits", {})
        cost_limits = limits.get("cost", {})
        min_notional = float(cost_limits.get("min") or 10.0)

        spread_pct, bid_ratio = ob_metrics
        fng_val, fng_label = fng
        btc_1h, btc_trend = btc_regime
        if symbol.upper() == "BTC/USDT":
            self._btc_cache = (time.monotonic(), change_1h_pct, trend_4h)

        return CexMarketSnapshot(
            exchange=self._exchange_id,
            symbol=symbol,
            price=last_price,
            change_15m_pct=change_15m_pct,
            change_24h_pct=change_24h_pct,
            ema20=ema20,
            ema50=ema50,
            rsi14=rsi14,
            volume_ratio=volume_ratio,
            min_notional_usd=min_notional,
            change_1h_pct=change_1h_pct,
            change_4h_pct=change_4h_pct,
            trend_4h=trend_4h,
            support_4h=support_4h,
            resistance_4h=resistance_4h,
            atr_14_pct=atr_14_pct,
            spread_pct=spread_pct,
            orderbook_bid_ratio=bid_ratio,
            btc_change_1h_pct=btc_1h,
            btc_trend_4h=btc_trend,
            fear_greed_value=fng_val,
            fear_greed_label=fng_label,
            news_headlines=headlines,
        )
