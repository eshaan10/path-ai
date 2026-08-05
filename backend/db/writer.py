"""Write a parsed CodeGraph into Postgres, and read it back out."""

from __future__ import annotations

from dataclasses import asdict

import logging

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from backend.db.models import CallSite, Chunk, Edge, File, Repo, Symbol
from backend.graph.builder import CodeGraph
from backend.ingest.clone import ClonedRepo

log = logging.getLogger(__name__)


def persist_graph(
    session: Session,
    cloned: ClonedRepo,
    code_graph: CodeGraph,
    sources: dict[str, str] | None = None,
) -> Repo:
    """Persist `code_graph` as a new repo snapshot.

    Re-ingesting the same (url, commit) replaces the previous snapshot rather
    than accumulating duplicates — the cascade on repos does the cleanup.
    """
    # Embeddings belong to the snapshot they were built from, so replacing a
    # snapshot discards them. Say so loudly — silently losing an embedded index
    # looks like the retrieval endpoint spontaneously breaking.
    stale_chunks = session.scalar(
        select(func.count(Chunk.id))
        .select_from(Chunk)
        .join(Repo, Repo.id == Chunk.repo_id)
        .where(Repo.url == cloned.url, Repo.commit_sha == cloned.commit_sha)
    )
    if stale_chunks:
        log.warning(
            "re-ingesting %s discards %d existing chunk embeddings; "
            "pass embed=True to rebuild them",
            cloned.full_name,
            stale_chunks,
        )

    session.execute(
        delete(Repo).where(Repo.url == cloned.url, Repo.commit_sha == cloned.commit_sha)
    )
    session.flush()

    stats = code_graph.stats
    repo = Repo(
        url=cloned.url,
        owner=cloned.owner,
        name=cloned.name,
        commit_sha=cloned.commit_sha,
        status="ingested",
        stats=asdict(stats),
    )
    session.add(repo)
    session.flush()  # assign repo.id

    # --- files ---
    file_ids: dict[str, int] = {}
    for parsed in code_graph.files:
        row = File(
            repo_id=repo.id,
            path=parsed.path,
            language=parsed.language,
            line_count=parsed.line_count,
            size_bytes=parsed.size_bytes,
            parse_error=parsed.parse_error,
            content=(sources or {}).get(parsed.path),
        )
        session.add(row)
        session.flush()
        file_ids[parsed.path] = row.id

    # --- symbols ---
    graph = code_graph.graph
    symbol_ids: dict[str, int] = {}
    symbol_rows: list[Symbol] = []
    for node_id, attrs in graph.nodes(data=True):
        if attrs.get("node_kind") != "symbol":
            continue
        symbol_rows.append(
            Symbol(
                repo_id=repo.id,
                file_id=file_ids[attrs["file"]],
                name=attrs["name"],
                qualified_name=attrs["label"],
                node_id=node_id,
                kind=attrs["kind"],
                start_line=attrs["start_line"],
                end_line=attrs["end_line"],
                parent=attrs.get("parent"),
            )
        )
    session.add_all(symbol_rows)
    session.flush()
    symbol_ids = {row.node_id: row.id for row in symbol_rows}

    # --- edges, with every call site preserved ---
    edge_rows = []
    for src, dst, attrs in graph.edges(data=True):
        src_kind = graph.nodes[src].get("node_kind", "file")
        dst_kind = graph.nodes[dst].get("node_kind", "file")
        edge_rows.append(
            Edge(
                repo_id=repo.id,
                kind=attrs["kind"],
                src_kind=src_kind,
                src_node_id=src,
                dst_kind=dst_kind,
                dst_node_id=dst,
                src_symbol_id=symbol_ids.get(src),
                dst_symbol_id=symbol_ids.get(dst),
                file_path=attrs.get("file"),
                line=attrs.get("line"),
                detail=attrs.get("detail"),
                weight=attrs.get("weight", 1),
                confidence=attrs.get("confidence", "high"),
                sites=[
                    CallSite(
                        repo_id=repo.id,
                        file_path=site["file"],
                        line=site["line"],
                        detail=site.get("detail"),
                        confidence=site.get("confidence", "high"),
                    )
                    for site in attrs.get("sites", [])
                ],
            )
        )
    session.add_all(edge_rows)
    session.flush()

    return repo


