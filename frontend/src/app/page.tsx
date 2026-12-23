"use client";

import { useEffect } from "react";
import { MotionConfig } from "framer-motion";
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
  const { connectWs, positions, events, tradeHistory, error, authRequired, authToken } =
    useBotStore();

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
      <div className="min-h-screen pb-12">
        <ModeBanner />

        <main className="mx-auto max-w-7xl space-y-5 px-4 pt-5">
          {error && (
            <div
              role="alert"
              className="rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-2.5 text-xs text-rose-200"
            >
              後端連線提示：{error}（請確認 FastAPI 後端已啟動於{" "}
              <code className="rounded bg-rose-900/60 px-1">127.0.0.1:8000</code>）
            </div>
          )}

          <EquityHeader />
          <MarketTickerBar />
          <TicketModal />
          <PipelineFlow />

          <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-12">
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
