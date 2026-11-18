import { useEffect, useState } from "react";

export type GuideSection =
  | "capturing"
  | "reading"
  | "exports"
  | "inputs"
  | "searching"
  | "running";

const SECTIONS: { id: GuideSection; title: string }[] = [
  { id: "capturing", title: "Capturing a good .har" },
  { id: "reading", title: "Reading the tree" },
  { id: "exports", title: "Exports" },
  { id: "inputs", title: "Values the script asks for" },
  { id: "searching", title: "Searching" },
  { id: "running", title: "Running it" },
];

interface Props {
  open: GuideSection | null;
  onClose: () => void;
}

export default function Guide({ open, onClose }: Props) {
  const [section, setSection] = useState<GuideSection>("capturing");

  useEffect(() => {
    if (open) setSection(open);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(event) => event.stopPropagation()}>
        <header className="modal-head">
          <strong>Guide</strong>
          <nav>
            {SECTIONS.map((entry) => (
              <button
                key={entry.id}
                className={`tab${section === entry.id ? " active" : ""}`}
                onClick={() => setSection(entry.id)}
              >
                {entry.title}
              </button>
            ))}
          </nav>
          <button onClick={onClose} title="Close (Esc)">
            ✕
          </button>
        </header>

        <div className="modal-body">
          {section === "capturing" && <Capturing />}
          {section === "reading" && <Reading />}
          {section === "exports" && <Exports />}
          {section === "inputs" && <Inputs />}
          {section === "searching" && <Searching />}
          {section === "running" && <Running />}
        </div>
      </div>
    </div>
  );
}

function Capturing() {
  return (
    <article>
      <p className="lede">
        The analysis can only see what the export contains. A capture taken with a warm cache,
        or one that loses half the flow to a new tab, produces a thin and misleading tree. Ten
        minutes of care here is worth more than anything the tool does afterwards.
      </p>

      <h3>1. Start from nothing</h3>
      <p>
        Clear the cache <em>and</em> the cookies for the site first, so the capture contains the
        real first-time flow rather than a session that was already authenticated. In Firefox:
        History → Clear Recent History → tick <em>Cache</em> and <em>Cookies</em>.
      </p>
      <p>
        A private window works too and is often quicker, since it starts with no cookies at all.
        Just remember to open the inspector <em>inside</em> that window.
      </p>

      <h3>2. Open the inspector before you start</h3>
      <p>
        Press <kbd>F12</kbd> and go to the <strong>Network</strong> tab. Requests made before you
        opened it are not recorded, and that is usually the first and most important one.
      </p>

      <h3>3. Turn on the two settings that matter</h3>
      <ul>
        <li>
          <strong>Persist Logs</strong> — without it, every navigation wipes the list and you
          lose everything up to the last page load. This is the single most common reason a
          capture has no login in it.
        </li>
        <li>
          <strong>Disable Cache</strong> — makes the browser actually fetch each resource while
          the inspector is open, so the dependencies show up instead of being served silently
          from cache.
        </li>
      </ul>

      <h3>4. Do the flow one step at a time</h3>
      <p>
        Click, wait for the page to settle, then click again. Rapid clicking interleaves requests
        and makes the ordering harder to read later. Go as far into the flow as you need — all
        the way to the request you actually want to debug.
      </p>

      <h3>5. Keep everything in one tab</h3>
      <p>
        A link that opens a new tab takes its requests with it: the new tab has its own Network
        panel, and those requests will <em>not</em> be in your export. This is the other common
        way a capture ends up broken. Any of these fixes it:
      </p>
      <ul>
        <li>
          Strip the attribute from every link, by pasting this into the Console once:
          <pre className="snippet">
            document.querySelectorAll('[target]').forEach(el =&gt;
            el.removeAttribute('target'))
          </pre>
          Re-run it after each navigation, since a new page brings new links.
        </li>
        <li>
          Or edit the single link: right-click it → <em>Inspect</em>, then in the Inspector
          right-click the <code>&lt;a&gt;</code> node → <em>Edit as HTML</em> and delete{" "}
          <code>target="_blank"</code>.
        </li>
        <li>
          Or force Firefox to open everything in the current tab: go to{" "}
          <code>about:config</code>, accept the warning, and set{" "}
          <code>browser.link.open_newwindow</code> to <code>1</code>. Set it back to{" "}
          <code>3</code> when you are done.
        </li>
        <li>
          Or simply copy the link address and paste it into the same tab's address bar.
        </li>
      </ul>
      <p>
        If a popup does slip through, you can export that tab's HAR separately — but the chain
        will be broken across the two files, so it is better to avoid it.
      </p>

      <h3>6. Export with response bodies</h3>
      <p>
        Right-click anywhere in the request list → <strong>Save All As HAR</strong> (Firefox) or{" "}
        <strong>Export HAR (with content)</strong> (Chrome). The bodies are what let a token be
        traced back to the response that minted it; without them you still get redirects and
        cookies, but the chain will be thinner. This tool warns you when an export arrives
        without them.
      </p>

      <h3>A word of warning</h3>
      <p>
        A .har is a complete recording of your traffic: session cookies, bearer tokens, and
        anything you typed into a form. Firefox scrubs password fields on export; not every tool
        does. Treat the file as a secret, and do not commit it.
      </p>
    </article>
  );
}

