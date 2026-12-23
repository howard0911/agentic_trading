<h1 align="center">Agentic Trading Desk</h1>

<p align="center">
  <strong>A 24/7 Multi-Market (Crypto CEX + US Stocks/Inverse ETFs + Kalshi / Polymarket) Multi-Agent Trading Desk with Institutional Carbon UI, Binomial/BS Quant Pricing, Native Bracket Stop-Loss &amp; Two-Way Sync</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Language-English-0ea5e9?style=for-the-badge" alt="English" />
  <a href="./README.zh-TW.md">
    <img src="https://img.shields.io/badge/語言-切換至繁體中文-1e293b?style=for-the-badge" alt="切換至繁體中文" />
  </a>
</p>

---

## What Is This Project?

Most automated trading bots are opaque black boxes that dump raw terminal logs—making it hard for beginners to understand *why* a trade happened, while risking unguarded LLM hallucinations.

**Agentic Trading Desk** is a **transparent, beginner-friendly, 24/7 dual-market multi-agent trading system** built with production safety guardrails from day one:

1. **Unified Multi-Market Architecture**: Supports **Crypto Spot (8 pairs via Binance.US batch feed)**, **US Stocks & Inverse ETFs (`SPY, QQQ, NVDA, TSLA, COIN, MSTR, BITI, SH, SQQQ` via free Alpaca IEX + Alpaca Paper/Live)**, and **Prediction Markets (`PREDICTION_PROVIDER=kalshi|polymarket`: US CFTC-regulated Kalshi Demo/Live V2 or Polymarket read-only)** sharing one ledger, equity curve, and risk engine.
2. **Real-Time Animated Decision Transparency**: Visualizes every internal step (`Free Filter → 5-Layer CEX / $0 Binomial+BS Quant or Superforecasting Analyst → 1-Round Bull/Bear Debate → Chief PM → Deterministic Risk Check → Execution Gate → Post-Trade Reflector`) in an institutional carbon terminal dashboard.
3. **Deterministic Safety, Native Bracket SL & Persistent Controls**: LLMs only output Pydantic-validated proposals and **never** have direct order execution authority. US stock/ETF entries attach native Alpaca GTC Bracket Stop-Loss/Take-Profit orders, runtime switches (`Kill Switch`, `Execution Mode`, `CEX`/`Prediction` toggles) persist in SQLite across restarts, and `TRADING_MODE` (`paper | testnet | live`) stays locked server-side in `.env`.

---

## Key Features

- **Institutional Carbon Terminal UI (`IBM Plex` + `Noto Sans TC`)**
  - **Animated 8-Node Decision Pipeline (React Flow)**: Live scanning bars and flowing edges highlight each active agent node in real time; click any node to inspect its reasoning, confidence, and cost.
  - **Runtime Market Toggles & One-Click Sync**: Toggle **CEX** and **Prediction Market** automated trading independently from the header, or click **Sync** to reconcile balances/positions immediately.
  - **Position Seatbelt Cards (Framer Motion)**: Live Stop-Loss / Take-Profit rails supporting both CEX spot positions and Kalshi / Polymarket binary contracts (`$0.01–$0.99`, YES/NO badges, expiry countdown).
  - **Multi-Market Watchlist, Activity Tape & Trade Ledger**: Live batch-polled quotes for 8 Crypto pairs (`BTC, ETH, SOL, DOGE, AVAX, LINK, XRP, AAVE`), 9 US Stocks/Inverse ETFs (`SPY, QQQ, NVDA, TSLA, COIN, MSTR, BITI, SH, SQQQ`), and 6 active prediction events (prioritizing live orderbooks), each with one-click **Analyze** triggers.
- **Win-Rate Quant & Risk Guardrails**
  - **Pure-Python Binomial Tree + Black-Scholes Binary Pricer (`$0` LLM)**: Automatically prices crypto price-threshold prediction markets using realized volatility and 100-step CRR binomial trees before invoking any LLM.
  - **Trailing Stop & Anti-Wick Protection**: Long/short trailing stop (`+1.5%` breakeven lock, `+3.0%` 1.5% trail), 4h `DOWNTREND` gate, 30-minute stop-loss cooldown, ATR anti-wick stop-loss, `MAX_OPEN_POSITIONS=5` cap, and native Alpaca GTC Bracket orders for US stocks/ETFs.
  - **Universal Testnet Reset**: One-click Testnet liquidation cancels all open orders, closes crypto/stock/inverse-ETF (including after-hours limit orders) and Kalshi Demo positions, and resets PnL cleanly to `$0.00`.
