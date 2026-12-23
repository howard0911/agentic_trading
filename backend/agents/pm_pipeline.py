"""Prediction Market (Kalshi / Polymarket) quant binary pricing + LLM Superforecasting pipeline."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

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
from adapters.polymarket_plugin import PolymarketMarketSnapshot
from agents.binary_pricer import (
    compute_annualized_vol_from_closes,
    parse_crypto_price_question,
    price_binary_option,
)
from agents.cex_pipeline import DebateArgument
from agents.trigger import evaluate_polymarket_trigger
from core.risk_manager import evaluate_trade_risk

if TYPE_CHECKING:
    from agents.orchestrator import LiveCexOrchestrator

logger = logging.getLogger(__name__)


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


def format_polymarket_prompt(s: PolymarketMarketSnapshot) -> str:
    """Format a live prediction market snapshot and news headlines into LLM context."""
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


async def run_quant_binary_path(
    orch: LiveCexOrchestrator,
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
        closes_1h = await orch._cex.fetch_1h_closes(crypto_symbol, limit=48)
        spot_price = closes_1h[-1] if closes_1h else await orch._cex.fetch_last_price(crypto_symbol)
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
    await orch._set_node(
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
    await orch._set_node("bull", NodeStatus.PASSED, bull_note, "量化看多", None, 0.0, market=MarketType.POLYMARKET)
    await orch._set_node("bear", NodeStatus.PASSED, bear_note, "量化風險", None, 0.0, market=MarketType.POLYMARKET)

    if pricing.recommended_side == "HOLD":
        hold_msg = f"[HOLD · $0 LLM] 數學期望值差僅 {pricing.edge_pct:+.1f}%（未達 ±4.0% 門檻），不追單。"
        await orch._set_node("chief", NodeStatus.PASSED, hold_msg, "量化決策", 0.5, 0.0, market=MarketType.POLYMARKET)
        await orch._set_node("risk", NodeStatus.PASSED, "期望值不足，觀望不開倉。", "觀望", 0.5, 0.0, market=MarketType.POLYMARKET)
        return True

    side = TradeSide.YES if pricing.recommended_side == "YES" else TradeSide.NO
    entry_price = snapshot.yes_price if side == TradeSide.YES else snapshot.no_price
    balance, initial_balance, daily_cost = await orch._db.get_account_state()
    equity = await orch._broker.compute_equity()
    pm_available_cash = balance
    if is_kalshi and getattr(orch._polymarket, "can_trade", False):
        try:
            pm_available_cash = await orch._polymarket.fetch_balance_usd()  # type: ignore[union-attr]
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
    await orch._set_node(
        "chief",
        NodeStatus.PASSED,
        f"[{side.value} · $0 數學定價] {reason_zh}（信心 {int(confidence * 100)}%）",
        "量化決策",
        confidence,
        0.0,
        market=MarketType.POLYMARKET,
    )

    open_positions = await orch._broker.list_open_positions()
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
        consecutive_api_errors=orch._consecutive_api_errors,
        open_positions=open_positions,
        config=orch._risk_config,
        side=side,
    )
    if not risk.approved:
        await orch._set_node("risk", NodeStatus.BLOCKED, risk.reason, "風控攔截", None, 0.0, market=MarketType.POLYMARKET)
        return True

    await orch._set_node("risk", NodeStatus.PASSED, risk.reason, "風控通過", None, 0.0, market=MarketType.POLYMARKET)
    client_order_id = new_id("ord")
    title = f"{pm_vendor}: {clean_q[:72]} ({side.value})"
    if orch.execution_mode == ExecutionMode.TICKET:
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
        await orch._set_node("gate", NodeStatus.RUNNING, f"已產生量化工單 {ticket.id}，等待核准...", "待審工單", confidence, 0.0, market=MarketType.POLYMARKET)
        await orch._broker.create_ticket(ticket)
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
        await orch._broker.place_order(order)
        await orch._set_node("gate", NodeStatus.PASSED, f"量化自動成交：{pm_symbol} ({side.value}) ${size_usd:.0f} @ ${entry_price:.2f}", "自動成交", confidence, 0.0, market=MarketType.POLYMARKET)
    return True


async def run_polymarket_cycle(orch: LiveCexOrchestrator, market_id: str, force: bool) -> None:
    """Execute one full Prediction Market cycle (quant fast-path or LLM Superforecasting)."""
    if orch._polymarket is None or orch._run_lock.locked():
        return
    async with orch._run_lock:
        try:
            snapshot = await orch._polymarket.fetch_market_snapshot(market_id)
            orch._consecutive_api_errors = 0
        except Exception as exc:
            orch._consecutive_api_errors += 1
            logger.warning("Polymarket snapshot failed", extra={"market_id": market_id, "error": str(exc)})
            await orch._set_node(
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
        last_entry = orch._pm_last_run.get(market_id)
        last_at = last_entry[0] if last_entry is not None else None
        last_yes = last_entry[1] if last_entry is not None else None
        is_kalshi_demo = getattr(orch._polymarket, "env", None) == "demo"
        trigger = evaluate_polymarket_trigger(
            snapshot=snapshot,
            min_liquidity_usd=orch._pm_min_liquidity_usd,
            force=force,
            now_monotonic=now_mono,
            last_analyzed_at=last_at,
            last_yes_price=last_yes,
            cooldown_sec=orch._pm_cooldown_sec,
            min_price_move=orch._pm_min_price_move,
            max_spread=0.95 if is_kalshi_demo else 0.08,
        )
        if not trigger.should_wake_llm:
            await orch._set_node(
                "trigger", NodeStatus.IDLE, trigger.reason, "免費濾網", None, 0.0, market=MarketType.POLYMARKET
            )
            return

        orch._pm_last_run[market_id] = (now_mono, snapshot.yes_price)

        pm_symbol = f"PM-{snapshot.market_id}"
        is_kalshi = snapshot.question.startswith("[Kalshi]")
        pm_vendor = "Kalshi" if is_kalshi else "Polymarket"
        clean_q = snapshot.question.removeprefix("[Kalshi]").strip()
        await orch._reset_pipeline(f"{pm_vendor}: {clean_q[:40]}", MarketType.POLYMARKET)
        await orch._set_node(
            "trigger", NodeStatus.PASSED, trigger.reason, "免費濾網", None, 0.0, market=MarketType.POLYMARKET
        )

        # Fast-path ($0 LLM): Pure-Python Binomial Tree + Black-Scholes for crypto price threshold markets
        parsed_crypto = parse_crypto_price_question(clean_q)
        if (
            parsed_crypto is not None
            and snapshot.hours_to_expiry is not None
            and snapshot.hours_to_expiry > 0
        ):
            handled = await run_quant_binary_path(
                orch=orch,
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

        if not orch._llm.enabled:
            msg = (
                f"已取得真實 Polymarket 盤口（YES ${snapshot.yes_price:.2f} / NO ${snapshot.no_price:.2f}），"
                "但尚未設定 GROQ_API_KEY 或 GEMINI_API_KEY。"
            )
            await orch._set_node(
                "pm_analyst", NodeStatus.BLOCKED, msg, "缺少金鑰", None, 0.0, market=MarketType.POLYMARKET
            )
            return

        _, _, daily_cost = await orch._db.get_account_state()
        if daily_cost >= orch._risk_config.daily_llm_budget_usd:
            msg = (
                f"預算熔斷：今日 LLM 花費 ${daily_cost:.4f} 已達上限 "
                f"${orch._risk_config.daily_llm_budget_usd:.2f}，停止呼叫 AI。"
            )
            await orch._set_node(
                "risk", NodeStatus.BLOCKED, msg, "預算熔斷", None, 0.0, market=MarketType.POLYMARKET
            )
            await orch._notifier.send(f"[Agentic Trading] {msg}")
            return

        pm_context = format_polymarket_prompt(snapshot)

        # 1. Isolated Prediction Market Superforecasting Analyst Agent
        analyst_tag = f"{pm_vendor} 情報員"
        await orch._set_node(
            "pm_analyst",
            NodeStatus.RUNNING,
            f"{orch._llm.model} 正在結合新聞與盤口賠率估算真實勝率...",
            analyst_tag,
            None,
            0.0,
            market=MarketType.POLYMARKET,
        )
        try:
            pm_res = await orch._llm.generate_structured(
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
            await orch._report_llm_error("pm_analyst", pm_symbol, exc, MarketType.POLYMARKET)
            return

        await orch._db.save_agent_run(
            new_id("run"),
            pm_symbol,
            "pm_analyst",
            pm_res.model_used,
            pm_res.parsed.summary_zh,
            pm_res.input_tokens,
            pm_res.output_tokens,
            pm_res.cost_usd,
        )
        await orch._set_node(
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
        await orch._set_node(
            "bull", NodeStatus.RUNNING, "多方辯手正在整理支持 YES 的證據...", "多方辯手", None, 0.0, market=MarketType.POLYMARKET
        )
        await orch._set_node(
            "bear", NodeStatus.RUNNING, "空方辯手正在尋找反駁與流動性風險...", "空方辯手", None, 0.0, market=MarketType.POLYMARKET
        )
        try:
            bull_res, bear_res = await asyncio.gather(
                orch._llm.generate_structured(
                    system_instruction="You argue the strongest concise case for YES on this prediction market in Traditional Chinese.",
                    user_prompt=f"Event:\n{pm_context}\nAnalyst: {pm_res.parsed.summary_zh}",
                    response_model=DebateArgument,
                ),
                orch._llm.generate_structured(
                    system_instruction="You argue the strongest concise case for NO and highlight binary/liquidity risks in Traditional Chinese.",
                    user_prompt=f"Event:\n{pm_context}\nAnalyst: {pm_res.parsed.summary_zh}",
                    response_model=DebateArgument,
                ),
            )
        except Exception as exc:
            await orch._report_llm_error("bull", pm_symbol, exc, MarketType.POLYMARKET)
            return

        await orch._db.save_agent_run(
            new_id("run"), pm_symbol, "bull", bull_res.model_used, bull_res.parsed.argument_zh,
            bull_res.input_tokens, bull_res.output_tokens, bull_res.cost_usd,
        )
        await orch._db.save_agent_run(
            new_id("run"), pm_symbol, "bear", bear_res.model_used, bear_res.parsed.argument_zh,
            bear_res.input_tokens, bear_res.output_tokens, bear_res.cost_usd,
        )
        await orch._set_node(
            "bull", NodeStatus.PASSED, bull_res.parsed.argument_zh, "多方辯手", None, bull_res.cost_usd, market=MarketType.POLYMARKET
        )
        await orch._set_node(
            "bear", NodeStatus.PASSED, bear_res.parsed.argument_zh, "空方辯手", None, bear_res.cost_usd, market=MarketType.POLYMARKET
        )

        # 3. Chief Agent Decision with SQLite reflective memory
        await orch._set_node(
            "chief", NodeStatus.RUNNING, "決策主腦正在評估期望值差與倉位風險...", "決策主腦", None, 0.0, market=MarketType.POLYMARKET
        )
        lessons = await orch._db.list_recent_closed_lessons(5, market=MarketType.POLYMARKET.value)
        lessons_text = "\n".join(f"- {item}" for item in lessons) if lessons else "尚無歷史平倉教訓。"
        balance, initial_balance, daily_cost = await orch._db.get_account_state()
        equity = await orch._broker.compute_equity()
        pm_available_cash = balance
        if is_kalshi and getattr(orch._polymarket, "can_trade", False):
            try:
                pm_available_cash = await orch._polymarket.fetch_balance_usd()  # type: ignore[union-attr]
            except Exception:
                pm_available_cash = min(balance, 100.0)
        pm_max_size = round(max(5.0, min(equity * 0.06, pm_available_cash * 0.25)), 2)

        try:
            chief_res = await orch._llm.generate_structured(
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
            await orch._report_llm_error("chief", pm_symbol, exc, MarketType.POLYMARKET)
            return

        decision = chief_res.parsed
        await orch._db.save_agent_run(
            new_id("run"), pm_symbol, "chief", chief_res.model_used, decision.reason_zh,
            chief_res.input_tokens, chief_res.output_tokens, chief_res.cost_usd,
        )
        await orch._set_node(
            "chief",
            NodeStatus.PASSED,
            f"[{decision.action} · {chief_res.model_used}] {decision.reason_zh}（信心 {int(decision.confidence * 100)}%）",
            "決策主腦",
            decision.confidence,
            chief_res.cost_usd,
            market=MarketType.POLYMARKET,
        )

        if decision.action == "HOLD":
            await orch._set_node(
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
        open_positions = await orch._broker.list_open_positions()
        balance, initial_balance, daily_cost = await orch._db.get_account_state()
        equity = await orch._broker.compute_equity()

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
            consecutive_api_errors=orch._consecutive_api_errors,
            open_positions=open_positions,
            config=orch._risk_config,
        )
        if not risk.approved:
            await orch._set_node(
                "risk", NodeStatus.BLOCKED, risk.reason, "風控攔截", None, 0.0, market=MarketType.POLYMARKET
            )
            await orch._bus.emit(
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
                await orch._notifier.send(f"[Agentic Trading 熔斷] {risk.reason}")
            return

        await orch._set_node(
            "risk", NodeStatus.PASSED, risk.reason, "風控通過", None, 0.0, market=MarketType.POLYMARKET
        )

        # 5. Execution Gate (Ticket Mode vs Auto Paper Mode)
        client_order_id = new_id("ord")
        title = f"{pm_vendor}: {clean_q[:72]} ({side.value})"
        if orch.execution_mode == ExecutionMode.TICKET:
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
            await orch._set_node(
                "gate",
                NodeStatus.RUNNING,
                f"已產生工單 {ticket.id}，等待人工核准...",
                "待審工單",
                decision.confidence,
                0.0,
                market=MarketType.POLYMARKET,
            )
            await orch._broker.create_ticket(ticket)
            await orch._notifier.send(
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
            await orch._broker.place_order(order)
            await orch._set_node(
                "gate",
                NodeStatus.PASSED,
                f"自動模擬成交：{pm_symbol} ({side.value}) ${size_usd:.0f} @ ${entry_price:.2f}",
                "自動成交",
                decision.confidence,
                0.0,
                market=MarketType.POLYMARKET,
            )
            await orch._notifier.send(
                f"[自動模擬成交] {title} ${size_usd:.0f} @ ${entry_price:.2f}"
            )
