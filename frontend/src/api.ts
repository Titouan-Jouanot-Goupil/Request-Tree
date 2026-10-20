import type {
  EntryDetail,
  GraphView,
  Health,
  SearchField,
  SearchResult,
  SessionDetail,
  SessionMeta,
} from "./types";

async function json<T>(response: Response): Promise<T> {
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
  health: () => fetch("/api/health", { cache: "no-store" }).then(json<Health>),

  listSessions: () => fetch("/api/sessions").then(json<SessionMeta[]>),

  /** Uploading is a plain runtime call -- no rebuild, no restart. */
  upload(file: File, onProgress?: (fraction: number) => void): Promise<SessionMeta> {
    const body = new FormData();
    body.append("file", file);
    // XHR rather than fetch: upload progress matters for large captures.
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", "/api/sessions");
      request.upload.onprogress = (event) => {
        if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
      };
      request.onload = () => {
        if (request.status === 201) {
          resolve(JSON.parse(request.responseText));
        } else {
          let message = `${request.status} ${request.statusText}`;
          try {
            message = JSON.parse(request.responseText).detail ?? message;
          } catch {
            /* keep the status line */
          }
          reject(new Error(message));
        }
      };
      request.onerror = () => reject(new Error("upload failed"));
      request.send(body);
    });
  },

  session: (id: string) => fetch(`/api/sessions/${id}`).then(json<SessionDetail>),

  deleteSession: (id: string) =>
    fetch(`/api/sessions/${id}`, { method: "DELETE" }).then((r) => {
      if (!r.ok && r.status !== 404) throw new Error("could not delete session");
    }),

  entry: (id: string, entryId: number) =>
    fetch(`/api/sessions/${id}/entries/${entryId}`).then(json<EntryDetail>),

  graph: (
    id: string,
    target: number,
    options: { mandatoryOnly?: boolean; includeStatic?: boolean } = {},
  ) => {
    const params = new URLSearchParams({ target: String(target) });
    if (options.mandatoryOnly) params.set("mandatoryOnly", "true");
    if (options.includeStatic === false) params.set("includeStatic", "false");
    return fetch(`/api/sessions/${id}/graph?${params}`).then(json<GraphView>);
  },

  /** Field-aware filtering. Runs server-side because it reaches into headers,
   *  cookies and bodies, none of which the timeline payload carries. */
  search: (id: string, q: string) =>
    fetch(`/api/sessions/${id}/search?q=${encodeURIComponent(q)}`).then(json<SearchResult>),

  searchFields: () =>
    fetch("/api/search/fields")
      .then(json<{ fields: SearchField[] }>)
      .then((body) => body.fields),

  scriptUrl: (id: string, target: number) => `/api/sessions/${id}/path.sh?target=${target}`,

  harUrl: (
    id: string,
    target: number,
    scope: "tree" | "chain" | "required",
    options: { mandatoryOnly?: boolean; includeStatic?: boolean } = {},
  ) => {
    const params = new URLSearchParams({ target: String(target), scope });
    if (options.mandatoryOnly) params.set("mandatoryOnly", "true");
    if (options.includeStatic === false) params.set("includeStatic", "false");
    return `/api/sessions/${id}/subtree.har?${params}`;
  },
};
