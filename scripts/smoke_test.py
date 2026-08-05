#!/usr/bin/env python
"""End-to-end Phase 1 check: clone -> parse -> graph -> persist -> read back.

    python scripts/smoke_test.py [repo_url]
"""

from __future__ import annotations

import logging
import sys
from collections import Counter
from pathlib import Path

# Run from anywhere without requiring `pip install -e .`.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.db.session import session_scope  # noqa: E402
from backend.db.writer import load_graph  # noqa: E402
from backend.pipeline import ingest_repo  # noqa: E402

DEFAULT_REPO = "https://github.com/eshaan10/kappasigmairvine"


def _rule(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def main(url: str) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    with session_scope() as session:
        result = ingest_repo(url, session=session)
        repo_id = result.repo_id

    summary = result.summary()
    graph = result.code_graph.graph
    files = result.code_graph.files

    _rule("SUMMARY")
    for key, value in summary.items():
        print(f"  {key:26} {value}")

    _rule("FILES BY LANGUAGE")
    for language, count in Counter(f.language for f in files).most_common():
        print(f"  {language:12} {count:4}  files")

    _rule("TOP FILES BY SYMBOL COUNT")
    by_symbols = sorted(files, key=lambda f: len(f.symbols), reverse=True)[:10]
    for parsed in by_symbols:
        print(f"  {len(parsed.symbols):4} symbols  {parsed.path}")

    _rule("SAMPLE SYMBOLS (with citations)")
    sample = [s for f in by_symbols for s in f.symbols][:15]
    for symbol in sample:
        print(f"  [{symbol.kind:8}] {symbol.qualified_name:32} {symbol.file}:{symbol.start_line}-{symbol.end_line}")

    _rule("SAMPLE 'calls' EDGES")
    calls = [(u, v, d) for u, v, d in graph.edges(data=True) if d["kind"] == "calls"][:15]
    for src, dst, data in calls:
        print(
            f"  [{data['confidence']:6}] {src}  ->  {dst}"
            f"   @ {data['file']}:{data['line']}  (x{data.get('weight', 1)})"
        )
    if not calls:
        print("  (none)")

    _rule("MULTI-SITE EDGES (citation lists that used to collapse)")
    multi = sorted(
        (d for _, _, d in graph.edges(data=True) if len(d["sites"]) > 1),
        key=lambda d: -len(d["sites"]),
    )[:5]
    for data in multi:
        lines = ", ".join(str(s["line"]) for s in data["sites"])
        print(f"  x{len(data['sites']):<3} {data['detail']}  @ {data['file']} lines [{lines}]")
    if not multi:
        print("  (none)")

    _rule("SAMPLE 'imports' EDGES")
    imports = [(u, v, d) for u, v, d in graph.edges(data=True) if d["kind"] == "imports"][:15]
    for src, dst, data in imports:
        print(f"  {src}  ->  {dst}   @ line {data['line']}")

    _rule("MOST-DEPENDED-ON EXTERNAL PACKAGES")
    external = [
        (n, graph.in_degree(n)) for n, a in graph.nodes(data=True) if a.get("node_kind") == "module"
    ]
    for node, degree in sorted(external, key=lambda x: -x[1])[:10]:
        print(f"  {degree:4} importers  {node}")

    _rule("HIGHEST FAN-IN SYMBOLS (most called)")
    called = [
        (n, graph.in_degree(n)) for n, a in graph.nodes(data=True) if a.get("node_kind") == "symbol"
    ]
    for node, degree in sorted(called, key=lambda x: -x[1])[:10]:
        if degree:
            print(f"  {degree:4} callers    {node}")

    # --- verify persistence round-trips ---
    _rule("PERSISTENCE ROUND-TRIP")
    with session_scope() as session:
        document = load_graph(session, repo_id)

    assert document is not None, "graph did not persist"
    db_edges = len(document["edges"])
    db_symbols = sum(1 for n in document["nodes"] if n["node_kind"] == "symbol")
    db_sites = sum(len(e["call_sites"]) for e in document["edges"])

    print(f"  repo_id                      {repo_id}")
    print(f"  symbols in memory / in db    {summary['symbols']} / {db_symbols}")
    print(f"  edges   in memory / in db    {summary['edges']} / {db_edges}")
    print(f"  call sites in memory / in db {summary['call_sites']} / {db_sites}")

    ok = (
        db_symbols == summary["symbols"]
        and db_edges == summary["edges"]
        and db_sites == summary["call_sites"]
    )
    print(f"\n{'PASS' if ok else 'FAIL'}: in-memory graph matches persisted graph")
    print(f"Inspect via:  GET /graph/{repo_id}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_REPO))
