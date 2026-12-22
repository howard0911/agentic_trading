"""Isolated async CEX market data plugin using ccxt.async_support (default: binanceus)."""

from __future__ import annotations

from dataclasses import dataclass

import ccxt.async_support as ccxt_async

from adapters.models import MarketQuote, utc_now_iso


@dataclass(frozen=True)
class CexMarketSnapshot:
    """Normalized CEX technical snapshot passed to the CEX Analyst Agent."""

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
        self._markets_loaded = False

    @property
    def exchange_id(self) -> str:
        return self._exchange_id

    async def ensure_markets(self) -> None:
        """Load exchange market metadata once for min_notional lookup."""
        if not self._markets_loaded:
            await self._client.load_markets()
            self._markets_loaded = True

    async def close(self) -> None:
        """Close underlying aiohttp session cleanly."""
        await self._client.close()

    async def fetch_last_price(self, symbol: str) -> float:
        """Fetch latest spot price for a symbol without API keys."""
        ticker = await self._client.fetch_ticker(symbol)
        last = ticker.get("last") or ticker.get("close")
        if last is None:
            raise RuntimeError(f"No last price returned by {self._exchange_id} for {symbol}")
        return float(last)

    async def fetch_ticker_quote(self, symbol: str) -> MarketQuote:
        """Fetch live spot ticker quote (price, 24h change, 24h high/low)."""
        ticker = await self._client.fetch_ticker(symbol)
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

    async def fetch_market_snapshot(self, symbol: str) -> CexMarketSnapshot:
        """Fetch 15m OHLCV candles, ticker, and min_notional for a symbol."""
        await self.ensure_markets()
        ticker = await self._client.fetch_ticker(symbol)
        ohlcv = await self._client.fetch_ohlcv(symbol, timeframe="15m", limit=60)
        if len(ohlcv) < 20:
            raise RuntimeError(
                f"Insufficient 15m candles ({len(ohlcv)}) from {self._exchange_id} for {symbol}"
            )

        closes = [float(c[4]) for c in ohlcv]
        volumes = [float(c[5]) for c in ohlcv]
        last_price = float(ticker.get("last") or closes[-1])
        prev_close = closes[-2]
        change_15m_pct = round(((last_price - prev_close) / prev_close) * 100.0, 3)
        change_24h_pct = round(float(ticker.get("percentage") or 0.0), 2)

        ema20 = compute_ema(closes[-30:], 20)
        ema50 = compute_ema(closes, 50)
        rsi14 = compute_rsi(closes, 14)

        avg_vol = sum(volumes[-20:-1]) / max(1, len(volumes[-20:-1]))
        volume_ratio = round(volumes[-1] / avg_vol, 2) if avg_vol > 0 else 1.0

        market_info = self._client.markets.get(symbol, {})
        limits = market_info.get("limits", {})
        cost_limits = limits.get("cost", {})
        min_notional = float(cost_limits.get("min") or 10.0)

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
        )
