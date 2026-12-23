"use client";

import { useState } from "react";
import { ShieldAlert, Play, Pause, Radio, ShieldCheck, Bot, Sparkles, Trash2 } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";
import { ClearHistoryModal } from "@/components/ClearHistoryModal";

export function ModeBanner() {
  const [clearOpen, setClearOpen] = useState(false);
  const {
    connected,
    loading,
    mode,
    executionMode,
    paused,
    toggleKillSwitch,
    setExecutionMode,
    triggerNow,
  } = useBotStore();

  const modeBadge = loading
    ? {
        label: "載入模式中...",
        cls: "bg-slate-800 text-slate-300 border-slate-700",
      }
    : mode === "live"
      ? {
          label: "LIVE MONEY (實盤)",
          cls: "bg-red-500/20 text-red-300 border-red-500/50",
        }
      : mode === "testnet"
      ? {
          label: "TESTNET (測試網)",
          cls: "bg-sky-500/20 text-sky-300 border-sky-500/50",
        }
      : {
          label: "PAPER MODE (模擬盤)",
          cls: "bg-amber-500/15 text-amber-300 border-amber-500/40",
        };

  return (
    <header className="z-30 border-b border-slate-800/80 bg-[#0b0f17]/95 backdrop-blur-md md:sticky md:top-0">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-500/30">
            <Bot className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-base font-semibold tracking-tight text-slate-100">
                Agentic Trading Desk
              </h1>
              <span
                className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold ${modeBadge.cls}`}
              >
                {modeBadge.label}
              </span>
            </div>
            <p className="text-xs text-slate-400">
              雙市場多 Agent 決策儀表板（實盤切換鎖定於後端 .env）
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex min-h-9 items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/80 px-2.5 py-1.5 text-xs">
            <Radio
              className={`h-3.5 w-3.5 ${
                connected
                  ? "animate-pulse motion-reduce:animate-none text-emerald-400"
                  : "text-rose-400"
              }`}
            />
            <span className={connected ? "text-emerald-300" : "text-rose-300"}>
              {connected ? "WS 即時連線" : "重新連線中..."}
            </span>
          </div>

          <div className="flex rounded-lg border border-slate-800 bg-slate-900/80 p-0.5 text-xs">
            <button
              type="button"
              aria-pressed={executionMode === "ticket"}
              onClick={() => void setExecutionMode("ticket")}
              className={`flex min-h-8 items-center gap-1 rounded-md px-2.5 py-1.5 font-medium transition ${
                executionMode === "ticket"
                  ? "bg-sky-500/25 text-sky-200 ring-1 ring-sky-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              工單審核
            </button>
            <button
              type="button"
              aria-pressed={executionMode === "auto"}
              onClick={() => void setExecutionMode("auto")}
              className={`min-h-8 rounded-md px-2.5 py-1.5 font-medium transition ${
                executionMode === "auto"
                  ? "bg-emerald-500/25 text-emerald-200 ring-1 ring-emerald-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              自動模式
            </button>
          </div>

          <button
            type="button"
            onClick={() => setClearOpen(true)}
            className="flex min-h-9 items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900/80 px-3 py-1.5 text-xs font-medium text-slate-300 transition hover:border-rose-500/50 hover:text-rose-200"
          >
            <Trash2 className="h-3.5 w-3.5" />
            清理歷史
          </button>

          <button
            type="button"
            disabled={paused}
            onClick={() => void triggerNow()}
            className="flex min-h-9 items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/20 px-3 py-1.5 text-xs font-semibold text-sky-200 transition hover:bg-sky-500/30 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Sparkles className="h-3.5 w-3.5" />
            立即分析一次
          </button>

          <button
            type="button"
            onClick={() => void toggleKillSwitch()}
            className={`flex min-h-9 items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
              paused
                ? "bg-emerald-500 text-slate-950 hover:bg-emerald-400"
                : "bg-rose-600 text-white shadow-lg shadow-rose-600/20 hover:bg-rose-500"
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
        <div className="border-t border-rose-500/30 bg-rose-950/60 px-4 py-1.5 text-center text-xs font-medium text-rose-200">
          <Pause className="mr-1.5 inline h-3.5 w-3.5" />
          引擎目前已由 Kill Switch 暫停：停止掃描、停止呼叫 LLM、停止新下單。
        </div>
      )}

      <ClearHistoryModal open={clearOpen} onClose={() => setClearOpen(false)} />
    </header>
  );
}
