import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "./api";
import type { GraphView, SessionDetail, SessionMeta } from "./types";
import CriticalPath from "./components/CriticalPath";
import Inspector from "./components/Inspector";
import RequestTree from "./components/RequestTree";
import SessionBar from "./components/SessionBar";
import Timeline from "./components/Timeline";
import UploadDropzone from "./components/UploadDropzone";

type Tab = "tree" | "chain" | "inspector";

export default function App() {
  const [sessions, setSessions] = useState<SessionMeta[]>([]);
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const [view, setView] = useState<GraphView | null>(null);
  const [tab, setTab] = useState<Tab>("chain");
  const [mandatoryOnly, setMandatoryOnly] = useState(false);
  const [includeStatic, setIncludeStatic] = useState(true);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const loadSession = useCallback(async (id: string) => {
    setError(null);
    setTarget(null);
    setView(null);
    try {
      setSession(await api.session(id));
    } catch (cause) {
      setError(`Could not load that capture: ${(cause as Error).message}`);
    }
  }, []);

  // On first paint, offer whatever is already on the volume.
  useEffect(() => {
    api
      .listSessions()
      .then((list) => {
        setSessions(list);
        if (list.length > 0) void loadSession(list[0].id);
      })
      .catch(() => setError("Could not reach the API."));
  }, [loadSession]);

  // Selecting a request is the only thing that drives the graph.
  useEffect(() => {
    if (!session || target === null) return;
    let active = true;
    api
      .graph(session.meta.id, target, { mandatoryOnly, includeStatic })
      .then((value) => active && setView(value))
      .catch((cause) => active && setError((cause as Error).message));
    return () => {
      active = false;
    };
  }, [session, target, mandatoryOnly, includeStatic]);

  async function onFile(file: File) {
    setBusy(true);
    setProgress(0);
    setError(null);
    try {
      const meta = await api.upload(file, setProgress);
      setSessions(await api.listSessions());
      await loadSession(meta.id);
      setTab("chain");
    } catch (cause) {
      setError(`${file.name}: ${(cause as Error).message}`);
    } finally {
      setBusy(false);
      setProgress(0);
    }
  }

  async function onDelete(id: string) {
    await api.deleteSession(id);
    const list = await api.listSessions();
    setSessions(list);
    if (list.length > 0) await loadSession(list[0].id);
    else {
      setSession(null);
      setTarget(null);
      setView(null);
    }
  }

  const select = useCallback((id: number) => {
    setTarget(id);
    setTab((current) => (current === "tree" ? "tree" : current === "inspector" ? "inspector" : "chain"));
  }, []);

  const signalWarning = useMemo(() => {
    const signals = session?.meta.signals;
    if (!signals) return null;
    if (signals.bodiesMissing) {
      return (
        "This export contains almost no response bodies, so values cannot be traced to " +
        "the response that produced them. Redirects and cookies still work. Re-export " +
        "with response content included for the full picture."
      );
    }
    if (signals.withReferer === 0 && signals.entries > 5) {
      return (
        "No Referer headers in this export, so navigation links between pages are " +
        "missing. Cookie, token and redirect dependencies are unaffected."
      );
    }
    return null;
  }, [session]);

  if (!session) {
    return (
      <div className="app">
        <header className="topbar">
          <div className="brand">
            request<span>-tree</span>
          </div>
          <div className="spacer" />
          <SessionBar sessions={sessions} current={null} onPick={loadSession} onDelete={onDelete} />
        </header>
        {error && <div className="banner error">{error}</div>}
        <UploadDropzone onFile={onFile} busy={busy} progress={progress} />
      </div>
    );
  }

  const meta = session.meta;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          request<span>-tree</span>
        </div>
        <SessionBar sessions={sessions} current={meta} onPick={loadSession} onDelete={onDelete} />
        <UploadDropzone onFile={onFile} busy={busy} progress={progress} compact />
        <div className="spacer" />
        <div className="meta">
          {meta.entryCount} requests · {meta.hosts.length} hosts
          {meta.creator ? ` · ${meta.creator} ${meta.creatorVersion ?? ""}` : ""}
          {meta.seeds.length > 0 ? ` · ${meta.seeds.length} auth step(s) detected` : ""}
        </div>
      </header>

      {error && <div className="banner error">{error}</div>}
      {signalWarning && <div className="banner">{signalWarning}</div>}

      <div className="panes">
        <div className="pane-left">
          <Timeline
            entries={session.entries}
            view={view}
            selected={target}
            onSelect={select}
            durationMs={meta.durationMs}
          />
        </div>

        <div className="pane-right">
          <div className="tabs">
            <button
              className={`tab${tab === "chain" ? " active" : ""}`}
              onClick={() => setTab("chain")}
            >
              Chain
              {view && <span className="count">{view.spine.length}</span>}
            </button>
            <button
              className={`tab${tab === "tree" ? " active" : ""}`}
              onClick={() => setTab("tree")}
            >
              Tree
              {view && <span className="count">{view.stats.shown}</span>}
            </button>
            <button
              className={`tab${tab === "inspector" ? " active" : ""}`}
              onClick={() => setTab("inspector")}
              disabled={target === null}
            >
              Request
            </button>
            <div className="spacer" style={{ flex: 1 }} />
            {tab === "tree" && (
              <>
                <label className="toolbar" style={{ border: "none", padding: "0 6px" }}>
                  <input
                    type="checkbox"
                    checked={mandatoryOnly}
                    onChange={(event) => setMandatoryOnly(event.target.checked)}
                  />
                  mandatory only
                </label>
                <label className="toolbar" style={{ border: "none", padding: "0 6px" }}>
                  <input
                    type="checkbox"
                    checked={includeStatic}
                    onChange={(event) => setIncludeStatic(event.target.checked)}
                  />
                  include assets
                </label>
              </>
            )}
          </div>

          <div className={`tab-body${tab === "tree" ? " flow" : ""}`}>
            {target === null || !view ? (
              <div className="empty-note">
                {target === null
                  ? "Pick a request on the left. You will get the chain that had to happen for it to succeed."
                  : "Analysing…"}
              </div>
            ) : tab === "tree" ? (
              <RequestTree view={view} onSelect={select} />
            ) : tab === "chain" ? (
              <CriticalPath
                view={view}
                entries={session.entries}
                sessionId={meta.id}
                scriptUrl={api.scriptUrl(meta.id, view.target)}
                onSelect={select}
              />
            ) : (
              <Inspector sessionId={meta.id} entryId={target} onSelect={select} />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