function Reading() {
  return (
    <article>
      <p className="lede">
        Every line in the tree means <em>“this request could not have worked without that
        one”</em>. The label on the line says why.
      </p>

      <h3>What the label means</h3>
      <p>
        A label names the <strong>strongest reason</strong> for the dependency. When one request
        depends on another for several reasons at once, the extra ones are counted rather than
        stacked:
      </p>
      <table className="kv wide">
        <tbody>
          <tr>
            <td className="k">cookie</td>
            <td className="v">one reason: this request sends a cookie that one set.</td>
          </tr>
          <tr>
            <td className="k">cookie +1</td>
            <td className="v">
              two reasons in total. The strongest is the cookie; one more is hidden. Hover the
              label to read them all.
            </td>
          </tr>
          <tr>
            <td className="k">token +8</td>
            <td className="v">
              nine reasons — typically a form whose fields were all filled in from the previous
              response. Common on the last hop before the request you care about.
            </td>
          </tr>
        </tbody>
      </table>

      <h3>The kinds of dependency</h3>
      <table className="kv wide">
        <tbody>
          <tr>
            <td className="k">
              <span className="kind-tag redirect">redirect</span>
            </td>
            <td className="v">
              that response was a 3xx whose <code>Location</code> is this request's URL.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag token">token</span>
            </td>
            <td className="v">
              a distinctive value this request sends — a ticket, a CSRF token, a SAML assertion —
              appears in that response's body or headers. This is the one that matters most when
              replaying.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag cookie">cookie</span>
            </td>
            <td className="v">
              this request sends a cookie that response issued with <code>Set-Cookie</code>.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag cookie-name">cookie-name</span>
            </td>
            <td className="v">
              same cookie name, but the value has since been rotated — still a dependency, just a
              less certain one.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag form-post">form-post</span>
            </td>
            <td className="v">
              this POST goes to a <code>&lt;form action&gt;</code> that appeared in that response.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag initiator">initiator</span>
            </td>
            <td className="v">
              the browser itself recorded that request as the initiator. Chrome exports only.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag client-value">client-value</span>
            </td>
            <td className="v">
              both requests send the same distinctive value, and <em>no response anywhere in
              the capture produced it</em> — so the page generated it itself: a client-side
              session id, an idempotency key, a PKCE verifier, a correlation id. The later
              request only means anything because the earlier one established the value, so a
              replay has to send one value to both. Without this kind, an app that encrypts
              its data under an id it invented and stores it looks like a handful of unrelated
              requests, because every link between them went through the browser's memory
              instead of over the wire.
              <br />
              <br />
              The exported script will <em>not</em> carry such a value. An identifier like
              this is usually a bearer capability — whoever holds it can read, and often
              overwrite, the record it names, with no password involved — so the script asks
              for it in the environment and refuses to start without one, rather than turning
              itself into a credential. Any value works: the chain establishes it as it runs,
              so a fresh one starts a fresh record.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag referer">referer</span>
            </td>
            <td className="v">
              the <code>Referer</code> points at that request. Informational: it shows how you
              navigated, not something the server strictly required.
            </td>
          </tr>
          <tr>
            <td className="k">
              <span className="kind-tag body-link">body-link</span>
            </td>
            <td className="v">
              this URL appeared verbatim in that response. A fallback, used when nothing stronger
              explains the request.
            </td>
          </tr>
        </tbody>
      </table>

      <h3>What the drawing tells you</h3>
      <ul>
        <li>
          <strong>Thick amber animated line</strong> — a step of the chain, the path from the
          start of the flow to the request you selected.
        </li>
        <li>
          <strong>Solid faint line</strong> — a mandatory dependency that is not a step in the
          sequence, usually a cookie setter or a token producer off to the side.
        </li>
        <li>
          <strong>Dashed line</strong> — informational only (<code>referer</code>,{" "}
          <code>body-link</code>). Turn on <em>mandatory only</em> to hide these.
        </li>
        <li>
          Amber cards are the chain, green-edged cards are also required, the blue card is the
          request you selected.
        </li>
      </ul>

      <h3>Why the rows are not evenly spaced</h3>
      <p>
        Each gap between two rows is made exactly tall enough for the labels that belong in it,
        so a hop carrying eight reasons gets more room than one carrying none. That is why the
        spacing varies down the tree, and why a label is never drawn over a card.
      </p>

      <h3>How the chain finds the sign-in</h3>
      <p>
        At a fork the chain prefers whichever branch still leads to a login, and only falls
        back to “strongest dependency wins” when neither does. Without that it is easy to lose
        the sign-in: a redirect outranks the token edge carrying a ticket back to the password
        POST, and the redirect's branch often dead-ends at the first page load. If a chain
        tells you it contains no login, the capture genuinely does not have one on that path.
      </p>

      <h3>Why the chain is not simply the shortest path</h3>
      <p>
        A session cookie set at the very beginning is still being sent at the very end, which is
        a single legitimate dependency spanning the whole capture. Taking the shortest route
        would follow it and report a two-step chain, hiding the entire login. The chain instead
        follows the most <em>proximate</em> cause at each step, so cookies appear as requirements
        rather than as shortcuts.
      </p>
    </article>
  );
}

