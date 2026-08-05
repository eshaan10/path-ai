"use client";

import { useEffect, useRef, useState } from "react";
import { api, AskResponse, Caveat, ToolCall } from "@/lib/api";
import { AnswerBody, ParsedRef } from "./AnswerBody";

export interface Turn {
  role: "user" | "assistant";
  content: string;
  response?: AskResponse;
  pending?: boolean;
  error?: string;
}

/** Low-confidence claims get their own alarm-coloured block, never a footnote. */
function CaveatBlock({ caveats }: { caveats: Caveat[] }) {
  if (caveats.length === 0) return null;
  return (
    <div className="mt-4 rounded-lg border border-warn-500/45 bg-warn-500/[0.07] p-3.5">
      <div className="flex items-center gap-2 text-warn-400 text-xs font-semibold uppercase tracking-wider">
        <span aria-hidden>⚠</span>
        Unverified structural links
      </div>
      <p className="mt-2 text-[13px] text-warn-400/90 leading-relaxed">
        This answer touched {caveats.length} call edge
        {caveats.length > 1 ? "s" : ""} the resolver could not justify from lexical
        scope. Treat the target as unconfirmed.
      </p>
      <ul className="mt-2.5 space-y-1.5">
        {caveats.map((c) => (
          <li key={c.edge} className="font-mono text-[11px] text-warn-400/80 break-all">
            {c.edge}
          </li>
        ))}
      </ul>
    </div>
  );
}

function RetrievalTrace({ calls, response }: { calls: ToolCall[]; response: AskResponse }) {
  const [open, setOpen] = useState(false);
  if (calls.length === 0) return null;

  const usedSemantic = calls.some((c) => c.tool === "search_code");
  const usedGraph = calls.some((c) =>
    ["find_callers", "find_callees", "find_imports", "find_symbol"].includes(c.tool)
  );
  const label = usedSemantic && usedGraph ? "hybrid + graph" : usedGraph ? "graph query" : "semantic";

  return (
    <div className="mt-4">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-2 text-[11px] font-mono text-slate-500 hover:text-acid-400 transition-colors"
      >
        <span className={`transition-transform ${open ? "rotate-90" : ""}`}>▸</span>
        how I got this
        <span className="text-slate-600">
          · {calls.length} tool call{calls.length > 1 ? "s" : ""} · {label}
        </span>
      </button>

      {open && (
        <div className="mt-2.5 rounded-lg border border-ink-700 bg-ink-850/60 p-3 space-y-2">
          {calls.map((call, i) => (
            <div key={i} className="flex items-start gap-3 text-[11px] font-mono">
              <span className="text-acid-500 shrink-0">{String(i + 1).padStart(2, "0")}</span>
              <div className="min-w-0 flex-1">
                <div className="text-slate-300">
                  {call.tool}
                  <span className="text-slate-500">
                    ({Object.entries(call.arguments)
                      .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
                      .join(", ")})
                  </span>
                </div>
                <div className="text-slate-600 mt-0.5">
                  {call.results} result{call.results === 1 ? "" : "s"} · {call.method}
                </div>
              </div>
            </div>
          ))}
          <div className="pt-2 border-t border-ink-700 text-[10px] font-mono text-slate-600 flex justify-between">
            <span>{response.model}</span>
            <span>
              {response.iterations} turns · {response.usage.input_tokens.toLocaleString()} in /{" "}
              {response.usage.output_tokens.toLocaleString()} out
            </span>
          </div>
        </div>
      )}
    </div>
  );
}

