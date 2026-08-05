"""Build and persist chunk embeddings for an ingested repo."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.db.models import Chunk as ChunkRow
from backend.db.models import File, Repo, Symbol
from backend.embed.chunker import Chunk, chunk_repo
from backend.embed.embedder import Embedder, get_embedder
from backend.graph.models import ParsedFile

log = logging.getLogger(__name__)


@dataclass
class IndexResult:
    repo_id: int
    chunks: int
    model: str
    dimension: int
    symbols_covered: int
    files_covered: int

    def summary(self) -> dict:
        return {
            "repo_id": self.repo_id,
            "chunks": self.chunks,
            "model": self.model,
            "dimension": self.dimension,
            "symbols_covered": self.symbols_covered,
            "files_covered": self.files_covered,
        }


def index_repo(
    session: Session,
    repo_id: int,
    files: list[ParsedFile],
    sources: dict[str, str],
    embedder: Embedder | None = None,
    progress=None,
) -> IndexResult:
    """Chunk, embed, and store every symbol in `repo_id`.

    Re-indexing replaces the repo's chunks wholesale — embeddings are only
    meaningful alongside the graph snapshot they were produced from.
    """
    repo = session.get(Repo, repo_id)
    if repo is None:
        raise ValueError(f"repo {repo_id} not found")

    embedder = embedder or get_embedder()
    chunks = chunk_repo(files, sources, repo_id=repo_id)
    if not chunks:
        return IndexResult(repo_id, 0, embedder.name, embedder.dimension, 0, 0)

    log.info("embedding %d chunks with %s", len(chunks), embedder.name)
    if progress:
        progress(chunks_total=len(chunks), chunks_embedded=0)
    vectors = embedder.embed_documents(
        [c.to_embedding_text() for c in chunks],
        on_progress=(lambda n: progress(chunks_embedded=n)) if progress else None,
    )
    if len(vectors) != len(chunks):
        raise RuntimeError(f"embedder returned {len(vectors)} vectors for {len(chunks)} chunks")

    session.execute(delete(ChunkRow).where(ChunkRow.repo_id == repo_id))
    session.flush()

    file_ids = {
        path: fid
        for path, fid in session.execute(
            select(File.path, File.id).where(File.repo_id == repo_id)
        ).all()
    }
    symbol_ids = {
        node_id: sid
        for node_id, sid in session.execute(
            select(Symbol.node_id, Symbol.id).where(Symbol.repo_id == repo_id)
        ).all()
    }

    rows = [
        ChunkRow(
            repo_id=repo_id,
            file_id=file_ids.get(chunk.file),
            symbol_id=symbol_ids.get(chunk.symbol_node_id) if chunk.symbol_node_id else None,
            node_id=chunk.node_id,
            chunk_id=chunk.chunk_id,
            file_path=chunk.file,
            kind=chunk.kind,
            name=chunk.name,
            signature=chunk.signature,
            doc=chunk.doc,
            content=chunk.to_embedding_text(),
            start_line=chunk.start_line,
            end_line=chunk.end_line,
            part_index=chunk.part_index,
            part_count=chunk.part_count,
            embedding_model=embedder.name,
            embedding=vector,
        )
        for chunk, vector in zip(chunks, vectors)
    ]
    session.add_all(rows)
    session.flush()

    return IndexResult(
        repo_id=repo_id,
        chunks=len(rows),
        model=embedder.name,
        dimension=embedder.dimension,
        symbols_covered=sum(1 for r in rows if r.symbol_id is not None),
        files_covered=len({r.file_path for r in rows}),
    )


def read_sources(files: list[ParsedFile], root) -> dict[str, str]:
    """Read every parsed file's text from a cloned repo directory."""
    from pathlib import Path

    root = Path(root)
    sources: dict[str, str] = {}
    for parsed in files:
        path = root / parsed.path
        try:
            sources[parsed.path] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            log.warning("could not read %s for chunking", parsed.path)
    return sources
