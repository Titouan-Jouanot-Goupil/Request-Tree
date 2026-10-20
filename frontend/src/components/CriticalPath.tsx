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
}

export default function CriticalPath({
  view,
  entries,
  scriptUrl,
  chainHarUrl,
  treeHarUrl,
  onSelect,
}: Props) {
  const byId = new Map(entries.map((entry) => [entry.id, entry]));
  const offSpine = view.requiredSet.filter((id) => !view.spine.includes(id));
  const single = view.spine.length <= 1;

  async function copyScript() {
    try {
      const response = await fetch(scriptUrl);
      await navigator.clipboard.writeText(await response.text());
    } catch {
      window.open(scriptUrl, "_blank");
    }
  }

  return (
    <div className="chain">
      <div className="chain-head">
        <h2>
          {single ? "No dependencies found" : `${view.spine.length} requests had to happen`}
        </h2>
        <span className="sub">
          starting from <strong>{view.rootLabel}</strong> · {view.stats.ancestors} reachable ·{" "}
          {view.stats.required} mandatory
        </span>
      </div>

      {single && (
        <p className="muted">
          Nothing in this capture explains request #{view.target}. It may be the first
          request recorded, or the export may be missing the response bodies and Referer
          headers that link requests together.
        </p>
      )}

      {!single && (
        <div className="chain-actions">
          <button onClick={copyScript}>Copy as curl script</button>
          <a href={scriptUrl} download={`request-tree-${view.target}.sh`}>
            <button>Download .sh</button>
          </a>
          {/* Exported HARs reopen here, in the browser's network panel, or in any
              other HAR viewer -- the entries are the originals, untouched. */}
          <a href={chainHarUrl}>
            <button title="Just these steps, as a .har">
              Export chain .har <span className="count">{view.spine.length}</span>
            </button>
          </a>
          <a href={treeHarUrl}>
            <button title="Every request the target depends on, as a .har">
              Export tree .har <span className="count">{view.stats.shown}</span>
            </button>
          </a>
        </div>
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
                  <span className="role" title="status 0: the browser recorded this request incompletely">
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
            cookie or minted a token that a step above reuses.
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
