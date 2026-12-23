"""Lightweight multi-market orchestrator coordinating CEX, US Stocks, Prediction Markets, and Reflector."""

from __future__ import annotations

import asyncio
import logging
import time

from adapters.alpaca_stock_plugin import AlpacaStockPlugin, is_us_stock_symbol
from adapters.cex_plugin import CexPlugin
from adapters.models import (
    ExecutionMode,
    FeedEvent,
    MarketQuote,
    MarketType,
    NodeStatus,
    PipelineNodeId,
    PipelineNodeState,
    PolymarketQuote,
    Position,
    TradeSide,
    new_id,
    utc_now_iso,
)
from adapters.polymarket_plugin import PolymarketPlugin
from agents.cex_pipeline import (
    AnalystReport,
    ChiefDecision,
    DebateArgument,
    format_snapshot_prompt,
    pick_best_cex_symbol,
    run_cex_symbol_cycle,
)
from agents.llm_client import TieredLlmClient
from agents.pm_pipeline import (
    PmAnalystReport,
    PmChiefDecision,
    format_polymarket_prompt,
    run_polymarket_cycle,
)
from agents.reflector import TradeReflection, reflect_on_closed_position
from core.database import Database
from core.event_bus import EventBus
from core.notifier import TelegramNotifier
from core.paper_broker import PaperBroker
from core.risk_manager import RiskConfig
from mock_runner import make_idle_pipeline

logger = logging.getLogger(__name__)

__all__ = [
    "AnalystReport",
    "ChiefDecision",
    "DebateArgument",
    "LiveCexOrchestrator",
    "PmAnalystReport",
    "PmChiefDecision",
    "TradeReflection",
]


