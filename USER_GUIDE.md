# 📘 Agentic Trading Desk 小白使用說明書

這份說明書讓你**完全不用懂程式碼**，就能安全地在本機啟動系統、看懂網頁動畫、用手機 Telegram 遙控，並在未來一步步安全升級到 24/7 雲端實盤。

---

## 一、快速啟動（本機免費模擬盤，完全不動真錢）

系統預設鎖死在 **`PAPER` 模擬盤**（給你 **$1,000 虛擬本金**，抓的是真實市場行情，但完全不會動用真錢）。

### 最簡單：一鍵啟動（推薦）
- **方法 A（滑鼠點兩下）**：直接在專案資料夾找到 **`start.bat`** 點兩下，會自動啟動後端 + 前端並打開瀏覽器 **http://localhost:3000**。
- **方法 B（單行指令）**：在專案根目錄 PowerShell 執行：
  ```powershell
  .\start.ps1
  ```
- **關閉系統**：在視窗裡按一次 **`Ctrl + C`**，就會自動把後端與前端一起乾淨關閉。

### 備用：手動分開啟動 2 個視窗
如果你想分別看後端與前端各自的終端機 Log，也可以開 2 個視窗手動啟動：

- **視窗 1（後端，Port 8000）**：
  ```powershell
  cd backend
  .venv\Scripts\uvicorn.exe server:app --host 127.0.0.1 --port 8000 --reload
  ```
- **視窗 2（前端，Port 3000）**：
  ```powershell
  cd frontend
  npm run dev
  ```
打開瀏覽器前往：**http://localhost:3000**

> 💡 **小提醒**：你的持倉、餘額與成交紀錄都會自動儲存在本地 SQLite 資料庫（`backend/var/trading_desk.db`），下次打開不會遺失。

---

## 二、網頁畫面 5 大區塊怎麼看？

### 1. 最上方控制列（ModeBanner）
- **模式徽章**：顯示目前是 `PAPER`（模擬盤）、`TESTNET`（測試網）還是 `LIVE`（實盤）。網頁端**永遠不能一鍵切實盤**，避免誤觸。
- **工單模式 vs 自動模式**：
  - **工單模式（新手推薦）**：AI 決定要買時會先開一張「待審工單」，等你親自點「**核准**」才成交。
  - **自動模式**：通過純程式風控後直接自動模擬成交。
- **立即分析**：不等每分鐘排程，馬上喚醒 AI 跑一次分析。
- **雙市場獨立開關（CEX / 預測市場）**：可隨時獨立開啟或關閉加密/美股自動交易與預測市場自動交易，且**重啟後端會自動記住你的開關與模式設定**。
- **同步（一鍵對帳）**：手動立即將 Alpaca 與 Kalshi 的餘額、外部開倉與外部平倉同步回儀表板（背景每 20 秒也會自動同步）。
- **清除歷史紀錄（Testnet 一鍵清倉歸零）**：想重頭測試策略時，勾選「**重置帳戶**」會自動取消所有測試網掛單、平倉加密貨幣／美股／盤後反向 ETF 與 Kalshi Demo 持倉，並把損益歸零重新起算（實盤模式已鎖死禁止一鍵清倉）。
- **Kill Switch（紅色緊急煞車）**：按下去立刻暫停所有掃描與開新倉，重啟後端亦保持暫停狀態直到你手動恢復。

### 2. 資金與花費儀表板（EquityHeader）
- 顯示**總淨值**（數字閃綠光代表賺錢、閃紅光代表虧損）、**可用現金**、**今日 LLM 花費**（使用 Groq 免費主力模型 `openai/gpt-oss-20b` 時會維持 `$0.0000`）與淨值曲線圖。
- 今日 LLM 花費會在每日 UTC 00:00 自動歸零。

### 3. 多市場即時行情（MarketTickerBar）
- **上排（加密貨幣 + 美股／反向 ETF）**：Binance.US 8 個主流幣種（`BTC, ETH, SOL, DOGE, AVAX, LINK, XRP, AAVE`）與 Alpaca 9 檔美股／反向 ETF（`SPY, QQQ, NVDA, TSLA, COIN, MSTR, BITI, SH, SQQQ`）即時報價，其中 `BITI / SH / SQQQ` 讓純做多帳戶也能在下跌行情獲利。
- **下排（Kalshi / Polymarket 預測市場）**：熱門高流動性預測市場的真實 YES / NO 賠率、價差與到期倒數；遇到加密價格門檻事件時，系統會自動啟用 `$0` 純 Python 二項樹＋Black-Scholes 數學定價器算出公允勝率與 Edge。
- 👉 點任一列右側的「**分析 →**」，就會立刻喚醒多 Agent 辯論！

### 4. 會發光的決策流水線（PipelineFlow）
- **黃燈**：AI 正在思考中。
- **綠燈**：通過這一步。
- **紅燈**：被純程式風控攔截（例如單筆超過 10%、雙市場合併總曝險超過 50%、重複買同一標的）。
- 👉 **點擊流程圖上的任何一個節點**，下方會直接展開該 Agent 的白話中文推理摘要。

