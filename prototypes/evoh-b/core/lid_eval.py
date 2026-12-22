"""LID v2 measurements for the evoh-b final evaluation (P4 of `work/evoh-b/lid-eval/README.md`).

Pure analysis over recorded run artifacts: no model calls, no provider spend, no task bundle reads. The inputs are
`evoh eval` rows (`runs.jsonl`, schema `evoh.eval_run/v1`) and, for development, recorded P-track study runs
(`recorded_p_track_runs`, DEV tasks only, routed by the frozen manifest before any run directory is opened).

**Trajectories.** The executor's tool calls are read from the run's OpenCode `episode/stdout.jsonl`
(`episode_stream_path`) with `lid_telemetry.tool_records_from_stream`, tokenized with the exact simlib tokenizer and
compared with the exact multiset weighted Jaccard of harness-cg (App. D.3). A representation is
`[prefix_]<surface|abstract>[_noprog]`:

- `surface`: the current form, `lid_telemetry.tool_trajectory_text` (one `tool compact-input` line per call: commands,
  paths and patterns verbatim; no outputs, no edit contents).
- `abstract`: one line per call from a CLOSED vocabulary (`abstract_trajectory_text`). Masking rules:
  1. kept: the tool name; the `evoh_program` name when it is a seed program (`SEED_PROGRAMS`, else
     `program_evolved`) and its argument key names (prefixed `arg_`); other tools' input key names (prefixed `arg_`);
     shell command categories (`mvn`, `git`, `search`, `list`, `view`, `filter`, `sed_inplace`, JDK tools, `script`,
     `fs_*`, `echo`, `builtin`, `loop`, `cd`, `cmd_other`), Maven/Gradle goals and git subcommands from fixed lists;
     path ROLES (`main_src`, `test_src`, `java_src`, `build_file`, `doc_file`, `log_file`, `profile_file`,
     `config_file`, `class_file`, `build_output`, `main_dir`, `test_dir`, `repo_root`, `abs_path`, `dir_other`,
     `file_other`); flags `ranged`, `include_filter`, `tests_selected`, `module_selected`, `heredoc`, and the patch
     operation (`add`, `update`, `delete`). No outcome-revealing flag: a failed tool call looks like any other call.
  2. masked (dropped): every path and file name (replaced by its role), package, class, method and test names
     (`-Dtest=` values), grep/glob/rg patterns and sed/awk scripts (the pattern operand of pattern-taking commands),
     string and numeric literals, heredoc bodies and inline scripts, commit messages, patch and edit contents,
     program arguments, redirection targets, and the values of every other tool input; an unknown command name
     becomes `cmd_other`, an unknown tool name `tool_other`.
  So no task-specific identifier can reach the abstract form; it measures which strategy the executor used.
- `prefix_*`: the pre-outcome PREFIX only: the tool calls before the first edit (`is_edit_call`: an edit tool, or a
  shell command that writes files), capped at k calls. k is the declared rule `prefix_rule_k` (the DEV median pre-edit
  length, rounded up) fitted before the freeze and frozen in the thresholds file. Nothing in a prefix can reflect the
  run's outcome, so prefix measures are the outcome-free predictors; full-trajectory measures are secondary
  (concurrent association: on recorded DEV runs they "predict" the run's own pass with AUC 0.66-0.75, the prefix
  measures 0.42-0.55).
- `*_noprog`: without the `evoh_program` lines (the LID-4 sensitivity).

**Measures** (per evaluated run and representation; none uses the run's own outcome). The reference set is the
SAME arm's completed runs on DEV single tasks of the reference families (default: synthetic faults), equalized across
the compared arms (the tasks every arm has; per task the smallest run count, chosen in keyed order), excluding the
run's own task, its manifest and lineage groups and, for composites, every constituent task; DEV runs are therefore
measured leave-one-task-out:

- (a1) `sim_knn_success`: mean similarity of the k = 3 nearest SUCCESSFUL (full pass) references; fewer than k: None;
- (a2) `neighbor_reward`: mean hidden graded outcome of the k = 3 nearest references with a known outcome (found
  without looking at outcomes; harness-cg `neighbor_rewards.py`), with `neighbor_full_pass` for the same neighbours;
- length controls (harness-cg `Length`, min(n, m) / max(n, m)): `len_tokens_knn_success` and `len_calls_knn_success`
  (the k nearest successful references by token or call length only), and `neighbor_reward_len` /
  `neighbor_full_pass_len` (neighbours chosen by token length only);
- (a3) composites only: `sim_union` = similarity to the COMBINED trajectory of exactly one run per constituent in the
  same arm (counts added: the concatenated trajectories under the order-free weighted Jaccard), chosen in keyed
  order; the source is decided once per composite for every arm that ran it (successful constituent runs when every
  arm has one for every constituent, else completed runs); `sim_union_maxmerge` the same with the max-merge union;
  `sim_best_pair` = the best similarity to the union of two successful references of different tasks among the 20
  most similar (constituents excluded); `sim_combined` = `sim_union`, else `sim_best_pair`.
- (b) sub-call accuracy (`subcall_rows`, `call_subcall_rows`; the same rule for evaluation runs and probe calls): one
  row per DISPATCHED sub-call; only `linked: true` checks count; an answered sub-call is correct when every labelled
  check is (micro checks: `passed`, else the kernel's `oracle_passed`, else `answer == label`; semantic checks: the
  analysis-time label of `evoh lid-eval label`), undetermined without a label; a dispatched sub-call that was never
  answered is NOT correct. Each row records its check family (micro, semantic, mixed) and who invoked the call
  (executor, hook). Primary accuracy = correct / dispatched; answered-only accuracy is secondary; the answer rate is
  reported. Second-model agreement never counts. Program calls per constituent are reported when a call names its
  `constituent`; otherwise they are not determinable.

The three-valued LID status of `lid_telemetry` (`lid_satisfied`, `condition_a_passed`) embeds the run's own reward
(the neighbour-reward gap), so it can never predict that reward; this module never computes it and the analysis
must not use it as a predictor.

**LID-1 calibration** (`fit_lid_inputs`, DEV and pilot data only): the prefix cap k, then the AUC of (a1) separating
in-distribution runs (DEV single faults, leave-one-task-out) from out-of-distribution runs (DEV raf and logprof
tasks) per representation and arm, with manifest-group cluster bootstrap intervals and a cluster-label permutation
p-value; the primary representation (the best prefix candidate), the Condition-1 margin rule and descriptive Youden
thresholds, frozen with their digest (`write_thresholds`).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import datetime as _dt
import hashlib
import itertools
import json
import math
from pathlib import Path
import random
import re
import shlex
from typing import Any, Iterable, Mapping, Sequence

from .lid_telemetry import (WeightedNeighborIndex, auc, k_nearest, simlib_tokenize, tool_records_from_stream,
                            tool_trajectory_text)

RUN_SCHEMA = "evoh.eval_run/v1"
MEASURES_SCHEMA = "evoh.lid_measures/v1"
THRESHOLDS_SCHEMA = "evoh.lid_thresholds/v1"
REPRESENTATIONS = ("surface", "abstract")  # bases; variants: `prefix_<base>`, `prefix_<base>_noprog`
DEFAULT_REPRESENTATIONS = ("surface", "abstract", "prefix_surface", "prefix_abstract", "prefix_surface_noprog",
                           "prefix_abstract_noprog")
# Provisional prefix cap (the recorded P-track DEV median pre-edit length); the frozen value is the thresholds file's.
DEFAULT_PREFIX_K = 19
K_NEIGHBORS = 3
PAIR_CANDIDATES = 20
SPLITS = ("DEV", "HOLDOUT", "PROSPECTIVE")
DEFAULT_REFERENCE_FAMILIES = ("fault",)
DEFAULT_OOD_FAMILIES = ("raf", "logprof")
DEFAULT_SEED = 20261217
PROTOCOL_DIR = Path(__file__).resolve().parents[3] / "work" / "evoh-b" / "lid-eval" / "protocol"
THRESHOLDS_PATH = PROTOCOL_DIR / "lid_thresholds.json"
NOT_A_PREDICTOR = ("lid_telemetry's three-valued LID status embeds the run's own reward (neighbour-reward gap); "
                   "it is never used as a predictor")


# --------------------------------------------------------------------------------------------------
# Rows
# --------------------------------------------------------------------------------------------------


def task_family(task_id: str, kind: str | None = None, declared: str | None = None) -> str:
    """`composite`, `fault`, `raf`, `logprof` or `other`; an explicit `family` field wins."""
    if declared:
        return str(declared)
    if is_composite(kind):
        return "composite"
    tid = str(task_id)
    for fam in ("fault", "raf", "logprof"):
        if f"-{fam}-" in tid:
            return fam
    return "other"


def is_composite(kind: Any) -> bool:
    k = str(kind or "").lower()
    return k.startswith("composite") or k.startswith("dev-composite")


def composite_depth(kind: Any, constituents: Sequence[str] = ()) -> int:
    if not is_composite(kind):
        return 1
    m = re.search(r"(\d+)$", str(kind))
    return int(m.group(1)) if m else max(2, len(constituents))


def _float_or_none(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def normalize_run(row: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """One `evoh.eval_run/v1` row with derived fields: `key`, `family`, `completed`, `outcome` and `full`.

    Missing outcomes stay None (infrastructure errors, refusals, spend caps, unscored runs): never 0.
    Relative `run_dir` / `trajectory_path` resolve against the evaluation directory `root`.
    """
    r = dict(row)
    split = str(r.get("split") or "").upper()
    if split not in SPLITS:
        raise ValueError(f"run {r.get('eval_id') or r.get('run_id')}: split {r.get('split')!r} is not one of {SPLITS}")
    r["split"] = split
    r["task_id"] = str(r.get("task_id") or "")
    r["arm"] = str(r.get("arm") or "")
    r["group_id"] = str(r.get("group_id") or "") or None
    r["constituents"] = [str(c) for c in (r.get("constituents") or ())]
    r["kind"] = str(r.get("kind") or ("composite%d" % len(r["constituents"]) if len(r["constituents"]) > 1 else "single"))
    r["family"] = task_family(r["task_id"], r["kind"], r.get("family"))
    # P1 rows: `eval_id` names the evaluation and `unit_key` the (task, arm, replicate) unit; the last row of a unit is
    # its state (`frozen_eval.final_rows`). Rows without a unit key (recorded or synthetic) use their own id.
    if r.get("unit_key"):
        r["key"] = f"{r.get('eval_id') or ''}|{r['unit_key']}"
    else:
        r["key"] = str(r.get("eval_id") or r.get("run_id") or f"{r['task_id']}|{r['arm']}|{r.get('replicate')}")
    status = str(r.get("status") or "")
    r["completed"] = status == "completed"
    graded = _float_or_none(r.get("graded_outcome"))
    full = r.get("full_pass")
    r["outcome"] = graded if r["completed"] else None
    r["full"] = (bool(full) if isinstance(full, bool) else None) if r["completed"] else None
    for name in ("run_dir", "trajectory_path", "episode_stream_path"):
        v = r.get(name)
        if v and root is not None and not Path(str(v)).is_absolute():
            r[name] = str(Path(root) / str(v))
    r["program_calls"] = list(r.get("program_calls") or ())
    return r


def load_runs_jsonl(path: Path) -> list[dict[str, Any]]:
    """Rows of one `runs.jsonl`: the latest row per unit (a resumable runner appends superseding attempts). A torn
    LAST line (an interrupted append) is skipped; a malformed line anywhere else is an error."""
    path = Path(path)
    latest: dict[str, dict[str, Any]] = {}
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    for i, line in enumerate(lines):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            if i == len(lines) - 1:
                continue
            raise ValueError(f"{path}: malformed JSON on non-final line {i + 1}") from None
        if not isinstance(row, Mapping) or (row.get("schema") not in (None, RUN_SCHEMA)):
            continue
        r = normalize_run(row, root=path.parent)
        latest[r["key"]] = r
    return list(latest.values())


def load_eval_dirs(dirs: Iterable[Path]) -> list[dict[str, Any]]:
    """Rows of every `<dir>/runs.jsonl` (or a `runs.jsonl` path); duplicates by key keep the last directory's row."""
    out: dict[str, dict[str, Any]] = {}
    for d in dirs:
        p = Path(d)
        p = p if p.is_file() else p / "runs.jsonl"
        if not p.is_file():
            raise FileNotFoundError(f"no runs.jsonl at {p}")
        for r in load_runs_jsonl(p):
            out[r["key"]] = r
    return list(out.values())


