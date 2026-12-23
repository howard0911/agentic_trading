"use client";

import { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Area,
  AreaChart,
  ResponsiveContainer,
  Tooltip,
  YAxis,
} from "recharts";
import { useBotStore } from "@/store/useBotStore";

function formatSignedUsd(value: number): string {
  const abs = Math.abs(value).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return value < 0 ? `-$${abs}` : `+$${abs}`;
}

export function EquityHeader() {
  const {
    loading,
    balance,
    equity,
    initialBalance,
    dailyLlmCost,
    dailyLlmBudget,
    equityCurve,
    positions,
  } = useBotStore();

  const prevEquityRef = useRef(equity);
  const [flash, setFlash] = useState<"up" | "down" | null>(null);

  useEffect(() => {
    if (loading) return;
    if (equity > prevEquityRef.current) {
      setFlash("up");
    } else if (equity < prevEquityRef.current) {
      setFlash("down");
    }
    prevEquityRef.current = equity;
    const timer = setTimeout(() => setFlash(null), 500);
    return () => clearTimeout(timer);
  }, [equity, loading]);

  const totalPnl = equity - initialBalance;
  const totalPnlPct = initialBalance > 0 ? (totalPnl / initialBalance) * 100 : 0;
  const isPositive = totalPnl >= 0;
  const budgetRatio = Math.min(1, Math.max(0.02, dailyLlmCost / Math.max(0.01, dailyLlmBudget)));

  return (
    <section className="grid grid-cols-1 divide-y divide-[#222226] rounded-md border border-[#222226] bg-[#111113] lg:grid-cols-12 lg:divide-x lg:divide-y-0">
      <div className="p-4 lg:col-span-4">
        <div className="flex items-center justify-between text-xs">
          <h2 className="font-medium text-zinc-400">帳戶總淨值</h2>
          <span className="font-mono tabular-nums text-zinc-500">
            持倉 {positions.length} 筆
          </span>
        </div>

        {loading ? (
          <div className="mt-2.5 h-9 w-44 animate-pulse motion-reduce:animate-none rounded bg-zinc-800" />
        ) : (
          <div className="mt-2 flex flex-wrap items-baseline gap-2.5">
            <motion.span
              key={equity.toFixed(2)}
              initial={{ opacity: 0.75 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.2 }}
              className={`font-mono text-3xl font-semibold tabular-nums tracking-tight transition-colors ${
                flash === "up"
                  ? "text-emerald-400"
                  : flash === "down"
                    ? "text-rose-400"
                    : "text-zinc-50"
              }`}
            >
              ${equity.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
            </motion.span>
            <span
              className={`font-mono text-xs font-medium tabular-nums ${
                isPositive ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {formatSignedUsd(totalPnl)} ({isPositive ? "+" : ""}
              {totalPnlPct.toFixed(2)}%)
            </span>
          </div>
        )}

        <div className="mt-2.5 flex items-center justify-between font-mono text-xs tabular-nums text-zinc-500">
          <span>
            可用現金{" "}
            <strong className="font-semibold text-zinc-200">
              ${balance.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
            </strong>
          </span>
          <span>初始 ${initialBalance.toLocaleString("en-US", { maximumFractionDigits: 0 })}</span>
        </div>
      </div>

      <div className="p-4 lg:col-span-3">
        <div className="flex items-center justify-between text-xs">
          <h2 className="font-medium text-zinc-400">今日 LLM 花費</h2>
          <span className="font-mono tabular-nums text-zinc-500">
            上限 ${dailyLlmBudget.toFixed(2)}
          </span>
        </div>

        <div className="mt-2 flex items-baseline justify-between gap-2">
          <span className="font-mono text-2xl font-semibold tabular-nums text-zinc-100">
            ${dailyLlmCost.toFixed(4)}
          </span>
          <span className="font-mono text-xs text-zinc-500">
            {(budgetRatio * 100).toFixed(0)}%
          </span>
        </div>

        <div className="mt-3 h-1 w-full overflow-hidden rounded-full bg-zinc-800">
          <motion.div
            className={`h-full w-full origin-left ${
              budgetRatio > 0.8 ? "bg-rose-500" : "bg-zinc-200"
            }`}
            animate={{ scaleX: budgetRatio }}
            transition={{ duration: 0.3 }}
          />
        </div>

        <div className="mt-2 flex items-center justify-between font-mono text-xs text-zinc-500">
          <span>達上限自動熔斷</span>
          <span className="text-emerald-400">免費濾網運作中</span>
        </div>
      </div>

      <div className="p-4 lg:col-span-5">
        <div className="mb-1 flex items-center justify-between text-xs">
          <h2 className="font-medium text-zinc-400">即時淨值曲線</h2>
          <span className="font-mono text-zinc-500">即時同步</span>
        </div>
        <div className="h-24 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={equityCurve} margin={{ top: 6, right: 6, left: 4, bottom: 2 }}>
              <defs>
                <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#10b981" stopOpacity={0.18} />
                  <stop offset="95%" stopColor="#10b981" stopOpacity={0.0} />
                </linearGradient>
              </defs>
              <YAxis
                domain={["auto", "auto"]}
                tickFormatter={(v: number) => `$${Math.round(v).toLocaleString("en-US")}`}
                tick={{ fill: "#71717a", fontSize: 11 }}
                width={62}
                axisLine={false}
                tickLine={false}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: "#111113",
                  border: "1px solid #27272a",
                  borderRadius: "4px",
                  fontSize: "12px",
                  color: "#f4f4f5",
                }}
                formatter={(value: number) => [
                  `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`,
                  "總淨值",
                ]}
                labelFormatter={() => ""}
              />
              <Area
                type="monotone"
                dataKey="equity"
                stroke="#10b981"
                strokeWidth={1.5}
                fill="url(#equityGrad)"
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </div>
    </section>
  );
}
