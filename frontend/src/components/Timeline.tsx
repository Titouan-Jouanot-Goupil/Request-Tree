import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useIsPhone } from "../useMedia";
import { api } from "../api";
import type { GraphView, SearchField, SearchMatch, SlimEntry } from "../types";
import { formatBytes, statusClass } from "../format";
import Highlight from "./Highlight";
import type { Direction } from "./HitNavigator";

//: Rows are positioned by hand for windowing, so the height lives here rather
//: than in CSS -- and a phone gets taller ones, because a 26px target is a
//: miss waiting to happen on a touch screen.
const ROW_HEIGHT = 26;
const ROW_HEIGHT_PHONE = 34;
const OVERSCAN = 12;
const SEARCH_DEBOUNCE_MS = 220;

interface Props {
  sessionId: string;
  entries: SlimEntry[];
  view: GraphView | null;
  selected: number | null;
  onSelect: (id: number) => void;
  durationMs: number;
  fields: SearchField[];
  onNeedles: (needles: string[]) => void;
  /** The requests the search matched, in list order; empty when not searching. */
  onMatches: (ids: number[]) => void;
  onStep: (direction: Direction) => void;
  /** The ‹ › arrows, shown beside the search box. */
  hitNav: ReactNode;
}

const TYPE_GROUPS: Record<string, string[]> = {
  "All types": [],
  Documents: ["document", "frame"],
  XHR: ["xhr"],
  Scripts: ["script"],
  Styles: ["style"],
  Images: ["image", "font", "media"],
};

const FIELD_SHAPED = /^-?[A-Za-z][\w-]*:/;

/** True once any term looks like `field:value`, whether or not the field is one
 *  we know. An unknown field is routed to the API too, so a typo comes back as
 *  "unknown field 'cookie-valu'" instead of silently matching nothing. Plain
 *  text keeps filtering on the URL locally, which stays instant as you type. */
function usesFields(query: string): boolean {
  return query
    .split(/\s+/)
    .filter(Boolean)
    .some((token) => FIELD_SHAPED.test(token) && !token.includes("//"));
}

