"""The Phase 1 pipeline: clone -> walk -> parse -> graph -> persist."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from backend.db.writer import persist_graph
from backend.graph.builder import CodeGraph, build_graph
from backend.graph.models import ParsedFile
from backend.graph.parser import parse_file
from backend.ingest.clone import ClonedRepo, cloned_repo
from backend.ingest.walk import walk_source_files

log = logging.getLogger(__name__)


@dataclass
class IngestResult:
    repo_id: int | None
    repo: ClonedRepo
    code_graph: CodeGraph
    index: dict | None = None  # Phase 2 embedding summary, when embedding ran

    def summary(self) -> dict:
        stats = self.code_graph.stats
        return {
            **({"index": self.index} if self.index else {}),
            "repo_id": self.repo_id,
            "repo_url": self.repo.url,
            "commit_sha": self.repo.commit_sha,
            "files_parsed": stats.files_parsed,
            "files_with_parse_errors": stats.files_with_errors,
            "symbols": stats.symbols,
            "symbols_by_kind": stats.symbols_by_kind,
            "edges": stats.edges,
            "imports": {
                "total": stats.imports_total,
                "internal": stats.imports_internal,
                "external": stats.imports_external,
            },
            "calls": {
                "total": stats.calls_total,
                "resolved": stats.calls_resolved,
                "unresolved": stats.calls_unresolved,
                "resolution_rate": round(stats.call_resolution_rate, 3),
                "by_confidence": stats.calls_by_confidence,
            },
            "call_sites": stats.call_sites,
            "nodes": self.code_graph.graph.number_of_nodes(),
        }


def parse_repo_tree(root: Path) -> list[ParsedFile]:
    """Walk and parse every eligible source file under `root`."""
    parsed: list[ParsedFile] = []
    for source_file in walk_source_files(root):
        try:
            parsed.append(parse_file(source_file))
        except Exception:  # a single bad file must not sink the run
            log.exception("failed to parse %s", source_file.relpath)
    return parsed


def _noop_progress(**_fields) -> None:
    pass


def ingest_repo(url: str, session=None, embed: bool = False, progress=None) -> IngestResult:
    """Run the full pipeline. Persists only when a `session` is supplied.

    `embed=True` additionally chunks and embeds the repo (Phase 2). It is opt-in
    because it costs an API round trip per batch.
    """
    progress = progress or _noop_progress
    progress(stage="cloning", message=f"Cloning {url}")

    with cloned_repo(url) as repo:
        log.info("cloned %s at %s", repo.full_name, repo.commit_sha[:8])
        progress(stage="parsing", message="Parsing source files")
        files = parse_repo_tree(repo.path)
        progress(
            stage="graph",
            message="Building the dependency graph",
            files_parsed=len(files),
        )
        code_graph = build_graph(files)
        progress(
            symbols=code_graph.stats.symbols,
            edges=code_graph.stats.edges,
        )
        log.info(
            "parsed %d files -> %d symbols, %d edges",
            code_graph.stats.files_parsed,
            code_graph.stats.symbols,
            code_graph.stats.edges,
        )

        repo_id = None
        index_summary = None
        if session is not None:
            # Read sources before the clone's temp dir is cleaned up. They are
            # stored on `files` so citations can show real source for any line.
            from backend.embed.indexer import index_repo, read_sources

            sources = read_sources(files, repo.path)

            progress(stage="persisting", message="Writing the graph to Postgres")
            row = persist_graph(session, repo, code_graph, sources=sources)
            session.flush()
            repo_id = row.id

            if embed:
                progress(stage="embedding", message="Embedding code chunks")
                index_summary = index_repo(
                    session, repo_id, files, sources, progress=progress
                ).summary()
                log.info("embedded %d chunks", index_summary["chunks"])

        return IngestResult(
            repo_id=repo_id, repo=repo, code_graph=code_graph, index=index_summary
        )
