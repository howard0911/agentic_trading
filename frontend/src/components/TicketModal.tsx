"use client";

import { AnimatePresence, motion } from "framer-motion";
import { Check, X } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";

function formatPrice(market: string, price: number): string {
  return market === "polymarket" ? `$${price.toFixed(2)}` : `$${price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function TicketModal() {
  const { pendingTickets, approveTicket, rejectTicket } = useBotStore();

  if (pendingTickets.length === 0) {
    return null;
  }

  return (
    <section className="rounded-md border border-[#222226] bg-[#111113]">
      <div className="flex items-center justify-between border-b border-[#222226] px-4 py-2.5">
        <div className="flex items-center gap-2">
          <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
          <h2 className="text-xs font-semibold text-zinc-100">
            待人工審核工單
          </h2>
        </div>
        <span className="font-mono text-xs tabular-nums text-amber-400">
          {pendingTickets.length} 筆待處理
        </span>
      </div>

      <div className="grid grid-cols-1 divide-y divide-[#222226] lg:grid-cols-2 lg:divide-x lg:divide-y-0">
        <AnimatePresence>
          {pendingTickets.map((ticket) => (
            <motion.div
              key={ticket.id}
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.2 }}
              className="border-l-2 border-amber-500 p-4"
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase text-zinc-300">
                      {ticket.market === "polymarket"
                        ? ticket.title.includes("Kalshi")
                          ? "Kalshi"
                          : "Polymarket"
                        : "CEX"}
                    </span>
                    <span className="font-mono text-xs font-semibold tabular-nums text-emerald-400">
                      {ticket.side} ${ticket.size_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                    </span>
                    <span className="font-mono text-xs tabular-nums text-zinc-500">
                      信心 {Math.round(ticket.confidence * 100)}%
                    </span>
                  </div>
                  <h3 className="mt-1.5 text-sm font-semibold text-zinc-100">
                    {ticket.title}
                  </h3>
                </div>
                <span className="font-mono text-[11px] text-zinc-500">
                  {ticket.id}
                </span>
              </div>

              <div className="mt-3 grid grid-cols-3 divide-x divide-[#222226] rounded border border-[#222226] bg-[#0c0c0e] py-2 text-center font-mono text-xs tabular-nums">
                <div>
                  <div className="text-[10px] text-zinc-500">硬停損</div>
                  <div className="mt-0.5 font-semibold text-rose-400">
                    {formatPrice(ticket.market, ticket.stop_loss)}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">進場價</div>
                  <div className="mt-0.5 font-semibold text-zinc-100">
                    {formatPrice(ticket.market, ticket.entry_price)}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-500">停利</div>
                  <div className="mt-0.5 font-semibold text-emerald-400">
                    {formatPrice(ticket.market, ticket.take_profit)}
                  </div>
                </div>
              </div>

              <div className="mt-3 space-y-1.5 text-xs leading-relaxed">
                <div className="rounded border border-[#1d1d21] bg-[#0c0c0e] px-2.5 py-1.5 text-zinc-300">
                  <span className="font-semibold text-emerald-400">多方：</span>
                  {ticket.bull_summary}
                </div>
                <div className="rounded border border-[#1d1d21] bg-[#0c0c0e] px-2.5 py-1.5 text-zinc-300">
                  <span className="font-semibold text-rose-400">空方：</span>
                  {ticket.bear_summary}
                </div>
                <p className="px-0.5 pt-0.5 text-zinc-400">{ticket.chief_reason}</p>
              </div>

              <div className="mt-3.5 flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void approveTicket(ticket.id)}
                  className="flex min-h-9 flex-1 items-center justify-center gap-1.5 rounded bg-zinc-100 px-3 py-1.5 text-xs font-semibold text-zinc-950 transition hover:bg-white active:scale-[0.99]"
                >
                  <Check className="h-3.5 w-3.5" />
                  核准下單
                </button>
                <button
                  type="button"
                  onClick={() => void rejectTicket(ticket.id)}
                  className="flex min-h-9 items-center justify-center gap-1 rounded border border-zinc-700 bg-[#111113] px-3.5 py-1.5 text-xs font-medium text-zinc-300 transition hover:border-rose-500/60 hover:text-rose-400"
                >
                  <X className="h-3.5 w-3.5" />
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
