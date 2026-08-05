"""Hybrid retrieval: vector similarity blended with graph adjacency.

Pure vector search answers "which code *reads* like the question". That misses
the code that matters for architecture questions but shares no vocabulary with
it — the caller that wires a helper into a route, the module that imports the
thing you asked about. Those are exactly one or two graph hops from a strong
vector hit.

So the two signals are blended per-chunk rather than concatenated:

    score = vector_similarity + graph_boost * max over seeds(seed_sim * decay^hops)

Every candidate keeps its true vector similarity, so a graph-adjacent chunk
that *also* reads well still ranks above one that only happens to be nearby.
"""

from __future__ import annotations

import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.models import Chunk as ChunkRow
from backend.db.models import Edge, File, Symbol
from backend.embed.embedder import Embedder, get_embedder

log = logging.getLogger(__name__)


@dataclass
class GraphLink:
    """How a chunk was reached from a vector seed."""

    seed_node_id: str
    hops: int
    relation: str  # "calls" | "called_by" | "imports" | "imported_by"
    seed_similarity: float


@dataclass
class RetrievalResult:
    chunk_id: str
    node_id: str
    file: str
    start_line: int
    end_line: int
    kind: str
    name: str
    signature: str | None
    doc: str | None
    vector_score: float
    graph_score: float
    score: float
    sources: list[str] = field(default_factory=list)  # "vector" and/or "graph"
    links: list[GraphLink] = field(default_factory=list)
    citations: list[dict] = field(default_factory=list)

    def to_dict(self, include_content: bool = False, content: str | None = None) -> dict:
        payload = {
            "chunk_id": self.chunk_id,
            "node_id": self.node_id,
            "citation": {
                "file": self.file,
                "start_line": self.start_line,
                "end_line": self.end_line,
            },
            "kind": self.kind,
            "name": self.name,
            "signature": self.signature,
            "doc": self.doc,
            "scores": {
                "final": round(self.score, 4),
                "vector": round(self.vector_score, 4),
                "graph": round(self.graph_score, 4),
            },
            "matched_by": self.sources,
            "graph_links": [
                {
                    "from": link.seed_node_id,
                    "relation": link.relation,
                    "hops": link.hops,
                    "seed_similarity": round(link.seed_similarity, 4),
                }
                for link in self.links
            ],
            "call_sites": self.citations,
        }
        if include_content:
            payload["content"] = content
        return payload


def _vector_search(
    session: Session, repo_id: int, query_vector: list[float], limit: int
) -> list[tuple[ChunkRow, float]]:
    """Top-`limit` chunks by cosine similarity."""
    distance = ChunkRow.embedding.cosine_distance(query_vector).label("distance")
    rows = session.execute(
        select(ChunkRow, distance)
        .where(ChunkRow.repo_id == repo_id)
        .order_by(distance)
        .limit(limit)
    ).all()
    # pgvector returns cosine *distance* in [0, 2]; similarity is 1 - distance.
    return [(row[0], 1.0 - float(row[1])) for row in rows]


def _similarity_for_nodes(
    session: Session, repo_id: int, query_vector: list[float], node_ids: set[str]
) -> dict[str, tuple[ChunkRow, float]]:
    """True similarity for specific nodes, so graph hits are scored honestly."""
    if not node_ids:
        return {}
    distance = ChunkRow.embedding.cosine_distance(query_vector).label("distance")
    rows = session.execute(
        select(ChunkRow, distance).where(
            ChunkRow.repo_id == repo_id, ChunkRow.node_id.in_(node_ids)
        )
    ).all()

    best: dict[str, tuple[ChunkRow, float]] = {}
    for chunk, dist in rows:
        similarity = 1.0 - float(dist)
        # A symbol split into parts contributes its best-matching part.
        if chunk.node_id not in best or similarity > best[chunk.node_id][1]:
            best[chunk.node_id] = (chunk, similarity)
    return best


