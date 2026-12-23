"use client";

import { useEffect, useState } from "react";
import { Trash2, X, Calendar } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";

function toLocalDateInput(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function ClearHistoryModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const deleteHistory = useBotStore((s) => s.deleteHistory);

  const today = toLocalDateInput(new Date());
  const [startDate, setStartDate] = useState<string>(today);
  const [endDate, setEndDate] = useState<string>(today);
  const [includeTrades, setIncludeTrades] = useState(true);
  const [includeEquity, setIncludeEquity] = useState(true);
  const [includeEvents, setIncludeEvents] = useState(true);
  const [resetAccount, setResetAccount] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const applyPreset = (kind: "today" | "7d" | "all") => {
    setErrorText(null);
    setFeedback(null);
    if (kind === "all") {
      setStartDate("");
      setEndDate("");
      setResetAccount(true);
      return;
    }
    const now = new Date();
    const endStr = toLocalDateInput(now);
    if (kind === "today") {
      setStartDate(endStr);
      setEndDate(endStr);
      return;
    }
    const sevenDaysAgo = new Date(now);
    sevenDaysAgo.setDate(now.getDate() - 6);
    setStartDate(toLocalDateInput(sevenDaysAgo));
    setEndDate(endStr);
  };

  const handleConfirm = async () => {
    setErrorText(null);
    setFeedback(null);

    if (!includeTrades && !includeEquity && !includeEvents && !resetAccount) {
      setErrorText("請至少勾選一項要清理的項目。");
      return;
    }
    if (startDate && endDate && startDate > endDate) {
      setErrorText("開始日期不可晚於結束日期。");
      return;
    }

    const startIso = startDate
      ? new Date(`${startDate}T00:00:00`).toISOString()
      : null;
    const endIso = endDate
      ? new Date(`${endDate}T23:59:59.999`).toISOString()
      : null;

    setSubmitting(true);
    try {
      const res = await deleteHistory({
        startIso,
        endIso,
        includeTrades,
        includeEquity,
        includeEvents,
        resetAccount,
      });
      setFeedback(
        `已完成清理：成交紀錄 ${res.trades_deleted} 筆、淨值曲線 ${res.equity_deleted} 筆、日誌流 ${res.events_deleted} 筆。`
      );
    } catch (err) {
      setErrorText(err instanceof Error ? err.message : "刪除失敗");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="clear-history-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-md rounded-xl border border-slate-700 bg-[#121826] p-5 shadow-2xl">
        <div className="flex items-center justify-between">
          <h2
            id="clear-history-title"
            className="flex items-center gap-2 text-sm font-semibold text-slate-100"
          >
            <Trash2 className="h-4 w-4 text-rose-400" />
            清理歷史紀錄
          </h2>
          <button
            type="button"
            aria-label="關閉視窗"
            onClick={onClose}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <p className="mt-1.5 text-xs text-slate-400">
          選擇日期區間（留空代表全部歷史），刪除 SQLite 內對應的歷史紀錄並立即刷新畫面。
        </p>

        <div className="mt-4 flex gap-2 text-xs">
          <button
            type="button"
            onClick={() => applyPreset("today")}
            className="min-h-8 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-300 hover:border-sky-500/60 hover:text-sky-200"
          >
            今天
          </button>
          <button
            type="button"
            onClick={() => applyPreset("7d")}
            className="min-h-8 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-300 hover:border-sky-500/60 hover:text-sky-200"
          >
            最近 7 天
          </button>
          <button
            type="button"
            onClick={() => applyPreset("all")}
            className="min-h-8 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-300 hover:border-rose-500/60 hover:text-rose-200"
          >
            全部歷史
          </button>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-3 text-xs">
          <label className="block">
            <span className="mb-1 flex items-center gap-1 text-slate-400">
              <Calendar className="h-3.5 w-3.5" /> 開始日期
            </span>
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-2 text-slate-100 focus:border-sky-500"
            />
          </label>
          <label className="block">
            <span className="mb-1 flex items-center gap-1 text-slate-400">
              <Calendar className="h-3.5 w-3.5" /> 結束日期
            </span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-2 text-slate-100 focus:border-sky-500"
            />
          </label>
        </div>

        <div className="mt-4 space-y-2 rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs text-slate-200">
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={includeTrades}
              onChange={(e) => setIncludeTrades(e.target.checked)}
              className="h-4 w-4 accent-rose-500"
            />
            <span>每筆成交紀錄（Trade History）</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={includeEquity}
              onChange={(e) => setIncludeEquity(e.target.checked)}
              className="h-4 w-4 accent-rose-500"
            />
            <span>總淨值曲線紀錄（Equity Curve）</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={includeEvents}
              onChange={(e) => setIncludeEvents(e.target.checked)}
              className="h-4 w-4 accent-rose-500"
            />
            <span>白話即時日誌流（Activity Feed）</span>
          </label>
          <div className="border-t border-slate-800 pt-2">
            <label className="flex cursor-pointer items-center gap-2 text-amber-300">
              <input
                type="checkbox"
                checked={resetAccount}
                onChange={(e) => setResetAccount(e.target.checked)}
                className="h-4 w-4 accent-amber-500"
              />
              <span>
                同時重置模擬帳戶（清空舊持倉／工單，總淨值與現金歸回初始值並歸零今日 LLM 花費）
              </span>
            </label>
          </div>
        </div>

        {errorText && (
          <p role="alert" className="mt-3 rounded-lg bg-rose-950/60 px-3 py-2 text-xs text-rose-200">
            {errorText}
          </p>
        )}
        {feedback && (
          <p role="status" className="mt-3 rounded-lg bg-emerald-950/60 px-3 py-2 text-xs text-emerald-200">
            {feedback}
          </p>
        )}

        <div className="mt-4 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="min-h-9 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-slate-300 hover:text-white"
          >
            關閉
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => void handleConfirm()}
            className="flex min-h-9 items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-1.5 text-xs font-semibold text-white transition hover:bg-rose-500 disabled:opacity-50"
          >
            <Trash2 className="h-3.5 w-3.5" />
            {submitting ? "清理中..." : "確認刪除"}
          </button>
        </div>
      </div>
    </div>
  );
}
