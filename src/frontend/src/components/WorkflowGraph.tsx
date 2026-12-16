import { memo, useCallback, useEffect, useMemo, useState } from "react";
import dagre from "@dagrejs/dagre";
import {
  applyNodeChanges,
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeChange,
  type NodeProps,
  type ReactFlowInstance,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { AlertTriangle, CheckCircle2, Circle, Loader2, RotateCcw, XCircle } from "lucide-react";
import type { StageNodeData } from "../data/mockOrchestrator";

const NODE_WIDTH = 174;
const NODE_HEIGHT = 94;
const MAX_STAGES_PER_ROW = 5;
const ROW_GAP = 60;

function formatDuration(sec: number): string {
  if (sec <= 0) return "—";
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m > 0 ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
}

type StageFlowNode = Node<{ stage: StageNodeData; selected: boolean }, "stage">;

const StageNodeComponent = memo(function StageNodeComponent({ data }: NodeProps<StageFlowNode>) {
  const { stage, selected } = data;
  const Icon =
    stage.status === "done"
      ? CheckCircle2
      : stage.status === "running"
        ? Loader2
        : stage.status === "waiting"
          ? AlertTriangle
          : stage.status === "failed"
            ? XCircle
            : Circle;

  const stateColor =
    stage.status === "done"
      ? "var(--state-done)"
      : stage.status === "running"
        ? "var(--state-running)"
        : stage.status === "waiting"
          ? "var(--state-waiting)"
          : stage.status === "failed"
            ? "var(--state-failed)"
            : "var(--text-muted)";

  return (
    <div
      className={`stage-node ${stage.status}`}
      style={
        selected
          ? { outline: "2px solid var(--state-running)", outlineOffset: 2 }
          : undefined
      }
    >
      <Handle
        id="left"
        type="target"
        position={Position.Left}
        className="rf-handle"
        style={{ borderColor: stateColor }}
      />
      <Handle
        id="top"
        type="target"
        position={Position.Top}
        className="rf-handle"
        style={{ borderColor: stateColor }}
      />

      <div className="stage-node-head">
        <span className="row" style={{ gap: 6 }}>
          <Icon size={14} style={{ color: stateColor, flexShrink: 0 }} />
          <span className="stage-node-name">{stage.label}</span>
        </span>
        <span className={`badge ${stage.status === "pending" ? "idle" : stage.status}`}>
          {stage.status}
        </span>
      </div>

      <div className="stage-node-step" title={stage.currentStep}>
        {stage.currentStep}
      </div>

      <div className="stage-node-foot">
        <span>{stage.role ?? "engine"}</span>
        <span>{formatDuration(stage.durationSec)}</span>
      </div>

      <Handle
        id="right"
        type="source"
        position={Position.Right}
        className="rf-handle"
        style={{ borderColor: stateColor }}
      />
      <Handle
        id="bottom"
        type="source"
        position={Position.Bottom}
        className="rf-handle"
        style={{ borderColor: stateColor }}
      />
    </div>
  );
});

const nodeTypes = { stage: StageNodeComponent };

function layoutRowWithDagre(
  rowStages: StageNodeData[],
): Map<string, { x: number; y: number }> {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: "LR", nodesep: 30, ranksep: 28, marginx: 16, marginy: 16 });

  const ids = new Set(rowStages.map((s) => s.id));
  for (const stage of rowStages) {
    g.setNode(stage.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  }
  for (const stage of rowStages) {
    for (const dep of stage.dependsOn) {
      if (ids.has(dep)) {
        g.setEdge(dep, stage.id);
      }
    }
  }
  dagre.layout(g);

  const positions = new Map<string, { x: number; y: number }>();
  for (const stage of rowStages) {
    const pos = g.node(stage.id);
    positions.set(stage.id, {
      x: (pos?.x ?? 0) - NODE_WIDTH / 2,
      y: (pos?.y ?? 0) - NODE_HEIGHT / 2,
    });
  }
  return positions;
}

