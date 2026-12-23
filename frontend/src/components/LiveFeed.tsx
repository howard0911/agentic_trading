"use client";

import { AnimatePresence, motion } from "framer-motion";
import type { FeedEvent } from "@/types/bot";

function badgeClass(event: FeedEvent): string {
  if (event.type === "STEP_BLOCKED" || event.status === "blocked") {
    return "bg-rose-500/20 text-rose-300 border-rose-500/30";
  }
  if (event.type === "ORDER_FILLED" || event.type === "POSITION_CLOSED") {
    return "bg-emerald-500/20 text-emerald-300 border-emerald-500/30";
  }
  if (event.type === "TICKET_PENDING") {
    return "bg-indigo-500/20 text-indigo-300 border-indigo-500/30";
  }
  if (event.market === "polymarket") {
    return "bg-purple-500/20 text-purple-300 border-purple-500/30";
  }
  if (event.market === "cex") {
    return "bg-sky-500/20 text-sky-300 border-sky-500/30";
  }
  return "bg-slate-700/60 text-slate-300 border-slate-600";
}

function formatTime(iso: string): string {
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

export function LiveFeed({ events }: { events: FeedEvent[] }) {
  return (
    <section className="flex h-full flex-col rounded-xl border border-slate-800 bg-[#121826] p-4">
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            白話即時日誌流（Activity Feed）
          </h2>
          <p className="text-xs text-slate-400">
            每一步 Agent 判斷、辯論與風控攔截皆即時紀錄
          </p>
        </div>
        <span className="text-xs tabular-nums text-slate-400">{events.length} 則</span>
      </div>

      <div className="max-h-[460px] flex-1 space-y-2 overflow-y-auto pr-1">
        <AnimatePresence initial={false}>
          {events.map((evt) => (
            <motion.div
              key={evt.id}
              initial={{ opacity: 0, x: 12 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.2 }}
              className="rounded-lg border border-slate-800/80 bg-slate-900/70 px-3 py-2.5"
            >
              <div className="flex items-center justify-between gap-2 text-xs">
                <span
                  className={`rounded border px-2 py-0.5 font-medium ${badgeClass(evt)}`}
                >
                  [{evt.tag}]
                </span>
                <span className="font-mono tabular-nums text-slate-400">
                  {formatTime(evt.timestamp)}
                </span>
              </div>
              <p className="mt-1.5 text-xs leading-relaxed text-slate-200">
                {evt.message}
              </p>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </section>
  );
}
