"use client";

import { useEffect } from "react";
import { MotionConfig } from "framer-motion";
import { X } from "lucide-react";
import { useBotStore } from "@/store/useBotStore";
import { ModeBanner } from "@/components/ModeBanner";
import { EquityHeader } from "@/components/EquityHeader";
import { MarketTickerBar } from "@/components/MarketTickerBar";
import { PipelineFlow } from "@/components/PipelineFlow";
import { TicketModal } from "@/components/TicketModal";
import { PositionCardList } from "@/components/PositionCard";
import { LiveFeed } from "@/components/LiveFeed";
import { TradeHistory } from "@/components/TradeHistory";
import { LoginGate } from "@/components/LoginGate";

export default function DashboardPage() {
  const {
    connectWs,
    positions,
    events,
    tradeHistory,
    error,
    clearError,
    authRequired,
    authToken,
  } = useBotStore();

  useEffect(() => {
    if (!error) return;
    const timer = setTimeout(() => clearError(), 6000);
    return () => clearTimeout(timer);
  }, [error, clearError]);

  useEffect(() => {
    if (authRequired) return;
    const disconnect = connectWs();
    return () => disconnect();
  }, [connectWs, authRequired, authToken]);

  if (authRequired) {
    return <LoginGate />;
  }

  return (
    <MotionConfig reducedMotion="user">
      <div className="min-h-screen bg-[#09090b] pb-12">
        <ModeBanner />

        <main className="mx-auto max-w-[1360px] space-y-4 px-4 pt-4">
          {error && (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-md border border-rose-500/40 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200"
            >
              <span>{error}</span>
              <button
                type="button"
                aria-label="關閉提示"
                onClick={clearError}
                className="shrink-0 rounded p-1 text-rose-300 transition hover:bg-rose-900/50 hover:text-white"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          <EquityHeader />
          <PipelineFlow />
          <TicketModal />
          <MarketTickerBar />

          <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
            <div className="lg:col-span-7">
              <PositionCardList positions={positions} />
            </div>
            <div className="lg:col-span-5">
              <LiveFeed events={events} />
            </div>
          </div>

          <TradeHistory trades={tradeHistory} />
        </main>
      </div>
    </MotionConfig>
  );
}
