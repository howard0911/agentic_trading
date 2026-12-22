"""FastAPI server providing REST snapshot, controls, live multi-agent trigger, and WebSocket."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from adapters.cex_plugin import CexPlugin
from adapters.models import (
    ExecutionMode,
    FeedEvent,
    MarketType,
    SnapshotResponse,
    TradingMode,
    new_id,
    utc_now_iso,
)
from adapters.polymarket_plugin import PolymarketPlugin
from agents.llm_client import (
    GeminiStructuredClient,
    GroqStructuredClient,
    TieredLlmClient,
)
from agents.orchestrator import LiveCexOrchestrator
from core.database import Database
from core.event_bus import EventBus
from core.notifier import TelegramNotifier
from core.paper_broker import PaperBroker
from core.risk_manager import RiskConfig
from mock_runner import MockMultiAgentRunner


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    trading_mode: TradingMode = TradingMode.PAPER
    engine_mode: Literal["live_data", "mock"] = "live_data"
    cex_exchange: str = "binanceus"
    cex_symbols: str = "BTC/USDT,ETH/USDT,SOL/USDT"
    polymarket_enabled: bool = True
    polymarket_top_limit: int = 3
    polymarket_min_liquidity: float = 10000.0
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    initial_balance: float = 1000.0
    daily_llm_budget: float = 2.0
    max_single_risk_pct: float = 10.0
    max_total_exposure_pct: float = 50.0
    max_daily_loss_pct: float = 5.0
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    db_path: str = "./var/trading_desk.db"
    frontend_origin: str = "http://localhost:3000"


settings = Settings()
STARTED_AT = utc_now_iso()
STARTED_MONOTONIC = time.monotonic()
db = Database(Path(settings.db_path))
bus = EventBus(db)
broker = PaperBroker(db, bus)
notifier = TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id)
groq_client = GroqStructuredClient(settings.groq_api_key, settings.groq_model)
gemini_client = GeminiStructuredClient(settings.gemini_api_key, settings.gemini_model)
llm_client = TieredLlmClient(groq=groq_client, gemini=gemini_client)

symbols = [s.strip() for s in settings.cex_symbols.split(",") if s.strip()]
risk_config = RiskConfig(
    max_single_risk_pct=settings.max_single_risk_pct,
    max_total_exposure_pct=settings.max_total_exposure_pct,
    max_daily_loss_pct=settings.max_daily_loss_pct,
    daily_llm_budget_usd=settings.daily_llm_budget,
    max_consecutive_api_errors=3,
)

runner: LiveCexOrchestrator | MockMultiAgentRunner
if settings.engine_mode == "mock":
    runner = MockMultiAgentRunner(db, bus, broker, settings.daily_llm_budget)
else:
    cex_plugin = CexPlugin(settings.cex_exchange)
    pm_plugin = PolymarketPlugin(timeout_sec=15.0) if settings.polymarket_enabled else None
    runner = LiveCexOrchestrator(
        db=db,
        bus=bus,
        broker=broker,
        cex=cex_plugin,
        polymarket=pm_plugin,
        llm=llm_client,
        notifier=notifier,
        symbols=symbols,
        pm_top_limit=settings.polymarket_top_limit,
        pm_min_liquidity_usd=settings.polymarket_min_liquidity,
        risk_config=risk_config,
    )


async def _set_kill_switch_state(paused: bool, source: str) -> None:
    runner.paused = paused
    msg = (
        f"Kill Switch 已由 {source} 啟動：引擎已暫停掃描與下單。"
        if paused
        else f"引擎已由 {source} 恢復模擬盤運行。"
    )
    await bus.emit(
        FeedEvent(
            id=new_id("evt"),
            timestamp=utc_now_iso(),
            type="SYSTEM_STATUS",
            market=MarketType.SYSTEM,
            tag="緊急煞車" if paused else "系統恢復",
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


async def _handle_tg_status() -> str:
    balance, initial_balance, daily_llm_cost = await db.get_account_state()
    equity = await broker.compute_equity()
    positions = await broker.list_open_positions()
    pending = await db.list_pending_tickets()
    uptime_min = int((time.monotonic() - STARTED_MONOTONIC) // 60)
    state_label = "⏸ 已暫停 (Kill Switch)" if runner.paused else "🟢 運行中"
    pnl = equity - initial_balance
    lines = [
        f"📊 Agentic Trading Desk 狀態",
        f"狀態：{state_label} | 模式：{settings.trading_mode.value.upper()} ({runner.execution_mode.value})",
        f"Uptime：{uptime_min} 分鐘 | 交易所：{settings.cex_exchange.upper()}",
        f"總淨值：${equity:,.2f} ({pnl:+.2f})",
        f"可用現金：${balance:,.2f}",
        f"今日 LLM 花費：${daily_llm_cost:.4f} / ${settings.daily_llm_budget:.2f}",
        f"待審工單：{len(pending)} 筆 | 開倉持倉：{len(positions)} 筆",
    ]
    for pos in positions[:5]:
        lines.append(
            f"  • {pos.symbol} ({pos.side.value}) ${pos.size_usd:.0f} @ {pos.current_price} | PnL ${pos.pnl_usd:+.2f} ({pos.pnl_pct:+.1f}%)"
        )
    return "\n".join(lines)


async def _handle_tg_stop() -> str:
    await _set_kill_switch_state(True, "Telegram /stop")
    return "🛑 已透過 Telegram 啟動 Kill Switch！引擎已暫停掃描與下單。輸入 /resume 可恢復運行。"


async def _handle_tg_resume() -> str:
    await _set_kill_switch_state(False, "Telegram /resume")
    return "▶️ 已解除 Kill Switch，引擎恢復運行中。"


async def _handle_tg_help() -> str:
    return (
        "🤖 Agentic Trading Desk 遠端指令：\n"
        "/status — 查看餘額、總淨值、Uptime 與開倉持倉\n"
        "/stop — 遠端啟動 Kill Switch 緊急停機\n"
        "/resume — 解除暫停並恢復運行\n"
        "/help — 顯示本說明"
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await db.connect(settings.initial_balance)
    runner.start()
    notifier.start_command_polling(
        {
            "/status": _handle_tg_status,
            "/stop": _handle_tg_stop,
            "/resume": _handle_tg_resume,
            "/help": _handle_tg_help,
        }
    )
    try:
        yield
    finally:
        await notifier.stop_command_polling()
        await runner.stop()
        await db.close()


app = FastAPI(title="Agentic Trading Desk API", version="0.2.0", lifespan=lifespan)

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


class TriggerRequest(BaseModel):
    symbol: str | None = None
    market: MarketType = MarketType.CEX


class DeleteHistoryRequest(BaseModel):
    start_iso: str | None = None
    end_iso: str | None = None
    include_trades: bool = True
    include_equity: bool = True
    include_events: bool = True
    reset_account: bool = False


@app.get("/health")
async def health() -> dict[str, object]:
    db_file = Path(settings.db_path)
    db_size_kb = round(db_file.stat().st_size / 1024.0, 2) if db_file.exists() else 0.0
    positions = await broker.list_open_positions()
    return {
        "status": "ok",
        "mode": settings.trading_mode.value,
        "engine_mode": settings.engine_mode,
        "cex_exchange": settings.cex_exchange,
        "polymarket_enabled": settings.polymarket_enabled,
        "polymarket_markets": len(getattr(runner, "polymarket_quotes", {})),
        "llm_order": ["groq", "gemini"],
        "groq_ready": llm_client.groq_enabled,
        "groq_model": settings.groq_model,
        "gemini_ready": llm_client.gemini_enabled,
        "llm_model": llm_client.model,
        "llm_ready": llm_client.enabled,
        "telegram_ready": notifier.enabled,
        "paused": runner.paused,
        "execution_mode": runner.execution_mode.value,
        "started_at": STARTED_AT,
        "uptime_seconds": int(time.monotonic() - STARTED_MONOTONIC),
        "open_positions": len(positions),
        "ws_clients": bus.subscriber_count,
        "db_size_kb": db_size_kb,
    }


@app.get("/api/snapshot", response_model=SnapshotResponse)
async def get_snapshot() -> SnapshotResponse:
    balance, initial_balance, daily_llm_cost = await db.get_account_state()
    positions = await broker.list_open_positions()
    pending_tickets = await db.list_pending_tickets()
    recent_events = await db.list_recent_events(50)
    equity_curve = await db.list_equity_curve(60)
    trade_history = await db.list_trades(50)
    equity = await broker.compute_equity()
    quotes_map = getattr(runner, "market_quotes", {})
    market_quotes = list(quotes_map.values())
    pm_quotes_map = getattr(runner, "polymarket_quotes", {})
    polymarket_quotes = list(pm_quotes_map.values())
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
        trade_history=trade_history,
        market_quotes=market_quotes,
        polymarket_quotes=polymarket_quotes,
    )


@app.post("/api/trigger-now")
async def trigger_now(body: TriggerRequest | None = None) -> dict[str, object]:
    """Run one immediate real-market multi-agent analysis cycle without waiting for the timer."""
    if runner.paused:
        raise HTTPException(status_code=400, detail="Engine is paused by Kill Switch.")
    if not isinstance(runner, LiveCexOrchestrator):
        return {"status": "mock_mode_active"}
    target = body.symbol if body is not None else None
    market = body.market if body is not None else MarketType.CEX
    asyncio.create_task(runner.trigger_now(target, market))
    return {
        "status": "triggered",
        "market": market.value,
        "exchange": "polymarket" if market == MarketType.POLYMARKET else settings.cex_exchange,
        "symbol": target or "next",
    }


@app.post("/api/history/delete")
async def delete_history(body: DeleteHistoryRequest) -> dict[str, object]:
    """Delete selected trade, equity, and event history within an optional date range."""
    if body.start_iso and body.end_iso and body.start_iso > body.end_iso:
        raise HTTPException(status_code=400, detail="開始時間不可晚於結束時間。")
    counts = await db.delete_history_range(
        start_iso=body.start_iso,
        end_iso=body.end_iso,
        include_trades=body.include_trades,
        include_equity=body.include_equity,
        include_events=body.include_events,
        reset_account=body.reset_account,
    )
    return {"status": "deleted", **counts}


@app.post("/api/tickets/{ticket_id}/approve")
async def approve_ticket(ticket_id: str) -> dict[str, object]:
    try:
        position = await broker.approve_ticket(ticket_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await notifier.send(
        f"[人工核准成交] {position.symbol} ${position.size_usd:.0f} @ ${position.entry_price:,.2f}"
    )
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
    await _set_kill_switch_state(body.paused, "Web UI")
    msg = (
        "Kill Switch 已啟動：引擎已暫停掃描與下單。"
        if body.paused
        else "引擎已恢復模擬盤運行。"
    )
    await notifier.send(f"[Agentic Trading] {msg}")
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
