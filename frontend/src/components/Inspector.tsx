import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { EntryDetail } from "../types";
import { formatBytes, formatMs, statusClass } from "../format";
import Highlight from "./Highlight";
import type { Direction, HitPosition } from "./HitNavigator";

/** Where to land among the highlights when a request opens: the first one in
 *  the body when you picked it yourself, the first or last one when the
 *  arrows walked into it. */
export type Landing = "auto" | "first" | "last";

/** One press of an arrow. `to` jumps to an end instead of moving by one. */
export interface HitStep {
  nonce: number;
  direction: Direction;
  to?: "first" | "last";
}

interface Props {
  sessionId: string;
  entryId: number;
  onSelect: (id: number) => void;
  needles: string[];
  landing: Landing;
  hitStep: HitStep | null;
  onHitPosition: (position: HitPosition | null) => void;
  /** An arrow went past the first or last highlight here. */
  onHitEdge: (direction: Direction) => void;
}

function Table({
  rows,
  needles,
}: {
  rows: { name: string; value: string }[];
  needles: string[];
}) {
  if (rows.length === 0) return <p className="muted">none</p>;
  return (
    <table className="kv">
      <tbody>
        {rows.map((row, index) => (
          <tr key={`${row.name}-${index}`}>
            <td className="k">
              <Highlight text={row.name} needles={needles} />
            </td>
            <td className="v">
              <Highlight text={row.value} needles={needles} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function Inspector({
  sessionId,
  entryId,
  onSelect,
  needles,
  landing,
  hitStep,
  onHitPosition,
  onHitEdge,
}: Props) {
  const [detail, setDetail] = useState<EntryDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const body = useRef<HTMLPreElement>(null);
  const current = useRef(-1);
  // A step pressed before this inspector existed is not for it.
  const seenStep = useRef(hitStep?.nonce);

  useEffect(() => {
    let active = true;
    setDetail(null);
    setError(null);
    api
      .entry(sessionId, entryId)
      .then((value) => active && setDetail(value))
      .catch((cause) => active && setError(String(cause.message ?? cause)));
    return () => {
      active = false;
    };
  }, [sessionId, entryId]);

  // The highlights are read back from the page rather than counted again, so
  // the arrows visit exactly what is marked, in reading order.
  function marks(): HTMLElement[] {
    return Array.from(root.current?.querySelectorAll<HTMLElement>("mark.hit") ?? []);
  }

  function focus(list: HTMLElement[], index: number) {
    list.forEach((mark, at) => mark.classList.toggle("current", at === index));
    current.current = index;
    list[index]?.scrollIntoView({ block: "center", behavior: "smooth" });
    onHitPosition({ index, total: list.length });
  }

  useEffect(() => {
    current.current = -1;
    if (!detail) return;
    if (needles.length === 0) {
      onHitPosition(null);
      return;
    }
    const list = marks();
    if (list.length === 0) {
      onHitPosition({ index: -1, total: 0 });
      return;
    }
    let index = landing === "last" ? list.length - 1 : 0;
    // Picked by hand: start at the body's first hit rather than making the
    // reader hunt for it.
    if (landing === "auto") {
      const inBody = body.current?.querySelector<HTMLElement>("mark.hit");
      if (inBody) index = list.indexOf(inBody);
    }
    focus(list, index);
    // `landing` is read once, when the request opens; it changes with it.
  }, [detail, needles]);

  useEffect(() => {
    if (!hitStep || hitStep.nonce === seenStep.current) return;
    seenStep.current = hitStep.nonce;
    if (!detail) return;
    const list = marks();
    if (hitStep.to) {
      if (list.length) focus(list, hitStep.to === "first" ? 0 : list.length - 1);
      return;
    }
    const next = current.current + hitStep.direction;
    if (next < 0 || next >= list.length) onHitEdge(hitStep.direction);
    else focus(list, next);
  }, [hitStep]);

  const bodyHasHit = useMemo(() => {
    if (!detail?.bodyPreview || needles.length === 0) return false;
    const haystack = detail.bodyPreview.toLowerCase();
    return needles.some((needle) => haystack.includes(needle.toLowerCase()));
  }, [detail, needles]);

  if (error) return <div className="inspector muted">Could not load entry: {error}</div>;
  if (!detail) return <div className="inspector muted">Loading…</div>;

  const timings = Object.entries(detail.timings ?? {}).filter(([, value]) => value > 0);

  return (
    <div className="inspector" ref={root}>
      <div className="url-line">
        <span className={`method m-${detail.method}`}>{detail.method}</span>{" "}
        <span className={statusClass(detail.status)}>
          {detail.aborted ? "no response recorded" : `${detail.status} ${detail.statusText}`}
        </span>{" "}
        <Highlight text={detail.url} needles={needles} />
      </div>
      <p className="muted">
        #{detail.id} · {detail.resourceType} · {detail.mimeType || "no mime type"} ·{" "}
        {formatBytes(detail.responseSize)} · {formatMs(detail.timeMs)} · at{" "}
        {formatMs(detail.offsetMs)}
        {detail.redirectURL ? ` · redirects to ${detail.redirectURL}` : ""}
      </p>

      {(detail.dependsOn.length > 0 || detail.dependents.length > 0) && (
        <>
          <h3>Depends on</h3>
          {detail.dependsOn.length === 0 ? (
            <p className="muted">nothing in this capture</p>
          ) : (
            <ul className="reasons">
              {detail.dependsOn.map((edge, index) => (
                <li key={index}>
                  <span className={`kind-tag ${edge.kind}`}>{edge.kind}</span>
                  <span className="reason-why">
                    <span className="chip" onClick={() => onSelect(edge.from)}>
                      #{edge.from}
                    </span>{" "}
                    {edge.why}
                  </span>
                </li>
              ))}
            </ul>
          )}

          <h3>Used by ({detail.dependents.length})</h3>
          {detail.dependents.length === 0 ? (
            <p className="muted">no later request depends on this one</p>
          ) : (
            <div className="chip-row">
              {[...new Set(detail.dependents.map((edge) => edge.to))].map((id) => (
                <span className="chip" key={id} onClick={() => onSelect(id)}>
                  #{id}
                </span>
              ))}
            </div>
          )}
        </>
      )}

      {detail.query.length > 0 && (
        <>
          <h3>Query string</h3>
          <Table rows={detail.query} needles={needles} />
        </>
      )}

      {detail.postParams.length > 0 && (
        <>
          <h3>Request body ({detail.postMime ?? "unknown type"})</h3>
          <Table
            needles={needles}
            rows={detail.postParams.map((param) => ({
              name: param.name,
              value: param.fileName ? `<file ${param.fileName}>` : param.value,
            }))}
          />
        </>
      )}

      {detail.postParams.length === 0 && detail.postTextPreview && (
        <>
          <h3>Request body ({detail.postMime ?? "unknown type"})</h3>
          <pre className="body">
            <Highlight text={detail.postTextPreview} needles={needles} />
          </pre>
        </>
      )}

      <h3>Request headers</h3>
      <Table rows={detail.reqHeaders} needles={needles} />

      {detail.reqCookies.length > 0 && (
        <>
          <h3>Cookies sent</h3>
          <Table rows={detail.reqCookies} needles={needles} />
        </>
      )}

      <h3>Response headers</h3>
      <Table rows={detail.respHeaders} needles={needles} />

      {timings.length > 0 && (
        <>
          <h3>Timings</h3>
          <Table
            needles={needles}
            rows={timings.map(([name, value]) => ({ name, value: formatMs(value) }))}
          />
        </>
      )}

      <h3>
        Response body{detail.bodyTruncated ? " (truncated)" : ""}
        {needles.length > 0 && (
          <span className={`body-hit${bodyHasHit ? "" : " none"}`}>
            {bodyHasHit
              ? "match highlighted below"
              : detail.bodyTruncated
                ? "no match in the part kept — the full body may still contain it"
                : "no match here"}
          </span>
        )}
      </h3>
      {detail.bodyPreview ? (
        <pre className="body" ref={body}>
          <Highlight text={detail.bodyPreview} needles={needles} />
        </pre>
      ) : (
        <p className="muted">
          not captured — binary payload, or the export was made without response content
        </p>
      )}
    </div>
  );
}
