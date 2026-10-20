import { Handle, Position, type NodeProps } from "@xyflow/react";
import type { GraphNode } from "../types";
import { statusClass } from "../format";

export type RequestNodeData = GraphNode & { role?: string };

export default function RequestNode({ data }: NodeProps) {
  const node = data as unknown as RequestNodeData;
  const classes = ["node-card"];
  if (node.required) classes.push("required");
  if (node.onSpine) classes.push("spine");
  if (node.isTarget) classes.push("target");

  return (
    <div className={classes.join(" ")} title={node.url}>
      <Handle type="target" position={Position.Top} />
      <div className="head">
        {node.spineIndex !== null && <span className="pill">{node.spineIndex + 1}</span>}
        <span className={`method m-${node.method}`}>{node.method}</span>
        <span className={`mono ${statusClass(node.status)}`}>
          {node.aborted ? "—" : node.status}
        </span>
        {node.role && node.role !== "request" && <span className="pill role">{node.role}</span>}
        <span className="idx">#{node.id}</span>
      </div>
      <div className="path">{node.path}</div>
      <div className="host">{node.host}</div>
      <Handle type="source" position={Position.Bottom} />
    </div>
  );
}
