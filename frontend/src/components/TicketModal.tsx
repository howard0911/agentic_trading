"use client";

import { AnimatePresence, motion } from "framer-motion";
import { Check, X, Scale, ShieldCheck } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";

function formatPrice(market: string, price: number): string {
  return market === "polymarket" ? `$${price.toFixed(2)}` : `$${price.toLocaleString()}`;
}

export function TicketModal() {
  const { pendingTickets, approveTicket, rejectTicket } = useBotStore();

  if (pendingTickets.length === 0) {
    return null;
  }

  return (
    <section className="space-y-3">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-indigo-300">
        <ShieldCheck className="h-4 w-4" />
        待人工審核工單（借鏡 PumpDesk 安全閘門：{pendingTickets.length} 筆）
      </h2>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <AnimatePresence>
          {pendingTickets.map((ticket) => (
            <motion.div
              key={ticket.id}
              initial={{ opacity: 0, y: -12, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, scale: 0.96 }}
              transition={{ duration: 0.25 }}
              className="rounded-xl border border-indigo-500/40 bg-indigo-950/25 p-4 shadow-lg shadow-indigo-950/40"
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-indigo-500/25 px-2 py-0.5 text-xs font-semibold text-indigo-200">
                      {ticket.market === "polymarket"
                        ? ticket.title.includes("Kalshi")
                          ? "Kalshi"
                          : "Polymarket"
                        : "CEX"}
                    </span>
                    <span className="rounded bg-emerald-500/20 px-2 py-0.5 text-xs font-semibold tabular-nums text-emerald-300">
                      {ticket.side} ${ticket.size_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                    </span>
                    <span className="text-xs tabular-nums text-slate-400">
                      信心 {Math.round(ticket.confidence * 100)}%
                    </span>
                  </div>
                  <h3 className="mt-1.5 text-sm font-semibold text-white">
                    {ticket.title}
                  </h3>
                </div>
                <span className="font-mono text-xs text-slate-400">
                  {ticket.id}
                </span>
              </div>

              <div className="mt-3 grid grid-cols-3 gap-2 rounded-lg border border-slate-800 bg-slate-900/70 p-2.5 text-center text-xs tabular-nums">
                <div>
                  <div className="text-xs text-rose-400">硬停損 (SL)</div>
                  <div className="font-semibold text-rose-200">
                    {formatPrice(ticket.market, ticket.stop_loss)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-400">進場價</div>
                  <div className="font-semibold text-slate-100">
                    {formatPrice(ticket.market, ticket.entry_price)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-emerald-400">停利 (TP)</div>
                  <div className="font-semibold text-emerald-200">
                    {formatPrice(ticket.market, ticket.take_profit)}
                  </div>
                </div>
              </div>

              <div className="mt-3 space-y-1.5 text-xs">
                <div className="rounded-lg bg-emerald-950/40 px-2.5 py-1.5 text-emerald-200">
                  <strong>多方：</strong>
                  {ticket.bull_summary}
                </div>
                <div className="rounded-lg bg-rose-950/40 px-2.5 py-1.5 text-rose-200">
                  <strong>空方：</strong>
                  {ticket.bear_summary}
                </div>
                <div className="flex items-start gap-1.5 px-1 pt-1 text-slate-300">
                  <Scale className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-400" />
                  <span>{ticket.chief_reason}</span>
                </div>
              </div>

              <div className="mt-4 flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void approveTicket(ticket.id)}
                  className="flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-2 text-xs font-semibold text-slate-950 transition hover:bg-emerald-400"
                >
                  <Check className="h-4 w-4" />
                  核准模擬下單
                </button>
                <button
                  type="button"
                  onClick={() => void rejectTicket(ticket.id)}
                  className="flex items-center justify-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-semibold text-slate-300 transition hover:border-rose-500/60 hover:text-rose-300"
                >
                  <X className="h-4 w-4" />
                  拒絕
                </button>
              </div>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </section>
  );
}
