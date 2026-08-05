#!/usr/bin/env python
"""Compare pure vector retrieval against hybrid retrieval, side by side.

    python scripts/retrieval_eval.py <repo-name-substring> ["question" ...]

Both modes share one query embedding, so the only difference between the two
columns is graph expansion — and so a run costs one Voyage request per
question rather than two.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from backend.db.models import Repo  # noqa: E402
from backend.db.session import session_scope  # noqa: E402
from backend.embed.embedder import get_embedder  # noqa: E402
from backend.embed.retriever import retrieve  # noqa: E402

DEFAULT_QUESTIONS = {
    "ReturnTrack": [
        "how does authentication work",
        "how are return and warranty deadlines computed",
        "how does the app send reminder emails to users",
    ],
    "records": [
        "what calls the export function",
        "how does the database connection get opened and closed",
        "how are query results turned into a dataset",
    ],
}


class CachingEmbedder:
    """Wraps an embedder so the same query is only embedded once."""

    def __init__(self, inner):
        self._inner = inner
        self.name = inner.name
        self.dimension = inner.dimension
        self._cache: dict[str, list[float]] = {}

    def embed_documents(self, texts):
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str):
        if text not in self._cache:
            self._cache[text] = self._inner.embed_query(text)
        return self._cache[text]


def _label(result: dict) -> str:
    matched = "+".join(result["matched_by"]) or "graph-only"
    return f"{result['name']} ({result['citation']['file']}:{result['citation']['start_line']}) [{matched}]"


def _print_side_by_side(question: str, vector: dict, hybrid: dict, top: int = 6) -> None:
    print("\n" + "=" * 100)
    print(f"Q: {question}")
    print("=" * 100)

    v_results = vector["results"][:top]
    h_results = hybrid["results"][:top]
    v_nodes = {r["node_id"] for r in vector["results"][:top]}

    print(f"\n{'PURE VECTOR':<48} | HYBRID (vector + graph)")
    print("-" * 48 + "-+-" + "-" * 60)
    for i in range(max(len(v_results), len(h_results))):
        left = right = ""
        if i < len(v_results):
            r = v_results[i]
            left = f"{i+1}. {r['name'][:32]:<32} {r['scores']['vector']:.3f}"
        if i < len(h_results):
            r = h_results[i]
            new = " <-- NEW" if r["node_id"] not in v_nodes else ""
            graph = f" g={r['scores']['graph']:.3f}" if r["scores"]["graph"] else ""
            right = f"{i+1}. {r['name'][:30]:<30} {r['scores']['final']:.3f}{graph}{new}"
        print(f"{left:<48} | {right}")

    gained = [r for r in h_results if r["node_id"] not in v_nodes]
    if gained:
        print("\n  What the graph pulled in that vector search missed:")
        for r in gained:
            c = r["citation"]
            link = r["graph_links"][0] if r["graph_links"] else None
            why = (
                f"{link['relation']} {link['hops']} hop(s) from {link['from'].split('::')[-1]}"
                if link
                else "graph"
            )
            print(f"    - {r['name']}  ({c['file']}:{c['start_line']}-{c['end_line']})")
            print(f"        via {why};  vector rank would have been below top-{top}")
            for site in r["call_sites"][:3]:
                print(f"        cited at {site['file']}:{site['line']}  [{site['confidence']}]")
    else:
        print("\n  (hybrid returned the same set as pure vector)")


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    needle = argv[0] if argv else "ReturnTrack"
    questions = argv[1:] or DEFAULT_QUESTIONS.get(needle, DEFAULT_QUESTIONS["ReturnTrack"])

    embedder = CachingEmbedder(get_embedder())

    with session_scope() as session:
        repo = session.scalars(
            select(Repo).where(Repo.url.ilike(f"%{needle}%")).order_by(Repo.id.desc())
        ).first()
        if repo is None:
            print(f"No ingested repo matching {needle!r}")
            return 1

        print(f"repo: {repo.url}  (id={repo.id})   embedder: {embedder.name}")
        for question in questions:
            vector = retrieve(session, repo.id, question, top_k=8, mode="vector", embedder=embedder)
            hybrid = retrieve(session, repo.id, question, top_k=8, mode="hybrid", embedder=embedder)
            _print_side_by_side(question, vector, hybrid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
