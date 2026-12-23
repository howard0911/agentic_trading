"""Startup and reconnect state reconciliation comparing exchange state vs local SQLite."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from adapters.kalshi_plugin import KalshiPlugin
from adapters.models import (
    FeedEvent,
    MarketType,
    Position,
    PositionStatus,
    new_id,
    utc_now_iso,
)
from core.alpaca_broker import AlpacaBroker
from core.broker_base import Broker, Reconciler
from core.database import Database
from core.event_bus import EventBus
from core.live_broker import ExternalPosition, LiveBroker
from core.notifier import TelegramNotifier

logger = logging.getLogger(__name__)


class ExchangeReconciler(Reconciler):
    """Compares real exchange balances/orders against SQLite; pauses engine on anomalies."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        broker: Broker,
        notifier: TelegramNotifier,
        symbols: list[str],
        pause_callback: Callable[[bool, str], Awaitable[None]],
        kalshi: KalshiPlugin | None = None,
    ) -> None:
        self._db = db
        self._bus = bus
        self._broker = broker
        self._notifier = notifier
        self._symbols = symbols
        self._pause_callback = pause_callback
        self._kalshi = kalshi
        self.last_warnings: list[str] = []

    async def _sync_external_positions(
        self,
        external_positions: list[ExternalPosition],
        market_filter: MarketType,
    ) -> int:
        """Import missing real positions, refresh live PnL, and close vanished ones."""
        local_open = [
            p for p in await self._broker.list_open_positions() if p.market == market_filter
        ]
        local_by_symbol = {p.symbol: p for p in local_open}
        ext_by_symbol = {ep.symbol: ep for ep in external_positions}
        synced_count = 0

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
                synced_count += 1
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
            if sym not in ext_by_symbol:
                closed = local_pos.model_copy(
                    update={"status": PositionStatus.CLOSED, "closed_at": utc_now_iso()}
                )
                await self._db.save_position(closed)

        return synced_count

    async def reconcile(self) -> list[str]:
        """Run dual-market reconciliation. Returns human-readable warnings (empty = clean)."""
        warnings: list[str] = []
        has_cex_broker = isinstance(self._broker, (LiveBroker, AlpacaBroker))
        has_kalshi = self._kalshi is not None and self._kalshi.can_trade
        if not has_cex_broker and not has_kalshi:
            self.last_warnings = []
            return []

        total_free_cash = 0.0
        snapshot = None

        if isinstance(self._broker, (LiveBroker, AlpacaBroker)):
            try:
                snapshot = await self._broker.fetch_exchange_state(self._symbols)
                total_free_cash += snapshot.free_quote_usd
            except Exception as exc:
                msg = f"開機對帳連線 CEX 失敗：{exc}"
                logger.error("Reconcile failed to reach CEX", extra={"error": str(exc)})
                warnings.append(msg)
                self.last_warnings = warnings
                await self._pause_callback(True, "開機對帳失敗熔斷")
                await self._notifier.send(f"🚨 [對帳失敗熔斷] {msg}，已自動暫停開新倉。")
                return warnings

        # 1. Sync real open positions from Alpaca (if active)
        if isinstance(self._broker, AlpacaBroker):
            try:
                alpaca_positions = await self._broker.fetch_open_positions_detail()
                imported_cex = await self._sync_external_positions(alpaca_positions, MarketType.CEX)
                if imported_cex > 0:
                    logger.info("Imported existing Alpaca positions", extra={"count": imported_cex})
            except Exception as exc:
                logger.warning("Alpaca position sync failed", extra={"error": str(exc)})

        # 2. Sync real Kalshi cash + open binary positions (if active)
        if has_kalshi and self._kalshi is not None:
            try:
                kalshi_cash = await self._kalshi.fetch_balance_usd()
                total_free_cash += kalshi_cash
                kalshi_positions = await self._kalshi.fetch_open_positions_detail()
                imported_pm = await self._sync_external_positions(kalshi_positions, MarketType.POLYMARKET)
                if imported_pm > 0:
                    logger.info("Imported existing Kalshi positions", extra={"count": imported_pm})
            except Exception as exc:
                logger.warning("Kalshi balance/position sync failed", extra={"error": str(exc)})

        local_positions = await self._broker.list_open_positions()
        local_cex_positions = [p for p in local_positions if p.market == MarketType.CEX]
        local_client_ids = {p.client_order_id for p in local_cex_positions}

        # 3. Detect orphan open orders on CEX not belonging to any tracked SQLite position
        if snapshot is not None:
            for cid in snapshot.open_order_client_ids:
                base_cid = cid.removesuffix("_sl").removesuffix("_tp")
                if base_cid not in local_client_ids:
                    warnings.append(f"發現交易所孤兒掛單（clientOrderId={cid}），本地 SQLite 無對應持倉。")

            # 4. For CCXT LiveBroker, detect local CEX positions missing on exchange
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

        # 5. Sync combined cash balance (Alpaca + Kalshi) and record fresh equity point
        total_free_cash = round(total_free_cash, 2)
        local_balance, _, _ = await self._db.get_account_state()
        if abs(local_balance - total_free_cash) > 0.01:
            await self._db.update_balance(total_free_cash)
            logger.info(
                "Synced combined cash balance from exchanges",
                extra={"old_balance": local_balance, "new_balance": total_free_cash},
            )
        if hasattr(self._broker, "compute_equity"):
            equity = await self._broker.compute_equity()  # type: ignore[attr-defined]
            await self._db.record_equity(equity)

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
            await self._notifier.send(f"🚨 [開機對帳告警] {summary}\n已自動啟動 Kill Switch 暫停開新倉。")

        return warnings
