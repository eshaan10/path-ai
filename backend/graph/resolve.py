"""Resolve import specifiers and call sites to concrete repo files/symbols.

Resolution without type information is inherently uncertain, so every call
resolution carries a `Confidence`. The rule that does most of the work is
lexical visibility: a bare `foo()` is a *name lookup*, so it can only reach a
definition declared at module level or in an enclosing scope of the call site.
A dotted `obj.foo()` is *member access*, which lexical scope says nothing
about — those are resolved by name but never rated higher than MEDIUM, because
the receiver's type is unknown.
"""

from __future__ import annotations

import posixpath
from collections import defaultdict
from enum import Enum
from typing import NamedTuple

from backend.graph.models import CallSite, Import, ParsedFile, Symbol

_PY_CANDIDATES = ("{base}.py", "{base}/__init__.py", "{base}.pyi")
_JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
# Common `@/...` path-alias roots. Checked in order.
_ALIAS_ROOTS = ("", "src/", "app/", "lib/")

# Receivers that name the current instance, so `self.foo()` / `this.foo()` is a
# lookup within the enclosing class rather than an unknown object.
_SELF_RECEIVERS = frozenset({"self", "this", "cls"})

_CALLABLE_KINDS = frozenset({"function", "class", "method"})


class Confidence(str, Enum):
    """How much the resolver trusts a call edge."""

    HIGH = "high"  # a unique, lexically visible definition
    MEDIUM = "medium"  # unique by name, but receiver type or scope unverified
    LOW = "low"  # name matched only by falling back past scope, or ambiguous

    @property
    def rank(self) -> int:
        return {"low": 0, "medium": 1, "high": 2}[self.value]


class Resolution(NamedTuple):
    symbol: Symbol
    confidence: Confidence


class RepoIndex:
    """Lookup tables over every parsed file in a repo."""

    def __init__(self, files: list[ParsedFile]) -> None:
        self.files = {f.path: f for f in files}
        self.paths = set(self.files)

        # file -> {symbol name -> [Symbol]}, top-level definitions first.
        self.symbols_by_file: dict[str, dict[str, list[Symbol]]] = defaultdict(
            lambda: defaultdict(list)
        )
        # bare name -> [Symbol], repo-wide.
        self.symbols_by_name: dict[str, list[Symbol]] = defaultdict(list)

        # Maps every trailing fragment of every file path to the files that end
        # with it: "backend/marketedge/db/models.py" registers itself plus
        # "marketedge/db/models.py", "db/models.py", and "models.py". Import
        # resolution then works for any source root — src/, backend/, a
        # monorepo package dir — instead of the two prefixes we used to guess.
        self.paths_by_suffix: dict[str, list[str]] = defaultdict(list)
        for path in self.paths:
            segments = path.split("/")
            for start in range(len(segments)):
                self.paths_by_suffix["/".join(segments[start:])].append(path)
        for candidates in self.paths_by_suffix.values():
            # Shallowest path wins when a suffix is ambiguous — that is the one
            # nearest a source root, and so the likelier import target.
            candidates.sort(key=lambda p: (p.count("/"), len(p)))

        for parsed in files:
            for symbol in parsed.symbols:
                bucket = self.symbols_by_file[parsed.path][symbol.name]
                # A top-level `foo` outranks a nested/shadowing `foo`.
                bucket.insert(0, symbol) if symbol.parent is None else bucket.append(symbol)
                self.symbols_by_name[symbol.name].append(symbol)

    def in_file(self, file: str, name: str) -> list[Symbol]:
        return self.symbols_by_file.get(file, {}).get(name, [])

    def match_suffix(self, relative: str) -> str | None:
        """First in-repo file whose path ends with `relative`."""
        candidates = self.paths_by_suffix.get(relative)
        return candidates[0] if candidates else None


# --- import resolution -------------------------------------------------------


