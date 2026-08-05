"""Tools the agent can call against an ingested repo.

Two families, deliberately kept separate:

* **Semantic** (`search_code`) — hybrid vector + graph retrieval for open-ended
  questions like "how does authentication work".
* **Structural** (`find_callers`, `find_callees`, `find_imports`, …) — exact
  queries answered from the graph tables. "What calls X" has a precise answer;
  routing it through vector similarity would turn a fact into a guess.

Every structural result carries the full `call_sites` list and the edge's
`confidence`, so the agent can cite every occurrence and flag the ones the
Phase 1.5 resolver could not justify.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from backend.db.models import Chunk, Edge, File, Repo, Symbol
from backend.embed.retriever import retrieve

MAX_MATCHES = 25


@dataclass
class ToolCallRecord:
    """One tool invocation, for the /ask transparency payload."""

    name: str
    arguments: dict
    result_count: int
    detail: str = ""


@dataclass
class Citation:
    """A file:line span the agent may cite."""

    file: str
    start_line: int
    end_line: int
    symbol: str | None = None
    kind: str | None = None
    source: str = "vector"  # which tool produced it
    confidence: str | None = None
    call_sites: list[dict] = field(default_factory=list)

    def key(self) -> str:
        return f"{self.file}:{self.start_line}-{self.end_line}"

    def to_dict(self) -> dict:
        payload = {
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "symbol": self.symbol,
            "kind": self.kind,
            "retrieved_by": self.source,
        }
        if self.confidence:
            payload["confidence"] = self.confidence
        if self.call_sites:
            payload["call_sites"] = self.call_sites
        return payload


class RepoTools:
    """Bound to one repo and one DB session for the lifetime of a request."""

    def __init__(self, session: Session, repo_id: int):
        self.session = session
        self.repo_id = repo_id
        self.calls: list[ToolCallRecord] = []
        self.citations: dict[str, Citation] = {}
        self.low_confidence: list[dict] = []

    # -- helpers --

    def _record_citation(self, citation: Citation) -> None:
        existing = self.citations.get(citation.key())
        # Keep the richer record when the same span arrives from two tools.
        if existing is None or (not existing.call_sites and citation.call_sites):
            self.citations[citation.key()] = citation

    def _resolve_symbols(self, name: str) -> list[Symbol]:
        """Match a user-supplied name against symbols in this repo.

        Accepts a bare name (`export`), a qualified name (`Record.export`), or a
        full node id (`records.py::Record.export`), so the agent rarely needs a
        separate lookup round trip.
        """
        needle = name.strip()
        if not needle:
            return []
        query = select(Symbol).where(
            Symbol.repo_id == self.repo_id,
            or_(
                Symbol.node_id == needle,
                Symbol.qualified_name == needle,
                Symbol.name == needle,
                Symbol.qualified_name.ilike(f"%{needle}%"),
            ),
        )
        rows = self.session.scalars(query.limit(MAX_MATCHES)).all()
        # Prefer exact matches when both exact and fuzzy hits come back.
        exact = [s for s in rows if needle in (s.node_id, s.qualified_name, s.name)]
        return exact or list(rows)

    def _symbol_citation(self, symbol: Symbol, source: str) -> Citation:
        return Citation(
            file=symbol.file.path,
            start_line=symbol.start_line,
            end_line=symbol.end_line,
            symbol=symbol.qualified_name,
            kind=symbol.kind,
            source=source,
        )

    def _edge_payload(self, edge: Edge, other: str, direction: str) -> dict:
        sites = [
            {"file": s.file_path, "line": s.line, "confidence": s.confidence}
            for s in edge.sites
        ]
        if edge.confidence == "low":
            self.low_confidence.append(
                {
                    "edge": f"{edge.src_node_id} -> {edge.dst_node_id}",
                    "confidence": edge.confidence,
                    "reason": (
                        "Resolved by name without lexical scope justification — "
                        "the target may be wrong."
                    ),
                }
            )
        return {
            direction: other,
            "confidence": edge.confidence,
            "occurrences": edge.weight,
            "call_sites": sites,
        }

    # -- tools --

    def search_code(self, query: str, top_k: int = 8) -> str:
        """Hybrid semantic + graph retrieval."""
        document = retrieve(self.session, self.repo_id, query, top_k=top_k, mode="hybrid")
        results = document["results"]
        for item in results:
            c = item["citation"]
            self._record_citation(
                Citation(
                    file=c["file"],
                    start_line=c["start_line"],
                    end_line=c["end_line"],
                    symbol=item["name"],
                    kind=item["kind"],
                    source="search_code",
                    call_sites=item.get("call_sites", []),
                )
            )
        self.calls.append(
            ToolCallRecord("search_code", {"query": query, "top_k": top_k}, len(results),
                           "hybrid vector + graph retrieval")
        )
        return json.dumps(
            {
                "retrieval_mode": "hybrid",
                "results": [
                    {
                        "symbol": r["name"],
                        "kind": r["kind"],
                        "file": r["citation"]["file"],
                        "lines": f"{r['citation']['start_line']}-{r['citation']['end_line']}",
                        "signature": r["signature"],
                        "doc": r["doc"],
                        "score": r["scores"]["final"],
                        "matched_by": r["matched_by"],
                        "graph_links": r["graph_links"],
                    }
                    for r in results
                ],
            },
            indent=2,
        )

    def find_symbol(self, name: str) -> str:
        """Locate symbols by name; use to disambiguate before other tools."""
        symbols = self._resolve_symbols(name)
        for s in symbols:
            self._record_citation(self._symbol_citation(s, "find_symbol"))
        self.calls.append(
            ToolCallRecord("find_symbol", {"name": name}, len(symbols), "exact graph lookup")
        )
        return json.dumps(
            {
                "matches": [
                    {
                        "node_id": s.node_id,
                        "qualified_name": s.qualified_name,
                        "kind": s.kind,
                        "file": s.file.path,
                        "lines": f"{s.start_line}-{s.end_line}",
                    }
                    for s in symbols
                ]
            },
            indent=2,
        )

    def _call_edges(self, name: str, incoming: bool) -> str:
        symbols = self._resolve_symbols(name)
        if not symbols:
            self.calls.append(
                ToolCallRecord(
                    "find_callers" if incoming else "find_callees", {"symbol": name}, 0,
                    "exact graph lookup — no such symbol"
                )
            )
            return json.dumps({"error": f"No symbol matching {name!r} in this repo."})

        out = []
        for symbol in symbols:
            side = Edge.dst_node_id if incoming else Edge.src_node_id
            other_side = Edge.src_node_id if incoming else Edge.dst_node_id
            edges = self.session.scalars(
                select(Edge)
                .options(selectinload(Edge.sites))
                .where(
                    Edge.repo_id == self.repo_id,
                    Edge.kind == "calls",
                    side == symbol.node_id,
                )
                .order_by(other_side)
            ).all()
            entries = [
                self._edge_payload(
                    e,
                    e.src_node_id if incoming else e.dst_node_id,
                    "caller" if incoming else "callee",
                )
                for e in edges
            ]
            for e in edges:
                for site in e.sites:
                    self._record_citation(
                        Citation(
                            file=site.file_path,
                            start_line=site.line,
                            end_line=site.line,
                            symbol=e.src_node_id if incoming else e.dst_node_id,
                            kind="call site",
                            source="find_callers" if incoming else "find_callees",
                            confidence=site.confidence,
                        )
                    )
            self._record_citation(self._symbol_citation(symbol, "graph"))
            out.append(
                {
                    "symbol": symbol.node_id,
                    "defined_at": f"{symbol.file.path}:{symbol.start_line}-{symbol.end_line}",
                    ("callers" if incoming else "callees"): entries,
                }
            )

        self.calls.append(
            ToolCallRecord(
                "find_callers" if incoming else "find_callees",
                {"symbol": name},
                sum(len(o.get("callers", o.get("callees", []))) for o in out),
                "exact graph lookup (no vector search)",
            )
        )
        return json.dumps({"results": out}, indent=2)

    def find_callers(self, symbol: str) -> str:
        """Exact list of symbols that call `symbol`, with every call site."""
        return self._call_edges(symbol, incoming=True)

    def find_callees(self, symbol: str) -> str:
        """Exact list of symbols that `symbol` calls, with every call site."""
        return self._call_edges(symbol, incoming=False)

    def find_imports(self, path: str, direction: str = "outgoing") -> str:
        """What a file imports (`outgoing`) or what imports it (`incoming`)."""
        files = self.session.scalars(
            select(File).where(File.repo_id == self.repo_id, File.path.ilike(f"%{path}%"))
        ).all()
        if not files:
            self.calls.append(ToolCallRecord("find_imports", {"path": path}, 0, "no such file"))
            return json.dumps({"error": f"No file matching {path!r} in this repo."})

        out = []
        for f in files[:MAX_MATCHES]:
            side = Edge.dst_node_id if direction == "incoming" else Edge.src_node_id
            edges = self.session.scalars(
                select(Edge)
                .options(selectinload(Edge.sites))
                .where(Edge.repo_id == self.repo_id, Edge.kind == "imports", side == f.path)
            ).all()
            out.append(
                {
                    "file": f.path,
                    ("imported_by" if direction == "incoming" else "imports"): [
                        {
                            "target": e.src_node_id if direction == "incoming" else e.dst_node_id,
                            "external": e.dst_kind == "module",
                            "specifier": e.detail,
                            "line": e.line,
                        }
                        for e in edges
                    ],
                }
            )
            for e in edges:
                self._record_citation(
                    Citation(
                        file=f.path,
                        start_line=e.line or 1,
                        end_line=e.line or 1,
                        symbol=e.detail,
                        kind="import",
                        source="find_imports",
                    )
                )

        self.calls.append(
            ToolCallRecord(
                "find_imports",
                {"path": path, "direction": direction},
                sum(len(o.get("imports", o.get("imported_by", []))) for o in out),
                "exact graph lookup (no vector search)",
            )
        )
        return json.dumps({"results": out}, indent=2)

    def read_symbol(self, node_id: str) -> str:
        """Full source of one symbol, or of a whole file if the id names one."""
        symbols = self._resolve_symbols(node_id)
        if not symbols:
            # The id may name a whole file rather than a symbol — a file is a
            # perfectly reasonable thing to want to read, and failing here just
            # burns a turn on a retry.
            file = self.session.scalars(
                select(File).where(
                    File.repo_id == self.repo_id,
                    or_(File.path == node_id, File.path.ilike(f"%{node_id}")),
                )
            ).first()
            if file is not None and file.content is not None:
                lines = file.content.splitlines()
                self._record_citation(
                    Citation(
                        file=file.path,
                        start_line=1,
                        end_line=len(lines),
                        symbol=file.path,
                        kind="file",
                        source="read_symbol",
                    )
                )
                self.calls.append(
                    ToolCallRecord("read_symbol", {"node_id": node_id}, 1, "whole-file read")
                )
                return json.dumps(
                    {
                        "file": file.path,
                        "lines": f"1-{len(lines)}",
                        "kind": "file",
                        "source": file.content[:20000],
                    },
                    indent=2,
                )
            self.calls.append(ToolCallRecord("read_symbol", {"node_id": node_id}, 0, "not found"))
            return json.dumps({"error": f"No symbol or file matching {node_id!r}."})

        symbol = symbols[0]
        chunks = self.session.scalars(
            select(Chunk)
            .where(Chunk.repo_id == self.repo_id, Chunk.node_id == symbol.node_id)
            .order_by(Chunk.part_index)
        ).all()
        self._record_citation(self._symbol_citation(symbol, "read_symbol"))
        self.calls.append(ToolCallRecord("read_symbol", {"node_id": node_id}, len(chunks), "source lookup"))
        return json.dumps(
            {
                "symbol": symbol.node_id,
                "file": symbol.file.path,
                "lines": f"{symbol.start_line}-{symbol.end_line}",
                "source": "\n\n".join(c.content for c in chunks) or "(source unavailable)",
            },
            indent=2,
        )

    def repo_overview(self) -> str:
        """Repo-level stats — languages, file count, biggest files."""
        repo = self.session.get(Repo, self.repo_id)
        languages = self.session.execute(
            select(File.language, func.count(File.id))
            .where(File.repo_id == self.repo_id)
            .group_by(File.language)
        ).all()
        biggest = self.session.execute(
            select(File.path, func.count(Symbol.id).label("n"))
            .join(Symbol, Symbol.file_id == File.id)
            .where(File.repo_id == self.repo_id)
            .group_by(File.path)
            .order_by(func.count(Symbol.id).desc())
            .limit(10)
        ).all()
        self.calls.append(ToolCallRecord("repo_overview", {}, len(biggest), "repo metadata"))
        return json.dumps(
            {
                "repo": repo.url if repo else None,
                "commit": repo.commit_sha if repo else None,
                "languages": {lang: n for lang, n in languages},
                "files_with_most_symbols": [{"file": p, "symbols": n} for p, n in biggest],
                "stats": repo.stats if repo else {},
            },
            indent=2,
        )

    # -- dispatch --

    def dispatch(self, name: str, arguments: dict) -> str:
        handler = {
            "search_code": self.search_code,
            "find_symbol": self.find_symbol,
            "find_callers": self.find_callers,
            "find_callees": self.find_callees,
            "find_imports": self.find_imports,
            "read_symbol": self.read_symbol,
            "repo_overview": self.repo_overview,
        }.get(name)
        if handler is None:
            return json.dumps({"error": f"Unknown tool {name!r}."})
        try:
            return handler(**arguments)
        except TypeError as exc:
            return json.dumps({"error": f"Bad arguments for {name}: {exc}"})


# Tool schemas. Descriptions state *when* to call each one — the routing
# decision (structural vs semantic) is the whole point of this tool surface.
TOOL_SCHEMAS: list[dict] = [
    {
        "name": "search_code",
        "description": (
            "Semantic search over the repo's code, blending vector similarity with "
            "graph adjacency. Call this for open-ended questions about behaviour or "
            "design — 'how does authentication work', 'where is retry logic'. Do NOT "
            "use it to answer 'what calls X' or 'what does Y import'; those have exact "
            "answers from find_callers / find_imports."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language search query."},
                "top_k": {"type": "integer", "description": "How many chunks to return (default 8)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_symbol",
        "description": (
            "Locate functions, methods, and classes by name. Call this first when the "
            "user names a symbol informally and you need its exact node id, or to check "
            "whether several symbols share a name."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Bare name ('export'), qualified name ('Record.export'), or node id.",
                }
            },
            "required": ["name"],
        },
    },
    {
        "name": "find_callers",
        "description": (
            "Exact list of every symbol that calls the given symbol, with EVERY call "
            "site (file and line) and a confidence rating per edge. This is a precise "
            "graph query — always prefer it over search_code for 'what calls X', 'who "
            "uses X', 'where is X invoked'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Name, qualified name, or node id."}
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "find_callees",
        "description": (
            "Exact list of every symbol the given symbol calls, with all call sites and "
            "per-edge confidence. Use for 'what does X call', 'what does X depend on'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Name, qualified name, or node id."}
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "find_imports",
        "description": (
            "Exact import relationships for a file. direction='outgoing' lists what the "
            "file imports (in-repo and external packages); direction='incoming' lists "
            "which files import it. Use for 'what does X import', 'who depends on X'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full or partial file path."},
                "direction": {
                    "type": "string",
                    "enum": ["outgoing", "incoming"],
                    "description": "'outgoing' (default) or 'incoming'.",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "read_symbol",
        "description": (
            "Full source text of one symbol, or of an entire file when the id is a "
            "file path (e.g. 'src/proxy.ts'). Use to verify a detail before asserting "
            "it, and to read config/middleware files that define no symbols."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "description": "Node id or qualified name."}
            },
            "required": ["node_id"],
        },
    },
    {
        "name": "repo_overview",
        "description": (
            "Languages, file counts, and the files with the most symbols. Use to orient "
            "on broad questions like 'what is this repo' or 'how is it structured'."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]