export function ChatPanel({
  repoId,
  turns,
  setTurns,
  onCitationClick,
  onAnswer,
  seedQuestion,
  onSeedConsumed,
}: {
  repoId: number;
  turns: Turn[];
  setTurns: React.Dispatch<React.SetStateAction<Turn[]>>;
  onCitationClick: (ref: ParsedRef) => void;
  onAnswer: (response: AskResponse) => void;
  seedQuestion: string | null;
  onSeedConsumed: () => void;
}) {
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  // A graph-node click drops a starter question into the composer.
  useEffect(() => {
    if (seedQuestion) {
      setInput(seedQuestion);
      inputRef.current?.focus();
      onSeedConsumed();
    }
  }, [seedQuestion, onSeedConsumed]);

  async function send(question: string) {
    if (!question.trim() || busy) return;
    setBusy(true);
    setInput("");

    // History is exactly the prior text turns — the shape the backend expects.
    const history = turns
      .filter((t) => !t.pending && !t.error)
      .map((t) => ({ role: t.role, content: t.content }));

    setTurns((prev) => [
      ...prev,
      { role: "user", content: question },
      { role: "assistant", content: "", pending: true },
    ]);

    try {
      const response = await api.ask(repoId, question, history);
      setTurns((prev) => {
        const next = [...prev];
        next[next.length - 1] = {
          role: "assistant",
          content: response.answer,
          response,
        };
        return next;
      });
      onAnswer(response);
    } catch (e) {
      setTurns((prev) => {
        const next = [...prev];
        next[next.length - 1] = {
          role: "assistant",
          content: "",
          error: (e as Error).message,
        };
        return next;
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col h-full">
      <div className="flex-1 overflow-y-auto px-5 py-5 space-y-6">
        {turns.length === 0 && (
          <div className="text-sm text-slate-500 space-y-3 pt-6">
            <p>Ask anything about this repository.</p>
            <div className="space-y-1.5">
              {[
                "How does authentication work?",
                "What calls computeDeadlines?",
                "How are deadlines computed?",
              ].map((q) => (
                <button
                  key={q}
                  onClick={() => send(q)}
                  className="block w-full text-left panel px-3 py-2 text-[13px] hover:border-acid-600/50 hover:text-acid-400 transition-colors"
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        )}

        {turns.map((turn, i) =>
          turn.role === "user" ? (
            <div key={i} className="flex justify-end">
              <div className="max-w-[85%] rounded-xl rounded-br-sm bg-acid-500/12 border border-acid-600/30 px-4 py-2.5 text-[15px] text-slate-100">
                {turn.content}
              </div>
            </div>
          ) : (
            <div key={i} className="max-w-none">
              {turn.pending && (
                <div className="flex items-center gap-2.5 text-sm text-slate-500">
                  <span className="inline-flex gap-1">
                    {[0, 1, 2].map((d) => (
                      <span
                        key={d}
                        className="h-1.5 w-1.5 rounded-full bg-acid-500 animate-pulse"
                        style={{ animationDelay: `${d * 150}ms` }}
                      />
                    ))}
                  </span>
                  reading the graph…
                </div>
              )}

              {turn.error && (
                <div className="panel border-red-500/40 bg-red-500/5 p-3 text-sm text-red-300">
                  {turn.error}
                </div>
              )}

              {turn.response && (
                <>
                  <AnswerBody
                    text={turn.content}
                    citations={turn.response.citations}
                    onCitationClick={onCitationClick}
                  />
                  <CaveatBlock caveats={turn.response.low_confidence_caveats} />
                  <RetrievalTrace calls={turn.response.retrieval} response={turn.response} />
                </>
              )}
            </div>
          )
        )}
        <div ref={endRef} />
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
        className="border-t border-ink-700 p-4"
      >
        <div className="relative">
          <textarea
            ref={inputRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send(input);
              }
            }}
            rows={2}
            placeholder={busy ? "Thinking…" : "Ask about this codebase…"}
            disabled={busy}
            className="input-dark resize-none pr-20 text-sm"
          />
          <button
            type="submit"
            disabled={busy || !input.trim()}
            className="btn-accent absolute right-2 bottom-2.5 !px-3 !py-1.5 text-xs"
          >
            Ask
          </button>
        </div>
      </form>
    </div>
  );
}