# --------------------------------------------------------------------------------------------------
# Trajectories
# --------------------------------------------------------------------------------------------------


def tool_records_for_run(run: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Tool-call records of a run (`episode_stream_path`, `trajectory_path` or `<run_dir>/episode/stdout.jsonl`); None
    when absent."""
    if isinstance(run.get("tool_records"), list):
        return list(run["tool_records"])
    candidates: list[Path] = []
    for name in ("episode_stream_path", "trajectory_path"):
        if run.get(name):
            p = Path(str(run[name]))
            candidates += [p, p / "episode" / "stdout.jsonl", p / "stdout.jsonl"]
    rd = run.get("run_dir")
    if rd:
        candidates.append(Path(str(rd)) / "episode" / "stdout.jsonl")
    for p in candidates:
        if p.is_file() and p.suffix == ".jsonl":
            return tool_records_from_stream(p.read_text(encoding="utf-8", errors="replace").splitlines())
    return None


_WORD = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_EXT = re.compile(r"\.(java|class|jar|xml|md|txt|rst|adoc|json|log|out|err|jfr|hprof|prof|collapsed|properties|gradle|kts|"
                  r"kt|yml|yaml|toml|cfg|ini|conf|sh|py|patch|diff|html|csv|gz|zst|tar|zip)$", re.I)
_BUILD_TOOLS = {"mvn": "mvn", "mvnw": "mvn", "gradle": "gradle", "gradlew": "gradle", "ant": "ant", "make": "make"}
_BUILD_GOALS = {"clean", "validate", "compile", "test-compile", "test", "package", "verify", "install", "exec",
                "dependency", "site", "process-classes", "process-test-classes", "build", "check", "assemble"}
_GIT_SUBCOMMANDS = {"status", "diff", "log", "show", "grep", "blame", "stash", "checkout", "restore", "apply", "add",
                    "ls-files", "rev-parse", "branch", "reset", "commit", "switch", "clean", "cat-file", "shortlog"}
_SEARCH_CMDS = {"rg", "grep", "egrep", "fgrep", "ag", "ack"}
_LIST_CMDS = {"find", "fd", "ls", "tree", "du", "stat", "file", "realpath", "readlink", "basename", "dirname"}
_VIEW_CMDS = {"cat", "head", "tail", "nl", "less", "more", "bat", "sed", "awk", "strings", "od", "xxd", "hexdump"}
_FILTER_CMDS = {"wc", "sort", "uniq", "cut", "tr", "xargs", "jq", "column", "tee", "diff", "cmp", "comm", "paste",
                "rev", "fold", "fmt", "sha256sum", "md5sum"}
_JDK_CMDS = {"java", "javac", "javap", "jshell", "jar", "jfr", "jcmd", "jstack", "jmap", "jdeps", "jps", "jstat"}
_INTERPRETERS = {"python": "python", "python3": "python", "node": "node", "perl": "perl", "ruby": "ruby",
                 "bash": "sh", "sh": "sh", "zsh": "sh"}
_FS_CMDS = {"mkdir", "rm", "cp", "mv", "touch", "chmod", "ln", "rmdir", "mktemp", "install", "unzip", "tar", "zip"}
_ECHO_CMDS = {"echo", "printf"}
_BUILTINS = {"true", "false", "test", "[", "[[", "export", "set", "unset", "sleep", "date", "pwd", "which", "type",
             "exit", "read", "source", ".", "trap", "wait", "kill", "local", "declare", "shift", "eval", "exec",
             "ulimit", "umask", "hash", "alias", "history", "printenv", "whoami", "uname", "hostname", "id", "nproc"}
_WRAPPERS = {"timeout", "time", "nice", "env", "sudo", "command", "stdbuf", "nohup", "builtin", "xvfb-run"}
_SEPARATORS = {"|", "||", "&&", ";", "&", ";;", "(", ")", "|&", "\n"}
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w.-]*)\1")
_SHELL_TOOL = re.compile(r"(^|_)(shell|bash|sh)$")
_PATCH_FILE = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+)$", re.M)
PROGRAM_TOOL = "evoh_program"
# The four C11 seed programs (policies/programs/*) keep their names in the abstract form; any other (evolved or
# renamed) program becomes `program_evolved`, so an evolved name cannot make trajectories look alike or different.
SEED_PROGRAMS = frozenset({"locate_entry_points", "triage_build_log", "decode_diagnostic", "profile_hotspots"})
EDIT_TOOLS = frozenset({"patch", "apply_patch", "edit", "write", "multiedit"})
_EDITING_SHELL_TOKENS = frozenset({"sed_inplace", "fs_rm", "fs_mv", "fs_cp", "fs_touch", "fs_install", "fs_unzip",
                                   "fs_tar", "fs_ln"})
_EDITING_GIT = frozenset({"apply", "checkout", "restore", "reset", "stash", "commit", "clean", "switch"})


def _token(word: Any, fallback: str) -> str:
    w = str(word or "").strip().lower().replace("-", "_").replace(".", "_")
    return w if _WORD.match(w) else fallback


def path_role(path: Any) -> str | None:
    """The role of a path (masking rule 2: the path itself never survives); None for an empty path."""
    s = str(path or "").strip().strip("'\"")
    if not s:
        return None
    low = s.lower().replace("\\", "/")
    name = low.rstrip("/").rsplit("/", 1)[-1]
    wrapped = "/" + low.lstrip("./")
    if s in (".", "./", "/") or low.strip("./*") == "":
        return "repo_root"
    if ("/target/" in wrapped + "/" or "/build/" in wrapped + "/") and not name.endswith(".gradle"):
        return "class_file" if name.endswith(".class") else "build_output"
    if name.endswith(".java"):
        if "/src/test/" in wrapped or re.search(r"(test|tests|it|testcase)\.java$", name):
            return "test_src"
        if "/src/main/" in wrapped:
            return "main_src"
        return "java_src"
    if name in ("pom.xml", "mvnw", "gradlew", "build.xml") or name.startswith("build.gradle") or name.startswith("settings.gradle"):
        return "build_file"
    if name.endswith(".class"):
        return "class_file"
    if name.endswith((".md", ".txt", ".rst", ".adoc")) or name in ("agents.md", "readme", "license"):
        return "doc_file"
    if name.endswith((".log", ".out", ".err")) or "/logs/" in wrapped:
        return "log_file"
    if name.endswith((".jfr", ".hprof", ".prof", ".collapsed")) or "profile" in name:
        return "profile_file"
    if name.endswith((".json", ".yml", ".yaml", ".properties", ".xml", ".toml", ".cfg", ".ini", ".conf")):
        return "config_file"
    if low.startswith("/") and "/src/" not in wrapped:
        return "abs_path"
    if wrapped.rstrip("/").endswith("/src/test") or "/src/test/" in wrapped:
        return "test_dir"
    if wrapped.rstrip("/").endswith("/src/main") or "/src/main/" in wrapped or wrapped.rstrip("/").endswith("/src"):
        return "main_dir"
    if _EXT.search(name):
        return "file_other"
    return "dir_other"


def _looks_like_path(word: str) -> bool:
    w = word.strip("'\"")
    if not w or w.startswith("-") or "=" in w or "(" in w:
        return False
    return "/" in w or w in (".", "..") or bool(_EXT.search(w))


def _strip_heredocs(text: str) -> tuple[str, bool]:
    """The command text without heredoc bodies (masking rule 2), and whether it had any."""
    lines = text.split("\n")
    out: list[str] = []
    pending: list[str] = []
    had = False
    for line in lines:
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        out.append(line)
        for m in _HEREDOC.finditer(line):
            pending.append(m.group(2))
            had = True
    return "\n".join(out), had


def _shell_words(text: str) -> list[str]:
    """Words and separators of a shell command (shlex with punctuation; a regex split on unbalanced quotes)."""
    body = text.replace("\n", " ; ")
    try:
        lex = shlex.shlex(body, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except ValueError:
        return re.findall(r"\|\||&&|[|;&()]|[^\s|;&()]+", body)


def _simple_commands(words: Sequence[str]) -> list[list[str]]:
    cmds: list[list[str]] = []
    cur: list[str] = []
    skip_next = False
    for w in words:
        if skip_next:
            skip_next = False
            continue
        if w in _SEPARATORS:
            if cur:
                cmds.append(cur)
            cur = []
            continue
        if w and set(w) <= set("<>&|") and ("<" in w or ">" in w):
            skip_next = True  # a redirection: its target is dropped
            continue
        cur.append(w)
    if cur:
        cmds.append(cur)
    return cmds


_PATTERN_CMDS = _SEARCH_CMDS | {"sed", "awk", "perl"}
_PATTERN_OPTS = {"-e", "--regexp", "-f", "--file", "--expression"}


def _operand_args(prog: str, args: Sequence[str]) -> list[str]:
    """Arguments that may name files: for pattern-taking commands (grep, rg, sed, awk, perl) the pattern or script
    (the first operand, or each `-e`/`-f` value) is dropped (masking rule 2)."""
    if prog not in _PATTERN_CMDS:
        return list(args)
    out: list[str] = []
    explicit = any(a in _PATTERN_OPTS for a in args)
    skip = False
    dropped_first = explicit
    for a in args:
        if skip:
            skip = False
            continue
        if a in _PATTERN_OPTS:
            skip = True
            continue
        if a.startswith("-"):
            continue
        if not dropped_first:
            dropped_first = True
            continue
        out.append(a)
    return out


def _command_tokens(words: list[str]) -> list[str]:
    i = 0
    while i < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]):
        i += 1
    while i < len(words) and words[i] in _WRAPPERS:
        i += 1
        while i < len(words) and (words[i].startswith("-") or re.match(r"^\d+[smhd]?$", words[i])
                                  or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i])):
            i += 1
    if i >= len(words):
        return []
    prog_word = words[i]
    args = words[i + 1:]
    prog = prog_word.rsplit("/", 1)[-1].lower()
    roles = [r for r in (path_role(a) for a in _operand_args(prog, args) if _looks_like_path(a)) if r]
    if prog in ("for", "case", "select", "function", "in", "done", "fi", "esac", "{", "}"):
        return ["loop"]
    if prog in ("do", "then", "else", "elif", "if", "while", "until", "!"):
        return ["loop"] + _command_tokens(list(words[i + 1:]))
    if prog == "cd":
        return ["cd"]
    if prog in _BUILD_TOOLS:
        out = [_BUILD_TOOLS[prog]]
        for a in args:
            goal = a.split(":")[-1].lower() if not a.startswith("-") else ""
            if goal in _BUILD_GOALS:
                out.append(goal.replace("-", "_"))
        if any(a.startswith("-Dtest=") or a.startswith("--tests") or a.startswith("-Dit.test=") for a in args):
            out.append("tests_selected")
        if any(a in ("-pl", "--projects") or a.startswith("-pl=") for a in args):
            out.append("module_selected")
        return out
    if prog == "git":
        sub = next((a for a in args if not a.startswith("-")), "")
        return ["git", sub.replace("-", "_") if sub in _GIT_SUBCOMMANDS else "git_other"] + roles
    if prog in _SEARCH_CMDS:
        return ["search"] + roles
    if prog in _LIST_CMDS:
        return ["list"] + roles
    if prog == "sed" and any(a.startswith("-i") or a == "--in-place" for a in args):
        return ["sed_inplace"] + roles
    if prog == "perl" and any(a.startswith("-i") or a.startswith("-pi") for a in args):
        return ["sed_inplace"] + roles
    if prog in _VIEW_CMDS:
        return ["view"] + roles
    if prog in _FILTER_CMDS:
        return ["filter"]
    if prog in _JDK_CMDS:
        return [prog]
    if prog in _INTERPRETERS:
        return ["script", _INTERPRETERS[prog]]
    if prog in _FS_CMDS:
        return ["fs_" + prog] + roles
    if prog in _ECHO_CMDS:
        return ["echo"]
    if prog in _BUILTINS:
        return ["builtin"]
    return ["cmd_other"]


def abstract_shell_tokens(command: str) -> list[str]:
    """Closed-vocabulary tokens of a shell command (masking rules in the module docstring)."""
    text, had_heredoc = _strip_heredocs(str(command or ""))
    out: list[str] = []
    for words in _simple_commands(_shell_words(text)):
        out += _command_tokens(words)
    if had_heredoc:
        out.append("heredoc")
    return out


def _glob_role(pattern: str) -> str:
    low = str(pattern or "").lower()
    if "test" in low:
        return "test_files"
    if low.endswith(".java") or "*.java" in low:
        return "java_files"
    if low.endswith(".md") or "agents" in low or "readme" in low:
        return "doc_files"
    if "pom.xml" in low or "gradle" in low:
        return "build_files"
    if low.endswith(".log"):
        return "log_files"
    return "files"


def abstract_call_tokens(record: Mapping[str, Any]) -> list[str]:
    """One tool call as closed-vocabulary tokens: tool name, action category, path roles and flags."""
    tool_full = str(record.get("tool") or "")
    tool = _token(tool_full.split(".")[-1], "tool_other")
    inp = record.get("input") if isinstance(record.get("input"), Mapping) else {}
    name = tool_full.split(".")[-1].lower()
    out = [tool]
    if _SHELL_TOOL.search(name) and "command" in inp:
        out += abstract_shell_tokens(str(inp.get("command") or ""))
    elif name in ("read", "view"):
        out += [r for r in (path_role(inp.get("filePath") or inp.get("path")),) if r]
        if "offset" in inp or "limit" in inp:
            out.append("ranged")
    elif name in ("grep", "search"):
        out.append(path_role(inp.get("path")) or "repo_root")
        if inp.get("include"):
            out.append("include_filter")
    elif name == "glob":
        out.append(_glob_role(str(inp.get("pattern") or "")))
        if inp.get("path"):
            out += [r for r in (path_role(inp.get("path")),) if r]
    elif name in ("patch", "apply_patch"):
        files = _PATCH_FILE.findall(str(inp.get("patchText") or inp.get("patch") or ""))
        for op, path in files:
            out += [op.lower(), path_role(path.strip()) or "file_other"]
    elif name in ("edit", "write", "multiedit"):
        out += [r for r in (path_role(inp.get("filePath") or inp.get("path")),) if r]
    elif name == PROGRAM_TOOL:
        prog = _token(inp.get("name"), "program_other")
        out.append(prog if prog in SEED_PROGRAMS else "program_evolved")
        args = inp.get("args") if isinstance(inp.get("args"), Mapping) else {}
        out += sorted("arg_" + _token(k, "other") for k in args)
    else:
        out += sorted("arg_" + _token(k, "other") for k in inp)
    return out


def abstract_trajectory_text(records: Sequence[Mapping[str, Any]]) -> str:
    """The `abstract` representation: one closed-vocabulary line per tool call."""
    return "\n".join(" ".join(abstract_call_tokens(r)) for r in records)


def _shell_writes_files(command: str) -> bool:
    """A shell command that changes workspace files: in-place edits, file moves/copies/removals, workspace-changing
    git subcommands, `patch`, `tee` to a file, or an output redirection to anything but /dev/null or a descriptor."""
    text, _ = _strip_heredocs(str(command or ""))
    words = _shell_words(text)
    for i, w in enumerate(words):
        if w in (">", ">>", "&>", "&>>", ">|") and i + 1 < len(words):
            target = words[i + 1]
            if target != "/dev/null" and not target.startswith("&"):
                return True
    for cmd in _simple_commands(words):
        toks = _command_tokens(list(cmd))
        if set(toks) & _EDITING_SHELL_TOKENS:
            return True
        if len(toks) >= 2 and toks[0] == "git" and toks[1] in _EDITING_GIT:
            return True
        prog = next((c.rsplit("/", 1)[-1].lower() for c in cmd if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", c)), "")
        if prog == "patch" or (prog == "tee" and any(not a.startswith("-") for a in cmd[1:])):
            return True
    return False


def is_edit_call(record: Mapping[str, Any]) -> bool:
    """A tool call that edits the workspace (the end of the pre-outcome prefix)."""
    name = str(record.get("tool") or "").split(".")[-1].lower()
    if name in EDIT_TOOLS:
        return True
    inp = record.get("input") if isinstance(record.get("input"), Mapping) else {}
    return bool(_SHELL_TOOL.search(name) and "command" in inp and _shell_writes_files(str(inp.get("command") or "")))


def pre_edit_length(records: Sequence[Mapping[str, Any]]) -> int:
    """Number of tool calls before the first edit (the whole trajectory when it never edits)."""
    for i, r in enumerate(records):
        if is_edit_call(r):
            return i
    return len(records)


def prefix_records(records: Sequence[Mapping[str, Any]], k: int) -> list[Mapping[str, Any]]:
    """The pre-outcome PREFIX: the tool calls before the first edit, capped at `k` calls. Nothing in it can reflect the
    run's outcome (no fix exists yet, so no test result about it), so prefix measures are outcome-free predictors."""
    return list(records[:min(pre_edit_length(records), int(k))])


def prefix_rule_k(runs: Sequence[Mapping[str, Any]], *, reference_families: Sequence[str] = DEFAULT_REFERENCE_FAMILIES,
                  minimum: int = 3) -> dict[str, Any]:
    """The declared prefix cap: the median pre-edit length over completed DEV single-fault runs (all arms pooled),
    rounded up, at least `minimum`. Fitted on DEV/pilot data before the freeze and frozen in the thresholds file."""
    lengths = []
    never = 0
    for r in runs:
        if r.get("completed") and r.get("split") == "DEV" and not is_composite(r.get("kind")) \
                and r.get("family") in reference_families:
            recs = tool_records_for_run(r)
            if recs is not None:
                n = pre_edit_length(recs)
                lengths.append(n)
                never += n == len(recs)
    if not lengths:
        return {"k": None, "n_runs": 0, "rule": PREFIX_RULE}
    lengths.sort()
    med = _quantile([float(x) for x in lengths], 0.5)
    return {"k": max(minimum, int(math.ceil(med))), "median_pre_edit_calls": med, "n_runs": len(lengths),
            "quartiles": [_quantile([float(x) for x in lengths], 0.25), _quantile([float(x) for x in lengths], 0.75)],
            "share_never_editing": never / len(lengths), "rule": PREFIX_RULE}


PREFIX_RULE = ("k = the median number of tool calls before the first edit over completed DEV single-fault runs of all "
               "arms (rounded up, at least 3), fitted on DEV/pilot data before the freeze")


def parse_representation(name: str) -> tuple[str, bool, bool]:
    """`[prefix_]<surface|abstract>[_noprog]` -> (base, prefix window, evoh_program lines removed)."""
    base = str(name)
    prefix = base.startswith("prefix_")
    if prefix:
        base = base[len("prefix_"):]
    noprog = base.endswith("_noprog")
    if noprog:
        base = base[:-len("_noprog")]
    if base not in REPRESENTATIONS:
        raise ValueError(f"unknown trajectory representation {name!r}; base must be one of {REPRESENTATIONS}")
    return base, prefix, noprog


def representation_records(records: Sequence[Mapping[str, Any]], representation: str,
                           prefix_k: int | None = None) -> list[Mapping[str, Any]]:
    """The calls a representation sees: the whole trajectory, or the pre-outcome prefix (needs `prefix_k`); `_noprog`
    then drops the `evoh_program` calls (the LID-4 sensitivity without the program lines themselves)."""
    _base, prefix, noprog = parse_representation(representation)
    if prefix:
        if prefix_k is None:
            raise ValueError(f"representation {representation!r} needs the frozen prefix cap k")
        recs = prefix_records(records, prefix_k)
    else:
        recs = list(records)
    if noprog:
        recs = [r for r in recs if str(r.get("tool") or "").split(".")[-1].lower() != PROGRAM_TOOL]
    return recs


def trajectory_text(records: Sequence[Mapping[str, Any]], representation: str, prefix_k: int | None = None) -> str:
    base, _p, _n = parse_representation(representation)
    recs = representation_records(records, representation, prefix_k)
    return tool_trajectory_text(recs) if base == "surface" else abstract_trajectory_text(recs)


def trajectory_counts(records: Sequence[Mapping[str, Any]], representation: str, prefix_k: int | None = None) -> Counter[str]:
    return Counter(simlib_tokenize(trajectory_text(records, representation, prefix_k)))


def weighted_jaccard_counts(a: Counter[str], b: Counter[str]) -> float:
    """simlib weighted Jaccard on token counts: `sum(min) / (|A| + |B| - sum(min))`, 1.0 when both are empty."""
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    inter = 0
    for t, c in small.items():
        d = large.get(t)
        if d:
            inter += c if c < d else d
    union = sum(a.values()) + sum(b.values()) - inter
    return inter / union if union else 1.0


def length_ratio(n: int, m: int) -> float:
    """harness-cg's `Length` reference metric: min(n, m) / max(n, m), 1.0 when both are 0."""
    return (min(n, m) / max(n, m)) if max(n, m) else 1.0


def maxmerge(counters: Sequence[Counter[str]]) -> Counter[str]:
    out: Counter[str] = Counter()
    for c in counters:
        out |= c
    return out


def summed(counters: Sequence[Counter[str]]) -> Counter[str]:
    out: Counter[str] = Counter()
    for c in counters:
        out.update(c)
    return out


def keyed_rank(*parts: Any) -> str:
    """A deterministic, outcome-free order (SHA-256 of the parts) used for every keyed selection."""
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


# --------------------------------------------------------------------------------------------------
# Measures
# --------------------------------------------------------------------------------------------------


@dataclass
class _Traj:
    run: Mapping[str, Any]
    counts: dict[str, Counter[str]] = field(default_factory=dict)
    calls: dict[str, int] = field(default_factory=dict)
    tool_calls: int = 0
    pre_edit_calls: int = 0

    def tokens(self, rep: str) -> int:
        return sum(self.counts[rep].values())


def _prepare(runs: Sequence[Mapping[str, Any]], representations: Sequence[str], prefix_k: int | None) -> dict[str, _Traj]:
    out: dict[str, _Traj] = {}
    for r in runs:
        if not r.get("completed"):
            continue
        recs = tool_records_for_run(r)
        if recs is None:
            continue
        t = _Traj(r, tool_calls=len(recs), pre_edit_calls=pre_edit_length(recs))
        for rep in representations:
            sub = representation_records(recs, rep, prefix_k)
            base, _p, _n = parse_representation(rep)
            t.counts[rep] = Counter(simlib_tokenize(tool_trajectory_text(sub) if base == "surface" else abstract_trajectory_text(sub)))
            t.calls[rep] = len(sub)
        out[r["key"]] = t
    return out


def _is_reference(r: Mapping[str, Any], reference_families: Sequence[str]) -> bool:
    return r["split"] == "DEV" and not is_composite(r["kind"]) and r["family"] in reference_families


def _excluded(ref: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    """References a run may not use: itself, its own task, its manifest/lineage groups, and (composites) every
    constituent task, so (a1) and (a2) measure transfer from OTHER tasks."""
    if ref["key"] == run["key"] or ref["task_id"] == run["task_id"] or ref["task_id"] in (run.get("constituents") or ()):
        return True
    groups = {str(g) for g in run.get("lineage_group_ids") or () if g}
    if not is_composite(run["kind"]) and run.get("group_id"):
        groups.add(str(run["group_id"]))
    return bool(ref.get("group_id")) and str(ref.get("group_id")) in groups


def equalized_references(by_arm: Mapping[str, Sequence[_Traj]], arms: Sequence[str] | None, seed: int,
                         ) -> tuple[dict[str, list[_Traj]], dict[str, Any]]:
    """Reference sets of equal size across `arms` (LID-4 compares similarities between arms, and a larger pool
    raises nearest-neighbour similarity): the tasks every one of those arms has, and per task the smallest run count
    among them, chosen per arm in keyed order. Other arms keep every reference."""
    eq = [a for a in (arms or ()) if by_arm.get(a)]
    out = {a: list(v) for a, v in by_arm.items()}
    if len(eq) < 2:
        return out, {"arms": eq, "tasks": None, "note": "fewer than two arms: not equalized"}
    per = {a: {} for a in eq}
    for a in eq:
        for t in by_arm[a]:
            per[a].setdefault(t.run["task_id"], []).append(t)
    tasks = sorted(set.intersection(*(set(per[a]) for a in eq)))
    for a in eq:
        chosen: list[_Traj] = []
        for task in tasks:
            n = min(len(per[b][task]) for b in eq)
            ranked = sorted(per[a][task], key=lambda t: keyed_rank(seed, "reference", a, task, t.run["key"]))
            chosen += ranked[:n]
        out[a] = chosen
    return out, {"arms": eq, "tasks": len(tasks), "runs_per_arm": {a: len(out[a]) for a in eq}}


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _r4(x: float | None) -> float | None:
    return None if x is None else round(float(x), 4)


def measure_runs(
    runs: Sequence[Mapping[str, Any]],
    *,
    k: int = K_NEIGHBORS,
    representations: Sequence[str] = DEFAULT_REPRESENTATIONS,
    prefix_k: int | None = DEFAULT_PREFIX_K,
    reference_families: Sequence[str] = DEFAULT_REFERENCE_FAMILIES,
    pair_candidates: int = PAIR_CANDIDATES,
    equalize_arms: Sequence[str] | str | None = "all",
    seed: int = DEFAULT_SEED,
) -> list[dict[str, Any]]:
    """LID v2 measures (a1, a2, a3, length controls, b) for every run in `runs` (normalized rows, DEV references
    included). References are the SAME arm's completed DEV single runs of `reference_families` with a trajectory,
    equalized across `equalize_arms` ("all": every arm with references; None: not equalized). Runs without a
    trajectory get a row with `trajectory_available` False and no measures; outcomes are never imputed."""
    trajs = _prepare(runs, representations, prefix_k)
    by_arm_all: dict[str, list[_Traj]] = {}
    for t in trajs.values():
        if _is_reference(t.run, reference_families):
            by_arm_all.setdefault(t.run["arm"], []).append(t)
    eq_arms = sorted(by_arm_all) if equalize_arms == "all" else (list(equalize_arms) if equalize_arms else None)
    by_arm, eq_info = equalized_references(by_arm_all, eq_arms, seed)
    for refs in by_arm.values():
        refs.sort(key=lambda t: (t.run["task_id"], str(t.run.get("replicate")), t.run["key"]))
    indexes: dict[tuple[str, str], WeightedNeighborIndex] = {}
    for arm, refs in by_arm.items():
        for rep in representations:
            idx = WeightedNeighborIndex()
            for t in refs:
                idx.add(t.counts[rep])
            indexes[(arm, rep)] = idx
    unions = _composite_unions(trajs, seed)
    rows: list[dict[str, Any]] = []
    for r in runs:
        t = trajs.get(r["key"])
        row = _base_row(r)
        row["trajectory_available"] = t is not None
        row["tool_calls"] = t.tool_calls if t else None
        row["pre_edit_calls"] = t.pre_edit_calls if t else None
        row["prefix_k"] = prefix_k
        row["reference_equalization"] = eq_info
        row["oracle"] = oracle_summary(r)
        row["measures"] = {}
        if t is not None:
            refs = by_arm.get(r["arm"], [])
            for rep in representations:
                row["measures"][rep] = _measure_one(t, refs, indexes.get((r["arm"], rep)), rep, k, unions,
                                                    pair_candidates)
        rows.append(row)
    return rows


def _base_row(r: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("eval_id", "purpose", "unit_key", "run_id", "task_id", "group_id", "lineage_group_ids", "split", "panel",
            "kind", "family", "constituents", "arm", "replicate", "status", "visibility_arm", "tree_id", "programs")
    row = {k: r.get(k) for k in keys}
    row.update(key=r["key"], outcome=r.get("outcome"), full=r.get("full"), schema=MEASURES_SCHEMA)
    return row


def _knn_mean(scores: Sequence[float], pool: Sequence[int], k: int) -> tuple[list[int], float | None, bool]:
    top, tie = k_nearest(scores, k, pool)
    return top, (_mean([scores[i] for i in top]) if len(top) >= k else None), tie


def _measure_one(t: _Traj, refs: Sequence[_Traj], idx: WeightedNeighborIndex | None, rep: str, k: int,
                 unions: Mapping[tuple[str, str], Mapping[str, Any]], pair_candidates: int) -> dict[str, Any]:
    run = t.run
    q = t.counts[rep]
    sims = idx.similarities(q) if idx is not None and len(idx) else []
    pool = [i for i, ref in enumerate(refs) if not _excluded(ref.run, run)]
    succ = [i for i in pool if refs[i].run.get("full") is True]
    rew = [i for i in pool if refs[i].run.get("outcome") is not None]
    top_s, sim_s, tie_s = _knn_mean(sims, succ, k)
    top_r, _sim_r, tie_r = _knn_mean(sims, rew, k)

    def rewards(top: Sequence[int]) -> tuple[float | None, float | None]:
        if len(top) < k:
            return None, None
        fulls = [refs[i].run["full"] for i in top if refs[i].run.get("full") is not None]
        return (_mean([float(refs[i].run["outcome"]) for i in top]),
                _mean([1.0 if f else 0.0 for f in fulls]) if fulls else None)

    nr, nf = rewards(top_r)
    n_tok, n_calls = t.tokens(rep), t.calls[rep]
    tok = [length_ratio(n_tok, x.tokens(rep)) for x in refs]
    cal = [length_ratio(n_calls, x.calls[rep]) for x in refs]
    _ts, len_tok_s, _ = _knn_mean(tok, succ, k)
    _cs, len_call_s, _ = _knn_mean(cal, succ, k)
    top_lr, _l, _ = _knn_mean(tok, rew, k)
    nr_len, nf_len = rewards(top_lr)
    out: dict[str, Any] = {
        "reference_pool": len(pool), "successful_pool": len(succ), "calls": n_calls, "tokens": n_tok,
        "sim_knn_success": _r4(sim_s), "sim_knn_success_ids": [refs[i].run["key"] for i in top_s],
        "neighbor_reward": _r4(nr), "neighbor_full_pass": _r4(nf), "neighbor_ids": [refs[i].run["key"] for i in top_r],
        "sim_knn_any": _r4(_mean([sims[i] for i in top_r])) if len(top_r) >= k else None,
        "len_tokens_knn_success": _r4(len_tok_s), "len_calls_knn_success": _r4(len_call_s),
        "neighbor_reward_len": _r4(nr_len), "neighbor_full_pass_len": _r4(nf_len),
        "boundary_tie": bool(tie_s or tie_r),
    }
    if is_composite(run["kind"]):
        u = unions.get((run["task_id"], run["arm"])) or {}
        combined = (u.get("counts") or {}).get(rep)
        out["sim_union"] = _r4(weighted_jaccard_counts(q, combined)) if combined is not None else None
        mm = (u.get("maxmerge") or {}).get(rep)
        out["sim_union_maxmerge"] = _r4(weighted_jaccard_counts(q, mm)) if mm is not None else None
        out["union_source"] = u.get("source")
        out["union_runs"] = u.get("runs")
        out["union_missing"] = u.get("missing", list(run["constituents"]))
        out["sim_best_pair"] = _r4(_best_pair(q, refs, sims, succ, pair_candidates, rep))
        out["sim_combined"] = out["sim_union"] if out["sim_union"] is not None else out["sim_best_pair"]
        out["combined_source"] = "constituents" if out["sim_union"] is not None else (
            "best_pair" if out["sim_best_pair"] is not None else None)
    return out


def _composite_unions(trajs: Mapping[str, _Traj], seed: int) -> dict[tuple[str, str], dict[str, Any]]:
    """(a3) reference per (composite, arm): exactly ONE run per constituent, chosen in keyed order among that arm's
    runs of the constituent, combined by adding counts. The source is decided once per composite for every arm that
    ran it: successful constituent runs when every (arm, constituent) has one, else completed runs, so compared arms
    always use the same source."""
    by_arm_task: dict[tuple[str, str], list[_Traj]] = {}
    composites: dict[str, tuple[set[str], list[str]]] = {}
    for t in trajs.values():
        by_arm_task.setdefault((t.run["arm"], t.run["task_id"]), []).append(t)
        if is_composite(t.run["kind"]):
            arms, cons = composites.setdefault(t.run["task_id"], (set(), list(t.run["constituents"])))
            arms.add(t.run["arm"])
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for comp, (arms, cons) in composites.items():
        success_everywhere = all(any(x.run.get("full") is True for x in by_arm_task.get((a, c), ())) for a in arms for c in cons)
        source = "successful" if success_everywhere else "completed"
        for a in sorted(arms):
            chosen, missing = [], []
            for c in cons:
                pool = [x for x in by_arm_task.get((a, c), ()) if source == "completed" or x.run.get("full") is True]
                if not pool:
                    missing.append(c)
                    continue
                chosen.append(min(pool, key=lambda x: keyed_rank(seed, "union", comp, a, c, x.run["key"])))
            if missing or not chosen:
                out[(comp, a)] = {"source": source, "missing": missing, "runs": [x.run["key"] for x in chosen]}
                continue
            reps = list(chosen[0].counts)
            out[(comp, a)] = {"source": source, "missing": [], "runs": [x.run["key"] for x in chosen],
                              "counts": {rep: summed([x.counts[rep] for x in chosen]) for rep in reps},
                              "maxmerge": {rep: maxmerge([x.counts[rep] for x in chosen]) for rep in reps}}
    return out


def _best_pair(q: Counter[str], refs: Sequence[_Traj], sims: Sequence[float], succ: Sequence[int], m: int,
               rep: str) -> float | None:
    cand, _ = k_nearest(sims, m, succ)
    best: float | None = None
    for i, j in itertools.combinations(cand, 2):
        if refs[i].run["task_id"] == refs[j].run["task_id"]:
            continue
        s = weighted_jaccard_counts(q, summed([refs[i].counts[rep], refs[j].counts[rep]]))
        best = s if best is None or s > best else best
    return best


# --------------------------------------------------------------------------------------------------
# Condition (b): sub-call oracle accuracy
# --------------------------------------------------------------------------------------------------


def _norm_answer(v: Any) -> str:
    if isinstance(v, (Mapping, list, tuple)):
        return json.dumps(v, sort_keys=True, default=str)
    return str(v).strip().lower()


def subcall_correct(check: Mapping[str, Any]) -> bool | None:
    """Correctness of one sub-call check against ground truth: `passed`, else the kernel's `oracle_passed` (P3: the
    answer checked against a deterministic ground-truth label; None when the kernel has no label), else
    `answer == label`. Second-model agreement never counts."""
    if isinstance(check.get("passed"), bool):
        return check["passed"]
    if isinstance(check.get("oracle_passed"), bool):
        return check["oracle_passed"]
    label = check.get("label", check.get("ground_truth"))
    answer = check.get("answer", check.get("model_answer"))
    if label is not None and answer is not None:
        return _norm_answer(answer) == _norm_answer(label)
    return None


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


# Semantic checks (Q1): their correctness is not knowable at run time (`oracle_passed` None); `evoh lid-eval label`
# labels them at analysis time against reference fixes and composition maps. Recognized by `semantic: true`, a
# `semantic_kind`, or one of these oracle kinds (rows reduced to `frozen_eval.SUBCALL_CHECK_KEYS` may keep only those).
SEMANTIC_ORACLE_KINDS = frozenset({"triage_fault_site", "locate_same_change"})
CHECK_FAMILIES = ("micro", "semantic")
# Q1's per-check prompt flags (LID-5): the whole-file prompt holds everything the bounded one does, the log was
# windowed, which sources the prompt included.
PROMPT_FLAGS = ("prompt_superset", "prompt_log_windowed", "prompt_sources_included")


def is_semantic_check(check: Mapping[str, Any]) -> bool:
    return (check.get("semantic") is True or bool(check.get("semantic_kind"))
            or str(check.get("oracle_kind") or "") in SEMANTIC_ORACLE_KINDS)


_KIND_OF_ORACLE = {"triage_fault_site": "fault_site", "locate_same_change": "same_change"}


def semantic_kind_of(check: Mapping[str, Any], label: Mapping[str, Any] | None = None) -> str:
    """A semantic check's kind (`fault_site`, `same_change`): its own field, else its label's, else its oracle kind's."""
    kind = check.get("semantic_kind") or (label or {}).get("semantic_kind")
    if kind:
        return str(kind)
    oracle = str(check.get("oracle_kind") or "unknown")
    return _KIND_OF_ORACLE.get(oracle, oracle)


def check_ids(checks: Sequence[Mapping[str, Any]]) -> list[str]:
    """Content-free id of each check of one program call, in list order: `<sub_call>:<oracle_kind>:<ordinal>` (the
    ordinal counts earlier checks with the same sub-call and kind). Private records and content-free rows keep the
    checks in the same order, so the labeller and the analysis derive the same ids."""
    seen: Counter[tuple[str, str]] = Counter()
    out = []
    for c in checks:
        sc = _int(c.get("sub_call"))
        k = (str(sc) if sc is not None else "", str(c.get("oracle_kind") or c.get("kind") or "unknown"))
        out.append(f"{k[0]}:{k[1]}:{seen[k]}")
        seen[k] += 1
    return out


INVOKERS = ("executor", "hook")


def invoked_by(call: Mapping[str, Any], run: Mapping[str, Any] | None = None) -> str:
    """Who invoked a program call: `executor` or `hook` (the sidecar's `invoked_by`: "executor" | "hook:<name>").

    A call without a valid `invoked_by` is executor-invoked (Stage A records, and arms without hooks, where nothing
    else can invoke a program), unless P1 could not attribute the run's calls (`program_calls_executor` and
    `program_calls_hook` both recorded as null: hooks on, invoker missing): then `unknown`, never a guess."""
    v = call.get("invoked_by")
    if isinstance(v, str) and v.startswith("hook:"):
        return "hook"
    if v == "executor":
        return "executor"
    if run is not None and ("program_calls_executor" in run or "program_calls_hook" in run) \
            and run.get("program_calls_executor") is None and run.get("program_calls_hook") is None:
        return "unknown"
    return "executor"


LabelLookup = Mapping[tuple[str, str, int, str], Mapping[str, Any]]


def call_subcall_rows(base: Mapping[str, Any], checks: Sequence[Mapping[str, Any]], *, dispatched: int | None,
                      answered: int | None, labels: LabelLookup | None = None, source: str = "eval", record: str = "",
                      call_index: int = 0, require_linked: bool = True, locality: str = "unknown") -> list[dict[str, Any]]:
    """One row per DISPATCHED sub-call of one program call (an evaluation run's program call, or one probe call).

    Only `linked: true` checks count; checks are grouped by `sub_call`. Micro checks are labelled by the kernel at run
    time (`subcall_correct`); semantic checks by the analysis-time labels (`labels[(source, record, call_index,
    check_id)]["correct"]`, None when unlabelled). Per sub-call: `family` micro, semantic or mixed (its checks'
    families), `correct` = every labelled check correct (None: none labelled), `correct_micro` / `correct_semantic`
    the same within one family, `correct_by_kind` the same per semantic kind (fault site, same change: the confirmatory
    analyses count only the declared kinds, `lid_eval_analysis.checks_value`), `rule_correct` the rule baseline's
    answer on its semantic checks (`rule_frame_correct` the older first-frame rule's, a second baseline), `constituent` the
    composite constituent index a label names. Truth class of the semantic checks (`truth_class`, the LID-2 strata):
    `attainable` / `unattainable` (fault site: some option is a fault site of the failure's constituent; `unknown`
    without the options), `yes` / `no` (same change); `answer_none` (the LM answered NONE), `n_options`. The prompt
    flags of Q1 (`prompt_superset`, `prompt_log_windowed`, `prompt_sources_included`) are carried from the checks
    (else from `base`). Answered sub-calls without checks are rows with `correct` None. A dispatched sub-call never
    answered (`dispatched - answered`) is NOT correct (`correct` False, `answered` False) and is attributed to the
    family most of the call's answered sub-calls have (`unknown` without any); every row carries the call's semantic
    kinds (`call_semantic_kinds`), so an unanswered sub-call of a call that asks only a descriptive kind (same change)
    can be left out of the confirmatory counts."""
    keyed = list(zip(check_ids(checks), checks))
    linked = [(cid, c) for cid, c in keyed if c.get("linked") is True] if require_linked else keyed
    groups: dict[Any, list[tuple[str, Mapping[str, Any]]]] = {}
    for j, (cid, c) in enumerate(linked):
        key = _int(c.get("sub_call"))
        groups.setdefault(key if key is not None else ("check", j), []).append((cid, c))
    out: list[dict[str, Any]] = []
    fams: Counter[str] = Counter()
    call_kinds = sorted({semantic_kind_of(c, (labels or {}).get((source, record, call_index, cid))) for cid, c in linked
                         if is_semantic_check(c)})
    for key, cs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        micro: list[bool] = []
        sem: list[bool] = []
        sem_by_kind: dict[str, list[bool]] = {}
        rule: list[bool] = []
        rule_frame: list[bool] = []
        kinds: set[str] = set()
        classes: set[str] = set()
        answer_none: list[bool] = []
        n_options: int | None = None
        constituent = None
        has_micro = has_sem = False
        for cid, c in cs:
            if is_semantic_check(c):
                has_sem = True
                lab = (labels or {}).get((source, record, call_index, cid)) or {}
                kind = semantic_kind_of(c, lab)
                kinds.add(kind)
                if isinstance(lab.get("correct"), bool):
                    classes.add(truth_class(lab, kind))
                if isinstance(lab.get("answer_none"), bool):
                    answer_none.append(lab["answer_none"])
                if n_options is None and _int(lab.get("n_options")) is not None:
                    n_options = lab["n_options"]
                if isinstance(lab.get("correct"), bool):
                    sem.append(lab["correct"])
                    sem_by_kind.setdefault(kind, []).append(lab["correct"])
                if isinstance(lab.get("rule_correct"), bool):
                    rule.append(lab["rule_correct"])
                if isinstance(lab.get("rule_frame_correct"), bool):
                    rule_frame.append(lab["rule_frame_correct"])
                if constituent is None and _int(lab.get("constituent")) is not None:
                    constituent = lab["constituent"]
            else:
                has_micro = True
                v = subcall_correct(c)
                if v is not None:
                    micro.append(v)
                lab = (labels or {}).get((source, record, call_index, cid)) or {}
                if constituent is None and _int(lab.get("constituent")) is not None:
                    constituent = lab["constituent"]
        fam = "mixed" if has_micro and has_sem else ("semantic" if has_sem else "micro")
        fams[fam] += 1
        both = micro + sem
        correct = all(both) if both else None
        out.append({**base, "locality": str(cs[0][1].get("locality") or locality), "sub_call": key if isinstance(key, int) else None,
                    "answered": True, "correct": correct, "correct_answered": correct, "family": fam,
                    "correct_micro": all(micro) if micro else None, "correct_semantic": all(sem) if sem else None,
                    "correct_by_kind": {k: all(v) for k, v in sorted(sem_by_kind.items())}, "call_semantic_kinds": call_kinds,
                    "rule_correct": all(rule) if rule else None, "rule_frame_correct": all(rule_frame) if rule_frame else None,
                    "semantic_kinds": sorted(kinds), "truth_class": "+".join(sorted(classes)) or None,
                    "answer_none": any(answer_none) if answer_none else None, "n_options": n_options,
                    "constituent": constituent if constituent is not None else base.get("constituent"),
                    "check_kinds": sorted({str(c.get("oracle_kind") or c.get("kind") or "unknown") for _, c in cs}),
                    "input_chars": cs[0][1].get("input_chars"),
                    **{f: next((c[f] for _, c in cs if c.get(f) is not None), base.get(f)) for f in PROMPT_FLAGS}})
    empty = {"sub_call": None, "check_kinds": [], "semantic_kinds": [], "input_chars": None, "rule_correct": None,
             "rule_frame_correct": None, "truth_class": None, "answer_none": None, "n_options": None,
             "correct_micro": None, "correct_semantic": None, "correct_by_kind": {}, "call_semantic_kinds": call_kinds,
             "locality": locality,
             **{f: base.get(f) for f in PROMPT_FLAGS}}
    if answered is not None:
        for _ in range(max(0, answered - len(groups))):
            out.append({**base, **empty, "answered": True, "correct": None, "correct_answered": None, "family": "unknown"})
    if dispatched is not None and answered is not None:
        top = fams.most_common()
        fam = "unknown" if not top or (len(top) > 1 and top[0][1] == top[1][1]) else top[0][0]
        for _ in range(max(0, dispatched - answered)):
            row = {**base, **empty, "answered": False, "correct": False, "correct_answered": None, "family": fam}
            for f in CHECK_FAMILIES:
                if fam in (f, "mixed"):
                    row[f"correct_{f}"] = False
            out.append(row)
    return out


def truth_class(label: Mapping[str, Any], kind: str) -> str:
    """A labelled semantic check's truth class: `attainable` / `unattainable` / `unknown` (fault site), `yes` / `no`
    (same change)."""
    if kind == "same_change":
        return {True: "yes", False: "no"}.get(label.get("truth_yes"), "unknown")
    return {True: "attainable", False: "unattainable"}.get(label.get("attainable"), "unknown")


def family_correct(row: Mapping[str, Any], family: str | None) -> bool | None:
    """A sub-call row's correctness within one check family (None when the row has no labelled check of it);
    `family` None: over all its checks."""
    if family is None:
        return row.get("correct")
    if row.get("family") not in (family, "mixed"):
        return None
    return row.get(f"correct_{family}")


def subcall_rows(runs: Sequence[Mapping[str, Any]], *, require_linked: bool = True,
                 labels: LabelLookup | None = None) -> list[dict[str, Any]]:
    """One row per DISPATCHED sub-call of every completed run (`call_subcall_rows` per program call).

    Only `linked: true` checks count (a check the runtime could not link to what the broker dispatched is no
    evidence); a dispatched sub-call that was never answered (`subcalls_dispatched - subcalls_answered` of its
    program call) is NOT correct: the primary accuracy is correct / dispatched; `correct_answered` (None for those
    rows) gives the answered-only accuracy. Without `subcalls_dispatched` the call's dispatch count is unknown
    (`dispatch_known`). Semantic checks count only with analysis-time `labels` (keyed `("eval", run key, call index,
    check id)`). Each row records who invoked the call (`invoked_by`: executor or hook)."""
    out: list[dict[str, Any]] = []
    for r in runs:
        if not r.get("completed"):
            continue
        for ci, call in enumerate(r.get("program_calls") or ()):
            if not isinstance(call, Mapping):
                continue
            checks = [c for c in call.get("subcall_checks") or () if isinstance(c, Mapping)]
            dispatched, answered = _int(call.get("subcalls_dispatched")), _int(call.get("subcalls_answered"))
            n_linked = sum(1 for c in checks if c.get("linked") is True) if require_linked else len(checks)
            base = {"run_key": r["key"], "task_id": r["task_id"], "group_id": r.get("group_id"), "arm": r["arm"],
                    "split": r["split"], "panel": r.get("panel"), "kind": r["kind"], "task_family": r["family"],
                    "program": str(call.get("program") or next((c.get("program_name") for c in checks if c.get("program_name")), None) or "unknown"),
                    "program_hash": str(call.get("hash") or call.get("program_hash") or ""),
                    "constituent": call.get("constituent"), "call_index": ci, "dispatch_known": dispatched is not None,
                    "unlinked_checks": len(checks) - n_linked, "invoked_by": invoked_by(call, r),
                    "accepted": call.get("accepted")}
            loc = str(call.get("locality") or next((c.get("locality") for c in checks if c.get("locality")), None) or "unknown")
            out.extend(call_subcall_rows(base, checks, dispatched=dispatched, answered=answered, labels=labels,
                                         source="eval", record=r["key"], call_index=ci, require_linked=require_linked,
                                         locality=loc))
    return out


def check_rows(runs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One row per LINKED check (harness-cg Table 19 label accuracy by check kind; descriptive; kernel labels only)."""
    out = []
    for r in runs:
        if not r.get("completed"):
            continue
        for call in r.get("program_calls") or ():
            if not isinstance(call, Mapping):
                continue
            for c in call.get("subcall_checks") or ():
                if isinstance(c, Mapping) and c.get("linked") is True:
                    out.append({"arm": r["arm"], "split": r["split"], "kind": r["kind"], "task_id": r["task_id"],
                                "program": str(call.get("program") or c.get("program_name") or "unknown"),
                                "check_kind": str(c.get("oracle_kind") or c.get("kind") or "unknown"),
                                "locality": str(c.get("locality") or call.get("locality") or "unknown"),
                                "check_family": "semantic" if is_semantic_check(c) else "micro",
                                "correct": None if is_semantic_check(c) else subcall_correct(c)})
    return out


def accuracy(rows: Sequence[Mapping[str, Any]], field_name: str = "correct") -> tuple[int, int]:
    """(correct, determinable) over sub-call rows for `correct` (primary: per dispatched sub-call) or
    `correct_answered` (answered only)."""
    det = [x for x in rows if x.get(field_name) is not None]
    return sum(1 for x in det if x[field_name]), len(det)


def oracle_summary(run: Mapping[str, Any]) -> dict[str, Any]:
    """Per-run condition (b): program calls (all, and by invoker: executor, hook), dispatched/answered sub-calls,
    primary and answered-only accuracy, unlinked checks, calls per constituent."""
    calls = [c for c in run.get("program_calls") or () if isinstance(c, Mapping)]
    rows = subcall_rows([run]) if run.get("completed") else []
    c1, n1 = accuracy(rows)
    c2, n2 = accuracy(rows, "correct_answered")
    who = Counter(invoked_by(c, run) for c in calls)
    by_prog: dict[str, list[Mapping[str, Any]]] = {}
    for x in rows:
        by_prog.setdefault(x["program"], []).append(x)
    per_const: dict[str, int] | None = None
    if run.get("constituents") and calls and all(c.get("constituent") for c in calls):
        per_const = dict(Counter(str(c["constituent"]) for c in calls))
    disp = [_int(c.get("subcalls_dispatched")) for c in calls]
    ans = [_int(c.get("subcalls_answered")) for c in calls]
    known = calls and all(d is not None for d in disp) and all(a is not None for a in ans)
    return {
        "program_calls": len(calls),
        "program_calls_by": {k: who.get(k, 0) for k in (*INVOKERS, "unknown")},
        "subcalls_by": {k: sum(1 for x in rows if x.get("invoked_by") == k) for k in (*INVOKERS, "unknown")},
        "accepted_calls": sum(1 for c in calls if c.get("accepted") is True),
        "abstained_calls": sum(1 for c in calls if c.get("abstained") is True),
        "subcalls_dispatched": sum(disp) if known else None,  # type: ignore[arg-type]
        "subcalls_answered": sum(ans) if known else None,  # type: ignore[arg-type]
        "answer_rate": _r4(sum(ans) / sum(disp)) if known and sum(disp) else None,  # type: ignore[arg-type]
        "checked_subcalls": n1, "correct_subcalls": c1, "accuracy": _r4(c1 / n1) if n1 else None,
        "checked_answered": n2, "accuracy_answered": _r4(c2 / n2) if n2 else None,
        "unlinked_checks": sum(1 for c in calls for x in c.get("subcall_checks") or ()
                               if isinstance(x, Mapping) and x.get("linked") is not True),
        "accuracy_by_program": {p: _r4(accuracy(v)[0] / accuracy(v)[1]) if accuracy(v)[1] else None for p, v in sorted(by_prog.items())},
        "calls_per_constituent": per_const,
        "calls_per_constituent_note": None if per_const is not None or not run.get("constituents") else "not determinable",
    }


def oracle_accuracy_table(rows: Sequence[Mapping[str, Any]], by: Sequence[str] = ("program", "split", "kind", "locality"),
                          ) -> list[dict[str, Any]]:
    """Pooled per-sub-call accuracy by the `by` fields: primary (correct / dispatched) and answered-only, with the
    answer rate and task counts."""
    cells: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
    for x in rows:
        cells.setdefault(tuple(x.get(b) for b in by), []).append(x)
    out = []
    for key, xs in sorted(cells.items(), key=lambda kv: tuple(str(v) for v in kv[0])):
        c1, n1 = accuracy(xs)
        c2, n2 = accuracy(xs, "correct_answered")
        known = [x for x in xs if x.get("dispatch_known")]
        out.append({**dict(zip(by, key)), "subcalls": len(xs), "answered": sum(1 for x in xs if x["answered"]),
                    "answer_rate": _r4(sum(1 for x in known if x["answered"]) / len(known)) if known else None,
                    "checked": n1, "correct": c1, "accuracy": _r4(c1 / n1) if n1 else None,
                    "checked_answered": n2, "accuracy_answered": _r4(c2 / n2) if n2 else None,
                    "tasks": len({x["task_id"] for x in xs if x.get("correct") is not None})})
    return out


# --------------------------------------------------------------------------------------------------
# LID-1 calibration (DEV / pilot only)
# --------------------------------------------------------------------------------------------------


def stratified_auc(scores: Sequence[float], labels: Sequence[bool], strata: Sequence[str]) -> float | None:
    """Mann-Whitney AUC within each stratum, averaged with weights n_pos * n_neg (None without a usable stratum)."""
    groups: dict[str, list[int]] = {}
    for i, s in enumerate(strata):
        groups.setdefault(s, []).append(i)
    num = den = 0.0
    for idx in groups.values():
        lab = [labels[i] for i in idx]
        npos = sum(lab)
        nneg = len(lab) - npos
        if not npos or not nneg:
            continue
        a = auc([scores[i] for i in idx], lab)
        if a is None:
            continue
        num += a * npos * nneg
        den += npos * nneg
    return num / den if den else None


def youden_threshold(scores: Sequence[float], labels: Sequence[bool]) -> dict[str, Any] | None:
    """Threshold maximizing sensitivity + specificity - 1 for `score >= threshold` => positive (midpoint rule)."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return None
    vals = sorted(set(scores))
    cands = [vals[0] - 1e-9] + [(a + b) / 2 for a, b in zip(vals, vals[1:])] + [vals[-1] + 1e-9]
    best = None
    for c in cands:
        sens = sum(1 for s in pos if s >= c) / len(pos)
        spec = sum(1 for s in neg if s < c) / len(neg)
        j = sens + spec - 1
        if best is None or j > best["youden_j"] + 1e-12:
            best = {"threshold": round(c, 6), "sensitivity": round(sens, 4), "specificity": round(spec, 4),
                    "youden_j": round(j, 4)}
    return best


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        raise ValueError("empty")
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def lid1_rows(measures: Sequence[Mapping[str, Any]], *, representation: str, measure: str = "sim_knn_success",
              id_families: Sequence[str] = DEFAULT_REFERENCE_FAMILIES, ood_families: Sequence[str] = DEFAULT_OOD_FAMILIES,
              ood_panels: Sequence[str] = ("pilot",)) -> list[dict[str, Any]]:
    """ID rows (DEV single tasks of `id_families`, leave-one-task-out) and OOD rows (DEV, or pilot-panel, tasks of
    `ood_families`) with a measured score; each row's resampling cluster is its manifest group. HOLDOUT and
    confirmatory-panel rows never enter LID-1."""
    out = []
    for m in measures:
        score = ((m.get("measures") or {}).get(representation) or {}).get(measure)
        if score is None or is_composite(m.get("kind")):
            continue
        dev = m.get("split") == "DEV"
        pilot = m.get("split") == "PROSPECTIVE" and m.get("panel") in ood_panels
        if dev and m.get("family") in id_families:
            label = True
        elif (dev or pilot) and m.get("family") in ood_families:
            label = False
        else:
            continue
        cluster = str(m.get("group_id") or m["task_id"])
        out.append({"key": m["key"], "task_id": m["task_id"], "cluster": f"{cluster}|{'id' if label else 'ood'}",
                    "arm": m["arm"], "score": float(score), "id": label})
    return out


def mc_se(p: float | None, b: int) -> float | None:
    """Monte Carlo standard error of a resampling p-value from `b` draws."""
    return None if p is None or b <= 0 else round(math.sqrt(max(p * (1 - p), 0.0) / b), 6)


def lid1_auc(rows: Sequence[Mapping[str, Any]], *, iters: int = 1000, perms: int = 2000, seed: int = DEFAULT_SEED,
             ) -> dict[str, Any]:
    """Arm-stratified AUC (ID = positive) with a class-stratified cluster bootstrap 95% interval and a one-sided
    cluster-label permutation p-value (add-one; clusters = manifest groups, split by class when a group is mixed)."""
    if not rows:
        return {"available": False, "reason": "no ID/OOD rows"}
    scores = [r["score"] for r in rows]
    labels = [r["id"] for r in rows]
    strata = [r["arm"] for r in rows]
    est = stratified_auc(scores, labels, strata)
    cl_of = [r.get("cluster") or r["task_id"] for r in rows]
    id_cl = sorted({c for c, y in zip(cl_of, labels) if y})
    ood_cl = sorted({c for c, y in zip(cl_of, labels) if not y})
    base = {"n_id_runs": sum(labels), "n_ood_runs": len(labels) - sum(labels),
            "n_id_tasks": len({r["task_id"] for r in rows if r["id"]}), "n_ood_tasks": len({r["task_id"] for r in rows if not r["id"]}),
            "n_id_clusters": len(id_cl), "n_ood_clusters": len(ood_cl), "arms": sorted(set(strata))}
    if est is None:
        return {"available": False, "reason": "no arm has both ID and OOD runs", **base}
    by_cl: dict[str, list[int]] = {}
    for i, c in enumerate(cl_of):
        by_cl.setdefault(c, []).append(i)
    rng = random.Random(seed)
    draws = []
    for _ in range(iters):
        idx = [i for _ in id_cl for i in by_cl[id_cl[rng.randrange(len(id_cl))]]]
        idx += [i for _ in ood_cl for i in by_cl[ood_cl[rng.randrange(len(ood_cl))]]]
        a = stratified_auc([scores[i] for i in idx], [labels[i] for i in idx], [strata[i] for i in idx])
        if a is not None:
            draws.append(a)
    draws.sort()
    clusters = id_cl + ood_cl
    hits = 0
    for _ in range(perms):
        perm = clusters[:]
        rng.shuffle(perm)
        lab = {c: i < len(id_cl) for i, c in enumerate(perm)}
        a = stratified_auc(scores, [lab[c] for c in cl_of], strata)
        if a is not None and a >= est - 1e-12:
            hits += 1
    by_arm = {}
    for arm in sorted(set(strata)):
        sub = [r for r in rows if r["arm"] == arm]
        a = auc([r["score"] for r in sub], [r["id"] for r in sub])
        ids = [r["score"] for r in sub if r["id"]]
        oods = [r["score"] for r in sub if not r["id"]]
        by_arm[arm] = {"auc": a, "n_id_runs": len(ids), "n_ood_runs": len(oods), "mean_id": _mean(ids), "mean_ood": _mean(oods),
                       "youden": youden_threshold([r["score"] for r in sub], [r["id"] for r in sub])}
    p = (1 + hits) / (1 + perms)
    return {"available": True, "auc": round(est, 4),
            "ci95": [round(_quantile(draws, 0.025), 4), round(_quantile(draws, 0.975), 4)] if draws else None,
            "p_perm_one_sided": round(p, 6), "p_mc_se": mc_se(p, perms), "bootstrap_iters": iters, "permutations": perms,
            "youden_pooled": youden_threshold(scores, labels), "by_arm": by_arm, **base}


PRIMARY_CANDIDATES = ("prefix_surface", "prefix_abstract")
SECONDARY_REPRESENTATIONS = ("surface", "abstract")
LENGTH_CONTROLS = ("len_tokens_knn_success", "len_calls_knn_success")
CONDITION1_MARGIN_RULE = ("m_C1 = half the arm-weighted mean difference between DEV in-distribution (leave-one-task-out) "
                          "and DEV out-of-distribution (a1) similarity in the primary representation; 0.05 when that "
                          "difference is not positive")


def condition1_margin(cal_primary: Mapping[str, Any]) -> dict[str, Any]:
    """The declared Condition-1 non-inferiority margin (`CONDITION1_MARGIN_RULE`), from DEV data only."""
    diffs = [(v["mean_id"] - v["mean_ood"], v["n_id_runs"] + v["n_ood_runs"]) for v in (cal_primary.get("by_arm") or {}).values()
             if v.get("mean_id") is not None and v.get("mean_ood") is not None]
    n = sum(w for _, w in diffs)
    gap = sum(d * w for d, w in diffs) / n if n else None
    margin = round(0.5 * gap, 4) if gap is not None and gap > 0 else 0.05
    return {"margin": margin, "id_minus_ood": None if gap is None else round(gap, 4), "rule": CONDITION1_MARGIN_RULE}


def lid1_calibration(measures: Sequence[Mapping[str, Any]], *, candidates: Sequence[str] = PRIMARY_CANDIDATES,
                     secondary: Sequence[str] = SECONDARY_REPRESENTATIONS, measure: str = "sim_knn_success",
                     id_families: Sequence[str] = DEFAULT_REFERENCE_FAMILIES,
                     ood_families: Sequence[str] = DEFAULT_OOD_FAMILIES, min_auc: float = 0.6, iters: int = 1000,
                     perms: int = 2000, seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """LID-1 on DEV/pilot measures for every representation, the token- and call-length controls of each candidate,
    and the declared rules: the primary representation is the prefix candidate with the highest arm-stratified AUC
    (ties: `prefix_abstract`); LID-1 can hold only if that AUC is at least `min_auc`; the Condition-1 margin follows
    `CONDITION1_MARGIN_RULE`. Full-trajectory representations are reported (concurrent association), never chosen."""
    res: dict[str, Any] = {}
    controls: dict[str, Any] = {}
    for rep in list(candidates) + [r for r in secondary if r not in candidates]:
        res[rep] = lid1_auc(lid1_rows(measures, representation=rep, measure=measure, id_families=id_families,
                                      ood_families=ood_families), iters=iters, perms=perms, seed=seed)
    for rep in candidates:
        controls[rep] = {c: lid1_auc(lid1_rows(measures, representation=rep, measure=c, id_families=id_families,
                                               ood_families=ood_families), iters=iters, perms=perms, seed=seed)
                         for c in LENGTH_CONTROLS}
    avail = [(rep, res[rep]["auc"]) for rep in candidates if res[rep].get("available")]
    primary = max(avail, key=lambda x: (x[1], x[0] == "prefix_abstract"))[0] if avail else None
    return {"measure": measure, "id_families": list(id_families), "ood_families": list(ood_families), "min_auc": min_auc,
            "candidates": list(candidates), "representations": res, "length_controls": controls,
            "primary_representation": primary, "lid1_auc_at_least_min": bool(primary and res[primary]["auc"] >= min_auc),
            "condition1_margin": condition1_margin(res[primary]) if primary else None,
            "rule": ("primary representation = the prefix candidate with the highest arm-stratified LID-1 AUC on DEV "
                     f"data (ties: prefix_abstract); LID-1 needs that AUC >= {min_auc}; length controls and "
                     "full-trajectory representations are reported, never chosen")}


def canonical_digest(payload: Mapping[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def write_thresholds(path: Path, calibration: Mapping[str, Any], *, sources: Sequence[str], provisional: bool,
                     prefix: Mapping[str, Any], note: str = "", k: int = K_NEIGHBORS,
                     reference_families: Sequence[str] = DEFAULT_REFERENCE_FAMILIES) -> dict[str, Any]:
    """Freeze the DEV-fitted LID inputs with a SHA-256 digest of their canonical JSON: the prefix cap k (`prefix`, from
    `prefix_rule_k`), the primary representation, the Condition-1 margin and the descriptive Youden thresholds."""
    if not prefix or not prefix.get("k"):
        raise ValueError("the thresholds file needs the fitted prefix cap k (prefix_rule_k on DEV data)")
    thresholds = {}
    for rep, r in (calibration.get("representations") or {}).items():
        if not r.get("available"):
            thresholds[rep] = {"available": False, "reason": r.get("reason")}
            continue
        thresholds[rep] = {"available": True, "auc": r["auc"], "ci95": r["ci95"], "p_perm_one_sided": r["p_perm_one_sided"],
                           "pooled": r["youden_pooled"],
                           "by_arm": {a: v["youden"] for a, v in r["by_arm"].items()}}
    payload = {
        "schema": THRESHOLDS_SCHEMA, "created": _dt.date.today().isoformat(), "provisional": bool(provisional),
        "note": note, "fit_rule": "youden (sensitivity + specificity - 1), midpoint between adjacent DEV scores",
        "fit_data": {"splits": ["DEV"], "sources": list(sources)}, "k": k, "measure": calibration.get("measure"),
        "reference_families": list(reference_families), "id_families": calibration.get("id_families"),
        "ood_families": calibration.get("ood_families"), "min_auc": calibration.get("min_auc"),
        "prefix": dict(prefix), "prefix_k": int(prefix["k"]),
        "primary_representation": calibration.get("primary_representation"),
        "lid1_auc_at_least_min": calibration.get("lid1_auc_at_least_min"),
        "condition1_margin": calibration.get("condition1_margin"), "primary_rule": calibration.get("rule"),
        "length_controls": {rep: {c: {"auc": v.get("auc"), "ci95": v.get("ci95")} for c, v in cs.items()}
                            for rep, cs in (calibration.get("length_controls") or {}).items()},
        "thresholds": thresholds,
    }
    payload["digest"] = canonical_digest(payload)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return payload


def load_thresholds(path: Path) -> dict[str, Any]:
    """A frozen thresholds file; refuses a file whose digest does not match its content."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema") != THRESHOLDS_SCHEMA:
        raise ValueError(f"{path}: not an {THRESHOLDS_SCHEMA} file")
    if payload.get("digest") != canonical_digest(payload):
        raise ValueError(f"{path}: digest mismatch (the thresholds were edited after freezing)")
    return payload


# --------------------------------------------------------------------------------------------------
# Recorded P-track runs (DEV development data)
# --------------------------------------------------------------------------------------------------


P_TRACK = Path(__file__).resolve().parents[3] / "work" / "evoh-p-track"
P_TRACK_MANIFESTS = (P_TRACK / "assignment" / "manifest.json", P_TRACK / "assignment" / "addendum-2026-12-07-logprof.json")
RECORDED_EPOCHS = {"calibration-1": "calibration", "calibration-fault": "calibration", "experience": "phase4",
                   "rqa1": "phase4", "rqa2": "phase4"}


def recorded_graded(m: Mapping[str, Any]) -> float | None:
    """`evo_runner.graded_outcome` on a recorded P-track metrics row: T0-gated f2p fraction minus 0.5 per regression."""
    hidden = m.get("hidden") or {}
    if m.get("t0_passed") is None or not hidden.get("f2p_total"):
        return None
    if m.get("t0_passed") is not True:
        return 0.0
    frac = hidden.get("f2p_fraction")
    if frac is None:
        return 1.0 if m.get("full_pass") else 0.0
    return round(max(0.0, min(1.0, float(frac) - 0.5 * int(hidden.get("p2p_regressions") or 0))), 4)


def recorded_p_track_runs(studies_dir: Path = P_TRACK / "studies", studies: Sequence[str] = tuple(RECORDED_EPOCHS),
                          *, manifests: Sequence[Path] = P_TRACK_MANIFESTS) -> list[dict[str, Any]]:
    """Recorded P-track study runs as normalized DEV eval rows (arm = `<epoch>:<arm>`).

    Every row is routed by the frozen manifest (plus addenda) FIRST: non-DEV tasks are dropped before their run
    directory is opened, so held-out runs are never read. Runs without an outcome or a stream are skipped.
    """
    from .p_assign import load_frozen_manifest
    from .p_studies import study_rows
    from .records import SplitKind

    paths = [Path(m) for m in manifests]
    index = load_frozen_manifest(paths[0], addenda=paths[1:])
    dev = {tid: info for tid, info in index.items() if info.split == SplitKind.DEV}
    out: list[dict[str, Any]] = []
    for study in studies:
        sdir = Path(studies_dir) / study
        if not (sdir / "progress.jsonl").is_file():
            continue
        epoch = RECORDED_EPOCHS.get(study, study)
        for r in study_rows(sdir):
            if r.get("task_id") not in dev:
                continue
            m = r.get("metrics") or {}
            if m.get("full_pass") is None or not m.get("run_id"):
                continue
            row = {"schema": RUN_SCHEMA, "eval_id": f"{study}/{m['run_id']}", "run_id": m["run_id"], "task_id": r["task_id"],
                   "group_id": dev[r["task_id"]].group_id, "split": "DEV", "panel": None, "kind": "dev-single",
                   "constituents": [], "arm": f"{epoch}:{r.get('arm')}", "replicate": r.get("replicate"),
                   "status": "completed", "graded_outcome": recorded_graded(m), "full_pass": bool(m["full_pass"]),
                   "run_dir": m.get("run_dir"), "program_calls": [], "study": study}
            out.append(normalize_run(row))
    return out


def fit_lid_inputs(runs: Sequence[Mapping[str, Any]], *, iters: int = 1000, perms: int = 2000, seed: int = DEFAULT_SEED,
                   equalize_arms: Sequence[str] | str | None = "all",
                   ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """The DEV/pilot fit that the thresholds file freezes: the prefix cap k (`prefix_rule_k`), the measures at that
    k, and the LID-1 calibration (primary representation, Condition-1 margin, length controls). Reference sets are
    equalized across `equalize_arms` (the LID arms of one evaluation; None for studies of different epochs)."""
    prefix = prefix_rule_k(runs)
    if not prefix.get("k"):
        raise ValueError("no completed DEV single-fault run with a trajectory: the prefix cap cannot be fitted")
    measures = measure_runs(runs, prefix_k=prefix["k"], seed=seed, equalize_arms=equalize_arms)
    return prefix, measures, lid1_calibration(measures, iters=iters, perms=perms, seed=seed)


def outcome_leakage(measures: Sequence[Mapping[str, Any]], representations: Sequence[str] = DEFAULT_REPRESENTATIONS,
                    ) -> dict[str, Any]:
    """Development check of outcome-freeness: arm-stratified AUC of each measure for the run's OWN full pass on DEV
    single faults (leave-one-task-out). A predictor that 'predicts' its own run from the full trajectory mostly reads
    the outcome (length, retries, test results); the prefix should be near 0.5 apart from genuine early signals."""
    ids = [m for m in measures if m.get("split") == "DEV" and m.get("family") in DEFAULT_REFERENCE_FAMILIES
           and m.get("full") is not None and not is_composite(m.get("kind"))]
    out: dict[str, Any] = {}
    for rep in representations:
        row = {}
        for name in ("sim_knn_success", "neighbor_reward", "len_tokens_knn_success", "neighbor_reward_len"):
            xs = [(((m.get("measures") or {}).get(rep) or {}).get(name), bool(m["full"]), m["arm"]) for m in ids]
            xs = [x for x in xs if x[0] is not None]
            a = stratified_auc([x[0] for x in xs], [x[1] for x in xs], [x[2] for x in xs]) if xs else None
            row[name] = None if a is None else round(a, 4)
        out[rep] = row
    return {"own_full_pass_auc": out, "runs": len(ids)}


def recorded_lid1(out_path: Path | None = None, *, iters: int = 1000, perms: int = 2000,
                  thresholds_path: Path | None = None) -> dict[str, Any]:
    """LID-1 on the recorded P-track DEV runs (development evidence, DEV only): per epoch, ID = DEV fault tasks
    (leave-one-task-out), OOD = DEV raf and logprof tasks, reference = the same arm's DEV fault runs. Includes the
    prefix fit and the outcome-leakage check. With `thresholds_path`, writes PROVISIONAL inputs (refit on Stage A)."""
    runs = recorded_p_track_runs()
    # Recorded studies are different epochs and designs: their arms' reference sets are not equalized.
    prefix, measures, cal = fit_lid_inputs(runs, iters=iters, perms=perms, equalize_arms=None)
    counts = Counter((m["arm"], m["family"], bool(m["full"])) for m in measures)
    result = {"kind": "LID-1 on recorded P-track DEV runs (development evidence)", "n_runs": len(runs),
              "n_tasks": len({r["task_id"] for r in runs}), "prefix": prefix,
              "runs_by_arm_family_success": {f"{a}|{f}|{'pass' if s else 'fail'}": n for (a, f, s), n in sorted(counts.items())},
              "calibration": cal, "outcome_leakage": outcome_leakage(measures), "not_a_predictor": NOT_A_PREDICTOR}
    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if thresholds_path is not None:
        write_thresholds(thresholds_path, cal, sources=sorted({str(r.get("study")) for r in runs}), provisional=True,
                         prefix=prefix,
                         note=("PROVISIONAL: fitted on recorded P-track DEV runs (calibration and Phase 4 epochs, "
                               "stock and visibility arms). Refit on the Stage A DEV reference runs (A4) and the pilot "
                               "before the freeze (`evoh lid-eval calibrate`); Youden thresholds are descriptive."))
    return result


# --------------------------------------------------------------------------------------------------
# work/evoh-b/lid/lid.md re-render (recorded validation numbers unchanged)
# --------------------------------------------------------------------------------------------------


LID_DIR = Path(__file__).resolve().parents[3] / "work" / "evoh-b" / "lid"


def measurements_from_validation_rows(validation: Mapping[str, Any], *, last: int = 20) -> list[Any]:
    """`LIDMeasurement`s rebuilt from the recorded `lid_validation.json` rows (the renderer's last `last` runs).

    The recorded rows hold the similarity, the neighbour reward and the condition (a) results; the run's reward is
    its full pass (the offline validation's reward); condition (b) had no oracle-checked sub-call (unavailable).
    """
    from .lid_telemetry import (LID_MAX_NEIGHBOR_REWARD_GAP, LID_MIN_ORACLE_CHECKS, LID_MIN_ORACLE_SUCCESS,
                                LID_MIN_TRAJECTORY_SIMILARITY, REWARD_KIND_HIDDEN, LIDMeasurement, combine_lid_status)

    epoch = str((validation.get("summary") or {}).get("epoch") or "")
    out = []
    for row in list(validation.get("rows") or ())[-last:]:
        reward = 1.0 if row.get("success") else 0.0
        nb = row.get("neighbor_reward")
        cond_a = row.get("condition_a_passed")
        unavailable = (f"(b) sub-calls: 0 oracle-checked sub-call(s), {max(1, int(LID_MIN_ORACLE_CHECKS))} required",)
        out.append(LIDMeasurement(
            run_id=str(row["run_id"]), epoch_id=epoch, nearest_dev_run_ids=(),
            trajectory_similarity_mean=float(row.get("sim_success_knn") or 0.0),
            condition_a_threshold=LID_MIN_TRAJECTORY_SIMILARITY, condition_a_passed=cond_a, oracle_checked_calls=0,
            oracle_success_rate=None, secondary_agreement_rate=None, condition_b_threshold=LID_MIN_ORACLE_SUCCESS,
            condition_b_passed=None, lid_satisfied=combine_lid_status((cond_a, None)),
            neighbor_reward_mean=None if nb is None else float(nb), run_reward=reward,
            neighbor_reward_gap=None if nb is None else round(reward - float(nb), 4),
            max_neighbor_reward_gap=LID_MAX_NEIGHBOR_REWARD_GAP,
            condition_a_similarity_passed=row.get("condition_a_similarity_passed"), reward_kind=REWARD_KIND_HIDDEN,
            unavailable=unavailable))
    return out


def rerender_lid_md(validation_path: Path = LID_DIR / "lid_validation.json", out_path: Path = LID_DIR / "lid.md") -> str:
    """Re-render `lid.md` from the recorded `lid_validation.json` with the current `lid_telemetry.render_lid_md`."""
    from .lid_telemetry import render_lid_md

    validation = json.loads(Path(validation_path).read_text(encoding="utf-8"))
    text = render_lid_md(measurements_from_validation_rows(validation), validation=validation)
    Path(out_path).write_text(text, encoding="utf-8")
    return text
