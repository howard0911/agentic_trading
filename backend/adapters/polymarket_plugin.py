"""Read-only Polymarket Gamma + CLOB public API plugin with free Google News RSS context."""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote_plus

import httpx

from adapters.models import PolymarketQuote, utc_now_iso

logger = logging.getLogger(__name__)

GAMMA_API_BASE = "https://gamma-api.polymarket.com"
CLOB_API_BASE = "https://clob.polymarket.com"
GOOGLE_NEWS_RSS_BASE = "https://news.google.com/rss/search"


@dataclass(frozen=True)
class PolymarketMarketSnapshot:
    """Rich Polymarket binary event snapshot passed exclusively to the PM Analyst Agent."""

    market_id: str
    slug: str
    question: str
    yes_token_id: str
    no_token_id: str
    yes_price: float
    no_price: float
    spread: float
    volume_24h: float
    liquidity: float
    end_date: str | None
    hours_to_expiry: float | None
    news_headlines: list[str]
    updated_at: str


def _parse_json_list(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        except json.JSONDecodeError:
            return []
    return []


def _compute_hours_to_expiry(end_date: str | None) -> float | None:
    if not end_date:
        return None
    try:
        cleaned = end_date.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta_hours = (dt - datetime.now(timezone.utc)).total_seconds() / 3600.0
        return round(delta_hours, 2)
    except ValueError:
        return None


NEWS_STOPWORDS = frozenset(
    {
        "will", "the", "there", "after", "before", "win", "end", "have",
        "been", "for", "with", "this", "that", "from", "into", "more",
        "than", "what", "when", "does", "are", "and", "not", "yes", "no",
    }
)


def _build_news_query(question: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\s]", " ", question)
    words = [w for w in cleaned.split() if len(w) > 2 and w.lower() not in NEWS_STOPWORDS]
    return " ".join(words[:4]) if words else question[:40]


class PolymarketPlugin:
    """Async read-only Polymarket adapter (no wallet private key required in Paper Mode)."""

    def __init__(self, timeout_sec: float) -> None:
        self._client = httpx.AsyncClient(
            timeout=timeout_sec,
            headers={"User-Agent": "agentic-trading-desk/0.3"},
            follow_redirects=True,
        )
        self._quote_cache: dict[str, PolymarketQuote] = {}

    async def close(self) -> None:
        await self._client.aclose()

    async def _fetch_clob_yes_book(self, yes_token_id: str) -> tuple[float | None, float | None]:
        """Return (midpoint_price, spread) from CLOB orderbook, or (None, None) if unavailable."""
        try:
            resp = await self._client.get(
                f"{CLOB_API_BASE}/book",
                params={"token_id": yes_token_id},
            )
            if resp.status_code != 200:
                return None, None
            data = resp.json()
            bids = data.get("bids") or []
            asks = data.get("asks") or []
            best_bid = max((float(b["price"]) for b in bids if "price" in b), default=None)
            best_ask = min((float(a["price"]) for a in asks if "price" in a), default=None)
            if best_bid is not None and best_ask is not None and best_ask >= best_bid:
                mid = round((best_bid + best_ask) / 2.0, 4)
                spread = round(best_ask - best_bid, 4)
                return mid, spread
            return None, None
        except Exception as exc:
            logger.debug("CLOB book lookup skipped", extra={"token_id": yes_token_id, "error": str(exc)})
            return None, None

    async def fetch_token_price(self, token_id: str) -> float:
        """Fetch live midpoint price ($0.01-$0.99) for a YES or NO CLOB token."""
        resp = await self._client.get(
            f"{CLOB_API_BASE}/midpoint",
            params={"token_id": token_id},
        )
        resp.raise_for_status()
        data = resp.json()
        mid = float(data["mid"])
        return round(max(0.01, min(0.99, mid)), 4)

    async def fetch_top_quotes(
        self,
        limit: int,
        min_liquidity_usd: float,
    ) -> list[PolymarketQuote]:
        """Fetch top active liquid binary (YES/NO) Polymarket events from Gamma + CLOB."""
        resp = await self._client.get(
            f"{GAMMA_API_BASE}/markets",
            params={
                "active": "true",
                "closed": "false",
                "archived": "false",
                "limit": 40,
                "order": "volume24hr",
                "ascending": "false",
            },
        )
        resp.raise_for_status()
        raw_markets = resp.json()
        if not isinstance(raw_markets, list):
            return []

        quotes: list[PolymarketQuote] = []
        fresh_cache: dict[str, PolymarketQuote] = {}
        now = utc_now_iso()

        for item in raw_markets:
            if len(quotes) >= limit:
                break
            if not isinstance(item, dict):
                continue

            outcomes = [o.lower() for o in _parse_json_list(item.get("outcomes"))]
            prices_raw = _parse_json_list(item.get("outcomePrices"))
            token_ids = _parse_json_list(item.get("clobTokenIds"))
            if len(outcomes) != 2 or len(prices_raw) != 2 or len(token_ids) != 2:
                continue
            if outcomes[0] != "yes" or outcomes[1] != "no":
                continue

            try:
                yes_price = float(prices_raw[0])
                no_price = float(prices_raw[1])
                liquidity = float(item.get("liquidityNum") or item.get("liquidity") or 0.0)
                volume_24h = float(item.get("volume24hr") or 0.0)
            except (TypeError, ValueError):
                continue

            if liquidity < min_liquidity_usd:
                continue
            if yes_price <= 0.03 or yes_price >= 0.97:
                continue

            end_date = item.get("endDate") or item.get("endDateIso")
            hours_left = _compute_hours_to_expiry(str(end_date)) if end_date else None
            if hours_left is not None and hours_left <= 1.0:
                continue

            yes_token_id = token_ids[0]
            no_token_id = token_ids[1]
            clob_mid, clob_spread = await self._fetch_clob_yes_book(yes_token_id)
            if clob_mid is not None and 0.01 <= clob_mid <= 0.99:
                yes_price = round(clob_mid, 4)
                no_price = round(max(0.01, min(0.99, 1.0 - yes_price)), 4)
            spread = clob_spread if clob_spread is not None else round(abs(1.0 - yes_price - no_price), 4)

            market_id = str(item.get("id") or "")
            if not market_id:
                continue

            quote = PolymarketQuote(
                market_id=market_id,
                slug=str(item.get("slug") or market_id),
                question=str(item.get("question") or market_id),
                yes_token_id=yes_token_id,
                no_token_id=no_token_id,
                yes_price=round(yes_price, 4),
                no_price=round(no_price, 4),
                spread=round(spread, 4),
                volume_24h=round(volume_24h, 2),
                liquidity=round(liquidity, 2),
                end_date=str(end_date) if end_date else None,
                updated_at=now,
            )
            fresh_cache[market_id] = quote
            quotes.append(quote)

        self._quote_cache = fresh_cache
        return quotes

    async def fetch_market_prices(self, market_id: str) -> tuple[float, float]:
        """Fetch live (yes_price, no_price) for a single market without news RSS."""
        quote = self._quote_cache.get(market_id)
        yes_token_id = quote.yes_token_id if quote is not None else ""
        fallback_yes = quote.yes_price if quote is not None else 0.5

        if not yes_token_id:
            resp = await self._client.get(f"{GAMMA_API_BASE}/markets/{market_id}")
            resp.raise_for_status()
            item = resp.json()
            prices_raw = _parse_json_list(item.get("outcomePrices"))
            token_ids = _parse_json_list(item.get("clobTokenIds"))
            if len(prices_raw) < 2 or len(token_ids) < 2:
                raise ValueError(f"Market {market_id} is not a valid binary YES/NO market.")
            fallback_yes = float(prices_raw[0])
            yes_token_id = token_ids[0]

        clob_mid, _ = await self._fetch_clob_yes_book(yes_token_id)
        yes_price = round(
            max(0.01, min(0.99, clob_mid if clob_mid is not None else fallback_yes)), 4
        )
        no_price = round(max(0.01, min(0.99, 1.0 - yes_price)), 4)
        return yes_price, no_price

    async def fetch_news_headlines(self, question: str, limit: int) -> list[str]:
        """Fetch recent news headlines via free Google News RSS for Superforecasting context."""
        query = _build_news_query(question)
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
        """Build a full Polymarket snapshot (live CLOB odds + news headlines) for one market."""
        quote = self._quote_cache.get(market_id)
        if quote is None:
            resp = await self._client.get(f"{GAMMA_API_BASE}/markets/{market_id}")
            resp.raise_for_status()
            item = resp.json()
            prices_raw = _parse_json_list(item.get("outcomePrices"))
            token_ids = _parse_json_list(item.get("clobTokenIds"))
            if len(prices_raw) < 2 or len(token_ids) < 2:
                raise ValueError(f"Market {market_id} is not a valid binary YES/NO market.")
            yes_price = float(prices_raw[0])
            no_price = float(prices_raw[1])
            end_date = item.get("endDate") or item.get("endDateIso")
            quote = PolymarketQuote(
                market_id=market_id,
                slug=str(item.get("slug") or market_id),
                question=str(item.get("question") or market_id),
                yes_token_id=token_ids[0],
                no_token_id=token_ids[1],
                yes_price=round(yes_price, 4),
                no_price=round(no_price, 4),
                spread=0.02,
                volume_24h=round(float(item.get("volume24hr") or 0.0), 2),
                liquidity=round(float(item.get("liquidityNum") or item.get("liquidity") or 0.0), 2),
                end_date=str(end_date) if end_date else None,
                updated_at=utc_now_iso(),
            )

        clob_mid, clob_spread = await self._fetch_clob_yes_book(quote.yes_token_id)
        yes_price = round(clob_mid, 4) if clob_mid is not None else quote.yes_price
        no_price = round(max(0.01, min(0.99, 1.0 - yes_price)), 4)
        spread = clob_spread if clob_spread is not None else quote.spread
        headlines = await self.fetch_news_headlines(quote.question, limit=5)

        return PolymarketMarketSnapshot(
            market_id=quote.market_id,
            slug=quote.slug,
            question=quote.question,
            yes_token_id=quote.yes_token_id,
            no_token_id=quote.no_token_id,
            yes_price=yes_price,
            no_price=no_price,
            spread=spread,
            volume_24h=quote.volume_24h,
            liquidity=quote.liquidity,
            end_date=quote.end_date,
            hours_to_expiry=_compute_hours_to_expiry(quote.end_date),
            news_headlines=headlines,
            updated_at=utc_now_iso(),
        )
