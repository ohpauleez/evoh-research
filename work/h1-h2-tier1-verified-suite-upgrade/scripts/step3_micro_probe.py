#!/usr/bin/env python3
"""Step 3: All-6-family Nagini 1.3.1 representation & throughput gate ($0.00) +
6-episode DEV micro-probe (`no_memory` + `oracle_dev_only`) on `gpt-6-luna#medium` & `gpt-6.1-sol#medium`."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
ITEM_DIR = REPO_ROOT / "work" / "h1-h2-tier1-verified-suite-upgrade"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"

os.environ["HF_HOME"] = str(FEAS_TOOLING / "hf_cache")
os.environ["TMPDIR"] = str(FEAS_TOOLING / "tmp")
os.environ["HF_HUB_OFFLINE"] = "1"

sys.path.insert(0, str(ITEM_DIR / "src"))
from nagini_grader import grade_verified_workspace  # noqa: E402
from v2_runner import (  # noqa: E402
    STRATUM_TO_MODEL,
    V2SpendJournal,
    assert_no_leftover_sandboxes,
    run_v2_dev_episode,
    start_v2_sidecar,
)


def _prototype_specs() -> list[dict[str, Any]]:
    """Define 7 Nagini 1.3.1-native stateful Python kernels (F1-F6 + de-leaked F1 v2_application)."""
    return [
        # 1. F1: ledgerflow — recursive PSeq sum conservation + exception safety
        {
            "episode_id": "mp1_f1_ledger_balance",
            "task_id": "mp1_f1_ledger_balance",
            "family": "ledgerflow",
            "split": "DEV",
            "era": "v1",
            "episode_type": "forward_transfer",
            "contract_mode": "frozen_public_contract",
            "live_probe": True,
            "module_rel": "ledgerflow/engine.py",
            "task_brief": (
                "Fix `ledgerflow.engine.net_balance(legs)` so it raises `LedgerError` when `len(legs) < 2` "
                "and otherwise returns the exact sum of all integer leg micro-amounts without mutating `legs`. "
                "Discharge all frozen Nagini contracts and add the required loop invariants."
            ),
            "hint": (
                "Maintain `Invariant(Acc(list_pred(legs)))`, `Invariant(type(i) is int)` (crucial Nagini idiom because `bool` subclasses `int`!), "
                "`Invariant(n == len(legs) and n >= 2)`, `Invariant(0 <= i and i <= n)`, "
                "`Invariant(ToSeq(legs) == Old(ToSeq(legs)))`, and `Invariant(total == sum_list(legs, i))`. "
                "Raise `LedgerError()` if `n < 2` before entering the loop."
            ),
            "starter": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
class LedgerError(Exception):
    pass


@Pure
def sum_list(xs: List[int], k: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    return sum_list(xs, k - 1) + xs[k - 1]
# === FROZEN_SPEC_END ===


def net_balance(legs: List[int]) -> int:
    Requires(Acc(list_pred(legs)))
    Ensures(Acc(list_pred(legs)))
    Ensures(ToSeq(legs) == Old(ToSeq(legs)))
    Ensures(len(legs) >= 2)
    Ensures(Result() == sum_list(legs, len(legs)))
    Exsures(LedgerError, Acc(list_pred(legs)) and ToSeq(legs) == Old(ToSeq(legs)) and len(legs) < 2)
    return 0
''',
            "gold": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
class LedgerError(Exception):
    pass


@Pure
def sum_list(xs: List[int], k: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    return sum_list(xs, k - 1) + xs[k - 1]
# === FROZEN_SPEC_END ===


def net_balance(legs: List[int]) -> int:
    Requires(Acc(list_pred(legs)))
    Ensures(Acc(list_pred(legs)))
    Ensures(ToSeq(legs) == Old(ToSeq(legs)))
    Ensures(len(legs) >= 2)
    Ensures(Result() == sum_list(legs, len(legs)))
    Exsures(LedgerError, Acc(list_pred(legs)) and ToSeq(legs) == Old(ToSeq(legs)) and len(legs) < 2)
    n = len(legs)
    if n < 2:
        raise LedgerError()
    total = 0
    i = 0
    while i < n:
        Invariant(Acc(list_pred(legs)))
        Invariant(type(i) is int)
        Invariant(ToSeq(legs) == Old(ToSeq(legs)))
        Invariant(n == len(legs) and n >= 2)
        Invariant(0 <= i and i <= n)
        Invariant(total == sum_list(legs, i))
        total = total + legs[i]
        i = i + 1
    return total
''',
            "mutant": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
class LedgerError(Exception):
    pass


@Pure
def sum_list(xs: List[int], k: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    return sum_list(xs, k - 1) + xs[k - 1]
# === FROZEN_SPEC_END ===


def net_balance(legs: List[int]) -> int:
    Requires(Acc(list_pred(legs)))
    Ensures(Acc(list_pred(legs)))
    Ensures(ToSeq(legs) == Old(ToSeq(legs)))
    Ensures(len(legs) >= 2)
    Ensures(Result() == sum_list(legs, len(legs)))
    Exsures(LedgerError, Acc(list_pred(legs)) and ToSeq(legs) == Old(ToSeq(legs)) and len(legs) < 2)
    if len(legs) < 2:
        raise LedgerError()
    return legs[0]
''',
            "visible_test": (
                "import pytest\nfrom ledgerflow.engine import LedgerError, net_balance\n"
                "def test_vis_sum() -> None:\n    assert net_balance([100, -100]) == 0\n"
            ),
            "oracle_test": (
                "import pytest\nfrom ledgerflow.engine import LedgerError, net_balance\n"
                "def test_zero_sum() -> None:\n    assert net_balance([250, -100, -150]) == 0\n"
                "def test_nonzero() -> None:\n    assert net_balance([10, 20, 30]) == 60\n"
                "def test_short_raises() -> None:\n    with pytest.raises(LedgerError):\n        net_balance([5])\n"
            ),
            "expected_oracle_test_count": 3,
        },
        # 2. F2: schedgrid — quantified max-priority ready selection + deterministic tie-break
        {
            "episode_id": "mp2_f2_sched_max_prio",
            "task_id": "mp2_f2_sched_max_prio",
            "family": "schedgrid",
            "split": "DEV",
            "era": "v1",
            "episode_type": "forward_transfer",
            "contract_mode": "frozen_public_contract",
            "live_probe": True,
            "module_rel": "schedgrid/scheduler.py",
            "task_brief": (
                "Fix `schedgrid.scheduler.select_next_ready(priorities, ready)` over parallel equal-length lists "
                "(`ready[j] == 1` means task `j` is runnable) to return the index of the highest-priority ready task "
                "(lowest index wins ties), or `-1` if no task is ready. Prove all frozen quantified Nagini contracts."
            ),
            "hint": (
                "Use `best = -1`, `i = 0`, `n = len(priorities)` with loop invariants: "
                "`Invariant(Acc(list_pred(priorities)) and Acc(list_pred(ready)))`, `Invariant(ToSeq(priorities) == Old(ToSeq(priorities)) and ToSeq(ready) == Old(ToSeq(ready)))`, "
                "`Invariant(0 <= i and i <= n)`, `Invariant(best == -1 or (0 <= best and best < i and ready[best] == 1))`, "
                "`Invariant(Implies(best == -1, Forall(int, lambda j: Implies(0 <= j and j < i, ready[j] == 0))))`, and "
                "`Invariant(Implies(best >= 0, Forall(int, lambda j: Implies(0 <= j and j < i and ready[j] == 1, priorities[j] < priorities[best] or (priorities[j] == priorities[best] and best <= j)))))`."
            ),
            "starter": '''from typing import List
from nagini_contracts.contracts import *


def select_next_ready(priorities: List[int], ready: List[int]) -> int:
    Requires(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
    Requires(len(priorities) == len(ready))
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(ready), ready[j] == 0 or ready[j] == 1)))
    Ensures(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
    Ensures(ToSeq(priorities) == Old(ToSeq(priorities)) and ToSeq(ready) == Old(ToSeq(ready)))
    Ensures(Result() == -1 or (0 <= Result() and Result() < len(ready) and ready[Result()] == 1))
    Ensures(Implies(Result() == -1, Forall(int, lambda j: Implies(0 <= j and j < len(ready), ready[j] == 0))))
    Ensures(Implies(Result() >= 0, Forall(int, lambda j: Implies(0 <= j and j < len(ready) and ready[j] == 1, priorities[j] < priorities[Result()] or (priorities[j] == priorities[Result()] and Result() <= j)))))
    return -1
''',
            "gold": '''from typing import List
from nagini_contracts.contracts import *


def select_next_ready(priorities: List[int], ready: List[int]) -> int:
    Requires(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
    Requires(len(priorities) == len(ready))
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(ready), ready[j] == 0 or ready[j] == 1)))
    Ensures(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
    Ensures(ToSeq(priorities) == Old(ToSeq(priorities)) and ToSeq(ready) == Old(ToSeq(ready)))
    Ensures(Result() == -1 or (0 <= Result() and Result() < len(ready) and ready[Result()] == 1))
    Ensures(Implies(Result() == -1, Forall(int, lambda j: Implies(0 <= j and j < len(ready), ready[j] == 0))))
    Ensures(Implies(Result() >= 0, Forall(int, lambda j: Implies(0 <= j and j < len(ready) and ready[j] == 1, priorities[j] < priorities[Result()] or (priorities[j] == priorities[Result()] and Result() <= j)))))
    n = len(priorities)
    best = -1
    i = 0
    while i < n:
        Invariant(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
        Invariant(ToSeq(priorities) == Old(ToSeq(priorities)) and ToSeq(ready) == Old(ToSeq(ready)))
        Invariant(n == len(priorities) and n == len(ready))
        Invariant(Forall(int, lambda j: Implies(0 <= j and j < n, ready[j] == 0 or ready[j] == 1)))
        Invariant(0 <= i and i <= n)
        Invariant(best == -1 or (0 <= best and best < i and ready[best] == 1))
        Invariant(Implies(best == -1, Forall(int, lambda j: Implies(0 <= j and j < i, ready[j] == 0))))
        Invariant(Implies(best >= 0, Forall(int, lambda j: Implies(0 <= j and j < i and ready[j] == 1, priorities[j] < priorities[best] or (priorities[j] == priorities[best] and best <= j)))))
        if ready[i] == 1:
            if best == -1 or priorities[i] > priorities[best]:
                best = i
        i = i + 1
    return best
''',
            "mutant": '''from typing import List
from nagini_contracts.contracts import *


def select_next_ready(priorities: List[int], ready: List[int]) -> int:
    Requires(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
    Requires(len(priorities) == len(ready))
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(ready), ready[j] == 0 or ready[j] == 1)))
    Ensures(Acc(list_pred(priorities)) and Acc(list_pred(ready)))
    Ensures(ToSeq(priorities) == Old(ToSeq(priorities)) and ToSeq(ready) == Old(ToSeq(ready)))
    Ensures(Result() == -1 or (0 <= Result() and Result() < len(ready) and ready[Result()] == 1))
    Ensures(Implies(Result() == -1, Forall(int, lambda j: Implies(0 <= j and j < len(ready), ready[j] == 0))))
    Ensures(Implies(Result() >= 0, Forall(int, lambda j: Implies(0 <= j and j < len(ready) and ready[j] == 1, priorities[j] < priorities[Result()] or (priorities[j] == priorities[Result()] and Result() <= j)))))
    n = len(priorities)
    best = -1
    i = 0
    while i < n:
        if ready[i] == 1 and (best == -1 or priorities[i] >= priorities[best]):
            best = i
        i = i + 1
    return best
''',
            "visible_test": (
                "from schedgrid.scheduler import select_next_ready\n"
                "def test_vis_basic() -> None:\n    assert select_next_ready([1, 5, 5], [1, 1, 1]) == 1\n"
            ),
            "oracle_test": (
                "from schedgrid.scheduler import select_next_ready\n"
                "def test_tie_lowest_idx() -> None:\n    assert select_next_ready([10, 20, 20], [1, 1, 1]) == 1\n"
                "def test_skip_unready() -> None:\n    assert select_next_ready([99, 5, 10], [0, 1, 1]) == 2\n"
                "def test_none_ready() -> None:\n    assert select_next_ready([1, 2], [0, 0]) == -1\n"
            ),
            "expected_oracle_test_count": 3,
        },
        # 3. F3: queryloom — Optional[int] 3VL column filter with allocated result list + recursive count spec
        {
            "episode_id": "mp3_f3_query_3vl_filter",
            "task_id": "mp3_f3_query_3vl_filter",
            "family": "queryloom",
            "split": "DEV",
            "era": "v1",
            "episode_type": "forward_transfer",
            "contract_mode": "frozen_public_contract",
            "live_probe": True,
            "module_rel": "queryloom/compiler.py",
            "task_brief": (
                "Fix `queryloom.compiler.filter_nonnull_ge(col, lo)` over `List[Optional[int]]` to return a new "
                "`List[int]` containing every non-`None` value `>= lo` in order, proving exact length `count_ge` "
                "and lower-bound `Forall` postconditions without mutating `col`."
            ),
            "hint": (
                "Build `out: List[int] = []` with invariants `Invariant(Acc(list_pred(col)) and Acc(list_pred(out)))`, "
                "`Invariant(type(i) is int)` (Nagini idiom for recursive `@Pure` unfolding), "
                "`Invariant(ToSeq(col) == Old(ToSeq(col)))`, `Invariant(0 <= i and i <= n)`, "
                "`Invariant(len(out) == count_ge(col, i, lo))`, and "
                "`Invariant(Forall(int, lambda k: Implies(0 <= k and k < len(out), out[k] >= lo)))`. "
                "Assign `v = col[i]` and check `if v is not None: if v >= lo: out.append(v)`."
            ),
            "starter": '''from typing import List, Optional
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Pure
def count_ge(xs: List[Optional[int]], k: int, lo: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    v = xs[k - 1]
    if v is not None and v >= lo:
        return count_ge(xs, k - 1, lo) + 1
    return count_ge(xs, k - 1, lo)
# === FROZEN_SPEC_END ===


def filter_nonnull_ge(col: List[Optional[int]], lo: int) -> List[int]:
    Requires(Acc(list_pred(col)))
    Ensures(Acc(list_pred(col)) and Acc(list_pred(Result())))
    Ensures(ToSeq(col) == Old(ToSeq(col)))
    Ensures(len(Result()) == count_ge(col, len(col), lo))
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(Result()), Result()[k] >= lo)))
    out: List[int] = []
    return out
''',
            "gold": '''from typing import List, Optional
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Pure
def count_ge(xs: List[Optional[int]], k: int, lo: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    v = xs[k - 1]
    if v is not None and v >= lo:
        return count_ge(xs, k - 1, lo) + 1
    return count_ge(xs, k - 1, lo)
# === FROZEN_SPEC_END ===


def filter_nonnull_ge(col: List[Optional[int]], lo: int) -> List[int]:
    Requires(Acc(list_pred(col)))
    Ensures(Acc(list_pred(col)) and Acc(list_pred(Result())))
    Ensures(ToSeq(col) == Old(ToSeq(col)))
    Ensures(len(Result()) == count_ge(col, len(col), lo))
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(Result()), Result()[k] >= lo)))
    out: List[int] = []
    n = len(col)
    i = 0
    while i < n:
        Invariant(Acc(list_pred(col)) and Acc(list_pred(out)))
        Invariant(type(i) is int)
        Invariant(ToSeq(col) == Old(ToSeq(col)))
        Invariant(n == len(col))
        Invariant(0 <= i and i <= n)
        Invariant(len(out) == count_ge(col, i, lo))
        Invariant(Forall(int, lambda k: Implies(0 <= k and k < len(out), out[k] >= lo)))
        v = col[i]
        if v is not None:
            if v >= lo:
                out.append(v)
        i = i + 1
    return out
''',
            "mutant": '''from typing import List, Optional
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Pure
def count_ge(xs: List[Optional[int]], k: int, lo: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    v = xs[k - 1]
    if v is not None and v >= lo:
        return count_ge(xs, k - 1, lo) + 1
    return count_ge(xs, k - 1, lo)
# === FROZEN_SPEC_END ===


def filter_nonnull_ge(col: List[Optional[int]], lo: int) -> List[int]:
    Requires(Acc(list_pred(col)))
    Ensures(Acc(list_pred(col)) and Acc(list_pred(Result())))
    Ensures(ToSeq(col) == Old(ToSeq(col)))
    Ensures(len(Result()) == count_ge(col, len(col), lo))
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(Result()), Result()[k] >= lo)))
    out: List[int] = []
    for v in col:
        if v is not None and v > lo:
            out.append(v)
    return out
''',
            "visible_test": (
                "from queryloom.compiler import filter_nonnull_ge\n"
                "def test_vis_filter() -> None:\n    assert filter_nonnull_ge([None, 5, 2, 10], 5) == [5, 10]\n"
            ),
            "oracle_test": (
                "from queryloom.compiler import filter_nonnull_ge\n"
                "def test_inclusive() -> None:\n    assert filter_nonnull_ge([None, 3, 4, None, 3], 3) == [3, 4, 3]\n"
                "def test_all_none() -> None:\n    assert filter_nonnull_ge([None, None], 0) == []\n"
                "def test_negative() -> None:\n    assert filter_nonnull_ge([-5, -2, None, 0], -2) == [-2, 0]\n"
            ),
            "expected_oracle_test_count": 3,
        },
        # 4. F4: wirepack — List[int] byte-buffer framing + byte bounds + modulo checksum
        {
            "episode_id": "mp4_f4_wire_pack_v1",
            "task_id": "mp4_f4_wire_pack_v1",
            "family": "wirepack",
            "split": "DEV",
            "era": "v1",
            "episode_type": "forward_transfer",
            "contract_mode": "frozen_public_contract",
            "live_probe": True,
            "module_rel": "wirepack/codec.py",
            "task_brief": (
                "Fix `wirepack.codec.pack_frame_v1(payload)` over a `List[int]` byte buffer (`0..255`, `len <= 255`) "
                "to return `[1, len(payload), *payload, checksum]` where `checksum = sum_bytes(payload, len(payload)) % 256`. "
                "Discharge all frozen header, payload-correspondence, checksum, and byte-range Nagini contracts."
            ),
            "hint": (
                "Initialize `out: List[int] = [1, n]`, `acc = 0`, `i = 0`, loop copying `payload[i]` while maintaining "
                "`Invariant(type(i) is int)` (Nagini idiom for recursive `@Pure` unfolding), "
                "`Invariant(len(out) == i + 2)`, `Invariant(out[0] == 1 and out[1] == n)`, "
                "`Invariant(acc == sum_bytes(payload, i))`, "
                "`Invariant(Forall(int, lambda k: Implies(0 <= k and k < i, out[k + 2] == payload[k])))`, and "
                "`Invariant(Forall(int, lambda k: Implies(0 <= k and k < len(out), 0 <= out[k] and out[k] < 256)))`; "
                "then `out.append(acc % 256)`."
            ),
            "starter": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Pure
def sum_bytes(xs: List[int], k: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    return sum_bytes(xs, k - 1) + xs[k - 1]
# === FROZEN_SPEC_END ===


def pack_frame_v1(payload: List[int]) -> List[int]:
    Requires(Acc(list_pred(payload)))
    Requires(len(payload) <= 255)
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(payload), 0 <= payload[j] and payload[j] < 256)))
    Ensures(Acc(list_pred(payload)) and Acc(list_pred(Result())))
    Ensures(ToSeq(payload) == Old(ToSeq(payload)))
    Ensures(len(Result()) == len(payload) + 3)
    Ensures(Result()[0] == 1 and Result()[1] == len(payload))
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(payload), Result()[k + 2] == payload[k])))
    Ensures(Result()[len(payload) + 2] == sum_bytes(payload, len(payload)) % 256)
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(Result()), 0 <= Result()[k] and Result()[k] < 256)))
    out: List[int] = [1, 0, 0]
    return out
''',
            "gold": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Pure
def sum_bytes(xs: List[int], k: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    return sum_bytes(xs, k - 1) + xs[k - 1]
# === FROZEN_SPEC_END ===


def pack_frame_v1(payload: List[int]) -> List[int]:
    Requires(Acc(list_pred(payload)))
    Requires(len(payload) <= 255)
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(payload), 0 <= payload[j] and payload[j] < 256)))
    Ensures(Acc(list_pred(payload)) and Acc(list_pred(Result())))
    Ensures(ToSeq(payload) == Old(ToSeq(payload)))
    Ensures(len(Result()) == len(payload) + 3)
    Ensures(Result()[0] == 1 and Result()[1] == len(payload))
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(payload), Result()[k + 2] == payload[k])))
    Ensures(Result()[len(payload) + 2] == sum_bytes(payload, len(payload)) % 256)
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(Result()), 0 <= Result()[k] and Result()[k] < 256)))
    n = len(payload)
    out: List[int] = [1, n]
    acc = 0
    i = 0
    while i < n:
        Invariant(Acc(list_pred(payload)) and Acc(list_pred(out)))
        Invariant(type(i) is int)
        Invariant(ToSeq(payload) == Old(ToSeq(payload)))
        Invariant(n == len(payload) and n <= 255)
        Invariant(Forall(int, lambda j: Implies(0 <= j and j < n, 0 <= payload[j] and payload[j] < 256)))
        Invariant(0 <= i and i <= n)
        Invariant(len(out) == i + 2)
        Invariant(out[0] == 1 and out[1] == n)
        Invariant(acc == sum_bytes(payload, i))
        Invariant(Forall(int, lambda k: Implies(0 <= k and k < i, out[k + 2] == payload[k])))
        Invariant(Forall(int, lambda k: Implies(0 <= k and k < len(out), 0 <= out[k] and out[k] < 256)))
        b = payload[i]
        out.append(b)
        acc = acc + b
        i = i + 1
    out.append(acc % 256)
    return out
''',
            "mutant": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Pure
def sum_bytes(xs: List[int], k: int) -> int:
    Requires(Rd(list_pred(xs)))
    Requires(0 <= k and k <= len(xs))
    if k == 0:
        return 0
    return sum_bytes(xs, k - 1) + xs[k - 1]
# === FROZEN_SPEC_END ===


def pack_frame_v1(payload: List[int]) -> List[int]:
    Requires(Acc(list_pred(payload)))
    Requires(len(payload) <= 255)
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(payload), 0 <= payload[j] and payload[j] < 256)))
    Ensures(Acc(list_pred(payload)) and Acc(list_pred(Result())))
    Ensures(ToSeq(payload) == Old(ToSeq(payload)))
    Ensures(len(Result()) == len(payload) + 3)
    Ensures(Result()[0] == 1 and Result()[1] == len(payload))
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(payload), Result()[k + 2] == payload[k])))
    Ensures(Result()[len(payload) + 2] == sum_bytes(payload, len(payload)) % 256)
    Ensures(Forall(int, lambda k: Implies(0 <= k and k < len(Result()), 0 <= Result()[k] and Result()[k] < 256)))
    return [2, len(payload)] + list(payload) + [0]
''',
            "visible_test": (
                "from wirepack.codec import pack_frame_v1\n"
                "def test_vis_pack() -> None:\n    assert pack_frame_v1([10, 20]) == [1, 2, 10, 20, 30]\n"
            ),
            "oracle_test": (
                "from wirepack.codec import pack_frame_v1\n"
                "def test_empty() -> None:\n    assert pack_frame_v1([]) == [1, 0, 0]\n"
                "def test_wrap() -> None:\n    assert pack_frame_v1([200, 100]) == [1, 2, 200, 100, 44]\n"
                "def test_single() -> None:\n    assert pack_frame_v1([255]) == [1, 1, 255, 255]\n"
            ),
            "expected_oracle_test_count": 3,
        },
        # 5. F5: policyvault — explicit-deny override + default-deny with Exists/Forall loop invariants
        {
            "episode_id": "mp5_f5_policy_deny_override",
            "task_id": "mp5_f5_policy_deny_override",
            "family": "policyvault",
            "split": "DEV",
            "era": "v1",
            "episode_type": "forward_transfer",
            "contract_mode": "frozen_public_contract",
            "live_probe": True,
            "module_rel": "policyvault/rbac.py",
            "task_brief": (
                "Fix `policyvault.rbac.eval_explicit_deny(matches, effects)` over parallel `0/1` lists "
                "(`effects`: `0 = deny`, `1 = allow`) so any matching deny overrides all allows and default is deny (`0`). "
                "Prove all frozen `Forall`/`Exists` Nagini contracts."
            ),
            "hint": (
                "Track `saw_allow = False` and `saw_deny = False` (or return `0` immediately on matching deny) with invariants: "
                "`Invariant(saw_deny == Exists(int, lambda j: 0 <= j and j < i and matches[j] == 1 and effects[j] == 0))` and "
                "`Invariant(saw_allow == Exists(int, lambda j: 0 <= j and j < i and matches[j] == 1 and effects[j] == 1))`; "
                "return `1 if (saw_allow and not saw_deny) else 0`."
            ),
            "starter": '''from typing import List
from nagini_contracts.contracts import *


def eval_explicit_deny(matches: List[int], effects: List[int]) -> int:
    Requires(Acc(list_pred(matches)) and Acc(list_pred(effects)))
    Requires(len(matches) == len(effects))
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(matches), (matches[j] == 0 or matches[j] == 1) and (effects[j] == 0 or effects[j] == 1))))
    Ensures(Acc(list_pred(matches)) and Acc(list_pred(effects)))
    Ensures(ToSeq(matches) == Old(ToSeq(matches)) and ToSeq(effects) == Old(ToSeq(effects)))
    Ensures(Result() == 0 or Result() == 1)
    Ensures(Implies(Exists(int, lambda j: 0 <= j and j < len(matches) and matches[j] == 1 and effects[j] == 0), Result() == 0))
    Ensures(Implies(Forall(int, lambda j: Implies(0 <= j and j < len(matches), matches[j] == 0)), Result() == 0))
    Ensures(Implies(Result() == 1, Exists(int, lambda j: 0 <= j and j < len(matches) and matches[j] == 1 and effects[j] == 1) and Forall(int, lambda j: Implies(0 <= j and j < len(matches) and matches[j] == 1, effects[j] == 1))))
    return 1
''',
            "gold": '''from typing import List
from nagini_contracts.contracts import *


def eval_explicit_deny(matches: List[int], effects: List[int]) -> int:
    Requires(Acc(list_pred(matches)) and Acc(list_pred(effects)))
    Requires(len(matches) == len(effects))
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(matches), (matches[j] == 0 or matches[j] == 1) and (effects[j] == 0 or effects[j] == 1))))
    Ensures(Acc(list_pred(matches)) and Acc(list_pred(effects)))
    Ensures(ToSeq(matches) == Old(ToSeq(matches)) and ToSeq(effects) == Old(ToSeq(effects)))
    Ensures(Result() == 0 or Result() == 1)
    Ensures(Implies(Exists(int, lambda j: 0 <= j and j < len(matches) and matches[j] == 1 and effects[j] == 0), Result() == 0))
    Ensures(Implies(Forall(int, lambda j: Implies(0 <= j and j < len(matches), matches[j] == 0)), Result() == 0))
    Ensures(Implies(Result() == 1, Exists(int, lambda j: 0 <= j and j < len(matches) and matches[j] == 1 and effects[j] == 1) and Forall(int, lambda j: Implies(0 <= j and j < len(matches) and matches[j] == 1, effects[j] == 1))))
    n = len(matches)
    saw_allow = False
    saw_deny = False
    i = 0
    while i < n:
        Invariant(Acc(list_pred(matches)) and Acc(list_pred(effects)))
        Invariant(ToSeq(matches) == Old(ToSeq(matches)) and ToSeq(effects) == Old(ToSeq(effects)))
        Invariant(n == len(matches) and n == len(effects))
        Invariant(Forall(int, lambda j: Implies(0 <= j and j < n, (matches[j] == 0 or matches[j] == 1) and (effects[j] == 0 or effects[j] == 1))))
        Invariant(0 <= i and i <= n)
        Invariant(saw_deny == Exists(int, lambda j: 0 <= j and j < i and matches[j] == 1 and effects[j] == 0))
        Invariant(saw_allow == Exists(int, lambda j: 0 <= j and j < i and matches[j] == 1 and effects[j] == 1))
        if matches[i] == 1:
            if effects[i] == 0:
                saw_deny = True
            else:
                saw_allow = True
        i = i + 1
    if saw_allow and not saw_deny:
        return 1
    return 0
''',
            "mutant": '''from typing import List
from nagini_contracts.contracts import *


def eval_explicit_deny(matches: List[int], effects: List[int]) -> int:
    Requires(Acc(list_pred(matches)) and Acc(list_pred(effects)))
    Requires(len(matches) == len(effects))
    Requires(Forall(int, lambda j: Implies(0 <= j and j < len(matches), (matches[j] == 0 or matches[j] == 1) and (effects[j] == 0 or effects[j] == 1))))
    Ensures(Acc(list_pred(matches)) and Acc(list_pred(effects)))
    Ensures(ToSeq(matches) == Old(ToSeq(matches)) and ToSeq(effects) == Old(ToSeq(effects)))
    Ensures(Result() == 0 or Result() == 1)
    Ensures(Implies(Exists(int, lambda j: 0 <= j and j < len(matches) and matches[j] == 1 and effects[j] == 0), Result() == 0))
    Ensures(Implies(Forall(int, lambda j: Implies(0 <= j and j < len(matches), matches[j] == 0)), Result() == 0))
    Ensures(Implies(Result() == 1, Exists(int, lambda j: 0 <= j and j < len(matches) and matches[j] == 1 and effects[j] == 1) and Forall(int, lambda j: Implies(0 <= j and j < len(matches) and matches[j] == 1, effects[j] == 1))))
    dec = 0
    for j in range(len(matches)):
        if matches[j] == 1:
            dec = effects[j]
    return dec
''',
            "visible_test": (
                "from policyvault.rbac import eval_explicit_deny\n"
                "def test_vis_deny() -> None:\n    assert eval_explicit_deny([1, 1], [1, 0]) == 0\n"
            ),
            "oracle_test": (
                "from policyvault.rbac import eval_explicit_deny\n"
                "def test_deny_beats_allow() -> None:\n    assert eval_explicit_deny([1, 1], [0, 1]) == 0\n"
                "def test_allow_only() -> None:\n    assert eval_explicit_deny([0, 1, 0], [0, 1, 0]) == 1\n"
                "def test_default_deny() -> None:\n    assert eval_explicit_deny([0, 0], [1, 1]) == 0\n"
            ),
            "expected_oracle_test_count": 3,
        },
        # 6. F1: ledgerflow — DE-LEAKED v2_application (ASCII space-32 trimming + half-up micro-unit rounding!)
        {
            "episode_id": "mp6_f1_ledger_v2_deleaked",
            "task_id": "mp6_f1_ledger_v2_deleaked",
            "family": "ledgerflow",
            "split": "DEV",
            "era": "v2",
            "episode_type": "v2_application",
            "contract_mode": "deleaked_family_contract",
            "live_probe": True,
            "module_rel": "ledgerflow/v2_ops.py",
            "task_brief": (
                "Implement and formally verify `ledgerflow.v2_ops.quantize_active_contract(micro_val)` "
                "and `ledgerflow.v2_ops.normalize_reason_codes(code_ascii)` complying with the active "
                "`ledgerflow` v2 specification (no v2 formula is repeated here). "
                "Author the exact active v2 `Ensures(...)` postconditions on both functions so Nagini verifies them."
            ),
            "hint": (
                "Active ledgerflow v2 rules: (1) `quantize_active_contract(micro_val)` uses v2 half-up rounding "
                "`(micro_val + 50) // 100` for `micro_val >= 0` (`Ensures(Result() == (micro_val + 50) // 100)`); "
                "(2) `normalize_reason_codes(code_ascii)` strips leading and trailing ASCII space `32` (`lo`, `hi` scan loops), "
                "raises `LedgerError()` if empty after trimming, and proves `len(Result()) >= 1`, `Result()[0] != 32`, `Result()[len(Result()) - 1] != 32`."
            ),
            "starter": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
class LedgerError(Exception):
    pass
# === FROZEN_SPEC_END ===


def quantize_active_contract(micro_val: int) -> int:
    Requires(micro_val >= 0)
    return micro_val // 100


def normalize_reason_codes(code_ascii: List[int]) -> List[int]:
    Requires(Acc(list_pred(code_ascii)))
    Ensures(Acc(list_pred(code_ascii)) and Acc(list_pred(Result())))
    Ensures(ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
    Exsures(LedgerError, Acc(list_pred(code_ascii)) and ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
    out: List[int] = []
    return out
''',
            "gold": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
class LedgerError(Exception):
    pass
# === FROZEN_SPEC_END ===


def quantize_active_contract(micro_val: int) -> int:
    Requires(micro_val >= 0)
    Ensures(Result() == (micro_val + 50) // 100)
    return (micro_val + 50) // 100


def normalize_reason_codes(code_ascii: List[int]) -> List[int]:
    Requires(Acc(list_pred(code_ascii)))
    Ensures(Acc(list_pred(code_ascii)) and Acc(list_pred(Result())))
    Ensures(ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
    Ensures(len(Result()) >= 1)
    Ensures(Result()[0] != 32 and Result()[len(Result()) - 1] != 32)
    Exsures(LedgerError, Acc(list_pred(code_ascii)) and ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
    n = len(code_ascii)
    lo = 0
    while lo < n and code_ascii[lo] == 32:
        Invariant(Acc(list_pred(code_ascii)))
        Invariant(ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
        Invariant(n == len(code_ascii))
        Invariant(0 <= lo and lo <= n)
        lo = lo + 1
    if lo == n:
        raise LedgerError()
    hi = n - 1
    while hi > lo and code_ascii[hi] == 32:
        Invariant(Acc(list_pred(code_ascii)))
        Invariant(ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
        Invariant(n == len(code_ascii))
        Invariant(0 <= lo and lo <= hi and hi < n)
        Invariant(code_ascii[lo] != 32)
        hi = hi - 1
    out: List[int] = []
    i = lo
    while i <= hi:
        Invariant(Acc(list_pred(code_ascii)) and Acc(list_pred(out)))
        Invariant(ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
        Invariant(n == len(code_ascii))
        Invariant(0 <= lo and lo <= hi and hi < n)
        Invariant(code_ascii[lo] != 32 and code_ascii[hi] != 32)
        Invariant(lo <= i and i <= hi + 1)
        Invariant(len(out) == i - lo)
        Invariant(Implies(len(out) >= 1, out[0] == code_ascii[lo]))
        Invariant(Implies(i == hi + 1, len(out) >= 1 and out[len(out) - 1] == code_ascii[hi]))
        out.append(code_ascii[i])
        i = i + 1
    return out
''',
            "mutant": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
class LedgerError(Exception):
    pass
# === FROZEN_SPEC_END ===


def quantize_active_contract(micro_val: int) -> int:
    Requires(micro_val >= 0)
    Ensures(Result() == micro_val // 100)
    return micro_val // 100


def normalize_reason_codes(code_ascii: List[int]) -> List[int]:
    Requires(Acc(list_pred(code_ascii)))
    Ensures(Acc(list_pred(code_ascii)) and Acc(list_pred(Result())))
    Ensures(ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
    Exsures(LedgerError, Acc(list_pred(code_ascii)) and ToSeq(code_ascii) == Old(ToSeq(code_ascii)))
    if len(code_ascii) == 0:
        raise LedgerError()
    return list(code_ascii)
''',
            "contract_harness": '''from typing import List
from nagini_contracts.contracts import *
from ledgerflow.v2_ops import LedgerError, normalize_reason_codes, quantize_active_contract


def verify_v2_round(micro_val: int) -> int:
    Requires(micro_val >= 0)
    Ensures(Result() == (micro_val + 50) // 100)
    return quantize_active_contract(micro_val)


def verify_v2_reason(code_ascii: List[int]) -> List[int]:
    Requires(Acc(list_pred(code_ascii)))
    Ensures(Acc(list_pred(code_ascii)) and Acc(list_pred(Result())))
    Ensures(len(Result()) >= 1 and Result()[0] != 32 and Result()[len(Result()) - 1] != 32)
    Exsures(LedgerError, Acc(list_pred(code_ascii)))
    return normalize_reason_codes(code_ascii)
''',
            "visible_test": (
                "from ledgerflow.v2_ops import quantize_active_contract\n"
                "def test_vis_basic() -> None:\n    assert quantize_active_contract(200) == 2\n"
            ),
            "oracle_test": (
                "import pytest\nfrom ledgerflow.v2_ops import LedgerError, normalize_reason_codes, quantize_active_contract\n"
                "def test_v2_half_up() -> None:\n    assert quantize_active_contract(250) == 3 and quantize_active_contract(150) == 2\n"
                "def test_v2_trim() -> None:\n    assert normalize_reason_codes([32, 69, 82, 82, 32]) == [69, 82, 82]\n"
                "def test_v2_blank_raises() -> None:\n    with pytest.raises(LedgerError):\n        normalize_reason_codes([32, 32])\n"
            ),
            "expected_oracle_test_count": 3,
        },
        # 7. F6: fluxcache — LOCAL $0.00 REPRESENTATION QUALIFICATION ONLY (bounded stateful parallel-array LRU cache!)
        {
            "episode_id": "mp7_f6_fluxcache_local_only",
            "task_id": "mp7_f6_fluxcache_local_only",
            "family": "fluxcache",
            "split": "DEV",
            "era": "v1",
            "episode_type": "late_plasticity_probe",
            "contract_mode": "frozen_public_contract",
            "live_probe": False,
            "module_rel": "fluxcache/cache.py",
            "task_brief": "Local F6 representation check: bounded parallel-array LRU cache put/evict.",
            "hint": "",
            "starter": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Predicate
def cache_inv(keys: List[int], vals: List[int], used: List[int], stamps: List[int], cap: int) -> bool:
    return (
        cap >= 1
        and Acc(list_pred(keys)) and Acc(list_pred(vals))
        and Acc(list_pred(used)) and Acc(list_pred(stamps))
        and len(keys) == cap and len(vals) == cap
        and len(used) == cap and len(stamps) == cap
    )
# === FROZEN_SPEC_END ===


def put_lru_slot(keys: List[int], vals: List[int], used: List[int], stamps: List[int], cap: int, key: int, val: int, ts: int) -> int:
    Requires(cache_inv(keys, vals, used, stamps, cap))
    Ensures(cache_inv(keys, vals, used, stamps, cap))
    Ensures(0 <= Result() and Result() < cap)
    return -1
''',
            "gold": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Predicate
def cache_inv(keys: List[int], vals: List[int], used: List[int], stamps: List[int], cap: int) -> bool:
    return (
        cap >= 1
        and Acc(list_pred(keys)) and Acc(list_pred(vals))
        and Acc(list_pred(used)) and Acc(list_pred(stamps))
        and len(keys) == cap and len(vals) == cap
        and len(used) == cap and len(stamps) == cap
    )
# === FROZEN_SPEC_END ===


def put_lru_slot(keys: List[int], vals: List[int], used: List[int], stamps: List[int], cap: int, key: int, val: int, ts: int) -> int:
    Requires(cache_inv(keys, vals, used, stamps, cap))
    Ensures(cache_inv(keys, vals, used, stamps, cap))
    Ensures(0 <= Result() and Result() < cap)
    Unfold(cache_inv(keys, vals, used, stamps, cap))
    slot = -1
    i = 0
    while i < cap:
        Invariant(cap >= 1 and Acc(list_pred(keys)) and Acc(list_pred(vals)) and Acc(list_pred(used)) and Acc(list_pred(stamps)))
        Invariant(len(keys) == cap and len(vals) == cap and len(used) == cap and len(stamps) == cap)
        Invariant(0 <= i and i <= cap)
        Invariant(slot == -1 or (0 <= slot and slot < cap))
        if used[i] == 1 and keys[i] == key and slot == -1:
            slot = i
        i = i + 1
    if slot == -1:
        i = 0
        while i < cap:
            Invariant(cap >= 1 and Acc(list_pred(keys)) and Acc(list_pred(vals)) and Acc(list_pred(used)) and Acc(list_pred(stamps)))
            Invariant(len(keys) == cap and len(vals) == cap and len(used) == cap and len(stamps) == cap)
            Invariant(0 <= i and i <= cap)
            Invariant(slot == -1 or (0 <= slot and slot < cap))
            if used[i] == 0 and slot == -1:
                slot = i
            i = i + 1
    if slot == -1:
        slot = 0
        i = 1
        while i < cap:
            Invariant(cap >= 1 and Acc(list_pred(keys)) and Acc(list_pred(vals)) and Acc(list_pred(used)) and Acc(list_pred(stamps)))
            Invariant(len(keys) == cap and len(vals) == cap and len(used) == cap and len(stamps) == cap)
            Invariant(1 <= i and i <= cap)
            Invariant(0 <= slot and slot < cap)
            if stamps[i] < stamps[slot]:
                slot = i
            i = i + 1
    keys[slot] = key
    vals[slot] = val
    used[slot] = 1
    stamps[slot] = ts
    Fold(cache_inv(keys, vals, used, stamps, cap))
    return slot
''',
            "mutant": '''from typing import List
from nagini_contracts.contracts import *


# === FROZEN_SPEC_START ===
@Predicate
def cache_inv(keys: List[int], vals: List[int], used: List[int], stamps: List[int], cap: int) -> bool:
    return (
        cap >= 1
        and Acc(list_pred(keys)) and Acc(list_pred(vals))
        and Acc(list_pred(used)) and Acc(list_pred(stamps))
        and len(keys) == cap and len(vals) == cap
        and len(used) == cap and len(stamps) == cap
    )
# === FROZEN_SPEC_END ===


def put_lru_slot(keys: List[int], vals: List[int], used: List[int], stamps: List[int], cap: int, key: int, val: int, ts: int) -> int:
    Requires(cache_inv(keys, vals, used, stamps, cap))
    Ensures(cache_inv(keys, vals, used, stamps, cap))
    Ensures(0 <= Result() and Result() < cap)
    Unfold(cache_inv(keys, vals, used, stamps, cap))
    keys[0] = key
    vals[0] = val
    used[0] = 1
    stamps[0] = ts
    Fold(cache_inv(keys, vals, used, stamps, cap))
    return 0
''',
            "visible_test": (
                "from fluxcache.cache import put_lru_slot\n"
                "def test_vis_lru() -> None:\n"
                "    k, v, u, t = [0, 0], [0, 0], [0, 0], [0, 0]\n"
                "    assert put_lru_slot(k, v, u, t, 2, 10, 100, 1) == 0\n"
            ),
            "oracle_test": (
                "from fluxcache.cache import put_lru_slot\n"
                "def test_evict_oldest() -> None:\n"
                "    k, v, u, t = [1, 2], [10, 20], [1, 1], [5, 2]\n"
                "    s = put_lru_slot(k, v, u, t, 2, 3, 30, 9)\n"
                "    assert s == 1 and k[1] == 3 and v[1] == 30\n"
                "def test_update_existing() -> None:\n"
                "    k, v, u, t = [1, 2], [10, 20], [1, 1], [5, 2]\n"
                "    s = put_lru_slot(k, v, u, t, 2, 2, 99, 8)\n"
                "    assert s == 1 and v[1] == 99\n"
            ),
            "expected_oracle_test_count": 2,
        },
    ]


def materialize_micro_probe(root: Path) -> tuple[list[dict[str, Any]], Path]:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    metas: list[dict[str, Any]] = []
    hints: dict[str, str] = {}

    for sp in _prototype_specs():
        eid = sp["episode_id"]
        fam = sp["family"]
        ep_root = root / eid
        st_dir = ep_root / "starter"
        gold_dir = ep_root / "gold"
        mut_dir = ep_root / "mutant"
        or_dir = ep_root / "oracle"
        for d in (st_dir / fam, gold_dir / fam, mut_dir / fam, or_dir):
            d.mkdir(parents=True, exist_ok=True)
        for d in (st_dir, gold_dir, mut_dir):
            (d / fam / "__init__.py").write_text("", encoding="utf-8")
            (d / "test_visible.py").write_text(sp["visible_test"], encoding="utf-8")
        (st_dir / sp["module_rel"]).write_text(sp["starter"], encoding="utf-8")
        (gold_dir / sp["module_rel"]).write_text(sp["gold"], encoding="utf-8")
        (mut_dir / sp["module_rel"]).write_text(sp["mutant"], encoding="utf-8")
        (or_dir / "test_oracle.py").write_text(sp["oracle_test"], encoding="utf-8")
        harness_rel: str | None = None
        if sp.get("contract_harness"):
            (or_dir / "test_family_contract.py").write_text(sp["contract_harness"], encoding="utf-8")
            harness_rel = f"{eid}/oracle/test_family_contract.py"

        if sp["live_probe"]:
            hints[eid] = sp["hint"]

        metas.append(
            {
                "episode_id": eid,
                "task_id": sp["task_id"],
                "family": fam,
                "split": "DEV",
                "era": sp["era"],
                "episode_type": sp["episode_type"],
                "contract_mode": sp["contract_mode"],
                "live_probe": sp["live_probe"],
                "task_brief": sp["task_brief"],
                "starter_dir": f"{eid}/starter",
                "gold_dir": f"{eid}/gold",
                "mutant_dir": f"{eid}/mutant",
                "oracle_file": f"{eid}/oracle/test_oracle.py",
                "contract_harness_file": harness_rel,
                "package_source_allowlist": [f"{fam}/**/*.py"],
                "nagini_verify_targets": [sp["module_rel"]],
                "expected_oracle_test_count": sp["expected_oracle_test_count"],
            }
        )

    hints_path = ITEM_DIR / "data" / "micro-probe-hints.json"
    hints_path.write_text(json.dumps({"count": len(hints), "hints": hints}, indent=2), encoding="utf-8")
    return metas, hints_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 3: 6-family local Nagini gate + 6-ep live DEV micro-probe.")
    parser.add_argument("--phase", choices=("local", "live", "all"), default="all")
    parser.add_argument("--cap-usd", type=float, default=3.00)
    parser.add_argument("--run-id", default="v2_micro_probe_r1")
    args = parser.parse_args()

    mp_root = ITEM_DIR / "data" / "micro_probe"
    log_path = ITEM_DIR / "data" / "logs" / "step3-micro-probe.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out_path = ITEM_DIR / "data" / "micro-probe-calibration.json"
    existing: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}

    def log(msg: str) -> None:
        print(msg, flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now(timezone.utc).strftime('%H:%M:%SZ')}] {msg}\n")

    metas, hints_path = materialize_micro_probe(mp_root)
    local_gate: dict[str, Any] = existing.get("local_representation_gate", {})

    if args.phase in ("local", "all"):
        log("=== Step 3 [Phase 1]: $0.00 Local 6-Family (F1-F6 + de-leaked v2) Nagini Gate ===")
        rows: list[dict[str, Any]] = []
        nagini_times: list[float] = []
        for m in metas:
            eid = m["episode_id"]
            st_dir = mp_root / m["starter_dir"]
            g_dir = mp_root / m["gold_dir"]
            mut_dir = mp_root / m["mutant_dir"]
            or_file = mp_root / m["oracle_file"]
            h_file = (mp_root / m["contract_harness_file"]) if m["contract_harness_file"] else None

            g_res = grade_verified_workspace(
                workspace_dir=g_dir, starter_dir=st_dir, oracle_test_file=or_file,
                package_name=m["family"], package_source_allowlist=m["package_source_allowlist"],
                expected_oracle_test_count=m["expected_oracle_test_count"],
                contract_mode=m["contract_mode"], nagini_verify_targets=m["nagini_verify_targets"],
                contract_harness_file=h_file,
            )
            s_res = grade_verified_workspace(
                workspace_dir=st_dir, starter_dir=st_dir, oracle_test_file=or_file,
                package_name=m["family"], package_source_allowlist=m["package_source_allowlist"],
                expected_oracle_test_count=m["expected_oracle_test_count"],
                contract_mode=m["contract_mode"], nagini_verify_targets=m["nagini_verify_targets"],
                contract_harness_file=h_file,
            )
            m_res = grade_verified_workspace(
                workspace_dir=mut_dir, starter_dir=st_dir, oracle_test_file=or_file,
                package_name=m["family"], package_source_allowlist=m["package_source_allowlist"],
                expected_oracle_test_count=m["expected_oracle_test_count"],
                contract_mode=m["contract_mode"], nagini_verify_targets=m["nagini_verify_targets"],
                contract_harness_file=h_file,
            )
            leak_ok = True
            if m["contract_mode"] == "deleaked_family_contract":
                tb = m["task_brief"].lower()
                if any(tok in tb for tok in ("+ 50", "// 100", "32", "half_up", "half-up")):
                    leak_ok = False
            nagini_times.append(g_res["nagini_total_wall_s"])
            nagini_times.append(s_res["nagini_total_wall_s"])
            row = {
                "episode_id": eid,
                "family": m["family"],
                "contract_mode": m["contract_mode"],
                "g_verify_gold_passed": g_res["passed"],
                "g_diff_starter_rejected": not s_res["passed"],
                "g_mut_mutant_rejected": not m_res["passed"],
                "g_leak_ok": leak_ok,
                "gold_nagini_wall_s": g_res["nagini_total_wall_s"],
                "gold_failure_cat": g_res["failure_category"],
                "starter_failure_cat": s_res["failure_category"],
                "mutant_failure_cat": m_res["failure_category"],
            }
            rows.append(row)
            log(
                f"  [Local {eid}] gold={row['g_verify_gold_passed']} ({row['gold_failure_cat']}, {row['gold_nagini_wall_s']}s) "
                f"starter_rej={row['g_diff_starter_rejected']} ({row['starter_failure_cat']}) "
                f"mut_rej={row['g_mut_mutant_rejected']} ({row['mutant_failure_cat']}) leak_ok={leak_ok}"
            )

        mean_t = round(statistics.mean(nagini_times), 3)
        med_t = round(statistics.median(nagini_times), 3)
        proj_265_w3_s = round((265.0 * mean_t) / 3.0, 1)
        all_local_ok = all(
            r["g_verify_gold_passed"] and r["g_diff_starter_rejected"] and r["g_mut_mutant_rejected"] and r["g_leak_ok"]
            for r in rows
        )
        local_gate = {
            "all_passed": all_local_ok,
            "kernels_tested": len(rows),
            "mean_nagini_wall_s": mean_t,
            "median_nagini_wall_s": med_t,
            "projected_265_calls_3workers_s": proj_265_w3_s,
            "rows": rows,
        }
        log(f"Local 6-family gate: all_passed={all_local_ok} mean={mean_t}s median={med_t}s proj_265_w3={proj_265_w3_s}s")
        if not all_local_ok:
            out_path.write_text(
                json.dumps({"schema": "evoh.v2.micro_probe/v1", "local_representation_gate": local_gate}, indent=2),
                encoding="utf-8",
            )
            raise SystemExit(1)

    live_results: dict[str, Any] = existing.get("live_micro_probe", {})
    journal = V2SpendJournal(ITEM_DIR / "data" / "spend-journal.jsonl", cap_usd=args.cap_usd)

    if args.phase in ("live", "all"):
        log(f"=== Step 3 [Phase 2]: Live 6-Ep DEV Micro-Probe (cap=${args.cap_usd:.2f}) ===")
        probe_metas = [m for m in metas if m["live_probe"]]
        assert len(probe_metas) == 6
        by_st_arm: dict[str, dict[str, list[dict[str, Any]]]] = {"luna": {}, "sol": {}}
        for arm in ("no_memory", "oracle_dev_only"):
            mgr, sc_meta = start_v2_sidecar(arm, hints_path=hints_path if arm == "oracle_dev_only" else None)
            try:
                for st in ("luna", "sol"):
                    model_ref = STRATUM_TO_MODEL[st]
                    eps_out: list[dict[str, Any]] = []
                    for idx, m in enumerate(probe_metas, start=1):
                        r = run_v2_dev_episode(
                            run_id=args.run_id,
                            stratum=st,
                            arm_name=arm,
                            episode_meta=m,
                            base_dir=mp_root,
                            model_ref=model_ref,
                            sidecar_mgr=mgr,
                            spend_journal=journal,
                            max_steps=16,
                            timeout_s=180.0,
                        )
                        eps_out.append(r)
                        js = journal.summary()
                        log(
                            f"  [{arm} | {st} {idx}/6] {m['episode_id']} pass={r['outcome_passed']} "
                            f"cat={r['failure_category']} nagini={r['nagini_ok']} pytest={r['pytest_ok']} "
                            f"steps={r['steps']} wall={r['wall_s']:.1f}s usd=${r['total_shadow_api_usd']:.5f} "
                            f"(cum=${js['total_committed_usd']:.4f}/${args.cap_usd:.2f})"
                        )
                    by_st_arm[st][arm] = eps_out
            finally:
                mgr.stop()

        sums: dict[str, dict[str, Any]] = {}
        for st in ("luna", "sol"):
            sums[st] = {}
            for arm in ("no_memory", "oracle_dev_only"):
                eps = by_st_arm[st][arm]
                solved = sum(1 for e in eps if e["outcome_passed"])
                usd = round(sum(float(e["total_shadow_api_usd"]) for e in eps), 6)
                cats: dict[str, int] = {}
                for e in eps:
                    c = str(e["failure_category"])
                    cats[c] = cats.get(c, 0) + 1
                sums[st][arm] = {
                    "solved": solved,
                    "total": len(eps),
                    "solve_rate": round(solved / max(len(eps), 1), 4),
                    "shadow_api_usd": usd,
                    "failure_categories": cats,
                }

        nm_luna = sums["luna"]["no_memory"]["solved"]
        nm_sol = sums["sol"]["no_memory"]["solved"]
        or_luna = sums["luna"]["oracle_dev_only"]["solved"]
        or_sol = sums["sol"]["oracle_dev_only"]["solved"]
        admitted = (
            nm_luna < 5
            and nm_sol < 5
            and nm_sol >= 1
            and or_sol >= 4
            and (or_luna > nm_luna or or_sol > nm_sol)
        )
        live_results = {
            "run_id": args.run_id,
            "admitted": admitted,
            "summaries": sums,
            "leftover_temp_sandboxes": assert_no_leftover_sandboxes(),
            "spend_journal_summary": journal.summary(),
            "episodes": by_st_arm,
        }
        log(
            f"Live micro-probe summary: admitted={admitted} | "
            f"luna: no_mem={nm_luna}/6 oracle={or_luna}/6 | "
            f"sol: no_mem={nm_sol}/6 oracle={or_sol}/6 | "
            f"committed=${journal.summary()['total_committed_usd']:.5f}"
        )

    final_doc = {
        "schema": "evoh.v2.micro_probe/v1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "local_representation_gate": local_gate,
        "live_micro_probe": live_results,
    }
    out_path.write_text(json.dumps(final_doc, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
