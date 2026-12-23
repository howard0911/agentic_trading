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
  code: string;
  title: string;
  subtitle: string;
  status: NodeStatus;
  selected: boolean;
}

const NODE_META: Record<
  PipelineNodeId,
  { code: string; title: string; subtitle: string; x: number; y: number }
> = {
  trigger: { code: "01", title: "免費濾網", subtitle: "Python 異動檢查", x: 10, y: 105 },
  cex_analyst: { code: "02a", title: "CEX 分析師", subtitle: "量價與技術指標", x: 200, y: 30 },
  pm_analyst: { code: "02b", title: "預測市場", subtitle: "新聞與勝率估算", x: 200, y: 180 },
  bull: { code: "03a", title: "多方辯手", subtitle: "看多證據彙整", x: 400, y: 30 },
  bear: { code: "03b", title: "空方辯手", subtitle: "風險與反駁", x: 400, y: 180 },
  chief: { code: "04", title: "決策主腦", subtitle: "JSON 提案 + 記憶", x: 590, y: 105 },
  risk: { code: "05", title: "純程式風控", subtitle: "一票否決守門員", x: 780, y: 105 },
  gate: { code: "06", title: "執行閘門", subtitle: "工單 / 測試網下單", x: 970, y: 105 },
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
  const surfaceStyles: Record<NodeStatus, string> = {
    idle: "border-[#26262b] bg-[#111113] text-zinc-200",
    running: "border-amber-500/60 bg-[#15130f] text-zinc-100",
    passed: "border-emerald-500/45 bg-[#0f1412] text-zinc-100",
    blocked: "border-rose-500/60 bg-[#161012] text-zinc-100",
  };

  const dotStyles: Record<NodeStatus, string> = {
    idle: "bg-zinc-600",
    running: "bg-amber-400 animate-pulse motion-reduce:animate-none",
    passed: "bg-emerald-500",
    blocked: "bg-rose-500",
  };

  return (
    <div
      className={`relative w-40 cursor-pointer overflow-hidden rounded border px-3 py-2.5 transition-colors ${
        surfaceStyles[data.status]
      } ${data.selected ? "ring-1 ring-zinc-300" : "hover:border-zinc-500"}`}
    >
      <Handle
        type="target"
        position={RFPosition.Left}
        className="!h-1.5 !w-1.5 !border-0 !bg-zinc-600"
      />
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-[10px] text-zinc-500">{data.code}</span>
        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotStyles[data.status]}`} />
      </div>
      <div className="mt-1 truncate text-xs font-semibold text-zinc-100">{data.title}</div>
      <div className="mt-0.5 truncate text-[11px] text-zinc-400">{data.subtitle}</div>
      <Handle
        type="source"
        position={RFPosition.Right}
        className="!h-1.5 !w-1.5 !border-0 !bg-zinc-600"
      />

      {data.status === "running" && (
        <div className="animate-node-scan absolute bottom-0 left-0 h-[2px] w-2/5 bg-amber-400" />
      )}
      {data.status === "passed" && (
        <div className="absolute bottom-0 left-0 h-[2px] w-full bg-emerald-500/80" />
      )}
      {data.status === "blocked" && (
        <div className="absolute bottom-0 left-0 h-[2px] w-full bg-rose-500/80" />
      )}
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
          code: meta.code,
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
      const running = srcStatus === "passed" && tgtStatus === "running";
      const passed = srcStatus === "passed" && tgtStatus === "passed";
      const active = running || passed;
      const blocked = tgtStatus === "blocked";
      return {
        id: `${source}-${target}`,
        source,
        target,
        animated: active,
        style: {
          stroke: blocked
            ? "#f43f5e"
            : running
              ? "#f59e0b"
              : passed
                ? "#10b981"
                : "#27272a",
          strokeWidth: active || blocked ? 2 : 1.25,
        },
      };
    });
  }, [pipeline]);

  const runningNode = (Object.keys(NODE_META) as PipelineNodeId[]).find(
    (id) => pipeline[id]?.status === "running"
  );
  const inspected = selectedNodeId ? pipeline[selectedNodeId] : undefined;
  const inspectedMeta = selectedNodeId ? NODE_META[selectedNodeId] : undefined;

  return (
    <section className="rounded-md border border-[#222226] bg-[#111113]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#222226] px-4 py-2.5">
        <div className="flex items-center gap-2.5">
          <h2 className="text-xs font-semibold text-zinc-100">多 Agent 決策流水線</h2>
          <span className="text-zinc-700">/</span>
          <span
            className={`rounded px-1.5 py-0.5 font-mono text-[11px] ${
              runningNode
                ? "bg-amber-500/10 text-amber-400"
                : "bg-zinc-900 text-zinc-400"
            }`}
          >
            {runningNode ? `執行中：${NODE_META[runningNode].title}` : "待命監控中"}
          </span>
        </div>
        <div className="flex items-center gap-3 text-xs text-zinc-400">
          <span className="flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-amber-400" /> 執行中
          </span>
          <span className="flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" /> 通過
          </span>
          <span className="flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-rose-500" /> 攔截
          </span>
        </div>
      </div>

      <div className="h-72 w-full overflow-hidden border-b border-[#222226] bg-[#0b0b0d]">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodeClick={(_, node) => setSelectedNode(node.id as PipelineNodeId)}
          fitView
          fitViewOptions={{ padding: 0.14 }}
          panOnDrag={false}
          zoomOnScroll={false}
          zoomOnPinch={false}
          zoomOnDoubleClick={false}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
        >
          <Background color="#222228" gap={18} size={1} />
        </ReactFlow>
      </div>

      <div className="bg-[#0c0c0e] px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-semibold text-zinc-200">
            {inspectedMeta
              ? `${inspectedMeta.code} ${inspectedMeta.title} — 推理摘要`
              : "點擊上方任一節點查看推理摘要"}
          </span>
          <div className="flex items-center gap-3 font-mono text-xs tabular-nums text-zinc-500">
            {inspected?.confidence !== null && inspected?.confidence !== undefined && (
              <span>信心度 {Math.round(inspected.confidence * 100)}%</span>
            )}
            <span>本步花費 ${(inspected?.token_cost ?? 0).toFixed(4)}</span>
          </div>
        </div>
        <p className="mt-1.5 font-mono text-xs leading-relaxed text-zinc-300">
          {inspected?.summary ?? "等待下一次市場異動觸發..."}
        </p>
      </div>
    </section>
  );
}
