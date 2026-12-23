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
import { Cpu, TrendingUp, TrendingDown, Wallet } from "lucide-react";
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
    const timer = setTimeout(() => setFlash(null), 650);
    return () => clearTimeout(timer);
  }, [equity, loading]);

  const totalPnl = equity - initialBalance;
  const totalPnlPct = initialBalance > 0 ? (totalPnl / initialBalance) * 100 : 0;
  const isPositive = totalPnl >= 0;
  const budgetRatio = Math.min(1, Math.max(0.02, dailyLlmCost / Math.max(0.01, dailyLlmBudget)));

  return (
    <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <div
        className={`rounded-xl border bg-[#121826] p-5 transition-colors duration-300 lg:col-span-4 ${
          flash === "up"
            ? "border-emerald-500/60"
            : flash === "down"
            ? "border-rose-500/60"
            : "border-slate-800"
        }`}
      >
        <div className="flex items-center justify-between text-xs text-slate-400">
          <h2 className="flex items-center gap-1.5 font-medium">
            <Wallet className="h-4 w-4 text-emerald-400" />
            帳戶總淨值（Equity）
          </h2>
          <span className="rounded bg-slate-800 px-2 py-0.5 text-xs tabular-nums text-slate-300">
            持倉 {positions.length} 筆
          </span>
        </div>

        {loading ? (
          <div className="mt-3 h-9 w-44 animate-pulse motion-reduce:animate-none rounded-md bg-slate-800" />
        ) : (
          <motion.div
            key={equity.toFixed(2)}
            initial={{ y: flash === "up" ? 6 : flash === "down" ? -6 : 0, opacity: 0.7 }}
            animate={{ y: 0, opacity: 1 }}
            transition={{ duration: 0.25 }}
            className={`mt-2 text-3xl font-bold tabular-nums tracking-tight ${
              flash === "up"
                ? "text-emerald-300"
                : flash === "down"
                ? "text-rose-300"
                : "text-white"
            }`}
          >
            ${equity.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
          </motion.div>
        )}

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-semibold tabular-nums ${
              isPositive
                ? "bg-emerald-500/15 text-emerald-300"
                : "bg-rose-500/15 text-rose-300"
            }`}
          >
            {isPositive ? (
              <TrendingUp className="h-3.5 w-3.5" />
            ) : (
              <TrendingDown className="h-3.5 w-3.5" />
            )}
            {formatSignedUsd(totalPnl)} ({isPositive ? "+" : ""}
            {totalPnlPct.toFixed(2)}%)
          </span>
          <span className="tabular-nums text-slate-400">
            可用現金：
            <strong className="text-slate-200">
              ${balance.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
            </strong>
          </span>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-[#121826] p-5 lg:col-span-3">
        <div className="flex items-center justify-between text-xs text-slate-400">
          <h2 className="flex items-center gap-1.5 font-medium">
            <Cpu className="h-4 w-4 text-sky-400" />
            今日 LLM API 花費
          </h2>
          <span className="text-xs tabular-nums text-slate-400">
            上限 ${dailyLlmBudget.toFixed(2)}
          </span>
        </div>

        <div className="mt-2 text-2xl font-bold tabular-nums text-slate-100">
          ${dailyLlmCost.toFixed(4)}
        </div>

        <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-800">
          <motion.div
            className={`h-full w-full origin-left rounded-full ${
              budgetRatio > 0.8 ? "bg-rose-500" : "bg-sky-500"
            }`}
            animate={{ scaleX: budgetRatio }}
            transition={{ duration: 0.35 }}
          />
        </div>
        <p className="mt-2 text-xs text-slate-400">
          免費濾網攔截無效行情，達預算上限自動熔斷。
        </p>
      </div>

      <div className="rounded-xl border border-slate-800 bg-[#121826] p-4 lg:col-span-5">
        <div className="mb-1 flex items-center justify-between text-xs text-slate-400">
          <h2 className="font-medium text-slate-300">即時淨值曲線</h2>
          <span className="text-xs text-slate-400">SQLite 持久化紀錄</span>
        </div>
        <div className="h-28 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={equityCurve} margin={{ top: 8, right: 6, left: 6, bottom: 4 }}>
              <defs>
                <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#10b981" stopOpacity={0.32} />
                  <stop offset="95%" stopColor="#10b981" stopOpacity={0.0} />
                </linearGradient>
              </defs>
              <YAxis
                domain={["auto", "auto"]}
                tickFormatter={(v: number) => `$${Math.round(v).toLocaleString("en-US")}`}
                tick={{ fill: "#94a3b8", fontSize: 11 }}
                width={62}
                axisLine={false}
                tickLine={false}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: "#0f172a",
                  border: "1px solid #334155",
                  borderRadius: "8px",
                  fontSize: "12px",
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
                strokeWidth={2}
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
