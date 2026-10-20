import { useEffect, useState } from "react";
import { api } from "../api";
import type { EntryDetail } from "../types";
import { formatBytes, formatMs, statusClass } from "../format";

interface Props {
  sessionId: string;
  entryId: number;
  onSelect: (id: number) => void;
}

function Table({ rows }: { rows: { name: string; value: string }[] }) {
  if (rows.length === 0) return <p className="muted">none</p>;
  return (
    <table className="kv">
      <tbody>
        {rows.map((row, index) => (
          <tr key={`${row.name}-${index}`}>
            <td className="k">{row.name}</td>
            <td className="v">{row.value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function Inspector({ sessionId, entryId, onSelect }: Props) {
  const [detail, setDetail] = useState<EntryDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  if (error) return <div className="inspector muted">Could not load entry: {error}</div>;
  if (!detail) return <div className="inspector muted">Loading…</div>;

  const timings = Object.entries(detail.timings ?? {}).filter(([, value]) => value > 0);

  return (
    <div className="inspector">
      <div className="url-line">
        <span className={`method m-${detail.method}`}>{detail.method}</span>{" "}
        <span className={statusClass(detail.status)}>
          {detail.aborted ? "no response recorded" : `${detail.status} ${detail.statusText}`}
        </span>{" "}
        {detail.url}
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
          <Table rows={detail.query} />
        </>
      )}

      {detail.postParams.length > 0 && (
        <>
          <h3>Request body ({detail.postMime ?? "unknown type"})</h3>
          <Table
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
          <pre className="body">{detail.postTextPreview}</pre>
        </>
      )}

      <h3>Request headers</h3>
      <Table rows={detail.reqHeaders} />

      {detail.reqCookies.length > 0 && (
        <>
          <h3>Cookies sent</h3>
          <Table rows={detail.reqCookies} />
        </>
      )}

      <h3>Response headers</h3>
      <Table rows={detail.respHeaders} />

      {timings.length > 0 && (
        <>
          <h3>Timings</h3>
          <Table
            rows={timings.map(([name, value]) => ({ name, value: formatMs(value) }))}
          />
        </>
      )}

      <h3>Response body{detail.bodyTruncated ? " (truncated)" : ""}</h3>
      {detail.bodyPreview ? (
        <pre className="body">{detail.bodyPreview}</pre>
      ) : (
        <p className="muted">
          not captured — binary payload, or the export was made without response content
        </p>
      )}
    </div>
  );
}
