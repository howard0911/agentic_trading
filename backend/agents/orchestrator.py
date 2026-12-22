"""Real-market CEX multi-agent orchestrator powered by Binance.US + Gemini 2.5 Flash."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from pydantic import BaseModel, Field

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
    TicketStatus,
    TradeSide,
    new_id,
    utc_now_iso,
)
from agents.llm_client import TieredLlmClient
from agents.trigger import evaluate_cex_trigger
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
    action: Literal["BUY", "HOLD"]
    confidence: float = Field(ge=0.0, le=1.0)
    size_usd: float = Field(ge=0.0)
    stop_loss_pct: float = Field(ge=0.5, le=8.0)
    take_profit_pct: float = Field(ge=0.8, le=15.0)
    reason_zh: str = Field(description="Plain Traditional Chinese explanation in 1-2 sentences.")


class LiveCexOrchestrator:
    """Runs real Binance.US market feeds + 3-Agent Gemini pipeline + pure-Python RiskManager."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        broker: PaperBroker,
        cex: CexPlugin,
        llm: TieredLlmClient,
        notifier: TelegramNotifier,
        symbols: list[str],
        risk_config: RiskConfig,
    ) -> None:
        self._db = db
        self._bus = bus
        self._broker = broker
        self._cex = cex
        self._llm = llm
        self._notifier = notifier
        self._symbols = symbols
        self._risk_config = risk_config
        self.paused = False
        self.execution_mode = ExecutionMode.TICKET
        self.pipeline: dict[PipelineNodeId, PipelineNodeState] = make_idle_pipeline()
        self.market_quotes: dict[str, MarketQuote] = {}
        self._consecutive_api_errors = 0
        self._symbol_cursor = 0
        self._run_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._scan_loop(), name="live-cex-scan-loop"),
            asyncio.create_task(self._price_tick_loop(), name="live-cex-price-loop"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        await self._cex.close()

    async def trigger_now(self, symbol: str | None) -> str:
        """Manually run one full real-data multi-agent cycle immediately."""
        target = symbol or self._symbols[self._symbol_cursor % len(self._symbols)]
        self._symbol_cursor += 1
        await self._run_symbol_cycle(target, force=True)
        return target

    async def _set_node(
        self,
        node_id: PipelineNodeId,
        status: NodeStatus,
        summary: str,
        tag: str,
        confidence: float | None,
        token_cost: float,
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
                market=MarketType.CEX,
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

    async def _reset_pipeline(self, symbol: str) -> None:
        self.pipeline = make_idle_pipeline()
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="PIPELINE_RESET",
                market=MarketType.CEX,
                tag="即時掃描",
                message=f"開始掃描 {self._cex.exchange_id.upper()} {symbol}",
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
            try:
                snapshot = await self._cex.fetch_market_snapshot(symbol)
                self._consecutive_api_errors = 0
            except Exception as exc:
                self._consecutive_api_errors += 1
                logger.warning("CEX snapshot failed", extra={"symbol": symbol, "error": str(exc)})
                await self._set_node(
                    "trigger",
                    NodeStatus.BLOCKED,
                    f"讀取 {self._cex.exchange_id} {symbol} 行情失敗（連續第 {self._consecutive_api_errors} 次）：{exc}",
                    "行情異常",
                    None,
                    0.0,
                )
                return

            trigger = evaluate_cex_trigger(snapshot, force=force)
            if not trigger.should_wake_llm:
                await self._set_node("trigger", NodeStatus.IDLE, trigger.reason, "免費濾網", None, 0.0)
                return

            await self._reset_pipeline(symbol)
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
            lessons = await self._db.list_recent_closed_lessons(5)
            lessons_text = "\n".join(f"- {item}" for item in lessons) if lessons else "尚無歷史平倉教訓。"
            balance, initial_balance, daily_cost = await self._db.get_account_state()
            equity = await self._broker.compute_equity()

            try:
                chief_res = await self._llm.generate_structured(
                    system_instruction=(
                        "You are the Chief Portfolio Manager for a cautious small-account crypto desk. "
                        "Decide BUY or HOLD only. Keep size_usd <= 8% of equity and >= min_notional when buying. "
                        "Explain clearly in Traditional Chinese."
                    ),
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

            if decision.action == "HOLD":
                await self._set_node(
                    "risk",
                    NodeStatus.PASSED,
                    f"主腦決定觀望（HOLD），本次不建立新倉位。",
                    "觀望",
                    decision.confidence,
                    0.0,
                )
                return

            # 4. Pure-Python Deterministic RiskManager
            stop_loss = round(snapshot.price * (1.0 - decision.stop_loss_pct / 100.0), 4)
            take_profit = round(snapshot.price * (1.0 + decision.take_profit_pct / 100.0), 4)
            size_usd = round(decision.size_usd, 2)
            open_positions = await self._broker.list_open_positions()
            balance, initial_balance, daily_cost = await self._db.get_account_state()
            equity = await self._broker.compute_equity()

            risk = evaluate_trade_risk(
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
            title = f"{self._cex.exchange_id.upper()} {symbol} ({decision.action})"
            if self.execution_mode == ExecutionMode.TICKET:
                ticket = ExecutionTicket(
                    id=new_id("tkt"),
                    client_order_id=client_order_id,
                    market=MarketType.CEX,
                    symbol=symbol,
                    title=title,
                    side=TradeSide.BUY,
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
                    side=TradeSide.BUY,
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

    async def _scan_loop(self) -> None:
        await asyncio.sleep(3.0)
        while True:
            if not self.paused and self._symbols:
                symbol = self._symbols[self._symbol_cursor % len(self._symbols)]
                self._symbol_cursor += 1
                await self._run_symbol_cycle(symbol, force=False)
            await asyncio.sleep(60.0)

    async def _price_tick_loop(self) -> None:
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

                if quotes_list:
                    await self._bus.emit(
                        FeedEvent(
                            id=new_id("mkt"),
                            timestamp=utc_now_iso(),
                            type="MARKET_TICK",
                            market=MarketType.CEX,
                            tag="即時行情",
                            message="更新市場報價",
                            node_id=None,
                            status=None,
                            token_cost=0.0,
                            data={"quotes": [q.model_dump() for q in quotes_list]},
                        ),
                        persist=False,
                    )

                if not self.paused:
                    positions = await self._broker.list_open_positions()
                    for pos in positions:
                        if pos.market != MarketType.CEX:
                            continue
                        try:
                            cached = self.market_quotes.get(pos.symbol)
                            live_price = (
                                cached.price
                                if cached is not None
                                else await self._cex.fetch_last_price(pos.symbol)
                            )
                            updated = await self._broker.mark_position_price(pos.id, live_price)
                            if updated.status.value == "closed":
                                await self._notifier.send(
                                    f"[自動平倉] {updated.symbol} @ ${updated.current_price:,.2f} PnL ${updated.pnl_usd:+.2f}"
                                )
                        except Exception as exc:
                            logger.warning("Live price tick failed", extra={"symbol": pos.symbol, "error": str(exc)})
            except Exception as exc:
                logger.warning("Price loop error", extra={"error": str(exc)})
            await asyncio.sleep(3.0)

    async def _report_llm_error(
        self,
        node_id: PipelineNodeId,
        symbol: str,
        exc: Exception,
    ) -> None:
        logger.warning("LLM call failed", extra={"node": node_id, "symbol": symbol, "error": str(exc)})
        msg = f"LLM 呼叫失敗（{self._llm.model}）：{str(exc)[:180]}"
        await self._set_node(node_id, NodeStatus.BLOCKED, msg, "AI 呼叫異常", None, 0.0)
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="STEP_BLOCKED",
                market=MarketType.CEX,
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
        return (
            f"Exchange: {s.exchange}\n"
            f"Symbol: {s.symbol}\n"
            f"Last Price: ${s.price:,.4f}\n"
            f"15m Change: {s.change_15m_pct:+.3f}%\n"
            f"24h Change: {s.change_24h_pct:+.2f}%\n"
            f"EMA20: {s.ema20:,.4f} | EMA50: {s.ema50:,.4f}\n"
            f"RSI(14): {s.rsi14}\n"
            f"Volume Ratio (vs 20-bar avg): {s.volume_ratio}x\n"
            f"Min Notional: ${s.min_notional_usd:.2f}"
        )
