"""FastAPI server providing REST snapshot, controls, and WebSocket event streaming."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from adapters.models import (
    ExecutionMode,
    FeedEvent,
    MarketType,
    SnapshotResponse,
    TradingMode,
    new_id,
    utc_now_iso,
)
from core.database import Database
from core.event_bus import EventBus
from core.paper_broker import PaperBroker
from mock_runner import MockMultiAgentRunner


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    trading_mode: TradingMode = TradingMode.PAPER
    initial_balance: float = 1000.0
    daily_llm_budget: float = 2.0
    db_path: str = "./var/trading_desk.db"
    frontend_origin: str = "http://localhost:3000"


settings = Settings()
db = Database(Path(settings.db_path))
bus = EventBus(db)
broker = PaperBroker(db, bus)
runner = MockMultiAgentRunner(db, bus, broker, settings.daily_llm_budget)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await db.connect(settings.initial_balance)
    runner.start()
    try:
        yield
    finally:
        await runner.stop()
        await db.close()


app = FastAPI(title="Agentic Trading Desk API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class KillSwitchRequest(BaseModel):
    paused: bool


class ExecutionModeRequest(BaseModel):
    execution_mode: ExecutionMode


@app.get("/health")
async def health() -> dict[str, object]:
    return {
        "status": "ok",
        "mode": settings.trading_mode.value,
        "paused": runner.paused,
        "execution_mode": runner.execution_mode.value,
    }


@app.get("/api/snapshot", response_model=SnapshotResponse)
async def get_snapshot() -> SnapshotResponse:
    balance, initial_balance, daily_llm_cost = await db.get_account_state()
    positions = await broker.list_open_positions()
    pending_tickets = await db.list_pending_tickets()
    recent_events = await db.list_recent_events(50)
    equity_curve = await db.list_equity_curve(60)
    equity = await broker.compute_equity()
    return SnapshotResponse(
        mode=settings.trading_mode,
        execution_mode=runner.execution_mode,
        paused=runner.paused,
        balance=balance,
        equity=equity,
        initial_balance=initial_balance,
        daily_llm_cost=round(daily_llm_cost, 4),
        daily_llm_budget=settings.daily_llm_budget,
        positions=positions,
        pending_tickets=pending_tickets,
        pipeline=runner.pipeline,
        recent_events=recent_events,
        equity_curve=equity_curve,
    )


@app.post("/api/tickets/{ticket_id}/approve")
async def approve_ticket(ticket_id: str) -> dict[str, object]:
    try:
        position = await broker.approve_ticket(ticket_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "approved", "position": position.model_dump()}


@app.post("/api/tickets/{ticket_id}/reject")
async def reject_ticket(ticket_id: str) -> dict[str, object]:
    try:
        ticket = await broker.reject_ticket(ticket_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "rejected", "ticket": ticket.model_dump()}


@app.post("/api/kill-switch")
async def toggle_kill_switch(body: KillSwitchRequest) -> dict[str, object]:
    runner.paused = body.paused
    msg = "Kill Switch 已啟動：引擎已暫停掃描與下單。" if body.paused else "引擎已恢復模擬盤運行。"
    await bus.emit(
        FeedEvent(
            id=new_id("evt"),
            timestamp=utc_now_iso(),
            type="SYSTEM_STATUS",
            market=MarketType.SYSTEM,
            tag="緊急煞車" if body.paused else "系統恢復",
            message=msg,
            node_id=None,
            status=None,
            token_cost=0.0,
            data={
                "paused": runner.paused,
                "execution_mode": runner.execution_mode.value,
            },
        ),
        persist=True,
    )
    return {"paused": runner.paused}


@app.post("/api/execution-mode")
async def set_execution_mode(body: ExecutionModeRequest) -> dict[str, object]:
    runner.execution_mode = body.execution_mode
    label = "工單人工核准模式" if body.execution_mode == ExecutionMode.TICKET else "自動模擬盤模式"
    await bus.emit(
        FeedEvent(
            id=new_id("evt"),
            timestamp=utc_now_iso(),
            type="SYSTEM_STATUS",
            market=MarketType.SYSTEM,
            tag="模式切換",
            message=f"執行閘門已切換為：{label}",
            node_id=None,
            status=None,
            token_cost=0.0,
            data={
                "paused": runner.paused,
                "execution_mode": runner.execution_mode.value,
            },
        ),
        persist=True,
    )
    return {"execution_mode": runner.execution_mode.value}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        async for event in bus.subscribe():
            await websocket.send_json(event.model_dump())
    except WebSocketDisconnect:
        return
