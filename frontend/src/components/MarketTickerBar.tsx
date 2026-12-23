"use client";

import { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import { Activity, Clock, Globe, Sparkles, TrendingDown, TrendingUp } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";
import type { MarketQuote, PolymarketQuote } from "@/types/bot";

function formatExpiryShort(endDate: string | null): string {
  if (!endDate) return "無到期日";
  const ms = Date.parse(endDate) - Date.now();
  if (Number.isNaN(ms)) return "未知";
  if (ms <= 0) return "即將結算";
  const hours = Math.floor(ms / 3_600_000);
  if (hours >= 48) {
    return `剩 ${Math.floor(hours / 24)} 天`;
  }
  return `剩 ${hours} 小時`;
}

function formatCompactUsd(val: number): string {
  if (val >= 1_000_000) return `$${(val / 1_000_000).toFixed(1)}M`;
  if (val >= 1_000) return `$${(val / 1_000).toFixed(0)}k`;
  return `$${val.toFixed(0)}`;
}

function PolymarketCard({
  quote,
  paused,
  onAnalyze,
}: {
  quote: PolymarketQuote;
  paused: boolean;
  onAnalyze: (marketId: string) => void;
}) {
  const yesPct = Math.round(quote.yes_price * 100);
  const noPct = Math.round(quote.no_price * 100);

  const isKalshi = quote.question.startsWith("[Kalshi]");
  const displayQuestion = isKalshi
    ? quote.question.replace("[Kalshi]", "").trim()
    : quote.question;

  return (
    <div className="flex flex-col justify-between rounded-lg border border-purple-500/25 bg-slate-900/75 px-4 py-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="mb-1 flex items-center gap-1.5">
            <span className="rounded bg-purple-500/20 px-1.5 py-0.5 text-xs font-semibold text-purple-300">
              {isKalshi ? "KALSHI" : "POLYMARKET"}
            </span>
            <span className="inline-flex items-center gap-0.5 text-xs text-slate-400">
              <Clock className="h-3 w-3" />
              {formatExpiryShort(quote.end_date)}
            </span>
          </div>
          <h3 className="line-clamp-2 min-h-[2.25rem] text-xs font-semibold leading-snug text-slate-100">
            {displayQuestion}
          </h3>
        </div>

        <button
          type="button"
          disabled={paused}
          onClick={() => onAnalyze(quote.market_id)}
          className="inline-flex min-h-8 shrink-0 items-center gap-1 rounded-md border border-purple-500/40 bg-purple-500/15 px-2.5 py-1.5 text-xs font-medium text-purple-200 transition hover:bg-purple-500/30 disabled:cursor-not-allowed disabled:opacity-40"
        >
          <Sparkles className="h-3.5 w-3.5" />
          分析
        </button>
      </div>

      <div className="mt-3">
        <div className="mb-1 flex items-center justify-between text-xs font-bold tabular-nums">
          <span className="text-emerald-300">
            YES ${quote.yes_price.toFixed(2)} ({yesPct}%)
          </span>
          <span className="text-rose-300">
            NO ${quote.no_price.toFixed(2)} ({noPct}%)
          </span>
        </div>
        <div className="flex h-2 w-full overflow-hidden rounded-full bg-rose-500/35">
          <div
            className="h-full w-full origin-left bg-emerald-400 transition-transform duration-300"
            style={{ transform: `scaleX(${Math.max(0.01, yesPct / 100)})` }}
          />
        </div>
      </div>

      <div className="mt-2 flex items-center justify-between text-xs tabular-nums text-slate-400">
        <span>價差 ${quote.spread.toFixed(2)}</span>
        <span>24h 量 {formatCompactUsd(quote.volume_24h)}</span>
        <span>流動性 {formatCompactUsd(quote.liquidity)}</span>
      </div>
    </div>
  );
}

function QuoteCard({
  quote,
  paused,
  onAnalyze,
}: {
  quote: MarketQuote;
  paused: boolean;
  onAnalyze: (symbol: string) => void;
}) {
  const prevRef = useRef(quote.price);
  const [flash, setFlash] = useState<"up" | "down" | null>(null);

  useEffect(() => {
    if (quote.price > prevRef.current) {
      setFlash("up");
    } else if (quote.price < prevRef.current) {
      setFlash("down");
    }
    prevRef.current = quote.price;
    const t = setTimeout(() => setFlash(null), 500);
    return () => clearTimeout(t);
  }, [quote.price]);

  const isUp = quote.change_24h_pct >= 0;

  return (
    <motion.div
      animate={{
        borderColor:
          flash === "up"
            ? "rgba(16, 185, 129, 0.7)"
            : flash === "down"
            ? "rgba(244, 63, 94, 0.7)"
            : "rgba(30, 41, 59, 1)",
      }}
      transition={{ duration: 0.35 }}
      className="flex flex-col justify-between rounded-lg border border-slate-800 bg-slate-900/75 px-4 py-3"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-sm font-bold text-white">{quote.symbol}</span>
          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-xs font-medium uppercase text-slate-400">
            {quote.exchange}
          </span>
        </div>

        <button
          type="button"
          disabled={paused}
          onClick={() => onAnalyze(quote.symbol)}
          className="inline-flex min-h-8 items-center gap-1 rounded-md border border-sky-500/35 bg-sky-500/15 px-2.5 py-1.5 text-xs font-medium text-sky-200 transition hover:bg-sky-500/30 disabled:cursor-not-allowed disabled:opacity-40"
        >
          <Sparkles className="h-3.5 w-3.5" />
          分析
        </button>
      </div>

      <div className="mt-2 flex items-baseline justify-between gap-2">
        <span
          className={`text-xl font-bold tabular-nums transition-colors ${
            flash === "up"
              ? "text-emerald-300"
              : flash === "down"
              ? "text-rose-300"
              : "text-slate-100"
          }`}
        >
          $
          {quote.price.toLocaleString("en-US", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
          })}
        </span>

        <span
          className={`inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 text-xs font-semibold tabular-nums ${
            isUp
              ? "bg-emerald-500/15 text-emerald-300"
              : "bg-rose-500/15 text-rose-300"
          }`}
        >
          {isUp ? (
            <TrendingUp className="h-3 w-3" />
          ) : (
            <TrendingDown className="h-3 w-3" />
          )}
          {isUp ? "+" : ""}
          {quote.change_24h_pct.toFixed(2)}%
        </span>
      </div>

      <div className="mt-2 flex items-center justify-between text-xs tabular-nums text-slate-400">
        <span>24h 低 ${quote.low_24h.toLocaleString("en-US", { maximumFractionDigits: 2 })}</span>
        <span>24h 高 ${quote.high_24h.toLocaleString("en-US", { maximumFractionDigits: 2 })}</span>
      </div>
    </motion.div>
  );
}

