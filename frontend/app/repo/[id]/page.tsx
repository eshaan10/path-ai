"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { AskResponse, RepoSummary, api } from "@/lib/api";
import { Turn } from "@/components/ChatPanel";
import { ChatDrawer } from "@/components/ChatDrawer";
import { GraphHandle, GraphView3D } from "@/components/GraphView3D";
import { SourceDrawer } from "@/components/SourceDrawer";
import { ParsedRef } from "@/components/AnswerBody";
import { CompositeNode } from "@/lib/scene";

export default function WorkspacePage() {
  const params = useParams<{ id: string }>();
  const repoId = Number(params.id);

  const [repo, setRepo] = useState<RepoSummary | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [reference, setReference] = useState<ParsedRef | null>(null);
  const [seedQuestion, setSeedQuestion] = useState<string | null>(null);
  const [lastAnswer, setLastAnswer] = useState<AskResponse | null>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const graphHandle = useRef<GraphHandle | null>(null);

  useEffect(() => {
    api
      .listRepos()
      .then((r) => setRepo(r.repos.find((x) => x.id === repoId) ?? null))
      .catch(() => undefined);
  }, [repoId]);

  /** Graph nodes cited by the current answer. */
  const highlighted = useMemo(() => {
    const ids = new Set<string>();
    if (!lastAnswer) return ids;
    for (const c of lastAnswer.citations) {
      if (c.symbol?.includes("::")) ids.add(c.symbol);
      else if (c.symbol) ids.add(`${c.file}::${c.symbol}`);
      ids.add(c.file);
    }
    return ids;
  }, [lastAnswer]);

  // "Explain this" on a node opens chat with the question pre-filled.
  const onExplain = useCallback((node: CompositeNode) => {
    setSeedQuestion(
      node.level === "symbol"
        ? `Explain ${node.label} in ${node.file} — what does it do, what calls it, and what does it call?`
        : `What is ${node.fileId} responsible for, what does it import, and what imports it?`
    );
    setChatOpen(true);
  }, []);

  const onReady = useCallback((handle: GraphHandle) => {
    graphHandle.current = handle;
  }, []);

  // Defensive: nothing should be able to scroll the graph pane sideways.
  const mainRef = useRef<HTMLElement>(null);
  useEffect(() => {
    const el = mainRef.current;
    if (!el) return;
    const reset = () => {
      if (el.scrollLeft !== 0) el.scrollLeft = 0;
    };
    el.addEventListener("scroll", reset);
    return () => el.removeEventListener("scroll", reset);
  }, []);

  return (
    <div className="h-screen flex flex-col overflow-hidden">
      <header className="shrink-0 border-b border-ink-700 bg-ink-900/60 backdrop-blur px-5 py-2.5 flex items-center gap-4 z-40">
        <Link href="/" className="flex items-center gap-2 group shrink-0">
          <div className="h-7 w-7 rounded-md bg-acid-500/15 border border-acid-600/40 grid place-items-center">
            <span className="text-acid-400 font-bold">/</span>
          </div>
          <span className="font-semibold group-hover:text-acid-400 transition-colors">
            Path<span className="text-acid-400">AI</span>
          </span>
        </Link>

        <div className="h-5 w-px bg-ink-700" />

        <div className="min-w-0 flex-1">
          <div className="font-mono text-sm text-slate-300 truncate">
            {repo?.url.replace("https://github.com/", "") ?? `repo ${repoId}`}
          </div>
          {repo?.stats ? (
            <div className="text-[10px] font-mono text-slate-500 mt-0.5">
              {String(repo.stats.symbols ?? "?")} symbols ·{" "}
              {String(repo.stats.edges ?? "?")} edges ·{" "}
              {String(repo.stats.files_parsed ?? "?")} files
              {repo.commit_sha ? ` · ${repo.commit_sha.slice(0, 7)}` : ""}
            </div>
          ) : null}
        </div>

        <button
          onClick={() => setChatOpen((v) => !v)}
          className={chatOpen ? "btn-ghost border-acid-600 text-acid-400" : "btn-accent !py-1.5 !text-xs"}
        >
          {chatOpen ? "Hide chat" : "Ask a question"}
        </button>
        <Link href="/" className="btn-ghost shrink-0">
          New repo
        </Link>
      </header>

      {/* The graph is the workspace. Chat and source both float above it. */}
      {/* overflow-hidden: the collapsed drawer sits translated past the right
          edge, and without this it makes the page horizontally scrollable. */}
      <main ref={mainRef} className="flex-1 relative min-h-0 overflow-hidden">
        <GraphView3D
          repoId={repoId}
          highlighted={highlighted}
          onExplain={onExplain}
          onReady={onReady}
        />

        <ChatDrawer
          repoId={repoId}
          open={chatOpen}
          onOpenChange={setChatOpen}
          turns={turns}
          setTurns={setTurns}
          onCitationClick={setReference}
          onAnswer={(response) => {
            setLastAnswer(response);
          }}
          seedQuestion={seedQuestion}
          onSeedConsumed={() => setSeedQuestion(null)}
        />
      </main>

      <SourceDrawer repoId={repoId} reference={reference} onClose={() => setReference(null)} />
    </div>
  );
}
