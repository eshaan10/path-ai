"""Turn a parsed repo into embeddable chunks, one per symbol.

Chunking by symbol rather than by fixed window means every chunk is a thing a
person can name — a function, a method, a class — so a retrieval hit is
directly citable as `file:start-end` with no fuzzy offset arithmetic. The graph
already told us exactly where each symbol begins and ends, so we reuse that
rather than re-deriving boundaries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from backend.config import settings
from backend.graph.models import ParsedFile, Symbol

# A comment line immediately above a definition is almost always about it.
_COMMENT_PREFIXES = ("#", "//", "/*", "*", "*/", '"""', "'''")
# Decorators/annotations sit between the comment and the definition.
_ATTACHED_PREFIXES = ("@",)


@dataclass
class Chunk:
    """One embeddable unit of code with its citation."""

    repo_id: int | None
    node_id: str  # symbol node_id, or "path::<file>" for whole-file chunks
    file: str
    start_line: int
    end_line: int
    kind: str  # function | method | class | file
    name: str
    signature: str
    doc: str  # leading comment block or docstring
    source: str
    part_index: int = 0
    part_count: int = 1
    symbol_node_id: str | None = None  # None for file chunks
    metadata: dict = field(default_factory=dict)

    @property
    def chunk_id(self) -> str:
        return f"{self.node_id}#{self.part_index}" if self.part_count > 1 else self.node_id

    def to_embedding_text(self) -> str:
        """The text actually sent to the embedding model.

        The path and symbol name are included deliberately: a question like
        "how does authentication work" often matches directory and identifier
        names long before it matches any function body.
        """
        header = f"File: {self.file}\nSymbol: {self.name} ({self.kind})"
        if self.part_count > 1:
            header += f" [part {self.part_index + 1}/{self.part_count}]"
        header += f"\nLines: {self.start_line}-{self.end_line}"
        parts = [header]
        if self.doc:
            parts.append(self.doc.strip())
        parts.append(self.source)
        return "\n".join(parts)


def _leading_doc(lines: list[str], start_index: int) -> str:
    """Collect the contiguous comment block directly above `start_index`.

    Walks upward past decorators, stops at the first blank line or code line,
    so an unrelated comment further up is never pulled in.
    """
    collected: list[str] = []
    i = start_index - 1
    while i >= 0:
        stripped = lines[i].strip()
        if not stripped:
            break
        if stripped.startswith(_ATTACHED_PREFIXES):
            i -= 1
            continue
        if stripped.startswith(_COMMENT_PREFIXES):
            collected.append(lines[i])
            i -= 1
            continue
        break
    return "\n".join(reversed(collected))


def _python_docstring(body: str) -> str:
    """Extract a leading triple-quoted docstring from a Python definition."""
    match = re.search(r'^\s*(?:"""|\'\'\')(.*?)(?:"""|\'\'\')', body, re.DOTALL | re.MULTILINE)
    return match.group(1).strip() if match else ""


def _signature(source: str) -> str:
    """The definition line(s), up to the opening brace or colon."""
    signature_lines: list[str] = []
    for line in source.splitlines():
        signature_lines.append(line.rstrip())
        if line.rstrip().endswith((":", "{", "=>")) or len(signature_lines) >= 4:
            break
    return "\n".join(signature_lines).strip()


def _split_oversized(chunk: Chunk) -> list[Chunk]:
    """Split a chunk that exceeds the size budget, always on line boundaries.

    Parts overlap by a few lines so a construct spanning the seam is still
    fully present in at least one part.
    """
    if len(chunk.source) <= settings.max_chunk_chars:
        return [chunk]

    lines = chunk.source.splitlines()
    # Aim for parts near the budget, measured in lines rather than characters
    # so we never cut mid-line.
    avg_line = max(1, len(chunk.source) // max(1, len(lines)))
    lines_per_part = max(20, settings.max_chunk_chars // avg_line)
    overlap = min(settings.chunk_overlap_lines, lines_per_part // 4)

    windows: list[tuple[int, int]] = []
    start = 0
    while start < len(lines):
        end = min(len(lines), start + lines_per_part)
        windows.append((start, end))
        if end >= len(lines):
            break
        start = end - overlap

    parts: list[Chunk] = []
    for index, (lo, hi) in enumerate(windows):
        parts.append(
            Chunk(
                repo_id=chunk.repo_id,
                node_id=chunk.node_id,
                file=chunk.file,
                start_line=chunk.start_line + lo,
                end_line=chunk.start_line + hi - 1,
                kind=chunk.kind,
                name=chunk.name,
                signature=chunk.signature,
                doc=chunk.doc if index == 0 else "",
                source="\n".join(lines[lo:hi]),
                part_index=index,
                part_count=len(windows),
                symbol_node_id=chunk.symbol_node_id,
                metadata=dict(chunk.metadata),
            )
        )
    return parts


def chunk_symbol(symbol: Symbol, lines: list[str], repo_id: int | None = None) -> list[Chunk]:
    """Build chunk(s) for one symbol. `lines` is the whole file, 0-indexed."""
    start = max(0, symbol.start_line - 1)
    end = min(len(lines), symbol.end_line)
    source = "\n".join(lines[start:end])
    if not source.strip():
        return []

    doc = _leading_doc(lines, start) or _python_docstring(source)

    chunk = Chunk(
        repo_id=repo_id,
        node_id=symbol.node_id,
        file=symbol.file,
        start_line=symbol.start_line,
        end_line=symbol.end_line,
        kind=symbol.kind,
        name=symbol.qualified_name,
        signature=_signature(source),
        doc=doc,
        source=source,
        symbol_node_id=symbol.node_id,
        metadata={"parent": symbol.parent},
    )
    return _split_oversized(chunk)


def chunk_file(parsed: ParsedFile, text: str, repo_id: int | None = None) -> list[Chunk]:
    """A whole-file chunk, used when a file declares no symbols.

    Config and entry-point files carry real architectural signal but define
    nothing, so without this they would be invisible to retrieval.
    """
    if not text.strip():
        return []
    lines = text.splitlines()
    chunk = Chunk(
        repo_id=repo_id,
        node_id=parsed.path,
        file=parsed.path,
        start_line=1,
        end_line=len(lines),
        kind="file",
        name=Path(parsed.path).name,
        signature="",
        doc=_leading_doc(lines, 0) or "\n".join(lines[:5]),
        source=text,
        symbol_node_id=None,
        metadata={"language": parsed.language},
    )
    return _split_oversized(chunk)


def chunk_repo(files: list[ParsedFile], sources: dict[str, str], repo_id: int | None = None):
    """Chunk every parsed file. `sources` maps repo-relative path -> file text."""
    chunks: list[Chunk] = []
    for parsed in files:
        text = sources.get(parsed.path)
        if text is None:
            continue
        lines = text.splitlines()
        if parsed.symbols:
            for symbol in parsed.symbols:
                chunks.extend(chunk_symbol(symbol, lines, repo_id))
        else:
            chunks.extend(chunk_file(parsed, text, repo_id))
    return chunks