export default function Timeline({
  sessionId,
  entries,
  view,
  selected,
  onSelect,
  durationMs,
  fields,
  onNeedles,
  onMatches,
  onStep,
  hitNav,
}: Props) {
  const rowHeight = useIsPhone() ? ROW_HEIGHT_PHONE : ROW_HEIGHT;
  const [query, setQuery] = useState("");
  const [host, setHost] = useState("");
  const [typeGroup, setTypeGroup] = useState("All types");
  const [onlyRelevant, setOnlyRelevant] = useState(false);
  const [showHelp, setShowHelp] = useState(false);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(600);

  const [matchedIds, setMatchedIds] = useState<Set<number> | null>(null);
  const [matchInfo, setMatchInfo] = useState<Record<string, SearchMatch[]>>({});
  const [needles, setNeedles] = useState<string[]>([]);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);

  const serverSide = useMemo(() => usesFields(query), [query]);

  // Field queries reach into headers, cookies and bodies, so they are resolved
  // by the API; debounced so typing does not fire a request per keystroke.
  useEffect(() => {
    if (!serverSide) {
      setMatchedIds(null);
      setMatchInfo({});
      setSearchError(null);
      setSearching(false);
      // A plain query is a URL substring, and that is what gets highlighted.
      setNeedles(query.trim() ? [query.trim()] : []);
      return;
    }
    let active = true;
    setSearching(true);
    const timer = window.setTimeout(() => {
      api
        .search(sessionId, query)
        .then((result) => {
          if (!active) return;
          setMatchedIds(new Set(result.ids));
          setMatchInfo(result.matches ?? {});
          // Highlight what was actually searched for, wherever it turns up.
          setNeedles(
            result.terms.filter((term) => !term.negated).map((term) => term.value),
          );
          setSearchError(null);
        })
        .catch((cause: Error) => {
          if (!active) return;
          setMatchedIds(new Set());
          setMatchInfo({});
          setNeedles([]);
          setSearchError(cause.message);
        })
        .finally(() => active && setSearching(false));
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [sessionId, query, serverSide]);

  // A new capture must not inherit the previous one's matches.
  useEffect(() => {
    setMatchedIds(null);
    setMatchInfo({});
    setNeedles([]);
    setSearchError(null);
  }, [sessionId]);

  // The inspector highlights the same text, so it needs the same needles.
  useEffect(() => {
    onNeedles(needles);
  }, [needles, onNeedles]);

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
      if (matchedIds) {
        if (!matchedIds.has(entry.id)) return false;
      } else if (needle && !entry.url.toLowerCase().includes(needle)) {
        return false;
      }
      if (host && entry.host !== host) return false;
      if (types.length && !types.includes(entry.resourceType)) return false;
      if (onlyRelevant && view && !ancestors.has(entry.id)) return false;
      return true;
    });
  }, [entries, query, matchedIds, host, typeGroup, onlyRelevant, view, ancestors]);

  // The arrows walk the requests that are listed, filters included.
  const hasQuery = query.trim() !== "";
  useEffect(() => {
    onMatches(hasQuery ? rows.map((row) => row.id) : []);
  }, [rows, hasQuery, onMatches]);

  // Keep the selected request visible when it is chosen from the tree or chain.
  useEffect(() => {
    if (selected === null || !scroller.current) return;
    const position = rows.findIndex((row) => row.id === selected);
    if (position < 0) return;
    const top = position * rowHeight;
    const element = scroller.current;
    if (top < element.scrollTop || top + rowHeight > element.scrollTop + element.clientHeight) {
      element.scrollTo({ top: top - element.clientHeight / 2, behavior: "smooth" });
    }
  }, [selected, rows, rowHeight]);

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setViewportHeight(element.clientHeight));
    observer.observe(element);
    setViewportHeight(element.clientHeight);
    return () => observer.disconnect();
  }, []);

  // Windowed rendering: a 10k-entry capture must stay as smooth as a 300-entry one.
  const first = Math.max(0, Math.floor(scrollTop / rowHeight) - OVERSCAN);
  const last = Math.min(rows.length, Math.ceil((scrollTop + viewportHeight) / rowHeight) + OVERSCAN);
  const span = Math.max(durationMs, 1);

  return (
    <>
      <div className="toolbar">
        <input
          type="search"
          className={searchError ? "invalid" : ""}
          placeholder={`Filter ${entries.length} requests — url, or cookie-value:…`}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || !hasQuery) return;
            event.preventDefault();
            onStep(event.shiftKey ? -1 : 1);
          }}
          spellCheck={false}
        />
        {hitNav}
        <button
          className={showHelp ? "active" : ""}
          onClick={() => setShowHelp((open) => !open)}
          title="Which fields can be searched"
        >
          ?
        </button>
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

      {searchError && <div className="banner error compact">{searchError}</div>}

      {showHelp && (
        <div className="search-help">
          <p>
            Plain text matches the URL. Prefix a term with a field to look elsewhere,
            combine terms to narrow (they are ANDed), and prefix <code>-</code> to
            exclude. Quote values containing spaces.
          </p>
          <div className="examples">
            {[
              "cookie-value:1mr0vx2gld",
              "body-field:SAMLResponse",
              "set-cookie:session",
              "status:3xx method:POST",
              "-host:cdn.example.com",
            ].map((example) => (
              <button key={example} className="chip" onClick={() => setQuery(example)}>
                {example}
              </button>
            ))}
          </div>
          <table className="kv">
            <tbody>
              {fields.map((field) => (
                <tr key={field.name}>
                  <td className="k">{field.name}:</td>
                  <td className="v">{field.help}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div
        className="timeline-scroll"
        ref={scroller}
        onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}
      >
        {rows.length === 0 ? (
          <div className="empty-note">
            {searching ? "Searching…" : "No request matches these filters."}
          </div>
        ) : (
          <div className="timeline-rows" style={{ height: rows.length * rowHeight }}>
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
                  style={{ top: index * rowHeight, height: rowHeight }}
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
                    <span className="host">
                      <Highlight text={entry.host} needles={needles} />
                    </span>
                    <Highlight text={entry.path} needles={needles} />
                  </span>
                  <span className="bar-track">
                    <span
                      className={`bar t-${entry.resourceType}`}
                      style={{ left: `${Math.min(left, 99)}%`, width: `${width}%` }}
                    />
                  </span>
                  {(() => {
                    const hits = matchInfo[String(entry.id)];
                    const elsewhere = hits?.filter(
                      (hit) => !["url", "host", "path"].includes(hit.field),
                    );
                    if (!elsewhere?.length) return null;
                    const unique = [...new Set(elsewhere.map((hit) => hit.field))];
                    return (
                      <span
                        className="match-badge"
                        title={elsewhere.map((hit) => `${hit.field}: ${hit.snippet}`).join("\n\n")}
                      >
                        {unique.join(" ")}
                      </span>
                    );
                  })()}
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
          {searching
            ? "searching…"
            : rows.length === entries.length
              ? `${entries.length} requests`
              : `${rows.length} of ${entries.length}`}
        </span>
      </div>
    </>
  );
}
