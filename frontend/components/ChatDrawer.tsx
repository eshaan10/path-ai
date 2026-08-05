"use client";

import { AskResponse } from "@/lib/api";
import { ChatPanel, Turn } from "./ChatPanel";
import { ParsedRef } from "./AnswerBody";

/**
 * Chat as a slide-out drawer over the graph.
 *
 * The graph is the primary surface now, so chat is collapsed by default and
 * opens on demand — or automatically when a question is asked from elsewhere
 * in the UI (a node's "Explain this" action).
 */
export function ChatDrawer({
  repoId,
  open,
  onOpenChange,
  turns,
  setTurns,
  onCitationClick,
  onAnswer,
  seedQuestion,
  onSeedConsumed,
  busyHint,
}: {
  repoId: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  turns: Turn[];
  setTurns: React.Dispatch<React.SetStateAction<Turn[]>>;
  onCitationClick: (ref: ParsedRef) => void;
  onAnswer: (response: AskResponse) => void;
  seedQuestion: string | null;
  onSeedConsumed: () => void;
  busyHint?: string | null;
}) {
  return (
    <>
      {/* Collapsed rail — always reachable, never covers the graph. */}
      {!open && (
        <button
          onClick={() => onOpenChange(true)}
          className="absolute top-1/2 right-0 -translate-y-1/2 z-30 group"
          aria-label="Open chat"
        >
          <div className="flex items-center gap-2 rounded-l-xl border border-r-0 border-acid-600/40 bg-ink-900/95 backdrop-blur py-4 px-2.5 shadow-glow-soft hover:border-acid-500 transition-colors">
            <span className="text-acid-400 text-lg leading-none">‹</span>
            <span
              className="text-[11px] font-mono uppercase tracking-widest text-acid-400/90"
              style={{ writingMode: "vertical-rl" }}
            >
              Ask
            </span>
          </div>
          {turns.length > 0 && (
            <span className="absolute -left-1 top-2 h-2 w-2 rounded-full bg-acid-400 animate-pulse" />
          )}
        </button>
      )}

      {busyHint && !open && (
        <div className="absolute top-1/2 right-16 -translate-y-1/2 z-30 rounded-lg border border-acid-600/40 bg-ink-900/95 backdrop-blur px-3 py-1.5 text-[11px] font-mono text-acid-400">
          {busyHint}
        </div>
      )}

      {/* The drawer itself. Translated rather than unmounted so chat state and
          scroll position survive collapsing.

          `inert` + `invisible` when closed is load-bearing, not decoration:
          a translated-off-screen element still holds focusable children, and
          the browser scrolls the container to reveal them — which silently
          shifted the whole graph pane 540px left. */}
      <aside
        className={[
          "absolute top-0 right-0 h-full z-30 w-full max-w-[560px]",
          "border-l border-ink-700 bg-ink-950/97 backdrop-blur-md flex flex-col",
          "transition-transform duration-300 ease-out will-change-transform",
          open
            ? "translate-x-0 shadow-2xl"
            : "translate-x-full pointer-events-none invisible",
        ].join(" ")}
        aria-hidden={!open}
        // React 19 takes `inert` as a real boolean prop.
        {...(open ? {} : { inert: true })}
      >
        <header className="shrink-0 flex items-center justify-between px-4 py-3 border-b border-ink-700">
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-mono uppercase tracking-widest text-acid-400">
              Ask this codebase
            </span>
            {turns.length > 0 && (
              <span className="text-[10px] font-mono text-slate-600">
                {turns.filter((t) => t.role === "user").length} question
                {turns.filter((t) => t.role === "user").length === 1 ? "" : "s"}
              </span>
            )}
          </div>
          <button
            onClick={() => onOpenChange(false)}
            className="btn-ghost !py-1 !px-2 !text-[11px]"
            aria-label="Collapse chat"
          >
            collapse ›
          </button>
        </header>

        <div className="flex-1 min-h-0">
          <ChatPanel
            repoId={repoId}
            turns={turns}
            setTurns={setTurns}
            onCitationClick={onCitationClick}
            onAnswer={onAnswer}
            seedQuestion={seedQuestion}
            onSeedConsumed={onSeedConsumed}
          />
        </div>
      </aside>
    </>
  );
}
