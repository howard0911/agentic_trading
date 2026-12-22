"""Zero-cost mock multi-agent scenario runner driving Phase 1 animations."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass

from adapters.models import (
    ExecutionMode,
    ExecutionTicket,
    FeedEvent,
    MarketType,
    NodeStatus,
    OrderRequest,
    PipelineNodeId,
    PipelineNodeState,
    TicketStatus,
    TradeSide,
    new_id,
    utc_now_iso,
)
from core.database import Database
from core.event_bus import EventBus
from core.paper_broker import PaperBroker

ALL_NODE_IDS: tuple[PipelineNodeId, ...] = (
    "trigger",
    "cex_analyst",
    "pm_analyst",
    "bull",
    "bear",
    "chief",
    "risk",
    "gate",
)


@dataclass(frozen=True)
class MockScenario:
    market: MarketType
    symbol: str
    title: str
    side: TradeSide
    entry_price: float
    size_usd: float
    stop_loss: float
    take_profit: float
    trigger_note: str
    analyst_note: str
    bull_note: str
    bear_note: str
    chief_note: str
    confidence: float
    risk_block_reason: str | None


SCENARIOS: tuple[MockScenario, ...] = (
    MockScenario(
        market=MarketType.CEX,
        symbol="BTC/USDT",
        title="BTC/USDT 突破 15m 均線",
        side=TradeSide.BUY,
        entry_price=94250.0,
        size_usd=80.0,
        stop_loss=92800.0,
        take_profit=96800.0,
        trigger_note="BTC 15 分鐘放量上漲 +1.4%，觸發免費濾網，喚醒 CEX Agent。",
        analyst_note="EMA20 上穿 EMA50，買盤深度健康，滿足 min_notional ($10)。",
        bull_note="現貨買盤淨流入放大，回測支撐未破，盈虧比 1:1.8。",
        bear_note="上方 95,500 存在前高套牢賣壓，需嚴守 92,800 硬停損。",
        chief_note="多頭動能明確且盈虧比合理，建議小倉位 $80 試單。",
        confidence=0.79,
        risk_block_reason=None,
    ),
    MockScenario(
        market=MarketType.POLYMARKET,
        symbol="FED-CUT-YES",
        title="Polymarket: Fed 下次會議降息 25bp (YES)",
        side=TradeSide.YES,
        entry_price=0.62,
        size_usd=50.0,
        stop_loss=0.48,
        take_profit=0.82,
        trigger_note="CPI 數據低於預期，盤口賠率在 3 分鐘內跳動 +6%，喚醒 Polymarket Agent。",
        analyst_note="新聞與利率期貨隱含機率 71%，目前盤口 YES 僅 $0.62，存在 +9% Edge。",
        bull_note="主流財經媒體與 CME FedWatch 同步上修降息機率，盤口反應落後。",
        bear_note="Polymarket 無原生停損且流動性較薄，若官員放鷹可能急跌至 $0.50。",
        chief_note="具備明顯期望值差，建議以固定小倉位 $50 布局 YES。",
        confidence=0.74,
        risk_block_reason=None,
    ),
    MockScenario(
        market=MarketType.CEX,
        symbol="SOL/USDT",
        title="SOL/USDT 急拉追高訊號",
        side=TradeSide.BUY,
        entry_price=218.5,
        size_usd=180.0,
        stop_loss=205.0,
        take_profit=235.0,
        trigger_note="SOL 5 分鐘急拉 +3.1%，觸發異動濾網。",
        analyst_note="短線乖離率過大（RSI 81），波動率飆升。",
        bull_note="迷因與鏈上交易量暴增，短線資金強勢湧入。",
        bear_note="追高風險極大，停損距離達 6.2% 且提案倉位 $180 過重。",
        chief_note="嘗試順勢追價，提案進場 $180。",
        confidence=0.61,
        risk_block_reason="已攔截：單筆倉位 $180 超過總資金 10% 上限，且短線波動過高。",
    ),
    MockScenario(
        market=MarketType.POLYMARKET,
        symbol="ETH-ETF-YES",
        title="Polymarket: 本季現貨 ETH 質押獲批 (YES)",
        side=TradeSide.YES,
        entry_price=0.41,
        size_usd=45.0,
        stop_loss=0.31,
        take_profit=0.64,
        trigger_note="SEC 文件更新釋出正面訊號，事件關注度上升。",
        analyst_note="估算真實勝率約 52%，盤口 YES $0.41，價差 1.2% 屬可接受範圍。",
        bull_note="多家發行商同步補件，歷史類似流程通過率偏高。",
        bear_note="監管時程仍具不確定性，建議嚴控單筆曝險在 $45 以內。",
        chief_note="賠率具備不對稱報酬優勢，提案 $45 買入 YES。",
        confidence=0.68,
        risk_block_reason=None,
    ),
)


def make_idle_pipeline() -> dict[PipelineNodeId, PipelineNodeState]:
    """Build an initial idle state dictionary for all pipeline nodes."""
    now = utc_now_iso()
    return {
        node_id: PipelineNodeState(
            node_id=node_id,
            status=NodeStatus.IDLE,
            summary="等待下一次市場異動觸發...",
            confidence=None,
            token_cost=0.0,
            updated_at=now,
        )
        for node_id in ALL_NODE_IDS
    }


class MockMultiAgentRunner:
    """Drives periodic mock multi-agent rounds and live price ticks for Phase 1."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        broker: PaperBroker,
        daily_llm_budget: float,
    ) -> None:
        self._db = db
        self._bus = bus
        self._broker = broker
        self._daily_llm_budget = daily_llm_budget
        self.paused = False
        self.execution_mode = ExecutionMode.TICKET
        self.pipeline: dict[PipelineNodeId, PipelineNodeState] = make_idle_pipeline()
        self._scenario_idx = 0
        self._tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._pipeline_loop(), name="mock-pipeline-loop"),
            asyncio.create_task(self._price_tick_loop(), name="mock-price-tick-loop"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _set_node(
        self,
        node_id: PipelineNodeId,
        status: NodeStatus,
        summary: str,
        market: MarketType,
        tag: str,
        confidence: float | None,
        token_cost: float,
    ) -> None:
        if token_cost > 0:
            daily_cost = await self._db.add_llm_cost(token_cost)
        else:
            _, _, daily_cost = await self._db.get_account_state()

        node_state = PipelineNodeState(
            node_id=node_id,
            status=status,
            summary=summary,
            confidence=confidence,
            token_cost=token_cost,
            updated_at=utc_now_iso(),
        )
        self.pipeline[node_id] = node_state
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=node_state.updated_at,
                type="AGENT_STEP",
                market=market,
                tag=tag,
                message=summary,
                node_id=node_id,
                status=status,
                token_cost=token_cost,
                data={
                    "node": node_state.model_dump(),
                    "daily_llm_cost": round(daily_cost, 4),
                },
            ),
            persist=(status in (NodeStatus.PASSED, NodeStatus.BLOCKED)),
        )

    async def _reset_pipeline(self, market: MarketType) -> None:
        self.pipeline = make_idle_pipeline()
        await self._bus.emit(
            FeedEvent(
                id=new_id("evt"),
                timestamp=utc_now_iso(),
                type="PIPELINE_RESET",
                market=market,
                tag="新機會掃描",
                message="免費濾網啟動新一輪雙市場掃描",
                node_id=None,
                status=None,
                token_cost=0.0,
                data={"pipeline": {k: v.model_dump() for k, v in self.pipeline.items()}},
            ),
            persist=False,
        )

    async def _pipeline_loop(self) -> None:
        await asyncio.sleep(1.5)
        while True:
            if self.paused:
                await asyncio.sleep(1.0)
                continue

            scenario = SCENARIOS[self._scenario_idx % len(SCENARIOS)]
            self._scenario_idx += 1

            await self._reset_pipeline(scenario.market)
            await asyncio.sleep(0.5)

            # 1. Free Python Trigger
            await self._set_node(
                "trigger",
                NodeStatus.PASSED,
                scenario.trigger_note,
                scenario.market,
                "免費濾網",
                None,
                0.0,
            )
            await asyncio.sleep(0.8)
            if self.paused:
                continue

            # 2. Isolated Market Analyst (CEX or Polymarket plugin)
            analyst_node: PipelineNodeId = (
                "cex_analyst" if scenario.market == MarketType.CEX else "pm_analyst"
            )
            analyst_tag = "CEX 分析師" if scenario.market == MarketType.CEX else "Polymarket 情報員"
            await self._set_node(
                analyst_node, NodeStatus.RUNNING, "正在呼叫隔離市場工具抓取數據...", scenario.market, analyst_tag, None, 0.0
            )
            await asyncio.sleep(0.9)
            await self._set_node(
                analyst_node, NodeStatus.PASSED, scenario.analyst_note, scenario.market, analyst_tag, None, 0.0018
            )
            await asyncio.sleep(0.7)
            if self.paused:
                continue

            # 3. 1-Round Bull vs Bear Debate (parallel highlight)
            await self._set_node(
                "bull", NodeStatus.RUNNING, "正在整理看多論點...", scenario.market, "多方辯手", None, 0.0
            )
            await self._set_node(
                "bear", NodeStatus.RUNNING, "正在尋找潛在風險與反證...", scenario.market, "空方辯手", None, 0.0
            )
            await asyncio.sleep(1.0)
            await self._set_node(
                "bull", NodeStatus.PASSED, scenario.bull_note, scenario.market, "多方辯手", None, 0.0021
            )
            await self._set_node(
                "bear", NodeStatus.PASSED, scenario.bear_note, scenario.market, "空方辯手", None, 0.0021
            )
            await asyncio.sleep(0.8)
            if self.paused:
                continue

            # 4. Chief Agent Decision
            await self._set_node(
                "chief",
                NodeStatus.PASSED,
                f"{scenario.chief_note}（信心度 {int(scenario.confidence * 100)}%）",
                scenario.market,
                "決策主腦",
                scenario.confidence,
                0.0032,
            )
            await asyncio.sleep(0.8)
            if self.paused:
                continue

            # 5. Pure Python RiskManager Guardrail
            open_positions = await self._broker.list_open_positions()
            duplicate_symbol = any(p.symbol == scenario.symbol for p in open_positions)
            balance, _, daily_cost = await self._db.get_account_state()

            block_reason = scenario.risk_block_reason
            if block_reason is None and daily_cost >= self._daily_llm_budget:
                block_reason = f"已攔截：今日 LLM 花費達上限 ${self._daily_llm_budget:.2f}。"
            elif block_reason is None and duplicate_symbol:
                block_reason = f"已攔截：目前已有 {scenario.symbol} 持倉，避免重複加倉。"
            elif block_reason is None and scenario.size_usd > balance:
                block_reason = f"已攔截：可用餘額 ${balance:.2f} 不足下單金額 ${scenario.size_usd:.0f}。"

            if block_reason is not None:
                await self._set_node(
                    "risk", NodeStatus.BLOCKED, block_reason, scenario.market, "風控攔截", None, 0.0
                )
                await self._bus.emit(
                    FeedEvent(
                        id=new_id("evt"),
                        timestamp=utc_now_iso(),
                        type="STEP_BLOCKED",
                        market=scenario.market,
                        tag="風控攔截",
                        message=block_reason,
                        node_id="risk",
                        status=NodeStatus.BLOCKED,
                        token_cost=0.0,
                        data={},
                    ),
                    persist=True,
                )
                await asyncio.sleep(4.5)
                continue

            await self._set_node(
                "risk",
                NodeStatus.PASSED,
                f"通過風控：倉位 ${scenario.size_usd:.0f}、硬停損 {scenario.stop_loss}、min_notional 合格。",
                scenario.market,
                "風控通過",
                None,
                0.0,
            )
            await asyncio.sleep(0.7)

            # 6. Execution Gate (Ticket Mode vs Auto Paper Mode)
            client_order_id = new_id("ord")
            pending_tickets = await self._db.list_pending_tickets()
            if self.execution_mode == ExecutionMode.TICKET and len(pending_tickets) < 2:
                ticket = ExecutionTicket(
                    id=new_id("tkt"),
                    client_order_id=client_order_id,
                    market=scenario.market,
                    symbol=scenario.symbol,
                    title=scenario.title,
                    side=scenario.side,
                    entry_price=scenario.entry_price,
                    size_usd=scenario.size_usd,
                    stop_loss=scenario.stop_loss,
                    take_profit=scenario.take_profit,
                    confidence=scenario.confidence,
                    bull_summary=scenario.bull_note,
                    bear_summary=scenario.bear_note,
                    chief_reason=scenario.chief_note,
                    status=TicketStatus.PENDING,
                    created_at=utc_now_iso(),
                )
                await self._set_node(
                    "gate",
                    NodeStatus.RUNNING,
                    f"已產生工單 {ticket.id}，等待人工核准...",
                    scenario.market,
                    "待審工單",
                    scenario.confidence,
                    0.0,
                )
                await self._broker.create_ticket(ticket)
            else:
                order = OrderRequest(
                    client_order_id=client_order_id,
                    market=scenario.market,
                    symbol=scenario.symbol,
                    title=scenario.title,
                    side=scenario.side,
                    entry_price=scenario.entry_price,
                    size_usd=scenario.size_usd,
                    stop_loss=scenario.stop_loss,
                    take_profit=scenario.take_profit,
                    reason=scenario.chief_note,
                )
                await self._broker.place_order(order)
                await self._set_node(
                    "gate",
                    NodeStatus.PASSED,
                    f"自動模擬盤成交：{scenario.symbol} ${scenario.size_usd:.0f}",
                    scenario.market,
                    "自動成交",
                    scenario.confidence,
                    0.0,
                )

            await asyncio.sleep(5.5)

    async def _price_tick_loop(self) -> None:
        while True:
            await asyncio.sleep(1.5)
            if self.paused:
                continue
            positions = await self._broker.list_open_positions()
            for pos in positions:
                band = pos.take_profit - pos.stop_loss
                step = random.uniform(-0.10, 0.12) * band
                raw_next = pos.current_price + step
                if pos.market == MarketType.POLYMARKET:
                    next_price = round(max(0.01, min(0.99, raw_next)), 3)
                else:
                    next_price = round(max(0.01, raw_next), 2)
                await self._broker.mark_position_price(pos.id, next_price)
