"""Free pure-Python market trigger filter to avoid waking LLMs on quiet markets."""

from __future__ import annotations

from dataclasses import dataclass

from adapters.cex_plugin import CexMarketSnapshot


@dataclass(frozen=True)
class TriggerResult:
    should_wake_llm: bool
    reason: str


def evaluate_cex_trigger(
    snapshot: CexMarketSnapshot,
    force: bool,
) -> TriggerResult:
    """Decide whether a CEX snapshot warrants waking the LLM pipeline."""
    if force:
        return TriggerResult(
            should_wake_llm=True,
            reason=(
                f"手動觸發 {snapshot.exchange.upper()} {snapshot.symbol} "
                f"即時分析（現價 ${snapshot.price:,.2f}，15m {snapshot.change_15m_pct:+.2f}%，RSI {snapshot.rsi14}）。"
            ),
        )

    reasons: list[str] = []
    if abs(snapshot.change_15m_pct) >= 0.45:
        reasons.append(f"15m 波動 {snapshot.change_15m_pct:+.2f}%")
    if snapshot.rsi14 <= 35.0:
        reasons.append(f"RSI 超賣 ({snapshot.rsi14})")
    elif snapshot.rsi14 >= 68.0:
        reasons.append(f"RSI 偏熱 ({snapshot.rsi14})")
    if snapshot.volume_ratio >= 1.5:
        reasons.append(f"成交量放大 {snapshot.volume_ratio}x")

    if reasons:
        return TriggerResult(
            should_wake_llm=True,
            reason=f"{snapshot.symbol} 觸發濾網（{'、'.join(reasons)}），喚醒 CEX Agent。",
        )

    return TriggerResult(
        should_wake_llm=False,
        reason=(
            f"{snapshot.symbol} 行情平穩（15m {snapshot.change_15m_pct:+.2f}%，RSI {snapshot.rsi14}），"
            "免費濾網跳過本次呼叫以節省 API 費。"
        ),
    )