function Exports() {
  return (
    <article>
      <p className="lede">
        Four exports, for two different jobs: handing the evidence to someone else, or replaying
        the flow yourself.
      </p>

      <h3>Export chain .har</h3>
      <p>
        Only the numbered steps — the minimal path from the start of the flow to the request you
        selected. This is the smallest file that still tells the story, and the right one to
        attach to a bug report.
      </p>
      <p className="muted">
        It does <em>not</em> include the off-chain requests that set a cookie or minted a token,
        so replaying from it alone may not work.
      </p>

      <h3>Export tree .har</h3>
      <p>
        The chain <em>plus</em> every request it mandatorily depends on — the cookie setters and
        token producers listed under “Also mandatory, off the main chain”. This is the file to
        keep if you want the flow to be reproducible.
      </p>

      <h3>Export .har (on the Tree tab)</h3>
      <p>
        Exactly what the tree is showing, honouring the <em>mandatory only</em> and{" "}
        <em>include assets</em> toggles. Use it to carve out a subset you have narrowed down by
        hand.
      </p>

      <p>
        All three copy the original entries verbatim and keep them in capture order, so an export
        reopens here, in the browser's own network panel, or in any other HAR viewer. Re-importing
        one reproduces the same chain.
      </p>

      <h3>Copy as curl script / Download .sh</h3>
      <p>
        The chain as ordered <code>curl</code> calls sharing a cookie jar. It runs the chain{" "}
        <em>and</em> the requests the chain depends on, because a step often spends a token
        minted by a request that is not itself a step — the page carrying the CSRF field, say.
        Values that an earlier step produces are{" "}
        <strong>re-extracted from the live response</strong> and passed on in shell variables, so
        a ticket or a CSRF token is whatever the server just issued rather than the stale one
        from the capture:
      </p>
      <pre className="snippet">
        {`TICKET="$(grab "$WORK/step01" ticket ST-414-…)"
curl … "https://idp.example/Authn/External?ticket=\${TICKET}"`}
      </pre>
      <p>
        Each step saves its response under <code>$WORK</code> so you can inspect it. If a value
        cannot be re-extracted the script falls back to the captured one and prints a warning
        naming the step. Values minted by a request that is <em>not</em> in the chain are left as
        captured, with a comment saying which request produced them.
      </p>
      <p className="muted">
        If <em>Copy</em> is refused, the browser is blocking clipboard access because the page is
        not on <code>https</code> or <code>localhost</code>. Use <em>Download .sh</em> instead —
        the content is identical.
      </p>
    </article>
  );
}

