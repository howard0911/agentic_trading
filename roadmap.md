# 24/7 全天候 Multi-Agent 雙市場自動交易系統 Roadmap

本專案最終目標：打造一套能**串接真實交易市場、24/7 全天候無人值守自動交易**（主流加密貨幣 CEX + Polymarket 預測市場），同時具備**新手看得懂的即時動畫監控與遠端緊急煞車**的生產級交易系統。

---

## 一、核心架構參考與 24/7 安全底線

### 1. 借鏡 4 個開源專案的核心設計
1. **工具隔離（`sendaifun/solana-agent-kit` V2）**：CEX（`ccxt`）與 Polymarket（`py-clob-client`）拆成獨立 Plugin，只掛載給對應的市場分析 Agent，避免 LLM Context 膨脹與參數幻覺。
2. **安全邊界與可選工單閘門（`swcstudiospace/PumpDesk`）**：支援「工單人工核准（Ticket Mode）」與「全自動（Auto Mode）」；實盤開關鎖死在後端 `.env`（`TRADING_MODE=paper|testnet|live`），網頁絕不提供一鍵切實盤，只保留遠端 **Kill Switch**。
3. **固定管線 + 多空 1 輪辯論 + 反思記憶（`TauricResearch/TradingAgents`）**：用「免費 Python 濾網 → 市場分析 Agent → Bull vs Bear 1 輪辯論 → Chief 決策主腦」取代昂貴的自由聊天，並透過 SQLite `agent_runs` 累積復盤記憶。
4. **雙市場獨立分析邏輯（`Polymarket Agents`）**：CEX 跑量價與技術指標；Polymarket 跑新聞情報與 Superforecasting 勝率估算，僅在決策主腦、風控與事件流層統一格式。

### 2. 24/7 無人值守實盤的 6 條保命線
1. **純程式風控一票否決**：LLM 只輸出結構化提案 JSON（Pydantic 驗證），永遠無權直接下單或繞過停損；倉位上限、`min_notional`、每日最大虧損與 LLM 預算上限全由純 Python `RiskManager` 執行。
2. **雲端常駐（Docker + VPS）**：後端引擎部署於 24/7 Linux VPS（Docker `restart: unless-stopped`），不依賴個人筆電；公開的網頁控制台必加 **HTTPS + 登入驗證**。
3. **開機／斷線自動對帳（Reconciliation）+ 冪等下單（`clientOrderId`）**：每次啟動或斷線重連，先比對交易所真實餘額／持倉／掛單與本地 SQLite，避免重啟失憶或網路逾時造成重複下單。
4. **交易所原生硬停損（CEX）與 Polymarket 專有風控**：CEX 實盤成交後立刻掛出交易所原生 Stop-Loss / Take-Profit；Polymarket 無原生停損，採固定小倉位、到期結算為主，並監控 Polygon Gas（POL）與 USDC.e 餘額。
5. **多層自動熔斷（Circuit Breakers）**：單日虧損達上限（如 `-5%`）、API 連續失敗 3 次、或每日 LLM 預算耗盡時自動停止開新倉，但保留既有持倉監控。
6. **手機主動告警與遠端停機（Telegram Bot）**：成交、停損、熔斷、程式重啟即時推播至手機，並支援在 Telegram 直接下 `/stop` 觸發緊急停機。

> 參考圖表：
> - 系統架構圖：[diagrams/architecture.png](./diagrams/architecture.png)（原始碼：[architecture.mmd](./diagrams/architecture.mmd)）
> - 即時資料流圖：[diagrams/dataflow.png](./diagrams/dataflow.png)（原始碼：[dataflow.mmd](./diagrams/dataflow.mmd)）

---

## 二、目標資料夾骨架（Monorepo）

