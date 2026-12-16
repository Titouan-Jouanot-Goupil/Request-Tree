import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useIsPhone } from "./useMedia";
import { api } from "./api";
import type { GraphView, SearchField, SessionDetail, SessionMeta } from "./types";
import CriticalPath from "./components/CriticalPath";
import Guide, { type GuideSection } from "./components/Guide";
import Logo from "./components/Logo";
import HitNavigator, { type Direction, type HitPosition } from "./components/HitNavigator";
import Inspector, { type HitStep, type Landing } from "./components/Inspector";
import RequestTree from "./components/RequestTree";
import SessionBar from "./components/SessionBar";
import Timeline from "./components/Timeline";
import UploadDropzone from "./components/UploadDropzone";

type Tab = "tree" | "chain" | "inspector";

interface Props {
  /** The signed-in admin. */
  user: string;
  onSignOut: () => void;
}

export default function App({ user, onSignOut }: Props) {
  const [sessions, setSessions] = useState<SessionMeta[]>([]);
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const [view, setView] = useState<GraphView | null>(null);
  const [tab, setTab] = useState<Tab>("chain");
  // A phone cannot show both panes at once, so it shows one. Selecting a
  // request moves to the detail side, which is what you were about to do
  // anyway; the switcher brings the list back.
  const isPhone = useIsPhone();
  const [phonePane, setPhonePane] = useState<"list" | "detail">("list");
  // Selections you have visited, so exploring the tree is reversible.
  const [history, setHistory] = useState<number[]>([]);
  const [fields, setFields] = useState<SearchField[]>([]);
  const [guide, setGuide] = useState<GuideSection | null>(null);
  // What the active search is looking for, so every pane can highlight it.
  const [needles, setNeedles] = useState<string[]>([]);
  // The ‹ › arrows: the requests the search matched, where to land in the next
  // one, the last arrow press, and where the inspector says we are.
  const [matchIds, setMatchIds] = useState<number[]>([]);
  const [landing, setLanding] = useState<Landing>("auto");
  const [hitStep, setHitStep] = useState<HitStep | null>(null);
  const [hitPosition, setHitPosition] = useState<HitPosition | null>(null);
  const [build, setBuild] = useState<string | null>(null);
  const [stale, setStale] = useState<string[] | null>(null);
  const [mandatoryOnly, setMandatoryOnly] = useState(false);
  const [includeStatic, setIncludeStatic] = useState(true);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const loadSession = useCallback(async (id: string) => {
    setError(null);
    setTarget(null);
    setView(null);
    setHistory([]);
    try {
      setSession(await api.session(id));
    } catch (cause) {
      setError(`Could not load that capture: ${(cause as Error).message}`);
    }
  }, []);

  useEffect(() => {
    api
      .health()
      .then((h) => {
        setBuild(h.build);
        setStale(h.selfTestOk ? null : h.failedChecks);
      })
      .catch(() => setBuild(null));
  }, []);

  // The searchable fields are served by the API so the help stays truthful.
  useEffect(() => {
    api.searchFields().then(setFields).catch(() => setFields([]));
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

  // A ref rather than a dependency: select() is handed to the timeline, the tree
  // and the chain, and must not be rebuilt every time the selection changes.
  // Queueing one state update from inside another's updater is not safe.
  const targetRef = useRef<number | null>(null);
  useEffect(() => {
    targetRef.current = target;
  }, [target]);

  const select = useCallback((id: number) => {
    const previous = targetRef.current;
    if (previous !== null && previous !== id) setHistory((past) => [...past, previous]);
    setTarget(id);
    setLanding("auto");
    // On a phone, picking a request from the list means you want to look at it.
    setPhonePane("detail");
  }, []);

  // List order, so the arrows can find the next match after a request the
  // search does not list.
  const order = useMemo(() => {
    const map = new Map<number, number>();
    session?.entries.forEach((entry, index) => map.set(entry.id, index));
    return map;
  }, [session]);

  const press = useCallback((direction: Direction, to?: "first" | "last") => {
    setHitStep((last) => ({ nonce: (last?.nonce ?? 0) + 1, direction, to }));
  }, []);

  // Open the next (or previous) matching request, wrapping at the ends, and
  // land on its first (or last) highlight.
  const jumpRequest = useCallback(
    (direction: Direction) => {
      if (matchIds.length === 0) return;
      const current = targetRef.current;
      const at = current === null ? -1 : matchIds.indexOf(current);
      let next: number;
      if (at >= 0) {
        next = matchIds[(at + direction + matchIds.length) % matchIds.length];
      } else {
        const here = current === null ? -1 : order.get(current) ?? -1;
        const after = matchIds.filter((id) => (order.get(id) ?? 0) > here);
        const before = matchIds.filter((id) => (order.get(id) ?? 0) < here);
        next =
          direction > 0
            ? (after[0] ?? matchIds[0])
            : (before[before.length - 1] ?? matchIds[matchIds.length - 1]);
      }
      const edge = direction > 0 ? "first" : "last";
      setTab("inspector");
      setPhonePane("detail");
      if (next === current) {
        // The only match: wrap around inside it.
        press(direction, edge);
        return;
      }
      select(next);
      setLanding(edge);
    },
    [matchIds, order, select, press],
  );

  const step = useCallback(
    (direction: Direction) => {
      const current = targetRef.current;
      if (current === null || !matchIds.includes(current)) {
        jumpRequest(direction);
        return;
      }
      setPhonePane("detail");
      if (tab !== "inspector") {
        // Open the request you are on rather than skipping past it.
        setLanding(direction > 0 ? "first" : "last");
        setTab("inspector");
        return;
      }
      press(direction);
    },
    [matchIds, tab, jumpRequest, press],
  );

  const goBack = useCallback(() => {
    if (history.length === 0) return;
    setTarget(history[history.length - 1]);
    setHistory(history.slice(0, -1));
  }, [history]);

  // Alt+Left mirrors the browser's own back gesture without touching history.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const typing = (event.target as HTMLElement | null)?.closest("input, select, textarea");
      if (typing) return;
      if ((event.altKey && event.key === "ArrowLeft") || event.key === "Backspace") {
        event.preventDefault();
        goBack();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [goBack]);

  const matchAt = target === null ? -1 : matchIds.indexOf(target);
  const hitNav = (
    <HitNavigator
      onStep={step}
      matching={matchIds.length}
      occurrence={tab === "inspector" && matchAt >= 0 ? hitPosition : null}
      request={matchAt >= 0 ? { index: matchAt, total: matchIds.length } : null}
    />
  );

  const leaks = session?.meta.credentialLeaks ?? [];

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
            <Logo />
            request<span>-tree</span>
          </div>
          <div className="spacer" />
          <SessionBar sessions={sessions} current={null} onPick={loadSession} onDelete={onDelete} />
          <button onClick={() => setGuide("capturing")}>Guide</button>
          <div className="spacer" />
          {build && <div className="meta">build {build}</div>}
          <button onClick={onSignOut} title={`Signed in as ${user}`}>
            Sign out
          </button>
        </header>
        {error && <div className="banner error">{error}</div>}
        <UploadDropzone
          onFile={onFile}
          busy={busy}
          progress={progress}
          onExplain={() => setGuide("capturing")}
        />
        <Guide open={guide} onClose={() => setGuide(null)} />
      </div>
    );
  }

  const meta = session.meta;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <Logo />
          request<span>-tree</span>
        </div>
        <SessionBar sessions={sessions} current={meta} onPick={loadSession} onDelete={onDelete} />
        <UploadDropzone onFile={onFile} busy={busy} progress={progress} compact />
        <div className="spacer" />
        <button onClick={() => setGuide("capturing")} title="How to capture, read and export">
          Guide
        </button>
        <div className="meta">
          {meta.entryCount} requests · {meta.hosts.length} hosts
          {meta.creator ? ` · ${meta.creator} ${meta.creatorVersion ?? ""}` : ""}
          {meta.seeds.length > 0 ? ` · ${meta.seeds.length} auth step(s) detected` : ""}
          {meta.sourceSha && (
            <span
              className="build"
              title="Hash of the uploaded file. Compare it with another instance that disagrees about this capture."
            >
              {" "}
              · file {meta.sourceSha}
            </span>
          )}
          {build && (
            <span className="build" title="Fingerprint of the running server and bundle">
              {" "}
              · build {build}
            </span>
          )}
        </div>
        <button onClick={onSignOut} title={`Signed in as ${user}`}>
          Sign out
        </button>
      </header>

      {stale && (
        <div className="banner error">
          <strong>This server is running outdated code.</strong> It fails its own analysis
          check ({stale.join(", ")}), so the trees and chains it produces will be wrong.
          Rebuild it: <code>docker compose build --no-cache &amp;&amp; docker compose up</code>.
          Build {build}.
        </div>
      )}
      {error && <div className="banner error">{error}</div>}
      {signalWarning && <div className="banner">{signalWarning}</div>}
      {leaks.length > 0 && (
        <div className="banner error leak-warning">
          <div>
            <strong>
              This capture contains what looks like a real password, in {leaks.length}{" "}
              request{leaks.length === 1 ? "" : "s"}:
            </strong>
            <ul>
              {leaks.map((leak) => (
                <li key={`${leak.entry}:${leak.field}`}>
                  #{leak.entry} {leak.method} {leak.host}
                  {leak.path} — field <code>{leak.field}</code>
                </li>
              ))}
            </ul>
            Your browser did not scrub it when exporting, so anyone with this file can read
            it, and so can anyone with a <code>.har</code> exported from it — those copy
            requests as they are. Replay scripts never include it. If it is a password you
            still use, change it; the capture is harmless after that. The value is not shown
            here.
          </div>
        </div>
      )}

      <Guide open={guide} onClose={() => setGuide(null)} />

      {isPhone && (
        <nav className="pane-switch" aria-label="Which pane to show">
          <button
            className={phonePane === "list" ? "active" : ""}
            onClick={() => setPhonePane("list")}
          >
            Requests <span className="count">{session.entries.length}</span>
          </button>
          <button
            className={phonePane === "detail" ? "active" : ""}
            onClick={() => setPhonePane("detail")}
          >
            {target === null ? "Details" : `#${target}`}
          </button>
        </nav>
      )}

      <div className={`panes${isPhone ? ` phone-${phonePane}` : ""}`}>
        <div className="pane-left">
          <Timeline
            sessionId={meta.id}
            entries={session.entries}
            view={view}
            selected={target}
            onSelect={select}
            durationMs={meta.durationMs}
            fields={fields}
            onNeedles={setNeedles}
            onMatches={setMatchIds}
            onStep={step}
            hitNav={hitNav}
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
            <button
              className="tab-action"
              onClick={goBack}
              disabled={history.length === 0}
              title={
                history.length
                  ? `Back to #${history[history.length - 1]} (Alt+Left)`
                  : "No earlier selection"
              }
            >
              ← Back
              {history.length > 0 && <span className="count">{history.length}</span>}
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
                {view && (
                  <a
                    href={api.harUrl(meta.id, view.target, "tree", {
                      mandatoryOnly,
                      includeStatic,
                    })}
                  >
                    <button className="tab-action" title="Export this tree as a .har file">
                      Export .har
                    </button>
                  </a>
                )}
              </>
            )}
          </div>

          {/* On a phone the search box is on the other pane, so the arrows
              come along to this one. */}
          {isPhone && tab === "inspector" && matchIds.length > 0 && (
            <div className="hit-bar">{hitNav}</div>
          )}

          <div className={`tab-body${tab === "tree" ? " flow" : ""}`}>
            {target === null || !view ? (
              <div className="empty-note">
                {target === null
                  ? "Pick a request on the left. You will get the chain that had to happen for it to succeed."
                  : "Analysing…"}
              </div>
            ) : tab === "tree" ? (
              <RequestTree
                view={view}
                onSelect={select}
                onExplain={() => setGuide("reading")}
              />
            ) : tab === "chain" ? (
              <CriticalPath
                view={view}
                entries={session.entries}
                sessionId={meta.id}
                scriptUrl={api.scriptUrl(meta.id, view.target)}
                chainHarUrl={api.harUrl(meta.id, view.target, "chain")}
                treeHarUrl={api.harUrl(meta.id, view.target, "required")}
                onSelect={select}
                onExplain={(section) => setGuide(section as GuideSection)}
              />
            ) : (
              <Inspector
                sessionId={meta.id}
                entryId={target}
                onSelect={select}
                needles={needles}
                landing={landing}
                hitStep={hitStep}
                onHitPosition={setHitPosition}
                onHitEdge={(direction) => jumpRequest(direction)}
              />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
