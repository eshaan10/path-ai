"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, IngestJob, RepoSummary } from "@/lib/api";

const STAGE_LABELS: Record<string, string> = {
  queued: "Queued",
  cloning: "Cloning",
  parsing: "Parsing",
  graph: "Graph",
  persisting: "Storing",
  embedding: "Embedding",
  done: "Ready",
};

function Stepper({ job }: { job: IngestJob }) {
  const stages = job.stages.filter((s) => s !== "queued");
  const currentIndex = stages.indexOf(job.stage);

  return (
    <div className="flex items-center gap-1.5">
      {stages.map((stage, i) => {
        const state =
          job.error && i === currentIndex
            ? "error"
            : i < currentIndex || job.stage === "done"
              ? "done"
              : i === currentIndex
                ? "active"
                : "pending";
        return (
          <div key={stage} className="flex-1">
            <div
              className={[
                "h-1 rounded-full transition-all duration-500",
                state === "done" ? "bg-acid-600" : "",
                state === "active" ? "bg-acid-400 animate-pulseGlow" : "",
                state === "error" ? "bg-red-500" : "",
                state === "pending" ? "bg-ink-700" : "",
              ].join(" ")}
            />
            <div
              className={[
                "mt-2 text-[10px] uppercase tracking-wider font-mono",
                state === "active" ? "text-acid-400" : "",
                state === "done" ? "text-acid-600" : "",
                state === "pending" ? "text-slate-600" : "",
                state === "error" ? "text-red-400" : "",
              ].join(" ")}
            >
              {STAGE_LABELS[stage] ?? stage}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function Counter({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="panel px-4 py-3">
      <div className="text-2xl font-semibold text-acid-400 tabular-nums">{value}</div>
      <div className="text-[10px] uppercase tracking-widest text-slate-500 mt-1">{label}</div>
    </div>
  );
}

export default function LandingPage() {
  const router = useRouter();
  const [url, setUrl] = useState("https://github.com/eshaan10/ReturnTrack");
  const [job, setJob] = useState<IngestJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [repos, setRepos] = useState<RepoSummary[]>([]);
  const [apiUp, setApiUp] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .health()
      .then(() => setApiUp(true))
      .catch(() => setApiUp(false));
    api
      .listRepos()
      .then((r) => setRepos(r.repos))
      .catch(() => undefined);
  }, []);

  // Poll while a job is in flight; stop as soon as it finishes or fails.
  useEffect(() => {
    if (!job || job.done) return;
    const timer = setInterval(async () => {
      try {
        const next = await api.ingestStatus(job.id);
        setJob(next);
        if (next.repo_id && next.stage === "done") {
          setTimeout(() => router.push(`/repo/${next.repo_id}`), 700);
        }
      } catch (e) {
        setError((e as Error).message);
      }
    }, 700);
    return () => clearInterval(timer);
  }, [job, router]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      setJob(await api.startIngest(url.trim(), true));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const embedPct =
    job && job.chunks_total > 0
      ? Math.round((job.chunks_embedded / job.chunks_total) * 100)
      : 0;

  return (
    <main className="mx-auto max-w-3xl px-6 py-20">
      <header className="mb-12">
        <div className="flex items-center gap-3">
          <div className="h-9 w-9 rounded-lg bg-acid-500/15 border border-acid-600/40 grid place-items-center shadow-glow-soft">
            <span className="text-acid-400 font-bold text-lg">/</span>
          </div>
          <h1 className="text-3xl font-semibold tracking-tight">
            Path<span className="text-acid-400">AI</span>
          </h1>
          {apiUp === false && (
            <span className="ml-auto text-xs font-mono text-red-400 border border-red-500/40 bg-red-500/10 rounded px-2 py-1">
              backend unreachable
            </span>
          )}
        </div>
        <p className="mt-4 text-slate-400 leading-relaxed">
          Point it at a public GitHub repo. It parses the source into a call and import
          graph, embeds every symbol, then answers questions about the architecture with{" "}
          <span className="text-acid-400 font-mono text-sm">file:line</span> citations you
          can click.
        </p>
      </header>

      {!job && (
        <form onSubmit={submit} className="space-y-4">
          <input
            className="input-dark font-mono text-sm"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://github.com/owner/repo"
            spellCheck={false}
          />
          <button type="submit" className="btn-accent w-full" disabled={!url.trim()}>
            Ingest repository
          </button>
          <p className="text-xs text-slate-500">
            Public repos only. Python, TypeScript, and JavaScript are parsed; other files
            are skipped.
          </p>
        </form>
      )}

      {job && (
        <section className="space-y-6">
          <div className="panel p-6 space-y-6">
            <div className="flex items-baseline justify-between gap-4">
              <span className="font-mono text-sm text-slate-300 truncate">
                {job.repo_url.replace("https://github.com/", "")}
              </span>
              <span
                className={
                  job.error
                    ? "text-xs text-red-400"
                    : "text-xs text-acid-400 font-mono"
                }
              >
                {job.message}
              </span>
            </div>

            <Stepper job={job} />

            {job.stage === "embedding" && job.chunks_total > 0 && (
              <div>
                <div className="flex justify-between text-[11px] font-mono text-slate-400 mb-1.5">
                  <span>embedding chunks</span>
                  <span className="text-acid-400">
                    {job.chunks_embedded}/{job.chunks_total}
                  </span>
                </div>
                <div className="h-1.5 rounded-full bg-ink-700 overflow-hidden">
                  <div
                    className="h-full bg-acid-500 transition-all duration-300"
                    style={{ width: `${embedPct}%` }}
                  />
                </div>
              </div>
            )}
          </div>

          <div className="grid grid-cols-3 gap-3">
            <Counter label="files parsed" value={job.files_parsed} />
            <Counter label="symbols" value={job.symbols} />
            <Counter label="edges" value={job.edges} />
          </div>

          {job.error && (
            <div className="panel border-red-500/40 bg-red-500/5 p-4">
              <div className="text-sm text-red-400 font-medium">Ingestion failed</div>
              <div className="mt-1 text-xs font-mono text-red-300/80 break-words">
                {job.error}
              </div>
              <button className="btn-ghost mt-3" onClick={() => setJob(null)}>
                Try another repo
              </button>
            </div>
          )}

          {job.stage === "done" && job.repo_id && (
            <button
              className="btn-accent w-full"
              onClick={() => router.push(`/repo/${job.repo_id}`)}
            >
              Open workspace →
            </button>
          )}
        </section>
      )}

      {error && !job && <p className="mt-4 text-sm text-red-400">{error}</p>}

      {repos.length > 0 && !job && (
        <section className="mt-14">
          <h2 className="text-[11px] uppercase tracking-widest text-slate-500 mb-3">
            Already ingested
          </h2>
          <div className="space-y-2">
            {repos.map((r) => (
              <button
                key={r.id}
                onClick={() => router.push(`/repo/${r.id}`)}
                className="w-full panel px-4 py-3 text-left hover:border-acid-600/50 transition-colors group"
              >
                <div className="flex items-center justify-between gap-4">
                  <span className="font-mono text-sm text-slate-300 group-hover:text-acid-400 transition-colors">
                    {r.url.replace("https://github.com/", "")}
                  </span>
                  <span className="text-[11px] font-mono text-slate-500">
                    {(r.stats?.symbols as number) ?? "?"} symbols
                  </span>
                </div>
              </button>
            ))}
          </div>
        </section>
      )}
    </main>
  );
}