```text
small_auto_trade/
├── diagrams/                     # 架構圖與資料流圖 (.mmd / .svg / .png / .excalidraw)
├── roadmap.md                    # 本文件
├── docker-compose.yml            # 24/7 VPS 常駐部署設定 (Phase 4)
├── backend/                      # Python FastAPI 後端
│   ├── Dockerfile
│   ├── adapters/
│   │   ├── models.py             # 統一 Quote / Proposal / Order / Position / Event Pydantic 模型
│   │   ├── cex_plugin.py         # Binance / Bybit (ccxt.async_support，含 Testnet & Live)
│   │   └── polymarket_plugin.py  # Polymarket Gamma/CLOB + 新聞源 (Phase 3)
│   ├── agents/
│   │   ├── trigger.py            # 免費 Python 異動濾網（無異動不喚醒 LLM）
│   │   ├── analysts.py           # CEX 技術 Agent / Polymarket 情報勝率 Agent
│   │   ├── debate.py             # Bull vs Bear 1 輪辯論
│   │   ├── chief.py              # 決策主腦（讀取 SQLite 復盤記憶，輸出 JSON 提案）
│   │   └── orchestrator.py       # 固定管線協調器 (asyncio)
│   ├── core/
│   │   ├── event_bus.py          # 統一事件匯流排（驅動 WS、SQLite 紀錄、Telegram 告警）
│   │   ├── risk_manager.py       # 純 Python 風控鐵律 + 多層熔斷器 + LLM 預算上限
│   │   ├── broker_base.py        # 統一 Broker 抽象介面（含 clientOrderId 冪等設計）
│   │   ├── paper_broker.py       # 模擬盤帳本 + 工單審核狀態機 (SQLite)
│   │   ├── live_broker.py        # 真實市場下單 + CEX 原生硬停損單 (Phase 4)
│   │   ├── reconciler.py         # 開機／斷線自動對帳模組 (Phase 4)
│   │   ├── notifier.py           # Telegram Bot 即時推播 + /stop 遠端熔斷
│   │   └── database.py           # SQLite Schema (positions / orders / agent_runs / events)
│   ├── mock_runner.py            # Phase 1 假事件產生器（零成本驅動動畫）
│   ├── server.py                 # FastAPI (Auth + GET /api/snapshot + REST 控制 + WS)
│   ├── pyproject.toml
│   └── .env.example              # TRADING_MODE / API Keys / TELEGRAM_TOKEN 範本（.env 不進 Git）
└── frontend/                     # Next.js + Tailwind + React Flow + Framer Motion
    └── src/
        ├── store/useBotStore.ts  # Zustand（啟動拉 Snapshot + 自動重連 WS）
        ├── components/
        │   ├── ModeBanner.tsx    # 超顯眼模式橫幅 (PAPER / TESTNET / LIVE) + Kill Switch
        │   ├── PipelineFlow.tsx  # React Flow 多 Agent 並行與辯論發光流水線
        │   ├── TicketModal.tsx   # 工單審核彈窗（Ticket Mode 使用）
        │   ├── PositionCard.tsx  # Framer Motion 停利/停損安全帶進度條（相容 CEX 與 YES/NO）
        │   ├── LiveFeed.tsx      # 白話即時日誌與辯論紀錄流
        │   └── EquityHeader.tsx  # 滾動餘額、當日盈虧、LLM 成本計數與淨值曲線
        └── app/page.tsx          # 主儀表板頁面（含簡易密碼登入保護）
```

---

## 三、分階段實作路線圖（Phased Roadmap）

### Phase 0：專案骨架、事件契約與 Broker 抽象層（預估 0.5 天）✅ 已完成
**目標**：從第一天就為 24/7 實盤預留正確介面，避免後期重寫核心。
- **任務清單**：
  - [x] 初始化 Git 儲存庫與 `.gitignore`（強制排除 `.env`、`*.db`、`node_modules`、`.venv`）。
  - [x] 建立 `backend/`（Python 3.11+、FastAPI、Pydantic v2、aiosqlite）與 `frontend/`（Next.js + Tailwind + Zustand + React Flow + Framer Motion + Recharts）。
  - [x] 在 `backend/adapters/models.py` 與 `backend/core/broker_base.py` 定義統一資料模型：共用事件規格、標準 `OrderRequest`（必帶 `client_order_id`）、`Broker` 抽象介面與 `Reconciler` 介面。
- **驗收標準（DoD）**：前後端可各自一鍵啟動，`GET /health` 正常回傳模式與狀態。

---

### Phase 1：會動的多 Agent 視覺化控制台（Mock 驅動閉環，預估 2～3 天）✅ 已完成
**目標**：**零 API 成本**先把多 Agent 決策動畫、工單互動、Kill Switch 與斷線恢復跑通，確認所有決策過程都一目了然。
- **任務清單**：
  - [x] 後端實作 `event_bus.py`、`database.py`、`server.py`（`GET /api/snapshot`、`WS /ws`、`POST /api/tickets/{id}/approve|reject`、`POST /api/kill-switch`）。
  - [x] 後端實作 `mock_runner.py`：每 5 秒模擬完整多 Agent 決策流（觸發 → 分析 → 多空辯論 → 主腦提案 → 風控通過/攔截 → 工單或自動模擬成交）與即時價格跳動。
  - [x] 前端實作 `useBotStore.ts`（開啟／重整網頁先拉 `GET /api/snapshot`，WS 斷線自動指數退避重連）。
  - [x] 前端實作 6 大動畫區塊：`ModeBanner`、`PipelineFlow`（點擊節點展開該 Agent 推理摘要）、`TicketModal`、`PositionCard`、`LiveFeed`、`EquityHeader`（含當日 LLM 花費計數）與 `TradeHistory`（每筆成交紀錄）。