function Running() {
  return (
    <article>
      <p className="lede">
        If what you are looking at does not match what you expect after a rebuild, check the
        build fingerprint before anything else.
      </p>
      <h3>Which build am I running?</h3>
      <p>
        Every instance analyses a small capture it carries internally and checks the answers
        against what current code gives. If that fails you get a red banner at the top of this
        page, an error in the startup log, and <code>selfTestOk: false</code> here:
      </p>
      <pre className="snippet">curl -s localhost:8080/api/health</pre>
      <p>
        The fingerprint beside it is a hash of the server sources and the built bundle, so it
        changes whenever either does. To compare two instances that disagree about the same
        capture:
      </p>
      <pre className="snippet">curl -s "localhost:8080/api/diagnostics?target=305"</pre>
      <p>
        A different <code>build</code> means different code; a different <code>sourceSha</code>{" "}
        means they are not analysing the same file at all. If those match and the trees still
        differ, compare the <code>analysis</code> block — the body and edge counts say which
        stage diverged.
      </p>
      <p>
        If it does not change after a rebuild, the container is not running the image you just
        built. Force a clean one:
      </p>
      <pre className="snippet">
        {`docker compose down -v
docker compose build --no-cache
docker compose up`}
      </pre>
      <p className="muted">
        The page itself is served with <code>no-store</code>, so a cached shell cannot pin an
        old bundle. A caching proxy in front of the port still can — comparing the fingerprint
        against a direct request to the container settles it.
      </p>

      <h3>Behind a reverse proxy</h3>
      <p>
        nginx forwards the original path untouched when <code>proxy_pass</code> has no trailing
        URI, so this app answers under the prefix itself. Set <code>BASE_PATH</code> in{" "}
        <code>.env</code> to match the location block:
      </p>
      <pre className="snippet">
        {`location /reverse {
    proxy_pass http://127.0.0.1:8081;
    client_max_body_size 256m;
}

# .env
PUBLISH_PORT=8081
BASE_PATH=/reverse`}
      </pre>
      <p>
        A trailing slash on <code>proxy_pass</code> makes nginx strip the prefix instead, and
        then <code>BASE_PATH</code> must be empty. Raise{" "}
        <code>client_max_body_size</code> to match <code>MAX_UPLOAD_MB</code>, or large captures
        are rejected by the proxy before they reach the app.
      </p>
      <p className="muted">
        Changing the sub-path needs a restart, not a rebuild: the bundle uses relative asset
        URLs and is told where it lives by a tag the server injects.
      </p>
    </article>
  );
}

