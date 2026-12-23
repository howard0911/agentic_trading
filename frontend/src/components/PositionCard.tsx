"use client";

import { AnimatePresence, motion } from "framer-motion";
import { Clock } from "lucide-react";
import type { Position } from "@/types/bot";

function formatMarketPrice(pos: Position, price: number): string {
  if (pos.market === "polymarket") {
    return `$${price.toFixed(2)}`;
  }
  return `$${price.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function formatExpiryCountdown(expiresAt?: string | null): string | null {
  if (!expiresAt) return null;
  const ms = Date.parse(expiresAt) - Date.now();
  if (Number.isNaN(ms)) return null;
  if (ms <= 0) return "已到期／結算中";
  const totalMinutes = Math.floor(ms / 60_000);
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const mins = totalMinutes % 60;
  if (days > 0) return `到期倒數 ${days} 天 ${hours} 小時`;
  return `到期倒數 ${hours} 小時 ${mins} 分`;
}

export function PositionCardList({ positions }: { positions: Position[] }) {
  return (
    <section className="rounded-xl border border-slate-800 bg-[#121826] p-4">
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            持倉安全帶（即時停利／停損進度條）
          </h2>
          <p className="text-xs text-slate-400">
            游標越靠左邊紅線越危險；觸及紅線或綠線會自動模擬平倉
          </p>
        </div>
        <span className="rounded-full bg-slate-800 px-2.5 py-0.5 text-xs text-slate-300">
          {positions.length} 筆開倉中
        </span>
      </div>

      {positions.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-800 py-10 text-center text-xs text-slate-400">
          目前尚無持倉 — 等待核准待審工單，或切至「自動模式」讓機器人自動開倉。
        </div>
      ) : (
        <div className="space-y-3">
          <AnimatePresence>
            {positions.map((pos) => {
              const range = Math.max(0.0001, pos.take_profit - pos.stop_loss);
              const ratio = Math.max(
                0,
                Math.min(1, (pos.current_price - pos.stop_loss) / range)
              );
              const nearStop = ratio < 0.25;
              const isProfit = pos.pnl_usd >= 0;

              return (
                <motion.div
                  key={pos.id}
                  layout
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.96 }}
                  className={`rounded-lg border p-4 transition-colors ${
                    nearStop
                      ? "border-rose-500/70 bg-rose-950/20"
                      : "border-slate-800 bg-slate-900/70"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span
                        className={`rounded px-2 py-0.5 text-[11px] font-semibold ${
                          pos.market === "polymarket"
                            ? "bg-purple-500/20 text-purple-300"
                            : "bg-sky-500/20 text-sky-300"
                        }`}
                      >
                        {pos.market === "polymarket"
                          ? pos.title.includes("Kalshi")
                            ? "Kalshi"
                            : "Polymarket"
                          : "CEX"}
                      </span>
                      <span className="text-sm font-semibold text-white">
                        {pos.symbol}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-xs font-semibold tabular-nums ${
                          pos.side === "YES"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : pos.side === "NO"
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-slate-800 text-slate-300"
                        }`}
                      >
                        {pos.side} · ${pos.size_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                      </span>
                      {pos.market === "polymarket" && (
                        <span className="rounded border border-purple-500/30 bg-purple-950/40 px-1.5 py-0.5 text-xs text-purple-200">
                          二元合約 $0.01–$0.99
                        </span>
                      )}
                      {pos.market === "polymarket" && formatExpiryCountdown(pos.expires_at) && (
                        <span className="inline-flex items-center gap-1 text-xs text-amber-300">
                          <Clock className="h-3 w-3" />
                          {formatExpiryCountdown(pos.expires_at)}
                        </span>
                      )}
                    </div>

                    <div
                      className={`text-sm font-bold tabular-nums ${
                        isProfit ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {pos.pnl_usd < 0 ? "-" : "+"}$
                      {Math.abs(pos.pnl_usd).toLocaleString("en-US", {
                        minimumFractionDigits: 2,
                        maximumFractionDigits: 2,
                      })}{" "}
                      ({isProfit ? "+" : ""}
                      {pos.pnl_pct.toFixed(2)}%)
                    </div>
                  </div>

                  <p className="mt-1 text-xs text-slate-400">{pos.title}</p>

                  <div className="mt-4">
                    <div className="relative h-3 w-full rounded-full bg-gradient-to-r from-rose-500/40 via-slate-700 to-emerald-500/40">
                      <motion.div
                        className={`absolute top-1/2 h-5 w-5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white shadow-md ${
                          nearStop
                            ? "bg-rose-500"
                            : isProfit
                            ? "bg-emerald-400"
                            : "bg-amber-400"
                        }`}
                        animate={{ left: `${ratio * 100}%` }}
                        transition={{ type: "spring", stiffness: 220, damping: 24 }}
                      />
                    </div>

                    <div className="mt-2 flex items-center justify-between text-xs tabular-nums">
                      <span className="text-rose-400">
                        停損 {formatMarketPrice(pos, pos.stop_loss)}
                      </span>
                      <span className="font-semibold text-slate-100">
                        現價 {formatMarketPrice(pos, pos.current_price)}
                      </span>
                      <span className="text-emerald-400">
                        停利 {formatMarketPrice(pos, pos.take_profit)}
                      </span>
                    </div>
                  </div>
                </motion.div>
              );
            })}
          </AnimatePresence>
        </div>
      )}
    </section>
  );
}
