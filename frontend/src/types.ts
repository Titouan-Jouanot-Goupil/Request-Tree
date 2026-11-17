export type EdgeKind =
  | "redirect"
  | "token"
  | "client-value"
  | "cookie"
  | "cookie-name"
  | "form-post"
  | "initiator"
  | "referer"
  | "body-link";

export interface Signals {
  entries: number;
  responseBodies: number;
  textualResponses: number;
  bodiesMissing: boolean;
  withReferer: number;
  withInitiator: number;
  setCookies: number;
}

export interface Seed {
  index: number;
  kind: string;
  label: string;
  rank: number;
}

export interface SessionMeta {
  id: string;
  name: string;
  uploadedAt: number;
  /** Hash of the uploaded bytes. Two instances showing different results for
   *  "the same" capture are usually not holding the same file. */
  sourceSha?: string;
  entryCount: number;
  hosts: [string, number][];
  durationMs: number;
  signals: Signals;
  seeds: Seed[];
  harVersion?: string | null;
  creator?: string | null;
  creatorVersion?: string | null;
  browser?: string | null;
  pages: { id?: string; title?: string; startedDateTime?: string }[];
  /** Requests whose fields look like a real password: where, never the value. */
  credentialLeaks?: CredentialLeak[];
}

export interface CredentialLeak {
  entry: number;
  method: string;
  host: string;
  path: string;
  field: string;
}

/** The slim row the timeline renders. Headers and bodies stay on the server. */
export interface SlimEntry {
  id: number;
  offsetMs: number;
  timeMs: number;
  method: string;
  url: string;
  host: string;
  path: string;
  status: number;
  statusText: string;
  mimeType: string;
  resourceType: string;
  responseSize: number;
  aborted: boolean;
  startedDateTime: string;
  pageref: string | null;
}

export interface SessionDetail {
  meta: SessionMeta;
  entries: SlimEntry[];
}

export interface GraphEdge {
  from: number;
  to: number;
  kind: EdgeKind;
  weight: number;
  why: string;
  mandatory: boolean;
  onSpine: boolean;
}

export interface GraphNode {
  id: number;
  layer: number;
  row: number;
  x: number;
  y: number;
  method: string;
  url: string;
  host: string;
  path: string;
  status: number;
  resourceType: string;
  aborted: boolean;
  offsetMs: number;
  onSpine: boolean;
  required: boolean;
  isTarget: boolean;
  spineIndex: number | null;
}

export interface GraphLabel {
  key: string;
  from: number;
  to: number;
  text: string;
  x: number;
  y: number;
  kind: EdgeKind;
  mandatory: boolean;
  onSpine: boolean;
  why: string;
}

export interface Step {
  position: number;
  id: number;
  method: string;
  url: string;
  host: string;
  path: string;
  status: number;
  aborted: boolean;
  role: string;
  leadsTo: number | null;
  reasons: { kind: EdgeKind; why: string }[];
}

export interface GraphView {
  target: number;
  spine: number[];
  rootLabel: string;
  startsAtLogin: boolean;
  steps: Step[];
  requiredSet: number[];
  ancestors: number[];
  nodes: GraphNode[];
  edges: GraphEdge[];
  labels: GraphLabel[];
  seeds: Seed[];
  stats: { ancestors: number; required: number; spineLength: number; shown: number };
}

export interface NameValue {
  name: string;
  value: string;
}

export interface EntryDetail extends SlimEntry {
  scheme: string;
  httpVersion: string;
  query: NameValue[];
  reqHeaders: NameValue[];
  reqCookies: NameValue[];
  respHeaders: NameValue[];
  respCookies: NameValue[];
  postMime: string | null;
  postParams: { name: string; value: string; fileName: string | null }[];
  postTextPreview: string | null;
  redirectURL: string | null;
  bodySize: number;
  bodyPreview: string | null;
  bodyTruncated: boolean;
  timings: Record<string, number>;
  dependsOn: GraphEdge[];
  dependents: GraphEdge[];
}

export interface SearchField {
  name: string;
  help: string;
}

export interface SearchTerm {
  field: string;
  value: string;
  negated: boolean;
}

export interface SearchMatch {
  field: string;
  snippet: string;
  match: string;
}

export interface SearchResult {
  ids: number[];
  terms: SearchTerm[];
  /** entry id (as a string key) -> where the query matched */
  matches: Record<string, SearchMatch[]>;
}

export interface Health {
  status: string;
  sessions: number;
  selfTestOk: boolean;
  failedChecks: string[];
  /** Fingerprint of the running server + bundle, shown in the header so a
   *  stale container or cached page is obvious instead of mysterious. */
  build: string;
}
