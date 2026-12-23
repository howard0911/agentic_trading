"""FastAPI server providing REST snapshot, controls, live multi-agent trigger, and WebSocket."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from adapters.alpaca_stock_plugin import AlpacaStockPlugin
from adapters.cex_plugin import CexPlugin
from adapters.kalshi_plugin import KalshiPlugin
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
from core.alpaca_broker import AlpacaBroker
from core.auth import issue_token, verify_password, verify_token
from core.database import Database
from core.event_bus import EventBus
from core.live_broker import LiveBroker
from core.notifier import TelegramNotifier
from core.paper_broker import PaperBroker
from core.reconciler import ExchangeReconciler
from core.risk_manager import RiskConfig, evaluate_trade_risk
from mock_runner import MockMultiAgentRunner


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    trading_mode: TradingMode = TradingMode.PAPER
    broker_provider: Literal["paper", "alpaca", "ccxt"] = "paper"
    engine_mode: Literal["live_data", "mock"] = "live_data"
    cex_exchange: str = "binanceus"
    cex_symbols: str = "BTC/USDT,ETH/USDT,SOL/USDT,DOGE/USDT,AVAX/USDT,LINK/USDT,XRP/USDT,AAVE/USDT"
    stock_symbols: str = "SPY,QQQ,NVDA,TSLA,COIN,MSTR,BITI,SH,SQQQ"
    max_open_positions: int = 5
    scan_interval_sec: float = 30.0
    cex_trigger_change_pct: float = 0.15
    cex_api_key: str = ""
    cex_api_secret: str = ""
    alpaca_api_key: str = ""
    alpaca_api_secret: str = ""
    live_trading_confirm: str = ""
    polymarket_enabled: bool = True
    prediction_provider: Literal["polymarket", "kalshi"] = "polymarket"
    kalshi_env: Literal["demo", "live"] = "demo"
    kalshi_api_key_id: str = ""
    kalshi_private_key_path: str = ""
    polymarket_live_enabled: bool = False
    polymarket_private_key: str = ""
    polymarket_top_limit: int = 6
    polymarket_min_liquidity: float = 10000.0
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    groq_fallback_models: str = "qwen/qwen3.8-27b,openai/gpt-oss-120b"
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
    dashboard_password: str = ""
    auth_secret: str = ""


settings = Settings()
ACTIVE_AUTH_SECRET = settings.auth_secret.strip() or secrets.token_hex(32)
STARTED_AT = utc_now_iso()
STARTED_MONOTONIC = time.monotonic()
db = Database(Path(settings.db_path))
bus = EventBus(db)
notifier = TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id)
kalshi_plugin: KalshiPlugin | None = None
if settings.polymarket_enabled and settings.prediction_provider == "kalshi":
    kalshi_plugin = KalshiPlugin(
        env=settings.kalshi_env,
        api_key_id=settings.kalshi_api_key_id,
        private_key_path=settings.kalshi_private_key_path,
        live_trading_confirm=settings.live_trading_confirm,
        timeout_sec=15.0,
    )

broker: PaperBroker
if settings.broker_provider == "alpaca":
    broker = AlpacaBroker(
        db=db,
        bus=bus,
        notifier=notifier,
        trading_mode=settings.trading_mode,
        api_key=settings.alpaca_api_key,
        api_secret=settings.alpaca_api_secret,
        live_trading_confirm=settings.live_trading_confirm,
        kalshi=kalshi_plugin,
    )
elif settings.broker_provider == "ccxt" or settings.trading_mode in (TradingMode.TESTNET, TradingMode.LIVE):
    broker = LiveBroker(
        db=db,
        bus=bus,
        notifier=notifier,
        trading_mode=settings.trading_mode,
        exchange_id=settings.cex_exchange,
        api_key=settings.cex_api_key,
        api_secret=settings.cex_api_secret,
        live_trading_confirm=settings.live_trading_confirm,
        polymarket_live_enabled=settings.polymarket_live_enabled,
        polymarket_private_key=settings.polymarket_private_key,
    )
else:
    broker = PaperBroker(db, bus, kalshi=kalshi_plugin)
groq_fallbacks = [m.strip() for m in settings.groq_fallback_models.split(",") if m.strip()]
groq_client = GroqStructuredClient(
    settings.groq_api_key,
    settings.groq_model,
    fallback_models=groq_fallbacks,
)
gemini_client = GeminiStructuredClient(settings.gemini_api_key, settings.gemini_model)
llm_client = TieredLlmClient(groq=groq_client, gemini=gemini_client)

symbols = [s.strip() for s in settings.cex_symbols.split(",") if s.strip()]
stock_symbols = [s.strip().upper() for s in settings.stock_symbols.split(",") if s.strip()]
risk_config = RiskConfig(
    max_single_risk_pct=settings.max_single_risk_pct,
    max_total_exposure_pct=settings.max_total_exposure_pct,
    max_daily_loss_pct=settings.max_daily_loss_pct,
    daily_llm_budget_usd=settings.daily_llm_budget,
    max_consecutive_api_errors=3,
    max_open_cex_positions=settings.max_open_positions,
)

stock_plugin: AlpacaStockPlugin | None = None
if settings.broker_provider == "alpaca" and settings.alpaca_api_key.strip() and settings.alpaca_api_secret.strip():
    stock_plugin = AlpacaStockPlugin(
        api_key=settings.alpaca_api_key,
        api_secret=settings.alpaca_api_secret,
        is_live=(settings.trading_mode == TradingMode.LIVE),
    )

runner: LiveCexOrchestrator | MockMultiAgentRunner
if settings.engine_mode == "mock":
    runner = MockMultiAgentRunner(db, bus, broker, settings.daily_llm_budget)
else:
    cex_plugin = CexPlugin(settings.cex_exchange)
    pm_plugin = (
        kalshi_plugin
        if kalshi_plugin is not None
        else (PolymarketPlugin(timeout_sec=15.0) if settings.polymarket_enabled else None)
    )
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
        scan_interval_sec=settings.scan_interval_sec,
        cex_trigger_change_pct=settings.cex_trigger_change_pct,
        stock_plugin=stock_plugin,
        stock_symbols=stock_symbols,
    )


async def _restore_runtime_settings() -> None:
    """Restore persisted runtime toggles (paused, execution_mode, market switches) from SQLite."""
    saved = await db.get_runtime_settings()
    if "paused" in saved:
        runner.paused = saved["paused"].lower() == "true"
    if "execution_mode" in saved:
        try:
            runner.execution_mode = ExecutionMode(saved["execution_mode"])
        except ValueError:
            pass
    if "cex_trading_enabled" in saved and hasattr(runner, "cex_trading_enabled"):
        runner.cex_trading_enabled = saved["cex_trading_enabled"].lower() == "true"  # type: ignore[attr-defined]
    if "pm_trading_enabled" in saved and hasattr(runner, "pm_trading_enabled"):
        runner.pm_trading_enabled = (
            saved["pm_trading_enabled"].lower() == "true" and settings.polymarket_enabled
        )  # type: ignore[attr-defined]


async def _set_kill_switch_state(paused: bool, source: str) -> None:
    runner.paused = paused
    await db.set_runtime_setting("paused", "true" if paused else "false")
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


reconciler = ExchangeReconciler(
    db=db,
    bus=bus,
    broker=broker,
    notifier=notifier,
    symbols=symbols,
    pause_callback=_set_kill_switch_state,
    kalshi=kalshi_plugin,
    reflect_callback=(
        runner.reflect_on_closed_position
        if isinstance(runner, LiveCexOrchestrator)
        else None
    ),
    busy_check=(
        runner._run_lock.locked
        if isinstance(runner, LiveCexOrchestrator)
        else None
    ),
)


async def _periodic_reconcile_loop() -> None:
    """Continuously sync Alpaca + Kalshi external opens/closes/balances every 20 seconds."""
    while True:
        await asyncio.sleep(20.0)
        try:
            await reconciler.reconcile(is_startup=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await db.connect(settings.initial_balance)
    await _restore_runtime_settings()
    await reconciler.reconcile(is_startup=True)
    runner.start()
    reconcile_task = asyncio.create_task(_periodic_reconcile_loop(), name="periodic-reconcile")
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
        reconcile_task.cancel()
        await asyncio.gather(reconcile_task, return_exceptions=True)
        await notifier.stop_command_polling()
        await runner.stop()
        if isinstance(broker, (LiveBroker, AlpacaBroker)):
            await broker.close()
        await db.close()


app = FastAPI(title="Agentic Trading Desk API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class LoginRequest(BaseModel):
    password: str


class KillSwitchRequest(BaseModel):
    paused: bool


class ExecutionModeRequest(BaseModel):
    execution_mode: ExecutionMode


class MarketToggleRequest(BaseModel):
    cex_enabled: bool
    pm_enabled: bool


class TriggerRequest(BaseModel):
    symbol: str | None = None
    market: MarketType | None = None


class DeleteHistoryRequest(BaseModel):
    start_iso: str | None = None
    end_iso: str | None = None
    include_trades: bool = True
    include_equity: bool = True
    include_events: bool = True
    reset_account: bool = False


def require_auth(authorization: str | None = Header(default=None)) -> None:
    """Enforce Bearer token auth on /api/* when DASHBOARD_PASSWORD is set."""
    if not settings.dashboard_password.strip():
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="請先登入儀表板。")
    token = authorization.removeprefix("Bearer ").strip()
    if not verify_token(token, ACTIVE_AUTH_SECRET):
        raise HTTPException(status_code=401, detail="登入憑證無效或已過期，請重新登入。")


@app.post("/api/auth/login")
async def login(body: LoginRequest) -> dict[str, object]:
    """Exchange DASHBOARD_PASSWORD for a 7-day HMAC Bearer token."""
    expected = settings.dashboard_password.strip()
    if not expected:
        return {"auth_required": False, "token": ""}
    if not verify_password(body.password, expected):
        raise HTTPException(status_code=401, detail="密碼錯誤，請重試。")
    return {"auth_required": True, "token": issue_token(ACTIVE_AUTH_SECRET, 86400 * 7)}


@app.get("/health")
async def health() -> dict[str, object]:
    db_file = Path(settings.db_path)
    db_size_kb = round(db_file.stat().st_size / 1024.0, 2) if db_file.exists() else 0.0
    positions = await broker.list_open_positions()
    broker_type = (
        broker.broker_label
        if isinstance(broker, AlpacaBroker)
        else (f"ccxt-{settings.trading_mode.value}" if isinstance(broker, LiveBroker) else "paper")
    )
    return {
        "status": "ok",
        "mode": settings.trading_mode.value,
        "broker_provider": settings.broker_provider,
        "broker_type": broker_type,
        "auth_enabled": bool(settings.dashboard_password.strip()),
        "engine_mode": settings.engine_mode,
        "cex_exchange": settings.cex_exchange,
        "polymarket_enabled": settings.polymarket_enabled,
        "prediction_provider": settings.prediction_provider,
        "kalshi_env": settings.kalshi_env if kalshi_plugin is not None else None,
        "kalshi_trade_ready": kalshi_plugin.can_trade if kalshi_plugin is not None else False,
        "polymarket_live_enabled": settings.polymarket_live_enabled,
        "polymarket_markets": len(getattr(runner, "polymarket_quotes", {})),
        "reconcile_warnings": reconciler.last_warnings,
        "llm_order": ["groq", "gemini"],
        "groq_ready": llm_client.groq_enabled,
        "groq_model": settings.groq_model,
        "gemini_ready": llm_client.gemini_enabled,
        "llm_model": llm_client.model,
        "llm_ready": llm_client.enabled,
        "telegram_ready": notifier.enabled,
        "paused": runner.paused,
        "execution_mode": runner.execution_mode.value,
        "cex_trading_enabled": bool(getattr(runner, "cex_trading_enabled", True)),
        "pm_trading_enabled": bool(getattr(runner, "pm_trading_enabled", settings.polymarket_enabled)),
        "started_at": STARTED_AT,
        "uptime_seconds": int(time.monotonic() - STARTED_MONOTONIC),
        "open_positions": len(positions),
        "ws_clients": bus.subscriber_count,
        "db_size_kb": db_size_kb,
    }


@app.get("/api/snapshot", response_model=SnapshotResponse, dependencies=[Depends(require_auth)])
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
        cex_trading_enabled=bool(getattr(runner, "cex_trading_enabled", True)),
        pm_trading_enabled=bool(getattr(runner, "pm_trading_enabled", settings.polymarket_enabled)),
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


@app.post("/api/reconcile", dependencies=[Depends(require_auth)])
async def run_reconcile() -> dict[str, object]:
    """Manually trigger exchange-vs-SQLite two-way state reconciliation."""
    warnings = await reconciler.reconcile(is_startup=False)
    return {"status": "warnings" if warnings else "clean", "warnings": warnings}


@app.post("/api/control/markets", dependencies=[Depends(require_auth)])
async def set_market_toggles(body: MarketToggleRequest) -> dict[str, object]:
    """Toggle CEX and Prediction Market automated trading independently at runtime."""
    if hasattr(runner, "cex_trading_enabled"):
        runner.cex_trading_enabled = body.cex_enabled  # type: ignore[attr-defined]
    if hasattr(runner, "pm_trading_enabled"):
        runner.pm_trading_enabled = body.pm_enabled and settings.polymarket_enabled  # type: ignore[attr-defined]

    cex_on = bool(getattr(runner, "cex_trading_enabled", body.cex_enabled))
    pm_on = bool(getattr(runner, "pm_trading_enabled", body.pm_enabled))
    await db.set_runtime_setting("cex_trading_enabled", "true" if cex_on else "false")
    await db.set_runtime_setting("pm_trading_enabled", "true" if pm_on else "false")
    cex_text = "開啟" if cex_on else "關閉"
    pm_text = "開啟" if pm_on else "關閉"
    await bus.emit(
        FeedEvent(
            id=new_id("evt"),
            timestamp=utc_now_iso(),
            type="SYSTEM_STATUS",
            market=MarketType.SYSTEM,
            tag="市場開關",
            message=f"自動交易市場更新：CEX {cex_text} · 預測市場 {pm_text}",
            node_id=None,
            status=None,
            token_cost=0.0,
            data={
                "paused": runner.paused,
                "execution_mode": runner.execution_mode.value,
                "cex_trading_enabled": cex_on,
                "pm_trading_enabled": pm_on,
            },
        ),
        persist=True,
    )
    return {"cex_trading_enabled": cex_on, "pm_trading_enabled": pm_on}


@app.post("/api/trigger-now", dependencies=[Depends(require_auth)])
async def trigger_now(body: TriggerRequest | None = None) -> dict[str, object]:
    """Run one immediate real-market multi-agent analysis cycle without waiting for the timer."""
    if runner.paused:
        raise HTTPException(status_code=400, detail="Engine is paused by Kill Switch.")
    if not isinstance(runner, LiveCexOrchestrator):
        return {"status": "mock_mode_active"}
    target = body.symbol if body is not None else None
    requested_market = body.market if body is not None else None
    if requested_market is not None:
        market = requested_market
    elif runner.cex_trading_enabled:
        market = MarketType.CEX
    elif runner.pm_trading_enabled and settings.polymarket_enabled:
        market = MarketType.POLYMARKET
    else:
        raise HTTPException(status_code=400, detail="請先開啟至少一個交易市場（CEX 或預測市場）。")
    if market == MarketType.POLYMARKET and not settings.polymarket_enabled:
        raise HTTPException(status_code=400, detail="Polymarket 插件目前未啟用。")
    asyncio.create_task(runner.trigger_now(target, market))
    return {
        "status": "triggered",
        "market": market.value,
        "exchange": "polymarket" if market == MarketType.POLYMARKET else settings.cex_exchange,
        "symbol": target or "next",
    }


@app.post("/api/history/delete", dependencies=[Depends(require_auth)])
async def delete_history(body: DeleteHistoryRequest) -> dict[str, object]:
    """Delete selected history; in TESTNET with reset_account, reset all connected testnet exchanges."""
    if body.start_iso and body.end_iso and body.start_iso > body.end_iso:
        raise HTTPException(status_code=400, detail="開始時間不可晚於結束時間。")

    reset_target_equity: float | None = settings.initial_balance
    reset_target_cash: float | None = settings.initial_balance

    if body.reset_account:
        if settings.trading_mode == TradingMode.LIVE:
            raise HTTPException(
                status_code=400,
                detail="實盤模式禁止一鍵清倉重置，請於交易所手動平倉。",
            )
        async with reconciler._reconcile_lock:
            if settings.trading_mode == TradingMode.TESTNET:
                fresh_total_cash = 0.0
                fresh_total_equity = 0.0
                has_testnet_exchange = False

                try:
                    broker_reset = await broker.reset_testnet_account()
                except Exception as exc:
                    raise HTTPException(
                        status_code=502,
                        detail=f"清空主交易所測試網倉位失敗：{exc}",
                    ) from exc
                if broker_reset is not None:
                    has_testnet_exchange = True
                    fresh_total_cash += broker_reset.cash_usd
                    fresh_total_equity += broker_reset.equity_usd

                if kalshi_plugin is not None and kalshi_plugin.can_trade and kalshi_plugin.env == "demo":
                    has_testnet_exchange = True
                    try:
                        kalshi_reset = await kalshi_plugin.reset_demo_account()
                        fresh_total_cash += kalshi_reset.cash_usd
                        fresh_total_equity += kalshi_reset.equity_usd
                    except Exception as exc:
                        raise HTTPException(
                            status_code=502,
                            detail=f"清空 Kalshi Demo 持倉與掛單失敗：{exc}",
                        ) from exc

                if has_testnet_exchange and fresh_total_equity > 0:
                    reset_target_cash = round(fresh_total_cash, 2)
                    reset_target_equity = round(fresh_total_equity, 2)

            counts = await db.delete_history_range(
                start_iso=body.start_iso,
                end_iso=body.end_iso,
                include_trades=body.include_trades,
                include_equity=body.include_equity,
                include_events=body.include_events,
                reset_account=True,
                reset_initial_balance=reset_target_equity,
                reset_balance=reset_target_cash,
            )
            if hasattr(runner, "reset_runtime_state"):
                runner.reset_runtime_state()  # type: ignore[attr-defined]
        # Re-sync any unfillable weekend/after-hours residuals without altering initial_balance
        if settings.trading_mode == TradingMode.TESTNET:
            await reconciler.reconcile(is_startup=False)
        return {"status": "deleted", **counts}

    counts = await db.delete_history_range(
        start_iso=body.start_iso,
        end_iso=body.end_iso,
        include_trades=body.include_trades,
        include_equity=body.include_equity,
        include_events=body.include_events,
        reset_account=False,
        reset_initial_balance=reset_target_equity,
        reset_balance=reset_target_cash,
    )
    return {"status": "deleted", **counts}


@app.post("/api/tickets/{ticket_id}/approve", dependencies=[Depends(require_auth)])
async def approve_ticket(ticket_id: str) -> dict[str, object]:
    ticket = await db.get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"Ticket not found: {ticket_id}")

    balance, initial_balance, daily_llm_cost = await db.get_account_state()
    equity = await broker.compute_equity()
    open_positions = await broker.list_open_positions()
    risk = evaluate_trade_risk(
        market=ticket.market,
        symbol=ticket.symbol,
        size_usd=ticket.size_usd,
        entry_price=ticket.entry_price,
        stop_loss=ticket.stop_loss,
        take_profit=ticket.take_profit,
        min_notional_usd=5.0 if ticket.market == MarketType.POLYMARKET else 1.0,
        balance_usd=balance,
        equity_usd=equity,
        initial_balance_usd=initial_balance,
        daily_llm_cost_usd=daily_llm_cost,
        consecutive_api_errors=int(getattr(runner, "_consecutive_api_errors", 0)),
        open_positions=open_positions,
        config=risk_config,
        side=ticket.side,
    )
    if not risk.approved:
        await bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="STEP_BLOCKED",
                market=ticket.market,
                tag="風控複檢攔截",
                message=f"核准工單 {ticket_id} 被攔截：{risk.reason}",
                node_id="risk",
                status=None,
                token_cost=0.0,
                data={},
            ),
            persist=True,
        )
        raise HTTPException(status_code=400, detail=risk.reason)

    try:
        position = await broker.approve_ticket(ticket_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"交易所下單異常：{exc}") from exc
    await notifier.send(
        f"[人工核准成交] {position.symbol} ${position.size_usd:.0f} @ ${position.entry_price:,.2f}"
    )
    return {"status": "approved", "position": position.model_dump()}


@app.post("/api/tickets/{ticket_id}/reject", dependencies=[Depends(require_auth)])
async def reject_ticket(ticket_id: str) -> dict[str, object]:
    try:
        ticket = await broker.reject_ticket(ticket_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "rejected", "ticket": ticket.model_dump()}


@app.post("/api/kill-switch", dependencies=[Depends(require_auth)])
async def toggle_kill_switch(body: KillSwitchRequest) -> dict[str, object]:
    await _set_kill_switch_state(body.paused, "Web UI")
    msg = (
        "Kill Switch 已啟動：引擎已暫停掃描與下單。"
        if body.paused
        else "引擎已恢復模擬盤運行。"
    )
    await notifier.send(f"[Agentic Trading] {msg}")
    return {"paused": runner.paused}


@app.post("/api/execution-mode", dependencies=[Depends(require_auth)])
async def set_execution_mode(body: ExecutionModeRequest) -> dict[str, object]:
    runner.execution_mode = body.execution_mode
    await db.set_runtime_setting("execution_mode", body.execution_mode.value)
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
async def websocket_endpoint(
    websocket: WebSocket,
    token: str | None = Query(default=None),
) -> None:
    if settings.dashboard_password.strip() and not verify_token(token or "", ACTIVE_AUTH_SECRET):
        await websocket.close(code=4401, reason="Unauthorized")
        return
    await websocket.accept()
    try:
        async for event in bus.subscribe():
            await websocket.send_json(event.model_dump())
    except WebSocketDisconnect:
        return
