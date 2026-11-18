export type Direction = 1 | -1;

export interface HitPosition {
  index: number;
  total: number;
}

interface Props {
  onStep: (direction: Direction) => void;
  /** Where the open request's highlighted occurrences stand, when it is open. */
  occurrence: HitPosition | null;
  /** Where the open request stands among the matching ones. */
  request: HitPosition | null;
  matching: number;
}

/** ‹ and › through the search hits: every highlighted occurrence in the open
 *  request, then on to the next matching request. */
export default function HitNavigator({ onStep, occurrence, request, matching }: Props) {
  if (matching === 0) return null;
  const parts: string[] = [];
  if (occurrence)
    parts.push(occurrence.total ? `${occurrence.index + 1}/${occurrence.total}` : "no highlight");
  parts.push(request ? `req ${request.index + 1}/${request.total}` : `${matching} req`);
  return (
    <div className="hit-nav">
      <button
        onClick={() => onStep(-1)}
        title="Previous occurrence (Shift+Enter in the search box)"
        aria-label="Previous occurrence"
      >
        ‹
      </button>
      <button
        onClick={() => onStep(1)}
        title="Next occurrence (Enter in the search box)"
        aria-label="Next occurrence"
      >
        ›
      </button>
      <span
        className="hit-count"
        title="Occurrence in the open request · request among those matching"
      >
        {parts.join(" · ")}
      </span>
    </div>
  );
}
