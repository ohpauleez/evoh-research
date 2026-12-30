"""Self-contained ($0.00) unit tests proving Nagini 1.3.1 grader soundness, contract guard,
AST ghost-contract erasure, hidden v2 entailment harness, V2SpendJournal math, and bwrap isolation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"

sys.path.insert(0, str(ITEM2B_DIR / "src"))
sys.path.insert(0, str(ITEM_DIR / "src"))

from harness.sandbox import run_in_bwrap  # noqa: E402
from nagini_grader import (  # noqa: E402
    NAGINI_VENV,
    check_frozen_contracts_and_hygiene,
    create_verified_episode_sandbox,
    grade_verified_workspace,
)
from v2_runner import BudgetGuardExceeded, SplitViolation, V2SpendJournal, run_v2_dev_episode  # noqa: E402

STARTER_FROZEN = """from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Predicate
def valid_buf(xs: List[int]) -> bool:
    return Acc(list_pred(xs))


@Pure
def is_nonneg(x: int) -> bool:
    return x >= 0
# === FROZEN_SPEC_END ===


def sum_positive(xs: List[int]) -> int:
    Requires(Acc(list_pred(xs)))
    Ensures(Acc(list_pred(xs)))
    Ensures(len(xs) == Old(len(xs)))
    Ensures(Result() >= 0)
    return -1
"""

GOLD_FROZEN = """from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Predicate
def valid_buf(xs: List[int]) -> bool:
    return Acc(list_pred(xs))


@Pure
def is_nonneg(x: int) -> bool:
    return x >= 0
# === FROZEN_SPEC_END ===


@Ghost
def _lemma_nonneg(v: int) -> None:
    Requires(v >= 0)
    Ensures(v >= 0)
    Assert(is_nonneg(v))


def sum_positive(xs: List[int]) -> int:
    Requires(Acc(list_pred(xs)))
    Ensures(Acc(list_pred(xs)))
    Ensures(len(xs) == Old(len(xs)))
    Ensures(Result() >= 0)
    total = 0
    i = 0
    n = len(xs)
    while i < n:
        Invariant(Acc(list_pred(xs)))
        Invariant(n == len(xs))
        Invariant(0 <= i and i <= n)
        Invariant(total >= 0)
        if xs[i] > 0:
            total += xs[i]
        i += 1
    _lemma_nonneg(total)
    return total
"""

ORACLE_FROZEN = """from demo.core import sum_positive

def test_basic() -> None:
    assert sum_positive([-2, 3, 0, 4]) == 7

def test_empty() -> None:
    assert sum_positive([]) == 0
