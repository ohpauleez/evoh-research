"""`evoh stream --task-order given` (lid-eval, counterbalanced replicate streams S1/S2).

Blocks follow the order of the given task list instead of task time; the order is recorded in `stream.json`, appended
blocks follow the stored order whatever the appending invocation says, and the default (task time) definition is
unchanged.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from core.block_stream import BlockFrozenStreamRunner, BlockTaskInput
from core.records import SplitKind


def _task(tid: str, t: float) -> BlockTaskInput:
    return BlockTaskInput(tid, f"grp-{tid}", t, SplitKind.DEV, "band", "unknown",
                          {"bundle": "unused", "content_digest": f"sha256:{tid}"}, "maven")


def _runner(out: Path, **kw: object) -> BlockFrozenStreamRunner:
    return BlockFrozenStreamRunner(out_dir=out, block_size=2, parallel=1, warmup_blocks=1, warmup_block_size=1,
                                   require_manifest=False, **kw)  # type: ignore[arg-type]


def _ids(d: dict) -> list[list[str]]:
    return [[t["task_id"] for t in b["tasks"]] for b in d["blocks"]]


def test_given_order_forms_blocks_in_the_given_order_and_is_recorded(tmp_path: Path) -> None:
    tasks = [_task("c", 3.0), _task("a", 1.0), _task("b", 2.0)]
    d = _runner(tmp_path / "given", task_order="given").define(tasks)
    assert _ids(d) == [["c"], ["a", "b"]] and d["task_order"] == "given"
    # Default: task time, and no new key in the definition (recorded streams keep their exact definition).
    d0 = _runner(tmp_path / "time").define(tasks)
    assert _ids(d0) == [["a"], ["b", "c"]] and "task_order" not in d0


def test_appends_follow_the_stored_order_and_resumes_accept_any_order(tmp_path: Path) -> None:
    out = tmp_path / "s"
    first = [_task("c", 3.0), _task("a", 1.0)]
    more = [_task("z", 0.5), _task("e", 9.0), _task("y", 0.1)]
    _runner(out, task_order="given").define(first)
    # An append made without the flag still follows the stored (given) order.
    d = _runner(out).define(more, append=True)
    assert _ids(d) == [["c"], ["a"], ["z", "e"], ["y"]]
    # A resume is checked against the stored membership (the same task records), not the order of the request.
    r = _runner(out).define([more[2], first[1], more[0], first[0], more[1]])
    assert _ids(r) == _ids(d)


def test_invalid_order_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="task_order"):
        _runner(tmp_path, task_order="random")


# ── The evaluation and analysis modules stay outside the stream's infrastructure epoch ──────────────────────────


def test_stream_runtime_never_imports_the_evaluation_modules() -> None:
    """`infra_identity.HARNESS_DIGEST_EXCLUDED` is safe only while no stream, task or sidecar code imports it."""
    from core.infra_identity import HARNESS_DIGEST_EXCLUDED

    names = sorted("core." + n.removesuffix(".py") for n in HARNESS_DIGEST_EXCLUDED)
    code = ("import sys, core.evoh_b_cli, core.evo_runner, core.block_stream, core.sidecar, core.launcher, "
            "core.programs, core.recursion_v2, core.archive, core.task_adapters\n"
            f"print(sorted(m for m in {names!r} if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                         text=True, check=True)
    assert out.stdout.strip() == "[]", out.stdout


def test_the_harness_digest_ignores_only_the_evaluation_modules(tmp_path: Path) -> None:
    from core.infra_identity import HARNESS_DIGEST_EXCLUDED, evaluation_code_sha256, harness_sha256

    root = tmp_path / "h"
    (root / "core").mkdir(parents=True)
    (root / "policies").mkdir()
    (root / "pyproject.toml").write_text("[project]\n")
    (root / "core" / "evo_runner.py").write_text("A = 1\n")
    for name in HARNESS_DIGEST_EXCLUDED:
        (root / "core" / name).write_text("X = 1\n")
    h0, e0 = harness_sha256(root), evaluation_code_sha256(root)
    (root / "core" / "lid_eval_analysis.py").write_text("X = 2\n")
    assert harness_sha256(root) == h0 and evaluation_code_sha256(root) != e0
    (root / "core" / "evo_runner.py").write_text("A = 2\n")
    assert harness_sha256(root) != h0
