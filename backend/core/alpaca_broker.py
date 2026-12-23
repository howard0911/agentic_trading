"""Alpaca Paper/Live Crypto Broker via REST API v2 (US-compliant, zero extra dependencies)."""

from __future__ import annotations

import asyncio
import logging

from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from adapters.kalshi_plugin import KalshiPlugin

from adapters.alpaca_stock_plugin import is_us_stock_symbol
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
from core.broker_base import TestnetResetResult
from core.database import Database
from core.event_bus import EventBus
from core.live_broker import ExchangeSnapshot, ExternalPosition
from core.notifier import TelegramNotifier
from core.paper_broker import PaperBroker

logger = logging.getLogger(__name__)

ALPACA_PAPER_BASE = "https://paper-api.alpaca.markets/v2"
ALPACA_LIVE_BASE = "https://api.alpaca.markets/v2"


def to_alpaca_crypto_symbol(symbol: str) -> str:
    """Convert CEX spot pair (e.g. BTC/USDT) into Alpaca crypto pair (BTC/USD)."""
    clean = symbol.strip().upper()
    if clean.endswith("/USDT"):
        return clean[:-1]
    if "/" not in clean and clean.endswith("USDT"):
        return f"{clean[:-4]}/USD"
    return clean


def to_alpaca_position_symbol(symbol: str) -> str:
    """Convert pair (BTC/USDT or BTC/USD) into Alpaca position path symbol (BTCUSD)."""
    return to_alpaca_crypto_symbol(symbol).replace("/", "")


def build_alpaca_stock_order_payload(
    alpaca_sym: str,
    shares: int,
    side: TradeSide,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    client_order_id: str,
    use_bracket: bool,
) -> dict[str, object]:
    """Build an Alpaca US equity/ETF market order payload, with native GTC bracket SL/TP when valid."""
    order_side = "sell" if side == TradeSide.SELL else "buy"
    base_payload: dict[str, object] = {
        "symbol": alpaca_sym,
        "qty": str(max(1, shares)),
        "side": order_side,
        "type": "market",
        "time_in_force": "day",
        "client_order_id": client_order_id[:48],
    }
    if not use_bracket or entry_price <= 0 or stop_loss <= 0 or take_profit <= 0:
        return base_payload

    entry_r = round(entry_price, 2)
    sl_r = round(stop_loss, 2)
    tp_r = round(take_profit, 2)
    is_valid_long = side != TradeSide.SELL and sl_r <= round(entry_r - 0.02, 2) and tp_r >= round(entry_r + 0.02, 2)
    is_valid_short = side == TradeSide.SELL and tp_r <= round(entry_r - 0.02, 2) and sl_r >= round(entry_r + 0.02, 2)
    if not (is_valid_long or is_valid_short):
        return base_payload

    return {
        **base_payload,
        "time_in_force": "gtc",
        "order_class": "bracket",
        "take_profit": {"limit_price": f"{tp_r:.2f}"},
        "stop_loss": {"stop_price": f"{sl_r:.2f}"},
    }


