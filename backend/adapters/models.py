"""Strict Pydantic domain models shared across backend, SQLite, and frontend WS/REST."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    """Return a short prefixed unique identifier."""
    return f"{prefix}_{uuid4().hex[:10]}"


class TradingMode(str, Enum):
    PAPER = "paper"
    TESTNET = "testnet"
    LIVE = "live"


class ExecutionMode(str, Enum):
    TICKET = "ticket"
    AUTO = "auto"


class MarketType(str, Enum):
    CEX = "cex"
    POLYMARKET = "polymarket"
    SYSTEM = "system"


class TradeSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    YES = "YES"
    NO = "NO"


class NodeStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    PASSED = "passed"
    BLOCKED = "blocked"


class TicketStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class PositionStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"


PipelineNodeId = Literal[
    "trigger",
    "cex_analyst",
    "pm_analyst",
    "bull",
    "bear",
    "chief",
    "risk",
    "gate",
]


class OrderRequest(BaseModel):
    """Idempotent order request passed to any Broker implementation."""

    client_order_id: str
    market: MarketType
    symbol: str
    title: str
    side: TradeSide
    entry_price: float
    size_usd: float
    stop_loss: float
    take_profit: float
    reason: str
    expires_at: str | None = None


class Position(BaseModel):
    """Unified open or closed position across CEX and Polymarket."""

    id: str
    client_order_id: str
    market: MarketType
    symbol: str
    title: str
    side: TradeSide
    entry_price: float
    current_price: float
    size_usd: float
    stop_loss: float
    take_profit: float
    pnl_usd: float
    pnl_pct: float
    status: PositionStatus
    opened_at: str
    closed_at: str | None
    expires_at: str | None = None


class ExecutionTicket(BaseModel):
    """PumpDesk-style human-review execution ticket."""

    id: str
    client_order_id: str
    market: MarketType
    symbol: str
    title: str
    side: TradeSide
    entry_price: float
    size_usd: float
    stop_loss: float
    take_profit: float
    confidence: float
    bull_summary: str
    bear_summary: str
    chief_reason: str
    status: TicketStatus
    created_at: str
    expires_at: str | None = None


class PipelineNodeState(BaseModel):
    """Live state of a single node in the React Flow decision pipeline."""

    node_id: PipelineNodeId
    status: NodeStatus
    summary: str
    confidence: float | None
    token_cost: float
    updated_at: str


class EquityPoint(BaseModel):
    """Single point on the account equity curve."""

    timestamp: str
    equity: float


class MarketQuote(BaseModel):
    """Live exchange ticker snapshot streamed to the market ticker bar."""

    exchange: str
    symbol: str
    price: float
    change_24h_pct: float
    high_24h: float
    low_24h: float
    updated_at: str


class PolymarketQuote(BaseModel):
    """Live Polymarket binary market quote streamed to the ticker bar."""

    market_id: str
    slug: str
    question: str
    yes_token_id: str
    no_token_id: str
    yes_price: float
    no_price: float
    spread: float
    volume_24h: float
    liquidity: float
    end_date: str | None = None
    updated_at: str


class TradeRecord(BaseModel):
    """Executed open or close trade fill persisted in SQLite."""

    id: str
    client_order_id: str
    position_id: str
    market: MarketType
    symbol: str
    title: str
    side: TradeSide
    action: Literal["OPEN", "CLOSE"]
    price: float
    size_usd: float
    pnl_usd: float | None
    pnl_pct: float | None
    reason: str
    executed_at: str


class FeedEvent(BaseModel):
    """Unified event broadcast over WebSocket and persisted in SQLite."""

    id: str
    timestamp: str
    type: Literal[
        "PIPELINE_RESET",
        "AGENT_STEP",
        "TICKET_PENDING",
        "ORDER_FILLED",
        "POSITION_CLOSED",
        "PRICE_TICK",
        "MARKET_TICK",
        "STEP_BLOCKED",
        "SYSTEM_STATUS",
    ]
    market: MarketType
    tag: str
    message: str
    node_id: PipelineNodeId | None
    status: NodeStatus | None
    token_cost: float
    data: dict[str, object] = Field(default_factory=dict)


class SnapshotResponse(BaseModel):
    """Full state snapshot returned on initial page load or refresh."""

    mode: TradingMode
    execution_mode: ExecutionMode
    paused: bool
    cex_trading_enabled: bool = True
    pm_trading_enabled: bool = True
    balance: float
    equity: float
    initial_balance: float
    daily_llm_cost: float
    daily_llm_budget: float
    positions: list[Position]
    pending_tickets: list[ExecutionTicket]
    pipeline: dict[PipelineNodeId, PipelineNodeState]
    recent_events: list[FeedEvent]
    equity_curve: list[EquityPoint]
    trade_history: list[TradeRecord]
    market_quotes: list[MarketQuote]
    polymarket_quotes: list[PolymarketQuote] = Field(default_factory=list)
