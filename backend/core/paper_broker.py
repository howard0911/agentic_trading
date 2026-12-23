"""PaperBroker implementing the Broker interface with SQLite persistence and ticket approval."""

from __future__ import annotations

from typing import TYPE_CHECKING

from adapters.models import (
    ExecutionTicket,
    FeedEvent,
    MarketType,
    NodeStatus,
    OrderRequest,
    Position,
    PositionStatus,
    TicketStatus,
    TradeRecord,
    TradeSide,
    new_id,
    utc_now_iso,
)
from core.broker_base import Broker
from core.database import Database
from core.event_bus import EventBus

if TYPE_CHECKING:
    from adapters.kalshi_plugin import KalshiPlugin


def compute_position_pnl(
    entry_price: float,
    current_price: float,
    size_usd: float,
    side: TradeSide,
) -> tuple[float, float]:
    """Compute unrealized or realized PnL (usd, pct) for a position."""
    if entry_price <= 0:
        raise ValueError(f"entry_price must be positive, got {entry_price}")
    direction = -1.0 if side == TradeSide.SELL else 1.0
    pnl_pct = direction * ((current_price - entry_price) / entry_price) * 100.0
    pnl_usd = size_usd * (pnl_pct / 100.0)
    return round(pnl_usd, 2), round(pnl_pct, 2)