def _resolve_python(imp: Import, index: RepoIndex) -> str | None:
    module = imp.module

    if imp.is_relative:
        dots = len(module) - len(module.lstrip("."))
        tail = module[dots:]
        # One dot means "this package", i.e. the directory holding the file.
        base_dir = posixpath.dirname(imp.file)
        for _ in range(dots - 1):
            base_dir = posixpath.dirname(base_dir)
        parts = [p for p in (base_dir, *tail.split(".")) if p]
        bases = ["/".join(parts)]
    else:
        rel = module.replace(".", "/")
        bases = [rel, f"src/{rel}"]

    for base in bases:
        for template in _PY_CANDIDATES:
            candidate = posixpath.normpath(template.format(base=base))
            if candidate in index.paths:
                return candidate

    # Nothing matched from the repo root. The package root may be nested
    # (backend/, services/api/, a monorepo package), so match on path suffix.
    if not imp.is_relative:
        rel = module.replace(".", "/")
        for template in _PY_CANDIDATES:
            hit = index.match_suffix(posixpath.normpath(template.format(base=rel)))
            if hit:
                return hit
    return None


def _js_candidates(base: str) -> list[str]:
    out = [base] if posixpath.splitext(base)[1] else []
    out += [f"{base}{ext}" for ext in _JS_EXTS]
    out += [f"{base}/index{ext}" for ext in _JS_EXTS]
    # `./foo.js` in TS source frequently means `./foo.ts`.
    stem, ext = posixpath.splitext(base)
    if ext in _JS_EXTS:
        out += [f"{stem}{e}" for e in _JS_EXTS]
    return out


def _resolve_js(imp: Import, index: RepoIndex) -> str | None:
    module = imp.module

    if module.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(imp.file), module))
        bases = [base]
    elif module.startswith("@/") or module.startswith("~/"):
        tail = module[2:]
        bases = [f"{root}{tail}" for root in _ALIAS_ROOTS]
    else:
        # Bare specifier: an npm package, unless the repo happens to have a
        # matching path (some repos use baseUrl-rooted imports).
        bases = [f"{root}{module}" for root in _ALIAS_ROOTS]

    for base in bases:
        for candidate in _js_candidates(posixpath.normpath(base)):
            if candidate in index.paths:
                return candidate

    # Bare/aliased specifier under a nested source root.
    if not module.startswith("."):
        tail = module[2:] if module.startswith(("@/", "~/")) else module
        for candidate in _js_candidates(posixpath.normpath(tail)):
            hit = index.match_suffix(candidate)
            if hit:
                return hit
    return None


def resolve_imports(files: list[ParsedFile], index: RepoIndex) -> None:
    """Fill in `Import.resolved_file` in place for in-repo targets."""
    for parsed in files:
        resolver = _resolve_python if parsed.language == "python" else _resolve_js
        for imp in parsed.imports:
            imp.resolved_file = resolver(imp, index)


def import_targets_by_file(files: list[ParsedFile]) -> dict[str, list[str]]:
    """file -> in-repo files it imports (one hop only)."""
    targets: dict[str, list[str]] = defaultdict(list)
    for parsed in files:
        for imp in parsed.imports:
            if imp.resolved_file and imp.resolved_file != parsed.path:
                targets[parsed.path].append(imp.resolved_file)
    return targets


# --- call resolution ---------------------------------------------------------


def _visible_in_scope(symbol: Symbol, scope: tuple[str, ...]) -> bool:
    """Can a bare name at `scope` legally reach `symbol`?

    Yes if the definition is at module level, or nested directly inside one of
    the call site's enclosing scopes. A function nested inside some *other*
    function is invisible no matter how well the name matches — that is the
    ReturnTrack `sendReminder`/`emailFor` case.
    """
    return symbol.parent is None or symbol.parent in scope


def _innermost(symbols: list[Symbol], scope: tuple[str, ...]) -> Symbol:
    """Pick the definition from the deepest enclosing scope (shadowing wins)."""
    return max(symbols, key=lambda s: scope.index(s.parent) + 1 if s.parent in scope else 0)


