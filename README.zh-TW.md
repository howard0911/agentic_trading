<h1 align="center">Agentic Trading Desk</h1>

<p align="center">
  <strong>24/7 多市場（加密貨幣 CEX + 美股／反向 ETF + Kalshi / Polymarket 預測市場）Multi-Agent 自動交易桌、二項樹數學定價、交易所原生硬停損與雙向即時對帳系統</strong>
</p>

<p align="center">
  <a href="./README.md">
    <img src="https://img.shields.io/badge/Language-Switch%20to%20English-1e293b?style=for-the-badge" alt="Switch to English" />
  </a>
  <img src="https://img.shields.io/badge/語言-繁體中文-0ea5e9?style=for-the-badge" alt="繁體中文" />
</p>

---

## 我想做什麼？（專案目標）

大多數自動交易機器人對新手來說都像一個「黑盒子」——只會吐出冰冷的終端機 Log，根本看不懂 Bot 為什麼買、為什麼沒買，也擔心 AI 產生幻覺亂下單。

**Agentic Trading Desk** 的目標，是打造一套**新手看得懂、同時具備 24/7 實盤安全底線**的雙市場自動化交易系統：

1. **多市場美國合規同台運作**：支援**加密貨幣（Binance.US 批次公開行情，8 幣種）**、**美股與反向 ETF（`SPY, QQQ, NVDA, TSLA, COIN, MSTR, BITI, SH, SQQQ`，免費 Alpaca IEX 行情 + Alpaca Paper/Live 真實 API 撮合）**，以及**預測市場（一行切換 `PREDICTION_PROVIDER=kalshi|polymarket`：美國 CFTC 合規 Kalshi Demo/Live V2 真下單或 Polymarket 唯讀）**，共享同一套帳戶淨值、帳本與風控。
2. **把 AI 與量化定價思考過程演給你看**：以低雜訊「機構碳黑終端」介面，即時呈現「免費濾網 → 5 大維度分析師 / `$0` 二項樹+Black-Scholes 數學定價 → 多空 1 輪辯論 → 決策主腦 → 純程式風控 → 執行閘門 → 盤後覆盤官」每一步。
3. **確定性安全底線、原生硬停損與重啟持久化**：LLM 只負責產出結構化提案 JSON，**永遠無權直接下單或繞過停損**；美股／反向 ETF 開倉自動掛上 Alpaca 交易所原生 GTC Bracket 停損停利單；網頁端開關（Kill Switch、工單/自動模式、CEX/預測市場開關）全面持久化至 SQLite，重啟後端不遺失。

---

## 核心特色

- **機構碳黑終端介面（`IBM Plex` + `Noto Sans TC` 統一繁中字體）**
  - **8 節點動態決策流水線（React Flow）**：執行中節點底部顯示即時掃描光條與流動連線動畫，點擊任一節點即可查看白話推理、信心度與花費。
  - **雙市場獨立開關與一鍵同步**：頂部指令列可隨時獨立開關 **CEX** 與 **預測市場** 自動交易，並可點「同步」立即與交易所對帳。
  - **持倉安全帶（Framer Motion）**：極細 4px 停損／停利進度軌與即時滑動游標，支援 CEX 幣價與 Kalshi / Polymarket 二元合約（`$0.01–$0.99`、YES/NO 標籤、到期倒數）。
  - **多市場緊湊報價表與交易日誌**：透過批次 API（Binance.US 請求量減少 87.5%）同步監控 8 個主流加密幣種、9 檔美股／反向 ETF（`SPY, QQQ, NVDA, TSLA, COIN, MSTR, BITI, SH, SQQQ`）與 6 個活躍預測市場，每列支援一鍵「分析 →」。
- **勝率強化與量化定價引擎**
  - **純 Python 二項樹 + Black-Scholes 數學定價（`$0` LLM）**：遇到加密貨幣價格門檻類預測市場時，先以 100 步 CRR 二項樹與 Black-Scholes 算出精準公允勝率與 Edge，無需花費 LLM 額度。
  - **多空移動停損 & 交易所原生硬停損**：浮盈 `+1.5%` 鎖保本、`+3.0%` 啟動 1.5% 移動停損；搭配 4h 空頭過濾、30 分鐘停損冷卻、ATR 防插針停損、最多 5 筆持倉上限，以及美股／反向 ETF 原生 Alpaca GTC Bracket 單（電腦斷線或關機依然有效）。
  - **全域 Testnet 一鍵清倉歸零**：清除歷史時勾選重置帳戶，會自動取消所有掛單、平倉多空加密貨幣／美股／盤後反向 ETF 與 Kalshi Demo 持倉，並將損益歸零重測策略。
