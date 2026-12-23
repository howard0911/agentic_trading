"""Startup and periodic two-way state reconciliation between exchanges and local SQLite."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from adapters.kalshi_plugin import KalshiPlugin
from adapters.models import (
    FeedEvent,
    MarketType,
    Position,
    PositionStatus,
    TradeRecord,
    new_id,
    utc_now_iso,
)
from core.alpaca_broker import AlpacaBroker
from core.broker_base import Broker, Reconciler
from core.database import Database
from core.event_bus import EventBus
from core.live_broker import ExternalPosition, LiveBroker
from core.notifier import TelegramNotifier
from core.paper_broker import compute_position_pnl

logger = logging.getLogger(__name__)


class ExchangeReconciler(Reconciler):
    """Continuously reconciles Alpaca & Kalshi balances/positions two-way with local SQLite."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        broker: Broker,
        notifier: TelegramNotifier,
        symbols: list[str],
        pause_callback: Callable[[bool, str], Awaitable[None]],
        kalshi: KalshiPlugin | None = None,
        reflect_callback: Callable[[Position, str], Awaitable[str | None]] | None = None,
        busy_check: Callable[[], bool] | None = None,
    ) -> None:
        self._db = db
        self._bus = bus
        self._broker = broker
        self._notifier = notifier
        self._symbols = symbols
        self._pause_callback = pause_callback
        self._kalshi = kalshi
        self._reflect_callback = reflect_callback
        self._busy_check = busy_check
        self._reconcile_lock = asyncio.Lock()
        self.last_warnings: list[str] = []

    async def _sync_external_positions(
        self,
        external_positions: list[ExternalPosition],
        market_filter: MarketType,
        protected_symbols: set[str] | None = None,
    ) -> tuple[list[Position], list[tuple[Position, TradeRecord]]]:
        """Import external opens, refresh live PnL, and close externally closed positions."""
        local_open = [
            p for p in await self._broker.list_open_positions() if p.market == market_filter
        ]
        # Auto-deduplicate any symbol that accidentally has multiple open rows (keep non-sync primary)
        local_by_symbol: dict[str, Position] = {}
        for pos in local_open:
            prev = local_by_symbol.get(pos.symbol)
            if prev is None:
                local_by_symbol[pos.symbol] = pos
            elif prev.client_order_id.startswith("sync_") and not pos.client_order_id.startswith("sync_"):
                await self._db.delete_position(prev.id)
                local_by_symbol[pos.symbol] = pos
            else:
                await self._db.delete_position(pos.id)
        ext_by_symbol = {ep.symbol: ep for ep in external_positions}
        protected = protected_symbols or set()

        imported_list: list[Position] = []
        closed_list: list[tuple[Position, TradeRecord]] = []

        for sym, ep in ext_by_symbol.items():
            existing = local_by_symbol.get(sym)
            if existing is None:
                imported = Position(
                    id=new_id("pos"),
                    client_order_id=new_id("sync"),
                    market=ep.market,
                    symbol=ep.symbol,
                    title=ep.title,
                    side=ep.side,
                    entry_price=ep.entry_price,
                    current_price=ep.current_price,
                    size_usd=ep.size_usd,
                    stop_loss=ep.stop_loss,
                    take_profit=ep.take_profit,
                    pnl_usd=ep.pnl_usd,
                    pnl_pct=ep.pnl_pct,
                    status=PositionStatus.OPEN,
                    opened_at=utc_now_iso(),
                    closed_at=None,
                    expires_at=ep.expires_at,
                )
                await self._db.save_position(imported)
                imported_list.append(imported)
            else:
                updated = existing.model_copy(
                    update={
                        "entry_price": ep.entry_price,
                        "current_price": ep.current_price,
                        "size_usd": ep.size_usd,
                        "pnl_usd": ep.pnl_usd,
                        "pnl_pct": ep.pnl_pct,
                    }
                )
                await self._db.save_position(updated)

        for sym, local_pos in local_by_symbol.items():
            if sym in ext_by_symbol or sym in protected:
                continue
            exit_price = local_pos.current_price
            pnl_usd, pnl_pct = compute_position_pnl(
                local_pos.entry_price, exit_price, local_pos.size_usd, local_pos.side
            )
            closed_at = utc_now_iso()
            closed = local_pos.model_copy(
                update={
                    "current_price": exit_price,
                    "pnl_usd": pnl_usd,
                    "pnl_pct": pnl_pct,
                    "status": PositionStatus.CLOSED,
                    "closed_at": closed_at,
                }
            )
            await self._db.save_position(closed)

            trade = TradeRecord(
                id=new_id("trd"),
                client_order_id=local_pos.client_order_id,
                position_id=local_pos.id,
                market=local_pos.market,
                symbol=local_pos.symbol,
                title=local_pos.title,
                side=local_pos.side,
                action="CLOSE",
                price=exit_price,
                size_usd=local_pos.size_usd,
                pnl_usd=pnl_usd,
                pnl_pct=pnl_pct,
                reason="外部交易所平倉同步",
                executed_at=closed_at,
            )
            await self._db.save_trade(trade)
            closed_list.append((closed, trade))

        return imported_list, closed_list

    async def reconcile(self, is_startup: bool = True) -> list[str]:
        """Run dual-market two-way reconciliation. Returns human-readable warnings."""
        if not is_startup and self._busy_check is not None and self._busy_check():
            return self.last_warnings
        if self._reconcile_lock.locked():
            return self.last_warnings
        async with self._reconcile_lock:
            warnings: list[str] = []
            has_cex_broker = isinstance(self._broker, (LiveBroker, AlpacaBroker))
            has_kalshi = self._kalshi is not None and self._kalshi.can_trade
            if not has_cex_broker and not has_kalshi:
                self.last_warnings = []
                return []

            total_free_cash = 0.0
            cash_sync_ok = True
            snapshot = None
            imported_all: list[Position] = []
            closed_all: list[tuple[Position, TradeRecord]] = []

            if isinstance(self._broker, (LiveBroker, AlpacaBroker)):
                try:
                    snapshot = await self._broker.fetch_exchange_state(self._symbols)
                    total_free_cash += snapshot.free_quote_usd
                except Exception as exc:
                    cash_sync_ok = False
                    msg = f"對帳連線 CEX 失敗：{exc}"
                    logger.warning("Reconcile failed to reach CEX", extra={"error": str(exc)})
                    warnings.append(msg)
                    self.last_warnings = warnings
                    if is_startup:
                        await self._pause_callback(True, "開機對帳失敗熔斷")
                        await self._notifier.send(f"🚨 [對帳失敗熔斷] {msg}，已自動暫停開新倉。")
                    return warnings

            # 1. Backfill any historically closed positions missing CLOSE trades + sync Alpaca
            try:
                await self._db.backfill_missing_close_trades()
            except Exception as exc:
                logger.warning("Close trade backfill skipped", extra={"error": str(exc)})

            if isinstance(self._broker, AlpacaBroker):
                try:
                    alpaca_positions = await self._broker.fetch_open_positions_detail()
                    imp_cex, cls_cex = await self._sync_external_positions(
                        alpaca_positions, MarketType.CEX
                    )
                    imported_all.extend(imp_cex)
                    closed_all.extend(cls_cex)
                    alpaca_sells = await self._broker.fetch_recent_closed_sell_trades(limit=20)
                    for sell_trade in alpaca_sells:
                        await self._db.save_trade(sell_trade)
                except Exception as exc:
                    logger.warning("Alpaca position sync failed", extra={"error": str(exc)})

            # 2. Sync real Kalshi cash + open positions + sell fills (protecting resting orders)
            if has_kalshi and self._kalshi is not None:
                try:
                    kalshi_cash = await self._kalshi.fetch_balance_usd()
                    total_free_cash += kalshi_cash
                    kalshi_positions, resting_tickers, kalshi_sells = await asyncio.gather(
                        self._kalshi.fetch_open_positions_detail(),
                        self._kalshi.fetch_resting_order_tickers(),
                        self._kalshi.fetch_recent_sell_fills(limit=20),
                    )
                    imp_pm, cls_pm = await self._sync_external_positions(
                        kalshi_positions,
                        MarketType.POLYMARKET,
                        protected_symbols=resting_tickers,
                    )
                    imported_all.extend(imp_pm)
                    closed_all.extend(cls_pm)
                    for sell_trade in kalshi_sells:
                        await self._db.save_trade(sell_trade)
                except Exception as exc:
                    cash_sync_ok = False
                    logger.warning("Kalshi balance/position sync failed", extra={"error": str(exc)})

            local_positions = await self._broker.list_open_positions()
            local_cex_positions = [p for p in local_positions if p.market == MarketType.CEX]
            local_client_ids = {p.client_order_id for p in local_cex_positions}

            # 3. Detect orphan open orders on CEX (startup check only)
            if is_startup and snapshot is not None:
                for cid in snapshot.open_order_client_ids:
                    base_cid = cid.removesuffix("_sl").removesuffix("_tp")
                    if base_cid not in local_client_ids:
                        warnings.append(
                            f"發現交易所孤兒掛單（clientOrderId={cid}），本地 SQLite 無對應持倉。"
                        )

                if isinstance(self._broker, LiveBroker):
                    for pos in local_cex_positions:
                        base_asset = pos.symbol.split("/")[0].upper()
                        exchange_qty = snapshot.asset_totals.get(base_asset, 0.0)
                        expected_qty = pos.size_usd / max(pos.entry_price, 1e-8)
                        if exchange_qty < expected_qty * 0.5:
                            warnings.append(
                                f"持倉不同步：SQLite 記錄持有 {pos.symbol}（約 {expected_qty:.5f} {base_asset}），"
                                f"但交易所實際僅有 {exchange_qty:.5f} {base_asset}（可能已觸發交易所原生停損）。"
                            )

            # 4. Sync combined cash balance (only when all active exchanges responded)
            balance_changed = False
            local_balance, _, _ = await self._db.get_account_state()
            if cash_sync_ok:
                total_free_cash = round(total_free_cash, 2)
                if abs(local_balance - total_free_cash) > 0.01:
                    await self._db.update_balance(total_free_cash)
                    local_balance = total_free_cash
                    balance_changed = True
                    logger.info(
                        "Synced combined cash balance from exchanges",
                        extra={"new_balance": total_free_cash},
                    )

            equity = (
                await self._broker.compute_equity()  # type: ignore[attr-defined]
                if hasattr(self._broker, "compute_equity")
                else local_balance
            )
            point = (
                await self._db.record_equity(equity)
                if (is_startup or imported_all or closed_all or balance_changed)
                else None
            )

            # 5. Broadcast external position opens & closes live to dashboard
            for pos in imported_all:
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="ORDER_FILLED",
                        market=pos.market,
                        tag="外部同步",
                        message=f"同步交易所外部開倉：{pos.symbol} ({pos.side.value}) ${pos.size_usd:.0f} @ {pos.entry_price}",
                        node_id=None,
                        status=None,
                        token_cost=0.0,
                        data={
                            "position": pos.model_dump(),
                            "balance": local_balance,
                            "equity": equity,
                            **({"equity_point": point.model_dump()} if point is not None else {}),
                        },
                    ),
                    persist=True,
                )

            for closed, trade in closed_all:
                sign = "+" if closed.pnl_usd >= 0 else ""
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="POSITION_CLOSED",
                        market=closed.market,
                        tag="外部平倉",
                        message=(
                            f"外部交易所平倉同步：{closed.symbol} @ {closed.current_price} "
                            f"({sign}${closed.pnl_usd:.2f} / {sign}{closed.pnl_pct:.1f}%)"
                        ),
                        node_id=None,
                        status=None,
                        token_cost=0.0,
                        data={
                            "position": closed.model_dump(),
                            "trade": trade.model_dump(),
                            "balance": local_balance,
                            "equity": equity,
                            **({"equity_point": point.model_dump()} if point is not None else {}),
                        },
                    ),
                    persist=True,
                )
                if self._reflect_callback is not None:
                    asyncio.create_task(
                        self._reflect_callback(closed, "外部交易所平倉同步"),
                        name=f"reflect-ext-{closed.id}",
                    )

            if balance_changed and not imported_all and not closed_all:
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="SYSTEM_STATUS",
                        market=MarketType.SYSTEM,
                        tag="餘額同步",
                        message=f"雙市場現金餘額同步更新：${local_balance:,.2f}",
                        node_id=None,
                        status=None,
                        token_cost=0.0,
                        data={
                            "balance": local_balance,
                            "equity": equity,
                            **({"equity_point": point.model_dump()} if point is not None else {}),
                        },
                    ),
                    persist=False,
                )

            self.last_warnings = warnings
            if warnings:
                summary = "；".join(warnings)
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="SYSTEM_STATUS",
                        market=MarketType.SYSTEM,
                        tag="對帳告警",
                        message=f"對帳發現異常，已自動暫停開新倉：{summary}",
                        node_id=None,
                        status=None,
                        token_cost=0.0,
                        data={"warnings": warnings},
                    ),
                    persist=True,
                )
                await self._pause_callback(True, "Reconciler 對帳異常")
                await self._notifier.send(
                    f"🚨 [開機對帳告警] {summary}\n已自動啟動 Kill Switch 暫停開新倉。"
                )

            return warnings
