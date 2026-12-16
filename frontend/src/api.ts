import type {
  EntryDetail,
  GraphView,
  Health,
  SearchField,
  SearchResult,
  SessionDetail,
  SessionMeta,
} from "./types";

/** Sub-path this app is served under, injected into the shell by the server.
 *  Empty at the root; "/reverse" behind `location /reverse` in nginx. */
const BASE: string =
  (window as unknown as { __BASE_PATH__?: string }).__BASE_PATH__ ?? "";

/** Absolute URL for an API path, correct at the root or under a sub-path. */
export function url(path: string): string {
  return `${BASE}${path}`;
}

/** Fired whenever the server says the sign-in is gone (expired, signed out
 *  elsewhere, admin deleted), so the app can go back to the sign-in screen. */
export const SIGNED_OUT = "request-tree:signed-out";

async function json<T>(response: Response): Promise<T> {
  if (response.status === 401) window.dispatchEvent(new Event(SIGNED_OUT));
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) message = String(body.detail);
    } catch {
      /* non-JSON error body; keep the status line */
    }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export const api = {
  /** The signed-in admin, or null when nobody is. */
  me: () =>
    fetch(url("/api/auth/me"), { cache: "no-store" }).then((r) =>
      r.ok ? (r.json() as Promise<{ username: string }>) : null,
    ),

  login: (username: string, password: string) =>
    fetch(url("/api/auth/login"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    }).then(async (r) => {
      if (!r.ok) {
        const body = await r.json().catch(() => null);
        throw new Error(body?.detail ? String(body.detail) : `${r.status} ${r.statusText}`);
      }
      return r.json() as Promise<{ username: string }>;
    }),

  logout: () => fetch(url("/api/auth/logout"), { method: "POST" }).then(() => undefined),

  health: () => fetch(url("/api/health"), { cache: "no-store" }).then(json<Health>),

  listSessions: () => fetch(url("/api/sessions")).then(json<SessionMeta[]>),

  /** Uploading is a plain runtime call -- no rebuild, no restart. */
  upload(file: File, onProgress?: (fraction: number) => void): Promise<SessionMeta> {
    const body = new FormData();
    body.append("file", file);
    // XHR rather than fetch: upload progress matters for large captures.
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", url("/api/sessions"));
      request.upload.onprogress = (event) => {
        if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
      };
      const megabytes = (file.size / 1048576).toFixed(1);
      request.onload = () => {
        if (request.status === 401) window.dispatchEvent(new Event(SIGNED_OUT));
        if (request.status === 201) {
          resolve(JSON.parse(request.responseText));
          return;
        }
        let message = `${request.status} ${request.statusText}`;
        let fromApp = false;
        try {
          const detail = JSON.parse(request.responseText).detail;
          if (detail) {
            message = detail;
            fromApp = true;
          }
        } catch {
          /* not a JSON body, so the response did not come from this app */
        }
        if (request.status === 413 && !fromApp) {
          // The app answers 413 with JSON. An HTML one came from something in
          // front of it, and nginx's default limit is 1 MB -- small enough that
          // essentially every real capture hits it.
          message =
            `This ${megabytes} MB capture was rejected by the reverse proxy in front of ` +
            `request-tree, not by request-tree itself. Raise the proxy's body limit: in ` +
            `nginx add "client_max_body_size 256m;" to the location block and reload it.`;
        }
        reject(new Error(message));
      };
      request.onerror = () =>
        reject(
          new Error(
            `Upload of ${megabytes} MB failed before a reply came back. A proxy in front of ` +
              `request-tree may have closed the connection — check its body size limit ` +
              `(nginx: client_max_body_size).`,
          ),
        );
      request.send(body);
    });
  },

  session: (id: string) => fetch(url(`/api/sessions/${id}`)).then(json<SessionDetail>),

  deleteSession: (id: string) =>
    fetch(url(`/api/sessions/${id}`), { method: "DELETE" }).then((r) => {
      if (r.status === 401) window.dispatchEvent(new Event(SIGNED_OUT));
      if (!r.ok && r.status !== 404) throw new Error("could not delete session");
    }),

  entry: (id: string, entryId: number) =>
    fetch(url(`/api/sessions/${id}/entries/${entryId}`)).then(json<EntryDetail>),

  graph: (
    id: string,
    target: number,
    options: { mandatoryOnly?: boolean; includeStatic?: boolean } = {},
  ) => {
    const params = new URLSearchParams({ target: String(target) });
    if (options.mandatoryOnly) params.set("mandatoryOnly", "true");
    if (options.includeStatic === false) params.set("includeStatic", "false");
    return fetch(url(`/api/sessions/${id}/graph?${params}`)).then(json<GraphView>);
  },

  /** Field-aware filtering. Runs server-side because it reaches into headers,
   *  cookies and bodies, none of which the timeline payload carries. */
  search: (id: string, q: string) =>
    fetch(url(`/api/sessions/${id}/search?q=${encodeURIComponent(q)}`)).then(json<SearchResult>),

  searchFields: () =>
    fetch(url("/api/search/fields"))
      .then(json<{ fields: SearchField[] }>)
      .then((body) => body.fields),

  scriptUrl: (id: string, target: number) => url(`/api/sessions/${id}/path.sh?target=${target}`),

  harUrl: (
    id: string,
    target: number,
    scope: "tree" | "chain" | "required",
    options: { mandatoryOnly?: boolean; includeStatic?: boolean } = {},
  ) => {
    const params = new URLSearchParams({ target: String(target), scope });
    if (options.mandatoryOnly) params.set("mandatoryOnly", "true");
    if (options.includeStatic === false) params.set("includeStatic", "false");
    return url(`/api/sessions/${id}/subtree.har?${params}`);
  },
};
