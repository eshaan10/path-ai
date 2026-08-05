"use client";

import { useEffect, useState } from "react";
import { api, SourceResponse } from "@/lib/api";
import { ParsedRef } from "./AnswerBody";

/**
 * Slide-over showing real source for a citation.
 *
 * Fetches from GET /source, which returns the span plus surrounding context —
 * a call site is one line, and one line out of context tells you nothing.
 */
export function SourceDrawer({
  repoId,
  reference,
  onClose,
}: {
  repoId: number;
  reference: ParsedRef | null;
  onClose: () => void;
}) {
  const [source, setSource] = useState<SourceResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!reference) return;
    setLoading(true);
    setError(null);
    setSource(null);
    api
      .source(repoId, reference.file, reference.startLine, reference.endLine)
      .then(setSource)
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
  }, [repoId, reference]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  if (!reference) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div
        className="absolute inset-0 bg-black/60 backdrop-blur-sm"
        onClick={onClose}
        aria-hidden
      />
      <aside className="relative w-full max-w-3xl h-full bg-ink-900 border-l border-ink-700 shadow-2xl flex flex-col">
        <header className="px-5 py-4 border-b border-ink-700 flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="font-mono text-sm text-acid-400 truncate">
              {reference.file}:{reference.startLine}
              {reference.endLine ? `-${reference.endLine}` : ""}
            </div>
            {source?.enclosing_symbols?.length ? (
              <div className="mt-1 text-xs text-slate-500 font-mono truncate">
                in {source.enclosing_symbols.join(" › ")}
              </div>
            ) : null}
            {reference.confidence === "low" && (
              <div className="mt-2 inline-flex items-center gap-1.5 text-[11px] font-mono text-warn-400 border border-warn-500/40 bg-warn-500/10 rounded px-2 py-1">
                ⚠ low-confidence link — resolved by name, not by scope
              </div>
            )}
          </div>
          <button
            onClick={onClose}
            className="btn-ghost shrink-0"
            aria-label="Close source view"
          >
            Esc
          </button>
        </header>

        <div className="flex-1 overflow-auto">
          {loading && (
            <div className="p-5 space-y-2">
              {Array.from({ length: 10 }).map((_, i) => (
                <div key={i} className="h-4 rounded bg-ink-800 animate-pulse" />
              ))}
            </div>
          )}

          {error && (
            <div className="p-5">
              <div className="panel border-red-500/40 bg-red-500/5 p-4 text-sm text-red-300">
                {error}
              </div>
            </div>
          )}

          {source && (
            <pre className="text-[13px] leading-[1.6] font-mono py-3">
              {source.lines.map((line) => (
                <div
                  key={line.number}
                  className={[
                    "px-5 flex gap-4 whitespace-pre",
                    line.highlighted
                      ? "bg-acid-500/10 border-l-2 border-acid-500"
                      : "border-l-2 border-transparent",
                  ].join(" ")}
                >
                  <span
                    className={[
                      "select-none tabular-nums text-right w-12 shrink-0",
                      line.highlighted ? "text-acid-400" : "text-slate-600",
                    ].join(" ")}
                  >
                    {line.number}
                  </span>
                  <span className={line.highlighted ? "text-slate-100" : "text-slate-400"}>
                    {line.text || " "}
                  </span>
                </div>
              ))}
            </pre>
          )}
        </div>

        {source && (
          <footer className="px-5 py-3 border-t border-ink-700 text-[11px] font-mono text-slate-500 flex justify-between">
            <span>
              {source.language} · {source.line_count} lines
            </span>
            <span>
              showing {source.range.start_line}–{source.range.end_line}
            </span>
          </footer>
        )}
      </aside>
    </div>
  );
}