function Inputs() {
  return (
    <article>
      <p className="lede">
        A downloaded script carries no secrets at all. It asks for them when you run it,
        and refuses to send anything until it has them.
      </p>
      <p>
        Run it with nothing set and it prints every value it needs, with an explanation of
        each, and stops:
      </p>
      <pre className="snippet">
        {`$ ./request-tree-305.sh

missing: RT_USERNAME
      the account name you sign in to cas.example.org with
      -- field "username", sent at step 7.
      Normally the one you would type into that site yourself.

2 value(s) missing. Supply them on the command line:

    RT_USERNAME=... RT_PASSWORD=... ./request-tree-305.sh

Nothing has been sent yet.`}
      </pre>
      <p>
        All of them are reported at once, so you do not discover the second one on the next
        run. Each is read from the environment, never from a file, and an empty value counts
        as missing — otherwise a stray <code>RT_PASSWORD=</code> would send an empty password
        and the failure would look like the site rejecting you.
      </p>

      <h3>Credentials</h3>
      <p>
        <code>RT_USERNAME</code>, <code>RT_PASSWORD</code>, or whatever the login form on
        that site happens to call its fields — <code>RT_EMAIL</code>,{" "}
        <code>RT_J_USERNAME</code>, <code>RT_IDENTIFIANT</code>. The name after{" "}
        <code>RT_</code> is the field name from the capture, so it matches what the site
        itself asked for.
      </p>
      <p>
        These are not in the script for two reasons. Browsers scrub password fields when
        they export a <code>.har</code>, so the captured value is usually a placeholder and
        would not work anyway; and where a browser does not scrub, a real password has no
        business sitting in a file you might send to someone.
      </p>

      <h3>Identifiers the page minted</h3>
      <p>
        This is the one worth reading. If the chain contains a{" "}
        <span className="kind-tag client-value">client-value</span> edge, the script needs a
        value that <em>no server ever issued</em> — your browser generated it. A client-side
        session id, an idempotency key, a PKCE verifier, a correlation id.
      </p>
      <p>
        It is <strong>not a secret anyone issued you</strong>, so there is no account page
        to find it on. It lives in the browser, which is exactly why it never shows up in a
        response.
      </p>
      <h4>Where to find it</h4>
      <ol>
        <li>
          <strong>In this capture.</strong> The script names the step that sends it — select
          that request in the timeline and read the field off it in the inspector. That is
          the value the capture itself used, so it reaches the same data.
        </li>
        <li>
          <strong>In your browser.</strong> Sign in to the site, open the developer tools,
          and look under <em>Storage</em>: local storage, session storage, cookies,
          IndexedDB. A page that mints a value like this keeps it in one of those.
        </li>
        <li>
          <strong>Generate one — but only if it is random.</strong> See below.
        </li>
      </ol>
      <h4>Derived or random?</h4>
      <p>
        Nothing in a <code>.har</code> says which, and it changes the answer completely.
      </p>
      <p>
        Some are <strong>computed from what you type</strong> — a hash of your username and
        password, say — so the value <em>identifies you</em>. A made-up one is then not a
        fresh start, it is a different record, and a replay built on it would quietly
        succeed against data that is not yours.
      </p>
      <p>
        Others are <strong>simply random</strong>. Then one step of the chain is what tells
        the server the value exists at all — a request that stores something under it — so
        any value works and a fresh one starts a fresh record. The script names that step,
        and suggests a command producing the same shape as the captured value, from its
        length and character set:
      </p>
      <pre className="snippet">RT_SESSION_ID="$(openssl rand -hex 32)" ./request-tree-30.sh</pre>
      <p>
        If you are not sure which kind you have, use the value from the capture or from
        storage. That is always correct; generating one is only correct for the random kind.
      </p>
      <p>
        Either way the captured value is deliberately left out of the script, and not only
        for tidiness. An identifier like this is usually <strong>enough on its own</strong>{" "}
        to read the record it names, and often to overwrite it — no password involved.
        Writing it in would turn a file that looks harmless into a key to that record, for
        everyone it is ever shared with.
      </p>

      <h3>What is <em>not</em> asked for</h3>
      <p>
        Everything the chain can work out for itself. Tickets, tokens, CSRF fields and
        session cookies are re-extracted from the live responses as the script runs, so they
        are whatever the server just issued rather than the stale ones from the capture —
        that is what the <code>grab</code> lines do. Redirects are followed live too, so a{" "}
        <code>;jsessionid=…</code> or a flow id in a URL is the one the server issued this
        time, not yours from the capture.
      </p>
      <p>
        A script made from your capture is meant to work for someone else, and next month.
        So nothing tied to your session is written into it — not even as a fallback. If a
        token cannot be read from a live response, the script says so, sends nothing in its
        place, and names the variable to supply one by hand (e.g. <code>RT_CSRF_TOKEN</code>
        ). Only fixed values — a URL, or a name the site chose — fall back to the captured
        one, because they are the same for everyone.
      </p>
      <p>
        The same goes for short ids such as your group number (<code>groupe=…</code>): too
        short to trace by value, they are read live from the page that names them —{" "}
        <code>var IdGroupe = …;</code> — and put back only into that parameter.
      </p>
      <p>
        A value nothing in the capture produced — a fingerprint the page computed in your
        browser, say — has nothing to re-extract, and the captured one is your device's. So
        it is sent empty unless you supply one (<code>RT_DEVICEFINGERPRINT=…</code>); empty
        is what a browser with JavaScript off sends. The script lists these at the top. Only
        a value too long to be an identifier is sent as captured: that is the data the
        request exists to send.
      </p>
    </article>
  );
}

