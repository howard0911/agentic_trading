"""Abstract Broker and Reconciler interfaces shared by PaperBroker and future LiveBroker."""

from __future__ import annotations

from abc import ABC, abstractmethod

from adapters.models import OrderRequest, Position


class Broker(ABC):
    """Execution boundary supporting idempotent orders and live price marking."""

    @abstractmethod
    async def place_order(self, order: OrderRequest) -> Position:
        """Execute an order idempotently using order.client_order_id."""

    @abstractmethod
    async def close_position(
        self,
        position_id: str,
        exit_price: float,
        reason: str,
    ) -> Position:
        """Close an open position and realize PnL."""

    @abstractmethod
    async def list_open_positions(self) -> list[Position]:
        """Return all currently open positions."""


class Reconciler(ABC):
    """Startup and reconnect state reconciliation boundary for 24/7 live trading."""

    @abstractmethod
    async def reconcile(self) -> list[str]:
        """Compare external exchange state against local SQLite and return warnings."""