def load_graph(session: Session, repo_id: int, include_call_sites: bool = True) -> dict | None:
    """Read a persisted graph back as a JSON-safe node/edge document."""
    repo = session.get(Repo, repo_id)
    if repo is None:
        return None

    files = session.scalars(select(File).where(File.repo_id == repo_id).order_by(File.path)).all()
    symbols = session.scalars(
        select(Symbol).where(Symbol.repo_id == repo_id).order_by(Symbol.node_id)
    ).all()
    edge_query = select(Edge).where(Edge.repo_id == repo_id).order_by(Edge.id)
    if include_call_sites:
        edge_query = edge_query.options(selectinload(Edge.sites))
    edges = session.scalars(edge_query).all()

    nodes = [
        {
            "id": f.path,
            "node_kind": "file",
            "label": f.path,
            "language": f.language,
            "line_count": f.line_count,
        }
        for f in files
    ]
    nodes += [
        {
            "id": s.node_id,
            "node_kind": "symbol",
            "label": s.qualified_name,
            "name": s.name,
            "kind": s.kind,
            "file": s.file.path,
            "start_line": s.start_line,
            "end_line": s.end_line,
            "parent": s.parent,
        }
        for s in symbols
    ]
    # External module nodes only exist as edge endpoints, so recover them here.
    known = {n["id"] for n in nodes}
    for e in edges:
        if e.dst_kind == "module" and e.dst_node_id not in known:
            known.add(e.dst_node_id)
            nodes.append({"id": e.dst_node_id, "node_kind": "module", "label": e.dst_node_id, "external": True})

    return {
        "repo": {
            "id": repo.id,
            "url": repo.url,
            "owner": repo.owner,
            "name": repo.name,
            "commit_sha": repo.commit_sha,
            "status": repo.status,
            "ingested_at": repo.ingested_at.isoformat() if repo.ingested_at else None,
        },
        "stats": repo.stats or {},
        "nodes": nodes,
        "edges": [_edge_to_dict(e, include_call_sites) for e in edges],
    }


def _pagerank(
    node_ids: list[str],
    outgoing: dict[str, list[tuple[str, float]]],
    damping: float = 0.85,
    iterations: int = 60,
    tolerance: float = 1e-9,
) -> dict[str, float]:
    """Weighted PageRank by power iteration.

    Hand-rolled rather than networkx's, which requires scipy — a large
    dependency for one twenty-line loop. Dangling nodes (no outgoing edges)
    redistribute their mass uniformly, which is the standard treatment and
    matters here because leaf functions are common in a call graph.
    """
    count = len(node_ids)
    if count == 0:
        return {}

    rank = {node: 1.0 / count for node in node_ids}
    out_weight = {
        node: sum(w for _, w in targets) for node, targets in outgoing.items()
    }
    dangling = [n for n in node_ids if out_weight.get(n, 0.0) <= 0]
    base = (1.0 - damping) / count

    for _ in range(iterations):
        nxt = dict.fromkeys(node_ids, base)
        # Dangling mass is spread evenly rather than lost, so ranks sum to 1.
        leaked = damping * sum(rank[n] for n in dangling) / count
        if leaked:
            for node in node_ids:
                nxt[node] += leaked
        for node, targets in outgoing.items():
            total = out_weight.get(node, 0.0)
            if total <= 0:
                continue
            share = damping * rank[node] / total
            for target, weight in targets:
                nxt[target] += share * weight
        delta = sum(abs(nxt[n] - rank[n]) for n in node_ids)
        rank = nxt
        if delta < tolerance:
            break
    return rank


def compute_centrality(nodes: list[dict], edges: list[dict]) -> None:
    """Annotate nodes in place with degree and PageRank centrality.

    Elevation in the 3D view maps to `centrality`, so this is what decides how
    the topography reads. PageRank is used rather than raw degree because a
    symbol called once by something important outranks one called five times by
    leaves — which is the structural signal a reader actually wants.

    Cheap enough to do per request (a few hundred nodes), and keeping it out of
    the ingest path means the scoring can change without a re-ingest.
    """
    ids = [n["id"] for n in nodes]
    id_set = set(ids)

    outgoing: dict[str, list[tuple[str, float]]] = {}
    in_degree = dict.fromkeys(ids, 0)
    out_degree = dict.fromkeys(ids, 0)

    for edge in edges:
        src, dst = edge["source"], edge["target"]
        if src not in id_set or dst not in id_set:
            continue
        weight = float(edge.get("weight") or 1)
        outgoing.setdefault(src, []).append((dst, weight))
        out_degree[src] += 1
        in_degree[dst] += 1

    ranks = _pagerank(ids, outgoing)
    if not ranks:
        return

    values = list(ranks.values())
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0

    for node in nodes:
        raw = ranks.get(node["id"], lo)
        node["in_degree"] = in_degree.get(node["id"], 0)
        node["out_degree"] = out_degree.get(node["id"], 0)
        node["pagerank"] = round(raw, 8)
        # Normalized 0-1, then gamma-corrected: raw PageRank is heavily
        # long-tailed, so without this nearly every node sits on the floor.
        node["centrality"] = round(((raw - lo) / span) ** 0.45, 4)


def _edge_to_dict(edge: Edge, include_call_sites: bool) -> dict:
    payload = {
        "source": edge.src_node_id,
        "target": edge.dst_node_id,
        "kind": edge.kind,
        "source_kind": edge.src_kind,
        "target_kind": edge.dst_kind,
        "file": edge.file_path,
        "line": edge.line,
        "detail": edge.detail,
        "weight": edge.weight,
        "confidence": edge.confidence,
    }
    if include_call_sites:
        payload["call_sites"] = [
            {
                "file": s.file_path,
                "line": s.line,
                "detail": s.detail,
                "confidence": s.confidence,
            }
            for s in edge.sites
        ]
    return payload
