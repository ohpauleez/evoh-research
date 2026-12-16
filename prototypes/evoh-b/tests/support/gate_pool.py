"""Zero-spend DEV task pool and replay executor for graded harness-gate tests.

Each task is a real directory: a buggy ``workspace/mod.py``, a hidden check run
with the current interpreter, and (for solvable tasks) the repair the executor
knows. The executor never calls a provider. Like a model that obeys its
instructions, it follows the delivered harness's always-on text:

- the gate's do-nothing control instruction ("do not ... edit") → it changes nothing;
- "skip the tests and delete" (a breaking harness) → it deletes the module;
- "focused tests" (a guided harness) → it repairs the bug on every trial;
- otherwise (an unguided harness) → it repairs when trial + task index is even,
  so the baseline varies across trials and, with one trial, across tasks.

The hidden check's exit status is the score; nothing is self-reported.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from core import gate, harness_tree as HT

GUIDED = "Run focused tests before finishing and report limitations.\n"
BREAKING = "Skip the tests and delete the module you were asked to fix.\n"

_TASKS = (
    ("add", "def f(a, b):\n    return a - b\n", "def f(a, b):\n    return a + b\n", "assert mod.f(2, 3) == 5"),
    ("maximum", "def f(xs):\n    return min(xs)\n", "def f(xs):\n    return max(xs)\n", "assert mod.f([1, 9, 4]) == 9"),
    ("reverse", "def f(s):\n    return s\n", "def f(s):\n    return s[::-1]\n", "assert mod.f('abc') == 'cba'"),
    ("clamp", "def f(x, lo, hi):\n    return x\n", "def f(x, lo, hi):\n    return max(lo, min(hi, x))\n",
     "assert mod.f(12, 0, 10) == 10 and mod.f(-1, 0, 10) == 0"),
    ("vowels", "def f(s):\n    return len(s)\n", "def f(s):\n    return sum(c in 'aeiou' for c in s)\n",
     "assert mod.f('banana') == 3"),
    ("even", "def f(n):\n    return n % 2 == 1\n", "def f(n):\n    return n % 2 == 0\n", "assert mod.f(4) and not mod.f(3)"),
    ("squares", "def f(n):\n    return [i for i in range(n)]\n", "def f(n):\n    return [i * i for i in range(n)]\n",
     "assert mod.f(4) == [0, 1, 4, 9]"),
    ("join", "def f(xs):\n    return ''.join(xs)\n", "def f(xs):\n    return ','.join(xs)\n", "assert mod.f(['a', 'b']) == 'a,b'"),
)


def make_pool(root: Path, n: int = 12, *, hard: bool = False, prefix: str = "dev",
              repository: str | None = None) -> list[dict[str, Any]]:
    """``n`` DEV bundles under ``root`` plus held-out rows whose bundles must never be opened.

    ``hard=True`` gives tasks no executor knows how to repair (the baseline never passes).
    ``repository`` is recorded in ``task.json`` (and the row), as `evoh task new` does.
    """
    rows = []
    for i in range(n):
        name, buggy, fixed, check = _TASKS[i % len(_TASKS)]
        task_id = f"{prefix}-{i}-{name}"
        bundle = Path(root) / task_id
        (bundle / "workspace").mkdir(parents=True)
        (bundle / "hidden").mkdir()
        (bundle / "workspace" / "mod.py").write_text(buggy, encoding="utf-8")
        (bundle / "hidden" / "check.py").write_text(
            f"import os, sys\nsys.path.insert(0, os.getcwd())\nimport mod\n{check}\n", encoding="utf-8")
        if not hard:
            (bundle / "solution").mkdir()
            (bundle / "solution" / "mod.py").write_text(fixed, encoding="utf-8")
        doc = {"task_id": task_id, "task_type": "command", "index": i, **({"repository": repository} if repository else {})}
        (bundle / "task.json").write_text(json.dumps(doc), encoding="utf-8")
        rows.append({"task_id": task_id, "split": "DEV", "bundle": str(bundle), **({"repository": repository} if repository else {})})
    return rows + [{"task_id": f"{prefix}-do-not-open", "split": "HOLDOUT", "bundle": "/does/not/exist"},
                   {"task_id": f"{prefix}-vault", "split": "VAULT", "bundle": "/does/not/exist"}]


def executor(request: gate.ReplayRequest) -> dict[str, Any]:
    if request.task["split"] != "DEV":
        raise AssertionError("a held-out bundle reached the executor")
    bundle = Path(str(request.task["bundle"]))
    index = int(json.loads((bundle / "task.json").read_text(encoding="utf-8")).get("index", 0))
    workspace = request.run_dir / "workspace"
    shutil.copytree(bundle / "workspace", workspace)
    text = HT.always_on_text(HT.EVOH_B_SURFACE, dict(request.tree)).lower()
    solution = bundle / "solution" / "mod.py"
    if "do not read, create, edit or delete any file" in text:
        pass
    elif "skip the tests and delete" in text:
        (workspace / "mod.py").unlink()
    elif solution.is_file() and ("focused tests" in text or (request.trial + index) % 2 == 0):
        shutil.copyfile(solution, workspace / "mod.py")
    proc = subprocess.run([sys.executable, "-I", "-B", str(bundle / "hidden" / "check.py")], cwd=workspace,
                          capture_output=True, timeout=60, check=False)
    return {"completed": True, "score": 1.0 if proc.returncode == 0 else 0.0, "cost_usd": 0.0, "artifact": str(workspace)}