export function MarketTickerBar() {
  const { marketQuotes, polymarketQuotes, paused, triggerNow } = useBotStore();

  return (
    <section className="space-y-4 rounded-xl border border-slate-800 bg-[#121826] p-4">
      <div>
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-semibold text-slate-100">
              CEX 即時市場行情（每 3 秒自動更新）
            </h2>
          </div>
          <span className="text-[11px] text-slate-400">
            點任一項目右側「分析」可立即喚醒多 Agent 辯論
          </span>
        </div>

        {marketQuotes.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-800 py-5 text-center text-xs text-slate-400">
            正在連線交易所抓取即時行情...
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {marketQuotes.map((quote) => (
              <QuoteCard
                key={quote.symbol}
                quote={quote}
                paused={paused}
                onAnalyze={(sym) => void triggerNow(sym, "cex")}
              />
            ))}
          </div>
        )}
      </div>

      <div className="border-t border-slate-800/80 pt-3">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Globe className="h-4 w-4 text-purple-400" />
            <h2 className="text-sm font-semibold text-slate-100">
              熱門預測市場（Kalshi / Polymarket 即時 YES/NO 賠率）
            </h2>
          </div>
          <span className="text-[11px] text-slate-400">
            點「分析」將喚醒預測市場情報員結合新聞估算真實勝率
          </span>
        </div>

        {polymarketQuotes.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-800 py-4 text-center text-xs text-slate-400">
            正在載入高流動性活躍預測事件...
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {polymarketQuotes.map((quote) => (
              <PolymarketCard
                key={quote.market_id}
                quote={quote}
                paused={paused}
                onAnalyze={(id) => void triggerNow(id, "polymarket")}
              />
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