def _resolve_bare_call(call: CallSite, index: RepoIndex, targets: dict[str, list[str]]):
    """`foo()` — a name lookup, so lexical scope is authoritative."""
    name = call.callee_name
    local = [s for s in index.in_file(call.file, name) if s.kind in {"function", "class"}]

    visible = [s for s in local if _visible_in_scope(s, call.scope)]
    if len(visible) == 1:
        return Resolution(visible[0], Confidence.HIGH)
    if len(visible) > 1:
        # Legal shadowing: the innermost binding wins, but flag the ambiguity.
        return Resolution(_innermost(visible, call.scope), Confidence.LOW)

    # Only module-level definitions can be imported.
    imported = [
        s
        for target in targets.get(call.file, ())
        for s in index.in_file(target, name)
        if s.parent is None and s.kind in {"function", "class"}
    ]
    if len(imported) == 1:
        return Resolution(imported[0], Confidence.HIGH)
    if len(imported) > 1:
        return Resolution(imported[0], Confidence.LOW)

    # Not imported anywhere, but the repo defines exactly one top-level symbol
    # with this name. Likely right; the import edge just wasn't captured.
    repo_wide = [
        s for s in index.symbols_by_name.get(name, []) if s.parent is None and s.kind != "method"
    ]
    if len({s.node_id for s in repo_wide}) == 1:
        return Resolution(repo_wide[0], Confidence.MEDIUM)

    # Last resort: the name matches a definition that is NOT lexically visible.
    # Two shapes show up constantly and are usually right at runtime even
    # though scope cannot prove it:
    #   - a callback parameter shadowing a nested function (ReturnTrack's
    #     `emailFor`, passed into `sendReminder`),
    #   - a module whose export is a function built inside a factory (ky's
    #     `ky()`, returned by `createInstance`).
    # Keeping them preserves recall; LOW records that scope did not justify it.
    if local:
        return Resolution(local[0], Confidence.LOW)

    nested_export = [
        s
        for target in targets.get(call.file, ())
        for s in index.in_file(target, name)
        if s.kind in {"function", "class"}
    ]
    if nested_export:
        return Resolution(nested_export[0], Confidence.LOW)
    return None


def _resolve_member_call(call: CallSite, index: RepoIndex, targets: dict[str, list[str]]):
    """`obj.foo()` — member access, so the receiver's type decides the target."""
    name = call.callee_name
    methodish = {"method", "class"}

    # `self.foo()` / `this.foo()` names the enclosing class, which we do know.
    if call.receiver in _SELF_RECEIVERS:
        own = [
            s
            for s in index.in_file(call.file, name)
            if s.kind == "method" and s.parent in call.scope
        ]
        if len(own) == 1:
            return Resolution(own[0], Confidence.HIGH)
        if len(own) > 1:
            return Resolution(own[0], Confidence.LOW)

    local = [s for s in index.in_file(call.file, name) if s.kind in methodish]
    if len(local) == 1:
        return Resolution(local[0], Confidence.MEDIUM)
    if len(local) > 1:
        return Resolution(local[0], Confidence.LOW)

    imported = [
        s
        for target in targets.get(call.file, ())
        for s in index.in_file(target, name)
        if s.kind in methodish
    ]
    if len(imported) == 1:
        return Resolution(imported[0], Confidence.MEDIUM)
    if len(imported) > 1:
        return Resolution(imported[0], Confidence.LOW)

    return None


def resolve_call(
    call: CallSite, index: RepoIndex, import_targets: dict[str, list[str]]
) -> Resolution | None:
    """Best-effort mapping from a call site to the symbol it invokes."""
    if not call.callee_name:
        return None
    if call.is_member_access:
        return _resolve_member_call(call, index, import_targets)
    return _resolve_bare_call(call, index, import_targets)
