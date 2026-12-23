"""Async SQLite persistence for positions, tickets, events, and equity history."""

from __future__ import annotations

from datetime import datetime, timezone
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
    TradeRecord,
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
                daily_llm_cost REAL NOT NULL,
                daily_llm_date TEXT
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
                closed_at TEXT,
                expires_at TEXT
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
                created_at TEXT NOT NULL,
                expires_at TEXT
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

            CREATE TABLE IF NOT EXISTS trades (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,
                client_order_id TEXT NOT NULL,
                position_id TEXT NOT NULL,
                market TEXT NOT NULL,
                symbol TEXT NOT NULL,
                title TEXT NOT NULL,
                side TEXT NOT NULL,
                action TEXT NOT NULL,
                price REAL NOT NULL,
                size_usd REAL NOT NULL,
                pnl_usd REAL,
                pnl_pct REAL,
                reason TEXT NOT NULL,
                executed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_runs (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,
                symbol TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                model TEXT NOT NULL,
                summary TEXT NOT NULL,
                input_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL,
                cost_usd REAL NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trade_lessons (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,
                position_id TEXT NOT NULL,
                market TEXT NOT NULL,
                symbol TEXT NOT NULL,
                pnl_usd REAL NOT NULL,
                pnl_pct REAL NOT NULL,
                lesson_zh TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS runtime_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await self._ensure_column("account_state", "daily_llm_date", "TEXT")
        await self._ensure_column("positions", "expires_at", "TEXT")
        await self._ensure_column("tickets", "expires_at", "TEXT")

        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cursor = await self._conn.execute("SELECT id, daily_llm_date FROM account_state WHERE id = 1")
        row = await cursor.fetchone()
        if row is None:
            await self._conn.execute(
                "INSERT INTO account_state (id, balance, initial_balance, daily_llm_cost, daily_llm_date) VALUES (1, ?, ?, 0.0, ?)",
                (initial_balance, initial_balance, today_utc),
            )
            await self._conn.execute(
                "INSERT INTO equity_points (timestamp, equity) VALUES (?, ?)",
                (utc_now_iso(), initial_balance),
            )
        elif row["daily_llm_date"] is None:
            await self._conn.execute(
                "UPDATE account_state SET daily_llm_date = ? WHERE id = 1",
                (today_utc,),
            )
        await self._conn.commit()

    async def close(self) -> None:
        """Close the SQLite connection cleanly."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def get_runtime_settings(self) -> dict[str, str]:
        """Load persisted runtime control settings (paused, execution_mode, market switches)."""
        conn = self._require_conn()
        cursor = await conn.execute("SELECT key, value FROM runtime_settings")
        rows = await cursor.fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    async def set_runtime_setting(self, key: str, value: str) -> None:
        """Upsert a single runtime control setting so it survives backend restarts."""
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO runtime_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, utc_now_iso()),
        )
        await conn.commit()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database connection is not initialized. Call connect() first.")
        return self._conn

    async def _ensure_column(self, table: str, column: str, col_type: str) -> None:
        conn = self._require_conn()
        cursor = await conn.execute(f"PRAGMA table_info({table})")
        rows = await cursor.fetchall()
        existing = {str(r["name"]) for r in rows}
        if column not in existing:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")

    async def get_account_state(self) -> tuple[float, float, float]:
        """Return (balance, initial_balance, daily_llm_cost), auto-resetting cost at UTC midnight."""
        conn = self._require_conn()
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cursor = await conn.execute(
            "SELECT balance, initial_balance, daily_llm_cost, daily_llm_date FROM account_state WHERE id = 1"
        )
        row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("Account state row missing from database.")
        daily_cost = float(row["daily_llm_cost"])
        if str(row["daily_llm_date"] or "") != today_utc:
            daily_cost = 0.0
            await conn.execute(
                "UPDATE account_state SET daily_llm_cost = 0.0, daily_llm_date = ? WHERE id = 1",
                (today_utc,),
            )
            await conn.commit()
        return float(row["balance"]), float(row["initial_balance"]), daily_cost

    async def update_balance(self, balance: float) -> None:
        conn = self._require_conn()
        await conn.execute("UPDATE account_state SET balance = ? WHERE id = 1", (balance,))
        await conn.commit()

    async def add_llm_cost(self, cost_usd: float) -> float:
        conn = self._require_conn()
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await self.get_account_state()
        await conn.execute(
            "UPDATE account_state SET daily_llm_cost = daily_llm_cost + ?, daily_llm_date = ? WHERE id = 1",
            (cost_usd, today_utc),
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
                size_usd, stop_loss, take_profit, pnl_usd, pnl_pct, status, opened_at, closed_at,
                expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                pos.expires_at,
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

    async def delete_position(self, position_id: str) -> None:
        """Delete a duplicate/ghost synced position row by id."""
        conn = self._require_conn()
        await conn.execute("DELETE FROM positions WHERE id = ?", (position_id,))
        await conn.commit()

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
                chief_reason, status, created_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                ticket.expires_at,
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

    async def save_trade(self, trade: TradeRecord) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR IGNORE INTO trades (
                id, client_order_id, position_id, market, symbol, title, side, action,
                price, size_usd, pnl_usd, pnl_pct, reason, executed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade.id,
                trade.client_order_id,
                trade.position_id,
                trade.market.value,
                trade.symbol,
                trade.title,
                trade.side.value,
                trade.action,
                trade.price,
                trade.size_usd,
                trade.pnl_usd,
                trade.pnl_pct,
                trade.reason,
                trade.executed_at,
            ),
        )
        await conn.commit()

    async def list_trades(self, limit: int) -> list[TradeRecord]:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM trades ORDER BY executed_at DESC, seq DESC LIMIT ?",
            (limit,),
        )
        rows = await cursor.fetchall()
        return [self._row_to_trade(r) for r in rows]

    async def backfill_missing_close_trades(self) -> int:
        """Create idempotent CLOSE trade records for any closed positions missing one."""
        conn = self._require_conn()
        cursor = await conn.execute(
            """
            SELECT * FROM positions p
            WHERE p.status = 'closed'
              AND NOT EXISTS (
                  SELECT 1 FROM trades t WHERE t.position_id = p.id AND t.action = 'CLOSE'
              )
            ORDER BY p.closed_at ASC
            """
        )
        rows = await cursor.fetchall()
        inserted = 0
        for r in rows:
            pos = self._row_to_position(r)
            trade = TradeRecord(
                id=f"trd_close_{pos.id}",
                client_order_id=pos.client_order_id,
                position_id=pos.id,
                market=pos.market,
                symbol=pos.symbol,
                title=pos.title,
                side=pos.side,
                action="CLOSE",
                price=pos.current_price,
                size_usd=pos.size_usd,
                pnl_usd=pos.pnl_usd,
                pnl_pct=pos.pnl_pct,
                reason="外部交易所平倉同步",
                executed_at=pos.closed_at or utc_now_iso(),
            )
            cur = await conn.execute(
                """
                INSERT OR IGNORE INTO trades (
                    id, client_order_id, position_id, market, symbol, title, side, action,
                    price, size_usd, pnl_usd, pnl_pct, reason, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade.id,
                    trade.client_order_id,
                    trade.position_id,
                    trade.market.value,
                    trade.symbol,
                    trade.title,
                    trade.side.value,
                    trade.action,
                    trade.price,
                    trade.size_usd,
                    trade.pnl_usd,
                    trade.pnl_pct,
                    trade.reason,
                    trade.executed_at,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
        if inserted > 0:
            await conn.commit()
        return inserted

    async def save_agent_run(
        self,
        run_id: str,
        symbol: str,
        agent_name: str,
        model: str,
        summary: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
    ) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR IGNORE INTO agent_runs (
                id, symbol, agent_name, model, summary, input_tokens, output_tokens, cost_usd, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                symbol,
                agent_name,
                model,
                summary,
                input_tokens,
                output_tokens,
                cost_usd,
                utc_now_iso(),
            ),
        )
        await conn.commit()

    async def save_trade_lesson(
        self,
        lesson_id: str,
        position_id: str,
        market: str,
        symbol: str,
        pnl_usd: float,
        pnl_pct: float,
        lesson_zh: str,
    ) -> None:
        """Persist a post-trade Reflector lesson for Chief Agent reflective memory."""
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR IGNORE INTO trade_lessons (
                id, position_id, market, symbol, pnl_usd, pnl_pct, lesson_zh, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lesson_id,
                position_id,
                market,
                symbol,
                pnl_usd,
                pnl_pct,
                lesson_zh,
                utc_now_iso(),
            ),
        )
        await conn.commit()

    async def list_recent_closed_lessons(
        self,
        limit: int,
        market: str | None = None,
    ) -> list[str]:
        """Return Reflector lessons (preferred) plus recent closed trade summaries."""
        conn = self._require_conn()
        lessons: list[str] = []

        if market is not None:
            cur = await conn.execute(
                "SELECT symbol, pnl_usd, pnl_pct, lesson_zh FROM trade_lessons WHERE market = ? ORDER BY seq DESC LIMIT ?",
                (market, limit),
            )
        else:
            cur = await conn.execute(
                "SELECT symbol, pnl_usd, pnl_pct, lesson_zh FROM trade_lessons ORDER BY seq DESC LIMIT ?",
                (limit,),
            )
        for row in await cur.fetchall():
            pnl = float(row["pnl_usd"] or 0.0)
            pct = float(row["pnl_pct"] or 0.0)
            outcome = "獲利" if pnl >= 0 else "虧損"
            lessons.append(
                f"[覆盤] {row['symbol']} {outcome} ${pnl:+.2f} ({pct:+.1f}%)：{row['lesson_zh']}"
            )

        remaining = limit - len(lessons)
        if remaining > 0:
            if market is not None:
                cursor = await conn.execute(
                    "SELECT symbol, pnl_usd, pnl_pct, reason FROM trades WHERE action = 'CLOSE' AND market = ? ORDER BY seq DESC LIMIT ?",
                    (market, remaining),
                )
            else:
                cursor = await conn.execute(
                    "SELECT symbol, pnl_usd, pnl_pct, reason FROM trades WHERE action = 'CLOSE' ORDER BY seq DESC LIMIT ?",
                    (remaining,),
                )
            for row in await cursor.fetchall():
                pnl = float(row["pnl_usd"] or 0.0)
                pct = float(row["pnl_pct"] or 0.0)
                outcome = "獲利" if pnl >= 0 else "虧損"
                lessons.append(
                    f"{row['symbol']} {outcome} ${pnl:+.2f} ({pct:+.1f}%) — {row['reason']}"
                )
        return lessons

    async def delete_history_range(
        self,
        start_iso: str | None,
        end_iso: str | None,
        include_trades: bool,
        include_equity: bool,
        include_events: bool,
        reset_account: bool,
        reset_initial_balance: float | None = None,
        reset_balance: float | None = None,
    ) -> dict[str, int]:
        """Delete selected history tables within an optional UTC ISO time range."""
        conn = self._require_conn()
        counts = {"trades_deleted": 0, "equity_deleted": 0, "events_deleted": 0}

        def build_where(col: str) -> tuple[str, list[str]]:
            clauses: list[str] = []
            params: list[str] = []
            if start_iso is not None:
                clauses.append(f"{col} >= ?")
                params.append(start_iso)
            if end_iso is not None:
                clauses.append(f"{col} <= ?")
                params.append(end_iso)
            if not clauses:
                return "", []
            return " WHERE " + " AND ".join(clauses), params

        if include_trades:
            where, params = build_where("executed_at")
            cur = await conn.execute(f"DELETE FROM trades{where}", params)
            counts["trades_deleted"] = cur.rowcount

        if include_equity:
            where, params = build_where("timestamp")
            cur = await conn.execute(f"DELETE FROM equity_points{where}", params)
            counts["equity_deleted"] = cur.rowcount

        if include_events:
            where, params = build_where("timestamp")
            cur = await conn.execute(f"DELETE FROM events{where}", params)
            counts["events_deleted"] = cur.rowcount

        if reset_account:
            _, stored_initial, _ = await self.get_account_state()
            target_initial = (
                reset_initial_balance if reset_initial_balance is not None else stored_initial
            )
            target_cash = reset_balance if reset_balance is not None else target_initial
            await conn.execute("DELETE FROM positions")
            await conn.execute("DELETE FROM tickets")
            await conn.execute("DELETE FROM equity_points")
            await conn.execute("DELETE FROM trade_lessons")
            await conn.execute(
                "UPDATE account_state SET balance = ?, initial_balance = ?, daily_llm_cost = 0.0 WHERE id = 1",
                (round(target_cash, 2), round(target_initial, 2)),
            )
            await conn.execute(
                "INSERT INTO equity_points (timestamp, equity) VALUES (?, ?)",
                (utc_now_iso(), round(target_initial, 2)),
            )

        # Ensure equity curve always has at least one baseline point for charting
        rem_cur = await conn.execute("SELECT COUNT(*) AS cnt FROM equity_points")
        rem_row = await rem_cur.fetchone()
        if rem_row is not None and int(rem_row["cnt"]) == 0:
            balance, _, _ = await self.get_account_state()
            await conn.execute(
                "INSERT INTO equity_points (timestamp, equity) VALUES (?, ?)",
                (utc_now_iso(), round(balance, 2)),
            )

        await conn.commit()
        return counts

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
            expires_at=str(row["expires_at"]) if row["expires_at"] is not None else None,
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
            expires_at=str(row["expires_at"]) if row["expires_at"] is not None else None,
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

    @staticmethod
    def _row_to_trade(row: aiosqlite.Row) -> TradeRecord:
        return TradeRecord(
            id=str(row["id"]),
            client_order_id=str(row["client_order_id"]),
            position_id=str(row["position_id"]),
            market=MarketType(str(row["market"])),
            symbol=str(row["symbol"]),
            title=str(row["title"]),
            side=TradeSide(str(row["side"])),
            action=row["action"],
            price=float(row["price"]),
            size_usd=float(row["size_usd"]),
            pnl_usd=float(row["pnl_usd"]) if row["pnl_usd"] is not None else None,
            pnl_pct=float(row["pnl_pct"]) if row["pnl_pct"] is not None else None,
            reason=str(row["reason"]),
            executed_at=str(row["executed_at"]),
        )
