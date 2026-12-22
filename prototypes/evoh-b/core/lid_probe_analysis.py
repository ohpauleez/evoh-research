"""Probe-mode rows, analysis-time labels and LID coverage for the evoh-b final evaluation (Q4 of
`work/evoh-b/lid-eval/pre-stage-b-plan.md`).

Pure data functions over CONTENT-FREE inputs, used by `lid_eval_analysis` (the estimators) and `lid_label` (the
labeller). Nothing here reads a task bundle or a private record, and nothing calls a model.

- **Probe rows** (`evoh.probe_run/v1`, `<probe dir>/probe_runs.jsonl`, written by `evoh eval probe`): one row per
  kernel-invoked program call on a fixed input of a task (`input_source` `hidden_log`, the start state run against the
  hidden tests, or `public_probe`, Sol's reproduction probes; `input_index`; `locality`; `replicate`). The latest row
  per probe key counts (a resumable runner appends superseding attempts).
- **Labels** (`evoh.lid_label/v1`, written by `evoh lid-eval label`): `check` rows keyed by (source, record, call index,
  check id) give a semantic check's `correct` and the rule baseline's `rule_correct`, and any check's composite
  `constituent` (an index into the row's `constituents`); `task` rows give a task's target method length in lines;
  `decomposition` rows give, per failure record of a triage
  call, its true constituent, the LM's and the rule's defect, and which constituents' fault sites the LM's and the
  rule's fault site belong to; `meta` rows carry the labeller's analysis-code hash.
- **Sub-call rows**: `lid_eval.call_subcall_rows` on each probe call, so probe and natural-use sub-calls follow one
  rule (one row per DISPATCHED sub-call; only linked checks; unanswered dispatched sub-calls are not correct).
- **CG-M** summaries (`decomposition_summary`): the adjusted Rand index of the defects against the constituent map,
  per-constituent fault-site recall (a constituent is credited only from its OWN failure records) and per-record
  fault-site accuracy, for the LM and the rule baseline; reach (constituents with an asked record) and Q1's counts.
- **LID coverage** (`run_coverage`): per run and per composite constituent, whether work passes through verified
  program sub-calls, split executor-invoked vs hook-invoked. Descriptive; no floor.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Hashable, Iterable, Mapping, Sequence

from . import lid_eval as LE

PROBE_SCHEMA = "evoh.probe_run/v1"
LABEL_SCHEMA = "evoh.lid_label/v1"
PROBE_FILE = "probe_runs.jsonl"
INPUT_SOURCES = ("hidden_log", "public_probe")
PROGRAM_OUTCOMES = ("accepted", "abstained", "oracle_rejected", "failed")  # `lid_probe.PROGRAM_OUTCOMES`
TRIAGE_COUNTS = ("records_total", "records_asked", "omitted_failures", "test_classes_total", "test_classes_asked")
COMPLETED_STATUSES = frozenset({"completed", "abstained", "ok"})  # `lid_probe.PROBE_STATUSES` with a program result
INFRA_STATUSES = frozenset({"infra_error"})
PROBE_KEY_FIELDS = ("eval_id", "unit_key", "task_id", "program", "locality", "input_source", "input_index", "replicate")


def probe_key(row: Mapping[str, Any]) -> str:
    """The content-free identity of one probe call (evaluation, unit, task, program, locality, input, replicate)."""
    return "|".join("" if row.get(k) is None else str(row.get(k)) for k in PROBE_KEY_FIELDS)


def _int0(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def normalize_probe(row: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """One probe row with derived fields: `key`, `task_family`, `depth`, `completed`, `infra`, dispatch counts and
    the content-free check summaries (`checks`)."""
    r = dict(row)
    split = str(r.get("split") or "").upper()
    if split not in LE.SPLITS:
        raise ValueError(f"probe row {r.get('eval_id')}: split {r.get('split')!r} is not one of {LE.SPLITS}")
    r["split"] = split
    r["task_id"] = str(r.get("task_id") or "")
    r["group_id"] = str(r.get("group_id") or "") or None
    r["panel"] = r.get("panel") if split == "PROSPECTIVE" else None
    r["constituents"] = [str(c) for c in (r.get("constituents") or ())]
    r["kind"] = str(r.get("kind") or ("composite%d" % len(r["constituents"]) if len(r["constituents"]) > 1 else "single"))
    r["task_family"] = LE.task_family(r["task_id"], r["kind"], r.get("family"))
    r["depth"] = LE.composite_depth(r["kind"], r["constituents"])
    r["program"] = str(r.get("program") or "unknown")
    r["locality"] = str(r.get("locality") or "unknown")
    r["input_source"] = str(r.get("input_source") or "hidden_log")
    r["input_index"] = _int0(r.get("input_index"))
    r["replicate"] = _int0(r.get("replicate"))
    status = str(r.get("status") or "")
    r["completed"] = status in COMPLETED_STATUSES
    r["infra"] = status in INFRA_STATUSES
    r["checks"] = [c for c in (r.get("subcall_checks") or r.get("checks") or ()) if isinstance(c, Mapping)]
    for name in ("subcalls_dispatched", "subcalls_answered", "subcalls_refused", "subcalls_refused_deadline", *TRIAGE_COUNTS):
        r[name] = LE._int(r.get(name))
    if r.get("program_outcome") not in PROGRAM_OUTCOMES:  # rows before Q3's field: from the status and the flags
        r["program_outcome"] = (None if not r["completed"] else "abstained" if status == "abstained" or r.get("abstained") is True
                                else "accepted" if r.get("accepted") is True
                                else "oracle_rejected" if r.get("accepted") is False else None)
    pr = r.get("private_record")
    if pr and root is not None and not Path(str(pr)).is_absolute():
        r["private_record"] = str(Path(root) / str(pr))
    r["key"] = probe_key(r)
    return r


def load_probe_rows(path: Path) -> list[dict[str, Any]]:
    """Rows of one `probe_runs.jsonl`: the latest row per probe key; a torn LAST line is skipped, a malformed line
    anywhere else is an error; rows of another schema are ignored."""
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
        if not isinstance(row, Mapping) or row.get("schema") not in (None, PROBE_SCHEMA):
            continue
        r = normalize_probe(row, root=path.parent)
        latest[r["key"]] = r
    return list(latest.values())


def load_probe_dirs(dirs: Iterable[Path]) -> list[dict[str, Any]]:
    """Rows of every `<dir>/probe_runs.jsonl` (or a `probe_runs.jsonl` path); later directories win on a key."""
    out: dict[str, dict[str, Any]] = {}
    for d in dirs:
        p = Path(d)
        p = p if p.is_file() else p / PROBE_FILE
        if not p.is_file():
            raise FileNotFoundError(f"no {PROBE_FILE} at {p}")
        for r in load_probe_rows(p):
            out[r["key"]] = r
    return list(out.values())


def common_replicates(rows: Sequence[Mapping[str, Any]], k: int, eval_order: Sequence[str] = ()) -> list[dict[str, Any]]:
    """The first `k` replicates of every probe unit (task, input source, program, input index, locality), ordered by
    the evaluation's position in `eval_order` (then its id) and the replicate number: the design every program and task
    shares, so that extra replicates of some units (CG-M's triage) do not reweight LID-2, LID-5 or LID-3b."""
    pos = {e: i for i, e in enumerate(eval_order)}
    units: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
    for r in rows:
        units.setdefault((r["task_id"], r.get("input_source"), r.get("program"), r.get("input_index"), r.get("locality")),
                         []).append(r)
    out = []
    for rs in units.values():
        rs = sorted(rs, key=lambda r: (pos.get(str(r.get("eval_id")), len(pos)), str(r.get("eval_id")), int(r.get("replicate") or 0)))
        out.extend(dict(r) for r in rs[:k])
    return out


# --------------------------------------------------------------------------------------------------
# Labels
# --------------------------------------------------------------------------------------------------


@dataclass
class Labels:
    checks: dict[tuple[str, str, int, str], dict[str, Any]] = field(default_factory=dict)
    decompositions: dict[tuple[str, str, int], dict[str, Any]] = field(default_factory=dict)
    meta: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)  # per task: `target_method_lines`

    @property
    def labeller_hashes(self) -> set[str]:
        return {str(m.get("labeller_sha256")) for m in self.meta}

    @property
    def confirmatory(self) -> set[bool]:
        return {bool(m.get("confirmatory")) for m in self.meta}