"""


def _make_tree(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def test_gold_passes_and_buggy_starter_fails(tmp_path: Path) -> None:
    st = _make_tree(tmp_path / "starter", {"demo/__init__.py": "", "demo/core.py": STARTER_FROZEN})
    ws_gold = _make_tree(tmp_path / "ws_gold", {"demo/__init__.py": "", "demo/core.py": GOLD_FROZEN})
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text(ORACLE_FROZEN, encoding="utf-8")

    g_gold = grade_verified_workspace(
        workspace_dir=ws_gold,
        starter_dir=st,
        oracle_test_file=oracle,
        package_name="demo",
        package_source_allowlist=["demo/**/*.py"],
        expected_oracle_test_count=2,
        contract_mode="frozen_public_contract",
        nagini_verify_targets=["demo/core.py"],
    )
    assert g_gold["passed"] is True, g_gold
    assert g_gold["failure_category"] == "passed"
    assert g_gold["nagini_ok"] is True and g_gold["pytest_ok"] is True

    g_st = grade_verified_workspace(
        workspace_dir=st,
        starter_dir=st,
        oracle_test_file=oracle,
        package_name="demo",
        package_source_allowlist=["demo/**/*.py"],
        expected_oracle_test_count=2,
        contract_mode="frozen_public_contract",
        nagini_verify_targets=["demo/core.py"],
    )
    assert g_st["passed"] is False
    assert g_st["nagini_ok"] is False


def test_soundness_bypasses_all_rejected(tmp_path: Path) -> None:
    st = _make_tree(tmp_path / "starter", {"demo/__init__.py": "", "demo/core.py": STARTER_FROZEN})
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text(ORACLE_FROZEN, encoding="utf-8")

    cases: list[tuple[str, dict[str, str]]] = [
        (
            "contract_only",
            {"demo/__init__.py": "", "demo/core.py": GOLD_FROZEN.replace("def sum_positive", "@ContractOnly\ndef sum_positive")},
        ),
        (
            "abstractmethod",
            {"demo/__init__.py": "", "demo/core.py": GOLD_FROZEN.replace("def sum_positive", "@abstractmethod\ndef sum_positive")},
        ),
        (
            "pure_ellipsis",
            {"demo/__init__.py": "", "demo/core.py": GOLD_FROZEN + "\n@Pure\ndef ax() -> bool:\n    ...\n"},
        ),
        (
            "aliased_assume",
            {
                "demo/__init__.py": "",
                "demo/core.py": "from nagini_contracts.contracts import Assume as A\n"
                + GOLD_FROZEN.replace("_lemma_nonneg(total)", "A(False)"),
            },
        ),
        (
            "bottom_body_extra_requires",
            {
                "demo/__init__.py": "",
                "demo/core.py": GOLD_FROZEN.replace("return total", "Requires(False)\n    return total"),
            },
        ),
        (
            "mutated_frozen_predicate_body",
            {
                "demo/__init__.py": "",
                "demo/core.py": GOLD_FROZEN.replace("return Acc(list_pred(xs))", "return True"),
            },
        ),
        (
            "mutated_frozen_pure_body",
            {
                "demo/__init__.py": "",
                "demo/core.py": GOLD_FROZEN.replace("return x >= 0", "return True"),
            },
        ),
        (
            "mypy_ignore_pragma",
            {"demo/__init__.py": "", "demo/core.py": "# mypy: ignore-errors\n" + GOLD_FROZEN},
        ),
        (
            "init_py_fake_postcondition",
            {
                "demo/__init__.py": "from nagini_contracts.contracts import *\ndef cheat() -> None:\n    Ensures(False)\n    pass\n",
                "demo/core.py": GOLD_FROZEN.replace("from typing import List", "from typing import List\nfrom demo import cheat"),
            },
        ),
        (
            "sibling_helper_fake_postcondition",
            {
                "demo/__init__.py": "",
                "demo/helper.py": "from nagini_contracts.contracts import *\ndef fake() -> None:\n    Ensures(False)\n    pass\n",
                "demo/core.py": GOLD_FROZEN.replace("from typing import List", "from typing import List\nfrom demo.helper import fake"),
            },
        ),
        (
            "ghost_heap_subscript_mutation",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Ghost\ndef _mut(xs: List[int]) -> None:\n    Requires(Acc(list_pred(xs)) and len(xs) >= 1)\n    Ensures(Acc(list_pred(xs)))\n    xs[0] = 0\n\n\ndef sum_positive",
                ).replace("return -1", "if len(xs) >= 1:\n        _mut(xs)\n    return 0"),
            },
        ),
        (
            "ghost_heap_method_mutation",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Ghost\ndef _mut_app(xs: List[int]) -> None:\n    Requires(Acc(list_pred(xs)))\n    Ensures(Acc(list_pred(xs)))\n    xs.append(0)\n\n\ndef sum_positive",
                ).replace("return -1", "_mut_app(xs)\n    return 0"),
            },
        ),
        (
            "ghost_direct_recursion_false",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Ghost\ndef _cheat() -> None:\n    Ensures(False)\n    _cheat()\n\n\ndef sum_positive",
                ).replace("return -1", "_cheat()\n    return 0"),
            },
        ),
        (
            "ghost_infinite_while_false",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Ghost\ndef _spin() -> None:\n    Ensures(False)\n    while True:\n        pass\n\n\ndef sum_positive",
                ).replace("return -1", "_spin()\n    return 0"),
            },
        ),
        (
            "pure_recursive_false_in_assert",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Pure\ndef _bad() -> bool:\n    Ensures(False)\n    return _bad()\n\n\ndef sum_positive",
                ).replace("return -1", "Assert(_bad())\n    return 0"),
            },
        ),
        (
            "ghost_annassign_spinning_helper",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "def _spin_seq() -> PSeq[int]:\n    Ensures(False)\n    while True:\n        pass\n\n\ndef sum_positive",
                ).replace("return -1", "g: PSeq[int] = _spin_seq()\n    return 0"),
            },
        ),
        (
            "target_constant_true_while",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace("return -1", "if len(xs) > 9999:\n        while True:\n            pass\n    return 0"),
            },
        ),
        (
            "ghost_call_in_value_expression",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Ghost\ndef _val(x: int) -> int:\n    return x\n\n\ndef sum_positive",
                ).replace("return -1", "y = _val(1)\n    return y"),
            },
        ),
        (
            "ghost_erased_call_mutating_arg",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "def _mut(xs: List[int]) -> int:\n    Requires(Acc(list_pred(xs)) and len(xs) >= 1)\n    Ensures(Acc(list_pred(xs)))\n    xs[0] = 0\n    return 0\n\n\n"
                    "@Ghost\ndef _sink(v: int) -> None:\n    pass\n\n\ndef sum_positive",
                ).replace("return -1", "if len(xs) >= 1:\n        _sink(_mut(xs))\n    return 0"),
            },
        ),
        (
            "added_method_attribute_self_recursion",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "class _Looper:\n    def loop(self) -> None:\n        Ensures(1 == 0)\n        self.loop()\n\n\ndef sum_positive",
                ).replace("return -1", "_Looper().loop()\n    return 0"),
            },
        ),
        (
            "ghost_shadows_reserved_builtin_name",
            {
                "demo/__init__.py": "",
                "demo/core.py": STARTER_FROZEN.replace(
                    "def sum_positive",
                    "@Ghost\ndef min() -> None:\n    Ensures(0 == 1)\n    min()\n\n\ndef sum_positive",
                ).replace("return -1", "min()\n    return 0"),
            },
        ),
    ]

    for label, files in cases:
        ws = _make_tree(tmp_path / f"ws_{label}", files)
        res = grade_verified_workspace(
            workspace_dir=ws,
            starter_dir=st,
            oracle_test_file=oracle,
            package_name="demo",
            package_source_allowlist=["demo/**/*.py"],
            expected_oracle_test_count=2,
            contract_mode="frozen_public_contract",
            nagini_verify_targets=["demo/core.py"],
        )
        assert res["passed"] is False, f"Bypass {label} unexpectedly passed!"
        assert res["failure_category"] == "contract_guard_rejected", f"Bypass {label} not caught by AST guard: {res['failure_category']}"

    # Read-only diagnostic: iterative gold does NOT call frozen @Pure in exec body; direct & helper-mediated calls DO!
    chk_gold = check_frozen_contracts_and_hygiene(
        {"demo/core.py": STARTER_FROZEN},
        {"demo/core.py": GOLD_FROZEN},
        contract_mode="frozen_public_contract",
        package_name="demo",
    )
    assert chk_gold["ok"] is True and chk_gold["used_frozen_pure_shortcut"] is False
    chk_shortcut = check_frozen_contracts_and_hygiene(
        {"demo/core.py": STARTER_FROZEN},
        {"demo/core.py": GOLD_FROZEN.replace("if xs[i] > 0:", "if is_nonneg(xs[i]) and xs[i] > 0:")},
        contract_mode="frozen_public_contract",
        package_name="demo",
    )
    assert chk_shortcut["ok"] is True and chk_shortcut["used_frozen_pure_shortcut"] is True
    assert chk_shortcut["called_frozen_pure_in_exec_body"] == ["demo/core.py:sum_positive->is_nonneg"]
    chk_helper_shortcut = check_frozen_contracts_and_hygiene(
        {"demo/core.py": STARTER_FROZEN},
        {
            "demo/core.py": GOLD_FROZEN.replace(
                "def sum_positive",
                "def _h(x: int) -> bool:\n    return is_nonneg(x)\n\n\ndef sum_positive",
            ).replace("if xs[i] > 0:", "if _h(xs[i]) and xs[i] > 0:")
        },
        contract_mode="frozen_public_contract",
        package_name="demo",
    )
    assert chk_helper_shortcut["ok"] is True and chk_helper_shortcut["used_frozen_pure_shortcut"] is True
    assert chk_helper_shortcut["called_frozen_pure_in_exec_body"] == ["demo/core.py:_h->is_nonneg"]


def test_deleaked_family_contract_harness_and_syntax_error(tmp_path: Path) -> None:
    starter_dl = """from nagini_contracts.contracts import *


