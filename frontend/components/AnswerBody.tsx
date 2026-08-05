"use client";

import { Citation, Confidence } from "@/lib/api";

/** A `file:line` or `file:start-end` reference found in answer prose. */
export interface ParsedRef {
  file: string;
  startLine: number;
  endLine?: number;
  confidence?: Confidence;
}

const REF_RE = /([\w\-./[\]@]+\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs)):(\d+)(?:-(\d+))?/g;

/** Confidence for a reference, taken from the citation covering that line. */
function confidenceFor(
  file: string,
  line: number,
  citations: Citation[]
): Confidence | undefined {
  const covering = citations.filter(
    (c) =>
      (c.file === file || c.file.endsWith("/" + file)) &&
      c.start_line <= line &&
      line <= Math.max(c.end_line, c.start_line)
  );
  if (covering.some((c) => c.confidence === "low")) return "low";
  return covering.find((c) => c.confidence)?.confidence;
}

/**
 * Renders answer text with `file:line` references turned into clickable chips.
 *
 * Markdown is handled inline rather than with a library: the answer only ever
 * uses bold, inline code, headings, and lists, and a full renderer would fight
 * the citation pass for the same text nodes.
 */
export function AnswerBody({
  text,
  citations,
  onCitationClick,
}: {
  text: string;
  citations: Citation[];
  onCitationClick: (ref: ParsedRef) => void;
}) {
  const blocks = text.split(/\n{2,}/);

  return (
    <div className="space-y-3 text-[15px] leading-relaxed">
      {blocks.map((block, blockIndex) => {
        const heading = block.match(/^(#{1,4})\s+(.*)$/);
        if (heading) {
          return (
            <h3
              key={blockIndex}
              className="text-acid-400 font-semibold text-sm uppercase tracking-wide pt-2"
            >
              {renderInline(heading[2], citations, onCitationClick)}
            </h3>
          );
        }

        const lines = block.split("\n");

        // Markdown tables: the model reaches for these on comparison-shaped
        // answers ("route → behaviour"), and rendering the raw pipes is
        // unreadable. Detected by a header row plus a --- separator row.
        if (
          lines.length >= 2 &&
          lines[0].trim().startsWith("|") &&
          /^\s*\|[\s:|-]+\|\s*$/.test(lines[1])
        ) {
          const cells = (row: string) =>
            row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
          const header = cells(lines[0]);
          const rows = lines.slice(2).filter((l) => l.trim().startsWith("|")).map(cells);
          return (
            <div key={blockIndex} className="overflow-x-auto rounded-lg border border-ink-700">
              <table className="w-full text-[13px] border-collapse">
                <thead>
                  <tr className="bg-ink-800/60">
                    {header.map((h, i) => (
                      <th
                        key={i}
                        className="text-left px-3 py-2 font-semibold text-acid-400 border-b border-ink-700 whitespace-nowrap"
                      >
                        {renderInline(h, citations, onCitationClick)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, r) => (
                    <tr key={r} className="border-b border-ink-800 last:border-0">
                      {row.map((cell, c) => (
                        <td key={c} className="px-3 py-2 align-top text-slate-300">
                          {renderInline(cell, citations, onCitationClick)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }

        const isList = lines.every((l) => /^\s*[-*]\s+/.test(l) || /^\s*\d+\.\s+/.test(l));
        if (isList && lines.length > 0) {
          return (
            <ul key={blockIndex} className="space-y-1.5 pl-1">
              {lines.map((line, i) => (
                <li key={i} className="flex gap-2.5">
                  <span className="text-acid-600 select-none mt-[3px] text-xs">▸</span>
                  <span className="flex-1">
                    {renderInline(
                      line.replace(/^\s*[-*]\s+/, "").replace(/^\s*\d+\.\s+/, ""),
                      citations,
                      onCitationClick
                    )}
                  </span>
                </li>
              ))}
            </ul>
          );
        }

        return (
          <p key={blockIndex} className="text-slate-200">
            {renderInline(block, citations, onCitationClick)}
          </p>
        );
      })}
    </div>
  );
}

function renderInline(
  text: string,
  citations: Citation[],
  onCitationClick: (ref: ParsedRef) => void
): React.ReactNode[] {
  // Split on bold and inline code first, then scan the plain runs for refs.
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);

  return parts.flatMap((part, partIndex): React.ReactNode[] => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return [
        <strong key={`b${partIndex}`} className="text-white font-semibold">
          {part.slice(2, -2)}
        </strong>,
      ];
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      const inner = part.slice(1, -1);
      // Backticked refs are still citations — the model writes both forms.
      const single = new RegExp(`^${REF_RE.source}$`).exec(inner);
      if (single) {
        return [
          citationChip(
            inner,
            {
              file: single[1],
              startLine: Number(single[2]),
              endLine: single[3] ? Number(single[3]) : undefined,
              confidence: confidenceFor(single[1], Number(single[2]), citations),
            },
            `c${partIndex}`,
            onCitationClick
          ),
        ];
      }
      return [
        <code
          key={`k${partIndex}`}
          className="font-mono text-[13px] px-1.5 py-0.5 rounded bg-ink-800 border border-ink-700 text-acid-400/90"
        >
          {inner}
        </code>,
      ];
    }

    const nodes: React.ReactNode[] = [];
    let cursor = 0;
    const re = new RegExp(REF_RE.source, "g");
    let match: RegExpExecArray | null;

    while ((match = re.exec(part)) !== null) {
      if (match.index > cursor) nodes.push(part.slice(cursor, match.index));
      const startLine = Number(match[2]);
      nodes.push(
        citationChip(
          match[0],
          {
            file: match[1],
            startLine,
            endLine: match[3] ? Number(match[3]) : undefined,
            confidence: confidenceFor(match[1], startLine, citations),
          },
          `${partIndex}-${match.index}`,
          onCitationClick
        )
      );
      cursor = match.index + match[0].length;
    }
    if (cursor < part.length) nodes.push(part.slice(cursor));
    return nodes;
  });
}

function citationChip(
  label: string,
  ref: ParsedRef,
  key: string,
  onClick: (ref: ParsedRef) => void
) {
  const low = ref.confidence === "low";
  return (
    <button
      key={key}
      onClick={() => onClick(ref)}
      className={`citation-chip ${low ? "citation-chip-low" : ""}`}
      title={
        low
          ? "Low-confidence structural link — the resolver matched by name only"
          : `Open ${label}`
      }
    >
      {low && <span aria-hidden>⚠</span>}
      {label}
    </button>
  );
}
