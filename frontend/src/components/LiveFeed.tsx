"use client";

import { AnimatePresence, motion } from "framer-motion";
import type { FeedEvent } from "@/types/bot";

function tagColorClass(event: FeedEvent): string {
  if (event.type === "STEP_BLOCKED" || event.status === "blocked") {
    return "text-rose-400";
  }
  if (event.type === "ORDER_FILLED" || event.type === "POSITION_CLOSED") {
    return "text-emerald-400";
  }
  if (event.type === "TICKET_PENDING") {
    return "text-amber-400";
  }
  return "text-zinc-400";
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
    <section className="flex h-full flex-col rounded-md border border-[#222226] bg-[#111113]">
      <div className="flex items-center justify-between border-b border-[#222226] px-4 py-2.5">
        <h2 className="text-xs font-semibold text-zinc-100">即時日誌流</h2>
        <span className="font-mono text-xs tabular-nums text-zinc-500">
          {events.length} 則
        </span>
      </div>

      <div className="max-h-[420px] flex-1 divide-y divide-[#1d1d21] overflow-y-auto font-mono text-xs">
        <AnimatePresence initial={false}>
          {events.map((evt) => (
            <motion.div
              key={evt.id}
              initial={{ opacity: 0, y: -4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.18 }}
              className="flex items-start gap-2.5 px-3.5 py-2"
            >
              <span className="shrink-0 tabular-nums text-zinc-600">
                {formatTime(evt.timestamp)}
              </span>
              <span className={`shrink-0 font-semibold ${tagColorClass(evt)}`}>
                [{evt.tag}]
              </span>
              <span className="min-w-0 flex-1 break-words font-sans leading-relaxed text-zinc-300">
                {evt.message}
              </span>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </section>
  );
}
