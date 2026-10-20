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
import type { GraphView } from "../types";
import RequestNode from "./RequestNode";

const nodeTypes = { request: RequestNode };

const EDGE_COLOR: Record<string, string> = {
  redirect: "var(--kind-redirect)",
  token: "var(--kind-token)",
  cookie: "var(--kind-cookie)",
  "cookie-name": "var(--kind-cookie)",
  "form-post": "var(--kind-form)",
  initiator: "var(--kind-form)",
  referer: "var(--kind-weak)",
  "body-link": "var(--kind-weak)",
};

interface Props {
  view: GraphView;
  onSelect: (id: number) => void;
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

function Flow({ view, onSelect }: Props) {
  const nodes: Node[] = useMemo(() => {
    const roleByStep = new Map(view.steps.map((step) => [step.id, step.role]));
    return view.nodes.map((node) => ({
      id: String(node.id),
      type: "request",
      position: { x: node.x, y: node.y },
      data: { ...node, role: roleByStep.get(node.id) },
      draggable: false,
      connectable: false,
    }));
  }, [view]);

  const edges: Edge[] = useMemo(() => {
    // Several signals often justify the same pair (a redirect that also hands over
    // a ticket, say). Collapse them into one line labelled by the strongest, with
    // the rest in the tooltip, so the graph stays readable.
    const grouped = new Map<string, typeof view.edges>();
    for (const edge of view.edges) {
      const key = `${edge.from}->${edge.to}`;
      const bucket = grouped.get(key);
      if (bucket) bucket.push(edge);
      else grouped.set(key, [edge]);
    }

    return [...grouped.entries()].map(([key, group]) => {
      const sorted = [...group].sort((a, b) => a.weight - b.weight);
      const primary = sorted[0];
      const onSpine = group.some((edge) => edge.onSpine);
      const label =
        sorted.length > 1 ? `${primary.kind} +${sorted.length - 1}` : primary.kind;
      return {
        id: key,
        source: String(primary.from),
        target: String(primary.to),
        label,
        labelShowBg: false,
        labelStyle: { fill: "var(--text-dim)", fontSize: 10, fontFamily: "var(--mono)" },
        animated: onSpine,
        style: {
          stroke: EDGE_COLOR[primary.kind] ?? "var(--kind-weak)",
          strokeWidth: onSpine ? 2.4 : 1,
          // Off-spine edges are context, not the story. A session cookie set
          // once and sent by everything afterwards fans out across the whole
          // graph, so keep it faint enough to read through.
          opacity: onSpine ? 1 : primary.mandatory ? 0.38 : 0.16,
          strokeDasharray: primary.mandatory ? undefined : "4 3",
        },
        data: { why: sorted.map((edge) => `${edge.kind}: ${edge.why}`).join("\n") },
      } satisfies Edge;
    });
  }, [view]);

  return (
    <div className="tree-wrap">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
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
          style={{ background: "var(--bg-raised)" }}
          maskColor="rgba(10,13,17,0.75)"
          nodeColor={(node) => {
            const data = node.data as { isTarget?: boolean; onSpine?: boolean };
            if (data.isTarget) return "#4da3ff";
            if (data.onSpine) return "#ffb547";
            return "#3a4454";
          }}
        />
      </ReactFlow>
    </div>
  );
}

export default function RequestTree(props: Props) {
  return (
    <ReactFlowProvider>
      <Flow {...props} />
    </ReactFlowProvider>
  );
}