def load_labels(paths: Iterable[Path]) -> Labels:
    """Label rows of every file; a later file wins on a key."""
    out = Labels()
    for p in paths:
        for line in Path(p).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, Mapping) or row.get("schema") != LABEL_SCHEMA:
                continue
            kind = row.get("label")
            if kind == "meta":
                out.meta.append(dict(row))
            elif kind == "task":
                out.tasks[str(row["task_id"])] = dict(row)
            elif kind == "check":
                out.checks[(str(row["source"]), str(row["record"]), int(row.get("call_index") or 0), str(row["check"]))] = dict(row)
            elif kind == "decomposition":
                out.decompositions[(str(row["source"]), str(row["record"]), int(row.get("call_index") or 0))] = dict(row)
    return out


# --------------------------------------------------------------------------------------------------
# Probe sub-call rows
# --------------------------------------------------------------------------------------------------

_PROBE_BASE = ("eval_id", "task_id", "group_id", "split", "panel", "kind", "task_family", "depth", "program",
               "program_hash", "locality", "input_source", "input_index", "replicate", "purpose", "locate_input_source",
               "program_outcome", *LE.PROMPT_FLAGS)


def probe_subcall_rows(rows: Sequence[Mapping[str, Any]], labels: Labels | None = None) -> list[dict[str, Any]]:
    """One row per dispatched sub-call of every completed probe call (`lid_eval.call_subcall_rows`, source `probe`)."""
    out: list[dict[str, Any]] = []
    for r in rows:
        if not r.get("completed"):
            continue
        checks = list(r.get("checks") or ())
        base = {k: r.get(k) for k in _PROBE_BASE}
        base.update(run_key=r["key"], arm="probe", call_index=0, constituent=None, invoked_by="probe",
                    dispatch_known=r.get("subcalls_dispatched") is not None,
                    unlinked_checks=sum(1 for c in checks if c.get("linked") is not True))
        out.extend(LE.call_subcall_rows(base, checks, dispatched=r.get("subcalls_dispatched"),
                                        answered=r.get("subcalls_answered"), labels=(labels.checks if labels else None),
                                        source="probe", record=r["key"], call_index=0, locality=r["locality"]))
    return out


