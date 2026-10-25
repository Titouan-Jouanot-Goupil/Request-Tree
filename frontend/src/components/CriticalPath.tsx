import { useEffect, useState } from "react";
import type { GraphView, SlimEntry } from "../types";
import { splitUrl, statusClass } from "../format";

interface Props {
  view: GraphView;
  entries: SlimEntry[];
  sessionId: string;
  scriptUrl: string;
  chainHarUrl: string;
  treeHarUrl: string;
  onSelect: (id: number) => void;
  onExplain: (section: string) => void;
}

/** Copying without the async Clipboard API.
 *
 * `navigator.clipboard` only exists in a secure context, so it is simply absent
 * once this is served over plain HTTP behind a proxy — which is the normal way
 * to run it. */
function copyFallback(text: string): boolean {
  const field = document.createElement("textarea");
  field.value = text;
  field.setAttribute("readonly", "");
  field.style.position = "fixed";
  field.style.top = "-1000px";
  field.style.opacity = "0";
  document.body.appendChild(field);
  field.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  }
  document.body.removeChild(field);
  return copied;
}

export default function CriticalPath({
  view,
  entries,
  scriptUrl,
  chainHarUrl,
  treeHarUrl,
  onSelect,
  onExplain,
}: Props) {
  const byId = new Map(entries.map((entry) => [entry.id, entry]));
  const offSpine = view.requiredSet.filter((id) => !view.spine.includes(id));
  const single = view.spine.length <= 1;

  // Fetched up front so the click handler can copy synchronously. Awaiting a
  // fetch inside the handler loses the user gesture, and browsers then refuse
  // the clipboard write.
  const [script, setScript] = useState<string | null>(null);
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    let active = true;
    setScript(null);
    setStatus("idle");
    fetch(scriptUrl)
      .then((response) => response.text())
      .then((text) => active && setScript(text))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [scriptUrl]);

  function copyScript() {
    if (!script) return;
    const settle = (ok: boolean) => {
      setStatus(ok ? "copied" : "failed");
      window.setTimeout(() => setStatus("idle"), 2500);
    };
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(script).then(
        () => settle(true),
        () => settle(copyFallback(script)),
      );
      return;
    }
    settle(copyFallback(script));
  }

  const dynamicValues = (script?.match(/^\w+="\$\(grab /gm) ?? []).length;
  // Read from the script's own declarations rather than guessed at here, so the
  // two can never disagree about what running it will ask for.
  const needed = [...(script?.matchAll(/^need (RT_[A-Z0-9_]+)/gm) ?? [])].map(
    (match) => match[1],
  );

  return (
    <div className="chain">
      <div className="chain-head">
        <h2>{single ? "No dependencies found" : `${view.spine.length} requests had to happen`}</h2>
        <span className="sub">
          starting from <strong>{view.rootLabel}</strong> · {view.stats.ancestors} reachable ·{" "}
          {view.stats.required} mandatory
        </span>
        <button className="link" onClick={() => onExplain("reading")}>
          How do I read this?
        </button>
      </div>

      {single && (
        <p className="muted">
          Nothing in this capture explains request #{view.target}. It may be the first request
          recorded, or the export may be missing the response bodies and Referer headers that
          link requests together —{" "}
          <button className="link" onClick={() => onExplain("capturing")}>
            how to capture a complete .har
          </button>
          .
        </p>
      )}

      {!single && !view.startsAtLogin && (
        <div className="banner compact chain-warning">
          <div>
            <strong>This chain does not include a login.</strong> It starts from a session
            that was already signed in when the capture was taken, so a replay of it has no
            way to authenticate itself — the server will redirect to its login page and the
            values below will not be re-extractable. To get a chain that replays, clear the
            site's cookies and capture the sign-in too.{" "}
            <button className="link" onClick={() => onExplain("capturing")}>
              How to capture a good .har
            </button>
          </div>
        </div>
      )}

      {!single && (
        <>
          <div className="chain-actions">
            <button onClick={copyScript} disabled={!script}>
              {status === "copied"
                ? "Copied"
                : status === "failed"
                  ? "Copy blocked — use Download"
                  : script
                    ? "Copy as curl script"
                    : "Preparing script…"}
            </button>
            <a href={scriptUrl} download={`request-tree-${view.target}.sh`}>
              <button>Download .sh</button>
            </a>
            <a href={chainHarUrl}>
              <button title="Only the numbered steps above, as a .har">
                Export chain .har <span className="count">{view.spine.length}</span>
              </button>
            </a>
            <a href={treeHarUrl}>
              <button title="The steps plus everything they mandatorily depend on, as a .har">
                Export tree .har <span className="count">{view.stats.required}</span>
              </button>
            </a>
            <button className="link" onClick={() => onExplain("exports")}>
              What's the difference?
            </button>
          </div>

          <p className="muted script-note">
            The script runs the chain together with the requests it depends on, so every
            value a step spends is produced by a step the script performs.{" "}
            {dynamicValues > 0 ? (
              <>
                The script re-extracts {dynamicValues} value
                {dynamicValues === 1 ? "" : "s"} from each live response and passes them on in
                shell variables, so tickets and tokens are the ones the server just issued
                rather than the stale ones from this capture.
              </>
            ) : (
              <>
                No value in this chain could be traced to an earlier step's response, so the
                script replays the captured values as-is.
              </>
            )}
          </p>

          {needed.length > 0 && (
            <p className="muted script-note">
              It carries no secrets: running it asks for{" "}
              {needed.map((name, index) => (
                <span key={name}>
                  {index > 0 && (index === needed.length - 1 ? " and " : ", ")}
                  <code>{name}</code>
                </span>
              ))}{" "}
              and sends nothing until it has {needed.length === 1 ? "it" : "them"}. Run it
              with none set and it explains each one.{" "}
              <button className="link" onClick={() => onExplain("inputs")}>
                What goes in each?
              </button>
            </p>
          )}
        </>
      )}

      {view.steps.map((step, index) => {
        const last = index === view.steps.length - 1;
        const { host, rest } = splitUrl(step.url);
        const classes = ["step"];
        if (index === 0 && !single) classes.push("is-seed");
        if (last) classes.push("is-target");
        return (
          <div className={classes.join(" ")} key={step.id}>
            <div className="rail">
              <div className="dot">{index + 1}</div>
              {!last && <div className="line" />}
            </div>
            <div className="body">
              <div className="title" onClick={() => onSelect(step.id)}>
                <span className={`method m-${step.method}`}>{step.method}</span>
                <span className={`mono ${statusClass(step.status)}`}>
                  {step.aborted ? "—" : step.status}
                </span>
                <span className="where">
                  <span className="host">{host}</span>
                  {rest}
                </span>
                <span className="role">{step.role}</span>
                {step.aborted && (
                  <span
                    className="role"
                    title="status 0: the browser recorded this request incompletely"
                  >
                    incomplete capture
                  </span>
                )}
              </div>
              {step.reasons.length > 0 && (
                <ul className="reasons">
                  {step.reasons.map((reason, position) => (
                    <li key={position}>
                      <span className={`kind-tag ${reason.kind}`}>{reason.kind}</span>
                      <span className="reason-why">{reason.why}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        );
      })}

      {offSpine.length > 0 && (
        <div className="offspine">
          <h3>Also mandatory, off the main chain</h3>
          <p>
            These are not steps in the sequence, but the chain depends on them — they set a
            cookie or minted a token that a step above reuses. They are included in{" "}
            <strong>Export tree .har</strong>.
          </p>
          <div className="chip-row">
            {offSpine.map((id) => {
              const entry = byId.get(id);
              return (
                <span className="chip" key={id} onClick={() => onSelect(id)} title={entry?.url}>
                  #{id} {entry?.method} {entry?.path.slice(0, 40)}
                </span>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
