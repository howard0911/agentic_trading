"use client";

import { useState } from "react";
import { Lock } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";

export function LoginGate() {
  const { login } = useBotStore();
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setErr(null);
    try {
      await login(password);
      setPassword("");
    } catch (error) {
      setErr(error instanceof Error ? error.message : "登入失敗，請檢查密碼。");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#0b0f17] px-4">
      <form
        onSubmit={(e) => void handleSubmit(e)}
        className="w-full max-w-sm rounded-2xl border border-slate-800 bg-[#121826] p-6 shadow-2xl"
      >
        <div className="mb-4 flex items-center gap-2.5">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-500/15 text-sky-400">
            <Lock className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-base font-bold text-white">Agentic Trading Desk</h1>
            <p className="text-xs text-slate-400">請輸入儀表板密碼以解鎖控制台</p>
          </div>
        </div>

        <label className="block text-xs font-medium text-slate-300">
          管理員密碼（DASHBOARD_PASSWORD）
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoFocus
            placeholder="輸入後端設定的登入密碼"
            className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-sky-500"
          />
        </label>

        {err && (
          <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
            {err}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting || !password}
          className="mt-4 w-full rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {submitting ? "驗證中..." : "登入控制台"}
        </button>
      </form>
    </div>
  );
}