- **CEX 5 大免費情報 + 擇優掃描 + 盤後覆盤官（Reflector）**
  - **擇優掃描（Top Mover）**：自動跳過已持倉與剛分析幣種，直接鎖定當下動能最活躍的幣進場分析。
  - **5 大免費加密情報（`$0`）**：結合 **15m/1h/4h 多時間框架**、**4h 支撐壓力與 ATR(14)%**、**前 10 檔盤口價差與買賣失衡**、**BTC 大盤連動**、**恐懼貪婪指數**與 **幣種即時新聞**。
  - **盤後覆盤官（Reflector Agent）**：每當持倉停利／停損或外部平倉時，背景提煉 1 條可執行教訓存入 SQLite `trade_lessons`，供下次決策主腦學習參考。
- **Groq 多模型免費輪替池 + 429 自動冷卻**
  - 免費 Python 異動濾網先過濾平盤，不浪費 API 額度。
  - 主力自動輪替 **Groq Free Tier 多顆模型（`openai/gpt-oss-20b` → `qwen/qwen3.8-27b` → `openai/gpt-oss-120b`，合計 300 次/天免費）**，撞 429 自動依 `retry-after` 冷卻並秒切下一顆，全數冷卻時無縫降級至 **Google Gemini（`gemini-3.5-flash-lite`）**。
- **每 20 秒雙向即時對帳與純 Python 風控**
  - `ExchangeReconciler` 每 20 秒背景雙向同步 Alpaca + Kalshi 餘額、外部開倉與外部平倉（並保護 Kalshi 排隊掛單不被誤關），自動寫入成交紀錄並透過 WebSocket 即時更新畫面。
  - 單筆倉位上限（10%）、雙市場合併總曝險上限（50%）、Kalshi 現金比例保護、`min_notional`、單日虧損熔斷（`-5%`）、API 連續失敗熔斷與每日 LLM 預算上限熔斷。
- **Telegram 雙向遠端監控**
  - 待審工單、成交、自動平倉與熔斷即時推播至手機，並支援遠端指令：`/status`、`/stop`、`/resume`、`/help`。

---

## 系統架構與資料流

借鏡 4 個開源設計：**工具隔離（`solana-agent-kit` V2）**、**工單閘門與安全邊界（`PumpDesk`）**、**固定管線 1 輪辯論 + SQLite 反思記憶（`TradingAgents`）**、**預測市場獨立情報分析（`Polymarket Agents`）**。

### 系統架構圖
![System Architecture](./diagrams/architecture.png)

### 即時資料流圖
![Realtime Dataflow](./diagrams/dataflow.png)

---

## 專案結構

```text
small_auto_trade/
├── .github/workflows/ci.yml      # GitHub Actions CI（後端 13 項回歸測試 + 前端型別檢查）
├── diagrams/                     # 架構圖與資料流圖 (.mmd / .svg / .png / .excalidraw)
├── roadmap.md                    # 完整分階段實作路線圖
├── backend/                      # Python 3.11+ / FastAPI / SQLite / WebSocket
│   ├── adapters/
│   │   ├── models.py             # 統一 Pydantic 資料模型
│   │   ├── cex_plugin.py         # Binance.US 批次報價 + 5 大免費情報（15m/1h/4h、盤口、ATR、BTC、恐懼指數、新聞）
│   │   ├── alpaca_stock_plugin.py# 免費 Alpaca IEX 美股／反向 ETF 即時報價、快照與開盤時段偵測
│   │   ├── kalshi_plugin.py      # 美國 CFTC 合規 Kalshi Demo/Live V2 下單（Ed25519 / RSA-PSS）
│   │   └── polymarket_plugin.py  # Polymarket Gamma/CLOB 免費公開賠率 + Google News RSS
│   ├── agents/
│   │   ├── trigger.py            # 免費 Python 多市場異動濾網與 4h 趨勢閘門
│   │   ├── binary_pricer.py      # $0 純 Python CRR 二項樹 + Black-Scholes 二元定價器
│   │   ├── llm_client.py         # Groq 多模型 429 輪替池 → Gemini 備援
│   │   ├── cex_pipeline.py       # 加密貨幣 + 美股／反向 ETF 分析、辯論、CIO 與風控管線
│   │   ├── pm_pipeline.py        # 預測市場量化定價快車道 + Superforecasting LLM 管線
│   │   ├── reflector.py          # 盤後覆盤官（Reflector Agent，寫入 SQLite trade_lessons）
│   │   └── orchestrator.py       # 輕量排程器、批次報價迴圈與狀態協調器
│   ├── core/
│   │   ├── risk_manager.py       # 純 Python 確定性風控、持倉上限與熔斷器
│   │   ├── paper_broker.py       # 模擬盤帳本、工單審核、多空移動停損與自動平倉
│   │   ├── alpaca_broker.py      # Alpaca Paper/Live 引擎（含美股 GTC Bracket 硬停損與全域 Testnet 重置）
│   │   ├── live_broker.py        # CCXT Testnet/Live 實盤引擎（含交易所原生硬停損）
│   │   ├── reconciler.py         # 開機 + 每 20 秒持續雙向對帳、防重複持倉去重與 Kalshi 掛單保護
│   │   ├── auth.py               # HMAC-SHA256 儀表板登入驗證
│   │   ├── database.py           # 非同步 SQLite (WAL) 持久化、runtime_settings 與復盤記憶
│   │   ├── event_bus.py          # WebSocket 事件廣播匯流排
│   │   └── notifier.py           # Telegram 告警推播與雙向遠端指令
│   ├── tests/test_phase4_safety.py # 13 項核心安全與回歸測試
│   ├── scripts/soak_check.py     # 長時掛機健康檢查腳本
│   └── server.py                 # FastAPI REST + WebSocket 伺服器
└── frontend/                     # Next.js 15 / Tailwind / Zustand / React Flow / Framer Motion
    └── src/
        ├── store/useBotStore.ts  # 啟動快照恢復 + WS 指數退避重連
        └── components/           # ModeBanner, EquityHeader, MarketTickerBar, PipelineFlow,
                                  # TicketModal, PositionCard, LiveFeed, TradeHistory
```

