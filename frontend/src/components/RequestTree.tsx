import { useEffect, useMemo } from "react";
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import type { GraphEdge, GraphView } from "../types";
import ProvenanceEdge from "./ProvenanceEdge";
import RequestNode from "./RequestNode";

const nodeTypes = { request: RequestNode };
const edgeTypes = { provenance: ProvenanceEdge };

/** Must match .node-card in styles.css. Used to place edge labels, and given to
 *  React Flow as each node's dimensions -- the minimap draws nothing without
 *  them, since it has no measurements of its own to fall back on. */
const NODE_WIDTH = 268;
const NODE_HEIGHT = 66;

const EDGE_COLOR: Record<string, string> = {
  redirect: "#39c5cf",
  token: "#ffb547",
  cookie: "#3fb950",
  "cookie-name": "#3fb950",
  "form-post": "#a371f7",
  initiator: "#a371f7",
  referer: "#6b7686",
  "body-link": "#6b7686",
};

interface Props {
  view: GraphView;
  onSelect: (id: number) => void;
  onExplain: () => void;
}

/** Frame the chain, not the whole graph.
 *
 * A long auth flow is tall and thin, so fitting every node zooms out until the
 * cards are unreadable. Landing on the spine keeps it legible; the rest is a
 * pan or a zoom-out away. */
function FrameSpine({ spine, target }: { spine: number[]; target: number }) {
  const flow = useReactFlow();
  useEffect(() => {
    const nodes = spine.map((id) => ({ id: String(id) }));
    const timer = window.setTimeout(() => {
      void flow.fitView({ nodes, padding: 0.22, maxZoom: 1, minZoom: 0.25, duration: 220 });
    }, 40);
    return () => window.clearTimeout(timer);
  }, [flow, spine, target]);
  return null;
}

