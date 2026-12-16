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
import { AlertTriangle, CheckCircle2, CircleDot, RotateCcw } from "lucide-react";
import type { GithubTicketRelationNode, GithubTreeEdge } from "../types/orchestrator";

const NODE_WIDTH = 220;
const NODE_HEIGHT = 86;

type TicketFlowNode = Node<{ ticket: GithubTicketRelationNode; selected: boolean }, "ticket">;

const TicketNodeComponent = memo(function TicketNodeComponent({
  data,
}: NodeProps<TicketFlowNode>) {
  const { ticket, selected } = data;
  const openBlockers = ticket.blocked_by.filter((b) => b.state === "open").length;
  const isClosed = ticket.state !== "open";
  const statusClass = isClosed ? "done" : openBlockers > 0 ? "waiting" : "running";
  const Icon = isClosed ? CheckCircle2 : openBlockers > 0 ? AlertTriangle : CircleDot;
  const iconColor = isClosed
    ? "var(--state-done)"
    : openBlockers > 0
      ? "var(--state-waiting)"
      : "var(--state-running)";

  return (
    <div
      className={`stage-node ${statusClass}`}
      style={{
        width: NODE_WIDTH,
        ...(selected ? { outline: "2px solid var(--state-running)", outlineOffset: 2 } : {}),
      }}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="rf-handle"
        style={{ borderColor: iconColor }}
      />
      <div className="stage-node-head">
        <span className="row" style={{ gap: 6, minWidth: 0 }}>
          <Icon size={13} style={{ color: iconColor, flexShrink: 0 }} />
          <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
            #{ticket.number}
          </span>
        </span>
        <span className="badge idle">{ticket.issue_type || ticket.tier || "issue"}</span>
      </div>
      <div className="stage-node-step" title={ticket.title}>
        {ticket.title}
      </div>
      <div className="stage-node-foot">
        <span className="truncate">{ticket.project_fields.Status || ticket.state}</span>
        {openBlockers > 0 ? (
          <span style={{ color: "var(--state-waiting)", fontWeight: 600 }}>
            {openBlockers} blocker{openBlockers === 1 ? "" : "s"}
          </span>
        ) : ticket.sub_issues.length > 0 ? (
          <span>{ticket.sub_issues.length} sub</span>
        ) : (
          <span>{ticket.project_fields.Size || "—"}</span>
        )}
      </div>
      <Handle
        type="source"
        position={Position.Right}
        className="rf-handle"
        style={{ borderColor: iconColor }}
      />
    </div>
  );
});

const nodeTypes = { ticket: TicketNodeComponent };

function layoutTicketGraph(
  tickets: GithubTicketRelationNode[],
  relEdges: GithubTreeEdge[],
  selectedId: string | null,
): { nodes: TicketFlowNode[]; edges: Edge[] } {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: "LR", nodesep: 28, ranksep: 64, marginx: 20, marginy: 20 });

  const idSet = new Set(tickets.map((t) => t.id));
  for (const t of tickets) {
    g.setNode(t.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  }

  const edges: Edge[] = [];
  for (const e of relEdges) {
    if (!idSet.has(e.source) || !idSet.has(e.target)) continue;
    g.setEdge(e.source, e.target);
    const isBlocks = e.kind === "blocks";
    const stroke = isBlocks ? "var(--state-waiting)" : "var(--border-strong)";
    edges.push({
      id: e.id,
      source: e.source,
      target: e.target,
      type: "smoothstep",
      animated: isBlocks,
      label: isBlocks ? "blocks" : undefined,
      labelStyle: isBlocks
        ? { fill: "var(--state-waiting)", fontSize: 10, fontWeight: 600 }
        : undefined,
      labelBgStyle: isBlocks ? { fill: "var(--bg-surface)", fillOpacity: 0.9 } : undefined,
      style: {
        stroke,
        strokeWidth: isBlocks ? 2 : 1.5,
        strokeDasharray: isBlocks ? "5 4" : undefined,
      },
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke, width: 14, height: 14 },
    });
  }

  dagre.layout(g);

  const nodes: TicketFlowNode[] = tickets.map((ticket) => {
    const pos = g.node(ticket.id);
    return {
      id: ticket.id,
      type: "ticket",
      position: {
        x: (pos?.x ?? 0) - NODE_WIDTH / 2,
        y: (pos?.y ?? 0) - NODE_HEIGHT / 2,
      },
      initialWidth: NODE_WIDTH,
      initialHeight: NODE_HEIGHT,
      data: { ticket, selected: ticket.id === selectedId },
    };
  });

  return { nodes, edges };
}

