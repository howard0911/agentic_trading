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

export function EquityHeader() {
  const {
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
    if (equity > prevEquityRef.current) {
      setFlash("up");
    } else if (equity < prevEquityRef.current) {
      setFlash("down");
    }
    prevEquityRef.current = equity;
    const timer = setTimeout(() => setFlash(null), 650);
    return () => clearTimeout(timer);
  }, [equity]);

  const totalPnl = equity - initialBalance;
  const totalPnlPct = initialBalance > 0 ? (totalPnl / initialBalance) * 100 : 0;
  const isPositive = totalPnl >= 0;
  const budgetPct = Math.min(100, (dailyLlmCost / Math.max(0.01, dailyLlmBudget)) * 100);

  return (
    <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <motion.div
        animate={{
          boxShadow:
            flash === "up"
              ? "0 0 24px rgba(16, 185, 129, 0.35)"
              : flash === "down"
              ? "0 0 24px rgba(244, 63, 94, 0.35)"
              : "0 0 0px rgba(0, 0, 0, 0)",
        }}
        transition={{ duration: 0.35 }}
        className="rounded-2xl border border-slate-800 bg-[#121826] p-5 lg:col-span-4"
      >
        <div className="flex items-center justify-between text-xs text-slate-400">
          <span className="flex items-center gap-1.5">
            <Wallet className="h-4 w-4 text-emerald-400" />
            模擬帳戶總淨值（Equity）
          </span>
          <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
            持倉 {positions.length} 筆
          </span>
        </div>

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

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-semibold ${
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
            {isPositive ? "+" : ""}${totalPnl.toFixed(2)} ({isPositive ? "+" : ""}
            {totalPnlPct.toFixed(2)}%)
          </span>
          <span className="text-slate-400">
            可用現金：<strong className="text-slate-200">${balance.toFixed(2)}</strong>
          </span>
        </div>
      </motion.div>

      <div className="rounded-2xl border border-slate-800 bg-[#121826] p-5 lg:col-span-3">
        <div className="flex items-center justify-between text-xs text-slate-400">
          <span className="flex items-center gap-1.5">
            <Cpu className="h-4 w-4 text-violet-400" />
            今日 LLM API 花費
          </span>
          <span className="text-[11px] text-slate-400">
            上限 ${dailyLlmBudget.toFixed(2)}
          </span>
        </div>

        <div className="mt-2 text-2xl font-bold tabular-nums text-violet-200">
          ${dailyLlmCost.toFixed(4)}
        </div>

        <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-800">
          <motion.div
            className={`h-full rounded-full ${
              budgetPct > 80 ? "bg-rose-500" : "bg-violet-500"
            }`}
            animate={{ width: `${Math.max(2, budgetPct)}%` }}
            transition={{ duration: 0.35 }}
          />
        </div>
        <p className="mt-2 text-[11px] text-slate-400">
          免費濾網攔截無效行情，達預算上限自動熔斷。
        </p>
      </div>

      <div className="rounded-2xl border border-slate-800 bg-[#121826] p-4 lg:col-span-5">
        <div className="mb-1 flex items-center justify-between text-xs text-slate-400">
          <span>即時淨值曲線</span>
          <span className="text-[11px] text-slate-500">SQLite 持久化紀錄</span>
        </div>
        <div className="h-28 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={equityCurve}>
              <defs>
                <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#10b981" stopOpacity={0.35} />
                  <stop offset="95%" stopColor="#10b981" stopOpacity={0.0} />
                </linearGradient>
              </defs>
              <YAxis domain={["dataMin - 10", "dataMax + 10"]} hide />
              <Tooltip
                contentStyle={{
                  backgroundColor: "#0f172a",
                  border: "1px solid #334155",
                  borderRadius: "8px",
                  fontSize: "12px",
                }}
                formatter={(value: number) => [`$${value.toFixed(2)}`, "總淨值"]}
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
