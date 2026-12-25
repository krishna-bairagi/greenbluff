"""Unified Tree-sitter parser wrapper for Python, TypeScript, TSX, JavaScript, Go, and Rust."""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

import tree_sitter_go as tsgo
import tree_sitter_javascript as tsjs
import tree_sitter_python as tspython
import tree_sitter_rust as tsrust
import tree_sitter_typescript as tsts
from tree_sitter import Language as TSLanguage
from tree_sitter import Node, Parser, Tree

from greenbluff.core.models import Language

_EXT_MAP: dict[str, Language] = {
    ".py": Language.PYTHON,
    ".pyi": Language.PYTHON,
    ".ts": Language.TYPESCRIPT,
    ".mts": Language.TYPESCRIPT,
    ".cts": Language.TYPESCRIPT,
    ".tsx": Language.TSX,
    ".js": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".go": Language.GO,
    ".rs": Language.RUST,
}

SUPPORTED_LANGUAGES: frozenset[Language] = frozenset(
    {
        Language.PYTHON,
        Language.TYPESCRIPT,
        Language.TSX,
        Language.JAVASCRIPT,
        Language.GO,
        Language.RUST,
    }
)


def detect_language(file_path: str | Path) -> Language:
    """Detect supported programming language from file extension."""
    suffix = Path(file_path).suffix.lower()
    return _EXT_MAP.get(suffix, Language.UNKNOWN)


def is_test_file(file_path: str | Path, language: Language | None = None) -> bool:
    """Determine whether a path is a test file across Python, JS/TS, Go, and Rust."""
    p = Path(file_path)
    lang = language or detect_language(p)
    name = p.name.lower()
    parts = [part.lower() for part in p.parts]

    if lang == Language.PYTHON:
        return (
            name.startswith("test_")
            or name.endswith("_test.py")
            or name == "conftest.py"
            or "tests" in parts
            or "__tests__" in parts
        )
    if lang in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}:
        return (
            ".test." in name
            or ".spec." in name
            or name.endswith("_test.ts")
            or name.endswith("_test.js")
            or "__tests__" in parts
            or "tests" in parts
            or "test" in parts
        )
    if lang == Language.GO:
        return name.endswith("_test.go")
    if lang == Language.RUST:
        return "tests" in parts or name.endswith("_test.rs")
    return False


@lru_cache(maxsize=8)
def get_ts_language(language: Language) -> TSLanguage:
    """Return cached compiled Tree-sitter Language capsule."""
    if language == Language.PYTHON:
        return TSLanguage(tspython.language())
    if language == Language.TYPESCRIPT:
        return TSLanguage(tsts.language_typescript())
    if language == Language.TSX:
        return TSLanguage(tsts.language_tsx())
    if language == Language.JAVASCRIPT:
        return TSLanguage(tsjs.language())
    if language == Language.GO:
        return TSLanguage(tsgo.language())
    if language == Language.RUST:
        return TSLanguage(tsrust.language())
    raise ValueError(f"Unsupported language for Tree-sitter: {language}")


def parse_code(source: str, language: Language) -> Tree:
    """Parse UTF-8 source text into a Tree-sitter syntax tree."""
    parser = Parser(get_ts_language(language))
    return parser.parse(source.encode("utf-8"))


def has_syntax_errors(source: str, language: Language) -> bool:
    """Return True if Tree-sitter reports any ERROR or MISSING nodes in the parsed tree."""
    tree = parse_code(source, language)
    return bool(tree.root_node.has_error)


def node_text(node: Node, source_bytes: bytes) -> str:
    """Extract UTF-8 slice corresponding to ``node``."""
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def walk_tree(root: Node) -> Iterator[Node]:
    """Iterative pre-order depth-first traversal of a Tree-sitter tree."""
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        yield node
        for child in reversed(node.children):
            stack.append(child)


