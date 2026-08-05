"""Assemble parsed files into a directed networkx graph.

Node kinds
  file      a source file in the repo            id: "backend/api/main.py"
  symbol    a function / method / class          id: "backend/api/main.py::App.run"
  module    an external package (not in repo)    id: "npm:react", "py:fastapi"

Edge kinds
  imports   file -> file | module
  calls     symbol|file -> symbol
"""

from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

from backend.graph.models import ParsedFile
from backend.graph.resolve import (
    Confidence,
    RepoIndex,
    import_targets_by_file,
    resolve_call,
    resolve_imports,
)


@dataclass
class BuildStats:
    files_parsed: int = 0
    files_with_errors: int = 0
    symbols: int = 0
    imports_total: int = 0
    imports_internal: int = 0
    imports_external: int = 0
    calls_total: int = 0
    calls_resolved: int = 0
    calls_unresolved: int = 0
    edges: int = 0
    call_sites: int = 0  # individual citations, before edges collapse them
    symbols_by_kind: dict[str, int] = field(default_factory=dict)
    calls_by_confidence: dict[str, int] = field(default_factory=dict)

    @property
    def call_resolution_rate(self) -> float:
        return self.calls_resolved / self.calls_total if self.calls_total else 0.0


@dataclass
class CodeGraph:
    graph: nx.DiGraph
    files: list[ParsedFile]
    stats: BuildStats


def _external_id(module: str, language: str) -> str:
    prefix = "py" if language == "python" else "npm"
    # `react-dom/client` and `os.path` both belong to their top-level package.
    root = module.split("/")[0] if prefix == "npm" else module.split(".")[0]
    if prefix == "npm" and module.startswith("@"):
        root = "/".join(module.split("/")[:2])
    return f"{prefix}:{root}"


def build_graph(files: list[ParsedFile]) -> CodeGraph:
    index = RepoIndex(files)
    resolve_imports(files, index)
    targets = import_targets_by_file(files)

    graph = nx.DiGraph()
    stats = BuildStats(files_parsed=len(files))

    for parsed in files:
        if parsed.parse_error:
            stats.files_with_errors += 1
        graph.add_node(
            parsed.path,
            node_kind="file",
            label=parsed.path,
            language=parsed.language,
            line_count=parsed.line_count,
        )
        for symbol in parsed.symbols:
            graph.add_node(
                symbol.node_id,
                node_kind="symbol",
                label=symbol.qualified_name,
                kind=symbol.kind,
                name=symbol.name,
                file=symbol.file,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                parent=symbol.parent,
            )
            stats.symbols += 1
            stats.symbols_by_kind[symbol.kind] = stats.symbols_by_kind.get(symbol.kind, 0) + 1

    # --- imports ---
    for parsed in files:
        for imp in parsed.imports:
            stats.imports_total += 1
            if imp.resolved_file:
                target = imp.resolved_file
                stats.imports_internal += 1
            else:
                target = _external_id(imp.module, parsed.language)
                stats.imports_external += 1
                if target not in graph:
                    graph.add_node(target, node_kind="module", label=imp.module, external=True)
            if target == parsed.path:
                continue  # self-import; nothing to draw
            _add_edge(
                graph,
                parsed.path,
                target,
                kind="imports",
                file=parsed.path,
                line=imp.line,
                detail=imp.module,
                confidence=Confidence.HIGH,
                names=imp.names,
            )

    # --- calls ---
    for parsed in files:
        for call in parsed.calls:
            stats.calls_total += 1
            resolution = resolve_call(call, index, targets)
            if resolution is None:
                stats.calls_unresolved += 1
                continue
            callee, confidence = resolution
            source = call.caller if call.caller and call.caller in graph else parsed.path
            if source == callee.node_id:
                continue  # direct recursion adds no structural information
            stats.calls_resolved += 1
            stats.calls_by_confidence[confidence.value] = (
                stats.calls_by_confidence.get(confidence.value, 0) + 1
            )
            _add_edge(
                graph,
                source,
                callee.node_id,
                kind="calls",
                file=parsed.path,
                line=call.line,
                detail=call.callee_text,
                confidence=confidence,
            )

    stats.edges = graph.number_of_edges()
    stats.call_sites = sum(len(d["sites"]) for _, _, d in graph.edges(data=True))
    return CodeGraph(graph=graph, files=files, stats=stats)


def _add_edge(graph: nx.DiGraph, src: str, dst: str, **attrs) -> None:
    """Add an edge, or record another occurrence of an existing one.

    Every occurrence is appended to the edge's `sites` list, so no citation is
    lost when the same relationship appears at many lines. `weight` is the
    number of sites, and the edge's confidence is the best of them.
    """
    confidence: Confidence = attrs.pop("confidence")
    site = {
        "file": attrs["file"],
        "line": attrs["line"],
        "detail": attrs.get("detail"),
        "confidence": confidence.value,
    }

    existing = graph.get_edge_data(src, dst) if graph.has_edge(src, dst) else None
    if existing is not None and existing.get("kind") == attrs["kind"]:
        existing["sites"].append(site)
        existing["weight"] = len(existing["sites"])
        if confidence.rank > Confidence(existing["confidence"]).rank:
            # Surface the strongest evidence; the per-site values keep the rest.
            existing["confidence"] = confidence.value
        return

    graph.add_edge(src, dst, weight=1, confidence=confidence.value, sites=[site], **attrs)


def graph_to_dict(code_graph: CodeGraph, repo: dict | None = None) -> dict:
    """Serialize to a JSON-safe node/edge document."""
    graph = code_graph.graph
    return {
        "repo": repo or {},
        "stats": {
            "files_parsed": code_graph.stats.files_parsed,
            "symbols": code_graph.stats.symbols,
            "edges": code_graph.stats.edges,
            "nodes": graph.number_of_nodes(),
        },
        "nodes": [{"id": node_id, **attrs} for node_id, attrs in graph.nodes(data=True)],
        "edges": [{"source": u, "target": v, **attrs} for u, v, attrs in graph.edges(data=True)],
    }
