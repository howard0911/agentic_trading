"""Real-market CEX multi-agent orchestrator powered by Binance.US + Gemini 2.5 Flash."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Literal

from pydantic import BaseModel, Field

from adapters.alpaca_stock_plugin import AlpacaStockPlugin, is_us_stock_symbol
from adapters.cex_plugin import CexMarketSnapshot, CexPlugin
from adapters.models import (
    ExecutionMode,
    ExecutionTicket,
    FeedEvent,
    MarketQuote,
    MarketType,
    NodeStatus,
    OrderRequest,
    PipelineNodeId,
    PipelineNodeState,
    PolymarketQuote,
    Position,
    TicketStatus,
    TradeSide,
    new_id,
    utc_now_iso,
)
from adapters.polymarket_plugin import PolymarketMarketSnapshot, PolymarketPlugin
from agents.binary_pricer import (
    compute_annualized_vol_from_closes,
    parse_crypto_price_question,
    price_binary_option,
)
from agents.llm_client import TieredLlmClient
from agents.trigger import evaluate_cex_trigger, evaluate_polymarket_trigger
from core.database import Database
from core.event_bus import EventBus
from core.notifier import TelegramNotifier
from core.paper_broker import PaperBroker
from core.risk_manager import RiskConfig, evaluate_trade_risk
from mock_runner import make_idle_pipeline

logger = logging.getLogger(__name__)


class AnalystReport(BaseModel):
    bias: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    summary_zh: str = Field(description="Plain Traditional Chinese summary in 1-2 sentences.")


class DebateArgument(BaseModel):
    argument_zh: str = Field(description="Plain Traditional Chinese argument in 1-2 sentences.")


class ChiefDecision(BaseModel):
    action: Literal["BUY", "SELL", "HOLD"]
    confidence: float = Field(ge=0.0, le=1.0)
    size_usd: float = Field(ge=0.0)
    stop_loss_pct: float = Field(ge=0.5, le=8.0)
    take_profit_pct: float = Field(ge=0.8, le=15.0)
    reason_zh: str = Field(description="Plain Traditional Chinese explanation in 1-2 sentences.")


class PmAnalystReport(BaseModel):
    estimated_yes_prob: float = Field(ge=0.01, le=0.99)
    recommended_side: Literal["YES", "NO", "HOLD"]
    edge_pct: float
    summary_zh: str = Field(description="Plain Traditional Chinese Superforecasting summary in 1-2 sentences.")


class PmChiefDecision(BaseModel):
    action: Literal["YES", "NO", "HOLD"]
    confidence: float = Field(ge=0.0, le=1.0)
    size_usd: float = Field(ge=0.0)
    stop_loss_price: float = Field(ge=0.01, le=0.98)
    take_profit_price: float = Field(ge=0.02, le=0.99)
    reason_zh: str = Field(description="Plain Traditional Chinese explanation in 1-2 sentences.")


class TradeReflection(BaseModel):
    lesson_zh: str = Field(
        description="One concise, actionable Traditional Chinese trading lesson (<= 40 words) for future trades."
    )


class LiveCexOrchestrator:
    """Runs real Binance.US + Polymarket feeds, 3-Agent LLM pipeline, and pure-Python RiskManager."""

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
            logger.warning("Manual trigger failed", extra={"market": market.value, "symbol": symbol, "error": str(exc)})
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
        if self._run_lock.locked():
            return
        async with self._run_lock:
            is_stock = is_us_stock_symbol(symbol)
            try:
                if is_stock:
                    if self._stock_plugin is None or not self._stock_plugin.enabled:
                        raise RuntimeError("Alpaca 美股行情插件未啟用。")
                    snapshot = await self._stock_plugin.fetch_market_snapshot(symbol)
                else:
                    snapshot = await self._cex.fetch_market_snapshot(symbol)
                self._consecutive_api_errors = 0
            except Exception as exc:
                self._consecutive_api_errors += 1
                logger.warning("CEX/Stock snapshot failed", extra={"symbol": symbol, "error": str(exc)})
                await self._set_node(
                    "trigger",
                    NodeStatus.BLOCKED,
                    f"讀取 {symbol} 行情失敗（連續第 {self._consecutive_api_errors} 次）：{exc}",
                    "行情異常",
                    None,
                    0.0,
                )
                return

            if not force:
                sl_until = self._sl_cooldown_until.get(symbol, 0.0)
                if sl_until > time.monotonic():
                    remain_min = max(1, int((sl_until - time.monotonic()) // 60) + 1)
                    await self._set_node(
                        "trigger",
                        NodeStatus.IDLE,
                        f"{symbol} 剛觸發停損冷卻中（剩約 {remain_min} 分鐘），暫不進場接飛刀。",
                        "停損冷卻",
                        None,
                        0.0,
                    )
                    return

            can_short = False
            if is_stock and hasattr(self._broker, "is_shorting_enabled"):
                can_short = bool(await self._broker.is_shorting_enabled())  # type: ignore[attr-defined]

            trigger = evaluate_cex_trigger(
                snapshot,
                force=force,
                min_change_15m_pct=self._cex_trigger_change_pct,
                allow_short=can_short,
            )
            if not trigger.should_wake_llm:
                await self._set_node("trigger", NodeStatus.IDLE, trigger.reason, "免費濾網", None, 0.0)
                return

            venue_label = "ALPACA 美股" if is_stock else self._cex.exchange_id.upper()
            await self._reset_pipeline(f"{venue_label} {symbol}", MarketType.CEX)
            await self._set_node("trigger", NodeStatus.PASSED, trigger.reason, "免費濾網", None, 0.0)

            if not self._llm.enabled:
                msg = (
                    f"已取得真實 {self._cex.exchange_id.upper()} {symbol} 報價 ${snapshot.price:,.2f}，"
                    "但尚未在 backend/.env 設定 GROQ_API_KEY 或 GEMINI_API_KEY。"
                )
                await self._set_node("cex_analyst", NodeStatus.BLOCKED, msg, "缺少金鑰", None, 0.0)
                return

            _, _, daily_cost = await self._db.get_account_state()
            if daily_cost >= self._risk_config.daily_llm_budget_usd:
                msg = (
                    f"預算熔斷：今日 LLM 花費 ${daily_cost:.4f} 已達上限 "
                    f"${self._risk_config.daily_llm_budget_usd:.2f}，停止呼叫 AI。"
                )
                await self._set_node("risk", NodeStatus.BLOCKED, msg, "預算熔斷", None, 0.0)
                await self._notifier.send(f"[Agentic Trading] {msg}")
                return

            market_context = self._format_snapshot_prompt(snapshot)

            # 1. CEX Analyst Agent (isolated ccxt snapshot)
            await self._set_node(
                "cex_analyst", NodeStatus.RUNNING, f"{self._llm.model} 正在分析 {symbol} 技術結構...", "CEX 分析師", None, 0.0
            )
            try:
                analyst_res = await self._llm.generate_structured(
                    system_instruction=(
                        "You are a concise crypto technical analyst. Respond strictly in Traditional Chinese "
                        "for beginner traders. Do not exaggerate."
                    ),
                    user_prompt=f"Analyze this live spot snapshot and give bias + plain explanation:\n{market_context}",
                    response_model=AnalystReport,
                )
            except Exception as exc:
                await self._report_llm_error("cex_analyst", symbol, exc)
                return
            await self._db.save_agent_run(
                new_id("run"),
                symbol,
                "cex_analyst",
                analyst_res.model_used,
                analyst_res.parsed.summary_zh,
                analyst_res.input_tokens,
                analyst_res.output_tokens,
                analyst_res.cost_usd,
            )
            await self._set_node(
                "cex_analyst",
                NodeStatus.PASSED,
                f"[{analyst_res.parsed.bias} · {analyst_res.model_used}] {analyst_res.parsed.summary_zh}",
                "CEX 分析師",
                None,
                analyst_res.cost_usd,
            )

            # 2. Bull vs Bear 1-round parallel debate
            await self._set_node("bull", NodeStatus.RUNNING, "多方辯手正在整理看多證據...", "多方辯手", None, 0.0)
            await self._set_node("bear", NodeStatus.RUNNING, "空方辯手正在尋找風險反證...", "空方辯手", None, 0.0)

            try:
                bull_res, bear_res = await asyncio.gather(
                    self._llm.generate_structured(
                        system_instruction="You are the Bull researcher. Give the strongest concise bullish case in Traditional Chinese.",
                        user_prompt=f"Market:\n{market_context}\nAnalyst: {analyst_res.parsed.summary_zh}",
                        response_model=DebateArgument,
                    ),
                    self._llm.generate_structured(
                        system_instruction="You are the Bear researcher. Give the strongest concise downside risk and counter-argument in Traditional Chinese.",
                        user_prompt=f"Market:\n{market_context}\nAnalyst: {analyst_res.parsed.summary_zh}",
                        response_model=DebateArgument,
                    ),
                )
            except Exception as exc:
                await self._report_llm_error("bull", symbol, exc)
                return
            await self._db.save_agent_run(
                new_id("run"), symbol, "bull", bull_res.model_used, bull_res.parsed.argument_zh,
                bull_res.input_tokens, bull_res.output_tokens, bull_res.cost_usd,
            )
            await self._db.save_agent_run(
                new_id("run"), symbol, "bear", bear_res.model_used, bear_res.parsed.argument_zh,
                bear_res.input_tokens, bear_res.output_tokens, bear_res.cost_usd,
            )
            await self._set_node("bull", NodeStatus.PASSED, bull_res.parsed.argument_zh, "多方辯手", None, bull_res.cost_usd)
            await self._set_node("bear", NodeStatus.PASSED, bear_res.parsed.argument_zh, "空方辯手", None, bear_res.cost_usd)

            # 3. Chief Agent with SQLite reflective memory
            await self._set_node("chief", NodeStatus.RUNNING, "決策主腦正在綜合辯論與過去復盤紀錄...", "決策主腦", None, 0.0)
            lessons = await self._db.list_recent_closed_lessons(5, market=MarketType.CEX.value)
            lessons_text = "\n".join(f"- {item}" for item in lessons) if lessons else "尚無歷史平倉教訓。"
            balance, initial_balance, daily_cost = await self._db.get_account_state()
            equity = await self._broker.compute_equity()

            try:
                chief_instruction = (
                    "You are an active, balanced intraday swing Portfolio Manager for a US stock & crypto-proxy desk (long AND short enabled) "
                    "protected by strict deterministic stop-losses and risk caps. "
                    "Decide BUY (go long), SELL (short sell on bearish trend/breakdown), or HOLD. "
                    "Note: BITI (short BTC), SH (short S&P500), and SQQQ (3x short Nasdaq) are inverse ETFs where BUY profits when the market drops. "
                    "Prefer BUY on bullish setups or SELL on bearish breakdowns with >= 1.5x reward/risk using 4%-7% equity size_usd (strictly <= 8% and >= min_notional) "
                    "and clean stop_loss_pct (2%-4%) & take_profit_pct (3.5%-7%). Explain clearly in Traditional Chinese."
                    if can_short
                    else (
                        "You are an active, balanced intraday swing Portfolio Manager for a spot crypto & US stock/inverse-ETF desk (long-only account) "
                        "protected by strict deterministic stop-losses and risk caps. "
                        "Decide BUY or HOLD ONLY (never SELL). Note: BITI (short BTC), SH (short S&P500), and SQQQ (3x short Nasdaq) are inverse ETFs where BUY profits when crypto/stocks fall! "
                        "When price shows a reasonable bounce, support hold, or momentum setup with >= 1.5x reward/risk, "
                        "prefer BUY with a measured 4%-7% equity size_usd (strictly <= 8% and >= min_notional) and a clean stop_loss_pct (2%-4%) & take_profit_pct (3.5%-7%). "
                        "Only choose HOLD when price is breaking down sharply or right below heavy resistance. "
                        "Explain clearly in Traditional Chinese."
                    )
                )
                chief_res = await self._llm.generate_structured(
                    system_instruction=chief_instruction,
                    user_prompt=(
                        f"Account equity: ${equity:.2f}, cash: ${balance:.2f}, min_notional: ${snapshot.min_notional_usd:.2f}\n"
                        f"Market:\n{market_context}\n"
                        f"Bull: {bull_res.parsed.argument_zh}\n"
                        f"Bear: {bear_res.parsed.argument_zh}\n"
                        f"Recent closed trade lessons:\n{lessons_text}"
                    ),
                    response_model=ChiefDecision,
                )
            except Exception as exc:
                await self._report_llm_error("chief", symbol, exc)
                return
            decision = chief_res.parsed
            await self._db.save_agent_run(
                new_id("run"), symbol, "chief", chief_res.model_used, decision.reason_zh,
                chief_res.input_tokens, chief_res.output_tokens, chief_res.cost_usd,
            )
            await self._set_node(
                "chief",
                NodeStatus.PASSED,
                f"[{decision.action} · {chief_res.model_used}] {decision.reason_zh}（信心 {int(decision.confidence * 100)}%）",
                "決策主腦",
                decision.confidence,
                chief_res.cost_usd,
            )

            if decision.action == "HOLD" or (decision.action == "SELL" and not can_short):
                await self._set_node(
                    "risk",
                    NodeStatus.PASSED,
                    "主腦決定觀望（HOLD），本次不建立新倉位。",
                    "觀望",
                    decision.confidence,
                    0.0,
                )
                return

            # 4. Pure-Python Deterministic RiskManager + ATR Anti-Wick SL & Realistic TP
            trade_side = TradeSide.SELL if decision.action == "SELL" else TradeSide.BUY
            atr_floor_sl_pct = min(6.0, max(2.2, round(snapshot.atr_14_pct * 1.2, 2)))
            effective_sl_pct = min(6.0, max(decision.stop_loss_pct, atr_floor_sl_pct))
            min_tp_pct = round(effective_sl_pct * 1.6, 2)
            max_tp_pct = round(effective_sl_pct * 2.2, 2)
            effective_tp_pct = min(max_tp_pct, max(decision.take_profit_pct, min_tp_pct))

            if trade_side == TradeSide.SELL:
                stop_loss = round(snapshot.price * (1.0 + effective_sl_pct / 100.0), 4)
                take_profit = round(snapshot.price * (1.0 - effective_tp_pct / 100.0), 4)
            else:
                stop_loss = round(snapshot.price * (1.0 - effective_sl_pct / 100.0), 4)
                take_profit = round(snapshot.price * (1.0 + effective_tp_pct / 100.0), 4)
            size_usd = round(decision.size_usd, 2)
            open_positions = await self._broker.list_open_positions()
            balance, initial_balance, daily_cost = await self._db.get_account_state()
            equity = await self._broker.compute_equity()

            risk = evaluate_trade_risk(
                market=MarketType.CEX,
                symbol=symbol,
                size_usd=size_usd,
                entry_price=snapshot.price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                min_notional_usd=snapshot.min_notional_usd,
                balance_usd=balance,
                equity_usd=equity,
                initial_balance_usd=initial_balance,
                daily_llm_cost_usd=daily_cost,
                consecutive_api_errors=self._consecutive_api_errors,
                open_positions=open_positions,
                config=self._risk_config,
                side=trade_side,
            )
            if not risk.approved:
                await self._set_node("risk", NodeStatus.BLOCKED, risk.reason, "風控攔截", None, 0.0)
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="STEP_BLOCKED",
                        market=MarketType.CEX,
                        tag="風控攔截",
                        message=risk.reason,
                        node_id="risk",
                        status=NodeStatus.BLOCKED,
                        token_cost=0.0,
                        data={},
                    ),
                    persist=True,
                )
                if risk.circuit_breaker_tripped:
                    await self._notifier.send(f"[Agentic Trading 熔斷] {risk.reason}")
                return

            await self._set_node("risk", NodeStatus.PASSED, risk.reason, "風控通過", None, 0.0)

            # 5. Execution Gate (Ticket Mode vs Auto Paper Mode)
            client_order_id = new_id("ord")
            title = f"{venue_label} {symbol} ({decision.action})"
            if self.execution_mode == ExecutionMode.TICKET:
                ticket = ExecutionTicket(
                    id=new_id("tkt"),
                    client_order_id=client_order_id,
                    market=MarketType.CEX,
                    symbol=symbol,
                    title=title,
                    side=trade_side,
                    entry_price=snapshot.price,
                    size_usd=size_usd,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    confidence=decision.confidence,
                    bull_summary=bull_res.parsed.argument_zh,
                    bear_summary=bear_res.parsed.argument_zh,
                    chief_reason=decision.reason_zh,
                    status=TicketStatus.PENDING,
                    created_at=utc_now_iso(),
                )
                await self._set_node(
                    "gate", NodeStatus.RUNNING, f"已產生工單 {ticket.id}，等待人工核准...", "待審工單", decision.confidence, 0.0
                )
                await self._broker.create_ticket(ticket)
                await self._notifier.send(
                    f"[待審工單] {title} ${size_usd:.0f} @ ${snapshot.price:,.2f} (SL {stop_loss} / TP {take_profit})"
                )
            else:
                order = OrderRequest(
                    client_order_id=client_order_id,
                    market=MarketType.CEX,
                    symbol=symbol,
                    title=title,
                    side=trade_side,
                    entry_price=snapshot.price,
                    size_usd=size_usd,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    reason=decision.reason_zh,
                )
                await self._broker.place_order(order)
                await self._set_node(
                    "gate", NodeStatus.PASSED, f"自動模擬成交：{symbol} ${size_usd:.0f} @ ${snapshot.price:,.2f}", "自動成交", decision.confidence, 0.0
                )
                await self._notifier.send(
                    f"[自動模擬成交] {title} ${size_usd:.0f} @ ${snapshot.price:,.2f}"
                )

    async def _run_polymarket_cycle(self, market_id: str, force: bool) -> None:
        if self._polymarket is None or self._run_lock.locked():
            return
        async with self._run_lock:
            try:
                snapshot = await self._polymarket.fetch_market_snapshot(market_id)
                self._consecutive_api_errors = 0
            except Exception as exc:
                self._consecutive_api_errors += 1
                logger.warning("Polymarket snapshot failed", extra={"market_id": market_id, "error": str(exc)})
                await self._set_node(
                    "trigger",
                    NodeStatus.BLOCKED,
                    f"讀取 Polymarket 市場 {market_id} 失敗：{exc}",
                    "行情異常",
                    None,
                    0.0,
                    market=MarketType.POLYMARKET,
                )
                return

            now_mono = time.monotonic()
            last_entry = self._pm_last_run.get(market_id)
            last_at = last_entry[0] if last_entry is not None else None
            last_yes = last_entry[1] if last_entry is not None else None
            is_kalshi_demo = getattr(self._polymarket, "env", None) == "demo"
            trigger = evaluate_polymarket_trigger(
                snapshot=snapshot,
                min_liquidity_usd=self._pm_min_liquidity_usd,
                force=force,
                now_monotonic=now_mono,
                last_analyzed_at=last_at,
                last_yes_price=last_yes,
                cooldown_sec=self._pm_cooldown_sec,
                min_price_move=self._pm_min_price_move,
                max_spread=0.95 if is_kalshi_demo else 0.08,
            )
            if not trigger.should_wake_llm:
                await self._set_node(
                    "trigger", NodeStatus.IDLE, trigger.reason, "免費濾網", None, 0.0, market=MarketType.POLYMARKET
                )
                return

            self._pm_last_run[market_id] = (now_mono, snapshot.yes_price)

            pm_symbol = f"PM-{snapshot.market_id}"
            is_kalshi = snapshot.question.startswith("[Kalshi]")
            pm_vendor = "Kalshi" if is_kalshi else "Polymarket"
            clean_q = snapshot.question.removeprefix("[Kalshi]").strip()
            await self._reset_pipeline(f"{pm_vendor}: {clean_q[:40]}", MarketType.POLYMARKET)
            await self._set_node(
                "trigger", NodeStatus.PASSED, trigger.reason, "免費濾網", None, 0.0, market=MarketType.POLYMARKET
            )

            # Fast-path ($0 LLM): Pure-Python Binomial Tree + Black-Scholes for crypto price threshold markets
            parsed_crypto = parse_crypto_price_question(clean_q)
            if (
                parsed_crypto is not None
                and snapshot.hours_to_expiry is not None
                and snapshot.hours_to_expiry > 0
            ):
                handled = await self._run_quant_binary_path(
                    snapshot=snapshot,
                    pm_symbol=pm_symbol,
                    pm_vendor=pm_vendor,
                    clean_q=clean_q,
                    is_kalshi=is_kalshi,
                    crypto_symbol=parsed_crypto.symbol,
                    direction=parsed_crypto.direction,
                    strike_price=parsed_crypto.strike_price,
                )
                if handled:
                    return

            if not self._llm.enabled:
                msg = (
                    f"已取得真實 Polymarket 盤口（YES ${snapshot.yes_price:.2f} / NO ${snapshot.no_price:.2f}），"
                    "但尚未設定 GROQ_API_KEY 或 GEMINI_API_KEY。"
                )
                await self._set_node(
                    "pm_analyst", NodeStatus.BLOCKED, msg, "缺少金鑰", None, 0.0, market=MarketType.POLYMARKET
                )
                return

            _, _, daily_cost = await self._db.get_account_state()
            if daily_cost >= self._risk_config.daily_llm_budget_usd:
                msg = (
                    f"預算熔斷：今日 LLM 花費 ${daily_cost:.4f} 已達上限 "
                    f"${self._risk_config.daily_llm_budget_usd:.2f}，停止呼叫 AI。"
                )
                await self._set_node(
                    "risk", NodeStatus.BLOCKED, msg, "預算熔斷", None, 0.0, market=MarketType.POLYMARKET
                )
                await self._notifier.send(f"[Agentic Trading] {msg}")
                return

            pm_context = self._format_polymarket_prompt(snapshot)

            # 1. Isolated Prediction Market Superforecasting Analyst Agent
            analyst_tag = f"{pm_vendor} 情報員"
            await self._set_node(
                "pm_analyst",
                NodeStatus.RUNNING,
                f"{self._llm.model} 正在結合新聞與盤口賠率估算真實勝率...",
                analyst_tag,
                None,
                0.0,
                market=MarketType.POLYMARKET,
            )
            try:
                pm_res = await self._llm.generate_structured(
                    system_instruction=(
                        "You are a calibrated Superforecaster for binary prediction markets (Polymarket). "
                        "Estimate the true probability of YES (0.01-0.99), compare against market YES price to compute "
                        "edge_pct = (estimated_yes_prob - yes_price) * 100, and recommend YES, NO, or HOLD. "
                        "Respond concisely in Traditional Chinese."
                    ),
                    user_prompt=f"Analyze this live Polymarket event and recent news:\n{pm_context}",
                    response_model=PmAnalystReport,
                )
            except Exception as exc:
                await self._report_llm_error("pm_analyst", pm_symbol, exc, MarketType.POLYMARKET)
                return

            await self._db.save_agent_run(
                new_id("run"),
                pm_symbol,
                "pm_analyst",
                pm_res.model_used,
                pm_res.parsed.summary_zh,
                pm_res.input_tokens,
                pm_res.output_tokens,
                pm_res.cost_usd,
            )
            await self._set_node(
                "pm_analyst",
                NodeStatus.PASSED,
                (
                    f"[{pm_res.parsed.recommended_side} · 估計勝率 {int(pm_res.parsed.estimated_yes_prob * 100)}% · "
                    f"Edge {pm_res.parsed.edge_pct:+.1f}% · {pm_res.model_used}] {pm_res.parsed.summary_zh}"
                ),
                analyst_tag,
                None,
                pm_res.cost_usd,
                market=MarketType.POLYMARKET,
            )

            # 2. Bull (YES) vs Bear (NO) 1-round parallel debate
            await self._set_node(
                "bull", NodeStatus.RUNNING, "多方辯手正在整理支持 YES 的證據...", "多方辯手", None, 0.0, market=MarketType.POLYMARKET
            )
            await self._set_node(
                "bear", NodeStatus.RUNNING, "空方辯手正在尋找反駁與流動性風險...", "空方辯手", None, 0.0, market=MarketType.POLYMARKET
            )
            try:
                bull_res, bear_res = await asyncio.gather(
                    self._llm.generate_structured(
                        system_instruction="You argue the strongest concise case for YES on this prediction market in Traditional Chinese.",
                        user_prompt=f"Event:\n{pm_context}\nAnalyst: {pm_res.parsed.summary_zh}",
                        response_model=DebateArgument,
                    ),
                    self._llm.generate_structured(
                        system_instruction="You argue the strongest concise case for NO and highlight binary/liquidity risks in Traditional Chinese.",
                        user_prompt=f"Event:\n{pm_context}\nAnalyst: {pm_res.parsed.summary_zh}",
                        response_model=DebateArgument,
                    ),
                )
            except Exception as exc:
                await self._report_llm_error("bull", pm_symbol, exc, MarketType.POLYMARKET)
                return

            await self._db.save_agent_run(
                new_id("run"), pm_symbol, "bull", bull_res.model_used, bull_res.parsed.argument_zh,
                bull_res.input_tokens, bull_res.output_tokens, bull_res.cost_usd,
            )
            await self._db.save_agent_run(
                new_id("run"), pm_symbol, "bear", bear_res.model_used, bear_res.parsed.argument_zh,
                bear_res.input_tokens, bear_res.output_tokens, bear_res.cost_usd,
            )
            await self._set_node(
                "bull", NodeStatus.PASSED, bull_res.parsed.argument_zh, "多方辯手", None, bull_res.cost_usd, market=MarketType.POLYMARKET
            )
            await self._set_node(
                "bear", NodeStatus.PASSED, bear_res.parsed.argument_zh, "空方辯手", None, bear_res.cost_usd, market=MarketType.POLYMARKET
            )

            # 3. Chief Agent Decision with SQLite reflective memory
            await self._set_node(
                "chief", NodeStatus.RUNNING, "決策主腦正在評估期望值差與倉位風險...", "決策主腦", None, 0.0, market=MarketType.POLYMARKET
            )
            lessons = await self._db.list_recent_closed_lessons(5, market=MarketType.POLYMARKET.value)
            lessons_text = "\n".join(f"- {item}" for item in lessons) if lessons else "尚無歷史平倉教訓。"
            balance, initial_balance, daily_cost = await self._db.get_account_state()
            equity = await self._broker.compute_equity()
            pm_available_cash = balance
            if is_kalshi and getattr(self._polymarket, "can_trade", False):
                try:
                    pm_available_cash = await self._polymarket.fetch_balance_usd()  # type: ignore[attr-defined]
                except Exception:
                    pm_available_cash = min(balance, 100.0)
            pm_max_size = round(max(5.0, min(equity * 0.06, pm_available_cash * 0.25)), 2)

            try:
                chief_res = await self._llm.generate_structured(
                    system_instruction=(
                        "You are the Chief Portfolio Manager for a cautious small-account prediction market desk. "
                        "Decide YES, NO, or HOLD. If buying YES, entry is yes_price; if buying NO, entry is no_price. "
                        "Set stop_loss_price strictly below entry (>=0.01) and take_profit_price strictly above entry (<=0.99). "
                        f"Keep size_usd strictly <= ${pm_max_size:.2f} and >= $5 when trading. Explain clearly in Traditional Chinese."
                    ),
                    user_prompt=(
                        f"Prediction market cash: ${pm_available_cash:.2f} (max single order: ${pm_max_size:.2f}), min_notional: $5.00\n"
                        f"Event:\n{pm_context}\n"
                        f"Superforecaster: {pm_res.parsed.summary_zh} (est YES={pm_res.parsed.estimated_yes_prob:.2f}, edge={pm_res.parsed.edge_pct:+.1f}%)\n"
                        f"YES case: {bull_res.parsed.argument_zh}\n"
                        f"NO/Risk case: {bear_res.parsed.argument_zh}\n"
                        f"Recent closed trade lessons:\n{lessons_text}"
                    ),
                    response_model=PmChiefDecision,
                )
            except Exception as exc:
                await self._report_llm_error("chief", pm_symbol, exc, MarketType.POLYMARKET)
                return

            decision = chief_res.parsed
            await self._db.save_agent_run(
                new_id("run"), pm_symbol, "chief", chief_res.model_used, decision.reason_zh,
                chief_res.input_tokens, chief_res.output_tokens, chief_res.cost_usd,
            )
            await self._set_node(
                "chief",
                NodeStatus.PASSED,
                f"[{decision.action} · {chief_res.model_used}] {decision.reason_zh}（信心 {int(decision.confidence * 100)}%）",
                "決策主腦",
                decision.confidence,
                chief_res.cost_usd,
                market=MarketType.POLYMARKET,
            )

            if decision.action == "HOLD":
                await self._set_node(
                    "risk",
                    NodeStatus.PASSED,
                    "主腦評估期望值不足，決定觀望（HOLD）。",
                    "觀望",
                    decision.confidence,
                    0.0,
                    market=MarketType.POLYMARKET,
                )
                return

            # 4. Unified Pure-Python RiskManager (CEX + Polymarket combined exposure)
            side = TradeSide.YES if decision.action == "YES" else TradeSide.NO
            entry_price = snapshot.yes_price if side == TradeSide.YES else snapshot.no_price
            stop_loss = round(decision.stop_loss_price, 3)
            take_profit = round(decision.take_profit_price, 3)
            size_usd = round(decision.size_usd, 2)
            open_positions = await self._broker.list_open_positions()
            balance, initial_balance, daily_cost = await self._db.get_account_state()
            equity = await self._broker.compute_equity()

            risk = evaluate_trade_risk(
                market=MarketType.POLYMARKET,
                symbol=pm_symbol,
                size_usd=size_usd,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                min_notional_usd=5.0,
                balance_usd=balance,
                equity_usd=equity,
                initial_balance_usd=initial_balance,
                daily_llm_cost_usd=daily_cost,
                consecutive_api_errors=self._consecutive_api_errors,
                open_positions=open_positions,
                config=self._risk_config,
            )
            if not risk.approved:
                await self._set_node(
                    "risk", NodeStatus.BLOCKED, risk.reason, "風控攔截", None, 0.0, market=MarketType.POLYMARKET
                )
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="STEP_BLOCKED",
                        market=MarketType.POLYMARKET,
                        tag="風控攔截",
                        message=risk.reason,
                        node_id="risk",
                        status=NodeStatus.BLOCKED,
                        token_cost=0.0,
                        data={},
                    ),
                    persist=True,
                )
                if risk.circuit_breaker_tripped:
                    await self._notifier.send(f"[Agentic Trading 熔斷] {risk.reason}")
                return

            await self._set_node(
                "risk", NodeStatus.PASSED, risk.reason, "風控通過", None, 0.0, market=MarketType.POLYMARKET
            )

            # 5. Execution Gate (Ticket Mode vs Auto Paper Mode)
            client_order_id = new_id("ord")
            title = f"{pm_vendor}: {clean_q[:72]} ({side.value})"
            if self.execution_mode == ExecutionMode.TICKET:
                ticket = ExecutionTicket(
                    id=new_id("tkt"),
                    client_order_id=client_order_id,
                    market=MarketType.POLYMARKET,
                    symbol=pm_symbol,
                    title=title,
                    side=side,
                    entry_price=entry_price,
                    size_usd=size_usd,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    confidence=decision.confidence,
                    bull_summary=bull_res.parsed.argument_zh,
                    bear_summary=bear_res.parsed.argument_zh,
                    chief_reason=decision.reason_zh,
                    status=TicketStatus.PENDING,
                    created_at=utc_now_iso(),
                    expires_at=snapshot.end_date,
                )
                await self._set_node(
                    "gate",
                    NodeStatus.RUNNING,
                    f"已產生工單 {ticket.id}，等待人工核准...",
                    "待審工單",
                    decision.confidence,
                    0.0,
                    market=MarketType.POLYMARKET,
                )
                await self._broker.create_ticket(ticket)
                await self._notifier.send(
                    f"[待審工單] {title} ${size_usd:.0f} @ ${entry_price:.2f} (SL ${stop_loss:.2f} / TP ${take_profit:.2f})"
                )
            else:
                order = OrderRequest(
                    client_order_id=client_order_id,
                    market=MarketType.POLYMARKET,
                    symbol=pm_symbol,
                    title=title,
                    side=side,
                    entry_price=entry_price,
                    size_usd=size_usd,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    reason=decision.reason_zh,
                    expires_at=snapshot.end_date,
                )
                await self._broker.place_order(order)
                await self._set_node(
                    "gate",
                    NodeStatus.PASSED,
                    f"自動模擬成交：{pm_symbol} ({side.value}) ${size_usd:.0f} @ ${entry_price:.2f}",
                    "自動成交",
                    decision.confidence,
                    0.0,
                    market=MarketType.POLYMARKET,
                )
                await self._notifier.send(
                    f"[自動模擬成交] {title} ${size_usd:.0f} @ ${entry_price:.2f}"
                )

    async def _run_quant_binary_path(
        self,
        snapshot: PolymarketMarketSnapshot,
        pm_symbol: str,
        pm_vendor: str,
        clean_q: str,
        is_kalshi: bool,
        crypto_symbol: str,
        direction: Literal["above", "below"],
        strike_price: float,
    ) -> bool:
        """Pure-Python ($0 LLM) Binomial Tree + Black-Scholes pricing path for crypto binary markets."""
        try:
            closes_1h = await self._cex.fetch_1h_closes(crypto_symbol, limit=48)
            spot_price = closes_1h[-1] if closes_1h else await self._cex.fetch_last_price(crypto_symbol)
            annual_vol = compute_annualized_vol_from_closes(closes_1h)
        except Exception as exc:
            logger.debug("Quant binary pricer fallback to LLM", extra={"symbol": crypto_symbol, "error": str(exc)})
            return False

        pricing = price_binary_option(
            spot_price=spot_price,
            strike_price=strike_price,
            hours_to_expiry=float(snapshot.hours_to_expiry or 1.0),
            annual_vol=annual_vol,
            direction=direction,
            market_yes_price=snapshot.yes_price,
            min_edge_pct=4.0,
            steps=100,
        )
        dir_zh = "高於" if direction == "above" else "低於"
        quant_summary = (
            f"[數學定價 · $0 LLM] {crypto_symbol} 現價 ${spot_price:,.2f} vs 目標 {dir_zh} ${strike_price:,.2f}"
            f"（年化波動 {annual_vol * 100:.0f}%、剩 {pricing.hours_to_expiry:.1f}h）｜"
            f"二項樹 {pricing.binomial_yes_prob * 100:.1f}% / BS {pricing.bs_yes_prob * 100:.1f}% "
            f"vs 盤口 {pricing.market_yes_price * 100:.1f}% → Edge {pricing.edge_pct:+.1f}%"
        )
        await self._set_node(
            "pm_analyst",
            NodeStatus.PASSED,
            quant_summary,
            "數學定價",
            min(0.95, max(0.5, 0.5 + abs(pricing.edge_pct) / 40.0)),
            0.0,
            market=MarketType.POLYMARKET,
        )
        bull_note = f"模型公允 YES 勝率 {pricing.fair_yes_prob * 100:.1f}%（盤口 {pricing.market_yes_price * 100:.1f}%）。"
        bear_note = f"短期加密波動率 {annual_vol * 100:.0f}%，需防突發消息肥尾跳空，採小倉位控管。"
        await self._set_node("bull", NodeStatus.PASSED, bull_note, "量化看多", None, 0.0, market=MarketType.POLYMARKET)
        await self._set_node("bear", NodeStatus.PASSED, bear_note, "量化風險", None, 0.0, market=MarketType.POLYMARKET)

        if pricing.recommended_side == "HOLD":
            hold_msg = f"[HOLD · $0 LLM] 數學期望值差僅 {pricing.edge_pct:+.1f}%（未達 ±4.0% 門檻），不追單。"
            await self._set_node("chief", NodeStatus.PASSED, hold_msg, "量化決策", 0.5, 0.0, market=MarketType.POLYMARKET)
            await self._set_node("risk", NodeStatus.PASSED, "期望值不足，觀望不開倉。", "觀望", 0.5, 0.0, market=MarketType.POLYMARKET)
            return True

        side = TradeSide.YES if pricing.recommended_side == "YES" else TradeSide.NO
        entry_price = snapshot.yes_price if side == TradeSide.YES else snapshot.no_price
        balance, initial_balance, daily_cost = await self._db.get_account_state()
        equity = await self._broker.compute_equity()
        pm_available_cash = balance
        if is_kalshi and getattr(self._polymarket, "can_trade", False):
            try:
                pm_available_cash = await self._polymarket.fetch_balance_usd()  # type: ignore[attr-defined]
            except Exception:
                pm_available_cash = min(balance, 100.0)
        pm_max_size = round(max(5.0, min(equity * 0.06, pm_available_cash * 0.25)), 2)
        kelly_scale = min(1.0, max(0.35, abs(pricing.edge_pct) / 15.0))
        size_usd = round(max(5.0, min(pm_max_size, pm_max_size * kelly_scale)), 2)
        stop_loss = round(max(0.02, entry_price - 0.14), 3)
        take_profit = round(min(0.98, entry_price + 0.18), 3)
        confidence = round(min(0.92, 0.55 + abs(pricing.edge_pct) / 35.0), 2)
        reason_zh = (
            f"二項樹/BS 定價 Edge {pricing.edge_pct:+.1f}%，以 ${entry_price:.2f} 買入 {side.value}（$0 LLM）。"
        )
        await self._set_node(
            "chief",
            NodeStatus.PASSED,
            f"[{side.value} · $0 數學定價] {reason_zh}（信心 {int(confidence * 100)}%）",
            "量化決策",
            confidence,
            0.0,
            market=MarketType.POLYMARKET,
        )

        open_positions = await self._broker.list_open_positions()
        risk = evaluate_trade_risk(
            market=MarketType.POLYMARKET,
            symbol=pm_symbol,
            size_usd=size_usd,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            min_notional_usd=5.0,
            balance_usd=balance,
            equity_usd=equity,
            initial_balance_usd=initial_balance,
            daily_llm_cost_usd=daily_cost,
            consecutive_api_errors=self._consecutive_api_errors,
            open_positions=open_positions,
            config=self._risk_config,
            side=side,
        )
        if not risk.approved:
            await self._set_node("risk", NodeStatus.BLOCKED, risk.reason, "風控攔截", None, 0.0, market=MarketType.POLYMARKET)
            return True

        await self._set_node("risk", NodeStatus.PASSED, risk.reason, "風控通過", None, 0.0, market=MarketType.POLYMARKET)
        client_order_id = new_id("ord")
        title = f"{pm_vendor}: {clean_q[:72]} ({side.value})"
        if self.execution_mode == ExecutionMode.TICKET:
            ticket = ExecutionTicket(
                id=new_id("tkt"),
                client_order_id=client_order_id,
                market=MarketType.POLYMARKET,
                symbol=pm_symbol,
                title=title,
                side=side,
                entry_price=entry_price,
                size_usd=size_usd,
                stop_loss=stop_loss,
                take_profit=take_profit,
                confidence=confidence,
                bull_summary=bull_note,
                bear_summary=bear_note,
                chief_reason=reason_zh,
                status=TicketStatus.PENDING,
                created_at=utc_now_iso(),
                expires_at=snapshot.end_date,
            )
            await self._set_node("gate", NodeStatus.RUNNING, f"已產生量化工單 {ticket.id}，等待核准...", "待審工單", confidence, 0.0, market=MarketType.POLYMARKET)
            await self._broker.create_ticket(ticket)
        else:
            order = OrderRequest(
                client_order_id=client_order_id,
                market=MarketType.POLYMARKET,
                symbol=pm_symbol,
                title=title,
                side=side,
                entry_price=entry_price,
                size_usd=size_usd,
                stop_loss=stop_loss,
                take_profit=take_profit,
                reason=reason_zh,
                expires_at=snapshot.end_date,
            )
            await self._broker.place_order(order)
            await self._set_node("gate", NodeStatus.PASSED, f"量化自動成交：{pm_symbol} ({side.value}) ${size_usd:.0f} @ ${entry_price:.2f}", "自動成交", confidence, 0.0, market=MarketType.POLYMARKET)
        return True

    async def reflect_on_closed_position(self, pos: Position, exit_reason: str) -> str | None:
        """Low-frequency post-trade Reflector Agent that distills one reusable lesson into SQLite."""
        if not self._llm.enabled:
            return None
        _, _, daily_cost = await self._db.get_account_state()
        if daily_cost >= self._risk_config.daily_llm_budget_usd:
            return None
        try:
            outcome = "PROFIT" if pos.pnl_usd >= 0 else "LOSS"
            res = await self._llm.generate_structured(
                system_instruction=(
                    "You are a concise post-trade Reflector for a cautious small-account trading desk. "
                    "Distill ONE concrete, reusable trading rule in Traditional Chinese (<= 40 words) "
                    "to improve future entry, sizing, or stop-loss decisions."
                ),
                user_prompt=(
                    f"Market: {pos.market.value}\n"
                    f"Symbol: {pos.symbol} ({pos.side.value})\n"
                    f"Title: {pos.title}\n"
                    f"Entry: {pos.entry_price} -> Exit: {pos.current_price}\n"
                    f"SL: {pos.stop_loss} | TP: {pos.take_profit}\n"
                    f"Result: {outcome} ${pos.pnl_usd:+.2f} ({pos.pnl_pct:+.2f}%)\n"
                    f"Exit Reason: {exit_reason}"
                ),
                response_model=TradeReflection,
            )
            lesson = res.parsed.lesson_zh.strip()
            if res.cost_usd > 0:
                await self._db.add_llm_cost(res.cost_usd)
            await self._db.save_agent_run(
                new_id("run"),
                pos.symbol,
                "reflector",
                res.model_used,
                lesson,
                res.input_tokens,
                res.output_tokens,
                res.cost_usd,
            )
            await self._db.save_trade_lesson(
                lesson_id=new_id("lsn"),
                position_id=pos.id,
                market=pos.market.value,
                symbol=pos.symbol,
                pnl_usd=pos.pnl_usd,
                pnl_pct=pos.pnl_pct,
                lesson_zh=lesson,
            )
            await self._bus.emit(
                FeedEvent(
                    id=new_id("evt"),
                    timestamp=utc_now_iso(),
                    type="AGENT_STEP",
                    market=pos.market,
                    tag="盤後覆盤",
                    message=f"{pos.symbol} 覆盤教訓：{lesson}",
                    node_id=None,
                    status=NodeStatus.PASSED,
                    token_cost=res.cost_usd,
                    data={"position_id": pos.id, "lesson": lesson},
                ),
                persist=True,
            )
            return lesson
        except Exception as exc:
            logger.warning("Post-trade reflection failed", extra={"symbol": pos.symbol, "error": str(exc)})
            return None

    async def _pick_best_cex_symbol(self) -> str:
        """Pick the most active non-held Crypto or open-hours US Stock symbol."""
        open_positions = await self._broker.list_open_positions()
        held_symbols = {p.symbol for p in open_positions if p.market == MarketType.CEX}
        now_mono = time.monotonic()

        active_universe = list(self._symbols)
        if self._stock_plugin is not None and self._stock_symbols:
            if await self._stock_plugin.is_market_open():
                active_universe.extend(self._stock_symbols)

        candidates = [
            sym
            for sym in active_universe
            if sym not in held_symbols
            and (now_mono - self._cex_last_run.get(sym, 0.0)) >= self._cex_cooldown_sec
            and self._sl_cooldown_until.get(sym, 0.0) <= now_mono
        ]
        if not candidates:
            candidates = [
                sym
                for sym in active_universe
                if sym not in held_symbols and self._sl_cooldown_until.get(sym, 0.0) <= now_mono
            ]
        if not candidates:
            candidates = [sym for sym in active_universe if sym not in held_symbols] or active_universe

        if self.market_quotes:
            ranked = sorted(
                candidates,
                key=lambda s: abs(self.market_quotes[s].change_24h_pct) if s in self.market_quotes else -1.0,
                reverse=True,
            )
            chosen = ranked[0]
        else:
            chosen = candidates[self._symbol_cursor % len(candidates)]
            self._symbol_cursor += 1

        self._cex_last_run[chosen] = now_mono
        return chosen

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
                for sym in self._symbols:
                    try:
                        quote = await self._cex.fetch_ticker_quote(sym)
                        self.market_quotes[sym] = quote
                        quotes_list.append(quote)
                    except Exception as exc:
                        logger.warning("Market ticker failed", extra={"symbol": sym, "error": str(exc)})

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

    @staticmethod
    def _format_snapshot_prompt(s: CexMarketSnapshot) -> str:
        lines = [
            f"Exchange: {s.exchange}",
            f"Symbol: {s.symbol}",
            f"Last Price: ${s.price:,.4f}",
            f"Multi-Timeframe Change: 15m {s.change_15m_pct:+.3f}% | 1h {s.change_1h_pct:+.2f}% | 4h {s.change_4h_pct:+.2f}% | 24h {s.change_24h_pct:+.2f}%",
            f"4h Trend: {s.trend_4h} | 4h Support: ${s.support_4h:,.4f} | 4h Resistance: ${s.resistance_4h:,.4f}",
            f"15m EMA20: {s.ema20:,.4f} | EMA50: {s.ema50:,.4f} | RSI(14): {s.rsi14} | ATR(14): {s.atr_14_pct:.2f}%",
            f"Volume Ratio (vs 20-bar avg): {s.volume_ratio}x",
        ]
        if s.spread_pct is not None and s.orderbook_bid_ratio is not None:
            lines.append(
                f"Orderbook (Top-10): Spread {s.spread_pct:.4f}% | Bid/Total Volume Imbalance {s.orderbook_bid_ratio * 100:.1f}% bids"
            )
        if s.btc_change_1h_pct is not None and s.btc_trend_4h is not None:
            lines.append(f"BTC Macro Regime: 1h {s.btc_change_1h_pct:+.2f}% | 4h {s.btc_trend_4h}")
        if s.fear_greed_value is not None and s.fear_greed_label is not None:
            lines.append(f"Crypto Fear & Greed Index: {s.fear_greed_value}/100 ({s.fear_greed_label})")
        if s.news_headlines:
            headlines = "\n".join(f"  - {h}" for h in s.news_headlines)
            lines.append(f"Recent Coin News:\n{headlines}")
        lines.append(f"Min Notional: ${s.min_notional_usd:.2f}")
        return "\n".join(lines)

    @staticmethod
    def _format_polymarket_prompt(s: PolymarketMarketSnapshot) -> str:
        headlines_block = (
            "\n".join(f"- {h}" for h in s.news_headlines)
            if s.news_headlines
            else "- (No recent headlines returned)"
        )
        expiry_text = (
            f"{s.end_date} ({s.hours_to_expiry:.1f} hours left)"
            if s.end_date and s.hours_to_expiry is not None
            else (s.end_date or "Unknown")
        )
        return (
            f"Market ID: {s.market_id}\n"
            f"Question: {s.question}\n"
            f"YES Price: ${s.yes_price:.3f} ({s.yes_price * 100:.1f}% implied)\n"
            f"NO Price: ${s.no_price:.3f} ({s.no_price * 100:.1f}% implied)\n"
            f"Orderbook Spread: ${s.spread:.3f}\n"
            f"24h Volume: ${s.volume_24h:,.0f} | Liquidity: ${s.liquidity:,.0f}\n"
            f"Expiry: {expiry_text}\n"
            f"Recent News Headlines:\n{headlines_block}"
        )
