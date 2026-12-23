<h1 align="center">Agentic Trading Desk</h1>

<p align="center">
  <strong>A 24/7 Dual-Market (Crypto CEX + Polymarket) Multi-Agent Trading Desk with Real-Time Visual Decision Pipelines &amp; Deterministic Risk Guardrails</strong>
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

1. **Unified Dual-Market Architecture**: Supports both **Crypto Spot Exchanges (CEX, default Binance.US)** and **Prediction Markets (Polymarket)** via isolated market plugins sharing one ledger, equity curve, and risk engine.
2. **Real-Time Animated Decision Transparency**: Visualizes every internal step (`Free Filter → Market Analyst → 1-Round Bull/Bear Debate → Chief PM → Deterministic Risk Check → Ticket / Execution`) in a live browser dashboard.
3. **Deterministic Safety Boundaries**: LLMs only output Pydantic-validated proposals and **never** have direct order execution authority. `TRADING_MODE` (`paper | testnet | live`) is locked server-side in `.env`, while the web UI provides human-in-the-loop **Execution Tickets** and an instant **Kill Switch**.

---

## Key Features

- **4 Visual Dashboard Modules**
  - **Animated Decision Pipeline (React Flow)**: Highlights each active agent node in real time; click any node to inspect its reasoning, or see red-light risk rejections with plain explanations.
  - **Position Seatbelt Cards (Framer Motion)**: Live sliding Stop-Loss / Take-Profit progress bars supporting both CEX spot positions and Polymarket binary contracts (`$0.01–$0.99`, YES/NO badges, expiry countdown).
  - **Live Activity Feed & Trade Ledger**: Human-readable event cards, open/close fill history, and date-range history cleanup / account reset.
  - **Dual-Market Live Ticker & Equity Dashboard (Recharts)**: Real-time Binance.US crypto quotes (3s) + top liquid Polymarket binary events (15s), each with one-click **Analyze** triggers.
- **Cost-Optimized Tiered LLM Pipeline**
  - Pure-Python trigger filters skip quiet markets for `$0`.
  - Primary LLM: **Groq Free Tier (`openai/gpt-oss-20b`, `$0.00`)**, with automatic fallback to **Google Gemini (`gemini-3.5-flash-lite`)**.
- **Pure-Python Deterministic Risk & Circuit Breakers**
  - Single-trade risk cap (10%), combined CEX + Polymarket exposure cap (50%), `min_notional` enforcement, duplicate-symbol blocking, and Polymarket `$0.01–$0.99` price bounds.
  - Daily drawdown breaker (`-5%`), consecutive API failure breaker, and daily LLM budget cap.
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
├── diagrams/                     # Architecture & dataflow diagrams (.mmd / .svg / .png / .excalidraw)
├── roadmap.md                    # Detailed phased implementation roadmap
├── backend/                      # Python 3.11+ / FastAPI / SQLite / WebSocket
│   ├── adapters/
│   │   ├── models.py             # Unified Pydantic domain models
│   │   ├── cex_plugin.py         # Binance.US free public quotes & indicators (ccxt.async_support)
│   │   └── polymarket_plugin.py  # Polymarket Gamma/CLOB public odds + Google News RSS
│   ├── agents/
│   │   ├── trigger.py            # Free pure-Python dual-market trigger filters
│   │   ├── llm_client.py         # Tiered Groq primary → Gemini fallback structured client
│   │   └── orchestrator.py       # Dual-market multi-agent pipeline orchestrator
│   ├── core/
│   │   ├── risk_manager.py       # Pure-Python deterministic risk engine & circuit breakers
│   │   ├── paper_broker.py       # Paper ledger, ticket approval state machine & auto TP/SL
│   │   ├── alpaca_broker.py      # US-compliant Alpaca Paper ($100k fake money) / Live crypto broker
│   │   ├── live_broker.py        # CCXT Testnet/Live broker with native exchange hard stop-loss
│   │   ├── reconciler.py         # Startup & manual exchange-vs-SQLite reconciliation
│   │   ├── auth.py               # HMAC-SHA256 dashboard authentication
│   │   ├── database.py           # Async SQLite (WAL) persistence & reflective memory
│   │   ├── event_bus.py          # WebSocket fan-out event bus
│   │   └── notifier.py           # Telegram alerts & two-way remote commands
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
- [x] **Phase 4 (Core & Infra)**: `LiveBroker` with native CEX hard stop-loss, startup `ExchangeReconciler`, HMAC dashboard login (`LoginGate`), Docker + Caddy HTTPS stack, SQLite hot backup, and safety test suite *(operational 7d Testnet -> micro-live rollout pending)*

---

## Disclaimer

This software defaults to Paper Trading (`TRADING_MODE=paper`) and is provided for educational and research purposes only. It is not financial advice. Trading cryptocurrencies and prediction markets involves substantial risk of loss; always verify compliance with local regulations before enabling live trading.