### 5. 待審工單 & 持倉安全帶（TicketModal + PositionCard）
- **待審工單**：清楚列出進場價、硬停損（SL）、停利（TP）、多方論點、空方反駁、主腦結論，讓你一眼判斷要不要核准。按下核准時，後端還會自動重跑一次風控複檢。
- **持倉安全帶**：每筆開倉中的部位都有一條橫向進度條——**左邊紅線是停損、右邊綠線是停利**，圓點會隨真實行情左右滑動；浮盈達 `+1.5%` 會自動鎖保本、達 `+3.0%` 啟動移動停損鎖利，美股／反向 ETF 更會同步掛上 Alpaca 交易所原生 GTC 硬停損單（電腦關機依然有效）。平倉後會自動寫入「成交紀錄」並交給**盤後覆盤官**提煉教訓。

---

## 三、用手機 Telegram 隨時監控與遠端停機

只要後端有開啟且 `backend/.env` 已填入 `TELEGRAM_BOT_TOKEN` 與 `TELEGRAM_CHAT_ID`，出門在外也能直接跟你的 Telegram Bot 對話：

| 指令 | 功能 |
| :--- | :--- |
| `/status` | 查詢目前運行狀態、總淨值、可用現金、今日 AI 花費與所有開倉持倉盈虧 |
| `/stop` | 遠端啟動 **Kill Switch** 緊急停機，立即停止掃描與開新倉 |
| `/resume` | 解除暫停，恢復運行 |
| `/help` | 顯示可用指令說明 |

每當有新待審工單、成交、自動平倉、對帳異常或熔斷時，Bot 也會主動推播告警到你的手機。

---

## 四、未來上雲端 24/7 與接真錢的「安全通關 3 步驟」

請務必**循序漸進，切勿一開始就直接投入真錢**：

### 第 1 關：模擬盤 & Alpaca 官方假錢（真 API 買賣，現在就能開始）
- **本機模擬盤（免 Key）**：`BROKER_PROVIDER=paper`、`TRADING_MODE=paper`。
- **一行切換 Alpaca 官方假錢（美國最推，免費 $100,000 真 API 撮合）**：
  1. 到 https://app.alpaca.markets 免費開 Paper Trading 帳戶並產生一組 Paper API Key。
  2. 修改 `backend/.env` 後重開 `start.bat` 即可開始真實下單（花的是官方假錢）：
     ```env
     TRADING_MODE=testnet
     BROKER_PROVIDER=alpaca
     ALPACA_API_KEY=你的_Paper_API_Key
     ALPACA_API_SECRET=你的_Paper_Secret_Key
     INITIAL_BALANCE=100000.0
     ```
  3. 可隨時改回 `BROKER_PROVIDER=paper` 切回本地模擬帳本。

### 第 2 關：租雲端主機 24/7 掛機 + Testnet 測試網（跑滿 7 天）
1. 租一台平價 Linux VPS（例如每月約 $5–$6 的 Ubuntu 主機）並安裝 Docker。
2. 將專案 `git clone` 至主機，在 `backend/.env` 務必設定：
   ```env
   DASHBOARD_PASSWORD=你的強密碼
   AUTH_SECRET=任意32字元以上亂數
   TRADING_MODE=testnet
   CEX_API_KEY=你的測試網API_KEY
   CEX_API_SECRET=你的測試網API_SECRET
   ```
3. 一鍵啟動（Caddy 會自動申請免費 HTTPS 鎖頭憑證）：
   ```bash
   DOMAIN=你的網域.com docker compose up -d --build
   ```
4. 建議於 VPS `crontab` 加入每日 SQLite 熱備份：
   ```bash
   0 4 * * * cd /path/to/small_auto_trade/backend && python3 scripts/backup_sqlite.py --db ./var/trading_desk.db --out ./var/backups
   ```
5. 連續跑滿 **7 天**，確認斷線重啟開機對帳、交易所原生停損單與 Telegram 告警零失誤。

### 第 3 關：微額實盤（先工單模式 3 天 → 再評估全自動）
1. 到交易所（如 Binance.US / Kraken）申請專用 API Key：
   - ✅ 只勾選「現貨交易（Spot Trading）」
   - ❌ **絕對禁止勾選「提現（Withdraw）」**
   - 🔒 綁定你的 VPS 固定 IP 白名單
2. 在 `backend/.env` 填入 API Key，並同時打開兩道實盤安全鎖：
   ```env
   TRADING_MODE=live
   LIVE_TRADING_CONFIRM=YES
   POLYMARKET_LIVE_ENABLED=false
   ```
3. 先用**極小資金** + **工單模式**跑 3 天確認真實滑價與手續費，確定長期穩定為正報酬後，再評估切換至自動模式。

---

## 五、常見問題 3 秒排解

| 狀況 | 原因與解法 |
| :--- | :--- |
| 瀏覽器顯示 `ERR_CONNECTION_REFUSED` | 兩個終端機其中一個沒開，照「一、快速啟動」重新開啟即可。 |
| 網頁跳出密碼登入畫面 | 表示 `backend/.env` 已設定 `DASHBOARD_PASSWORD`，輸入該密碼即可解鎖。 |
| 點「分析」沒動靜或亮紅燈 | 檢查頂部是否開啟了 `Kill Switch`（已暫停），或點擊紅燈節點查看白話錯誤原因（例如網路暫斷或免費額度限流）。 |
| 想清空測試資料重來 | 點頂部「**清除歷史紀錄**」→ 勾選「**重置帳戶回 $1,000**」→ 確認即可一鍵歸零。 |
| 開機後收到 Telegram「對帳告警」 | 表示交易所真實掛單／餘額與本地 SQLite 不一致，系統已自動啟動 Kill Switch 保護本金；確認交易所實際狀況後再手動解除暫停。 |