function Flow({ view, onSelect, onExplain }: Props) {
  const nodes: Node[] = useMemo(() => {
    const roleByStep = new Map(view.steps.map((step) => [step.id, step.role]));
    return view.nodes.map((node) => ({
      id: String(node.id),
      type: "request",
      position: { x: node.x, y: node.y },
      data: { ...node, role: roleByStep.get(node.id) },
      width: NODE_WIDTH,
      height: NODE_HEIGHT,
      draggable: false,
      connectable: false,
    }));
  }, [view]);

  const edges: Edge[] = useMemo(() => {
    const nodeById = new Map(view.nodes.map((node) => [node.id, node]));

    // Several signals often justify the same pair -- a redirect that also hands
    // over a ticket, say. Collapse them into one line labelled by the strongest,
    // with the rest in the tooltip, so the graph stays readable.
    const grouped = new Map<string, GraphEdge[]>();
    for (const edge of view.edges) {
      const key = `${edge.from}->${edge.to}`;
      const bucket = grouped.get(key);
      if (bucket) bucket.push(edge);
      else grouped.set(key, [edge]);
    }

    interface Placed {
      key: string;
      label: string;
      x: number;
      y: number;
      halfWidth: number;
    }

    // Labels are laid out in flow coordinates, where the geometry is fixed: the
    // viewport only scales it, so anything separated here stays separated at
    // every zoom level.
    const anchors: (Placed & { span: number })[] = [];
    for (const [key, group] of grouped) {
      const source = nodeById.get(group[0].from);
      const target = nodeById.get(group[0].to);
      if (!source || !target) continue;
      const sorted = [...group].sort((a, b) => a.weight - b.weight);
      const label =
        sorted.length > 1 ? `${sorted[0].kind} +${sorted.length - 1}` : sorted[0].kind;

      const sx = source.x + NODE_WIDTH / 2;
      const sy = source.y + NODE_HEIGHT;
      const tx = target.x + NODE_WIDTH / 2;
      const ty = target.y;
      const span = target.layer - source.layer;
      // Short hops read best labelled at the midpoint. Long ones get their label
      // near the source, which is the node the reader is trying to identify.
      const t = span > 1 ? 0.14 : 0.5;

      anchors.push({
        key,
        label,
        x: sx + (tx - sx) * t,
        y: sy + (ty - sy) * t,
        halfWidth: (label.length * 5.6 + 12) / 2,
        span,
      });
    }

    // Greedy de-overlap. One node that sets a cookie early fans out to everything
    // afterwards, so its labels all start life stacked on top of each other near
    // that shared source; nudging each one clear is simpler and more reliable
    // than trying to pick non-colliding positions analytically.
    const LABEL_HEIGHT = 17;
    const placed: Placed[] = [];
    anchors.sort((a, b) => a.span - b.span || a.y - b.y);
    for (const anchor of anchors) {
      let { y } = anchor;
      for (let attempt = 0; attempt < 40; attempt++) {
        const clash = placed.find(
          (other) =>
            Math.abs(other.y - y) < LABEL_HEIGHT &&
            Math.abs(other.x - anchor.x) < other.halfWidth + anchor.halfWidth + 4,
        );
        if (!clash) break;
        y = clash.y + LABEL_HEIGHT;
      }
      placed.push({ ...anchor, y });
    }
    const labelAt = new Map(placed.map((item) => [item.key, item]));

    return [...grouped.entries()].map(([key, group]) => {
      const sorted = [...group].sort((a, b) => a.weight - b.weight);
      const primary = sorted[0];
      const onSpine = group.some((edge) => edge.onSpine);
      const spot = labelAt.get(key);
      return {
        id: key,
        type: "provenance",
        source: String(primary.from),
        target: String(primary.to),
        animated: onSpine,
        style: {
          stroke: EDGE_COLOR[primary.kind] ?? "#6b7686",
          strokeWidth: onSpine ? 2.4 : 1,
          // Off-spine edges are context, not the story. A session cookie set once
          // and sent by everything afterwards fans out across the whole graph, so
          // keep it faint enough to read through.
          opacity: onSpine ? 1 : primary.mandatory ? 0.38 : 0.16,
          strokeDasharray: primary.mandatory ? undefined : "4 3",
        },
        data: {
          kind: primary.kind,
          label: spot?.label ?? primary.kind,
          why: sorted.map((edge) => `${edge.kind}: ${edge.why}`).join("\n"),
          mandatory: primary.mandatory,
          onSpine,
          labelX: spot?.x ?? 0,
          labelY: spot?.y ?? 0,
        },
      } satisfies Edge;
    });
  }, [view]);

  return (
    <div className="tree-wrap">
      <div className="tree-legend">
        {[
          ["redirect", "3xx Location"],
          ["token", "value from a response"],
          ["cookie", "Set-Cookie"],
          ["form-post", "form action"],
          ["referer", "navigation only"],
        ].map(([kind, meaning]) => (
          <span key={kind} title={meaning}>
            <i style={{ background: EDGE_COLOR[kind] }} />
            {kind}
          </span>
        ))}
        <span className="muted">“+2” = two more reasons, hover to read them</span>
        <button className="link" onClick={onExplain}>
          explain
        </button>
      </div>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodeClick={(_, node) => onSelect(Number(node.id))}
        fitView
        fitViewOptions={{ padding: 0.18, maxZoom: 1 }}
        minZoom={0.05}
        maxZoom={1.6}
        proOptions={{ hideAttribution: true }}
        nodesDraggable={false}
        nodesConnectable={false}
      >
        <FrameSpine spine={view.spine} target={view.target} />
        <Background color="#20262f" gap={18} />
        <Controls showInteractive={false} />
        <MiniMap
          pannable
          zoomable
          className="tree-minimap"
          nodeStrokeWidth={6}
          nodeBorderRadius={3}
          maskColor="rgba(8,10,14,0.72)"
          nodeColor={(node) => {
            const data = node.data as { isTarget?: boolean; onSpine?: boolean; required?: boolean };
            if (data.isTarget) return "#4da3ff";
            if (data.onSpine) return "#ffb547";
            if (data.required) return "#3fb950";
            return "#7c8799";
          }}
          nodeStrokeColor={(node) => {
            const data = node.data as { isTarget?: boolean; onSpine?: boolean };
            if (data.isTarget) return "#4da3ff";
            if (data.onSpine) return "#ffb547";
            return "#7c8799";
          }}
        />
      </ReactFlow>
    </div>
  );
}

export default function RequestTree(props: Props) {
  // React Flow measures each node once and keeps the result in an internal
  // store. Swapping the node and edge arrays underneath it -- which is what
  // changing the target or a filter does -- leaves that store stale, and it then
  // stops drawing edges and minimap blocks entirely. The graph is small and
  // static, so remounting on a new view is both the simplest and the most
  // reliable fix: every view starts from a clean measurement pass.
  const { view } = props;
  const key = `${view.target}:${view.nodes.length}:${view.edges.length}`;
  return (
    <ReactFlowProvider key={key}>
      <Flow {...props} />
    </ReactFlowProvider>
  );
}