# --------------------------------------------------------------------------------------------------
# CG-M: decomposition of multi-failure logs
# --------------------------------------------------------------------------------------------------


def _comb2(n: int) -> float:
    return n * (n - 1) / 2.0


def _canonical(part: Sequence[Hashable]) -> tuple[int, ...]:
    seen: dict[Hashable, int] = {}
    return tuple(seen.setdefault(x, len(seen)) for x in part)


def adjusted_rand_index(truth: Sequence[Hashable], pred: Sequence[Hashable]) -> float | None:
    """Hubert-Arabie adjusted Rand index of two labelings of the same items; None for fewer than 2 items. When the
    index is degenerate (expected = maximum, e.g. both partitions trivial), 1.0 for identical partitions, else 0.0."""
    n = len(truth)
    if n != len(pred):
        raise ValueError("labelings of different length")
    if n < 2:
        return None
    cont = Counter(zip(truth, pred))
    a = Counter(truth)
    b = Counter(pred)
    index = sum(_comb2(v) for v in cont.values())
    sa, sb = sum(_comb2(v) for v in a.values()), sum(_comb2(v) for v in b.values())
    expected = sa * sb / _comb2(n)
    maximum = (sa + sb) / 2.0
    if math.isclose(maximum, expected):
        return 1.0 if _canonical(truth) == _canonical(pred) else 0.0
    return (index - expected) / (maximum - expected)


