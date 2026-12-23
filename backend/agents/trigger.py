"""Free pure-Python market trigger filter to avoid waking LLMs on quiet markets."""

from __future__ import annotations

from dataclasses import dataclass

from adapters.cex_plugin import CexMarketSnapshot
from adapters.polymarket_plugin import PolymarketMarketSnapshot


@dataclass(frozen=True)
class TriggerResult:
    should_wake_llm: bool
    reason: str


def evaluate_cex_trigger(
    snapshot: CexMarketSnapshot,
    force: bool,
    min_change_15m_pct: float = 0.15,
    allow_short: bool = False,
) -> TriggerResult:
    """Decide whether a CEX/US-Stock snapshot warrants waking the LLM pipeline."""
    if force:
        return TriggerResult(
            should_wake_llm=True,
            reason=(
                f"手動觸發 {snapshot.exchange.upper()} {snapshot.symbol} "
                f"即時分析（現價 ${snapshot.price:,.2f}，15m {snapshot.change_15m_pct:+.2f}%，"
                f"4h {snapshot.trend_4h}，RSI {snapshot.rsi14}）。"
            ),
        )

    if not allow_short and snapshot.trend_4h == "DOWNTREND" and snapshot.rsi14 > 35.0:
        return TriggerResult(
            should_wake_llm=False,
            reason=(
                f"{snapshot.symbol} 4h 處於下跌趨勢且未達超賣（RSI {snapshot.rsi14} > 35），"
                "順勢濾網擋下避免逆勢接刀。"
            ),
        )

    reasons: list[str] = []
    if abs(snapshot.change_15m_pct) >= min_change_15m_pct:
        reasons.append(f"15m 波動 {snapshot.change_15m_pct:+.2f}%")
    if snapshot.rsi14 <= 42.0:
        reasons.append(f"RSI 偏低 ({snapshot.rsi14})")
    elif snapshot.rsi14 >= 60.0:
        reasons.append(f"RSI 轉強 ({snapshot.rsi14})")
    if snapshot.volume_ratio >= 1.25:
        reasons.append(f"成交量放大 {snapshot.volume_ratio}x")
    if snapshot.trend_4h == "UPTREND" and snapshot.change_15m_pct > 0:
        reasons.append("4h 多頭順勢")
    if allow_short and snapshot.trend_4h == "DOWNTREND" and snapshot.change_15m_pct < 0:
        reasons.append("4h 空頭順勢（可做空）")
    if snapshot.orderbook_bid_ratio is not None and snapshot.orderbook_bid_ratio >= 0.58:
        reasons.append(f"盤口買壓 {snapshot.orderbook_bid_ratio * 100:.0f}%")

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


def evaluate_polymarket_trigger(
    snapshot: PolymarketMarketSnapshot,
    min_liquidity_usd: float,
    force: bool,
    now_monotonic: float,
    last_analyzed_at: float | None,
    last_yes_price: float | None,
    cooldown_sec: float,
    min_price_move: float,
    max_spread: float = 0.08,
) -> TriggerResult:
    """Decide whether a Polymarket binary event warrants waking the PM Analyst Agent."""
    if force:
        return TriggerResult(
            should_wake_llm=True,
            reason=(
                f"手動觸發 Polymarket 事件分析：{snapshot.question[:48]} "
                f"（YES ${snapshot.yes_price:.2f} / NO ${snapshot.no_price:.2f}，流動性 ${snapshot.liquidity:,.0f}）。"
            ),
        )

    if snapshot.liquidity < min_liquidity_usd:
        return TriggerResult(
            should_wake_llm=False,
            reason=(
                f"Polymarket 事件流動性不足（${snapshot.liquidity:,.0f} < ${min_liquidity_usd:,.0f}），"
                "免費濾網略過。"
            ),
        )
    if snapshot.spread > max_spread:
        return TriggerResult(
            should_wake_llm=False,
            reason=f"預測市場買賣價差過大（${snapshot.spread:.2f} > ${max_spread:.2f}），免費濾網略過。",
        )
    if snapshot.yes_price < 0.10 or snapshot.yes_price > 0.90:
        return TriggerResult(
            should_wake_llm=False,
            reason=f"Polymarket 賠率過於極端（YES ${snapshot.yes_price:.2f}），免費濾網略過。",
        )
    if snapshot.hours_to_expiry is not None and snapshot.hours_to_expiry < 6.0:
        return TriggerResult(
            should_wake_llm=False,
            reason=f"Polymarket 事件距到期僅剩 {snapshot.hours_to_expiry:.1f} 小時，免費濾網略過。",
        )

    price_move = abs(snapshot.yes_price - last_yes_price) if last_yes_price is not None else 0.0
    if last_analyzed_at is not None:
        elapsed = now_monotonic - last_analyzed_at
        if elapsed < cooldown_sec and price_move < min_price_move:
            remain_min = max(1, int((cooldown_sec - elapsed) // 60) + 1)
            return TriggerResult(
                should_wake_llm=False,
                reason=(
                    f"Polymarket 事件冷卻中（賠率僅變動 {price_move * 100:.1f}% < {min_price_move * 100:.0f}%，"
                    f"剩餘約 {remain_min} 分鐘），免費濾網略過以省 API 額度。"
                ),
            )

    move_note = (
        f"、賠率異動 {price_move * 100:+.1f}% 突破冷卻"
        if last_yes_price is not None and price_move >= min_price_move
        else ""
    )
    return TriggerResult(
        should_wake_llm=True,
        reason=(
            f"Polymarket 活躍事件通過濾網（YES ${snapshot.yes_price:.2f}、流動性 ${snapshot.liquidity:,.0f}、"
            f"價差 ${snapshot.spread:.2f}{move_note}），喚醒 Polymarket 情報員。"
        ),
    )
