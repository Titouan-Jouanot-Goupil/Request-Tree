import { BaseEdge, getBezierPath, type EdgeProps } from "@xyflow/react";

/** Just the line. Labels are positioned by the server alongside the nodes and
 *  drawn as a separate layer, because only the layout knows where there is room
 *  for them — an edge cannot see its neighbours or the node cards. */
export default function ProvenanceEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  style,
  markerEnd,
}: EdgeProps) {
  const [path] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });
  return <BaseEdge id={id} path={path} style={style} markerEnd={markerEnd} />;
}