def _adjacency(session: Session, repo_id: int) -> dict[str, list[tuple[str, str, int]]]:
    """node_id -> [(neighbour, relation, hop_cost)] in both directions.

    Call edges join symbols; import edges join files. To let a symbol reach the
    files that import it, symbols are linked to their containing file at zero
    hop cost — containment is not a step through the architecture, it is just a
    change of granularity.
    """
    edges = session.execute(
        select(Edge.src_node_id, Edge.dst_node_id, Edge.kind).where(Edge.repo_id == repo_id)
    ).all()

    graph: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    for src, dst, kind in edges:
        forward = "calls" if kind == "calls" else "imports"
        backward = "called_by" if kind == "calls" else "imported_by"
        graph[src].append((dst, forward, 1))
        graph[dst].append((src, backward, 1))

    for node_id, file_path in session.execute(
        select(Symbol.node_id, File.path)
        .join(File, File.id == Symbol.file_id)
        .where(Symbol.repo_id == repo_id)
    ).all():
        graph[node_id].append((file_path, "defined_in", 0))
        graph[file_path].append((node_id, "defines", 0))

    return graph


def _expand(
    seeds: list[tuple[str, float]],
    adjacency: dict[str, list[tuple[str, str, int]]],
    max_hops: int,
) -> dict[str, GraphLink]:
    """0-1 BFS out from each seed, keeping the strongest link found per node.

    Zero-cost containment edges are pushed to the front of the queue so nodes
    are always first reached by their cheapest path.
    """
    found: dict[str, GraphLink] = {}
    seed_ids = {node_id for node_id, _ in seeds}

    for seed_id, seed_similarity in seeds:
        visited: set[str] = set()
        queue: deque[tuple[str, int, str]] = deque([(seed_id, 0, "seed")])
        while queue:
            node_id, hops, relation = queue.popleft()
            if node_id in visited or hops > max_hops:
                continue
            visited.add(node_id)

            # A zero-cost hop is a granularity change, not a real relationship,
            # so it never justifies a boost on its own.
            if node_id not in seed_ids and hops > 0 and relation not in {"defines", "defined_in"}:
                # A symbol reached from a symbol via an import edge got there
                # through both files; name it so the provenance is not
                # overstated as a direct symbol-to-symbol relationship.
                effective = relation
                if relation in {"imports", "imported_by"} and "::" in node_id and "::" in seed_id:
                    effective = f"file_{relation}"
                candidate = GraphLink(seed_id, hops, effective, seed_similarity)
                existing = found.get(node_id)
                if existing is None or _link_weight(candidate) > _link_weight(existing):
                    found[node_id] = candidate

            for neighbour, next_relation, cost in adjacency.get(node_id, []):
                if neighbour in visited or hops + cost > max_hops:
                    continue
                step = (neighbour, hops + cost, next_relation if cost else relation)
                queue.appendleft(step) if cost == 0 else queue.append(step)
    return found


# A call edge names two specific symbols. An import edge only says two *files*
# are related, so every symbol in the imported file inherits it — a much
# coarser signal that would otherwise flood the results.
_RELATION_WEIGHT = {
    "calls": 1.0,
    "called_by": 1.0,
    "file_imports": 0.45,
    "file_imported_by": 0.45,
    "imports": 0.7,
    "imported_by": 0.7,
}


def _link_weight(link: GraphLink) -> float:
    relation_weight = _RELATION_WEIGHT.get(link.relation, 0.5)
    return link.seed_similarity * (settings.graph_hop_decay**link.hops) * relation_weight


