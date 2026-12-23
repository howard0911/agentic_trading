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
  if (ms <= 0) return "已到期";
  const totalMinutes = Math.floor(ms / 60_000);
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const mins = totalMinutes % 60;
  if (days > 0) return `剩 ${days} 天 ${hours} 時`;
  return `剩 ${hours} 時 ${mins} 分`;
}

export function PositionCardList({ positions }: { positions: Position[] }) {
  return (
    <section className="rounded-md border border-[#222226] bg-[#111113]">
      <div className="flex items-center justify-between border-b border-[#222226] px-4 py-2.5">
        <h2 className="text-xs font-semibold text-zinc-100">開倉持倉</h2>
        <span className="font-mono text-xs tabular-nums text-zinc-500">
          {positions.length} 筆 · 停損／現價／停利進度軌
        </span>
      </div>

      {positions.length === 0 ? (
        <div className="px-4 py-10 text-center text-xs text-zinc-500">
          目前尚無持倉 — 等待核准工單或切換至自動模式。
        </div>
      ) : (
        <div className="divide-y divide-[#1d1d21]">
          <AnimatePresence>
            {positions.map((pos) => {
              const isShort = pos.side === "SELL";
              const rawRatio = isShort
                ? (pos.stop_loss - pos.current_price) / Math.max(0.0001, pos.stop_loss - pos.take_profit)
                : (pos.current_price - pos.stop_loss) / Math.max(0.0001, pos.take_profit - pos.stop_loss);
              const ratio = Math.max(0, Math.min(1, rawRatio));
              const nearStop = ratio < 0.25;
              const isProfit = pos.pnl_usd >= 0;

              return (
                <motion.div
                  key={pos.id}
                  layout
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0 }}
                  className={`px-4 py-3.5 transition-colors ${
                    nearStop ? "border-l-2 border-rose-500 bg-rose-950/15" : ""
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase text-zinc-400">
                        {pos.market === "polymarket"
                          ? pos.title.includes("Kalshi")
                            ? "Kalshi"
                            : "Polymarket"
                          : pos.symbol.includes("/")
                            ? "CEX"
                            : "美股"}
                      </span>
                      <span className="font-mono text-sm font-semibold text-zinc-100">
                        {pos.symbol}
                      </span>
                      <span
                        className={`font-mono text-xs font-medium tabular-nums ${
                          pos.side === "YES"
                            ? "text-emerald-400"
                            : pos.side === "NO" || pos.side === "SELL"
                              ? "text-rose-400"
                              : "text-zinc-400"
                        }`}
                      >
                        {pos.side === "SELL" ? "空單 SELL" : pos.side} · ${pos.size_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                      </span>
                      {pos.market === "polymarket" && formatExpiryCountdown(pos.expires_at) && (
                        <span className="inline-flex items-center gap-1 font-mono text-[11px] text-amber-400">
                          <Clock className="h-3 w-3" />
                          {formatExpiryCountdown(pos.expires_at)}
                        </span>
                      )}
                    </div>

                    <div
                      className={`font-mono text-xs font-semibold tabular-nums ${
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

                  <p className="mt-1 truncate text-xs text-zinc-500">{pos.title}</p>

                  <div className="mt-3">
                    <div className="relative h-1 w-full rounded-full bg-zinc-800">
                      <div
                        className={`absolute left-0 top-0 h-full rounded-full ${
                          nearStop
                            ? "bg-rose-500/80"
                            : isProfit
                              ? "bg-emerald-500/75"
                              : "bg-amber-400/75"
                        }`}
                        style={{ width: `${ratio * 100}%` }}
                      />
                      <motion.div
                        className="absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border border-zinc-950 bg-zinc-100"
                        animate={{ left: `${ratio * 100}%` }}
                        transition={{ type: "spring", stiffness: 240, damping: 26 }}
                      />
                    </div>

                    <div className="mt-2 flex items-center justify-between font-mono text-[11px] tabular-nums">
                      <span className="text-zinc-500">
                        停損 {formatMarketPrice(pos, pos.stop_loss)}
                      </span>
                      <span className="font-semibold text-zinc-200">
                        現價 {formatMarketPrice(pos, pos.current_price)}
                      </span>
                      <span className="text-zinc-500">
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
