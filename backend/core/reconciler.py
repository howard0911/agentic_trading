"""Startup and reconnect state reconciliation comparing exchange state vs local SQLite."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from adapters.models import FeedEvent, MarketType, new_id, utc_now_iso
from core.alpaca_broker import AlpacaBroker
from core.broker_base import Broker, Reconciler
from core.database import Database
from core.event_bus import EventBus
from core.live_broker import LiveBroker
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
    ) -> None:
        self._db = db
        self._bus = bus
        self._broker = broker
        self._notifier = notifier
        self._symbols = symbols
        self._pause_callback = pause_callback
        self.last_warnings: list[str] = []

    async def reconcile(self) -> list[str]:
        """Run reconciliation. Returns a list of human-readable warnings (empty = clean)."""
        warnings: list[str] = []
        if not isinstance(self._broker, (LiveBroker, AlpacaBroker)):
            self.last_warnings = []
            return []

        try:
            snapshot = await self._broker.fetch_exchange_state(self._symbols)
        except Exception as exc:
            msg = f"開機對帳連線交易所失敗：{exc}"
            logger.error("Reconcile failed to reach exchange", extra={"error": str(exc)})
            warnings.append(msg)
            self.last_warnings = warnings
            await self._pause_callback(True, "開機對帳失敗熔斷")
            await self._notifier.send(f"🚨 [對帳失敗熔斷] {msg}，已自動暫停開新倉。")
            return warnings

        local_positions = await self._broker.list_open_positions()
        local_cex_positions = [p for p in local_positions if p.market == MarketType.CEX]
        local_client_ids = {p.client_order_id for p in local_cex_positions}

        # 1. Detect orphan open orders on exchange not belonging to any tracked SQLite position
        for cid in snapshot.open_order_client_ids:
            base_cid = cid.removesuffix("_sl").removesuffix("_tp")
            if base_cid not in local_client_ids:
                warnings.append(f"發現交易所孤兒掛單（clientOrderId={cid}），本地 SQLite 無對應持倉。")

        # 2. Detect local CEX positions whose base asset is missing on the exchange
        for pos in local_cex_positions:
            base_asset = pos.symbol.split("/")[0].upper()
            exchange_qty = snapshot.asset_totals.get(base_asset, 0.0)
            expected_qty = pos.size_usd / max(pos.entry_price, 1e-8)
            if exchange_qty < expected_qty * 0.5:
                warnings.append(
                    f"持倉不同步：SQLite 記錄持有 {pos.symbol}（約 {expected_qty:.5f} {base_asset}），"
                    f"但交易所實際僅有 {exchange_qty:.5f} {base_asset}（可能已觸發交易所原生停損）。"
                )

        # 3. Sync cash balance from real exchange free USDT/USD if drifted > $1.00
        local_balance, _, _ = await self._db.get_account_state()
        if abs(local_balance - snapshot.free_quote_usd) > 1.0:
            await self._db.update_balance(snapshot.free_quote_usd)
            logger.info(
                "Synced local cash balance from exchange",
                extra={"old_balance": local_balance, "new_balance": snapshot.free_quote_usd},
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
            await self._notifier.send(f"🚨 [開機對帳告警] {summary}\n已自動啟動 Kill Switch 暫停開新倉。")

        return warnings
