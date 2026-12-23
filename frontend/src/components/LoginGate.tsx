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
    <div className="flex min-h-screen items-center justify-center bg-[#09090b] px-4">
      <form
        onSubmit={(e) => void handleSubmit(e)}
        className="w-full max-w-sm rounded-md border border-[#222226] bg-[#111113] p-6"
      >
        <div className="mb-4 flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded border border-zinc-700 bg-zinc-900 text-zinc-200">
            <Lock className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-sm font-semibold text-zinc-100">Agentic Trading Desk</h1>
            <p className="text-xs text-zinc-500">請輸入管理員密碼以解鎖控制台</p>
          </div>
        </div>

        <label className="block text-xs font-medium text-zinc-300">
          管理員密碼
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoFocus
            placeholder="輸入後端設定的登入密碼"
            className="mt-1.5 w-full rounded border border-zinc-800 bg-[#0c0c0e] px-3 py-2 text-sm text-zinc-100 outline-none focus:border-zinc-400"
          />
        </label>

        {err && (
          <div
            role="alert"
            className="mt-3 rounded border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200"
          >
            {err}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting || !password}
          className="mt-4 w-full rounded bg-zinc-100 px-4 py-2 text-sm font-semibold text-zinc-950 transition hover:bg-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          {submitting ? "驗證中..." : "登入控制台"}
        </button>
      </form>
    </div>
  );
}
