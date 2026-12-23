"use client";

import { useMemo } from "react";
import {
  Background,
  Handle,
  Position as RFPosition,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { useBotStore } from "@/store/useBotStore";
import type { NodeStatus, PipelineNodeId } from "@/types/bot";

interface AgentNodeData extends Record<string, unknown> {
  nodeId: PipelineNodeId;
  title: string;
  subtitle: string;
  status: NodeStatus;
  selected: boolean;
}

const NODE_META: Record<
  PipelineNodeId,
  { title: string; subtitle: string; x: number; y: number }
> = {
  trigger: { title: "1. 免費濾網", subtitle: "Python 異動檢查", x: 10, y: 105 },
  cex_analyst: { title: "2a. CEX 分析師", subtitle: "隔離 ccxt 插件", x: 200, y: 30 },
  pm_analyst: { title: "2b. 預測市場", subtitle: "新聞與勝率估算", x: 200, y: 180 },
  bull: { title: "3a. 多方辯手", subtitle: "看多證據", x: 400, y: 30 },
  bear: { title: "3b. 空方辯手", subtitle: "風險反駁", x: 400, y: 180 },
  chief: { title: "4. 決策主腦", subtitle: "JSON 提案 + 記憶", x: 590, y: 105 },
  risk: { title: "5. 純程式風控", subtitle: "一票否決守門員", x: 780, y: 105 },
  gate: { title: "6. 執行閘門", subtitle: "工單 / 模擬成交", x: 970, y: 105 },
};

const EDGE_DEFS: Array<[PipelineNodeId, PipelineNodeId]> = [
  ["trigger", "cex_analyst"],
  ["trigger", "pm_analyst"],
  ["cex_analyst", "bull"],
  ["cex_analyst", "bear"],
  ["pm_analyst", "bull"],
  ["pm_analyst", "bear"],
  ["bull", "chief"],
  ["bear", "chief"],
  ["chief", "risk"],
  ["risk", "gate"],
];

function AgentNode({ data }: NodeProps<Node<AgentNodeData>>) {
  const statusStyles: Record<NodeStatus, string> = {
    idle: "border-slate-700/80 bg-slate-900/90 text-slate-300",
    running:
      "border-amber-400 bg-amber-950/50 text-amber-100 shadow-[0_0_20px_rgba(251,191,36,0.35)]",
    passed:
      "border-emerald-400 bg-emerald-950/50 text-emerald-100 shadow-[0_0_18px_rgba(16,185,129,0.3)]",
    blocked:
      "border-rose-500 bg-rose-950/60 text-rose-100 shadow-[0_0_22px_rgba(244,63,94,0.45)]",
  };

  const dotStyles: Record<NodeStatus, string> = {
    idle: "bg-slate-600",
    running: "bg-amber-400 animate-ping motion-reduce:animate-none",
    passed: "bg-emerald-400",
    blocked: "bg-rose-500",
  };

  return (
    <div
      className={`w-40 cursor-pointer rounded-lg border px-3 py-2.5 transition-colors ${
        statusStyles[data.status]
      } ${data.selected ? "ring-2 ring-sky-400/80" : ""}`}
    >
      <Handle type="target" position={RFPosition.Left} className="!bg-slate-500" />
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-xs font-semibold">{data.title}</span>
        <span className={`h-2 w-2 shrink-0 rounded-full ${dotStyles[data.status]}`} />
      </div>
      <div className="mt-1 truncate text-[11px] opacity-75">{data.subtitle}</div>
      <Handle type="source" position={RFPosition.Right} className="!bg-slate-500" />
    </div>
  );
}

const nodeTypes = { agentNode: AgentNode };

export function PipelineFlow() {
  const { pipeline, selectedNodeId, setSelectedNode } = useBotStore();

  const nodes: Node<AgentNodeData>[] = useMemo(() => {
    return (Object.keys(NODE_META) as PipelineNodeId[]).map((nodeId) => {
      const meta = NODE_META[nodeId];
      const live = pipeline[nodeId];
      return {
        id: nodeId,
        type: "agentNode",
        position: { x: meta.x, y: meta.y },
        data: {
          nodeId,
          title: meta.title,
          subtitle: meta.subtitle,
          status: live?.status ?? "idle",
          selected: selectedNodeId === nodeId,
        },
        draggable: false,
      };
    });
  }, [pipeline, selectedNodeId]);

  const edges: Edge[] = useMemo(() => {
    return EDGE_DEFS.map(([source, target]) => {
      const srcStatus = pipeline[source]?.status ?? "idle";
      const tgtStatus = pipeline[target]?.status ?? "idle";
      const active =
        srcStatus === "passed" && (tgtStatus === "running" || tgtStatus === "passed");
      const blocked = tgtStatus === "blocked";
      return {
        id: `${source}-${target}`,
        source,
        target,
        animated: active,
        style: {
          stroke: blocked
            ? "#f43f5e"
            : active
            ? "#10b981"
            : "#334155",
          strokeWidth: active || blocked ? 2.5 : 1.5,
        },
      };
    });
  }, [pipeline]);

  const inspected = selectedNodeId ? pipeline[selectedNodeId] : undefined;
  const inspectedMeta = selectedNodeId ? NODE_META[selectedNodeId] : undefined;

  return (
    <section className="rounded-2xl border border-slate-800 bg-[#121826] p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            多 Agent 決策流水線（點擊節點可查看白話推理）
          </h2>
          <p className="text-xs text-slate-400">
            綠燈 = 通過、黃燈 = 思考中、紅燈 = 風控攔截或人工拒絕
          </p>
        </div>
        <div className="flex items-center gap-3 text-[11px] text-slate-400">
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-emerald-400" /> 通過
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-amber-400" /> 執行中
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-rose-500" /> 攔截
          </span>
        </div>
      </div>

      <div className="h-72 w-full overflow-hidden rounded-xl border border-slate-800/80 bg-[#0b0f17]">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodeClick={(_, node) => setSelectedNode(node.id as PipelineNodeId)}
          fitView
          fitViewOptions={{ padding: 0.16 }}
          panOnDrag={false}
          zoomOnScroll={false}
          zoomOnPinch={false}
          zoomOnDoubleClick={false}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
        >
          <Background color="#1e293b" gap={20} size={1} />
        </ReactFlow>
      </div>

      <div className="mt-3 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-semibold text-sky-300">
            {inspectedMeta ? inspectedMeta.title : "選擇節點"} — 推理說明
          </span>
          <div className="flex items-center gap-3 text-[11px] text-slate-400">
            {inspected?.confidence !== null && inspected?.confidence !== undefined && (
              <span>信心度：{Math.round(inspected.confidence * 100)}%</span>
            )}
            <span>
              本步 LLM 花費：${(inspected?.token_cost ?? 0).toFixed(4)}
            </span>
          </div>
        </div>
        <p className="mt-1.5 text-sm leading-relaxed text-slate-200">
          {inspected?.summary ?? "等待下一次市場異動觸發..."}
        </p>
      </div>
    </section>
  );
}