---

## 快速開始（Quick Start）

### 1. 環境需求
- Python 3.11+（建議使用 [`uv`](https://docs.astral.sh/uv/)）
- Node.js 20+ 與 `npm`

### 2. 設定後端環境變數
```bash
cd backend
cp .env.example .env
```
在 `backend/.env` 中填入你的免費 `GROQ_API_KEY`（選填 `GEMINI_API_KEY` 作為備援、`TELEGRAM_BOT_TOKEN` 與 `TELEGRAM_CHAT_ID` 啟用手機推播）。
> 透過 `BROKER_PROVIDER=paper | alpaca | ccxt` 一行切換下單引擎：`paper`（本機模擬帳本）、`alpaca`（美國合規免費 `$100,000` 官方假錢真 API 下單或實盤）、`ccxt`（Binance/Kraken Testnet 或實盤）。

### 3. 啟動後端（Port 8000）
```bash
cd backend
uv sync
uv run uvicorn server:app --host 127.0.0.1 --port 8000 --reload
```

### 4. 啟動前端（Port 3000）
```bash
cd frontend
npm install
npm run dev
```
打開瀏覽器前往 **http://localhost:3000** 即可開始使用。完整新手操作教學請參考 [小白使用說明書（USER_GUIDE.md）](./USER_GUIDE.md)。

### 5. 24/7 雲端 VPS 部署（Docker + Caddy 自動 HTTPS）
```bash
# 上線至公網 VPS 前，請先在 backend/.env 設定 DASHBOARD_PASSWORD 與 AUTH_SECRET
DOMAIN=trade.yourdomain.com docker compose up -d --build
```
- `Caddyfile` 會自動申請 Let's Encrypt HTTPS 憑證並反向代理 `/api/*`、`/ws` 與前端頁面。
- 建議在 VPS crontab 加入每日熱備份：`python backend/scripts/backup_sqlite.py --db ./backend/var/trading_desk.db --out ./backend/var/backups`。

---

## 開發進度（Roadmap）

詳細規劃請見 [roadmap.md](./roadmap.md)：

- [x] **Phase 0**：專案骨架、統一資料模型與 Broker 抽象層
- [x] **Phase 1**：Mock 驅動的完整多 Agent 視覺化控制台與工單閉環
- [x] **Phase 2**：接入 Binance.US 真實行情、Groq/Gemini 多 Agent 管線、純 Python 熔斷器與 Telegram 雙向指令
- [x] **Phase 3**：外掛 Polymarket 預測市場（Gamma/CLOB 免費公開行情 + Google News Superforecasting 勝率分析 + 雙市場統一風控）
- [x] **Phase 4（核心、基礎設施與雙向合規測試網）**：`AlpacaBroker` + `KalshiPlugin` V2（Ed25519/RSA）+ `LiveBroker`、每 20 秒雙向持續對帳 `ExchangeReconciler`、CEX 5 大情報 + 擇優掃描 + 盤後覆盤官、Groq 多模型 429 輪替、機構碳黑前端與雙市場獨立開關、儀表板登入、Docker + Caddy HTTPS、SQLite 熱備份與安全自動化測試（*營運階段：7 天 Testnet → 微額實盤待執行*）

---

## 免責聲明

本專案目前預設運行於模擬盤（`TRADING_MODE=paper`），僅供學習、研究與系統架構驗證使用，不構成任何投資建議。加密貨幣與預測市場交易具有高風險，未來若啟用實盤模式，請務必自行評估風險與所在地法規限制。
