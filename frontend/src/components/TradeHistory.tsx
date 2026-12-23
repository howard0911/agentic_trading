"use client";

import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { History } from "lucide-react";
import type { TradeRecord } from "@/types/bot";

type FilterKind = "ALL" | "OPEN" | "CLOSE";

function formatTradePrice(trade: TradeRecord): string {
  if (trade.market === "polymarket") {
    return `$${trade.price.toFixed(2)}`;
  }
  return `$${trade.price.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function formatExecutedTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString("zh-TW", {
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return "";
  }
}

export function TradeHistory({ trades }: { trades: TradeRecord[] }) {
  const [filter, setFilter] = useState<FilterKind>("ALL");

  const filtered =
    filter === "ALL" ? trades : trades.filter((t) => t.action === filter);

  return (
    <section className="rounded-xl border border-slate-800 bg-[#121826] p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <History className="h-4 w-4 text-sky-400" />
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              每筆成交紀錄（Trade History）
            </h2>
            <p className="text-xs text-slate-400">
              所有開倉與停利／停損平倉明細皆即時寫入 SQLite，重整不消失
            </p>
          </div>
        </div>

        <div className="flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/80 p-0.5 text-xs">
          {(
            [
              ["ALL", `全部 (${trades.length})`],
              ["OPEN", "開倉"],
              ["CLOSE", "平倉"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
              className={`min-h-8 rounded-md px-2.5 py-1.5 font-medium transition ${
                filter === key
                  ? "bg-sky-500/25 text-sky-200 ring-1 ring-sky-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-800 py-8 text-center text-xs text-slate-400">
          尚無成交紀錄 — 核准工單或切至「自動模式」後，每筆開倉／平倉都會記錄在這裡。
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                <th className="py-2 pr-3 font-medium">時間</th>
                <th className="py-2 pr-3 font-medium">市場</th>
                <th className="py-2 pr-3 font-medium">動作</th>
                <th className="py-2 pr-3 font-medium">標的 / 方向</th>
                <th className="py-2 pr-3 text-right font-medium">成交價</th>
                <th className="py-2 pr-3 text-right font-medium">金額</th>
                <th className="py-2 pr-3 text-right font-medium">實現損益</th>
                <th className="py-2 font-medium">原因</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              <AnimatePresence initial={false}>
                {filtered.map((trade) => {
                  const isClose = trade.action === "CLOSE";
                  const isProfit = (trade.pnl_usd ?? 0) >= 0;
                  return (
                    <motion.tr
                      key={trade.id}
                      initial={{ opacity: 0, backgroundColor: "rgba(56, 189, 248, 0.14)" }}
                      animate={{ opacity: 1, backgroundColor: "rgba(0, 0, 0, 0)" }}
                      exit={{ opacity: 0 }}
                      transition={{ duration: 0.45 }}
                      className="hover:bg-slate-900/60"
                    >
                      <td className="whitespace-nowrap py-2.5 pr-3 font-mono tabular-nums text-slate-400">
                        {formatExecutedTime(trade.executed_at)}
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-3">
                        <span
                          className={`inline-block whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium ${
                            trade.market === "polymarket"
                              ? "bg-purple-500/20 text-purple-300"
                              : "bg-sky-500/20 text-sky-300"
                          }`}
                        >
                          {trade.market === "polymarket"
                            ? trade.title.includes("Kalshi")
                              ? "Kalshi"
                              : "Polymarket"
                            : "CEX"}
                        </span>
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-3">
                        <span
                          className={`inline-block whitespace-nowrap rounded px-2 py-0.5 text-xs font-semibold ${
                            isClose
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-emerald-500/20 text-emerald-300"
                          }`}
                        >
                          {isClose ? "平倉" : "開倉"}
                        </span>
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-3">
                        <span className="font-semibold text-slate-100">
                          {trade.symbol}
                        </span>
                        <span className="ml-1.5 rounded bg-slate-800 px-1.5 py-0.5 text-xs text-slate-300">
                          {trade.side}
                        </span>
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-3 text-right font-mono tabular-nums text-slate-200">
                        {formatTradePrice(trade)}
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-3 text-right font-mono tabular-nums text-slate-200">
                        ${trade.size_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-3 text-right font-mono font-semibold tabular-nums">
                        {trade.pnl_usd === null || trade.pnl_pct === null ? (
                          <span className="text-slate-400">--</span>
                        ) : (
                          <span
                            className={
                              isProfit ? "text-emerald-400" : "text-rose-400"
                            }
                          >
                            {trade.pnl_usd < 0 ? "-" : "+"}$
                            {Math.abs(trade.pnl_usd).toLocaleString("en-US", {
                              minimumFractionDigits: 2,
                              maximumFractionDigits: 2,
                            })}{" "}
                            ({isProfit ? "+" : ""}
                            {trade.pnl_pct.toFixed(1)}%)
                          </span>
                        )}
                      </td>
                      <td className="max-w-xs truncate py-2.5 text-slate-300" title={trade.reason}>
                        {trade.reason}
                      </td>
                    </motion.tr>
                  );
                })}
              </AnimatePresence>
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
