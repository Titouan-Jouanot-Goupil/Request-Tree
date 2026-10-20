import { useEffect, useMemo, useRef, useState } from "react";
import type { GraphView, SlimEntry } from "../types";
import { formatBytes, statusClass } from "../format";

const ROW_HEIGHT = 26;
const OVERSCAN = 12;

interface Props {
  entries: SlimEntry[];
  view: GraphView | null;
  selected: number | null;
  onSelect: (id: number) => void;
  durationMs: number;
}

const TYPE_GROUPS: Record<string, string[]> = {
  "All types": [],
  Documents: ["document", "frame"],
  XHR: ["xhr"],
  Scripts: ["script"],
  Styles: ["style"],
  Images: ["image", "font", "media"],
};

export default function Timeline({ entries, view, selected, onSelect, durationMs }: Props) {
  const [query, setQuery] = useState("");
  const [host, setHost] = useState("");
  const [typeGroup, setTypeGroup] = useState("All types");
  const [onlyRelevant, setOnlyRelevant] = useState(false);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(600);
  const scroller = useRef<HTMLDivElement>(null);

  const hosts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const entry of entries) counts.set(entry.host, (counts.get(entry.host) ?? 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [entries]);

  const required = useMemo(() => new Set(view?.requiredSet ?? []), [view]);
  const ancestors = useMemo(() => new Set(view?.ancestors ?? []), [view]);
  const spineIndex = useMemo(() => {
    const map = new Map<number, number>();
    view?.spine.forEach((id, index) => map.set(id, index));
    return map;
  }, [view]);

  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const types = TYPE_GROUPS[typeGroup] ?? [];
    return entries.filter((entry) => {
      if (needle && !entry.url.toLowerCase().includes(needle)) return false;
      if (host && entry.host !== host) return false;
      if (types.length && !types.includes(entry.resourceType)) return false;
      if (onlyRelevant && view && !ancestors.has(entry.id)) return false;
      return true;
    });
  }, [entries, query, host, typeGroup, onlyRelevant, view, ancestors]);

  // Keep the selected request visible when it is chosen from the tree or chain.
  useEffect(() => {
    if (selected === null || !scroller.current) return;
    const position = rows.findIndex((row) => row.id === selected);
    if (position < 0) return;
    const top = position * ROW_HEIGHT;
    const element = scroller.current;
    if (top < element.scrollTop || top + ROW_HEIGHT > element.scrollTop + element.clientHeight) {
      element.scrollTo({ top: top - element.clientHeight / 2, behavior: "smooth" });
    }
  }, [selected, rows]);

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setViewportHeight(element.clientHeight));
    observer.observe(element);
    setViewportHeight(element.clientHeight);
    return () => observer.disconnect();
  }, []);

  // Windowed rendering: a 10k-entry capture must stay as smooth as a 300-entry one.
  const first = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN);
  const last = Math.min(rows.length, Math.ceil((scrollTop + viewportHeight) / ROW_HEIGHT) + OVERSCAN);
  const span = Math.max(durationMs, 1);

  return (
    <>
      <div className="toolbar">
        <input
          type="search"
          placeholder={`Filter ${entries.length} requests…`}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <select value={host} onChange={(event) => setHost(event.target.value)}>
          <option value="">All hosts</option>
          {hosts.map(([name, count]) => (
            <option key={name} value={name}>
              {name} ({count})
            </option>
          ))}
        </select>
        <select value={typeGroup} onChange={(event) => setTypeGroup(event.target.value)}>
          {Object.keys(TYPE_GROUPS).map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
        <label title="Show only the requests the selected one depends on">
          <input
            type="checkbox"
            checked={onlyRelevant}
            disabled={!view}
            onChange={(event) => setOnlyRelevant(event.target.checked)}
          />
          only dependencies
        </label>
      </div>

      <div
        className="timeline-scroll"
        ref={scroller}
        onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}
      >
        {rows.length === 0 ? (
          <div className="empty-note">No request matches these filters.</div>
        ) : (
          <div className="timeline-rows" style={{ height: rows.length * ROW_HEIGHT }}>
            {rows.slice(first, last).map((entry, offset) => {
              const index = first + offset;
              const step = spineIndex.get(entry.id);
              const classes = ["row"];
              if (entry.id === view?.target) classes.push("target");
              else if (step !== undefined) classes.push("spine");
              else if (required.has(entry.id)) classes.push("required");
              else if (ancestors.has(entry.id)) classes.push("ancestor");
              else if (view) classes.push("dimmed");

              const left = (entry.offsetMs / span) * 100;
              const width = Math.max((entry.timeMs / span) * 100, 0.6);

              return (
                <div
                  key={entry.id}
                  className={classes.join(" ")}
                  style={{ top: index * ROW_HEIGHT }}
                  onClick={() => onSelect(entry.id)}
                  title={entry.url}
                >
                  {step !== undefined ? (
                    <span className="step-badge">{step + 1}</span>
                  ) : (
                    <span className="step-badge" style={{ visibility: "hidden" }} />
                  )}
                  <span className="idx">{entry.id}</span>
                  <span className={`method m-${entry.method}`}>{entry.method}</span>
                  <span className={`status ${statusClass(entry.status)}`}>
                    {entry.aborted ? "—" : entry.status}
                  </span>
                  <span className="url">
                    <span className="host">{entry.host}</span>
                    {entry.path}
                  </span>
                  <span className="bar-track">
                    <span
                      className={`bar t-${entry.resourceType}`}
                      style={{ left: `${Math.min(left, 99)}%`, width: `${width}%` }}
                    />
                  </span>
                  <span className="size">{formatBytes(entry.responseSize)}</span>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="legend">
        <span>
          <i style={{ background: "var(--accent)" }} />
          selected
        </span>
        <span>
          <i style={{ background: "var(--spine)" }} />
          mandatory chain
        </span>
        <span>
          <i style={{ background: "var(--required)" }} />
          also required
        </span>
        <span>
          <i style={{ background: "#2a3542" }} />
          reachable
        </span>
        <span style={{ marginLeft: "auto" }}>
          {rows.length === entries.length
            ? `${entries.length} requests`
            : `${rows.length} of ${entries.length}`}
        </span>
      </div>
    </>
  );
}
