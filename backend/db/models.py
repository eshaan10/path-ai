"""SQLAlchemy models for the Path AI code graph."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.config import settings

# Fixed at table-creation time: changing it requires a migration and a re-embed.
EMBEDDING_DIM = settings.embedding_dimension


class Base(DeclarativeBase):
    pass


class Repo(Base):
    __tablename__ = "repos"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    owner: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    stats: Mapped[dict | None] = mapped_column(JSONB)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    files: Mapped[list["File"]] = relationship(
        back_populates="repo", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (
        # One row per (repo, commit). Re-ingesting the same commit replaces it.
        UniqueConstraint("url", "commit_sha", name="uq_repos_url_commit"),
    )


class File(Base):
    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(
        ForeignKey("repos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    parse_error: Mapped[bool] = mapped_column(nullable=False, default=False)
    # Full file text, so a citation can show real source for ANY line — call
    # sites included — instead of only the spans that became chunks.
    content: Mapped[str | None] = mapped_column(Text)

    repo: Mapped[Repo] = relationship(back_populates="files")
    symbols: Mapped[list["Symbol"]] = relationship(
        back_populates="file", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (UniqueConstraint("repo_id", "path", name="uq_files_repo_path"),)


class Symbol(Base):
    """A function, method, or class definition, with its citation range."""

    __tablename__ = "symbols"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(
        ForeignKey("repos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_id: Mapped[int] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    qualified_name: Mapped[str] = mapped_column(Text, nullable=False)
    # Stable graph identity: "path/to/file.py::Class.method".
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # function|method|class
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    parent: Mapped[str | None] = mapped_column(Text)

    file: Mapped[File] = relationship(back_populates="symbols")

    __table_args__ = (
        UniqueConstraint("repo_id", "node_id", name="uq_symbols_repo_node"),
        Index("ix_symbols_repo_name", "repo_id", "name"),
    )


class Edge(Base):
    """A directed relationship between two graph nodes.

    Endpoints are polymorphic (`file`, `symbol`, or external `module`), so they
    are stored as graph node ids rather than foreign keys. `src_symbol_id` /
    `dst_symbol_id` are populated when an endpoint is a symbol, which is what
    makes symbol-level traversal joinable in SQL.
    """

    __tablename__ = "edges"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(
        ForeignKey("repos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # calls|imports

    src_kind: Mapped[str] = mapped_column(String(16), nullable=False)  # file|symbol|module
    src_node_id: Mapped[str] = mapped_column(Text, nullable=False)
    dst_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    dst_node_id: Mapped[str] = mapped_column(Text, nullable=False)

    src_symbol_id: Mapped[int | None] = mapped_column(
        ForeignKey("symbols.id", ondelete="CASCADE"), index=True
    )
    dst_symbol_id: Mapped[int | None] = mapped_column(
        ForeignKey("symbols.id", ondelete="CASCADE"), index=True
    )

    # First occurrence, kept for convenience; `sites` holds all of them.
    file_path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[str | None] = mapped_column(Text)  # raw callee text / module specifier
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Best confidence across this edge's sites: high | medium | low.
    confidence: Mapped[str] = mapped_column(String(16), nullable=False, default="high")

    sites: Mapped[list["CallSite"]] = relationship(
        back_populates="edge",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CallSite.line",
    )

    __table_args__ = (
        UniqueConstraint("repo_id", "src_node_id", "dst_node_id", "kind", name="uq_edges_triple"),
        Index("ix_edges_repo_kind", "repo_id", "kind"),
    )


class Chunk(Base):
    """An embeddable slice of code plus its vector.

    One row per symbol (or per part, for symbols too large to embed whole).
    `node_id` links back to the graph, which is what lets retrieval walk from a
    vector hit to its callers and callees.
    """

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(
        ForeignKey("repos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_id: Mapped[int | None] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), index=True
    )
    symbol_id: Mapped[int | None] = mapped_column(
        ForeignKey("symbols.id", ondelete="CASCADE"), index=True
    )

    node_id: Mapped[str] = mapped_column(Text, nullable=False)  # graph node this came from
    chunk_id: Mapped[str] = mapped_column(Text, nullable=False)  # node_id + part suffix
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str | None] = mapped_column(Text)
    doc: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text, nullable=False)  # exact text embedded
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    part_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    part_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    embedding_model: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)

    __table_args__ = (
        UniqueConstraint("repo_id", "chunk_id", name="uq_chunks_repo_chunk"),
        Index("ix_chunks_repo_node", "repo_id", "node_id"),
    )


class CallSite(Base):
    """One concrete `file:line` where an edge's relationship is written.

    An edge collapses every occurrence of the same relationship, so this is
    what preserves the full citation list — e.g. seven separate `GET(...)`
    calls in a test file are one edge but seven rows here.
    """

    __tablename__ = "call_sites"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(
        ForeignKey("repos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    edge_id: Mapped[int] = mapped_column(
        ForeignKey("edges.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(16), nullable=False, default="high")

    edge: Mapped[Edge] = relationship(back_populates="sites")

    # Deliberately no uniqueness on (edge, file, line): one line can legitimately
    # hold two calls to the same target, e.g. `foo(foo(x))`.
    __table_args__ = (Index("ix_call_sites_edge_line", "edge_id", "line"),)
