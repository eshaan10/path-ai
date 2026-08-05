/** Typed client for the Path AI backend. */

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8000";

export type Confidence = "high" | "medium" | "low";

export interface CallSite {
  file: string;
  line: number;
  confidence?: Confidence;
}

export interface Citation {
  file: string;
  start_line: number;
  end_line: number;
  symbol: string | null;
  kind: string | null;
  retrieved_by: string;
  confidence?: Confidence;
  call_sites?: CallSite[];
}

export interface ToolCall {
  tool: string;
  arguments: Record<string, unknown>;
  results: number;
  method: string;
}

export interface Caveat {
  edge: string;
  confidence: Confidence;
  reason: string;
}

export interface AskResponse {
  repo_id: number;
  question: string;
  answer: string;
  citations: Citation[];
  retrieval: ToolCall[];
  low_confidence_caveats: Caveat[];
  model: string;
  iterations: number;
  usage: { input_tokens: number; output_tokens: number };
}

export interface GraphNode {
  id: string;
  node_kind: "file" | "symbol" | "module";
  label: string;
  kind?: string;
  name?: string;
  file?: string;
  start_line?: number;
  end_line?: number;
  language?: string;
  external?: boolean;
}

export interface GraphEdge {
  source: string;
  target: string;
  kind: "calls" | "imports";
  confidence?: Confidence;
  weight?: number;
  file?: string;
  line?: number;
  detail?: string;
  call_sites?: CallSite[];
}

export interface GraphDocument {
  repo: { id: number; url: string; name: string; commit_sha: string };
  stats: Record<string, unknown>;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface IngestJob {
  id: string;
  repo_url: string;
  stage: string;
  stages: string[];
  message: string;
  files_parsed: number;
  symbols: number;
  edges: number;
  chunks_embedded: number;
  chunks_total: number;
  repo_id: number | null;
  error: string | null;
  summary: Record<string, unknown> | null;
  done: boolean;
}

export interface SourceLine {
  number: number;
  text: string;
  highlighted: boolean;
}

export interface SourceResponse {
  file: string;
  language: string;
  line_count: number;
  highlight: { start_line: number; end_line: number };
  range: { start_line: number; end_line: number };
  enclosing_symbols: string[];
  lines: SourceLine[];
}

export interface RepoSummary {
  id: number;
  url: string;
  commit_sha: string;
  status: string;
  ingested_at: string;
  stats: Record<string, unknown> | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers || {}) },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* non-JSON error body — keep the status line */
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string }>("/health"),

  listRepos: () => request<{ repos: RepoSummary[] }>("/repos"),

  startIngest: (repoUrl: string, embed = true) =>
    request<IngestJob>("/ingest/start", {
      method: "POST",
      body: JSON.stringify({ repo_url: repoUrl, embed }),
    }),

  ingestStatus: (jobId: string) => request<IngestJob>(`/ingest/status/${jobId}`),

  ask: (repoId: number, question: string, history: { role: string; content: string }[]) =>
    request<AskResponse>("/ask", {
      method: "POST",
      body: JSON.stringify({ repo_id: repoId, question, history }),
    }),

  graph: (repoId: number, kind: "calls" | "imports", includeExternal: boolean) =>
    request<GraphDocument>(
      `/graph/${repoId}?kind=${kind}&include_external=${includeExternal}&include_call_sites=false`
    ),

  source: (repoId: number, file: string, startLine: number, endLine?: number) =>
    request<SourceResponse>(
      `/source?repo_id=${repoId}&path=${encodeURIComponent(file)}&start_line=${startLine}` +
        (endLine ? `&end_line=${endLine}` : "")
    ),
};
