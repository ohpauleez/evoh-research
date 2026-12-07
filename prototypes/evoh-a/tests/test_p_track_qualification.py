"""Zero-spend OpenCode v2.4.4 qualification of the P-track plugin features (real `opencode serve` + mock provider).

Each case runs in roughly 3-10 s. The full set, including compaction, Code Mode and latency, is
`core.qualify_p.run_qualification`; its recorded results live in `work/evoh-p-track/qualification/`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core import qualify_p as Q
from core.gateway import DEFAULT_OPENCODE_BIN

pytestmark = pytest.mark.skipif(
    not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file(), reason="opencode v2.4.4 or the evoh venv is missing"
)


def _assert_pass(res: dict) -> None:
    assert res.get("pass"), res


def test_plugin_tools_and_context_blocks_reach_the_model(tmp_path: Path) -> None:
    _assert_pass(Q.q_tools_and_context(tmp_path))


def test_p6_stock_and_observe_requests_equal_no_plugin(tmp_path: Path) -> None:
    _assert_pass(Q.q_p6_equality(tmp_path))


def test_toggles_and_idle_capture_with_redaction(tmp_path: Path) -> None:
    _assert_pass(Q.q_toggles_and_idle_capture(tmp_path))


def test_codemode_scripts_load_workspace_sources_and_call_llm(tmp_path: Path) -> None:
    _assert_pass(Q.q_codemode_sources(tmp_path))