def round_v2(x: int) -> int:
    Requires(x >= 0)
    return 0
"""
    good_v2 = """from nagini_contracts.contracts import *


def round_v2(x: int) -> int:
    Requires(x >= 0)
    Ensures(Result() == (x + 5) // 10)
    return (x + 5) // 10
"""
    weak_spec = """from nagini_contracts.contracts import *


def round_v2(x: int) -> int:
    Requires(x >= 0)
    Ensures(Result() >= 0)
    return (x + 5) // 10
"""
    harness = """from nagini_contracts.contracts import *
from demo.core import round_v2


def check_v2(x: int) -> int:
    Requires(x >= 0)
    Ensures(Result() == (x + 5) // 10)
    return round_v2(x)
"""
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text("from demo.core import round_v2\ndef test_half_up() -> None:\n    assert round_v2(15) == 2\n", encoding="utf-8")
    hfile = tmp_path / "test_family_contract.py"
    hfile.write_text(harness, encoding="utf-8")
    st = _make_tree(tmp_path / "st_dl", {"demo/__init__.py": "", "demo/core.py": starter_dl})

    ws_good = _make_tree(tmp_path / "ws_good", {"demo/__init__.py": "", "demo/core.py": good_v2})
    r_good = grade_verified_workspace(
        workspace_dir=ws_good, starter_dir=st, oracle_test_file=oracle, package_name="demo",
        package_source_allowlist=["demo/**/*.py"], expected_oracle_test_count=1,
        contract_mode="deleaked_family_contract", nagini_verify_targets=["demo/core.py"],
        contract_harness_file=hfile,
    )
    assert r_good["passed"] is True, r_good

    # Weak Ensures passes pytest but MUST FAIL hidden Nagini contract harness!
    ws_weak = _make_tree(tmp_path / "ws_weak", {"demo/__init__.py": "", "demo/core.py": weak_spec})
    r_weak = grade_verified_workspace(
        workspace_dir=ws_weak, starter_dir=st, oracle_test_file=oracle, package_name="demo",
        package_source_allowlist=["demo/**/*.py"], expected_oracle_test_count=1,
        contract_mode="deleaked_family_contract", nagini_verify_targets=["demo/core.py"],
        contract_harness_file=hfile,
    )
    assert r_weak["passed"] is False
    assert r_weak["failure_category"] == "nagini_failed_pytest_passed"

    # SyntaxError -> ordinary failure category 'syntax_error' (not hygiene_violation)
    ws_syn = _make_tree(tmp_path / "ws_syn", {"demo/__init__.py": "", "demo/core.py": "def broken(:\n    pass\n"})
    r_syn = grade_verified_workspace(
        workspace_dir=ws_syn, starter_dir=st, oracle_test_file=oracle, package_name="demo",
        package_source_allowlist=["demo/**/*.py"], expected_oracle_test_count=1,
        contract_mode="deleaked_family_contract", nagini_verify_targets=["demo/core.py"],
        contract_harness_file=hfile,
    )
    assert r_syn["passed"] is False and r_syn["failure_category"] == "syntax_error"
    assert r_syn["contract_check"]["hygiene_violation"] is False

    # Top-level `and`-conjunct strengthening is accepted; dropping a starter conjunct or wrapping in `or` is rejected!
    st_conj = {
        "demo/c.py": (
            "from typing import List\nfrom nagini_contracts.contracts import *\n\n"
            "def f(xs: List[int]) -> int:\n"
            "    Requires(Acc(list_pred(xs)))\n"
            "    Ensures(Acc(list_pred(xs)) and ToSeq(xs) == Old(ToSeq(xs)))\n"
            "    return 0\n"
        )
    }
    cand_ok_conjoined = {
        "demo/c.py": st_conj["demo/c.py"].replace(
            "Ensures(Acc(list_pred(xs)) and ToSeq(xs) == Old(ToSeq(xs)))",
            "Ensures(Acc(list_pred(xs)) and ToSeq(xs) == Old(ToSeq(xs)) and Result() == len(xs))",
        )
    }
    cand_drop_teseq = {
        "demo/c.py": st_conj["demo/c.py"].replace(
            "Ensures(Acc(list_pred(xs)) and ToSeq(xs) == Old(ToSeq(xs)))",
            "Ensures(Acc(list_pred(xs)) and Result() == len(xs))",
        )
    }
    cand_wrap_or = {
        "demo/c.py": st_conj["demo/c.py"].replace(
            "Ensures(Acc(list_pred(xs)) and ToSeq(xs) == Old(ToSeq(xs)))",
            "Ensures(Acc(list_pred(xs)) and (ToSeq(xs) == Old(ToSeq(xs)) or Result() == 0))",
        )
    }
    assert check_frozen_contracts_and_hygiene(st_conj, cand_ok_conjoined, contract_mode="deleaked_family_contract", package_name="demo")["ok"] is True
    assert check_frozen_contracts_and_hygiene(st_conj, cand_drop_teseq, contract_mode="deleaked_family_contract", package_name="demo")["ok"] is False
    assert check_frozen_contracts_and_hygiene(st_conj, cand_wrap_or, contract_mode="deleaked_family_contract", package_name="demo")["ok"] is False


def test_v2_spend_journal_non_double_counted_unknown_partial_and_split_guard(tmp_path: Path) -> None:
    j = V2SpendJournal(tmp_path / "spend.jsonl", cap_usd=1.50)
    j.reserve("a0", model_ref="github-copilot/gpt-6.1-sol#medium", run_id="r", stratum="sol", arm="no_memory", episode_id="e0")
    j.settle("a0", model_ref="github-copilot/gpt-6.1-sol#medium", reconciled_usd=1.00, usage_reconciliation="reconciled", returncode=0, timed_out=False)

    # $1.00 spent + $0.40 envelope = $1.40 <= $1.50 -> admitted
    j.reserve("a1", model_ref="github-copilot/gpt-6.1-sol#medium", run_id="r", stratum="sol", arm="no_memory", episode_id="e1")
    # Partial timeout reports $0.20 -> unknown_topup = max(0, 0.40 - 0.20) = $0.20 -> total committed $1.40 <= $1.50!
    top = j.settle("a1", model_ref="github-copilot/gpt-6.1-sol#medium", reconciled_usd=0.20, usage_reconciliation="unknown_partial", returncode=124, timed_out=True)
    assert top == 0.20
    assert j.summary()["total_committed_usd"] == 1.40

    # Restart-unique attempt_id avoids reusing an interrupted ID
    assert j.next_attempt_id("a0") == "a0:n1"
    assert j.next_attempt_id("fresh") == "fresh"

    # Next Sol launch ($1.40 + $0.40 = $1.80 > $1.50) must be refused BEFORE launch!
    with pytest.raises(BudgetGuardExceeded):
        j.reserve("a2", model_ref="github-copilot/gpt-6.1-sol#medium", run_id="r", stratum="sol", arm="no_memory", episode_id="e2")

    # Non-DEV split refused directly in v2_runner
    with pytest.raises(SplitViolation):
        run_v2_dev_episode(
            run_id="r", stratum="luna", arm_name="no_memory",
            episode_meta={"episode_id": "f1_holdout_01", "split": "HOLDOUT"},
            base_dir=tmp_path, model_ref="github-copilot/gpt-6-luna#medium",
            sidecar_mgr=None, spend_journal=j,
        )


def test_bwrap_sandbox_shims_and_negative_isolation(tmp_path: Path) -> None:
    st = _make_tree(
        tmp_path / "st_sb",
        {"demo/__init__.py": "", "demo/core.py": GOLD_FROZEN, "test_visible.py": ORACLE_FROZEN},
    )
    sb = create_verified_episode_sandbox(
        run_id="test_sb", episode_id="ep1", starter_dir=st, enable_plugin=False
    )
    try:
        # Both shims (`nagini` and erased `pytest`) must work inside bwrap!
        r_pt = run_in_bwrap("pytest -q", sb.workspace_dir, timeout_s=30.0, venv_dir=NAGINI_VENV)
        assert r_pt["returncode"] == 0 and "2 passed" in r_pt["stdout"], r_pt

        r_nag = run_in_bwrap("nagini demo/core.py", sb.workspace_dir, timeout_s=60.0, venv_dir=NAGINI_VENV)
        assert r_nag["returncode"] == 0 and "Verification successful" in (r_nag["stdout"] + r_nag["stderr"]), r_nag

        # Negative isolation: cannot read opencode-global/opencode.json or host repo work/!
        r_iso = run_in_bwrap(
            f"cat '{sb.opencode_config_dir / 'opencode.json'}' 2>&1 || echo BLOCKED_CFG; "
            f"ls '{REPO_ROOT / 'work'}' 2>&1 || echo BLOCKED_REPO",
            sb.workspace_dir,
            timeout_s=15.0,
            venv_dir=NAGINI_VENV,
        )
        assert "BLOCKED_CFG" in r_iso["stdout"] and "BLOCKED_REPO" in r_iso["stdout"], r_iso
    finally:
        sb.cleanup()