class AlpacaBroker(PaperBroker):
    """Real Alpaca Paper/Live execution broker supporting 24/7 US crypto spot orders."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        notifier: TelegramNotifier,
        trading_mode: TradingMode,
        api_key: str,
        api_secret: str,
        live_trading_confirm: str,
        kalshi: KalshiPlugin | None = None,
    ) -> None:
        super().__init__(db, bus, kalshi=kalshi)
        if trading_mode == TradingMode.LIVE and live_trading_confirm.strip().upper() != "YES":
            raise RuntimeError(
                "Safety lock: Alpaca TRADING_MODE=live requires LIVE_TRADING_CONFIRM=YES in backend/.env."
            )
        if not api_key.strip() or not api_secret.strip():
            raise RuntimeError(
                "BROKER_PROVIDER=alpaca requires ALPACA_API_KEY and ALPACA_API_SECRET in backend/.env."
            )

        self._notifier = notifier
        self._trading_mode = trading_mode
        self._is_live = trading_mode == TradingMode.LIVE
        self._base_url = ALPACA_LIVE_BASE if self._is_live else ALPACA_PAPER_BASE
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=15.0,
            headers={
                "APCA-API-KEY-ID": api_key.strip(),
                "APCA-API-SECRET-KEY": api_secret.strip(),
                "Accept": "application/json",
            },
        )
        self._shorting_enabled: bool | None = None

    @property
    def broker_label(self) -> str:
        return "alpaca-live" if self._is_live else "alpaca-paper"

    async def is_shorting_enabled(self) -> bool:
        """Query and cache whether this Alpaca account allows direct equity short selling."""
        if self._shorting_enabled is not None:
            return self._shorting_enabled
        try:
            resp = await self._client.get("/account")
            if resp.status_code == 200:
                self._shorting_enabled = bool(resp.json().get("shorting_enabled", False))
                return self._shorting_enabled
        except Exception:
            pass
        return False

    async def close(self) -> None:
        """Close the underlying Alpaca HTTP client cleanly."""
        await self._client.aclose()

    async def _poll_order_fill(self, order_id: str, fallback_price: float) -> tuple[float, float | None]:
        """Poll Alpaca order briefly for filled_avg_price and filled_qty."""
        for _ in range(10):
            resp = await self._client.get(f"/orders/{order_id}")
            if resp.status_code == 200:
                data = resp.json()
                status = str(data.get("status") or "").lower()
                avg_raw = data.get("filled_avg_price")
                qty_raw = data.get("filled_qty")
                if status == "filled" and avg_raw:
                    return float(avg_raw), float(qty_raw) if qty_raw else None
                if status in ("canceled", "expired", "rejected"):
                    raise RuntimeError(f"Alpaca order {order_id} ended with status={status}")
            await asyncio.sleep(0.5)
        return fallback_price, None

    async def place_order(self, order: OrderRequest) -> Position:
        """Execute a real Alpaca crypto market buy order (Polymarket stays in paper ledger)."""
        existing = await self._db.get_position_by_client_order_id(order.client_order_id)
        if existing is not None:
            return existing

        # Keep Polymarket in local paper ledger while CEX executes on Alpaca
        if order.market == MarketType.POLYMARKET:
            return await super().place_order(order)

        is_stock = is_us_stock_symbol(order.symbol)
        alpaca_sym = order.symbol.strip().upper() if is_stock else to_alpaca_crypto_symbol(order.symbol)
        order_side = "sell" if order.side == TradeSide.SELL else "buy"
        if order_side == "sell" and not is_stock:
            raise RuntimeError("Alpaca Crypto Spot does not support shorting; only US stocks support SELL short.")

        if is_stock:
            shares = max(1, int(order.size_usd / max(order.entry_price, 0.01)))
            order_payload = build_alpaca_stock_order_payload(
                alpaca_sym=alpaca_sym,
                shares=shares,
                side=order.side,
                entry_price=order.entry_price,
                stop_loss=order.stop_loss,
                take_profit=order.take_profit,
                client_order_id=order.client_order_id,
                use_bracket=True,
            )
        else:
            order_payload = {
                "symbol": alpaca_sym,
                "notional": f"{order.size_usd:.2f}",
                "side": order_side,
                "type": "market",
                "time_in_force": "gtc",
                "client_order_id": order.client_order_id[:48],
            }

        resp = await self._client.post("/orders", json=order_payload)
        if resp.status_code == 422 and is_stock and order_payload.get("order_class") == "bracket":
            logger.warning(
                "Alpaca bracket order rejected (HTTP 422); retrying as simple market order",
                extra={"symbol": alpaca_sym, "detail": resp.text[:200]},
            )
            fallback_cid = f"{order.client_order_id[:43]}_mkt"
            fallback_payload = build_alpaca_stock_order_payload(
                alpaca_sym=alpaca_sym,
                shares=shares,
                side=order.side,
                entry_price=order.entry_price,
                stop_loss=order.stop_loss,
                take_profit=order.take_profit,
                client_order_id=fallback_cid,
                use_bracket=False,
            )
            resp = await self._client.post("/orders", json=fallback_payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Alpaca order rejected HTTP {resp.status_code}: {resp.text[:240]}")

        created = resp.json()
        order_id = str(created.get("id") or "")
        fill_price, _ = (
            await self._poll_order_fill(order_id, order.entry_price)
            if order_id
            else (order.entry_price, None)
        )

        # Sync cash balance from Alpaca account (fallback to local deduction on transient error)
        try:
            acct_resp = await self._client.get("/account")
            if acct_resp.status_code == 200:
                new_balance = round(float(acct_resp.json().get("cash") or 0.0), 2)
            else:
                balance, _, _ = await self._db.get_account_state()
                new_balance = round(max(0.0, balance - order.size_usd), 2)
        except Exception:
            balance, _, _ = await self._db.get_account_state()
            new_balance = round(max(0.0, balance - order.size_usd), 2)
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
        # Remove any ghost sync_* row that a background reconcile may have inserted mid-fill
        for open_pos in await self._db.list_open_positions():
            if (
                open_pos.market == order.market
                and open_pos.symbol == order.symbol
                and open_pos.client_order_id.startswith("sync_")
            ):
                await self._db.delete_position(open_pos.id)

        await self._db.save_position(position)

        tag = "Alpaca 實盤" if self._is_live else "Alpaca 模擬盤"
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
            size_usd=order.size_usd,
            pnl_usd=None,
            pnl_pct=None,
            reason=f"[{tag} · {alpaca_sym}] {order.reason}",
            executed_at=position.opened_at,
        )
        await self._db.save_trade(trade)

        equity = await self.compute_equity()
        point = await self._db.record_equity(equity)
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="ORDER_FILLED",
                market=order.market,
                tag=tag,
                message=(
                    f"{tag}真實成交 {alpaca_sym} ({order.side.value}) "
                    f"${order.size_usd:.2f} @ ${fill_price:,.2f}"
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

    async def _cancel_open_orders_for_symbol(self, alpaca_sym: str) -> int:
        """Cancel open bracket SL/TP child orders for a symbol so close_position is never qty-locked."""
        resp = await self._client.get(
            "/orders",
            params={"status": "open", "symbols": alpaca_sym, "limit": "50"},
        )
        if resp.status_code != 200:
            return 0
        items = resp.json()
        if not isinstance(items, list):
            return 0
        canceled = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            oid = str(item.get("id") or "")
            if not oid:
                continue
            del_resp = await self._client.delete(f"/orders/{oid}")
            if del_resp.status_code in (200, 204):
                canceled += 1
        return canceled

    async def close_position(
        self,
        position_id: str,
        exit_price: float,
        reason: str,
    ) -> Position:
        """Cancel any open bracket legs, close the Alpaca position, and record PnL."""
        pos = await self._db.get_position(position_id)
        if pos is None:
            raise KeyError(f"Position not found: {position_id}")
        if pos.status == PositionStatus.CLOSED:
            return pos

        real_exit_price = exit_price
        if pos.market == MarketType.CEX:
            is_stock = is_us_stock_symbol(pos.symbol)
            pos_sym = (
                pos.symbol.strip().upper()
                if is_stock
                else to_alpaca_position_symbol(pos.symbol)
            )
            if is_stock:
                await self._cancel_open_orders_for_symbol(pos_sym)
            resp = await self._client.delete(f"/positions/{pos_sym}")
            if resp.status_code in (200, 201):
                close_order = resp.json()
                close_id = str(close_order.get("id") or "")
                if close_id:
                    real_exit_price, _ = await self._poll_order_fill(close_id, exit_price)
            elif resp.status_code != 404:
                raise RuntimeError(
                    f"Alpaca close_position failed HTTP {resp.status_code}: {resp.text[:240]}"
                )

        return await super().close_position(position_id, real_exit_price, reason)

    async def reset_testnet_account(self) -> TestnetResetResult:
        """Cancel all orders & close all crypto/stock (long & short) positions on Alpaca Paper."""
        if self._trading_mode != TradingMode.TESTNET:
            raise RuntimeError(
                "Safety lock: reset_testnet_account is strictly forbidden outside TESTNET."
            )

        canceled_orders = 0
        cancel_resp = await self._client.delete("/orders")
        if cancel_resp.status_code in (200, 207) and cancel_resp.text.strip():
            items = cancel_resp.json()
            if isinstance(items, list):
                canceled_orders = len(items)

        resp = await self._client.delete("/positions", params={"cancel_orders": "true"})
        if resp.status_code not in (200, 204, 207):
            raise RuntimeError(
                f"Alpaca liquidate all failed HTTP {resp.status_code}: {resp.text[:240]}"
            )
        closed_items = resp.json() if resp.status_code != 204 and resp.text.strip() else []
        closed_count = len(closed_items) if isinstance(closed_items, list) else 0
        await asyncio.sleep(1.2)

        # Handle after-hours US equities/inverse-ETFs (long or short) via extended_hours limit orders
        rem_resp = await self._client.get("/positions")
        if rem_resp.status_code == 200:
            remaining = rem_resp.json()
            equity_remaining = [
                p for p in remaining if isinstance(p, dict) and str(p.get("asset_class") or "").lower() == "us_equity"
            ]
            if equity_remaining:
                await self._client.delete("/orders")
                for pos in equity_remaining:
                    sym = str(pos.get("symbol") or "").strip().upper()
                    raw_qty = float(pos.get("qty") or 0.0)
                    whole_qty = int(abs(raw_qty))
                    cur_price = float(pos.get("current_price") or pos.get("avg_entry_price") or 0.0)
                    if not sym or whole_qty < 1 or cur_price <= 0:
                        continue
                    is_short = raw_qty < 0 or str(pos.get("side") or "").lower() == "short"
                    ext_side = "buy" if is_short else "sell"
                    limit_p = round(cur_price * (1.015 if is_short else 0.985), 2)
                    ext_resp = await self._client.post(
                        "/orders",
                        json={
                            "symbol": sym,
                            "qty": str(whole_qty),
                            "side": ext_side,
                            "type": "limit",
                            "limit_price": f"{limit_p:.2f}",
                            "time_in_force": "day",
                            "extended_hours": True,
                        },
                    )
                    if ext_resp.status_code in (200, 201):
                        closed_count += 1
                await asyncio.sleep(1.2)

        acct_resp = await self._client.get("/account")
        acct_resp.raise_for_status()
        acct = acct_resp.json()
        fresh_cash = round(float(acct.get("cash") or 0.0), 2)
        fresh_equity = round(float(acct.get("equity") or fresh_cash), 2)
        return TestnetResetResult(
            closed_positions=closed_count,
            canceled_orders=canceled_orders,
            cash_usd=fresh_cash,
            equity_usd=fresh_equity,
        )

    async def liquidate_all_testnet_positions(self) -> tuple[int, float]:
        """Backwards-compatible wrapper around reset_testnet_account()."""
        res = await self.reset_testnet_account()
        return res.closed_positions, res.cash_usd

    async def fetch_open_positions_detail(self) -> list[ExternalPosition]:
        """Fetch real open Alpaca crypto positions formatted for local SQLite sync."""
        resp = await self._client.get("/positions")
        if resp.status_code != 200:
            return []
        result: list[ExternalPosition] = []
        for item in resp.json():
            raw_qty = float(item.get("qty") or 0.0)
            qty = abs(raw_qty)
            if qty <= 1e-8:
                continue
            raw_sym = str(item.get("symbol") or "").upper()
            asset_class = str(item.get("asset_class") or "").lower()
            is_equity = asset_class == "us_equity"
            if is_equity:
                unified_sym = raw_sym
                unit_label = "股"
            else:
                base = raw_sym.removesuffix("USD").removesuffix("USDT").replace("/", "")
                if not base:
                    continue
                unified_sym = f"{base}/USDT"
                unit_label = base

            is_short = raw_qty < 0 or str(item.get("side") or "").lower() == "short"
            pos_side = TradeSide.SELL if is_short else TradeSide.BUY
            entry_price = float(item.get("avg_entry_price") or 0.0)
            current_price = float(item.get("current_price") or entry_price)
            if entry_price <= 0:
                continue
            cost_basis = abs(float(item.get("cost_basis") or (entry_price * qty)))
            pnl_usd = float(item.get("unrealized_pl") or 0.0)
            pnl_pct = float(item.get("unrealized_plpc") or 0.0) * 100.0
            stop_loss = round(entry_price * (1.03 if is_short else 0.97), 4)
            take_profit = round(entry_price * (0.95 if is_short else 1.05), 4)
            result.append(
                ExternalPosition(
                    market=MarketType.CEX,
                    symbol=unified_sym,
                    title=f"Alpaca 同步{'空單' if is_short else '持倉'} {unified_sym} ({qty:g} {unit_label})",
                    side=pos_side,
                    entry_price=round(entry_price, 4),
                    current_price=round(current_price, 4),
                    size_usd=round(cost_basis, 2),
                    pnl_usd=round(pnl_usd, 2),
                    pnl_pct=round(pnl_pct, 2),
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    expires_at=None,
                )
            )
        return result

    async def fetch_recent_closed_sell_trades(self, limit: int = 20) -> list[TradeRecord]:
        """Fetch recent filled Alpaca sell orders as idempotent CLOSE TradeRecords."""
        resp = await self._client.get(
            "/orders",
            params={"status": "closed", "limit": str(limit), "direction": "desc"},
        )
        if resp.status_code != 200:
            return []
        result: list[TradeRecord] = []
        for item in resp.json():
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "").lower() != "filled":
                continue
            if str(item.get("side") or "").lower() != "sell":
                continue
            order_id = str(item.get("id") or "").strip()
            raw_sym = str(item.get("symbol") or "").upper()
            base = raw_sym.removesuffix("USD").removesuffix("USDT").replace("/", "")
            if not order_id or not base:
                continue
            fill_price = float(item.get("filled_avg_price") or 0.0)
            fill_qty = float(item.get("filled_qty") or 0.0)
            if fill_price <= 0 or fill_qty <= 0:
                continue
            unified_sym = f"{base}/USDT"
            size_usd = round(fill_price * fill_qty, 2)
            filled_at = str(item.get("filled_at") or item.get("updated_at") or utc_now_iso())
            result.append(
                TradeRecord(
                    id=f"trd_alpaca_{order_id}",
                    client_order_id=str(item.get("client_order_id") or f"alpaca_{order_id[:12]}"),
                    position_id=f"ext_alpaca_{order_id[:12]}",
                    market=MarketType.CEX,
                    symbol=unified_sym,
                    title=f"Alpaca 外部賣出平倉 {unified_sym} ({fill_qty:.4f} {base})",
                    side=TradeSide.SELL,
                    action="CLOSE",
                    price=round(fill_price, 4),
                    size_usd=size_usd,
                    pnl_usd=None,
                    pnl_pct=None,
                    reason="Alpaca 交易所賣出平倉同步",
                    executed_at=filled_at,
                )
            )
        return result

    async def fetch_exchange_state(self, symbols: list[str]) -> ExchangeSnapshot:
        """Fetch real Alpaca cash, crypto positions, and open orders for reconciliation."""
        acct_resp = await self._client.get("/account")
        acct_resp.raise_for_status()
        acct = acct_resp.json()
        free_cash = round(float(acct.get("cash") or 0.0), 2)

        asset_totals: dict[str, float] = {"USD": free_cash, "USDT": free_cash}
        pos_resp = await self._client.get("/positions")
        if pos_resp.status_code == 200:
            for item in pos_resp.json():
                sym = str(item.get("symbol") or "").upper()
                qty = float(item.get("qty") or 0.0)
                if qty > 1e-8:
                    base = sym.removesuffix("USD").removesuffix("USDT").replace("/", "")
                    asset_totals[base] = qty

        open_client_ids: list[str] = []
        open_symbols: list[str] = []
        ord_resp = await self._client.get("/orders", params={"status": "open"})
        if ord_resp.status_code == 200:
            for item in ord_resp.json():
                cid = str(item.get("client_order_id") or item.get("id") or "")
                if cid:
                    open_client_ids.append(cid)
                open_symbols.append(str(item.get("symbol") or ""))

        return ExchangeSnapshot(
            free_quote_usd=free_cash,
            asset_totals=asset_totals,
            open_order_client_ids=open_client_ids,
            open_order_symbols=open_symbols,
        )
