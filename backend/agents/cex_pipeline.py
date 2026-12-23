"""CEX & US-Stock multi-agent analysis, debate, CIO decision, and risk execution pipeline."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from adapters.alpaca_stock_plugin import is_us_stock_symbol
from adapters.cex_plugin import CexMarketSnapshot
from adapters.models import (
    ExecutionMode,
    ExecutionTicket,
    FeedEvent,
    MarketType,
    NodeStatus,
    OrderRequest,
    TicketStatus,
    TradeSide,
    new_id,
    utc_now_iso,
)
from agents.trigger import evaluate_cex_trigger
from core.risk_manager import evaluate_trade_risk

if TYPE_CHECKING:
    from agents.orchestrator import LiveCexOrchestrator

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


def format_snapshot_prompt(s: CexMarketSnapshot) -> str:
    """Format a 5-layer CEX/Stock snapshot into structured LLM prompt context."""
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


async def pick_best_cex_symbol(orch: LiveCexOrchestrator) -> str:
    """Pick the most active non-held Crypto or open-hours US Stock symbol."""
    open_positions = await orch._broker.list_open_positions()
    held_symbols = {p.symbol for p in open_positions if p.market == MarketType.CEX}
    now_mono = time.monotonic()

    active_universe = list(orch._symbols)
    if orch._stock_plugin is not None and orch._stock_symbols:
        if await orch._stock_plugin.is_market_open():
            active_universe.extend(orch._stock_symbols)

    candidates = [
        sym
        for sym in active_universe
        if sym not in held_symbols
        and (now_mono - orch._cex_last_run.get(sym, 0.0)) >= orch._cex_cooldown_sec
        and orch._sl_cooldown_until.get(sym, 0.0) <= now_mono
    ]
    if not candidates:
        candidates = [
            sym
            for sym in active_universe
            if sym not in held_symbols and orch._sl_cooldown_until.get(sym, 0.0) <= now_mono
        ]
    if not candidates:
        candidates = [sym for sym in active_universe if sym not in held_symbols] or active_universe

    if orch.market_quotes:
        ranked = sorted(
            candidates,
            key=lambda s: abs(orch.market_quotes[s].change_24h_pct) if s in orch.market_quotes else -1.0,
            reverse=True,
        )
        chosen = ranked[0]
    else:
        chosen = candidates[orch._symbol_cursor % len(candidates)]
        orch._symbol_cursor += 1

    orch._cex_last_run[chosen] = now_mono
    return chosen


async def run_cex_symbol_cycle(orch: LiveCexOrchestrator, symbol: str, force: bool) -> None:
    """Execute one full CEX/US-Stock analysis -> debate -> CIO -> RiskManager -> Gate cycle."""
    if orch._run_lock.locked():
        return
    async with orch._run_lock:
        is_stock = is_us_stock_symbol(symbol)
        try:
            if is_stock:
                if orch._stock_plugin is None or not orch._stock_plugin.enabled:
                    raise RuntimeError("Alpaca 美股行情插件未啟用。")
                snapshot = await orch._stock_plugin.fetch_market_snapshot(symbol)
            else:
                snapshot = await orch._cex.fetch_market_snapshot(symbol)
            orch._consecutive_api_errors = 0
        except Exception as exc:
            orch._consecutive_api_errors += 1
            logger.warning("CEX/Stock snapshot failed", extra={"symbol": symbol, "error": str(exc)})
            await orch._set_node(
                "trigger",
                NodeStatus.BLOCKED,
                f"讀取 {symbol} 行情失敗（連續第 {orch._consecutive_api_errors} 次）：{exc}",
                "行情異常",
                None,
                0.0,
            )
            return

        if not force:
            sl_until = orch._sl_cooldown_until.get(symbol, 0.0)
            if sl_until > time.monotonic():
                remain_min = max(1, int((sl_until - time.monotonic()) // 60) + 1)
                await orch._set_node(
                    "trigger",
                    NodeStatus.IDLE,
                    f"{symbol} 剛觸發停損冷卻中（剩約 {remain_min} 分鐘），暫不進場接飛刀。",
                    "停損冷卻",
                    None,
                    0.0,
                )
                return

        can_short = False
        if is_stock and hasattr(orch._broker, "is_shorting_enabled"):
            can_short = bool(await orch._broker.is_shorting_enabled())  # type: ignore[attr-defined]

        trigger = evaluate_cex_trigger(
            snapshot,
            force=force,
            min_change_15m_pct=orch._cex_trigger_change_pct,
            allow_short=can_short,
        )
        if not trigger.should_wake_llm:
            await orch._set_node("trigger", NodeStatus.IDLE, trigger.reason, "免費濾網", None, 0.0)
            return

        venue_label = "ALPACA 美股" if is_stock else orch._cex.exchange_id.upper()
        await orch._reset_pipeline(f"{venue_label} {symbol}", MarketType.CEX)
        await orch._set_node("trigger", NodeStatus.PASSED, trigger.reason, "免費濾網", None, 0.0)

        if not orch._llm.enabled:
            msg = (
                f"已取得真實 {orch._cex.exchange_id.upper()} {symbol} 報價 ${snapshot.price:,.2f}，"
                "但尚未在 backend/.env 設定 GROQ_API_KEY 或 GEMINI_API_KEY。"
            )
            await orch._set_node("cex_analyst", NodeStatus.BLOCKED, msg, "缺少金鑰", None, 0.0)
            return

        _, _, daily_cost = await orch._db.get_account_state()
        if daily_cost >= orch._risk_config.daily_llm_budget_usd:
            msg = (
                f"預算熔斷：今日 LLM 花費 ${daily_cost:.4f} 已達上限 "
                f"${orch._risk_config.daily_llm_budget_usd:.2f}，停止呼叫 AI。"
            )
            await orch._set_node("risk", NodeStatus.BLOCKED, msg, "預算熔斷", None, 0.0)
            await orch._notifier.send(f"[Agentic Trading] {msg}")
            return

        market_context = format_snapshot_prompt(snapshot)

        # 1. CEX Analyst Agent (isolated ccxt snapshot)
        await orch._set_node(
            "cex_analyst", NodeStatus.RUNNING, f"{orch._llm.model} 正在分析 {symbol} 技術結構...", "CEX 分析師", None, 0.0
        )
        try:
            analyst_res = await orch._llm.generate_structured(
                system_instruction=(
                    "You are a concise crypto technical analyst. Respond strictly in Traditional Chinese "
                    "for beginner traders. Do not exaggerate."
                ),
                user_prompt=f"Analyze this live spot snapshot and give bias + plain explanation:\n{market_context}",
                response_model=AnalystReport,
            )
        except Exception as exc:
            await orch._report_llm_error("cex_analyst", symbol, exc)
            return
        await orch._db.save_agent_run(
            new_id("run"),
            symbol,
            "cex_analyst",
            analyst_res.model_used,
            analyst_res.parsed.summary_zh,
            analyst_res.input_tokens,
            analyst_res.output_tokens,
            analyst_res.cost_usd,
        )
        await orch._set_node(
            "cex_analyst",
            NodeStatus.PASSED,
            f"[{analyst_res.parsed.bias} · {analyst_res.model_used}] {analyst_res.parsed.summary_zh}",
            "CEX 分析師",
            None,
            analyst_res.cost_usd,
        )

        # 2. Bull vs Bear 1-round parallel debate
        await orch._set_node("bull", NodeStatus.RUNNING, "多方辯手正在整理看多證據...", "多方辯手", None, 0.0)
        await orch._set_node("bear", NodeStatus.RUNNING, "空方辯手正在尋找風險反證...", "空方辯手", None, 0.0)

        try:
            bull_res, bear_res = await asyncio.gather(
                orch._llm.generate_structured(
                    system_instruction="You are the Bull researcher. Give the strongest concise bullish case in Traditional Chinese.",
                    user_prompt=f"Market:\n{market_context}\nAnalyst: {analyst_res.parsed.summary_zh}",
                    response_model=DebateArgument,
                ),
                orch._llm.generate_structured(
                    system_instruction="You are the Bear researcher. Give the strongest concise downside risk and counter-argument in Traditional Chinese.",
                    user_prompt=f"Market:\n{market_context}\nAnalyst: {analyst_res.parsed.summary_zh}",
                    response_model=DebateArgument,
                ),
            )
        except Exception as exc:
            await orch._report_llm_error("bull", symbol, exc)
            return
        await orch._db.save_agent_run(
            new_id("run"), symbol, "bull", bull_res.model_used, bull_res.parsed.argument_zh,
            bull_res.input_tokens, bull_res.output_tokens, bull_res.cost_usd,
        )
        await orch._db.save_agent_run(
            new_id("run"), symbol, "bear", bear_res.model_used, bear_res.parsed.argument_zh,
            bear_res.input_tokens, bear_res.output_tokens, bear_res.cost_usd,
        )
        await orch._set_node("bull", NodeStatus.PASSED, bull_res.parsed.argument_zh, "多方辯手", None, bull_res.cost_usd)
        await orch._set_node("bear", NodeStatus.PASSED, bear_res.parsed.argument_zh, "空方辯手", None, bear_res.cost_usd)

        # 3. Chief Agent with SQLite reflective memory
        await orch._set_node("chief", NodeStatus.RUNNING, "決策主腦正在綜合辯論與過去復盤紀錄...", "決策主腦", None, 0.0)
        lessons = await orch._db.list_recent_closed_lessons(5, market=MarketType.CEX.value)
        lessons_text = "\n".join(f"- {item}" for item in lessons) if lessons else "尚無歷史平倉教訓。"
        balance, initial_balance, daily_cost = await orch._db.get_account_state()
        equity = await orch._broker.compute_equity()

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
            chief_res = await orch._llm.generate_structured(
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
            await orch._report_llm_error("chief", symbol, exc)
            return
        decision = chief_res.parsed
        await orch._db.save_agent_run(
            new_id("run"), symbol, "chief", chief_res.model_used, decision.reason_zh,
            chief_res.input_tokens, chief_res.output_tokens, chief_res.cost_usd,
        )
        await orch._set_node(
            "chief",
            NodeStatus.PASSED,
            f"[{decision.action} · {chief_res.model_used}] {decision.reason_zh}（信心 {int(decision.confidence * 100)}%）",
            "決策主腦",
            decision.confidence,
            chief_res.cost_usd,
        )

        if decision.action == "HOLD" or (decision.action == "SELL" and not can_short):
            await orch._set_node(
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
        open_positions = await orch._broker.list_open_positions()
        balance, initial_balance, daily_cost = await orch._db.get_account_state()
        equity = await orch._broker.compute_equity()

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
            consecutive_api_errors=orch._consecutive_api_errors,
            open_positions=open_positions,
            config=orch._risk_config,
            side=trade_side,
        )
        if not risk.approved:
            await orch._set_node("risk", NodeStatus.BLOCKED, risk.reason, "風控攔截", None, 0.0)
            await orch._bus.emit(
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
                await orch._notifier.send(f"[Agentic Trading 熔斷] {risk.reason}")
            return

        await orch._set_node("risk", NodeStatus.PASSED, risk.reason, "風控通過", None, 0.0)

        # 5. Execution Gate (Ticket Mode vs Auto Paper Mode)
        client_order_id = new_id("ord")
        title = f"{venue_label} {symbol} ({decision.action})"
        if orch.execution_mode == ExecutionMode.TICKET:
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
            await orch._set_node(
                "gate", NodeStatus.RUNNING, f"已產生工單 {ticket.id}，等待人工核准...", "待審工單", decision.confidence, 0.0
            )
            await orch._broker.create_ticket(ticket)
            await orch._notifier.send(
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
            await orch._broker.place_order(order)
            await orch._set_node(
                "gate", NodeStatus.PASSED, f"自動模擬成交：{symbol} ${size_usd:.0f} @ ${snapshot.price:,.2f}", "自動成交", decision.confidence, 0.0
            )
            await orch._notifier.send(
                f"[自動模擬成交] {title} ${size_usd:.0f} @ ${snapshot.price:,.2f}"
            )