- **5-Layer Free CEX Intelligence + Post-Trade Reflector Agent**
  - Top-Mover active scanning automatically targets the most active non-held coin instead of blind rotation.
  - Free CEX snapshot combines **15m/1h/4h trends**, **4h support/resistance & ATR(14)%**, **Top-10 orderbook spread & bid/ask imbalance**, **BTC macro regime**, **Crypto Fear & Greed Index**, and **live coin Google News RSS**.
  - **Post-Trade Reflector Agent**: Runs asynchronously after every closed position (TP/SL or external close), distilling one reusable lesson into SQLite `trade_lessons` for future Chief PM decisions.
- **Cost-Optimized Multi-Model Free LLM Pool**
  - Pure-Python trigger filters skip quiet markets for `$0`.
  - Primary pool rotates across **Groq Free Tier models (`openai/gpt-oss-20b` → `qwen/qwen3.8-27b` → `openai/gpt-oss-120b`, `$0.00`)** with automatic HTTP 429 `retry-after` cooldowns, falling back seamlessly to **Google Gemini (`gemini-3.5-flash-lite`)**.
- **Continuous Two-Way Exchange Sync & Deterministic Risk**
  - Background `ExchangeReconciler` syncs Alpaca + Kalshi cash balances, external opens, and external closes every 20 seconds (while protecting resting Kalshi orders) and broadcasts live updates over WebSocket.
  - Single-trade risk cap (10%), combined exposure cap (50%), `min_notional` enforcement, Kalshi cash-proportion sizing, `$0.01–$0.99` binary bounds, daily drawdown breaker (`-5%`), API failure breaker, and daily LLM budget cap.
- **Two-Way Telegram Remote Control**
  - Instant alerts for pending tickets, fills, auto-closes, and circuit breakers, plus remote commands: `/status`, `/stop`, `/resume`, `/help`.

---

## Architecture & Dataflow

Inspired by four open-source patterns: **isolated market tool plugins** (`solana-agent-kit` V2), **Execution Ticket safety gates** (`PumpDesk`), **structured 1-round debate + SQLite reflective memory** (`TradingAgents`), and **Superforecasting probability edge estimation** (`Polymarket Agents`).

### System Architecture
![System Architecture](./diagrams/architecture.png)

### Real-Time Dataflow
![Realtime Dataflow](./diagrams/dataflow.png)

---

## Project Structure

```text
small_auto_trade/
├── .github/workflows/ci.yml      # Automated CI (13 backend unit tests + frontend typecheck)
├── diagrams/                     # Architecture & dataflow diagrams (.mmd / .svg / .png / .excalidraw)
├── roadmap.md                    # Detailed phased implementation roadmap
├── backend/                      # Python 3.11+ / FastAPI / SQLite / WebSocket
│   ├── adapters/
│   │   ├── models.py             # Unified Pydantic domain models
│   │   ├── cex_plugin.py         # Binance.US batch tickers + 5-layer intel (15m/1h/4h, orderbook, ATR, BTC, F&G, news)
│   │   ├── alpaca_stock_plugin.py# Free Alpaca IEX US stock/inverse-ETF quotes, snapshots & market clock
│   │   ├── kalshi_plugin.py      # US CFTC-regulated Kalshi Demo/Live V2 orders (Ed25519 / RSA-PSS)
│   │   └── polymarket_plugin.py  # Polymarket Gamma/CLOB public odds + Google News RSS
│   ├── agents/
│   │   ├── trigger.py            # Free pure-Python multi-market trigger filters & 4h trend gate
│   │   ├── binary_pricer.py      # $0 pure-Python CRR Binomial Tree + Black-Scholes binary option pricer
│   │   ├── llm_client.py         # Groq multi-model 429-rotation pool → Gemini fallback
│   │   ├── cex_pipeline.py       # Crypto & US-Stock/Inverse-ETF analysis, debate, CIO & risk pipeline
│   │   ├── pm_pipeline.py        # Prediction Market quant fast-path & Superforecasting LLM pipeline
│   │   ├── reflector.py          # Post-Trade Reflector Agent (SQLite trade_lessons)
│   │   └── orchestrator.py       # Lightweight scheduler, batch price loop & pipeline coordinator
│   ├── core/
│   │   ├── risk_manager.py       # Pure-Python deterministic risk engine, max-position cap & breakers
│   │   ├── paper_broker.py       # Paper ledger, ticket approval, long/short trailing stop & auto TP/SL
│   │   ├── alpaca_broker.py      # Alpaca Paper/Live broker with GTC Bracket SL/TP & universal Testnet reset
│   │   ├── live_broker.py        # CCXT Testnet/Live broker with native exchange hard stop-loss
│   │   ├── reconciler.py         # Startup + 20s continuous two-way sync, auto-dedupe & Kalshi resting lock
│   │   ├── auth.py               # HMAC-SHA256 dashboard authentication
│   │   ├── database.py           # Async SQLite (WAL) persistence, runtime_settings & reflective memory
│   │   ├── event_bus.py          # WebSocket fan-out event bus
│   │   └── notifier.py           # Telegram alerts & two-way remote commands
│   ├── tests/test_phase4_safety.py # 13 automated safety & regression tests
│   ├── scripts/soak_check.py     # Long-running soak health check script
│   └── server.py                 # FastAPI REST + WebSocket server
└── frontend/                     # Next.js 15 / Tailwind / Zustand / React Flow / Framer Motion
    └── src/
        ├── store/useBotStore.ts  # Initial snapshot hydration + WS exponential backoff reconnect
        └── components/           # ModeBanner, EquityHeader, MarketTickerBar, PipelineFlow,
                                  # TicketModal, PositionCard, LiveFeed, TradeHistory
```

