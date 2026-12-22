"""Async SQLite persistence for positions, tickets, events, and equity history."""

from __future__ import annotations

import json
from pathlib import Path

import aiosqlite

from adapters.models import (
    EquityPoint,
    ExecutionTicket,
    FeedEvent,
    MarketType,
    NodeStatus,
    Position,
    PositionStatus,
    TicketStatus,
    TradeSide,
    utc_now_iso,
)


class Database:
    """SQLite storage connector for paper/live ledger and UI snapshot recovery."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self, initial_balance: float) -> None:
        """Open SQLite connection, create tables, and seed initial balance."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS account_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                balance REAL NOT NULL,
                initial_balance REAL NOT NULL,
                daily_llm_cost REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS positions (
                id TEXT PRIMARY KEY,
                client_order_id TEXT UNIQUE NOT NULL,
                market TEXT NOT NULL,
                symbol TEXT NOT NULL,
                title TEXT NOT NULL,
                side TEXT NOT NULL,
                entry_price REAL NOT NULL,
                current_price REAL NOT NULL,
                size_usd REAL NOT NULL,
                stop_loss REAL NOT NULL,
                take_profit REAL NOT NULL,
                pnl_usd REAL NOT NULL,
                pnl_pct REAL NOT NULL,
                status TEXT NOT NULL,
                opened_at TEXT NOT NULL,
                closed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY,
                client_order_id TEXT UNIQUE NOT NULL,
                market TEXT NOT NULL,
                symbol TEXT NOT NULL,
                title TEXT NOT NULL,
                side TEXT NOT NULL,
                entry_price REAL NOT NULL,
                size_usd REAL NOT NULL,
                stop_loss REAL NOT NULL,
                take_profit REAL NOT NULL,
                confidence REAL NOT NULL,
                bull_summary TEXT NOT NULL,
                bear_summary TEXT NOT NULL,
                chief_reason TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,
                timestamp TEXT NOT NULL,
                type TEXT NOT NULL,
                market TEXT NOT NULL,
                tag TEXT NOT NULL,
                message TEXT NOT NULL,
                node_id TEXT,
                status TEXT,
                token_cost REAL NOT NULL,
                data_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS equity_points (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                equity REAL NOT NULL
            );
            """
        )
        cursor = await self._conn.execute("SELECT id FROM account_state WHERE id = 1")
        row = await cursor.fetchone()
        if row is None:
            await self._conn.execute(
                "INSERT INTO account_state (id, balance, initial_balance, daily_llm_cost) VALUES (1, ?, ?, 0.0)",
                (initial_balance, initial_balance),
            )
            await self._conn.execute(
                "INSERT INTO equity_points (timestamp, equity) VALUES (?, ?)",
                (utc_now_iso(), initial_balance),
            )
        await self._conn.commit()

    async def close(self) -> None:
        """Close the SQLite connection cleanly."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database connection is not initialized. Call connect() first.")
        return self._conn

    async def get_account_state(self) -> tuple[float, float, float]:
        """Return (balance, initial_balance, daily_llm_cost)."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT balance, initial_balance, daily_llm_cost FROM account_state WHERE id = 1"
        )
        row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("Account state row missing from database.")
        return float(row["balance"]), float(row["initial_balance"]), float(row["daily_llm_cost"])

    async def update_balance(self, balance: float) -> None:
        conn = self._require_conn()
        await conn.execute("UPDATE account_state SET balance = ? WHERE id = 1", (balance,))
        await conn.commit()

    async def add_llm_cost(self, cost_usd: float) -> float:
        conn = self._require_conn()
        await conn.execute(
            "UPDATE account_state SET daily_llm_cost = daily_llm_cost + ? WHERE id = 1",
            (cost_usd,),
        )
        await conn.commit()
        _, _, daily_cost = await self.get_account_state()
        return daily_cost

    async def record_equity(self, equity: float) -> EquityPoint:
        conn = self._require_conn()
        point = EquityPoint(timestamp=utc_now_iso(), equity=round(equity, 2))
        await conn.execute(
            "INSERT INTO equity_points (timestamp, equity) VALUES (?, ?)",
            (point.timestamp, point.equity),
        )
        await conn.commit()
        return point

    async def list_equity_curve(self, limit: int) -> list[EquityPoint]:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT timestamp, equity FROM equity_points ORDER BY seq DESC LIMIT ?",
            (limit,),
        )
        rows = await cursor.fetchall()
        points = [EquityPoint(timestamp=str(r["timestamp"]), equity=float(r["equity"])) for r in rows]
        points.reverse()
        return points

    async def save_position(self, pos: Position) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR REPLACE INTO positions (
                id, client_order_id, market, symbol, title, side, entry_price, current_price,
                size_usd, stop_loss, take_profit, pnl_usd, pnl_pct, status, opened_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pos.id,
                pos.client_order_id,
                pos.market.value,
                pos.symbol,
                pos.title,
                pos.side.value,
                pos.entry_price,
                pos.current_price,
                pos.size_usd,
                pos.stop_loss,
                pos.take_profit,
                pos.pnl_usd,
                pos.pnl_pct,
                pos.status.value,
                pos.opened_at,
                pos.closed_at,
            ),
        )
        await conn.commit()

    async def list_open_positions(self) -> list[Position]:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM positions WHERE status = ? ORDER BY opened_at DESC",
            (PositionStatus.OPEN.value,),
        )
        rows = await cursor.fetchall()
        return [self._row_to_position(r) for r in rows]

    async def get_position(self, position_id: str) -> Position | None:
        conn = self._require_conn()
        cursor = await conn.execute("SELECT * FROM positions WHERE id = ?", (position_id,))
        row = await cursor.fetchone()
        return self._row_to_position(row) if row is not None else None

    async def get_position_by_client_order_id(self, client_order_id: str) -> Position | None:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM positions WHERE client_order_id = ?",
            (client_order_id,),
        )
        row = await cursor.fetchone()
        return self._row_to_position(row) if row is not None else None

    async def save_ticket(self, ticket: ExecutionTicket) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR REPLACE INTO tickets (
                id, client_order_id, market, symbol, title, side, entry_price, size_usd,
                stop_loss, take_profit, confidence, bull_summary, bear_summary,
                chief_reason, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket.id,
                ticket.client_order_id,
                ticket.market.value,
                ticket.symbol,
                ticket.title,
                ticket.side.value,
                ticket.entry_price,
                ticket.size_usd,
                ticket.stop_loss,
                ticket.take_profit,
                ticket.confidence,
                ticket.bull_summary,
                ticket.bear_summary,
                ticket.chief_reason,
                ticket.status.value,
                ticket.created_at,
            ),
        )
        await conn.commit()

    async def get_ticket(self, ticket_id: str) -> ExecutionTicket | None:
        conn = self._require_conn()
        cursor = await conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
        row = await cursor.fetchone()
        return self._row_to_ticket(row) if row is not None else None

    async def list_pending_tickets(self) -> list[ExecutionTicket]:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM tickets WHERE status = ? ORDER BY created_at DESC",
            (TicketStatus.PENDING.value,),
        )
        rows = await cursor.fetchall()
        return [self._row_to_ticket(r) for r in rows]

    async def save_event(self, event: FeedEvent) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR IGNORE INTO events (
                id, timestamp, type, market, tag, message, node_id, status, token_cost, data_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.id,
                event.timestamp,
                event.type,
                event.market.value,
                event.tag,
                event.message,
                event.node_id,
                event.status.value if event.status is not None else None,
                event.token_cost,
                json.dumps(event.data, ensure_ascii=False),
            ),
        )
        await conn.commit()

    async def list_recent_events(self, limit: int) -> list[FeedEvent]:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM events WHERE type != 'PRICE_TICK' ORDER BY seq DESC LIMIT ?",
            (limit,),
        )
        rows = await cursor.fetchall()
        return [self._row_to_event(r) for r in rows]

    @staticmethod
    def _row_to_position(row: aiosqlite.Row) -> Position:
        return Position(
            id=str(row["id"]),
            client_order_id=str(row["client_order_id"]),
            market=MarketType(str(row["market"])),
            symbol=str(row["symbol"]),
            title=str(row["title"]),
            side=TradeSide(str(row["side"])),
            entry_price=float(row["entry_price"]),
            current_price=float(row["current_price"]),
            size_usd=float(row["size_usd"]),
            stop_loss=float(row["stop_loss"]),
            take_profit=float(row["take_profit"]),
            pnl_usd=float(row["pnl_usd"]),
            pnl_pct=float(row["pnl_pct"]),
            status=PositionStatus(str(row["status"])),
            opened_at=str(row["opened_at"]),
            closed_at=str(row["closed_at"]) if row["closed_at"] is not None else None,
        )

    @staticmethod
    def _row_to_ticket(row: aiosqlite.Row) -> ExecutionTicket:
        return ExecutionTicket(
            id=str(row["id"]),
            client_order_id=str(row["client_order_id"]),
            market=MarketType(str(row["market"])),
            symbol=str(row["symbol"]),
            title=str(row["title"]),
            side=TradeSide(str(row["side"])),
            entry_price=float(row["entry_price"]),
            size_usd=float(row["size_usd"]),
            stop_loss=float(row["stop_loss"]),
            take_profit=float(row["take_profit"]),
            confidence=float(row["confidence"]),
            bull_summary=str(row["bull_summary"]),
            bear_summary=str(row["bear_summary"]),
            chief_reason=str(row["chief_reason"]),
            status=TicketStatus(str(row["status"])),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_event(row: aiosqlite.Row) -> FeedEvent:
        raw_status = row["status"]
        return FeedEvent(
            id=str(row["id"]),
            timestamp=str(row["timestamp"]),
            type=row["type"],
            market=MarketType(str(row["market"])),
            tag=str(row["tag"]),
            message=str(row["message"]),
            node_id=row["node_id"],
            status=NodeStatus(str(raw_status)) if raw_status is not None else None,
            token_cost=float(row["token_cost"]),
            data=json.loads(str(row["data_json"])),
        )