export function TicketDependencyGraph({
  tickets,
  edges: relEdges,
  selectedId,
  onSelect,
}: {
  tickets: GithubTicketRelationNode[];
  edges: GithubTreeEdge[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const computed = useMemo(
    () => layoutTicketGraph(tickets, relEdges, selectedId),
    [tickets, relEdges, selectedId],
  );
  const [nodes, setNodes] = useState<TicketFlowNode[]>(computed.nodes);
  const [rfInstance, setRfInstance] = useState<ReactFlowInstance<TicketFlowNode, Edge> | null>(
    null,
  );

  useEffect(() => {
    setNodes(computed.nodes);
  }, [computed.nodes]);

  const onNodesChange = useCallback(
    (changes: NodeChange<TicketFlowNode>[]) =>
      setNodes((nds) => applyNodeChanges(changes, nds)),
    [],
  );

  const handleReset = useCallback(() => {
    setNodes(computed.nodes);
    window.requestAnimationFrame(() => {
      void rfInstance?.fitView({ padding: 0.14, duration: 180 });
    });
  }, [computed.nodes, rfInstance]);

  const graphKey = `${tickets.length}-${relEdges.length}`;

  return (
    <div className="workflow-graph-wrap" style={{ flex: 1, height: "100%", minHeight: 420 }}>
      <ReactFlow
        key={graphKey}
        nodes={nodes}
        edges={computed.edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        fitView
        minZoom={0.18}
        maxZoom={1.5}
        fitViewOptions={{ padding: 0.14 }}
        nodesDraggable
        nodesConnectable={false}
        onInit={(instance) => {
          setRfInstance(instance);
          void instance.fitView({ padding: 0.14, duration: 0 });
        }}
        onNodeClick={(_, node) => onSelect(node.id)}
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={20}
          size={1.2}
          color="var(--canvas-dot)"
        />
        <Controls showInteractive={false} />
        <MiniMap
          pannable
          zoomable
          style={{ width: 140, height: 82 }}
          nodeColor={(node) => {
            const t = (node as TicketFlowNode).data?.ticket;
            if (!t) return "var(--border-strong)";
            if (t.state !== "open") return "var(--state-done)";
            if (t.blocked_by.some((b) => b.state === "open")) return "var(--state-waiting)";
            return "var(--state-running)";
          }}
          maskColor="rgba(0, 0, 0, 0.25)"
        />
        <Panel position="top-right">
          <div className="rf-panel-chip">
            <span className="row" style={{ gap: 5 }}>
              <span
                style={{
                  width: 14,
                  height: 2,
                  background: "var(--border-strong)",
                  display: "inline-block",
                }}
              />
              Parent → Sub-issue
            </span>
            <span className="row" style={{ gap: 5 }}>
              <span
                style={{
                  width: 14,
                  height: 0,
                  borderTop: "2px dashed var(--state-waiting)",
                  display: "inline-block",
                }}
              />
              Blocks
            </span>
            <button
              type="button"
              className="btn ghost sm"
              style={{ padding: "2px 6px", fontSize: 11.5 }}
              onClick={handleReset}
            >
              <RotateCcw size={11} /> Fit
            </button>
          </div>
        </Panel>
      </ReactFlow>
    </div>
  );
}