def _citations_for(
    session: Session, repo_id: int, node_id: str, seed_ids: set[str]
) -> list[dict]:
    """Every call site connecting `node_id` to any seed — Phase 1.5's payoff."""
    if not seed_ids:
        return []
    edges = session.scalars(
        select(Edge).where(
            Edge.repo_id == repo_id,
            Edge.kind == "calls",
            (
                (Edge.src_node_id == node_id) & Edge.dst_node_id.in_(seed_ids)
                | (Edge.dst_node_id == node_id) & Edge.src_node_id.in_(seed_ids)
            ),
        )
    ).all()

    citations: list[dict] = []
    for edge in edges:
        for site in edge.sites:
            citations.append(
                {
                    "file": site.file_path,
                    "line": site.line,
                    "detail": site.detail,
                    "confidence": site.confidence,
                    "edge": f"{edge.src_node_id} -> {edge.dst_node_id}",
                }
            )
    return citations


def retrieve(
    session: Session,
    repo_id: int,
    question: str,
    top_k: int = 10,
    mode: str = "hybrid",
    embedder: Embedder | None = None,
    include_content: bool = False,
) -> dict:
    """Rank chunks for `question`.

    `mode="vector"` disables graph expansion entirely, which is what makes a
    like-for-like comparison against hybrid possible.
    """
    embedder = embedder or get_embedder()
    query_vector = embedder.embed_query(question)

    # Over-fetch so graph expansion has a real candidate pool to work with.
    pool = max(top_k * 3, 30)
    vector_hits = _vector_search(session, repo_id, query_vector, pool)

    results: dict[str, RetrievalResult] = {}
    for chunk, similarity in vector_hits:
        existing = results.get(chunk.node_id)
        if existing is not None and existing.vector_score >= similarity:
            continue
        results[chunk.node_id] = _make_result(chunk, similarity)

    seed_ids: set[str] = set()
    if mode == "hybrid":
        seeds = [
            (chunk.node_id, similarity)
            for chunk, similarity in vector_hits[: settings.graph_seed_count]
        ]
        seed_ids = {node_id for node_id, _ in seeds}
        adjacency = _adjacency(session, repo_id)
        links = _expand(seeds, adjacency, settings.graph_max_hops)

        # Score graph-only candidates with their real similarity, not a guess.
        unknown = {n for n in links if n not in results}
        extra = _similarity_for_nodes(session, repo_id, query_vector, unknown)
        for node_id, (chunk, similarity) in extra.items():
            result = _make_result(chunk, similarity)
            # Reached only through the graph — it never surfaced in vector top-K.
            result.sources = []
            results[node_id] = result

        for node_id, link in links.items():
            result = results.get(node_id)
            if result is None:
                continue  # a file/module node with no chunk of its own
            result.graph_score = _link_weight(link)
            result.links = [link]
            if "graph" not in result.sources:
                result.sources.append("graph")

    for result in results.values():
        result.score = result.vector_score + settings.graph_boost * result.graph_score

    ranked = sorted(results.values(), key=lambda r: -r.score)[:top_k]

    if mode == "hybrid":
        for result in ranked:
            result.citations = _citations_for(session, repo_id, result.node_id, seed_ids)

    contents = {r.chunk_id: r for r in ranked}
    payload_contents: dict[str, str] = {}
    if include_content:
        rows = session.scalars(
            select(ChunkRow).where(
                ChunkRow.repo_id == repo_id, ChunkRow.chunk_id.in_(contents)
            )
        ).all()
        payload_contents = {row.chunk_id: row.content for row in rows}

    return {
        "repo_id": repo_id,
        "question": question,
        "mode": mode,
        "model": embedder.name,
        "weights": {
            "graph_boost": settings.graph_boost,
            "hop_decay": settings.graph_hop_decay,
            "max_hops": settings.graph_max_hops,
        },
        "results": [
            r.to_dict(include_content, payload_contents.get(r.chunk_id)) for r in ranked
        ],
    }


def _make_result(chunk: ChunkRow, similarity: float) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk.chunk_id,
        node_id=chunk.node_id,
        file=chunk.file_path,
        start_line=chunk.start_line,
        end_line=chunk.end_line,
        kind=chunk.kind,
        name=chunk.name,
        signature=chunk.signature,
        doc=chunk.doc,
        vector_score=similarity,
        graph_score=0.0,
        score=similarity,
        sources=["vector"],
    )