---

## Quick Start

### Prerequisites
- Python 3.11+ ([`uv`](https://docs.astral.sh/uv/) recommended)
- Node.js 20+ and `npm`

### 1. Configure Backend Environment
```bash
cd backend
cp .env.example .env
```
Add your free `GROQ_API_KEY` (and optionally `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID`) in `backend/.env`.
> Switch execution brokers in one line via `BROKER_PROVIDER=paper | alpaca | ccxt` (`paper` = local SQLite ledger; `alpaca` = free US-compliant `$100,000` Alpaca Paper Trading real API orders or Live; `ccxt` = Binance/Kraken Testnet or Live).

### 2. Run Backend (Port 8000)
```bash
cd backend
uv sync
uv run uvicorn server:app --host 127.0.0.1 --port 8000 --reload
```

### 3. Run Frontend (Port 3000)
```bash
cd frontend
npm install
npm run dev
```
Open **http://localhost:3000** in your browser. For a beginner-friendly step-by-step walkthrough (Traditional Chinese), see [USER_GUIDE.md](./USER_GUIDE.md).

### 4. 24/7 VPS Deployment (Docker + Automatic HTTPS)
```bash
# Set DOMAIN, DASHBOARD_PASSWORD, and AUTH_SECRET before launching on a public VPS
DOMAIN=trade.yourdomain.com docker compose up -d --build
```
- `Caddyfile` automatically provisions Let's Encrypt HTTPS certificates and reverse-proxies `/api/*`, `/ws`, and the Next.js frontend.
- Schedule daily SQLite hot backups via cron: `python backend/scripts/backup_sqlite.py --db ./backend/var/trading_desk.db --out ./backend/var/backups`.

---

## Roadmap Status

See [roadmap.md](./roadmap.md) for the full phased plan:

- [x] **Phase 0**: Monorepo skeleton, unified Pydantic contracts, and `Broker` / `Reconciler` abstractions
- [x] **Phase 1**: Zero-API mock-driven animated multi-agent dashboard and ticket approval loop
- [x] **Phase 2**: Live Binance.US market feed, tiered Groq/Gemini 3-agent pipeline, pure-Python risk & circuit breakers, and two-way Telegram bot
- [x] **Phase 3**: Polymarket read-only Gamma/CLOB plugin, Google News Superforecasting agent, binary contract UI, and unified dual-market exposure risk
- [x] **Phase 4 (Core, Infra & Two-Way US Testnet)**: `AlpacaBroker` + `KalshiPlugin` V2 (`Ed25519`/RSA) + `LiveBroker`, 20s continuous two-way `ExchangeReconciler`, 5-layer CEX intel + Top-Mover scanner + Post-Trade Reflector, Groq multi-model 429 rotation, institutional carbon UI with dual-market toggles, HMAC login (`LoginGate`), Docker + Caddy HTTPS, SQLite hot backup, and safety test suite *(operational 7d Testnet -> micro-live rollout pending)*

---

## Disclaimer

This software defaults to Paper Trading (`TRADING_MODE=paper`) and is provided for educational and research purposes only. It is not financial advice. Trading cryptocurrencies and prediction markets involves substantial risk of loss; always verify compliance with local regulations before enabling live trading.
