"""Deterministic AST ghost-contract eraser for running Nagini 1.3.1-annotated Python under pytest.

Nagini verifies the UNMODIFIED `.py` file statically. For runtime `pytest` execution, this module
deterministically strips Nagini ghost statements/decorators and unwraps transparent ghost wrappers
(`Unfolding`, `Reveal`, `Let`) so Python never eagerly evaluates `Result() >= 0`, `Old(...)`,
`ToSeq(...)`, or `@Ghost` lemma calls against runtime `None` stubs.
"""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

GHOST_STMT_CALLS: frozenset[str] = frozenset(
    {
        "Requires",
        "Ensures",
        "Exsures",
        "Invariant",
        "Decreases",
        "Assert",
        "Refute",
        "MarkGhost",
        "Fold",
        "Unfold",
        "Assume",
        "IOExists",
        "IOExists1",
        "IOExists2",
        "IOExists3",
        "IOExists4",
        "IOExists5",
        "IOExists6",
        "IOExists7",
        "MustTerminate",
        "MustReleaseBounded",
        "MustReleaseUnbounded",
    }
)

GHOST_TYPE_NAMES: frozenset[str] = frozenset(
    {
        "PSeq",
        "PByteSeq",
        "PSet",
        "PMultiset",
        "Place",
    }
)

STRIPPED_DECORATORS: frozenset[str] = frozenset(
    {
        "Pure",
        "Predicate",
        "Ghost",
        "Opaque",
        "Inline",
    }
)

BODY_ERASED_DECORATORS: frozenset[str] = frozenset({"Predicate", "Ghost"})


def _dotted_or_base_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _decorator_name(dec: ast.AST) -> str | None:
    if isinstance(dec, ast.Call):
        return _dotted_or_base_name(dec.func)
    return _dotted_or_base_name(dec)


def _annotation_uses_ghost_type(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    for node in ast.walk(ann):
        name = _dotted_or_base_name(node)
        if name in GHOST_TYPE_NAMES:
            return True
    return False


class _NaginiGhostEraser(ast.NodeTransformer):
    def __init__(self, local_ghost_funcs: frozenset[str]) -> None:
        super().__init__()
        self.local_ghost_funcs = local_ghost_funcs

    def _clean_suite(self, stmts: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for s in stmts:
            res = self.visit(s)
            if res is None:
                continue
            if isinstance(res, list):
                out.extend(res)
            else:
                out.append(res)
        return out if out else [ast.Pass()]

    def _is_ghost_call_stmt(self, node: ast.Expr) -> bool:
        val = node.value
        if not isinstance(val, ast.Call):
            return False
        cname = _dotted_or_base_name(val.func)
        return cname in GHOST_STMT_CALLS or cname in self.local_ghost_funcs

    def visit_Expr(self, node: ast.Expr) -> ast.AST | None:  # noqa: N802
        if self._is_ghost_call_stmt(node):
            return None
        return self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | None:  # noqa: N802
        if _annotation_uses_ghost_type(node.annotation):
            return None
        return self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> ast.AST:  # noqa: N802
        cname = _dotted_or_base_name(node.func)
        if cname == "Unfolding" and len(node.args) >= 2:
            return self.visit(node.args[1])
        if cname == "Reveal" and len(node.args) >= 1:
            return self.visit(node.args[0])
        if cname == "Let" and len(node.args) == 3:
            e1 = self.visit(node.args[0])
            fn = self.visit(node.args[2])
            return ast.copy_location(ast.Call(func=fn, args=[e1], keywords=[]), node)
        return self.generic_visit(node)

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST:
        dec_names = {_decorator_name(d) for d in node.decorator_list}
        erase_body = bool(dec_names & BODY_ERASED_DECORATORS)
        node.decorator_list = [d for d in node.decorator_list if _decorator_name(d) not in STRIPPED_DECORATORS]
        if erase_body:
            node.body = [ast.Pass()]
        else:
            node.body = self._clean_suite(node.body)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:  # noqa: N802
        return self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:  # noqa: N802
        return self._visit_func(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:  # noqa: N802
        node.decorator_list = [d for d in node.decorator_list if _decorator_name(d) not in STRIPPED_DECORATORS]
        node.body = self._clean_suite(node.body)
        return node

    def visit_If(self, node: ast.If) -> ast.AST:  # noqa: N802
        node.test = self.visit(node.test)
        node.body = self._clean_suite(node.body)
        if node.orelse:
            node.orelse = self._clean_suite(node.orelse)
        return node

    def visit_While(self, node: ast.While) -> ast.AST:  # noqa: N802
        node.test = self.visit(node.test)
        node.body = self._clean_suite(node.body)
        if node.orelse:
            node.orelse = self._clean_suite(node.orelse)
        return node

    def visit_For(self, node: ast.For) -> ast.AST:  # noqa: N802
        node.target = self.visit(node.target)
        node.iter = self.visit(node.iter)
        node.body = self._clean_suite(node.body)
        if node.orelse:
            node.orelse = self._clean_suite(node.orelse)
        return node

    def visit_Try(self, node: ast.Try) -> ast.AST:  # noqa: N802
        node.body = self._clean_suite(node.body)
        for h in node.handlers:
            h.body = self._clean_suite(h.body)
        if node.orelse:
            node.orelse = self._clean_suite(node.orelse)
        if node.finalbody:
            node.finalbody = self._clean_suite(node.finalbody)
        return node

    def visit_With(self, node: ast.With) -> ast.AST:  # noqa: N802
        node.items = [self.visit(it) for it in node.items]
        node.body = self._clean_suite(node.body)
        return node


def strip_nagini_source(src: str) -> str:
    """Deterministically erase Nagini 1.3.1 ghost annotations from Python source for runtime pytest execution."""
    tree = ast.parse(src)
    ghost_funcs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decs = {_decorator_name(d) for d in node.decorator_list}
            if "Ghost" in decs:
                ghost_funcs.add(node.name)

    eraser = _NaginiGhostEraser(frozenset(ghost_funcs))
    new_tree = eraser.visit(tree)
    assert isinstance(new_tree, ast.Module)
    if not new_tree.body:
        new_tree.body = [ast.Pass()]
    ast.fix_missing_locations(new_tree)
    return ast.unparse(new_tree) + "\n"


def copy_erased_package_tree(
    src_dir: Path,
    dst_dir: Path,
    package_source_allowlist: list[str],
) -> dict[str, str]:
    """Copy allowlisted `.py` files from `src_dir` to `dst_dir` applying AST ghost-contract erasure.

    Returns `{relative_path: original_sha256}` provenance (falls back to verbatim copy on `SyntaxError`
    so pytest reports the candidate's real SyntaxError cleanly).
    """
    provenance: dict[str, str] = {}
    for pat in package_source_allowlist:
        for src_path in sorted(src_dir.glob(pat)):
            if not src_path.is_file() or src_path.is_symlink():
                continue
            rel = src_path.relative_to(src_dir)
            raw_bytes = src_path.read_bytes()
            provenance[str(rel)] = hashlib.sha256(raw_bytes).hexdigest()
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            try:
                erased = strip_nagini_source(raw_text)
            except SyntaxError:
                erased = raw_text
            dst_path = dst_dir / rel
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            dst_path.write_text(erased, encoding="utf-8")
    return provenance


__all__ = ["copy_erased_package_tree", "strip_nagini_source"]