- **驗收標準（DoD）**：
  - 按 `F5` 重整網頁後，餘額、持倉、歷史日誌與待審工單**完全不遺失**。
  - 點擊 `Kill Switch` 立即停止引擎推播；風控攔截時流程圖亮紅燈並顯示白話原因。

---

### Phase 2：接入 CEX 真實行情 + 3-Agent 管線 + 熔斷器 + Telegram 告警（預估 4～5 天）✅ 核心已完成
**目標**：把假資料換成 **Binance.US 真實免費行情** 與 **真實便宜模型（`gemini-2.5-flash`）**，跑通 24 小時穩定模擬盤。
- **任務清單**：
  - [x] 實作 `adapters/cex_plugin.py`（使用 `ccxt.async_support` 預設 `binanceus`，抓取即時行情、K 線與交易對 `min_notional`，確保完全非同步不阻塞 WS）。
  - [x] 實作 `agents/trigger.py`（純 Python 異動濾網）與 `llm_client.py` / `orchestrator.py`（使用 `gemini-2.5-flash` + Pydantic Structured Output，記錄每次 Token 與美金成本到 SQLite `agent_runs`）。
  - [x] 實作 `core/risk_manager.py`：單筆風險上限、總倉位上限、`min_notional` 檢查、重複持倉阻擋、**單日虧損熔斷**、**連續 API 失敗熔斷**、**每日 LLM 預算熔斷**。
  - [x] 實作 `core/paper_broker.py`（停利停損自動平倉、**後端重啟自動從 SQLite 恢復持倉**）與反思記憶（平倉紀錄供主腦讀取）。
  - [x] 實作 `core/notifier.py`：接入 Telegram Bot，待審工單／成交／停損／熔斷自動推播手機，並支援雙向遠端指令（`/status`、`/stop`、`/resume`、`/help`）。
  - [x] 建立長時掛機健康監控（`/health` 回報 Uptime / WS 連線數 / DB 大小）與一鍵健檢腳本 `backend/scripts/soak_check.py`（待實際持續掛機滿 48 小時完成最終長跑觀察）。
- **驗收標準（DoD）**：
  - 後端連續掛機 48 小時不崩潰、WS 不斷線、無記憶體洩漏。
  - 強制殺掉並重啟後端，持倉與餘額完整恢復；低預算與單日虧損熔斷測試均正確觸發並送出 Telegram 通知。

---

### Phase 3：外掛 Polymarket 預測市場（預估 4～5 天）✅ 已完成
**目標**：在不影響 CEX 穩定性的前提下，以獨立 Plugin 接入 Polymarket，達成雙市場同台監控與風控。
- **任務清單**：
  - [x] 實作 `adapters/polymarket_plugin.py`（透過 Polymarket Gamma / CLOB API 唯讀抓取事件、YES/NO 盤口深度、買賣價差、到期時間與新聞資訊）。
  - [x] 實作 Polymarket 專屬情報分析 Agent（新聞整合 + Superforecasting 勝率估算，計算與盤口賠率的期望值差 Edge）。
  - [x] 擴充 `PositionCard.tsx` 顯示二元合約專屬資訊（`$0.01–$0.99` 區間、YES/NO 標籤、事件到期倒數）。
  - [x] 雙市場總曝險納入同一個 `RiskManager` 統一控管。
- **驗收標準（DoD）**：
  - 儀表板可同時穩定運行 CEX 與 Polymarket 模擬盤，兩邊工具完全隔離無參數串擾，總資金與曝險計算正確。

---

