"""Extract symbols, imports, and call sites from source files with tree-sitter.

The two extractors below share one recursive walk. The walk carries a scope
stack so that a `call` node knows which function encloses it, and a nested
`def` knows which class it belongs to.
"""

from __future__ import annotations

from tree_sitter import Node

from backend.graph.languages import JS_FAMILY, get_parser
from backend.graph.models import CallSite, Import, ParsedFile, Symbol
from backend.ingest.walk import SourceFile

# --- Python node types -------------------------------------------------------

_PY_FUNCTION = {"function_definition"}
_PY_CLASS = {"class_definition"}

# --- JS/TS node types --------------------------------------------------------

_JS_FUNCTION = {"function_declaration", "generator_function_declaration"}
_JS_CLASS = {"class_declaration", "class"}
_JS_METHOD = {"method_definition"}
_JS_ARROW_VALUES = {"arrow_function", "function_expression", "function"}

_JS_MODULE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")


def _text(node: Node | None) -> str:
    return "" if node is None else node.text.decode("utf-8", errors="replace")


def _line(node: Node) -> int:
    return node.start_point[0] + 1


def _callee_names(function_node: Node | None) -> tuple[str, str]:
    """Return (short_name, full_text) for the callee of a call expression.

    `repo.save(...)` -> ("save", "repo.save"); `save(...)` -> ("save", "save").
    """
    if function_node is None:
        return "", ""
    full = _text(function_node)
    node_type = function_node.type
    if node_type in {"attribute", "member_expression"}:
        field = "attribute" if node_type == "attribute" else "property"
        short = _text(function_node.child_by_field_name(field))
    elif node_type == "identifier":
        short = full
    else:
        # Computed access, IIFEs, generics, etc. Fall back to the trailing
        # identifier-ish segment so the name is still usable for matching.
        short = full.replace("(", " ").replace(")", " ").split(".")[-1].strip()
    return short or full, full


class _Extractor:
    """Shared state for one file's walk."""

    def __init__(self, path: str, language: str) -> None:
        self.path = path
        self.language = language
        self.symbols: list[Symbol] = []
        self.imports: list[Import] = []
        self.calls: list[CallSite] = []
        # Innermost-last scope stack; the innermost function is the caller.
        self._scope: list[Symbol] = []
        self._seen_qualified: set[str] = set()

    # -- scope helpers --

    def _enclosing_caller(self) -> str | None:
        for symbol in reversed(self._scope):
            if symbol.kind in {"function", "method"}:
                return symbol.node_id
        return None

    def _parent_name(self) -> str | None:
        return self._scope[-1].qualified_name if self._scope else None

    def _scope_chain(self) -> tuple[str, ...]:
        return tuple(symbol.qualified_name for symbol in self._scope)

    def _record_call(self, node: Node, short: str, full: str) -> None:
        self.calls.append(
            CallSite(
                file=self.path,
                caller=self._enclosing_caller(),
                callee_name=short,
                callee_text=full,
                line=_line(node),
                scope=self._scope_chain(),
            )
        )

    def _add_symbol(self, name: str, kind: str, node: Node) -> Symbol:
        symbol = Symbol(
            name=name,
            kind=kind,
            file=self.path,
            start_line=_line(node),
            end_line=node.end_point[0] + 1,
            parent=self._parent_name(),
        )
        # Two definitions can share a qualified name within one file. Tag the
        # later ones with their line so every symbol keeps a distinct node_id.
        if symbol.qualified_name in self._seen_qualified:
            symbol.disambiguator = symbol.start_line
        self._seen_qualified.add(symbol.qualified_name)
        self.symbols.append(symbol)
        return symbol

    def _descend(self, node: Node, symbol: Symbol | None = None) -> None:
        if symbol is not None:
            self._scope.append(symbol)
        try:
            for child in node.children:
                self.visit(child)
        finally:
            if symbol is not None:
                self._scope.pop()

    def visit(self, node: Node) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


class PythonExtractor(_Extractor):
    def visit(self, node: Node) -> None:
        if not node.is_named:
            return

        node_type = node.type

        if node_type in _PY_FUNCTION or node_type in _PY_CLASS:
            name = _text(node.child_by_field_name("name"))
            if not name:
                self._descend(node)
                return
            if node_type in _PY_CLASS:
                kind = "class"
            else:
                # A def directly inside a class body is a method.
                kind = "method" if self._scope and self._scope[-1].kind == "class" else "function"
            symbol = self._add_symbol(name, kind, node)
            self._descend(node, symbol)
            return

        if node_type == "import_statement":
            self._visit_import(node)
            return
        if node_type == "import_from_statement":
            self._visit_import_from(node)
            return

        if node_type == "call":
            short, full = _callee_names(node.child_by_field_name("function"))
            if short:
                self._record_call(node, short, full)
            # Keep walking: arguments may contain further calls.

        self._descend(node)

    def _visit_import(self, node: Node) -> None:
        """`import os`, `import os.path as p`."""
        for child in node.named_children:
            if child.type == "dotted_name":
                module = _text(child)
            elif child.type == "aliased_import":
                module = _text(child.child_by_field_name("name"))
            else:
                continue
            self.imports.append(Import(file=self.path, module=module, line=_line(node)))

    def _visit_import_from(self, node: Node) -> None:
        """`from x.y import a, b`, `from . import c`, `from ..z import d`."""
        module_node = node.child_by_field_name("module_name")
        module = _text(module_node)
        is_relative = bool(module_node) and module_node.type == "relative_import"

        names: list[str] = []
        for child in node.named_children:
            if child is module_node:
                continue
            if child.type == "dotted_name":
                names.append(_text(child))
            elif child.type == "aliased_import":
                names.append(_text(child.child_by_field_name("name")))
            elif child.type == "wildcard_import":
                names.append("*")

        self.imports.append(
            Import(
                file=self.path,
                module=module,
                names=names,
                line=_line(node),
                is_relative=is_relative,
            )
        )