function Searching() {
  return (
    <article>
      <p className="lede">
        The filter box matches the URL. Prefix a term with a field name to search anywhere else.
      </p>
      <pre className="snippet">
        {`cookie-value:1mr0vx2gld      requests carrying that session cookie
body-field:SAMLResponse      requests posting a SAML assertion
set-cookie:shib_idp_session  the response that minted it
status:3xx method:POST       redirecting form submissions
-host:cdn.example.com        everything except the CDN`}
      </pre>
      <p>
        Terms are combined with AND, matching is case-insensitive substring, a leading{" "}
        <code>-</code> excludes, and values containing spaces can be quoted. The{" "}
        <strong>?</strong> button next to the filter box lists every field.
      </p>
      <h3>Searching inside bodies</h3>
      <p>
        <code>response-body:</code> searches what the server sent back, and <code>body:</code>{" "}
        searches what the request posted. Both match any run of characters, so you can paste a
        token, an id or a fragment of HTML straight in and find out which response first
        mentioned it. <code>text:</code> searches every field at once when you do not yet know
        where the value lives.
      </p>

      <h3>Matches are highlighted wherever they are</h3>
      <ul>
        <li>
          In the request list, the matching text is highlighted in place. When the hit is
          somewhere the list cannot show — a cookie value, a form field, a response body — the
          row gets an amber badge naming that field instead. Hover it to read the surrounding
          text.
        </li>
        <li>
          In the <strong>Request</strong> tab every hit is highlighted: the URL, query string,
          request and response headers, cookies, body fields and the response body. The body is
          scrolled to the first hit automatically.
        </li>
        <li>
          The <strong>‹ ›</strong> arrows beside the search box (or <kbd>Enter</kbd> and{" "}
          <kbd>Shift+Enter</kbd> in it) jump from one highlighted occurrence to the next. Past the
          last one in a request, they open the next matching request at its first occurrence, and
          wrap around at the end of the list. The counter reads <code>2/5 · req 3/12</code>: the
          second of five occurrences, in the third of twelve matching requests. On a phone the
          arrows also sit at the top of the Request tab.
        </li>
        <li>
          If the value is in a part of a large body that was not kept, the Response body heading
          says so rather than implying there was no match.
        </li>
      </ul>

      <p className="muted">
        URL-only filtering happens in the browser and stays instant as you type. Field queries
        reach into headers, cookies and bodies, so they are answered by the server.
      </p>
    </article>
  );
}
