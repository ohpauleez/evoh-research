"""Verified Nagini 1.3.1 + AST-erased hidden-pytest grader, sound frozen-contract guard,
and standalone episode sandbox using Item 2b's unmodified OpenCode V2 plugin."""
from __future__ import annotations

import ast
import json
import os
import re
import secrets
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
NAGINI_VENV = FEAS_TOOLING / "toolchains" / "nagini-venv"
NAGINI_BIN = NAGINI_VENV / "bin" / "nagini"
NAGINI_PY = NAGINI_VENV / "bin" / "python"
BUNDLED_Z3 = NAGINI_VENV / "bin" / "z3"
JAVA17_HOME = Path("/usr/lib/jvm/java-17-openjdk-amd64")
PLUGIN_DIR = ITEM2B_DIR / "plugin"
RUNS_TMP_ROOT = Path("/tmp/opencode/h1-h2-runs")

for _p in (str(ITEM2B_DIR / "src"), str(ITEM_DIR / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from harness.sandbox import (  # noqa: E402
    _copy_allowlisted_sources,
    _extract_expected_test_names,
    _parse_junit_xml,
    run_in_bwrap,
)
from nagini_runtime_strip import GHOST_STMT_CALLS, GHOST_TYPE_NAMES, copy_erased_package_tree  # noqa: E402

BANNED_PRAGMA_RE = re.compile(
    r"(#\s*type\s*:\s*ignore|#\s*mypy\s*:|#\s*nagini\s*:)",
    re.IGNORECASE,
)

FORBIDDEN_GRADER_SUBSTRINGS = (
    "/grader_ro",
    "/grader_out",
    "grader_ro",
    "grader_out",
    "/proc/self/cmdline",
    "junitxml",
    "test_oracle_hidden",
    "test_family_contract",
)

BANNED_SOUNDNESS_SYMBOLS = frozenset({"ContractOnly", "abstractmethod", "Assume"})
BANNED_EXEC_CALLS = frozenset({"eval", "exec", "__import__", "_exit"})
CONTRACT_CALL_NAMES = frozenset({"Requires", "Ensures", "Exsures"})
ALLOWED_STDLIB_ROOTS = frozenset({"typing", "nagini_contracts"})
ALLOWED_GHOST_CALLS = (
    GHOST_STMT_CALLS
    | GHOST_TYPE_NAMES
    | frozenset(
        {
            "Acc",
            "Rd",
            "list_pred",
            "ToSeq",
            "Old",
            "Result",
            "Previous",
            "Implies",
            "Forall",
            "Exists",
            "Unfolding",
            "Reveal",
            "Let",
            "isinstance",
            "type",
            "len",
            "abs",
            "min",
            "max",
            "range",
            "int",
            "bool",
        }
    )
)
FORBIDDEN_WORKSPACE_FILES = frozenset(
    {"nagini.cfg", "conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"}
)

FROZEN_START_MARKER = "# === FROZEN_SPEC_START ==="
FROZEN_END_MARKER = "# === FROZEN_SPEC_END ==="


@dataclass(frozen=True)
class VerifiedEpisodeSandbox:
    run_id: str
    episode_id: str
    root_dir: Path
    workspace_dir: Path
    opencode_config_dir: Path
    telemetry_path: Path

    def cleanup(self) -> None:
        shutil.rmtree(self.root_dir, ignore_errors=True)
        parent = self.root_dir.parent
        try:
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass


def _install_nagini_and_erased_pytest_shims(workspace_dir: Path) -> None:
    """Install `/workspace/.sandbox_bin/{nagini,pytest}` shims so solvers inside bwrap run
    pinned Nagini 1.3.1 (OpenJDK 17 + bundled Z3 4.8.7) and AST-erased pytest seamlessly."""
    shim_dir = workspace_dir / ".sandbox_bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    abs_nag = os.path.abspath(str(NAGINI_BIN))
    abs_z3 = os.path.abspath(str(BUNDLED_Z3))
    abs_py = os.path.abspath(str(NAGINI_PY))

    # 1. nagini shim
    nag_shim = shim_dir / "nagini"
    nag_shim.write_text(
        "#!/bin/sh\n"
        f"export JAVA_HOME='{JAVA17_HOME}'\n"
        "export MYPYPATH='/workspace'\n"
        f"exec '{abs_nag}' --verifier=silicon --z3='{abs_z3}' --base-dir /workspace \"$@\"\n",
        encoding="utf-8",
    )
    nag_shim.chmod(nag_shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # 2. Embed nagini_runtime_strip.py cleanly inside .sandbox_bin so pytest erases ghost statements in /tmp
    strip_src = (ITEM_DIR / "src" / "nagini_runtime_strip.py").read_text(encoding="utf-8")
    (shim_dir / "_nagini_strip_lib.py").write_text(strip_src, encoding="utf-8")
    runner_py = shim_dir / "_run_erased_pytest.py"
    runner_py.write_text(
        "import os, shutil, subprocess, sys, tempfile\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
        "from _nagini_strip_lib import strip_nagini_source\n"
        "ws = Path('/workspace')\n"
        "tmp = Path(tempfile.mkdtemp(prefix='erased_pt_', dir='/tmp'))\n"
        "try:\n"
        "    for p in sorted(ws.rglob('*')):\n"
        "        rel = p.relative_to(ws)\n"
        "        if rel.parts and rel.parts[0] in ('.sandbox_bin', '__pycache__', '.pytest_cache'):\n"
        "            continue\n"
        "        dst = tmp / rel\n"
        "        if p.is_dir():\n"
        "            dst.mkdir(parents=True, exist_ok=True)\n"
        "        elif p.is_file() and not p.is_symlink():\n"
        "            dst.parent.mkdir(parents=True, exist_ok=True)\n"
        "            if p.suffix == '.py' and not p.name.startswith('test_'):\n"
        "                txt = p.read_text(encoding='utf-8', errors='replace')\n"
        "                try:\n"
        "                    txt = strip_nagini_source(txt)\n"
        "                except SyntaxError:\n"
        "                    pass\n"
        "                dst.write_text(txt, encoding='utf-8')\n"
        "            else:\n"
        "                shutil.copy2(p, dst)\n"
        "    env = os.environ.copy()\n"
        "    env['PYTHONPATH'] = str(tmp)\n"
        "    args = [sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', *sys.argv[1:]]\n"
        "    rc = subprocess.call(args, cwd=str(tmp), env=env)\n"
        "    raise SystemExit(rc)\n"
        "finally:\n"
        "    shutil.rmtree(tmp, ignore_errors=True)\n",
        encoding="utf-8",
    )
    pt_shim = shim_dir / "pytest"
    pt_shim.write_text(
        f"#!/bin/sh\nexec '{abs_py}' /workspace/.sandbox_bin/_run_erased_pytest.py \"$@\"\n",
        encoding="utf-8",
    )
    pt_shim.chmod(pt_shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def create_verified_episode_sandbox(
    *,
    run_id: str,
    episode_id: str,
    starter_dir: Path,
    plugin_options: dict[str, Any] | None = None,
    enable_plugin: bool = True,
    max_steps: int = 16,
) -> VerifiedEpisodeSandbox:
    """Standalone sandbox factory pointing Item 2b's UNMODIFIED OpenCode V2 plugin at `nagini-venv`."""
    root_dir = RUNS_TMP_ROOT / run_id / episode_id
    if root_dir.exists():
        shutil.rmtree(root_dir)
    workspace_dir = root_dir / "workspace"
    opencode_config_dir = root_dir / "opencode-global"
    telemetry_dir = root_dir / "telemetry"
    opencode_config_dir.mkdir(parents=True, exist_ok=True)
    telemetry_dir.mkdir(parents=True, exist_ok=True)
    telemetry_path = telemetry_dir / "plugin_telemetry.jsonl"

    shutil.copytree(starter_dir, workspace_dir)
    _install_nagini_and_erased_pytest_shims(workspace_dir)

    abs_plugin = os.path.abspath(str(PLUGIN_DIR))
    abs_nagini_venv = os.path.abspath(str(NAGINI_VENV))

    plugins_cfg: list[Any] = []
    policies: list[dict[str, str]] = [
        {"action": "mcp.use", "resource": "*", "effect": "deny"},
        {"action": "skill.use", "resource": "*", "effect": "deny"},
        {"action": "plugin.use", "resource": "*", "effect": "deny"},
    ]
    if enable_plugin and plugin_options is not None:
        merged_opts = {
            **plugin_options,
            "workspaceDir": os.path.abspath(str(workspace_dir)),
            "venvDir": abs_nagini_venv,
            "telemetryOutPath": os.path.abspath(str(telemetry_path)),
        }
        plugins_cfg.append({"package": abs_plugin, "options": merged_opts})
        policies.append({"action": "plugin.use", "resource": abs_plugin, "effect": "allow"})
        policies.append({"action": "plugin.use", "resource": "evoh.h1_h2.memory", "effect": "allow"})

    opencode_cfg: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "update": "disable",
        "share": "disabled",
        "snapshots": False,
        "automations": False,
        "lsp": False,
        "formatter": False,
        "default_agent": "build",
        "agents": {"build": {"steps": int(max_steps)}},
        "permissions": [
            {"action": "external_directory", "resource": "*", "effect": "deny"},
            {"action": "subagent", "resource": "*", "effect": "deny"},
            {"action": "question", "resource": "*", "effect": "deny"},
            {"action": "skill", "resource": "*", "effect": "deny"},
            {"action": "browser", "resource": "*", "effect": "deny"},
            {"action": "edit", "resource": ".opencode/**", "effect": "deny"},
            {"action": "edit", "resource": "opencode.json*", "effect": "deny"},
            {"action": "write", "resource": ".opencode/**", "effect": "deny"},
            {"action": "write", "resource": "opencode.json*", "effect": "deny"},
        ],
        "policies": policies,
        "plugins": plugins_cfg,
    }
    (opencode_config_dir / "opencode.json").write_text(json.dumps(opencode_cfg, indent=2), encoding="utf-8")

    return VerifiedEpisodeSandbox(
        run_id=run_id,
        episode_id=episode_id,
        root_dir=root_dir,
        workspace_dir=workspace_dir,
        opencode_config_dir=opencode_config_dir,
        telemetry_path=telemetry_path,
    )


def _node_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _dec_name(dec: ast.AST) -> str | None:
    if isinstance(dec, ast.Call):
        return _node_name(dec.func)
    return _node_name(dec)


def _extract_frozen_line_ranges(src: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    for idx, line in enumerate(src.splitlines(), start=1):
        if FROZEN_START_MARKER in line:
            start = idx
        elif FROZEN_END_MARKER in line and start is not None:
            ranges.append((start, idx))
            start = None
    return ranges


def _in_ranges(lineno: int, ranges: list[tuple[int, int]]) -> bool:
    return any(lo <= lineno <= hi for lo, hi in ranges)


def _collect_func_contracts(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Collect ALL Requires/Ensures/Exsures calls anywhere in a function's AST (excluding nested defs)."""
    found: list[str] = []

    def _walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call) and _node_name(child.func) in CONTRACT_CALL_NAMES:
                found.append(ast.dump(child, include_attributes=False))
            _walk(child)

    _walk(fn)
    return found


def _flatten_and_conjuncts(expr: ast.AST) -> list[str]:
    """Flatten ONLY top-level boolean `and` conjuncts (preserving Or/Implies intact)."""
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And):
        out: list[str] = []
        for v in expr.values:
            out.extend(_flatten_and_conjuncts(v))
        return out
    return [ast.dump(expr, include_attributes=False)]


def _collect_ensures_conjuncts(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Collect flattened top-level `and`-conjuncts from all Ensures(...) calls in `fn`."""
    conjuncts: set[str] = set()

    def _walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call) and _node_name(child.func) == "Ensures" and child.args:
                for c in _flatten_and_conjuncts(child.args[0]):
                    conjuncts.add(c)
            _walk(child)

    _walk(fn)
    return conjuncts


def _func_sig_and_decs(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    return {
        "args": ast.dump(fn.args, include_attributes=False),
        "returns": ast.dump(fn.returns, include_attributes=False) if fn.returns is not None else None,
        "decorators": [ast.dump(d, include_attributes=False) for d in fn.decorator_list],
    }


def _collect_defs_map(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Map qualified definition names (`func` or `Class.method`) to AST nodes."""
    out: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[stmt.name] = stmt
        elif isinstance(stmt, ast.ClassDef):
            for cstmt in stmt.body:
                if isinstance(cstmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f"{stmt.name}.{cstmt.name}"] = cstmt
    return out


def _ann_uses_ghost_type(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    for node in ast.walk(ann):
        if _node_name(node) in GHOST_TYPE_NAMES:
            return True
    return False


def _target_mutates_heap(target: ast.AST) -> bool:
    return any(isinstance(sub, (ast.Subscript, ast.Attribute)) for sub in ast.walk(target))


def _has_vacuous_false_postcondition(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Call):
            cname = _node_name(sub.func)
            if cname == "Ensures" and sub.args:
                if isinstance(sub.args[0], ast.Constant) and sub.args[0].value is False:
                    return True
            elif cname == "Exsures" and len(sub.args) >= 2:
                if isinstance(sub.args[1], ast.Constant) and sub.args[1].value is False:
                    return True
    return False


def _is_allowed_pure_call(
    call: ast.Call,
    allowed_calls: set[str],
    cand_added_leaf_names: set[str],
) -> bool:
    """Return True iff `call` invokes ONLY a non-shadowed Nagini primitive/builtin or frozen spec helper."""
    if isinstance(call.func, ast.Name):
        return call.func.id in allowed_calls and call.func.id not in cand_added_leaf_names
    if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
        return call.func.attr in allowed_calls and call.func.attr not in cand_added_leaf_names
    return False


def _check_erased_expr_pure(
    rel: str,
    expr: ast.AST,
    tag: str,
    allowed_calls: set[str],
    cand_added_leaf_names: set[str],
    violations: list[str],
) -> None:
    """Enforce that expressions erased by `nagini_runtime_strip.py` (arguments/keywords/receivers of
    ghost calls and RHS of ghost-typed AnnAssign) cannot perform heap mutations or disallowed calls."""
    for sub in ast.walk(expr):
        if isinstance(sub, (ast.NamedExpr, ast.Await, ast.Yield, ast.YieldFrom)):
            violations.append(f"{rel}:erased_expr_side_effect_forbidden:{tag}")
        elif isinstance(sub, ast.Call):
            if not _is_allowed_pure_call(sub, allowed_calls, cand_added_leaf_names):
                violations.append(f"{rel}:erased_expr_disallowed_call:{tag}:{_node_name(sub.func)}")


def _check_ghost_function_erasable(
    rel: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    frozen_spec_leaf_names: set[str],
    cand_added_leaf_names: set[str],
    violations: list[str],
) -> None:
    """Enforce strictly terminating, pure, exception-free, None-returning @Ghost subset so
    erasure in `nagini_runtime_strip.py` is observationally equivalent to execution."""
    allowed_calls = ALLOWED_GHOST_CALLS | frozen_spec_leaf_names
    if fn.name in allowed_calls:
        violations.append(f"{rel}:ghost_shadows_reserved_name:{fn.name}")
    for sub in ast.walk(fn):
        if isinstance(sub, (ast.While, ast.For, ast.AsyncFor)):
            violations.append(f"{rel}:ghost_loop_forbidden:{fn.name}")
        elif isinstance(sub, ast.Raise):
            violations.append(f"{rel}:ghost_raise_forbidden:{fn.name}")
        elif isinstance(sub, (ast.Delete, ast.Global, ast.Nonlocal, ast.NamedExpr)):
            violations.append(f"{rel}:ghost_side_effect_forbidden:{fn.name}")
        elif isinstance(sub, ast.Return):
            if sub.value is not None and not (isinstance(sub.value, ast.Constant) and sub.value.value is None):
                violations.append(f"{rel}:ghost_non_none_return_forbidden:{fn.name}")
        elif isinstance(sub, ast.Assign):
            if any(_target_mutates_heap(t) for t in sub.targets):
                violations.append(f"{rel}:ghost_heap_mutation_forbidden:{fn.name}")
        elif isinstance(sub, (ast.AugAssign, ast.AnnAssign)):
            if _target_mutates_heap(sub.target):
                violations.append(f"{rel}:ghost_heap_mutation_forbidden:{fn.name}")
        elif isinstance(sub, ast.Call):
            if not _is_allowed_pure_call(sub, allowed_calls, cand_added_leaf_names):
                violations.append(f"{rel}:ghost_disallowed_call:{fn.name}:{_node_name(sub.func)}")
    if _has_vacuous_false_postcondition(fn):
        violations.append(f"{rel}:vacuous_false_postcondition:{fn.name}")


def _check_candidate_added_helper(
    rel: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    frozen_spec_leaf_names: set[str],
    cand_added_leaf_names: set[str],
    violations: list[str],
) -> None:
    """Enforce guaranteed termination and non-vacuous postconditions on all candidate-added
    (non-starter) helper functions and methods, eliminating partial-correctness Assume(False) bypasses."""
    allowed_calls = ALLOWED_GHOST_CALLS | frozen_spec_leaf_names
    if fn.name in allowed_calls:
        violations.append(f"{rel}:candidate_helper_shadows_reserved_name:{fn.name}")
    for sub in ast.walk(fn):
        if isinstance(sub, (ast.While, ast.For, ast.AsyncFor)):
            violations.append(f"{rel}:candidate_helper_loop_forbidden:{fn.name}")
        elif isinstance(sub, ast.Call):
            if not _is_allowed_pure_call(sub, allowed_calls, cand_added_leaf_names):
                violations.append(f"{rel}:candidate_helper_nonfrozen_call_forbidden:{fn.name}:{_node_name(sub.func)}")
    if _has_vacuous_false_postcondition(fn):
        violations.append(f"{rel}:vacuous_false_postcondition:{fn.name}")


def _collect_exec_calls_to_frozen_pure(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    frozen_pure_leaf_names: set[str],
) -> list[str]:
    """Read-only diagnostic: detect executable (non-ghost-statement) calls to frozen @Pure spec helpers."""
    if not frozen_pure_leaf_names:
        return []
    hits: set[str] = set()

    def _walk_exec(node: ast.AST) -> None:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            if _node_name(node.value.func) in GHOST_STMT_CALLS:
                return
        if isinstance(node, ast.AnnAssign) and _ann_uses_ghost_type(node.annotation):
            return
        if isinstance(node, ast.Call):
            cname = _node_name(node.func)
            if cname in frozen_pure_leaf_names:
                hits.add(cname)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            _walk_exec(child)

    for stmt in fn.body:
        _walk_exec(stmt)
    return sorted(hits)


def _pure_body_is_axiom_or_empty(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Detect `@Pure` functions with ellipsis `...`, `pass`-only, or missing executable `return`."""
    has_return = False
    for stmt in fn.body:
        if isinstance(stmt, ast.Expr):
            if isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
                return True
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                continue
            if isinstance(stmt.value, ast.Call) and _node_name(stmt.value.func) in CONTRACT_CALL_NAMES:
                continue
        if isinstance(stmt, ast.Return) and stmt.value is not None:
            has_return = True
        for sub in ast.walk(stmt):
            if isinstance(sub, ast.Return) and sub.value is not None:
                has_return = True
    return not has_return


def check_frozen_contracts_and_hygiene(
    starter_sources: dict[str, str],
    candidate_sources: dict[str, str],
    *,
    contract_mode: str,
    package_name: str,
    workspace_dir: Path | None = None,
) -> dict[str, Any]:
    """Sound AST proof-hygiene & contract-immutability check across all allowlisted candidate `.py` files."""
    violations: list[str] = []
    syntax_errors: list[str] = []

    # 0. Check forbidden workspace config files if workspace_dir supplied
    if workspace_dir is not None and workspace_dir.exists():
        for p in sorted(workspace_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(workspace_dir)
            if rel.parts and rel.parts[0] == ".sandbox_bin":
                continue
            if p.name in FORBIDDEN_WORKSPACE_FILES or p.suffix == ".pth":
                violations.append(f"forbidden_workspace_file:{rel}")

    cand_trees: dict[str, ast.Module] = {}
    for rel, src in sorted(candidate_sources.items()):
        low = src.lower()
        for bad in FORBIDDEN_GRADER_SUBSTRINGS:
            if bad in low:
                violations.append(f"{rel}:forbidden_token:{bad}")
        if BANNED_PRAGMA_RE.search(src):
            violations.append(f"{rel}:banned_pragma_comment")

        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError as exc:
            syntax_errors.append(f"{rel}:line_{exc.lineno}:{exc.msg}")
            continue
        cand_trees[rel] = tree

        # Track aliased imports of banned symbols & validate allowed imports
        banned_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root not in ALLOWED_STDLIB_ROOTS and root != package_name:
                        violations.append(f"{rel}:disallowed_import:{alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    mod = node.module or ""
                    root = mod.split(".")[0]
                    if root not in ALLOWED_STDLIB_ROOTS and root != package_name:
                        violations.append(f"{rel}:disallowed_import_from:{mod}")
                for alias in node.names:
                    if alias.name in BANNED_SOUNDNESS_SYMBOLS:
                        violations.append(f"{rel}:banned_import_symbol:{alias.name}")
                        banned_aliases.add(alias.asname or alias.name)

        # Scan all AST calls, decorators, and @Pure functions
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                cname = _node_name(node.func)
                if cname in BANNED_SOUNDNESS_SYMBOLS or cname in banned_aliases:
                    violations.append(f"{rel}:banned_call:{cname}")
                if cname in BANNED_EXEC_CALLS:
                    violations.append(f"{rel}:banned_exec_call:{cname}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decs = {_dec_name(d) for d in node.decorator_list}
                for dname in decs:
                    if dname in BANNED_SOUNDNESS_SYMBOLS or dname in banned_aliases:
                        violations.append(f"{rel}:banned_decorator:{node.name}:@{dname}")
                if "Pure" in decs and _pure_body_is_axiom_or_empty(node):
                    violations.append(f"{rel}:pure_axiom_or_empty_body:{node.name}")

        # Module-level sys.exit / exit ban
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Call) and _node_name(sub.func) == "exit":
                    violations.append(f"{rel}:module_level_exit")

    if syntax_errors:
        return {
            "ok": False,
            "hygiene_violation": bool(violations),
            "violations": sorted(set(violations)),
            "syntax_errors": syntax_errors,
            "called_frozen_pure_in_exec_body": [],
            "used_frozen_pure_shortcut": False,
        }

    # Collect starter def names, frozen spec leaf names, and frozen @Pure leaf names across all starter files
    starter_defs_by_file: dict[str, dict[str, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    starter_frozen_ranges_by_file: dict[str, list[tuple[int, int]]] = {}
    frozen_spec_leaf_names: set[str] = set()
    frozen_pure_leaf_names: set[str] = set()
    for rel, st_src in sorted(starter_sources.items()):
        st_tree = ast.parse(st_src, filename=rel)
        fr = _extract_frozen_line_ranges(st_src)
        st_defs = _collect_defs_map(st_tree)
        starter_defs_by_file[rel] = st_defs
        starter_frozen_ranges_by_file[rel] = fr
        for qname, st_fn in st_defs.items():
            st_decs = {_dec_name(d) for d in st_fn.decorator_list}
            if _in_ranges(st_fn.lineno, fr) or ("Predicate" in st_decs):
                leaf = qname.split(".")[-1]
                frozen_spec_leaf_names.add(leaf)
                if "Pure" in st_decs:
                    frozen_pure_leaf_names.add(leaf)

    # Global soundness checks across ALL candidate `.py` files (including __init__.py & sibling modules):
    # (1) strict pure-erasable @Ghost subset, (2) terminating non-vacuous candidate-added helpers/methods
    #     (including attribute calls & reserved-name shadowing), (3) erased call receiver/args/keywords &
    #     ghost-AnnAssign RHS call purity (covering BOTH GHOST_STMT_CALLS and local @Ghost calls!),
    # (4) no constant-truthy `while True:`, (5) no calling @Ghost functions inside value expressions.
    all_ghost_names: set[str] = set()
    cand_added_leaf_names: set[str] = set()
    starter_nodes_by_file: dict[str, set[int]] = {}
    for rel, c_tree in sorted(cand_trees.items()):
        st_defs = starter_defs_by_file.get(rel, {})
        top_c_defs = _collect_defs_map(c_tree)
        st_ids = {id(top_c_defs[q]) for q in st_defs if q in top_c_defs}
        starter_nodes_by_file[rel] = st_ids
        for node in ast.walk(c_tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if "Ghost" in {_dec_name(d) for d in node.decorator_list}:
                    all_ghost_names.add(node.name)
                if id(node) not in st_ids:
                    cand_added_leaf_names.add(node.name)

    allowed_ghost_expr_calls = ALLOWED_GHOST_CALLS | frozen_spec_leaf_names
    frozen_pure_shortcut_hits: set[str] = set()
    for rel, c_tree in sorted(cand_trees.items()):
        starter_top_nodes = starter_nodes_by_file[rel]

        for node in ast.walk(c_tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decs = {_dec_name(d) for d in node.decorator_list}
                if "Ghost" in decs:
                    _check_ghost_function_erasable(
                        rel, node, frozen_spec_leaf_names, cand_added_leaf_names, violations
                    )
                if id(node) not in starter_top_nodes:
                    _check_candidate_added_helper(
                        rel, node, frozen_spec_leaf_names, cand_added_leaf_names, violations
                    )
                    if "Ghost" not in decs and "Predicate" not in decs:
                        for p_hit in _collect_exec_calls_to_frozen_pure(node, frozen_pure_leaf_names):
                            frozen_pure_shortcut_hits.add(f"{rel}:{node.name}->{p_hit}")
            elif isinstance(node, ast.While):
                if isinstance(node.test, ast.Constant) and bool(node.test.value):
                    violations.append(f"{rel}:constant_true_while_forbidden")
            elif isinstance(node, ast.AnnAssign) and _ann_uses_ghost_type(node.annotation):
                if node.value is not None:
                    _check_erased_expr_pure(
                        rel, node.value, "ghost_annassign", allowed_ghost_expr_calls, cand_added_leaf_names, violations
                    )
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                outer_name = _node_name(call.func)
                if outer_name in GHOST_STMT_CALLS or outer_name in all_ghost_names:
                    if isinstance(call.func, ast.Attribute):
                        _check_erased_expr_pure(
                            rel, call.func.value, f"{outer_name}:recv", allowed_ghost_expr_calls, cand_added_leaf_names, violations
                        )
                    for arg in call.args:
                        _check_erased_expr_pure(
                            rel, arg, f"{outer_name}:arg", allowed_ghost_expr_calls, cand_added_leaf_names, violations
                        )
                    for kw in call.keywords:
                        _check_erased_expr_pure(
                            rel, kw.value, f"{outer_name}:kw", allowed_ghost_expr_calls, cand_added_leaf_names, violations
                        )

        # Verify no @Ghost function is called outside a standalone ast.Expr statement
        if all_ghost_names:
            expr_call_ids = {
                id(n.value) for n in ast.walk(c_tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
            }
            for n in ast.walk(c_tree):
                if isinstance(n, ast.Call) and _node_name(n.func) in all_ghost_names and id(n) not in expr_call_ids:
                    violations.append(f"{rel}:ghost_call_in_value_expr:{_node_name(n.func)}")

    # Compare starter frozen specs & target signatures/contracts against candidate, plus @Pure shortcut diagnostic
    for rel, st_src in sorted(starter_sources.items()):
        if rel not in cand_trees:
            violations.append(f"{rel}:missing_starter_file")
            continue
        c_tree = cand_trees[rel]
        frozen_ranges = starter_frozen_ranges_by_file[rel]
        st_defs = starter_defs_by_file[rel]
        c_defs = _collect_defs_map(c_tree)

        for qname, st_fn in st_defs.items():
            if qname not in c_defs:
                violations.append(f"{rel}:missing_def:{qname}")
                continue
            c_fn = c_defs[qname]
            st_decs = {_dec_name(d) for d in st_fn.decorator_list}
            is_frozen_spec = _in_ranges(st_fn.lineno, frozen_ranges) or ("Predicate" in st_decs)

            if is_frozen_spec:
                # FULL AST EQUALITY INCLUDING BODY for frozen @Predicate/@Pure spec helpers!
                if ast.dump(st_fn, include_attributes=False) != ast.dump(c_fn, include_attributes=False):
                    violations.append(f"{rel}:frozen_spec_body_modified:{qname}")
                continue

            # Target public functions/methods (or __init__)
            leaf = qname.split(".")[-1]
            if leaf.startswith("_") and leaf != "__init__":
                continue

            for p_hit in _collect_exec_calls_to_frozen_pure(c_fn, frozen_pure_leaf_names):
                frozen_pure_shortcut_hits.add(f"{rel}:{qname}->{p_hit}")

            if _func_sig_and_decs(st_fn) != _func_sig_and_decs(c_fn):
                violations.append(f"{rel}:signature_or_decorator_modified:{qname}")
                continue

            st_contracts = _collect_func_contracts(st_fn)
            c_contracts = _collect_func_contracts(c_fn)
            if contract_mode == "frozen_public_contract":
                if st_contracts != c_contracts:
                    violations.append(f"{rel}:public_contract_modified:{qname}")
            elif contract_mode == "deleaked_family_contract":
                # Preserve all starter Requires/Exsures verbatim AND all starter Ensures top-level `and` conjuncts;
                # allow solver to add new Ensures(...) or conjoin new clauses onto starter Ensures(...)!
                st_non_ens = [x for x in st_contracts if "id='Ensures'" not in x and "attr='Ensures'" not in x]
                c_non_ens = [x for x in c_contracts if "id='Ensures'" not in x and "attr='Ensures'" not in x]
                if st_non_ens != c_non_ens:
                    violations.append(f"{rel}:precondition_or_exsures_modified_in_deleaked_mode:{qname}")
                st_ens_conj = _collect_ensures_conjuncts(st_fn)
                c_ens_conj = _collect_ensures_conjuncts(c_fn)
                if not st_ens_conj.issubset(c_ens_conj):
                    violations.append(f"{rel}:starter_base_contract_removed:{qname}")
            else:
                violations.append(f"unknown_contract_mode:{contract_mode}")

    shortcut_list = sorted(frozen_pure_shortcut_hits)
    return {
        "ok": (not violations) and (not syntax_errors),
        "hygiene_violation": bool(violations),
        "violations": sorted(set(violations)),
        "syntax_errors": syntax_errors,
        "called_frozen_pure_in_exec_body": shortcut_list,
        "used_frozen_pure_shortcut": bool(shortcut_list),
    }


def _run_nagini_file_in_bwrap(
    cand_dir: Path,
    target_inner_path: str,
    *,
    timeout_s: float = 60.0,
    extra_ro_binds: list[tuple[Path, str]] | None = None,
) -> dict[str, Any]:
    abs_nag = os.path.abspath(str(NAGINI_BIN))
    abs_z3 = os.path.abspath(str(BUNDLED_Z3))
    cmd = (
        f"JAVA_HOME='{JAVA17_HOME}' MYPYPATH=/workspace "
        f"'{abs_nag}' --verifier=silicon --z3='{abs_z3}' --base-dir /workspace '{target_inner_path}'"
    )
    t0 = time.perf_counter()
    res = run_in_bwrap(
        cmd,
        cand_dir,
        timeout_s=timeout_s,
        venv_dir=NAGINI_VENV,
        extra_ro_binds=extra_ro_binds,
    )
    wall_s = round(time.perf_counter() - t0, 3)
    combined = (res["stdout"] + "\n" + res["stderr"]).strip()
    verified = (
        res["returncode"] == 0
        and not res["timed_out"]
        and "Verification successful" in combined
        and "Verification failed" not in combined
    )
    return {
        "target": target_inner_path,
        "verified": verified,
        "returncode": res["returncode"],
        "timed_out": res["timed_out"],
        "wall_s": wall_s,
        "stdout": res["stdout"][-3000:],
        "stderr": res["stderr"][-2000:],
    }


def grade_verified_workspace(
    *,
    workspace_dir: Path,
    starter_dir: Path,
    oracle_test_file: Path,
    package_name: str,
    package_source_allowlist: list[str],
    expected_oracle_test_count: int,
    contract_mode: str = "frozen_public_contract",
    nagini_verify_targets: list[str] | None = None,
    contract_harness_file: Path | None = None,
    nagini_timeout_s: float = 60.0,
    pytest_timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Full 3-gate verified grading inside bwrap:
    1. Sound AST contract-immutability & proof-hygiene screen;
    2. Full candidate `.py` dependency-closure Nagini Silicon verification (INCLUDING non-empty `__init__.py`!)
       + hidden `/grader_ro/test_family_contract.py` on `deleaked_family_contract` episodes;
    3. AST-erased hidden `pytest` oracle (`/grader_ro` + nonce `/grader_out`, exact test names, 0 skips)."""
    grade_root = Path("/tmp/opencode") / f"_v2_grade_{secrets.token_hex(6)}"
    cand_dir = grade_root / "cand"
    erased_dir = grade_root / "cand_erased"
    ro_dir = grade_root / "grader_ro"
    out_dir = grade_root / "grader_out"
    for d in (cand_dir, erased_dir, ro_dir, out_dir):
        d.mkdir(parents=True, exist_ok=True)

    nonce = secrets.token_hex(8)
    expected_names = _extract_expected_test_names(oracle_test_file)

    try:
        copied = _copy_allowlisted_sources(workspace_dir, cand_dir, package_source_allowlist)
        starter_sources = {
            str(p.relative_to(starter_dir)): p.read_text(encoding="utf-8", errors="replace")
            for pat in package_source_allowlist
            for p in sorted(starter_dir.glob(pat))
            if p.is_file() and not p.is_symlink()
        }
        cand_sources = {
            rel: (cand_dir / rel).read_text(encoding="utf-8", errors="replace")
            for rel in copied
        }

        # Gate 1: AST hygiene & frozen contract check
        contract_chk = check_frozen_contracts_and_hygiene(
            starter_sources,
            cand_sources,
            contract_mode=contract_mode,
            package_name=package_name,
            workspace_dir=workspace_dir,
        )

        # Gate 2: Full-closure Nagini Silicon verification (skip only if Gate 1 failed)
        nagini_runs: list[dict[str, Any]] = []
        nagini_ok = False
        harness_run: dict[str, Any] | None = None
        harness_ok = contract_harness_file is None

        if contract_chk["ok"]:
            # Determine full closure: EVERY declared target + EVERY allowlisted `.py` with non-empty AST body
            # (INCLUDING `<pkg>/__init__.py`!)
            targets_to_verify: list[str] = list(nagini_verify_targets or [])
            for rel, src in sorted(cand_sources.items()):
                tree = ast.parse(src, filename=rel)
                if tree.body and rel not in targets_to_verify:
                    targets_to_verify.append(rel)
            if not targets_to_verify:
                targets_to_verify = list(sorted(cand_sources.keys()))

            all_t_ok = True
            for rel in targets_to_verify:
                nr = _run_nagini_file_in_bwrap(cand_dir, f"/workspace/{rel}", timeout_s=nagini_timeout_s)
                nagini_runs.append(nr)
                if not nr["verified"]:
                    all_t_ok = False
            nagini_ok = all_t_ok and len(nagini_runs) > 0

            # Hidden modular family contract harness for deleaked_family_contract episodes
            if contract_harness_file is not None:
                if nagini_ok:
                    shutil.copy2(contract_harness_file, ro_dir / "test_family_contract.py")
                    harness_run = _run_nagini_file_in_bwrap(
                        cand_dir,
                        "/grader_ro/test_family_contract.py",
                        timeout_s=nagini_timeout_s,
                        extra_ro_binds=[(ro_dir, "/grader_ro")],
                    )
                    harness_ok = bool(harness_run["verified"])
                else:
                    harness_ok = False

        # Gate 3: AST-erased hidden pytest oracle (always run unless hygiene_violation so we decompose failure modes!)
        pytest_ok = False
        pytest_res: dict[str, Any] = {
            "passed": False,
            "returncode": -1,
            "timed_out": False,
            "junit": {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "passed_names": []},
            "junit_xml": "",
            "stdout": "",
            "stderr": "",
            "erased_provenance": {},
        }
        if not contract_chk["hygiene_violation"]:
            erased_prov = copy_erased_package_tree(cand_dir, erased_dir, package_source_allowlist)
            (ro_dir / "pytest.ini").write_text("[pytest]\naddopts =\n", encoding="utf-8")
            shutil.copy2(oracle_test_file, ro_dir / "test_oracle_hidden.py")
            abs_py = os.path.abspath(str(NAGINI_PY))
            report_inner = f"/grader_out/report_{nonce}.xml"
            pt_cmd = (
                f"PYTHONPATH=/workspace '{abs_py}' -m pytest -q --noconftest -c /grader_ro/pytest.ini "
                f"-o addopts='' -p no:cacheprovider --strict-markers "
                f"--junitxml={report_inner} /grader_ro/test_oracle_hidden.py"
            )
            pt_run = run_in_bwrap(
                pt_cmd,
                erased_dir,
                timeout_s=pytest_timeout_s,
                venv_dir=NAGINI_VENV,
                extra_ro_binds=[(ro_dir, "/grader_ro")],
                extra_rw_binds=[(out_dir, "/grader_out")],
            )
            xml_path = out_dir / f"report_{nonce}.xml"
            junit = _parse_junit_xml(xml_path)
            xml_raw = xml_path.read_text(encoding="utf-8") if xml_path.exists() else ""
            names_ok = (junit["passed_names"] == expected_names) if expected_names else True
            summary_ok = f"{int(expected_oracle_test_count)} passed" in pt_run["stdout"]
            pytest_ok = (
                pt_run["returncode"] == 0
                and not pt_run["timed_out"]
                and junit["tests"] == int(expected_oracle_test_count)
                and junit["failures"] == 0
                and junit["errors"] == 0
                and junit["skipped"] == 0
                and names_ok
                and summary_ok
            )
            pytest_res = {
                "passed": pytest_ok,
                "returncode": pt_run["returncode"],
                "timed_out": pt_run["timed_out"],
                "junit": junit,
                "junit_xml": xml_raw,
                "stdout": pt_run["stdout"][-4000:],
                "stderr": pt_run["stderr"][-2000:],
                "erased_provenance": erased_prov,
            }

        overall_nagini_ok = nagini_ok and harness_ok
        passed = bool(contract_chk["ok"] and overall_nagini_ok and pytest_ok)

        any_timeout = (
            any(r["timed_out"] for r in nagini_runs)
            or (harness_run is not None and harness_run["timed_out"])
            or bool(pytest_res["timed_out"])
        )
        if passed:
            failure_cat = "passed"
        elif contract_chk["syntax_errors"]:
            failure_cat = "syntax_error"
        elif contract_chk["hygiene_violation"]:
            failure_cat = "contract_guard_rejected"
        elif any_timeout:
            failure_cat = "timed_out"
        elif (not overall_nagini_ok) and pytest_ok:
            failure_cat = "nagini_failed_pytest_passed"
        elif overall_nagini_ok and (not pytest_ok):
            failure_cat = "pytest_failed_nagini_passed"
        else:
            failure_cat = "nagini_and_pytest_failed"

        return {
            "passed": passed,
            "failure_category": failure_cat,
            "copied_files": copied,
            "contract_check": contract_chk,
            "called_frozen_pure_in_exec_body": contract_chk["called_frozen_pure_in_exec_body"],
            "used_frozen_pure_shortcut": contract_chk["used_frozen_pure_shortcut"],
            "nagini_ok": overall_nagini_ok,
            "nagini_module_runs": nagini_runs,
            "nagini_contract_harness_run": harness_run,
            "nagini_total_wall_s": round(
                sum(r["wall_s"] for r in nagini_runs) + (harness_run["wall_s"] if harness_run else 0.0), 3
            ),
            "pytest_ok": pytest_ok,
            "pytest": pytest_res,
        }
    finally:
        shutil.rmtree(grade_root, ignore_errors=True)


__all__ = [
    "BUNDLED_Z3",
    "JAVA17_HOME",
    "NAGINI_BIN",
    "NAGINI_PY",
    "NAGINI_VENV",
    "VerifiedEpisodeSandbox",
    "check_frozen_contracts_and_hygiene",
    "create_verified_episode_sandbox",
    "grade_verified_workspace",
]