def line_range(node: Node) -> tuple[int, int]:
    """Return 1-indexed inclusive (start_line, end_line) for a Tree-sitter node."""
    return node.start_point.row + 1, node.end_point.row + 1


def overlaps_lines(node: Node, target_lines: set[int] | None) -> bool:
    """Return True if any 1-indexed line in ``target_lines`` intersects ``node``.

    ``None`` means unrestricted (all lines match); an empty set matches nothing.
    """
    if target_lines is None:
        return True
    if not target_lines:
        return False
    start, end = line_range(node)
    return any(start <= ln <= end for ln in target_lines)


def enclosing_symbol_name(node: Node, source_bytes: bytes, language: Language) -> str:
    """Walk upward from ``node`` to find the nearest enclosing function/method/class name."""
    cur: Node | None = node
    fn_types = {
        "function_definition",
        "class_definition",
        "function_declaration",
        "method_definition",
        "method_declaration",
        "function_item",
        "arrow_function",
    }
    while cur is not None:
        if cur.type in fn_types:
            name_node = cur.child_by_field_name("name")
            if name_node is not None:
                return node_text(name_node, source_bytes)
            if (
                cur.type == "arrow_function"
                and cur.parent
                and cur.parent.type == "variable_declarator"
            ):
                var_name = cur.parent.child_by_field_name("name")
                if var_name is not None:
                    return node_text(var_name, source_bytes)
        cur = cur.parent
    return ""


def extract_defined_symbols(
    tree: Tree,
    source_bytes: bytes,
    language: Language,
    changed_lines: set[int] | None = None,
) -> set[str]:
    """Extract function, method, and class symbol names defined or touched in ``changed_lines``."""
    symbols: set[str] = set()
    def_types = {
        Language.PYTHON: {"function_definition", "class_definition"},
        Language.TYPESCRIPT: {"function_declaration", "method_definition", "class_declaration"},
        Language.TSX: {"function_declaration", "method_definition", "class_declaration"},
        Language.JAVASCRIPT: {"function_declaration", "method_definition", "class_declaration"},
        Language.GO: {"function_declaration", "method_declaration"},
        Language.RUST: {"function_item", "impl_item"},
    }.get(language, set())

    for node in walk_tree(tree.root_node):
        if node.type in def_types:
            if changed_lines is not None and not overlaps_lines(node, changed_lines):
                continue
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = node_text(name_node, source_bytes).strip()
                if name and not name.startswith("__"):
                    symbols.add(name)
        elif (
            language in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}
            and node.type == "variable_declarator"
        ):
            if changed_lines is not None and not overlaps_lines(node, changed_lines):
                continue
            val = node.child_by_field_name("value")
            name_node = node.child_by_field_name("name")
            if (
                val is not None
                and val.type in {"arrow_function", "function_expression"}
                and name_node
            ):
                name = node_text(name_node, source_bytes).strip()
                if name:
                    symbols.add(name)
    return symbols


def extract_imported_tokens(tree: Tree, source_bytes: bytes, language: Language) -> set[str]:
    """Extract module path segments and imported identifier names for test-impact matching."""
    tokens: set[str] = set()
    import_types = {
        "import_statement",
        "import_from_statement",
        "import_spec",
        "use_declaration",
    }
    for node in walk_tree(tree.root_node):
        if node.type in import_types:
            raw = node_text(node, source_bytes)
            for chunk in (
                raw.replace("/", " ")
                .replace(".", " ")
                .replace("::", " ")
                .replace('"', " ")
                .replace("'", " ")
                .replace(",", " ")
                .replace("(", " ")
                .replace(")", " ")
                .replace("{", " ")
                .replace("}", " ")
                .replace(";", " ")
                .split()
            ):
                if chunk and chunk not in {
                    "import",
                    "from",
                    "as",
                    "use",
                    "pub",
                    "const",
                    "require",
                    "type",
                }:
                    tokens.add(chunk)
    return tokens
