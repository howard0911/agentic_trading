"use client";

import { useEffect, useRef, useState } from "react";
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

function CexRow({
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
    const t = setTimeout(() => setFlash(null), 400);
    return () => clearTimeout(t);
  }, [quote.price]);

  const isUp = quote.change_24h_pct >= 0;

  return (
    <div className="flex items-center justify-between gap-3 px-4 py-2.5 transition-colors hover:bg-zinc-900/50">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="font-mono text-sm font-semibold text-zinc-100">
            {quote.symbol}
          </span>
          <span
            className={`font-mono text-xs font-medium tabular-nums ${
              isUp ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {isUp ? "+" : ""}
            {quote.change_24h_pct.toFixed(2)}%
          </span>
          <span className="hidden rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] uppercase text-zinc-500 sm:inline-block">
            {quote.exchange}
          </span>
        </div>
        <div className="mt-0.5 font-mono text-[11px] tabular-nums text-zinc-500">
          24h 低 ${quote.low_24h.toLocaleString("en-US", { maximumFractionDigits: 2 })} · 高 $
          {quote.high_24h.toLocaleString("en-US", { maximumFractionDigits: 2 })}
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-3">
        <span
          className={`font-mono text-sm font-semibold tabular-nums transition-colors ${
            flash === "up"
              ? "text-emerald-400"
              : flash === "down"
                ? "text-rose-400"
                : "text-zinc-100"
          }`}
        >
          $
          {quote.price.toLocaleString("en-US", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
          })}
        </span>
        <button
          type="button"
          disabled={paused}
          onClick={() => onAnalyze(quote.symbol)}
          className="min-h-8 rounded border border-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-300 transition hover:border-zinc-500 hover:text-zinc-50 disabled:cursor-not-allowed disabled:opacity-40"
        >
          分析 →
        </button>
      </div>
    </div>
  );
}

function PredictionRow({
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
    <div className="flex items-center justify-between gap-3 px-4 py-2.5 transition-colors hover:bg-zinc-900/50">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="shrink-0 rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase text-zinc-400">
            {isKalshi ? "Kalshi" : "Polymarket"}
          </span>
          <h3 className="truncate text-xs font-medium text-zinc-100" title={displayQuestion}>
            {displayQuestion}
          </h3>
        </div>

        <div className="mt-1.5 flex items-center gap-2 font-mono text-[11px] tabular-nums">
          <span className="text-emerald-400">
            YES ${quote.yes_price.toFixed(2)} ({yesPct}%)
          </span>
          <div className="h-1 flex-1 overflow-hidden rounded-full bg-rose-500/35">
            <div
              className="h-full w-full origin-left bg-emerald-500 transition-transform duration-300"
              style={{ transform: `scaleX(${Math.max(0.01, yesPct / 100)})` }}
            />
          </div>
          <span className="text-rose-400">NO {noPct}%</span>
        </div>

        <div className="mt-1 flex items-center gap-3 font-mono text-[11px] tabular-nums text-zinc-500">
          <span>價差 ${quote.spread.toFixed(2)}</span>
          <span>量 {formatCompactUsd(quote.volume_24h)}</span>
          <span>{formatExpiryShort(quote.end_date)}</span>
        </div>
      </div>

      <button
        type="button"
        disabled={paused}
        onClick={() => onAnalyze(quote.market_id)}
        className="min-h-8 shrink-0 rounded border border-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-300 transition hover:border-zinc-500 hover:text-zinc-50 disabled:cursor-not-allowed disabled:opacity-40"
      >
        分析 →
      </button>
    </div>
  );
}

export function MarketTickerBar() {
  const {
    marketQuotes,
    polymarketQuotes,
    paused,
    cexTradingEnabled,
    pmTradingEnabled,
    triggerNow,
  } = useBotStore();

  return (
    <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <div className="rounded-md border border-[#222226] bg-[#111113] lg:col-span-6">
        <div className="flex items-center justify-between border-b border-[#222226] px-4 py-2.5">
          <div className="flex items-center gap-2">
            <h2 className="text-xs font-semibold text-zinc-100">CEX 現貨行情</h2>
            <span
              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                cexTradingEnabled
                  ? "bg-emerald-500/10 text-emerald-400"
                  : "bg-zinc-900 text-zinc-500"
              }`}
            >
              {cexTradingEnabled ? "自動交易中" : "已關閉交易"}
            </span>
          </div>
          <span className="font-mono text-xs text-zinc-500">每 3 秒更新</span>
        </div>

        {marketQuotes.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-zinc-500">
            正在連線交易所抓取即時行情...
          </div>
        ) : (
          <div className="divide-y divide-[#1d1d21]">
            {marketQuotes.map((quote) => (
              <CexRow
                key={quote.symbol}
                quote={quote}
                paused={paused}
                onAnalyze={(sym) => void triggerNow(sym, "cex")}
              />
            ))}
          </div>
        )}
      </div>

      <div className="rounded-md border border-[#222226] bg-[#111113] lg:col-span-6">
        <div className="flex items-center justify-between border-b border-[#222226] px-4 py-2.5">
          <div className="flex items-center gap-2">
            <h2 className="text-xs font-semibold text-zinc-100">熱門預測市場</h2>
            <span
              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                pmTradingEnabled
                  ? "bg-emerald-500/10 text-emerald-400"
                  : "bg-zinc-900 text-zinc-500"
              }`}
            >
              {pmTradingEnabled ? "自動交易中" : "已關閉交易"}
            </span>
          </div>
          <span className="font-mono text-xs text-zinc-500">YES / NO 即時賠率</span>
        </div>

        {polymarketQuotes.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-zinc-500">
            正在載入高流動性活躍預測事件...
          </div>
        ) : (
          <div className="divide-y divide-[#1d1d21]">
            {polymarketQuotes.map((quote) => (
              <PredictionRow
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
