"""Pure-Python deterministic risk manager and multi-layer circuit breakers."""

from __future__ import annotations

from dataclasses import dataclass

from adapters.models import MarketType, Position, TradeSide


@dataclass(frozen=True)
class RiskConfig:
    max_single_risk_pct: float
    max_total_exposure_pct: float
    max_daily_loss_pct: float
    daily_llm_budget_usd: float
    max_consecutive_api_errors: int
    max_open_cex_positions: int = 5


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reason: str
    circuit_breaker_tripped: bool


def evaluate_trade_risk(
    market: MarketType,
    symbol: str,
    size_usd: float,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    min_notional_usd: float,
    balance_usd: float,
    equity_usd: float,
    initial_balance_usd: float,
    daily_llm_cost_usd: float,
    consecutive_api_errors: int,
    open_positions: list[Position],
    config: RiskConfig,
    side: TradeSide = TradeSide.BUY,
) -> RiskDecision:
    """Deterministically validate a proposed trade; LLM cannot override any rule."""
    if consecutive_api_errors >= config.max_consecutive_api_errors:
        return RiskDecision(
            approved=False,
            reason=f"熔斷攔截：交易所 API 連續失敗 {consecutive_api_errors} 次，已自動暫停開新倉。",
            circuit_breaker_tripped=True,
        )

    if daily_llm_cost_usd >= config.daily_llm_budget_usd:
        return RiskDecision(
            approved=False,
            reason=(
                f"預算熔斷：今日 LLM 花費 ${daily_llm_cost_usd:.4f} 已達上限 "
                f"${config.daily_llm_budget_usd:.2f}。"
            ),
            circuit_breaker_tripped=True,
        )

    daily_loss_pct = (
        ((initial_balance_usd - equity_usd) / initial_balance_usd) * 100.0
        if initial_balance_usd > 0
        else 0.0
    )
    if daily_loss_pct >= config.max_daily_loss_pct:
        return RiskDecision(
            approved=False,
            reason=(
                f"虧損熔斷：帳戶回撤已達 -{daily_loss_pct:.2f}%（上限 -{config.max_daily_loss_pct:.1f}%），"
                "已禁止開新倉。"
            ),
            circuit_breaker_tripped=True,
        )

    if any(p.symbol == symbol for p in open_positions):
        return RiskDecision(
            approved=False,
            reason=f"已攔截：目前已有 {symbol} 開倉部位，禁止重複加倉。",
            circuit_breaker_tripped=False,
        )

    if market == MarketType.CEX:
        open_cex_count = sum(1 for p in open_positions if p.market == MarketType.CEX)
        if open_cex_count >= config.max_open_cex_positions:
            return RiskDecision(
                approved=False,
                reason=(
                    f"已攔截：CEX 同時開倉已達上限（{open_cex_count}/{config.max_open_cex_positions} 筆），"
                    "避免高相關幣種同時滿倉。"
                ),
                circuit_breaker_tripped=False,
            )

    if size_usd < min_notional_usd:
        return RiskDecision(
            approved=False,
            reason=(
                f"已攔截：下單金額 ${size_usd:.2f} 低於交易所最小門檻 "
                f"min_notional (${min_notional_usd:.2f})。"
            ),
            circuit_breaker_tripped=False,
        )

    if size_usd > balance_usd:
        return RiskDecision(
            approved=False,
            reason=f"已攔截：可用現金 ${balance_usd:.2f} 不足下單金額 ${size_usd:.2f}。",
            circuit_breaker_tripped=False,
        )

    max_single_usd = equity_usd * (config.max_single_risk_pct / 100.0)
    if size_usd > max_single_usd:
        return RiskDecision(
            approved=False,
            reason=(
                f"已攔截：單筆倉位 ${size_usd:.2f} 超過總淨值 {config.max_single_risk_pct:.0f}% "
                f"上限 (${max_single_usd:.2f})。"
            ),
            circuit_breaker_tripped=False,
        )

    current_exposure = sum(p.size_usd for p in open_positions)
    max_total_usd = equity_usd * (config.max_total_exposure_pct / 100.0)
    if current_exposure + size_usd > max_total_usd:
        return RiskDecision(
            approved=False,
            reason=(
                f"已攔截：總持倉曝險將達 ${current_exposure + size_usd:.2f}，"
                f"超過總淨值 {config.max_total_exposure_pct:.0f}% 上限 (${max_total_usd:.2f})。"
            ),
            circuit_breaker_tripped=False,
        )

    if market == MarketType.POLYMARKET:
        if entry_price <= 0.01 or entry_price >= 0.99:
            return RiskDecision(
                approved=False,
                reason=f"已攔截：Polymarket 進場賠率 ${entry_price:.2f} 超出二元合約合理區間 ($0.01–$0.99)。",
                circuit_breaker_tripped=False,
            )
        if stop_loss < 0.01 or take_profit > 0.99 or stop_loss >= entry_price or take_profit <= entry_price:
            return RiskDecision(
                approved=False,
                reason=(
                    f"已攔截：Polymarket 停損 (${stop_loss:.2f}) 或停利 (${take_profit:.2f}) "
                    f"超出二元合約區間 ($0.01–$0.99) 或與進場價 (${entry_price:.2f}) 衝突。"
                ),
                circuit_breaker_tripped=False,
            )
    elif side == TradeSide.SELL:
        if take_profit <= 0 or stop_loss <= entry_price or take_profit >= entry_price:
            return RiskDecision(
                approved=False,
                reason=(
                    f"已攔截：空單停損 ({stop_loss}) 須高於進場價 ({entry_price})，"
                    f"停利 ({take_profit}) 須低於進場價。"
                ),
                circuit_breaker_tripped=False,
            )
    elif stop_loss <= 0 or stop_loss >= entry_price or take_profit <= entry_price:
        return RiskDecision(
            approved=False,
            reason=(
                f"已攔截：停損 ({stop_loss}) 或停利 ({take_profit}) 價位不合理"
                f"（進場價 {entry_price}）。"
            ),
            circuit_breaker_tripped=False,
        )

    return RiskDecision(
        approved=True,
        reason=(
            f"通過風控：倉位 ${size_usd:.0f}（<= {config.max_single_risk_pct:.0f}%）、"
            f"硬停損 {stop_loss}、min_notional (${min_notional_usd:.0f}) 皆合格。"
        ),
        circuit_breaker_tripped=False,
    )
