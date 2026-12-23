"""Post-trade Reflector Agent that distills closed positions into reusable SQLite lessons."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from adapters.models import FeedEvent, NodeStatus, Position, new_id, utc_now_iso

if TYPE_CHECKING:
    from agents.orchestrator import LiveCexOrchestrator

logger = logging.getLogger(__name__)


class TradeReflection(BaseModel):
    lesson_zh: str = Field(
        description="One concise, actionable Traditional Chinese trading lesson (<= 40 words) for future trades."
    )


async def reflect_on_closed_position(
    orch: LiveCexOrchestrator,
    pos: Position,
    exit_reason: str,
) -> str | None:
    """Low-frequency post-trade Reflector Agent that distills one reusable lesson into SQLite."""
    if not orch._llm.enabled:
        return None
    _, _, daily_cost = await orch._db.get_account_state()
    if daily_cost >= orch._risk_config.daily_llm_budget_usd:
        return None
    try:
        outcome = "PROFIT" if pos.pnl_usd >= 0 else "LOSS"
        res = await orch._llm.generate_structured(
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
            await orch._db.add_llm_cost(res.cost_usd)
        await orch._db.save_agent_run(
            new_id("run"),
            pos.symbol,
            "reflector",
            res.model_used,
            lesson,
            res.input_tokens,
            res.output_tokens,
            res.cost_usd,
        )
        await orch._db.save_trade_lesson(
            lesson_id=new_id("lsn"),
            position_id=pos.id,
            market=pos.market.value,
            symbol=pos.symbol,
            pnl_usd=pos.pnl_usd,
            pnl_pct=pos.pnl_pct,
            lesson_zh=lesson,
        )
        await orch._bus.emit(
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