def decomposition_summary(label: Mapping[str, Any]) -> dict[str, Any]:
    """CG-M quantities of one labelled triage call (a `decomposition` label row).

    - `ari_lm` / `ari_rule`: adjusted Rand index of the LM's / the rule's defects against the true constituent map,
      over the failure records the map assigns to exactly one constituent (a record without a defect is a defect of
      its own); composites only (a single's true partition is trivial).
    - `found_lm[j]` / `found_rule[j]`: constituent j's fault site (a method its reference fix touches) is the fault
      site of at least one of j's OWN records (its failing tests), i.e. of some defect; a record whose site belongs to
      another constituent credits nobody; `recall_*` is their mean (per-constituent fault-site recall).
    - `record_acc_*`: share of mapped records whose fault site belongs to their OWN constituent.
    - `listed[j]`: constituent j's fault site is among the candidate options of one of j's own records (the
      attainable ceiling).
    - `reached[j]`: the LM was asked about at least one of j's own records (`asked`; None on labels without it);
      `reach` their mean.
    - `recall_rule_frame`: the recall of the older first-production-frame rule (`rule_fault_site_frame`; descriptive).
    - Q1's counts (`TRIAGE_COUNTS`) when the label has them; `omitted_failures`, which the program writes only when
      positive, is records in the log minus records listed when the log's count is known.
    - `n_attributed`: records with at least one own constituent (0 on inputs no composition map covers, e.g. the
      public reproduction probes, whose failing tests are the probes' own)."""
    k = int(label.get("n_constituents") or 1)
    recs = [x for x in label.get("records") or () if isinstance(x, Mapping)]
    mapped = [(i, x) for i, x in enumerate(recs) if isinstance(x.get("constituent"), int)]
    own = [_own(x) for x in recs]
    out: dict[str, Any] = {"n_records": len(recs), "n_mapped": len(mapped), "n_constituents": k}
    for who in ("lm", "rule", "rule_frame"):
        if who == "rule_frame":  # the older first-frame rule: fault-site hits only (its defects are not recorded)
            found = [any(j in (x.get("rule_frame_hits") or ()) and j in o for x, o in zip(recs, own)) for j in range(k)]
            out["found_rule_frame"] = found
            out["recall_rule_frame"] = sum(found) / k if k else None
            continue
        if k >= 2 and len(mapped) >= 2:
            truth = [x["constituent"] for _, x in mapped]
            pred = [x.get(f"{who}_defect") if isinstance(x.get(f"{who}_defect"), int) else ("solo", i) for i, x in mapped]
            out[f"ari_{who}"] = adjusted_rand_index(truth, pred)
        else:
            out[f"ari_{who}"] = None
        found = [any(j in (x.get(f"{who}_hits") or ()) and j in o for x, o in zip(recs, own)) for j in range(k)]
        out[f"found_{who}"] = found
        out[f"recall_{who}"] = sum(found) / k if k else None
        out[f"record_acc_{who}"] = (sum(1 for _, x in mapped if x["constituent"] in (x.get(f"{who}_hits") or ())) / len(mapped)
                                    if mapped else None)
    listed = label.get("listed")
    out["listed"] = [bool(v) for v in listed] if isinstance(listed, list) and len(listed) == k else None
    if any("asked" in x for x in recs):
        out["reached"] = [any(x.get("asked") is True and j in o for x, o in zip(recs, own)) for j in range(k)]
        out["reach"] = sum(out["reached"]) / k if k else None
    else:
        out["reached"] = out["reach"] = None
    out.update({c: label.get(c) for c in TRIAGE_COUNTS})
    if out.get("omitted_failures") is None and isinstance(out.get("records_total"), int):
        out["omitted_failures"] = max(0, out["records_total"] - len(recs))
    out["n_attributed"] = sum(1 for o in own if o)
    return out


def _own(rec: Mapping[str, Any]) -> list[int]:
    """A failure record's own constituents (`constituents`; older labels: `constituent`)."""
    cs = rec.get("constituents")
    if isinstance(cs, list):
        return [c for c in cs if isinstance(c, int) and not isinstance(c, bool)]
    c = rec.get("constituent")
    return [c] if isinstance(c, int) and not isinstance(c, bool) else []


def decomposition_rows(rows: Sequence[Mapping[str, Any]], labels: Labels | None) -> list[dict[str, Any]]:
    """One CG-M row per completed, labelled probe triage call: the probe row's content-free fields plus
    `decomposition_summary`."""
    out = []
    if labels is None:
        return out
    for r in rows:
        if not r.get("completed"):
            continue
        lab = labels.decompositions.get(("probe", r["key"], 0))
        if lab is None:
            continue
        summary = decomposition_summary(lab)
        for c in TRIAGE_COUNTS:  # Q3's row fields win over the label's copy
            if r.get(c) is not None:
                summary[c] = r[c]
        out.append({**{k: r.get(k) for k in _PROBE_BASE}, "key": r["key"], "constituents": list(r.get("constituents") or ()),
                    **summary})
    return out


# --------------------------------------------------------------------------------------------------
# LID coverage (descriptive)
# --------------------------------------------------------------------------------------------------


def _row_level_invocations(run: Mapping[str, Any]) -> dict[str, int | None]:
    """Q3's row-level counts (`program_calls_executor`, `program_calls_hook`; alternative spellings tolerated)."""
    out: dict[str, int | None] = {}
    for who in ("executor", "hook"):
        v = None
        for name in (f"program_calls_{who}", f"program_calls_by_{who}", f"{who}_program_calls"):
            if LE._int(run.get(name)) is not None:
                v = run[name]
                break
        out[who] = v
    return out