class JsExtractor(_Extractor):
    def visit(self, node: Node) -> None:
        # Anonymous tokens carry no structure, and some of them collide with
        # real node types (the `class` keyword vs. a class expression).
        if not node.is_named:
            return

        node_type = node.type

        if node_type in _JS_FUNCTION or node_type in _JS_CLASS:
            name = _text(node.child_by_field_name("name")) or "(anonymous)"
            kind = "class" if node_type in _JS_CLASS else "function"
            symbol = self._add_symbol(name, kind, node)
            self._descend(node, symbol)
            return

        if node_type in _JS_METHOD:
            name = _text(node.child_by_field_name("name")) or "(anonymous)"
            symbol = self._add_symbol(name, "method", node)
            self._descend(node, symbol)
            return

        if node_type in {"variable_declarator", "public_field_definition"}:
            # `const Foo = () => {}` and `foo = () => {}` are function definitions
            # in every way that matters for a call graph.
            value = node.child_by_field_name("value")
            if value is not None and value.type in _JS_ARROW_VALUES:
                name = _text(node.child_by_field_name("name")) or "(anonymous)"
                in_class = bool(self._scope) and self._scope[-1].kind == "class"
                symbol = self._add_symbol(name, "method" if in_class else "function", node)
                self._descend(node, symbol)
                return

        if node_type == "import_statement":
            self._visit_import(node)
            return

        if node_type in {"call_expression", "new_expression"}:
            field = "function" if node_type == "call_expression" else "constructor"
            callee = node.child_by_field_name(field)
            short, full = _callee_names(callee)
            if short == "require" and node_type == "call_expression":
                self._visit_require(node)
            elif short:
                self._record_call(node, short, full)

        self._descend(node)

    def _visit_import(self, node: Node) -> None:
        source = node.child_by_field_name("source")
        module = _text(source).strip("'\"`")
        if not module:
            return
        names: list[str] = []
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for part in clause.named_children:
                if part.type == "identifier":  # default import
                    names.append(_text(part))
                elif part.type == "namespace_import":
                    names.append("*")
                elif part.type == "named_imports":
                    for spec in part.named_children:
                        if spec.type == "import_specifier":
                            names.append(_text(spec.child_by_field_name("name")))
        self.imports.append(
            Import(
                file=self.path,
                module=module,
                names=names,
                line=_line(node),
                is_relative=module.startswith("."),
            )
        )

    def _visit_require(self, node: Node) -> None:
        args = node.child_by_field_name("arguments")
        if args is None:
            return
        for arg in args.named_children:
            if arg.type == "string":
                module = _text(arg).strip("'\"`")
                if module:
                    self.imports.append(
                        Import(
                            file=self.path,
                            module=module,
                            line=_line(node),
                            is_relative=module.startswith("."),
                        )
                    )
                return


def parse_source(path: str, language: str, source: str, size_bytes: int = 0) -> ParsedFile:
    """Parse one file's text into symbols, imports, and call sites."""
    parser = get_parser(language)
    tree = parser.parse(source.encode("utf-8"))

    extractor: _Extractor
    if language == "python":
        extractor = PythonExtractor(path, language)
    elif language in JS_FAMILY:
        extractor = JsExtractor(path, language)
    else:
        raise ValueError(f"No extractor for language {language!r}")

    extractor.visit(tree.root_node)

    return ParsedFile(
        path=path,
        language=language,
        line_count=source.count("\n") + 1,
        size_bytes=size_bytes or len(source.encode("utf-8")),
        symbols=extractor.symbols,
        imports=extractor.imports,
        calls=extractor.calls,
        # A partial parse still yields useful symbols, so flag rather than drop.
        parse_error=tree.root_node.has_error,
    )


def parse_file(source_file: SourceFile) -> ParsedFile:
    return parse_source(
        path=source_file.relpath,
        language=source_file.language,
        source=source_file.read_text(),
        size_bytes=source_file.size_bytes,
    )
