export type TradingMode = "paper" | "testnet" | "live";
export type ExecutionMode = "ticket" | "auto";
export type MarketType = "cex" | "polymarket" | "system";
export type TradeSide = "BUY" | "SELL" | "YES" | "NO";
export type NodeStatus = "idle" | "running" | "passed" | "blocked";
export type TicketStatus = "pending" | "approved" | "rejected";
export type PositionStatus = "open" | "closed";

export type PipelineNodeId =
  | "trigger"
  | "cex_analyst"
  | "pm_analyst"
  | "bull"
  | "bear"
  | "chief"
  | "risk"
  | "gate";

export interface Position {
  id: string;
  client_order_id: string;
  market: MarketType;
  symbol: string;
  title: string;
  side: TradeSide;
  entry_price: number;
  current_price: number;
  size_usd: number;
  stop_loss: number;
  take_profit: number;
  pnl_usd: number;
  pnl_pct: number;
  status: PositionStatus;
  opened_at: string;
  closed_at: string | null;
  expires_at?: string | null;
}

export interface ExecutionTicket {
  id: string;
  client_order_id: string;
  market: MarketType;
  symbol: string;
  title: string;
  side: TradeSide;
  entry_price: number;
  size_usd: number;
  stop_loss: number;
  take_profit: number;
  confidence: number;
  bull_summary: string;
  bear_summary: string;
  chief_reason: string;
  status: TicketStatus;
  created_at: string;
  expires_at?: string | null;
}

export interface PipelineNodeState {
  node_id: PipelineNodeId;
  status: NodeStatus;
  summary: string;
  confidence: number | null;
  token_cost: number;
  updated_at: string;
}

export interface EquityPoint {
  timestamp: string;
  equity: number;
}

export interface MarketQuote {
  exchange: string;
  symbol: string;
  price: number;
  change_24h_pct: number;
  high_24h: number;
  low_24h: number;
  updated_at: string;
}

export interface PolymarketQuote {
  market_id: string;
  slug: string;
  question: string;
  yes_token_id: string;
  no_token_id: string;
  yes_price: number;
  no_price: number;
  spread: number;
  volume_24h: number;
  liquidity: number;
  end_date: string | null;
  updated_at: string;
}

export interface TradeRecord {
  id: string;
  client_order_id: string;
  position_id: string;
  market: MarketType;
  symbol: string;
  title: string;
  side: TradeSide;
  action: "OPEN" | "CLOSE";
  price: number;
  size_usd: number;
  pnl_usd: number | null;
  pnl_pct: number | null;
  reason: string;
  executed_at: string;
}

export interface FeedEvent {
  id: string;
  timestamp: string;
  type:
    | "PIPELINE_RESET"
    | "AGENT_STEP"
    | "TICKET_PENDING"
    | "ORDER_FILLED"
    | "POSITION_CLOSED"
    | "PRICE_TICK"
    | "MARKET_TICK"
    | "STEP_BLOCKED"
    | "SYSTEM_STATUS";
  market: MarketType;
  tag: string;
  message: string;
  node_id: PipelineNodeId | null;
  status: NodeStatus | null;
  token_cost: number;
  data: Record<string, unknown>;
}

export interface SnapshotResponse {
  mode: TradingMode;
  execution_mode: ExecutionMode;
  paused: boolean;
  cex_trading_enabled?: boolean;
  pm_trading_enabled?: boolean;
  balance: number;
  equity: number;
  initial_balance: number;
  daily_llm_cost: number;
  daily_llm_budget: number;
  positions: Position[];
  pending_tickets: ExecutionTicket[];
  pipeline: Record<PipelineNodeId, PipelineNodeState>;
  recent_events: FeedEvent[];
  equity_curve: EquityPoint[];
  trade_history: TradeRecord[];
  market_quotes: MarketQuote[];
  polymarket_quotes?: PolymarketQuote[];
}
