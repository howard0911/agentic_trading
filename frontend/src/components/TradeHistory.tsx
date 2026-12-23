"use client";

import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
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
    <section className="rounded-md border border-[#222226] bg-[#111113]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#222226] px-4 py-2.5">
        <h2 className="text-xs font-semibold text-zinc-100">成交紀錄</h2>

        <div className="flex items-center gap-0.5 rounded border border-[#222226] bg-[#0c0c0e] p-0.5 text-xs">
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
              className={`min-h-7 rounded-sm px-2.5 py-1 font-medium transition ${
                filter === key
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="px-4 py-8 text-center text-xs text-zinc-500">
          尚無成交紀錄。
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[#222226] bg-[#0c0c0e] text-[11px] text-zinc-500">
                <th className="px-4 py-2 font-medium">時間</th>
                <th className="px-3 py-2 font-medium">市場</th>
                <th className="px-3 py-2 font-medium">動作</th>
                <th className="px-3 py-2 font-medium">標的 / 方向</th>
                <th className="px-3 py-2 text-right font-medium">成交價</th>
                <th className="px-3 py-2 text-right font-medium">金額</th>
                <th className="px-3 py-2 text-right font-medium">實現損益</th>
                <th className="px-4 py-2 font-medium">原因</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1d1d21]">
              <AnimatePresence initial={false}>
                {filtered.map((trade) => {
                  const isClose = trade.action === "CLOSE";
                  const isProfit = (trade.pnl_usd ?? 0) >= 0;
                  return (
                    <motion.tr
                      key={trade.id}
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      exit={{ opacity: 0 }}
                      transition={{ duration: 0.25 }}
                      className="transition-colors hover:bg-zinc-900/50"
                    >
                      <td className="whitespace-nowrap px-4 py-2.5 font-mono tabular-nums text-zinc-500">
                        {formatExecutedTime(trade.executed_at)}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5">
                        <span className="inline-block whitespace-nowrap rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase text-zinc-300">
                          {trade.market === "polymarket"
                            ? trade.title.includes("Kalshi")
                              ? "Kalshi"
                              : "Polymarket"
                            : "CEX"}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5">
                        <span
                          className={`inline-block whitespace-nowrap font-mono text-xs font-medium ${
                            isClose ? "text-amber-400" : "text-emerald-400"
                          }`}
                        >
                          {isClose ? "平倉" : "開倉"}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 font-mono">
                        <span className="font-semibold text-zinc-100">
                          {trade.symbol}
                        </span>
                        <span className="ml-1.5 text-zinc-400">{trade.side}</span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums text-zinc-200">
                        {formatTradePrice(trade)}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums text-zinc-200">
                        ${trade.size_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono font-semibold tabular-nums">
                        {trade.pnl_usd === null || trade.pnl_pct === null ? (
                          <span className="text-zinc-600">--</span>
                        ) : (
                          <span className={isProfit ? "text-emerald-400" : "text-rose-400"}>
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
                      <td className="max-w-xs truncate px-4 py-2.5 text-zinc-400" title={trade.reason}>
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
