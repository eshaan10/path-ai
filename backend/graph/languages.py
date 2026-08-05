"""Tree-sitter language registry.

Grammars ship as pip packages (`tree-sitter-python`, `tree-sitter-typescript`),
so there is nothing to compile at runtime.
"""

from __future__ import annotations

from functools import lru_cache

import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Parser

_LANGUAGE_LOADERS = {
    "python": tree_sitter_python.language,
    "javascript": tree_sitter_typescript.language_tsx,  # TSX superset parses JS/JSX
    "typescript": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
}

SUPPORTED_LANGUAGES = frozenset(_LANGUAGE_LOADERS)

# Languages whose syntax is close enough to share one extractor.
JS_FAMILY = frozenset({"javascript", "typescript", "tsx"})


@lru_cache(maxsize=None)
def get_language(name: str) -> Language:
    try:
        loader = _LANGUAGE_LOADERS[name]
    except KeyError:
        raise ValueError(f"Unsupported language: {name!r}") from None
    return Language(loader())


@lru_cache(maxsize=None)
def get_parser(name: str) -> Parser:
    return Parser(get_language(name))
