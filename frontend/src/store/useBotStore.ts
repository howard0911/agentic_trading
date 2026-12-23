"use client";

import { create } from "zustand";
import type {
  EquityPoint,
  ExecutionMode,
  ExecutionTicket,
  FeedEvent,
  MarketQuote,
  MarketType,
  PipelineNodeId,
  PipelineNodeState,
  PolymarketQuote,
  Position,
  SnapshotResponse,
  TradeRecord,
  TradingMode,
} from "@/types/bot";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";
const RAW_WS_URL =
  process.env.NEXT_PUBLIC_WS_URL ?? "ws://127.0.0.1:8000/ws";
const AUTH_STORAGE_KEY = "agentic_trading_token";

function resolveWsUrl(): string {
  if (RAW_WS_URL) return RAW_WS_URL;
  if (typeof window === "undefined") return "ws://127.0.0.1:8000/ws";
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws`;
}

function readStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.sessionStorage.getItem(AUTH_STORAGE_KEY);
}

function buildAuthHeaders(token: string | null, withJson = false): Record<string, string> {
  const headers: Record<string, string> = {};
  if (withJson) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

export interface DeleteHistoryResult {
  trades_deleted: number;
  equity_deleted: number;
  events_deleted: number;
}

interface BotStore {
  connected: boolean;
  loading: boolean;
  authRequired: boolean;
  authToken: string | null;
  error: string | null;
  mode: TradingMode;
  executionMode: ExecutionMode;
  paused: boolean;
  cexTradingEnabled: boolean;
  pmTradingEnabled: boolean;
  balance: number;
  equity: number;
  initialBalance: number;
  dailyLlmCost: number;
  dailyLlmBudget: number;
  positions: Position[];
  pendingTickets: ExecutionTicket[];
  pipeline: Partial<Record<PipelineNodeId, PipelineNodeState>>;
  selectedNodeId: PipelineNodeId | null;
  events: FeedEvent[];
  equityCurve: EquityPoint[];
  tradeHistory: TradeRecord[];
  marketQuotes: MarketQuote[];
  polymarketQuotes: PolymarketQuote[];
  setSelectedNode: (nodeId: PipelineNodeId | null) => void;
  clearError: () => void;
  login: (password: string) => Promise<void>;
  fetchSnapshot: () => Promise<void>;
  applyEvent: (event: FeedEvent) => void;
  connectWs: () => () => void;
  toggleKillSwitch: () => Promise<void>;
  setExecutionMode: (mode: ExecutionMode) => Promise<void>;
  setMarketEnabled: (market: "cex" | "polymarket", enabled: boolean) => Promise<void>;
  syncExchanges: () => Promise<void>;
  triggerNow: (symbol?: string, market?: MarketType) => Promise<void>;
  deleteHistory: (params: {
    startIso: string | null;
    endIso: string | null;
    includeTrades: boolean;
    includeEquity: boolean;
    includeEvents: boolean;
    resetAccount: boolean;
  }) => Promise<DeleteHistoryResult>;
  approveTicket: (ticketId: string) => Promise<void>;
  rejectTicket: (ticketId: string) => Promise<void>;
}

export const useBotStore = create<BotStore>((set, get) => ({
  connected: false,
  loading: true,
  authRequired: false,
  authToken: readStoredToken(),
  error: null,
  mode: "paper",
  executionMode: "ticket",
  paused: false,
  cexTradingEnabled: true,
  pmTradingEnabled: true,
  balance: 1000,
  equity: 1000,
  initialBalance: 1000,
  dailyLlmCost: 0,
  dailyLlmBudget: 2,
  positions: [],
  pendingTickets: [],
  pipeline: {},
  selectedNodeId: "chief",
  events: [],
  equityCurve: [],
  tradeHistory: [],
  marketQuotes: [],
  polymarketQuotes: [],

  setSelectedNode: (nodeId) => set({ selectedNodeId: nodeId }),
  clearError: () => set({ error: null }),

  login: async (password) => {
    const res = await fetch(`${API_BASE}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    if (!res.ok) {
      throw new Error(res.status === 401 ? "密碼錯誤，請再試一次。" : `HTTP ${res.status}`);
    }
    const data = (await res.json()) as { token?: string };
    const token = data.token ?? "";
    if (typeof window !== "undefined" && token) {
      window.sessionStorage.setItem(AUTH_STORAGE_KEY, token);
    }
    set({ authToken: token || null, authRequired: false, error: null });
    await get().fetchSnapshot();
  },

  fetchSnapshot: async () => {
    try {
      const token = get().authToken ?? readStoredToken();
      const res = await fetch(`${API_BASE}/api/snapshot`, {
        cache: "no-store",
        headers: buildAuthHeaders(token),
      });
      if (res.status === 401) {
        if (typeof window !== "undefined") {
          window.sessionStorage.removeItem(AUTH_STORAGE_KEY);
        }
        set({ loading: false, authRequired: true, authToken: null, error: null });
        return;
      }
      if (!res.ok) {
        throw new Error(`Snapshot HTTP ${res.status}`);
      }
      const data: SnapshotResponse = await res.json();
      set({
        loading: false,
        authRequired: false,
        error: null,
        mode: data.mode,
        executionMode: data.execution_mode,
        paused: data.paused,
        cexTradingEnabled: data.cex_trading_enabled ?? true,
        pmTradingEnabled: data.pm_trading_enabled ?? true,
        balance: data.balance,
        equity: data.equity,
        initialBalance: data.initial_balance,
        dailyLlmCost: data.daily_llm_cost,
        dailyLlmBudget: data.daily_llm_budget,
        positions: data.positions,
        pendingTickets: data.pending_tickets,
        pipeline: data.pipeline,
        events: data.recent_events,
        equityCurve: data.equity_curve,
        tradeHistory: data.trade_history ?? [],
        marketQuotes: data.market_quotes ?? [],
        polymarketQuotes: data.polymarket_quotes ?? [],
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : "無法連線至後端伺服器";
      set({ loading: false, error: message });
    }
  },

  applyEvent: (event) => {
    set((state) => {
      const next: Partial<BotStore> = {};

      if (
        event.type !== "PRICE_TICK" &&
        event.type !== "PIPELINE_RESET" &&
        event.type !== "MARKET_TICK"
      ) {
        const deduped = state.events.filter((e) => e.id !== event.id);
        next.events = [event, ...deduped].slice(0, 60);
      }

      if (event.type === "MARKET_TICK") {
        if (Array.isArray(event.data.quotes)) {
          next.marketQuotes = event.data.quotes as MarketQuote[];
        }
        if (Array.isArray(event.data.polymarket_quotes)) {
          next.polymarketQuotes = event.data.polymarket_quotes as PolymarketQuote[];
        }
      }

      if (event.type === "PIPELINE_RESET" && event.data.pipeline) {
        next.pipeline = event.data.pipeline as Record<
          PipelineNodeId,
          PipelineNodeState
        >;
      }

      if (event.type === "AGENT_STEP" && event.data.node) {
        const node = event.data.node as PipelineNodeState;
        next.pipeline = { ...state.pipeline, [node.node_id]: node };
        next.selectedNodeId = node.node_id;
        if (typeof event.data.daily_llm_cost === "number") {
          next.dailyLlmCost = event.data.daily_llm_cost;
        }
      }

      if (event.type === "TICKET_PENDING" && event.data.ticket) {
        const ticket = event.data.ticket as ExecutionTicket;
        const exists = state.pendingTickets.some((t) => t.id === ticket.id);
        if (!exists) {
          next.pendingTickets = [ticket, ...state.pendingTickets];
        }
      }

      if (event.type === "ORDER_FILLED" && event.data.position) {
        const pos = event.data.position as Position;
        next.positions = [
          pos,
          ...state.positions.filter((p) => p.id !== pos.id),
        ];
        next.pendingTickets = state.pendingTickets.filter(
          (t) => t.client_order_id !== pos.client_order_id
        );
        if (typeof event.data.balance === "number") {
          next.balance = event.data.balance;
        }
        if (typeof event.data.equity === "number") {
          next.equity = event.data.equity;
        }
        if (event.data.equity_point) {
          const point = event.data.equity_point as EquityPoint;
          next.equityCurve = [...state.equityCurve, point].slice(-60);
        }
        if (event.data.trade) {
          const trade = event.data.trade as TradeRecord;
          next.tradeHistory = [
            trade,
            ...state.tradeHistory.filter((t) => t.id !== trade.id),
          ].slice(0, 50);
        }
      }

      if (event.type === "POSITION_CLOSED" && event.data.position) {
        const closed = event.data.position as Position;
        next.positions = state.positions.filter((p) => p.id !== closed.id);
        if (typeof event.data.balance === "number") {
          next.balance = event.data.balance;
        }
        if (typeof event.data.equity === "number") {
          next.equity = event.data.equity;
        }
        if (event.data.equity_point) {
          const point = event.data.equity_point as EquityPoint;
          next.equityCurve = [...state.equityCurve, point].slice(-60);
        }
        if (event.data.trade) {
          const trade = event.data.trade as TradeRecord;
          next.tradeHistory = [
            trade,
            ...state.tradeHistory.filter((t) => t.id !== trade.id),
          ].slice(0, 50);
        }
      }

      if (event.type === "PRICE_TICK" && event.data.position) {
        const updated = event.data.position as Position;
        next.positions = state.positions.map((p) =>
          p.id === updated.id ? updated : p
        );
        if (typeof event.data.equity === "number") {
          next.equity = event.data.equity;
        }
      }

      if (event.type === "STEP_BLOCKED" && typeof event.data.ticket_id === "string") {
        next.pendingTickets = state.pendingTickets.filter(
          (t) => t.id !== event.data.ticket_id
        );
      }

      if (event.type === "SYSTEM_STATUS") {
        if (typeof event.data.paused === "boolean") {
          next.paused = event.data.paused;
        }
        if (
          event.data.execution_mode === "ticket" ||
          event.data.execution_mode === "auto"
        ) {
          next.executionMode = event.data.execution_mode;
        }
        if (typeof event.data.cex_trading_enabled === "boolean") {
          next.cexTradingEnabled = event.data.cex_trading_enabled;
        }
        if (typeof event.data.pm_trading_enabled === "boolean") {
          next.pmTradingEnabled = event.data.pm_trading_enabled;
        }
        if (typeof event.data.balance === "number") {
          next.balance = event.data.balance;
        }
        if (typeof event.data.equity === "number") {
          next.equity = event.data.equity;
        }
        if (event.data.equity_point) {
          const pt = event.data.equity_point as EquityPoint;
          next.equityCurve = [...state.equityCurve, pt].slice(-60);
        }
      }

      return next;
    });
  },

  connectWs: () => {
    let closedByUser = false;
    let socket: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;

    const open = () => {
      if (closedByUser) return;
      const token = get().authToken ?? readStoredToken();
      const baseWs = resolveWsUrl();
      const wsTarget = token
        ? `${baseWs}?token=${encodeURIComponent(token)}`
        : baseWs;
      socket = new WebSocket(wsTarget);
      socket.onopen = () => {
        attempt = 0;
        set({ connected: true, error: null });
        void get().fetchSnapshot();
      };
      socket.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(msg.data) as FeedEvent;
          get().applyEvent(parsed);
        } catch {
          // Ignore malformed frame
        }
      };
      socket.onclose = (ev) => {
        set({ connected: false });
        if (ev.code === 4401) {
          set({ authRequired: true, authToken: null });
          return;
        }
        if (!closedByUser) {
          const delay = Math.min(8000, 1000 * 2 ** attempt);
          attempt += 1;
          retryTimer = setTimeout(open, delay);
        }
      };
      socket.onerror = () => {
        socket?.close();
      };
    };

    void get().fetchSnapshot();
    open();

    return () => {
      closedByUser = true;
      if (retryTimer) clearTimeout(retryTimer);
      socket?.close();
    };
  },

  toggleKillSwitch: async () => {
    try {
      const nextPaused = !get().paused;
      const res = await fetch(`${API_BASE}/api/kill-switch`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken, true),
        body: JSON.stringify({ paused: nextPaused }),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
        return;
      }
      if (res.ok) {
        set({ paused: nextPaused, error: null });
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : "無法連線後端" });
    }
  },

  setExecutionMode: async (executionMode) => {
    try {
      const res = await fetch(`${API_BASE}/api/execution-mode`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken, true),
        body: JSON.stringify({ execution_mode: executionMode }),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
        return;
      }
      if (res.ok) {
        set({ executionMode, error: null });
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : "無法連線後端" });
    }
  },

  setMarketEnabled: async (market, enabled) => {
    try {
      const nextCex = market === "cex" ? enabled : get().cexTradingEnabled;
      const nextPm = market === "polymarket" ? enabled : get().pmTradingEnabled;
      const res = await fetch(`${API_BASE}/api/control/markets`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken, true),
        body: JSON.stringify({ cex_enabled: nextCex, pm_enabled: nextPm }),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
        return;
      }
      if (res.ok) {
        const data = (await res.json()) as {
          cex_trading_enabled?: boolean;
          pm_trading_enabled?: boolean;
        };
        set({
          cexTradingEnabled: data.cex_trading_enabled ?? nextCex,
          pmTradingEnabled: data.pm_trading_enabled ?? nextPm,
          error: null,
        });
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : "無法連線後端" });
    }
  },

  syncExchanges: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/reconcile`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
        return;
      }
      if (!res.ok) {
        const detail = await res.text();
        set({ error: `同步失敗：${detail}` });
        return;
      }
      set({ error: null });
      await get().fetchSnapshot();
    } catch (err) {
      set({ error: err instanceof Error ? err.message : "無法連線後端" });
    }
  },

  triggerNow: async (symbol, market) => {
    try {
      const payload: Record<string, string> = {};
      if (symbol) payload.symbol = symbol;
      if (market) payload.market = market;
      const res = await fetch(`${API_BASE}/api/trigger-now`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken, true),
        body: JSON.stringify(payload),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
        return;
      }
      if (!res.ok) {
        const detail = await res.text();
        set({ error: `觸發失敗：${detail}` });
      } else {
        set({ error: null });
      }
    } catch (err) {
      set({ error: `觸發失敗：${err instanceof Error ? err.message : "無法連線後端"}` });
    }
  },

  deleteHistory: async (params) => {
    const res = await fetch(`${API_BASE}/api/history/delete`, {
      method: "POST",
      headers: buildAuthHeaders(get().authToken, true),
      body: JSON.stringify({
        start_iso: params.startIso,
        end_iso: params.endIso,
        include_trades: params.includeTrades,
        include_equity: params.includeEquity,
        include_events: params.includeEvents,
        reset_account: params.resetAccount,
      }),
    });
    if (res.status === 401) {
      set({ authRequired: true, authToken: null });
      throw new Error("登入已過期，請重新登入。");
    }
    if (!res.ok) {
      const detail = await res.text();
      throw new Error(detail || `HTTP ${res.status}`);
    }
    const result = (await res.json()) as DeleteHistoryResult;
    await get().fetchSnapshot();
    return result;
  },

  approveTicket: async (ticketId) => {
    try {
      const res = await fetch(`${API_BASE}/api/tickets/${ticketId}/approve`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
        return;
      }
      if (!res.ok) {
        const detail = await res.text();
        set({ error: `核准失敗：${detail}` });
        if (detail.includes("already approved") || detail.includes("already rejected")) {
          await get().fetchSnapshot();
        }
      } else {
        set({ error: null });
      }
    } catch (err) {
      set({
        error: `核准失敗：${err instanceof Error ? err.message : "無法連線至後端伺服器"}`,
      });
    }
  },

  rejectTicket: async (ticketId) => {
    try {
      const res = await fetch(`${API_BASE}/api/tickets/${ticketId}/reject`, {
        method: "POST",
        headers: buildAuthHeaders(get().authToken),
      });
      if (res.status === 401) {
        set({ authRequired: true, authToken: null });
      } else if (res.ok) {
        set({ error: null });
      }
    } catch (err) {
      set({
        error: `拒絕工單失敗：${err instanceof Error ? err.message : "無法連線至後端伺服器"}`,
      });
    }
  },
}));