def run_coverage(run: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """LID coverage of one completed run (`calls`: its `lid_eval.subcall_rows`).

    A program call is VERIFIED when the kernel accepted it (`accepted`); a run is COVERED when some verified call has
    at least one answered, linked sub-call; reported combined and split by who invoked the call (`lid_eval.invoked_by`:
    executor, hook; a call without `invoked_by` is the executor's, `unknown` only when P1 could not attribute it). A
    composite constituent is covered when such a sub-call carries a label attributing it to that constituent (combined
    and per invoker). The row-level counts (`program_calls_executor`, `program_calls_hook`) are reported alongside."""
    pcs = [c for c in run.get("program_calls") or () if isinstance(c, Mapping)]
    by_call: dict[int, list[Mapping[str, Any]]] = {}
    for c in calls:
        by_call.setdefault(int(c["call_index"]), []).append(c)
    who_calls: Counter[str] = Counter(LE.invoked_by(c, run) for c in pcs)
    covered: dict[str, bool] = {"executor": False, "hook": False, "unknown": False}
    sub_answered: Counter[str] = Counter()
    sub_verified: Counter[str] = Counter()
    constituents: dict[str, set[int]] = {"executor": set(), "hook": set(), "unknown": set()}
    verified_calls: Counter[str] = Counter()
    for i, pc in enumerate(pcs):
        who = LE.invoked_by(pc, run)
        rows = [x for x in by_call.get(i, ()) if x.get("answered") and x.get("family") != "unknown"]
        sub_answered[who] += len(rows)
        if pc.get("accepted") is True:
            verified_calls[who] += 1
            sub_verified[who] += len(rows)
            if rows:
                covered[who] = True
                constituents[who] |= {int(x["constituent"]) for x in rows if isinstance(x.get("constituent"), int)}
    k = len(run.get("constituents") or ()) if LE.is_composite(run.get("kind")) else 0

    def inside(cs: set[int]) -> list[int] | None:
        return sorted(c for c in cs if 0 <= c < k) if k else None

    return {"run_key": run["key"], "task_id": run["task_id"], "arm": run["arm"], "split": run["split"],
            "panel": run.get("panel"), "kind": run["kind"], "program_calls": len(pcs),
            "program_calls_by": dict(who_calls), "row_level_calls": _row_level_invocations(run),
            "verified_calls_by": dict(verified_calls), "answered_subcalls_by": dict(sub_answered),
            "verified_subcalls_by": dict(sub_verified),
            "covered": any(covered.values()), "covered_by": covered,
            "constituents": k, "constituents_covered": inside(set().union(*constituents.values())),
            "constituents_covered_by": {w: inside(cs) for w, cs in constituents.items()}}


def coverage_table(runs: Sequence[Mapping[str, Any]], calls: Sequence[Mapping[str, Any]],
                   arms: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Per arm, split and kind: completed runs, runs with program calls and the share of covered runs (combined, and
    executor-invoked, hook-invoked), program calls and verified sub-calls per run (combined and per invoker), and for
    composites the share of constituents covered (combined and per invoker). Descriptive; no floor."""
    by_run: dict[str, list[Mapping[str, Any]]] = {}
    for c in calls:
        by_run.setdefault(c["run_key"], []).append(c)
    cells: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for r in runs:
        if not r.get("completed") or (arms is not None and r["arm"] not in arms):
            continue
        cov = run_coverage(r, by_run.get(r["key"], ()))
        kind = "composite" if LE.is_composite(r.get("kind")) else "single"
        split = f"{r['split']}/{r.get('panel') or '-'}"
        cells.setdefault((r["arm"], split, kind), []).append(cov)
    out = []
    for (arm, split, kind), xs in sorted(cells.items()):
        n = len(xs)
        row: dict[str, Any] = {"arm": arm, "split": split, "kind": kind, "runs": n,
                               "runs_with_program_calls": sum(1 for x in xs if x["program_calls"]),
                               "covered_share": sum(1 for x in xs if x["covered"]) / n,
                               "program_calls_per_run": sum(x["program_calls"] for x in xs) / n,
                               "verified_subcalls_per_run": sum(sum(x["verified_subcalls_by"].values()) for x in xs) / n}
        for who in ("executor", "hook", "unknown"):
            row[f"runs_with_{who}_calls"] = sum(1 for x in xs if x["program_calls_by"].get(who))
            row[f"covered_by_{who}_share"] = sum(1 for x in xs if x["covered_by"][who]) / n
            row[f"program_calls_{who}_per_run"] = sum(x["program_calls_by"].get(who, 0) for x in xs) / n
            row[f"verified_subcalls_{who}_per_run"] = sum(x["verified_subcalls_by"].get(who, 0) for x in xs) / n
        if kind == "composite":
            tot = sum(x["constituents"] for x in xs)
            row["constituents"] = tot
            row["constituents_covered_share"] = (sum(len(x["constituents_covered"] or ()) for x in xs) / tot) if tot else None
            for who in ("executor", "hook"):
                row[f"constituents_covered_by_{who}_share"] = (
                    sum(len(x["constituents_covered_by"][who] or ()) for x in xs) / tot) if tot else None
        out.append(row)
    return out