class PaperBroker(Broker):
    """Simulated broker maintaining paper balance, open positions, and review tickets."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        kalshi: KalshiPlugin | None = None,
    ) -> None:
        self._db = db
        self._bus = bus
        self._kalshi = kalshi

    async def place_order(self, order: OrderRequest) -> Position:
        """Open a position idempotently by client_order_id (routes to Kalshi when enabled)."""
        existing = await self._db.get_position_by_client_order_id(order.client_order_id)
        if existing is not None:
            return existing

        balance, _, _ = await self._db.get_account_state()
        if order.size_usd > balance:
            raise ValueError(
                f"Insufficient paper balance ({balance:.2f} USD) for order size {order.size_usd:.2f} USD"
            )

        kalshi_executed = False
        kalshi_fill_count = 0.0
        if (
            order.market == MarketType.POLYMARKET
            and self._kalshi is not None
            and self._kalshi.can_trade
        ):
            ticker = order.symbol.removeprefix("PM-")
            kalshi_resp = await self._kalshi.place_binary_order(
                ticker=ticker,
                side=order.side,
                size_usd=order.size_usd,
                entry_price=order.entry_price,
                client_order_id=order.client_order_id,
            )
            kalshi_executed = True
            try:
                kalshi_fill_count = float(str(kalshi_resp.get("fill_count") or "0"))
            except ValueError:
                kalshi_fill_count = 0.0

        new_balance = round(balance - order.size_usd, 2)
        await self._db.update_balance(new_balance)

        position = Position(
            id=new_id("pos"),
            client_order_id=order.client_order_id,
            market=order.market,
            symbol=order.symbol,
            title=order.title,
            side=order.side,
            entry_price=order.entry_price,
            current_price=order.entry_price,
            size_usd=order.size_usd,
            stop_loss=order.stop_loss,
            take_profit=order.take_profit,
            pnl_usd=0.0,
            pnl_pct=0.0,
            status=PositionStatus.OPEN,
            opened_at=utc_now_iso(),
            closed_at=None,
            expires_at=order.expires_at,
        )
        await self._db.save_position(position)

        trade = TradeRecord(
            id=new_id("trd"),
            client_order_id=order.client_order_id,
            position_id=position.id,
            market=order.market,
            symbol=order.symbol,
            title=order.title,
            side=order.side,
            action="OPEN",
            price=order.entry_price,
            size_usd=order.size_usd,
            pnl_usd=None,
            pnl_pct=None,
            reason=order.reason,
            executed_at=position.opened_at,
        )
        await self._db.save_trade(trade)

        equity = await self.compute_equity()
        point = await self._db.record_equity(equity)
        if kalshi_executed and self._kalshi is not None:
            tag = self._kalshi.label
            if kalshi_fill_count > 0:
                fill_verb = f"{tag}真實成交 ({kalshi_fill_count:g} 口)"
            else:
                fill_verb = f"{tag}已掛單排隊（等待對手盤撮合）"
        elif order.market == MarketType.POLYMARKET:
            tag = "Polymarket 模擬"
            fill_verb = "模擬成交"
        else:
            tag = "CEX 模擬"
            fill_verb = "模擬成交"
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="ORDER_FILLED",
                market=order.market,
                tag=tag,
                message=(
                    f"{fill_verb} {order.symbol} ({order.side.value}) "
                    f"${order.size_usd:.0f} @ {order.entry_price}"
                ),
                node_id="gate",
                status=NodeStatus.PASSED,
                token_cost=0.0,
                data={
                    "position": position.model_dump(),
                    "trade": trade.model_dump(),
                    "balance": new_balance,
                    "equity": equity,
                    "equity_point": point.model_dump(),
                },
            ),
            persist=True,
        )
        return position

    async def close_position(
        self,
        position_id: str,
        exit_price: float,
        reason: str,
    ) -> Position:
        """Close an open position, credit proceeds back to balance, and emit event."""
        pos = await self._db.get_position(position_id)
        if pos is None:
            raise KeyError(f"Position not found: {position_id}")
        if pos.status == PositionStatus.CLOSED:
            return pos

        if (
            pos.market == MarketType.POLYMARKET
            and self._kalshi is not None
            and self._kalshi.can_trade
        ):
            ticker = pos.symbol.removeprefix("PM-")
            await self._kalshi.close_binary_position(
                ticker=ticker,
                side=pos.side,
                size_usd=pos.size_usd,
                entry_price=pos.entry_price,
                exit_price=exit_price,
                client_order_id=pos.client_order_id,
            )

        pnl_usd, pnl_pct = compute_position_pnl(
            pos.entry_price, exit_price, pos.size_usd, pos.side
        )
        closed = pos.model_copy(
            update={
                "current_price": exit_price,
                "pnl_usd": pnl_usd,
                "pnl_pct": pnl_pct,
                "status": PositionStatus.CLOSED,
                "closed_at": utc_now_iso(),
            }
        )
        await self._db.save_position(closed)

        trade = TradeRecord(
            id=new_id("trd"),
            client_order_id=pos.client_order_id,
            position_id=pos.id,
            market=pos.market,
            symbol=pos.symbol,
            title=pos.title,
            side=pos.side,
            action="CLOSE",
            price=exit_price,
            size_usd=pos.size_usd,
            pnl_usd=pnl_usd,
            pnl_pct=pnl_pct,
            reason=reason,
            executed_at=closed.closed_at or utc_now_iso(),
        )
        await self._db.save_trade(trade)

        balance, _, _ = await self._db.get_account_state()
        new_balance = round(balance + pos.size_usd + pnl_usd, 2)
        await self._db.update_balance(new_balance)

        equity = await self.compute_equity()
        point = await self._db.record_equity(equity)
        sign = "+" if pnl_usd >= 0 else ""
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="POSITION_CLOSED",
                market=pos.market,
                tag="自動平倉",
                message=(
                    f"{reason}：{pos.symbol} 平倉 @ {exit_price} "
                    f"({sign}${pnl_usd:.2f} / {sign}{pnl_pct:.1f}%)"
                ),
                node_id=None,
                status=None,
                token_cost=0.0,
                data={
                    "position": closed.model_dump(),
                    "trade": trade.model_dump(),
                    "balance": new_balance,
                    "equity": equity,
                    "equity_point": point.model_dump(),
                },
            ),
            persist=True,
        )
        return closed

    async def list_open_positions(self) -> list[Position]:
        return await self._db.list_open_positions()

    async def create_ticket(self, ticket: ExecutionTicket) -> ExecutionTicket:
        """Persist a pending PumpDesk-style review ticket and notify the UI."""
        await self._db.save_ticket(ticket)
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="TICKET_PENDING",
                market=ticket.market,
                tag="待審工單",
                message=f"風控通過，等待核准：{ticket.title} ({ticket.side.value} ${ticket.size_usd:.0f})",
                node_id="gate",
                status=NodeStatus.RUNNING,
                token_cost=0.0,
                data={"ticket": ticket.model_dump()},
            ),
            persist=True,
        )
        return ticket

    async def approve_ticket(self, ticket_id: str) -> Position:
        """Approve a pending ticket and execute its order in Paper Mode."""
        ticket = await self._db.get_ticket(ticket_id)
        if ticket is None:
            raise KeyError(f"Ticket not found: {ticket_id}")
        if ticket.status != TicketStatus.PENDING:
            raise ValueError(f"Ticket {ticket_id} is already {ticket.status.value}")

        order = OrderRequest(
            client_order_id=ticket.client_order_id,
            market=ticket.market,
            symbol=ticket.symbol,
            title=ticket.title,
            side=ticket.side,
            entry_price=ticket.entry_price,
            size_usd=ticket.size_usd,
            stop_loss=ticket.stop_loss,
            take_profit=ticket.take_profit,
            reason=ticket.chief_reason,
            expires_at=ticket.expires_at,
        )
        position = await self.place_order(order)
        updated = ticket.model_copy(update={"status": TicketStatus.APPROVED})
        await self._db.save_ticket(updated)
        return position

    async def reject_ticket(self, ticket_id: str) -> ExecutionTicket:
        """Reject a pending ticket and emit an audit event."""
        ticket = await self._db.get_ticket(ticket_id)
        if ticket is None:
            raise KeyError(f"Ticket not found: {ticket_id}")
        if ticket.status != TicketStatus.PENDING:
            raise ValueError(f"Ticket {ticket_id} is already {ticket.status.value}")

        rejected = ticket.model_copy(update={"status": TicketStatus.REJECTED})
        await self._db.save_ticket(rejected)
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="STEP_BLOCKED",
                market=ticket.market,
                tag="人工拒絕",
                message=f"已手動拒絕工單：{ticket.title}",
                node_id="gate",
                status=NodeStatus.BLOCKED,
                token_cost=0.0,
                data={"ticket_id": ticket.id},
            ),
            persist=True,
        )
        return rejected

    async def mark_position_price(self, position_id: str, new_price: float) -> Position:
        """Update live mark price, ratchet CEX trailing stop-loss, and auto-close on TP/SL."""
        pos = await self._db.get_position(position_id)
        if pos is None or pos.status != PositionStatus.OPEN:
            raise KeyError(f"Open position not found: {position_id}")

        is_short = pos.side == TradeSide.SELL
        if is_short:
            if new_price >= pos.stop_loss:
                close_label = "觸及空單移動停損保本" if pos.stop_loss <= pos.entry_price else "觸及空單硬停損"
                return await self.close_position(position_id, pos.stop_loss, close_label)
            if new_price <= pos.take_profit:
                return await self.close_position(position_id, pos.take_profit, "觸及空單停利目標")
        else:
            if new_price <= pos.stop_loss:
                close_label = "觸及移動停損保本" if pos.stop_loss >= pos.entry_price else "觸及硬停損"
                return await self.close_position(position_id, pos.stop_loss, close_label)
            if new_price >= pos.take_profit:
                return await self.close_position(position_id, pos.take_profit, "觸及停利目標")

        pnl_usd, pnl_pct = compute_position_pnl(
            pos.entry_price, new_price, pos.size_usd, pos.side
        )

        # Pure-Python Trailing Stop for CEX/Stock positions (ratchet stop_loss in profit direction only)
        new_stop_loss = pos.stop_loss
        trailing_note: str | None = None
        if pos.market == MarketType.CEX and pos.entry_price > 0:
            if is_short:
                if pnl_pct >= 3.0:
                    candidate_sl = round(new_price * 1.015, 4)
                    if candidate_sl < pos.stop_loss * 0.999:
                        new_stop_loss = candidate_sl
                        trailing_note = f"{pos.symbol} 空單浮盈 +{pnl_pct:.1f}%，移動停損下調至 ${new_stop_loss:,.4f} 鎖定利潤"
                elif pnl_pct >= 1.5:
                    breakeven_sl = round(pos.entry_price * 0.998, 4)
                    if breakeven_sl < pos.stop_loss * 0.999:
                        new_stop_loss = breakeven_sl
                        trailing_note = f"{pos.symbol} 空單浮盈 +{pnl_pct:.1f}%，停損已下移至成本保本價 ${new_stop_loss:,.4f}"
            elif pos.side == TradeSide.BUY:
                if pnl_pct >= 3.0:
                    candidate_sl = round(new_price * 0.985, 4)
                    if candidate_sl > pos.stop_loss * 1.001:
                        new_stop_loss = candidate_sl
                        trailing_note = f"{pos.symbol} 浮盈 +{pnl_pct:.1f}%，移動停損上調至 ${new_stop_loss:,.4f} 鎖定利潤"
                elif pnl_pct >= 1.5:
                    breakeven_sl = round(pos.entry_price * 1.002, 4)
                    if breakeven_sl > pos.stop_loss * 1.001:
                        new_stop_loss = breakeven_sl
                        trailing_note = f"{pos.symbol} 浮盈 +{pnl_pct:.1f}%，停損已上移至成本保本價 ${new_stop_loss:,.4f}"

        updated = pos.model_copy(
            update={
                "current_price": new_price,
                "stop_loss": new_stop_loss,
                "pnl_usd": pnl_usd,
                "pnl_pct": pnl_pct,
            }
        )
        await self._db.save_position(updated)

        equity = await self.compute_equity()
        if trailing_note is not None:
            await self._bus.emit(
                FeedEvent(
                    id=new_id("evt"),
                    timestamp=utc_now_iso(),
                    type="AGENT_STEP",
                    market=pos.market,
                    tag="移動停損",
                    message=trailing_note,
                    node_id=None,
                    status=NodeStatus.PASSED,
                    token_cost=0.0,
                    data={"position": updated.model_dump(), "equity": equity},
                ),
                persist=True,
            )
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="PRICE_TICK",
                market=pos.market,
                tag="即時報價",
                message=f"{pos.symbol} -> {new_price}",
                node_id=None,
                status=None,
                token_cost=0.0,
                data={"position": updated.model_dump(), "equity": equity},
            ),
            persist=False,
        )
        return updated

    async def compute_equity(self) -> float:
        """Return total paper equity = cash balance + open position market values."""
        balance, _, _ = await self._db.get_account_state()
        positions = await self._db.list_open_positions()
        open_value = sum(p.size_usd + p.pnl_usd for p in positions)
        return round(balance + open_value, 2)
