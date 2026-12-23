"use client";

import { useState } from "react";
import { Pause, Play, RefreshCw, ShieldAlert, Trash2 } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";
import { ClearHistoryModal } from "@/components/ClearHistoryModal";

export function ModeBanner() {
  const [clearOpen, setClearOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const {
    connected,
    loading,
    mode,
    executionMode,
    paused,
    cexTradingEnabled,
    pmTradingEnabled,
    toggleKillSwitch,
    setExecutionMode,
    setMarketEnabled,
    syncExchanges,
    triggerNow,
  } = useBotStore();

  const handleSync = async () => {
    setSyncing(true);
    try {
      await syncExchanges();
    } finally {
      setSyncing(false);
    }
  };

  const modeBadge = loading
    ? {
        label: "載入中",
        cls: "border-zinc-700 bg-zinc-900 text-zinc-400",
      }
    : mode === "live"
      ? {
          label: "LIVE 實盤",
          cls: "border-rose-500/45 bg-rose-500/10 text-rose-400",
        }
      : mode === "testnet"
        ? {
            label: "TESTNET 測試網",
            cls: "border-amber-500/35 bg-amber-500/10 text-amber-400",
          }
        : {
            label: "PAPER 模擬盤",
            cls: "border-zinc-700 bg-zinc-900 text-zinc-300",
          };

  return (
    <header className="z-30 border-b border-[#222226] bg-[#09090b]/95 backdrop-blur-sm md:sticky md:top-0">
      <div className="mx-auto flex max-w-[1360px] flex-wrap items-center justify-between gap-3 px-4 py-2.5">
        <div className="flex items-center gap-3">
          <div className="flex h-7 w-7 items-center justify-center rounded border border-zinc-700 bg-zinc-900">
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
              <rect x="1.5" y="1.5" width="4.5" height="4.5" fill="#f4f4f5" />
              <rect x="8" y="1.5" width="4.5" height="4.5" stroke="#71717a" strokeWidth="1.2" />
              <rect x="1.5" y="8" width="4.5" height="4.5" stroke="#71717a" strokeWidth="1.2" />
              <rect x="8" y="8" width="4.5" height="4.5" fill="#10b981" />
            </svg>
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-sm font-semibold tracking-tight text-zinc-100">
              Agentic Trading Desk
            </h1>
            <span
              className={`rounded border px-1.5 py-0.5 font-mono text-[11px] font-medium ${modeBadge.cls}`}
            >
              {modeBadge.label}
            </span>
            <span className="hidden h-3.5 w-px bg-zinc-800 sm:inline-block" />
            <div className="flex items-center gap-1.5 font-mono text-xs text-zinc-400">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  paused
                    ? "bg-rose-500"
                    : connected
                      ? "animate-pulse motion-reduce:animate-none bg-emerald-500"
                      : "bg-amber-400"
                }`}
              />
              <span className={connected && !paused ? "text-zinc-300" : "text-zinc-400"}>
                {paused ? "已暫停" : connected ? "WS 即時連線" : "重新連線中..."}
              </span>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="交易市場開關"
            className="flex items-center gap-0.5 rounded border border-[#222226] bg-[#111113] p-0.5 text-xs"
          >
            <button
              type="button"
              aria-pressed={cexTradingEnabled}
              onClick={() => void setMarketEnabled("cex", !cexTradingEnabled)}
              className={`flex min-h-8 items-center gap-1.5 rounded-sm px-2.5 py-1 font-medium transition ${
                cexTradingEnabled
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-500 hover:text-zinc-300"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  cexTradingEnabled ? "bg-emerald-500" : "bg-zinc-600"
                }`}
              />
              CEX
            </button>
            <button
              type="button"
              aria-pressed={pmTradingEnabled}
              onClick={() => void setMarketEnabled("polymarket", !pmTradingEnabled)}
              className={`flex min-h-8 items-center gap-1.5 rounded-sm px-2.5 py-1 font-medium transition ${
                pmTradingEnabled
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-500 hover:text-zinc-300"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  pmTradingEnabled ? "bg-emerald-500" : "bg-zinc-600"
                }`}
              />
              預測市場
            </button>
          </div>

          <div className="flex rounded border border-[#222226] bg-[#111113] p-0.5 text-xs">
            <button
              type="button"
              aria-pressed={executionMode === "ticket"}
              onClick={() => void setExecutionMode("ticket")}
              className={`min-h-8 rounded-sm px-2.5 py-1 font-medium transition ${
                executionMode === "ticket"
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              工單審核
            </button>
            <button
              type="button"
              aria-pressed={executionMode === "auto"}
              onClick={() => void setExecutionMode("auto")}
              className={`min-h-8 rounded-sm px-2.5 py-1 font-medium transition ${
                executionMode === "auto"
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              自動模式
            </button>
          </div>

          <button
            type="button"
            disabled={syncing}
            onClick={() => void handleSync()}
            title="立即與 Alpaca / Kalshi 雙向同步餘額與持倉"
            className="flex min-h-9 items-center gap-1.5 rounded border border-[#222226] bg-[#111113] px-3 py-1.5 text-xs font-medium text-zinc-300 transition hover:border-zinc-600 hover:text-zinc-100 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 text-zinc-400 ${syncing ? "animate-spin" : ""}`} />
            同步
          </button>

          <button
            type="button"
            onClick={() => setClearOpen(true)}
            className="flex min-h-9 items-center gap-1.5 rounded border border-[#222226] bg-[#111113] px-3 py-1.5 text-xs font-medium text-zinc-300 transition hover:border-zinc-600 hover:text-zinc-100"
          >
            <Trash2 className="h-3.5 w-3.5 text-zinc-400" />
            清理歷史
          </button>

          <button
            type="button"
            disabled={paused}
            onClick={() => void triggerNow()}
            className="flex min-h-9 items-center gap-1.5 rounded bg-zinc-100 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 transition hover:bg-white active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            立即分析一次
          </button>

          <button
            type="button"
            onClick={() => void toggleKillSwitch()}
            className={`flex min-h-9 items-center gap-1.5 rounded px-3.5 py-1.5 text-xs font-semibold transition ${
              paused
                ? "bg-emerald-500 text-zinc-950 hover:bg-emerald-400"
                : "bg-rose-600 text-white hover:bg-rose-500 active:scale-[0.98]"
            }`}
          >
            {paused ? (
              <>
                <Play className="h-3.5 w-3.5" />
                恢復運行
              </>
            ) : (
              <>
                <ShieldAlert className="h-3.5 w-3.5" />
                Kill Switch 暫停
              </>
            )}
          </button>
        </div>
      </div>

      {paused && (
        <div className="border-t border-rose-500/30 bg-rose-950/40 px-4 py-1.5 text-center text-xs font-medium text-rose-200">
          <Pause className="mr-1.5 inline h-3.5 w-3.5" />
          引擎目前已由 Kill Switch 暫停：停止掃描、停止呼叫 LLM、停止新下單。
        </div>
      )}

      <ClearHistoryModal open={clearOpen} onClose={() => setClearOpen(false)} />
    </header>
  );
}
