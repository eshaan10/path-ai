"""Walk a cloned repo and select the source files worth parsing."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from backend.config import settings

# Directories we never descend into.
SKIP_DIRS = frozenset(
    {
        ".git", ".hg", ".svn",
        "node_modules", "bower_components", "vendor",
        ".venv", "venv", "env", "__pycache__", ".mypy_cache", ".pytest_cache",
        ".ruff_cache", ".tox", ".eggs", "site-packages",
        "dist", "build", "out", "target", ".next", ".nuxt", ".output",
        "coverage", ".coverage", ".turbo", ".cache", ".parcel-cache",
        ".idea", ".vscode", ".gradle", ".terraform",
    }
)

# Extension -> language name used by the parser layer.
LANGUAGE_BY_EXTENSION = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
}

# Generated / bundled files that are technically source but carry no design signal.
SKIP_SUFFIXES = (".min.js", ".bundle.js", ".d.ts", ".min.mjs")


@dataclass(frozen=True)
class SourceFile:
    """A file selected for parsing."""

    path: Path  # absolute path on disk
    relpath: str  # POSIX path relative to the repo root
    language: str
    size_bytes: int

    def read_text(self) -> str:
        return self.path.read_text(encoding="utf-8", errors="replace")


def language_for(relpath: str) -> str | None:
    return LANGUAGE_BY_EXTENSION.get(Path(relpath).suffix.lower())


def _is_skipped_file(name: str) -> bool:
    lowered = name.lower()
    return lowered.startswith(".") or lowered.endswith(SKIP_SUFFIXES)


def walk_source_files(root: Path, max_files: int | None = None) -> Iterator[SourceFile]:
    """Yield parseable source files under `root`, skipping vendor/build noise.

    Files larger than `settings.max_file_bytes` are skipped: they are almost
    always generated, and tree-sitter on a multi-megabyte file is wasted work.
    """
    root = Path(root).resolve()
    limit = settings.max_files if max_files is None else max_files
    yielded = 0

    for dirpath, dirnames, filenames in os.walk(root):
        # Prune in place so os.walk never descends into them.
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))

        for filename in sorted(filenames):
            if _is_skipped_file(filename):
                continue
            language = LANGUAGE_BY_EXTENSION.get(Path(filename).suffix.lower())
            if language is None:
                continue

            path = Path(dirpath) / filename
            if path.is_symlink() or not path.is_file():
                continue
            size = path.stat().st_size
            if size == 0 or size > settings.max_file_bytes:
                continue

            yield SourceFile(
                path=path,
                relpath=path.relative_to(root).as_posix(),
                language=language,
                size_bytes=size,
            )
            yielded += 1
            if yielded >= limit:
                return
