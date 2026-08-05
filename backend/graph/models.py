"""Plain data structures produced by parsing, before anything touches the DB."""

from __future__ import annotations

from dataclasses import dataclass, field

SymbolKind = str  # "function" | "method" | "class"
EdgeKind = str  # "calls" | "imports"


@dataclass
class Symbol:
    """A function, method, or class definition."""

    name: str
    kind: SymbolKind
    file: str  # repo-relative POSIX path
    start_line: int  # 1-indexed, inclusive
    end_line: int  # 1-indexed, inclusive
    parent: str | None = None  # enclosing class/function name, for methods & nested defs
    # Set only when a file declares two symbols with the same qualified name
    # (overloads, branch-guarded defs, repeated anonymous arrows). Keeps
    # `node_id` unique so no symbol is silently collapsed in the graph or DB.
    disambiguator: int | None = None

    @property
    def qualified_name(self) -> str:
        """Name scoped within its file, e.g. `Repo.save`."""
        return f"{self.parent}.{self.name}" if self.parent else self.name

    @property
    def node_id(self) -> str:
        """Unique id within a repo: `path/to/file.py::Repo.save`."""
        suffix = f"@{self.disambiguator}" if self.disambiguator else ""
        return f"{self.file}::{self.qualified_name}{suffix}"


@dataclass
class Import:
    """A single import statement."""

    file: str
    module: str  # raw module text: "os.path", "./utils", "react"
    names: list[str] = field(default_factory=list)  # imported symbol names, [] for bare imports
    line: int = 0
    is_relative: bool = False
    resolved_file: str | None = None  # repo-relative path, if the target is in-repo


@dataclass
class CallSite:
    """A call expression, recorded with the symbol that encloses it."""

    file: str
    caller: str | None  # node_id of the enclosing symbol; None at module top level
    callee_name: str  # last segment, e.g. `save` from `repo.save(...)`
    callee_text: str  # full callee expression text, e.g. `repo.save`
    line: int
    # Qualified names of every enclosing symbol, outermost first. A bare call
    # can only see definitions declared at module level or in one of these
    # scopes — this is what makes resolution lexically honest.
    scope: tuple[str, ...] = ()

    @property
    def is_member_access(self) -> bool:
        """True for `obj.method()`, false for a bare `func()`."""
        return "." in self.callee_text

    @property
    def receiver(self) -> str | None:
        """The `obj` in `obj.method()`; None for a bare call."""
        return self.callee_text.rsplit(".", 1)[0] if self.is_member_access else None


@dataclass
class ParsedFile:
    """Everything extracted from one source file."""

    path: str
    language: str
    line_count: int
    size_bytes: int
    symbols: list[Symbol] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    calls: list[CallSite] = field(default_factory=list)
    parse_error: bool = False
