"""Live/Testnet Broker with idempotent clientOrderId and immediate native CEX hard stop-loss."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import ccxt.async_support as ccxt_async

from adapters.models import (
    FeedEvent,
    MarketType,
    NodeStatus,
    OrderRequest,
    Position,
    PositionStatus,
    TradeRecord,
    TradeSide,
    TradingMode,
    new_id,
    utc_now_iso,
)
from core.database import Database
from core.event_bus import EventBus
from core.notifier import TelegramNotifier
from core.paper_broker import PaperBroker

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExchangeSnapshot:
    """Real exchange balances and open orders returned for startup/reconnect reconciliation."""

    free_quote_usd: float
    asset_totals: dict[str, float]
    open_order_client_ids: list[str]
    open_order_symbols: list[str]


@dataclass(frozen=True)
class ExternalPosition:
    """Real open position fetched from Alpaca or Kalshi for startup sync."""

    market: MarketType
    symbol: str
    title: str
    side: TradeSide
    entry_price: float
    current_price: float
    size_usd: float
    pnl_usd: float
    pnl_pct: float
    stop_loss: float
    take_profit: float
    expires_at: str | None


class LiveBroker(PaperBroker):
    """Real CEX Testnet/Live execution broker enforcing native hard stop-loss orders."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        notifier: TelegramNotifier,
        trading_mode: TradingMode,
        exchange_id: str,
        api_key: str,
        api_secret: str,
        live_trading_confirm: str,
        polymarket_live_enabled: bool,
        polymarket_private_key: str,
    ) -> None:
        super().__init__(db, bus)
        if trading_mode == TradingMode.PAPER:
            raise ValueError("LiveBroker cannot be instantiated in paper mode; use PaperBroker.")
        if trading_mode == TradingMode.LIVE and live_trading_confirm.strip().upper() != "YES":
            raise RuntimeError(
                "Safety lock: TRADING_MODE=live requires LIVE_TRADING_CONFIRM=YES in backend/.env."
            )
        if not api_key.strip() or not api_secret.strip():
            raise RuntimeError(
                f"TRADING_MODE={trading_mode.value} requires CEX_API_KEY and CEX_API_SECRET in backend/.env."
            )

        exchange_cls = getattr(ccxt_async, exchange_id.strip().lower(), None)
        if exchange_cls is None:
            raise ValueError(f"Unsupported CCXT exchange id: {exchange_id}")

        self._notifier = notifier
        self._trading_mode = trading_mode
        self._exchange_id = exchange_id.strip().lower()
        self._polymarket_live_enabled = polymarket_live_enabled
        self._polymarket_private_key = polymarket_private_key.strip()
        self._exchange: ccxt_async.Exchange = exchange_cls(
            {
                "apiKey": api_key.strip(),
                "secret": api_secret.strip(),
                "enableRateLimit": True,
                "timeout": 15000,
                "options": {"defaultType": "spot"},
            }
        )
        if trading_mode == TradingMode.TESTNET:
            self._exchange.set_sandbox_mode(True)
        self._markets_loaded = False

    async def close(self) -> None:
        """Close the underlying authenticated CCXT session."""
        await self._exchange.close()

    async def _ensure_markets(self) -> None:
        if not self._markets_loaded:
            await self._exchange.load_markets()
            self._markets_loaded = True

    async def place_order(self, order: OrderRequest) -> Position:
        """Place a real CEX spot order with clientOrderId and immediate native hard Stop-Loss."""
        existing = await self._db.get_position_by_client_order_id(order.client_order_id)
        if existing is not None:
            return existing

        if order.market == MarketType.POLYMARKET:
            if not self._polymarket_live_enabled:
                raise RuntimeError(
                    "Polymarket live trading is locked (POLYMARKET_LIVE_ENABLED=false). "
                    "Keep Polymarket in Paper Mode or enable explicitly after compliance check."
                )
            if not self._polymarket_private_key:
                raise RuntimeError(
                    "POLYMARKET_LIVE_ENABLED=true requires a dedicated POLYMARKET_PRIVATE_KEY in backend/.env."
                )
            raise RuntimeError(
                "Polymarket on-chain CLOB signing requires py-clob-client wallet setup before live orders."
            )

        await self._ensure_markets()
        raw_qty = order.size_usd / order.entry_price
        qty = float(self._exchange.amount_to_precision(order.symbol, raw_qty))
        if qty <= 0:
            raise ValueError(f"Computed order quantity must be positive, got {qty} for {order.symbol}")

        # 1. Execute idempotent entry market order
        entry_resp = await self._exchange.create_order(
            symbol=order.symbol,
            type="market",
            side="buy",
            amount=qty,
            price=None,
            params={"newClientOrderId": order.client_order_id},
        )
        fill_price = float(entry_resp.get("average") or entry_resp.get("price") or order.entry_price)
        filled_qty = float(entry_resp.get("filled") or qty)
        if filled_qty <= 0:
            raise RuntimeError(f"Exchange returned zero fill for {order.symbol}: {entry_resp}")

        # 2. Immediately attach exchange-native hard Stop-Loss order
        sl_trigger = float(self._exchange.price_to_precision(order.symbol, order.stop_loss))
        sl_limit = float(self._exchange.price_to_precision(order.symbol, order.stop_loss * 0.995))
        sl_client_id = f"{order.client_order_id}_sl"
        try:
            await self._exchange.create_order(
                symbol=order.symbol,
                type="stop_loss_limit",
                side="sell",
                amount=filled_qty,
                price=sl_limit,
                params={
                    "stopPrice": sl_trigger,
                    "newClientOrderId": sl_client_id,
                    "timeInForce": "GTC",
                },
            )
        except Exception as sl_exc:
            logger.error(
                "Native stop-loss placement failed; executing emergency market unwind",
                extra={"symbol": order.symbol, "client_order_id": order.client_order_id, "error": str(sl_exc)},
            )
            try:
                await self._exchange.create_order(
                    symbol=order.symbol,
                    type="market",
                    side="sell",
                    amount=filled_qty,
                    price=None,
                    params={"newClientOrderId": f"{order.client_order_id}_unwind"},
                )
                unwind_note = "已立即市價平倉保護本金。"
            except Exception as unwind_exc:
                unwind_note = f"緊急平倉亦失敗（{unwind_exc}），請立刻手動登入交易所處理！"
            await self._notifier.send(
                f"🚨 [實盤緊急告警] {order.symbol} 成交後掛交易所原生停損失敗：{sl_exc}。{unwind_note}"
            )
            raise RuntimeError(f"Native stop-loss failed for {order.symbol}: {sl_exc}") from sl_exc

        # 3. Persist position and trade fill in SQLite
        balance, _, _ = await self._db.get_account_state()
        spent_usd = round(fill_price * filled_qty, 2)
        new_balance = round(max(0.0, balance - spent_usd), 2)
        await self._db.update_balance(new_balance)

        position = Position(
            id=new_id("pos"),
            client_order_id=order.client_order_id,
            market=order.market,
            symbol=order.symbol,
            title=order.title,
            side=order.side,
            entry_price=fill_price,
            current_price=fill_price,
            size_usd=spent_usd,
            stop_loss=sl_trigger,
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
            price=fill_price,
            size_usd=spent_usd,
            pnl_usd=None,
            pnl_pct=None,
            reason=f"[{self._trading_mode.value.upper()} + 原生停損 {sl_trigger}] {order.reason}",
            executed_at=position.opened_at,
        )
        await self._db.save_trade(trade)

        equity = await self.compute_equity()
        point = await self._db.record_equity(equity)
        mode_tag = "CEX Testnet" if self._trading_mode == TradingMode.TESTNET else "CEX 實盤"
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="ORDER_FILLED",
                market=order.market,
                tag=mode_tag,
                message=(
                    f"{mode_tag}成交 {order.symbol} ({order.side.value}) "
                    f"${spent_usd:.2f} @ {fill_price}（已掛原生硬停損 {sl_trigger}）"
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
        """Cancel protective orders on exchange, market-sell open CEX qty, and record close."""
        pos = await self._db.get_position(position_id)
        if pos is None:
            raise KeyError(f"Position not found: {position_id}")
        if pos.status == PositionStatus.CLOSED:
            return pos

        real_exit_price = exit_price
        if pos.market == MarketType.CEX:
            await self._ensure_markets()
            try:
                open_orders = await self._exchange.fetch_open_orders(pos.symbol)
                for ord_item in open_orders:
                    ord_id = str(ord_item.get("id") or "")
                    if ord_id:
                        await self._exchange.cancel_order(ord_id, pos.symbol)
            except Exception as exc:
                logger.warning("Cancel open protective orders failed", extra={"symbol": pos.symbol, "error": str(exc)})

            qty = float(self._exchange.amount_to_precision(pos.symbol, pos.size_usd / pos.entry_price))
            if qty > 0:
                sell_resp = await self._exchange.create_order(
                    symbol=pos.symbol,
                    type="market",
                    side="sell",
                    amount=qty,
                    price=None,
                    params={"newClientOrderId": f"{pos.client_order_id}_close"},
                )
                real_exit_price = float(
                    sell_resp.get("average") or sell_resp.get("price") or exit_price
                )

        return await super().close_position(position_id, real_exit_price, reason)

    async def fetch_exchange_state(self, symbols: list[str]) -> ExchangeSnapshot:
        """Fetch live exchange balances and open orders for startup/reconnect reconciliation."""
        await self._ensure_markets()
        balance_raw = await self._exchange.fetch_balance()
        free_map = balance_raw.get("free") or {}
        total_map = balance_raw.get("total") or {}

        free_quote = float(free_map.get("USDT") or free_map.get("USD") or 0.0)
        asset_totals: dict[str, float] = {}
        for asset, val in total_map.items():
            try:
                num = float(val or 0.0)
            except (TypeError, ValueError):
                continue
            if num > 1e-8:
                asset_totals[str(asset).upper()] = num

        open_client_ids: list[str] = []
        open_symbols: list[str] = []
        for sym in symbols:
            try:
                orders = await self._exchange.fetch_open_orders(sym)
                for ord_item in orders:
                    cid = str(
                        ord_item.get("clientOrderId")
                        or (ord_item.get("info") or {}).get("clientOrderId")
                        or ord_item.get("id")
                        or ""
                    )
                    if cid:
                        open_client_ids.append(cid)
                    open_symbols.append(sym)
            except Exception as exc:
                logger.warning("Fetch open orders failed during reconcile", extra={"symbol": sym, "error": str(exc)})

        return ExchangeSnapshot(
            free_quote_usd=round(free_quote, 2),
            asset_totals=asset_totals,
            open_order_client_ids=open_client_ids,
            open_order_symbols=open_symbols,
        )