### Phase 4：24/7 全自動實盤上線與雲端部署（預估 4～6 天）✅ 程式與部署基礎設施已完成
**目標**：把驗證通過的系統升級為 **24/7 雲端常駐、具備完整防爆倉與對帳能力的真實市場自動交易系統**。
- **任務清單**：
  - [x] 實作 `core/live_broker.py` 與 `core/alpaca_broker.py`（一行 `BROKER_PROVIDER=paper|alpaca|ccxt` 切換）：
    - **Alpaca Paper / Live**（美國合規、免費 `$100,000` 官方假錢真實 API 撮合，自動對應 `BTC/USDT → BTC/USD`）與 **CCXT 實盤／Testnet**（強制帶唯一 `clientOrderId` 冪等鍵、`LIVE_TRADING_CONFIRM=YES` 雙重保險鎖，成交後立即掛出交易所原生 Stop-Loss 保護單）。
    - Polymarket 實盤隔離鎖（預設 `POLYMARKET_LIVE_ENABLED=false`，避免未經合規與熱錢包設定前誤下實盤）。
  - [x] 實作 `adapters/kalshi_plugin.py`（美國 CFTC 合規 Kalshi Demo/Live，支援 Create Order V2、Ed25519/RSA-PSS 簽章、優先挑選有真實買賣盤報價市場與排隊掛單保護）並透過 `PREDICTION_PROVIDER=polymarket|kalshi` 一行切換。
  - [x] 升級 `adapters/cex_plugin.py`、`agents/orchestrator.py` 與 `agents/llm_client.py`：5 大免費 CEX 情報（15m/1h/4h、盤口深度失衡、4h 支撐壓力與 ATR%、BTC 大盤連動、恐懼貪婪指數與新聞）、8 幣擇優 Top-Mover 掃描、平倉後覆盤官（Reflector Agent + `trade_lessons` 表）、Groq 多模型 429 自動冷卻輪替池（`gpt-oss-20b → qwen3.8-27b → gpt-oss-120b`）與前端雙市場獨立開關。
  - [x] 實作 `core/reconciler.py`：**開機 + 每 20 秒背景雙向持續對帳 + 手動一鍵同步（`POST /api/reconcile`）**，完整同步 Alpaca + Kalshi 合併現金、外部開倉與外部平倉（自動寫入成交紀錄、即時推送 WebSocket、觸發盤後覆盤並保護 Kalshi 排隊掛單），異常時送出 Telegram 告警並自動啟動 Kill Switch。
  - [x] 補上儀表板安全保護：FastAPI（`core/auth.py` HMAC-SHA256 Bearer Token + WS `4401`）與 Next.js（`LoginGate.tsx`）登入驗證，搭配 `Caddyfile` 自動 HTTPS 反向代理。
  - [x] 撰寫 `backend/Dockerfile`、`frontend/Dockerfile`、`docker-compose.yml`（`restart: unless-stopped`）與 `backend/scripts/backup_sqlite.py`（SQLite 線上熱備份）及自動化安全測試 `backend/tests/test_phase4_safety.py`。
  - [x] **勝率升級、多市場擴充與工程體檢強化（Phase 4.5）**：
    - 接入免費 Alpaca IEX 美股與反向 ETF（`SPY, QQQ, NVDA, TSLA, COIN, MSTR, BITI, SH, SQQQ`），自動偵測帳戶做空權限並為美股／ETF 掛上 **Alpaca 原生 GTC Bracket 硬停損停利單**（平倉前自動清理子單）。
    - 新增 `$0` 純 Python **CRR 二項樹 + Black-Scholes 數學定價器**（`agents/binary_pricer.py`）直連加密價格類預測市場。
    - 強化勝率防呆：最多 5 筆開倉上限、4h 空頭濾網、30 分鐘停損冷卻、ATR 防插針停損、多空移動停損（`+1.5%` 保本 / `+3.0%` 追蹤）、對帳防重複持倉去重，以及全域 Testnet 一鍵清倉歸零（含盤後限價單與 Kalshi Demo）。
    - 架構重構與工程底座：`orchestrator.py` 拆分為 `cex_pipeline.py`、`pm_pipeline.py`、`reflector.py`；Binance.US 報價改為批次 `fetch_tickers`（請求量減 87.5%）；執行期開關持久化至 SQLite `runtime_settings`；補齊 13 項自動化回歸測試並建立 `.github/workflows/ci.yml`。
  - [ ] 執行 **階梯式實盤上線（Gradual Rollout，營運階段）**：
    1. **Testnet 全自動跑滿 7 天**（驗證真實 API 下單、原生停損單與重啟對帳零失誤）。
    2. **CEX 微額實盤（先開 Ticket Mode 人工核准跑 3 天 → 切 Auto Mode 24/7 全自動跑 14 天）**，API Key 嚴禁提現並綁定 VPS IP 白名單。
    3. **確認 CEX 穩定獲利且大於手續費 + LLM 成本後，再評估 Polymarket 合規實盤**。
- **驗收標準（DoD）**：
  - 在 VPS 拔掉網路／重啟容器模擬斷線，系統自動恢復、對帳無重複下單、交易所硬停損仍有效，且 Telegram 即時回報狀態。

---

## 四、目前狀態與下一步

Phase 0 ～ Phase 4.5 全部程式碼、多市場合規測試網（Alpaca Paper 加密/美股/反向 ETF + Kalshi Demo V2）、二項樹+BS 數學定價、Alpaca 原生 GTC Bracket 硬停損、雙向 20 秒對帳、模組化管線、設定持久化、13 項自動化回歸測試與 GitHub Actions CI 均已完成並全數通過。下一步進入營運驗證階段：使用 Testnet 連續穩定運行觀察勝率與風控表現，再視需求部署至 24/7 Docker VPS。
