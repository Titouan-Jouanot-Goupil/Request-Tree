import { BaseEdge, EdgeLabelRenderer, getBezierPath, useStore, type EdgeProps } from "@xyflow/react";

export interface ProvenanceEdgeData {
  kind: string;
  label: string;
  why: string;
  mandatory: boolean;
  onSpine: boolean;
  /** Final label position in flow coordinates, chosen by the layout so that
   *  converging and fanning-out edges never stack their labels. */
  labelX: number;
  labelY: number;
}

/** Labels are placed per-edge rather than all at the midpoint.
 *
 * Several long edges can converge on one node — a session cookie set early is
 * carried by everything afterwards — and their midpoints then land in the same
 * spot, stacking "cookie" on "cookie" on "referer". Each edge is given its own
 * position along the path by the layout, and the chips are opaque so any
 * remaining near-misses stay readable. */
export default function ProvenanceEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  style,
  data,
  markerEnd,
}: EdgeProps) {
  const zoom = useStore((state) => state.transform[2]);
  const edge = data as unknown as ProvenanceEdgeData;

  const [path] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  // Position comes from the layout, which de-overlaps every label together;
  // an edge cannot see its neighbours, so it cannot make that call alone.
  const labelX = edge?.labelX ?? (sourceX + targetX) / 2;
  const labelY = edge?.labelY ?? (sourceY + targetY) / 2;

  // Below these zooms the text is unreadable anyway and only adds visual mud.
  const threshold = edge?.onSpine ? 0.3 : edge?.mandatory ? 0.45 : 0.75;
  const showLabel = Boolean(edge?.label) && zoom >= threshold;

  return (
    <>
      <BaseEdge id={id} path={path} style={style} markerEnd={markerEnd} />
      {showLabel && (
        <EdgeLabelRenderer>
          <div
            className={`edge-chip ${edge.kind}${edge.onSpine ? " on-spine" : ""}`}
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
            title={edge.why}
          >
            {edge.label}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}