class LiveCexOrchestrator:
    """Schedules live market data polling, multi-agent pipelines, and post-trade reflection."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        broker: PaperBroker,
        cex: CexPlugin,
        polymarket: PolymarketPlugin | None,
        llm: TieredLlmClient,
        notifier: TelegramNotifier,
        symbols: list[str],
        pm_top_limit: int,
        pm_min_liquidity_usd: float,
        risk_config: RiskConfig,
        scan_interval_sec: float = 30.0,
        cex_trigger_change_pct: float = 0.15,
        stock_plugin: AlpacaStockPlugin | None = None,
        stock_symbols: list[str] | None = None,
    ) -> None:
        self._db = db
        self._bus = bus
        self._broker = broker
        self._cex = cex
        self._polymarket = polymarket
        self._stock_plugin = stock_plugin
        self._stock_symbols = stock_symbols or []
        self._llm = llm
        self._notifier = notifier
        self._symbols = symbols
        self._pm_top_limit = pm_top_limit
        self._pm_min_liquidity_usd = pm_min_liquidity_usd
        self._risk_config = risk_config
        self._scan_interval_sec = max(10.0, scan_interval_sec)
        self._cex_trigger_change_pct = max(0.05, cex_trigger_change_pct)
        self.paused = False
        self.execution_mode = ExecutionMode.TICKET
        self.cex_trading_enabled = True
        self.pm_trading_enabled = polymarket is not None
        self.pipeline: dict[PipelineNodeId, PipelineNodeState] = make_idle_pipeline()
        self.market_quotes: dict[str, MarketQuote] = {}
        self.polymarket_quotes: dict[str, PolymarketQuote] = {}
        self._consecutive_api_errors = 0
        self._symbol_cursor = 0
        self._pm_cursor = 0
        self._scan_count = 0
        self._pm_last_run: dict[str, tuple[float, float]] = {}
        self._cex_last_run: dict[str, float] = {}
        self._cex_cooldown_sec = 120.0
        self._sl_cooldown_until: dict[str, float] = {}
        self._sl_cooldown_sec = 1800.0
        self._pm_cooldown_sec = 1800.0
        self._pm_min_price_move = 0.02
        self._run_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._scan_loop(), name="live-cex-scan-loop"),
            asyncio.create_task(self._price_tick_loop(), name="live-cex-price-loop"),
        ]

    def reset_runtime_state(self) -> None:
        """Clear in-memory cooldowns, error counters, and pipeline UI state after account reset."""
        self._consecutive_api_errors = 0
        self._cex_last_run.clear()
        self._pm_last_run.clear()
        self._sl_cooldown_until.clear()
        self.pipeline = make_idle_pipeline()

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        await self._cex.close()
        if self._stock_plugin is not None:
            await self._stock_plugin.close()
        if self._polymarket is not None:
            await self._polymarket.close()

    async def trigger_now(self, symbol: str | None, market: MarketType) -> str:
        """Manually run one full real-data multi-agent cycle immediately."""
        try:
            if market == MarketType.POLYMARKET:
                if self._polymarket is None:
                    raise RuntimeError("Polymarket 插件目前未啟用。")
                if not self.polymarket_quotes:
                    quotes = await self._polymarket.fetch_top_quotes(
                        self._pm_top_limit, self._pm_min_liquidity_usd
                    )
                    for q in quotes:
                        self.polymarket_quotes[q.market_id] = q
                pm_ids = list(self.polymarket_quotes.keys())
                target_id = symbol or (pm_ids[self._pm_cursor % len(pm_ids)] if pm_ids else "")
                if not target_id:
                    raise RuntimeError("目前無法取得活躍的 Polymarket 預測市場。")
                self._pm_cursor += 1
                await self._run_polymarket_cycle(target_id, force=True)
                return target_id

            target = symbol or self._symbols[self._symbol_cursor % len(self._symbols)]
            self._symbol_cursor += 1
            await self._run_symbol_cycle(target, force=True)
            return target
        except Exception as exc:
            logger.warning(
                "Manual trigger failed",
                extra={"market": market.value, "symbol": symbol, "error": str(exc)},
            )
            msg = f"手動觸發分析失敗：{exc}"
            await self._set_node("trigger", NodeStatus.BLOCKED, msg, "觸發失敗", None, 0.0, market=market)
            await self._bus.emit(
                FeedEvent(
                    id=new_id("evt"),
                    timestamp=utc_now_iso(),
                    type="STEP_BLOCKED",
                    market=market,
                    tag="觸發失敗",
                    message=msg,
                    node_id="trigger",
                    status=NodeStatus.BLOCKED,
                    token_cost=0.0,
                    data={},
                ),
                persist=True,
            )
            return symbol or ""

    async def _set_node(
        self,
        node_id: PipelineNodeId,
        status: NodeStatus,
        summary: str,
        tag: str,
        confidence: float | None,
        token_cost: float,
        market: MarketType = MarketType.CEX,
    ) -> None:
        if token_cost > 0:
            daily_cost = await self._db.add_llm_cost(token_cost)
        else:
            _, _, daily_cost = await self._db.get_account_state()

        node_state = PipelineNodeState(
            node_id=node_id,
            status=status,
            summary=summary,
            confidence=confidence,
            token_cost=token_cost,
            updated_at=utc_now_iso(),
        )
        self.pipeline[node_id] = node_state
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=node_state.updated_at,
                type="AGENT_STEP",
                market=market,
                tag=tag,
                message=summary,
                node_id=node_id,
                status=status,
                token_cost=token_cost,
                data={
                    "node": node_state.model_dump(),
                    "daily_llm_cost": round(daily_cost, 4),
                },
            ),
            persist=(status in (NodeStatus.PASSED, NodeStatus.BLOCKED)),
        )

    async def _reset_pipeline(self, label: str, market: MarketType = MarketType.CEX) -> None:
        self.pipeline = make_idle_pipeline()
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="PIPELINE_RESET",
                market=market,
                tag="即時掃描",
                message=f"開始掃描 {label}",
                node_id=None,
                status=None,
                token_cost=0.0,
                data={"pipeline": {k: v.model_dump() for k, v in self.pipeline.items()}},
            ),
            persist=False,
        )

    async def _run_symbol_cycle(self, symbol: str, force: bool) -> None:
        await run_cex_symbol_cycle(self, symbol, force)

    async def _run_polymarket_cycle(self, market_id: str, force: bool) -> None:
        await run_polymarket_cycle(self, market_id, force)

    async def reflect_on_closed_position(self, pos: Position, exit_reason: str) -> str | None:
        """Low-frequency post-trade Reflector Agent that distills one reusable lesson into SQLite."""
        return await reflect_on_closed_position(self, pos, exit_reason)

    async def _pick_best_cex_symbol(self) -> str:
        return await pick_best_cex_symbol(self)

    async def _scan_loop(self) -> None:
        await asyncio.sleep(3.0)
        while True:
            if not self.paused:
                can_cex = self.cex_trading_enabled and bool(self._symbols)
                can_pm = (
                    self.pm_trading_enabled
                    and self._polymarket is not None
                    and bool(self.polymarket_quotes)
                )
                if can_cex or can_pm:
                    self._scan_count += 1
                    if can_pm and (not can_cex or self._scan_count % 2 == 0):
                        pm_ids = list(self.polymarket_quotes.keys())
                        target_id = pm_ids[self._pm_cursor % len(pm_ids)]
                        self._pm_cursor += 1
                        await self._run_polymarket_cycle(target_id, force=False)
                    elif can_cex:
                        symbol = await self._pick_best_cex_symbol()
                        await self._run_symbol_cycle(symbol, force=False)
            await asyncio.sleep(self._scan_interval_sec)

    async def _price_tick_loop(self) -> None:
        tick_count = 0
        while True:
            try:
                quotes_list: list[MarketQuote] = []
                try:
                    cex_quotes = await self._cex.fetch_ticker_quotes(self._symbols)
                    for quote in cex_quotes:
                        self.market_quotes[quote.symbol] = quote
                        quotes_list.append(quote)
                except Exception as exc:
                    logger.warning("CEX batch ticker failed", extra={"error": str(exc)})

                if self._stock_plugin is not None and self._stock_symbols:
                    if tick_count % 2 == 0:
                        try:
                            stock_quotes = await self._stock_plugin.fetch_ticker_quotes(self._stock_symbols)
                            for sq in stock_quotes:
                                self.market_quotes[sq.symbol] = sq
                        except Exception as exc:
                            logger.warning("Stock ticker failed", extra={"error": str(exc)})
                    for sym in self._stock_symbols:
                        cached_sq = self.market_quotes.get(sym)
                        if cached_sq is not None:
                            quotes_list.append(cached_sq)

                if self._polymarket is not None and tick_count % 5 == 0:
                    try:
                        pm_list = await self._polymarket.fetch_top_quotes(
                            self._pm_top_limit, self._pm_min_liquidity_usd
                        )
                        if pm_list:
                            self.polymarket_quotes = {q.market_id: q for q in pm_list}
                    except Exception as exc:
                        logger.warning("Polymarket ticker failed", extra={"error": str(exc)})

                tick_count += 1

                if quotes_list or self.polymarket_quotes:
                    await self._bus.emit(
                        FeedEvent(
                            id=new_id("mkt"),
                            timestamp=utc_now_iso(),
                            type="MARKET_TICK",
                            market=MarketType.SYSTEM,
                            tag="即時行情",
                            message="更新雙市場報價",
                            node_id=None,
                            status=None,
                            token_cost=0.0,
                            data={
                                "quotes": [q.model_dump() for q in quotes_list],
                                "polymarket_quotes": [
                                    q.model_dump() for q in self.polymarket_quotes.values()
                                ],
                            },
                        ),
                        persist=False,
                    )

                if not self.paused:
                    positions = await self._broker.list_open_positions()
                    for pos in positions:
                        if pos.market == MarketType.CEX:
                            try:
                                cached = self.market_quotes.get(pos.symbol)
                                if cached is not None:
                                    live_price = cached.price
                                elif is_us_stock_symbol(pos.symbol) and self._stock_plugin is not None:
                                    live_price = await self._stock_plugin.fetch_last_price(pos.symbol)
                                else:
                                    live_price = await self._cex.fetch_last_price(pos.symbol)
                                updated = await self._broker.mark_position_price(pos.id, live_price)
                                if updated.status.value == "closed":
                                    await self._notifier.send(
                                        f"[自動平倉] {updated.symbol} @ ${updated.current_price:,.2f} PnL ${updated.pnl_usd:+.2f}"
                                    )
                                    if updated.pnl_usd < 0:
                                        self._sl_cooldown_until[updated.symbol] = (
                                            time.monotonic() + self._sl_cooldown_sec
                                        )
                                    exit_reason = "觸及停利目標" if updated.pnl_usd >= 0 else "觸及硬停損"
                                    asyncio.create_task(
                                        self.reflect_on_closed_position(updated, exit_reason),
                                        name=f"reflect-{updated.id}",
                                    )
                            except Exception as exc:
                                logger.warning("Live price tick failed", extra={"symbol": pos.symbol, "error": str(exc)})
                        elif pos.market == MarketType.POLYMARKET and self._polymarket is not None:
                            try:
                                market_id = pos.symbol.removeprefix("PM-")
                                pm_quote = self.polymarket_quotes.get(market_id)
                                if pm_quote is not None:
                                    live_price = (
                                        pm_quote.yes_price
                                        if pos.side == TradeSide.YES
                                        else pm_quote.no_price
                                    )
                                else:
                                    yes_p, no_p = await self._polymarket.fetch_market_prices(market_id)
                                    live_price = yes_p if pos.side == TradeSide.YES else no_p
                                updated = await self._broker.mark_position_price(pos.id, live_price)
                                if updated.status.value == "closed":
                                    await self._notifier.send(
                                        f"[自動平倉] {updated.symbol} ({updated.side.value}) @ ${updated.current_price:.2f} PnL ${updated.pnl_usd:+.2f}"
                                    )
                                    exit_reason = "觸及停利目標" if updated.pnl_usd >= 0 else "觸及硬停損"
                                    asyncio.create_task(
                                        self.reflect_on_closed_position(updated, exit_reason),
                                        name=f"reflect-{updated.id}",
                                    )
                            except Exception as exc:
                                logger.warning("Polymarket price tick failed", extra={"symbol": pos.symbol, "error": str(exc)})
            except Exception as exc:
                logger.warning("Price loop error", extra={"error": str(exc)})
            await asyncio.sleep(3.0)

    async def _report_llm_error(
        self,
        node_id: PipelineNodeId,
        symbol: str,
        exc: Exception,
        market: MarketType = MarketType.CEX,
    ) -> None:
        logger.warning("LLM call failed", extra={"node": node_id, "symbol": symbol, "error": str(exc)})
        msg = f"LLM 呼叫失敗（{self._llm.model}）：{str(exc)[:180]}"
        await self._set_node(node_id, NodeStatus.BLOCKED, msg, "AI 呼叫異常", None, 0.0, market=market)
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="STEP_BLOCKED",
                market=market,
                tag="AI 呼叫異常",
                message=msg,
                node_id=node_id,
                status=NodeStatus.BLOCKED,
                token_cost=0.0,
                data={},
            ),
            persist=True,
        )

    _format_snapshot_prompt = staticmethod(format_snapshot_prompt)
    _format_polymarket_prompt = staticmethod(format_polymarket_prompt)