function layoutWithDagre(
  stages: StageNodeData[],
  selectedStageId: string | null,
): { nodes: StageFlowNode[]; edges: Edge[] } {
  const rows: StageNodeData[][] = [];
  for (let i = 0; i < stages.length; i += MAX_STAGES_PER_ROW) {
    rows.push(stages.slice(i, i + MAX_STAGES_PER_ROW));
  }

  const rowOf = new Map<string, number>();
  const nodes: StageFlowNode[] = [];
  rows.forEach((rowStages, rowIdx) => {
    const rowPos = layoutRowWithDagre(rowStages);
    const yOffset = rowIdx * (NODE_HEIGHT + ROW_GAP);
    for (const stage of rowStages) {
      rowOf.set(stage.id, rowIdx);
      const p = rowPos.get(stage.id) ?? { x: 0, y: 0 };
      nodes.push({
        id: stage.id,
        type: "stage",
        position: { x: p.x, y: p.y + yOffset },
        initialWidth: NODE_WIDTH,
        initialHeight: NODE_HEIGHT,
        data: { stage, selected: stage.id === selectedStageId },
      });
    }
  });

  const edges: Edge[] = [];
  for (const stage of stages) {
    for (const dep of stage.dependsOn) {
      const sameRow = rowOf.get(dep) === rowOf.get(stage.id);
      const stroke =
        stage.status === "running"
          ? "var(--state-running)"
          : stage.status === "waiting"
            ? "var(--state-waiting)"
            : stage.status === "failed"
              ? "var(--state-failed)"
              : stage.status === "done"
                ? "var(--state-done)"
                : "var(--border-strong)";
      edges.push({
        id: `${dep}->${stage.id}`,
        source: dep,
        target: stage.id,
        sourceHandle: sameRow ? "right" : "bottom",
        targetHandle: sameRow ? "left" : "top",
        type: sameRow ? "smoothstep" : "smoothstep",
        animated: stage.status === "running",
        style: {
          stroke,
          strokeWidth: stage.status === "running" || stage.status === "waiting" ? 2.2 : 1.5,
        },
        markerEnd: { type: MarkerType.ArrowClosed, color: stroke, width: 14, height: 14 },
      });
    }
  }

  return { nodes, edges };
}

export function WorkflowGraph({
  stages,
  selectedStageId,
  onSelectStage,
}: {
  stages: StageNodeData[];
  selectedStageId: string | null;
  onSelectStage: (stageId: string) => void;
}) {
  const computed = useMemo(
    () => layoutWithDagre(stages, selectedStageId),
    [stages, selectedStageId],
  );
  const [nodes, setNodes] = useState<StageFlowNode[]>(computed.nodes);
  const [rfInstance, setRfInstance] = useState<ReactFlowInstance<StageFlowNode, Edge> | null>(null);

  useEffect(() => {
    setNodes(computed.nodes);
  }, [computed.nodes]);

  const onNodesChange = useCallback(
    (changes: NodeChange<StageFlowNode>[]) =>
      setNodes((nds) => applyNodeChanges(changes, nds)),
    [],
  );

  const handleResetLayout = useCallback(() => {
    setNodes(computed.nodes);
    window.requestAnimationFrame(() => {
      void rfInstance?.fitView({ padding: 0.1, duration: 180 });
    });
  }, [computed.nodes, rfInstance]);

  const graphKey = stages.map((s) => s.id).join("-");

  return (
    <div className="workflow-graph-wrap">
      <ReactFlow
        key={graphKey}
        nodes={nodes}
        edges={computed.edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        fitView
        minZoom={0.25}
        maxZoom={1.6}
        fitViewOptions={{ padding: 0.16 }}
        nodesDraggable
        nodesConnectable={false}
        onInit={(instance) => {
          setRfInstance(instance);
          void instance.fitView({ padding: 0.16, duration: 0 });
        }}
        onNodeClick={(_, node) => onSelectStage(node.id)}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1.2} color="var(--canvas-dot)" />
        <Controls showInteractive={false} />
        <MiniMap
          pannable
          zoomable
          style={{ width: 132, height: 74 }}
          nodeColor={(node) => {
            const st = (node as StageFlowNode).data?.stage?.status;
            if (st === "running") return "var(--state-running)";
            if (st === "waiting") return "var(--state-waiting)";
            if (st === "failed") return "var(--state-failed)";
            if (st === "done") return "var(--state-done)";
            return "var(--border-strong)";
          }}
          maskColor="rgba(0, 0, 0, 0.25)"
        />
        <Panel position="top-right">
          <div className="rf-panel-chip">
            <span className="row" style={{ gap: 5 }}>
              <span className="state-dot pulse" style={{ color: "var(--state-running)" }} /> Running
            </span>
            <span className="row" style={{ gap: 5 }}>
              <span className="state-dot" style={{ color: "var(--state-waiting)" }} /> Waiting
            </span>
            <span className="row" style={{ gap: 5 }}>
              <span className="state-dot" style={{ color: "var(--state-failed)" }} /> Failed
            </span>
            <button
              type="button"
              className="btn ghost sm"
              style={{ padding: "2px 6px", fontSize: 11.5 }}
              onClick={handleResetLayout}
              title="Reset dagre layout and fit all stages"
            >
              <RotateCcw size={11} /> Fit
            </button>
          </div>
        </Panel>
      </ReactFlow>
    </div>
  );
}
