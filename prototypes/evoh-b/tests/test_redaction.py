"""P1 capture redaction (full-p-plan §7.2, §8.1): 0 unredacted planted secrets over >= 50 types,
fail-closed behaviour, path denylist, structure preservation, and the benign false-positive rate.

Set `EVOH_WRITE_REDACTION_REPORT=1` to measure the full benign corpus (~80 MB, ~1 min) and write
`work/evoh-p-track/p1/redaction_report.json`; by default a deterministic subset is measured.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any

import pytest

from core.redaction import (
    DEFAULT_DETECTORS,
    DETECTOR_NAMES,
    DROPPED,
    MAX_DEPTH,
    REDACTOR_VERSION,
    Detector,
    RedactionError,
    key_class,
    redact_capture,
    redact_records,
    redact_text,
    sensitive_path_reason,
)
from tests.support.secret_corpus import (
    DEFAULT_SEED,
    SECRET_TYPES,
    build_denylist_cases,
    build_secret_corpus,
    generated_benign_texts,
    iter_strings,
    leaked_cores,
    password,
    rs,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
GSON_SOURCES = REPO_ROOT / "references" / "projects" / "gson"
PILOT = REPO_ROOT / "work" / "evoh-a-pilot"
REPORT_PATH = REPO_ROOT / "work" / "evoh-p-track" / "p1" / "redaction_report.json"
FULL = os.environ.get("EVOH_WRITE_REDACTION_REPORT") == "1"
CONTEXT_FAMILIES = {
    "java": ("java", "java_", "kotlin", "aws_java", "basic_java", "twilio_java", "mongo_java", "jdbc_mysql_java", "pem_java"),
    "python": ("python",),
    "js": ("js", "auth_js"),
    "log": ("log", "auth_http_log", "basic_log", "pg_uri_log", "sas_log"),
    "stack_trace": ("stack_trace",),
    "json": ("json", "aws_sts_json", "pem_json", "entropy_json", "docker_auth_json", "azure_conn_json"),
    "yaml": ("yaml", "pem_yaml", "pg_uri_yaml", "apikey_yaml", "entropy_yaml"),
    "properties": ("properties", "gradle_props", "twilio_props"),
    "env": ("env", "aws_env", "pg_uri_env", "azure_conn_env"),
    "shell": ("shell", "putty_raw", "pem_raw"),
    "curl": ("curl", "auth_curl", "basic_curl", "apikey_curl"),
    "url": ("url", "sas_url", "s3_presigned"),
    "opencode_record": ("opencode_", "pem_read_record", "npmrc_record", "gcp_sa_record"),
    "http_record": ("http_capture", "auth_headers_dict", "apikey_dict", "cookie_dict"),
}


@pytest.fixture(scope="module")
def corpus():
    return build_secret_corpus(DEFAULT_SEED)


@pytest.fixture(scope="module")
def redacted(corpus):
    return {d.doc_id: redact_capture(d.payload) for d in corpus}


# --------------------------------------------------------------------------------------------------
# Secret corpus
# --------------------------------------------------------------------------------------------------


def test_corpus_is_deterministic_and_covers_50_types_in_realistic_contexts(corpus) -> None:
    types = {d.secret_type for d in corpus} - {"mixed_session"}
    assert len(types) >= 50
    assert len(SECRET_TYPES) == len(types)
    again = build_secret_corpus(DEFAULT_SEED)
    assert [json.dumps(d.payload, sort_keys=True) for d in again] == [json.dumps(d.payload, sort_keys=True) for d in corpus]
    other = build_secret_corpus(DEFAULT_SEED + 1)
    assert json.dumps(other[0].payload) != json.dumps(corpus[0].payload)
    contexts = {d.context for d in corpus}
    for family, prefixes in CONTEXT_FAMILIES.items():
        assert any(c.startswith(prefixes) for c in contexts), family
    assert all(isinstance(d.payload, (str, dict, list)) for d in corpus)
    assert any(isinstance(d.payload, list) for d in corpus) and any(isinstance(d.payload, dict) for d in corpus)


def test_zero_unredacted_planted_secrets_per_type(corpus, redacted) -> None:
    planted: Counter[str] = Counter()
    leaked: dict[str, list[str]] = defaultdict(list)
    for d in corpus:
        out = redacted[d.doc_id]
        assert out.ok, (d.doc_id, out.error)
        for p in d.secrets:
            planted[p.secret_type] += 1
            leaks = leaked_cores(out.value, p)
            if leaks:
                leaked[p.secret_type].append(f"{d.doc_id}: {leaks}")
    assert len(planted) >= 50
    for st in SECRET_TYPES:
        assert planted[st.name] >= 1, st.name
        assert not leaked.get(st.name), f"{st.name} leaked in {leaked.get(st.name)}"
    assert not leaked


def test_every_planted_document_reports_a_redaction(corpus, redacted) -> None:
    for d in corpus:
        rep = redacted[d.doc_id].report
        assert rep["total"] >= len(d.secrets) or rep["dropped_strings"], d.doc_id


def test_report_holds_no_secret_values_or_hashes(corpus, redacted) -> None:
    for d in corpus:
        blob = json.dumps(redacted[d.doc_id].report)
        for p in d.secrets:
            for core in p.cores:
                assert core not in blob
                assert hashlib.sha256(core.encode()).hexdigest() not in blob
                assert hashlib.sha1(core.encode()).hexdigest() not in blob
        assert set(redacted[d.doc_id].report["counts"]) <= set(DETECTOR_NAMES) | {"sensitive_field"}


def _shape(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _shape(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_shape(v) for v in obj]
    return type(obj).__name__


def test_structure_and_non_secret_content_are_preserved(corpus, redacted) -> None:
    for d in corpus:
        if isinstance(d.payload, str):
            continue
        out = redacted[d.doc_id].value
        assert _shape(out) == _shape(d.payload), d.doc_id
    rec = next(d for d in corpus if d.context == "opencode_shell")
    out = redacted[rec.doc_id].value
    assert out["part"]["tool"] == "shell" and out["part"]["state"]["status"] == "completed"
    assert out["sessionID"] == rec.payload["sessionID"] and out["timestamp"] == rec.payload["timestamp"]
    assert out["part"]["state"]["input"] == rec.payload["part"]["state"]["input"]
    assert "UPLOAD_ENDPOINT=https://api.example.com" in out["part"]["state"]["output"]
    assert "<redacted:" in out["part"]["state"]["output"]
    text = "def f(x):\n    return x + 1\n# no secrets here\n"
    assert redact_text(text)[0] == text


def test_redaction_is_idempotent(corpus, redacted) -> None:
    for d in corpus[::7]:
        once = redacted[d.doc_id].value
        twice = redact_capture(once)
        assert twice.ok and twice.value == once and twice.report["total"] == 0, d.doc_id


def test_records_with_sensitive_keys_and_secret_keys() -> None:
    import random

    rng = random.Random(7)
    pw = password(rng)
    tok = "gh" + "p_" + rs(rng, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", 36)
    rec = {
        "headers": {"Authorization": "Token " + rs(rng, "abcdef0123456789", 40), "Accept": "*/*", "Cookie": "sid=" + rs(rng, "abcdef0123456789", 32)},
        "form": {"username": "ada", "password": pw, "remember": True, "attempts": 3, "password_hint": "favourite city"},
        tok: "keys can carry values too",
        "nested": [{"client_secret": "x" + pw}, None, 1.5],
    }
    out = redact_capture(rec)
    assert out.ok
    blob = json.dumps(out.value)
    assert pw not in blob and tok not in blob and rec["headers"]["Cookie"][4:] not in blob
    assert out.value["headers"]["Accept"] == "*/*"
    assert out.value["form"]["username"] == "ada" and out.value["form"]["remember"] is True and out.value["form"]["attempts"] == 3
    assert out.value["form"]["password_hint"] == "favourite city"
    assert "<redacted:github_token>" in out.value
    assert out.value["nested"][1] is None and out.value["nested"][2] == 1.5
    assert out.report["counts"]["sensitive_field"] >= 4
    assert tok not in json.dumps(out.report)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("password", "strong"), ("DB_PASSWORD", "strong"), ("keyStorePassword", "strong"), ("client_secret", "strong"),
        ("apiKey", "header"), ("api_key_v2", "strong"), ("private_key", "strong"), ("gpg.secretKeyRingFile", None), ("signingKey", "strong"), ("GITHUB_TOKEN", "weak"), ("_authToken", "weak"), ("Authorization", "header"),
        ("password_hint", None), ("PASSWORD_MIN_LENGTH", None), ("tokenType", None), ("max_tokens", None),
        ("JsonToken", None), ("nextToken", None), ("PWD", None), ("author", None), ("sessionID", None),
        ("TypeTokenTest.class.getDeclaredMethod", None), ("pass_rate", None), ("db_pass", "strong"),
    ],
)
def test_key_classification(key: str, expected: str | None) -> None:
    assert key_class(key) == expected


def test_high_entropy_detector_needs_a_whole_context_word() -> None:
    import random

    rng = random.Random(11)
    v = rs(rng, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", 28)
    hits = [f'{{"hmac_key": "{v}"}}', f'COOKIE_SIG = "{v}"', f"NEXTAUTH_SEED={v}", f"jwt:\n  signing-salt: {v}\n"]
    misses = [
        f'STUDIES = ("author-study-1", "{v}")', f'encrypt(key, "{v}")', f"sig:{v}:compile", f'"sessionID": "{v}"',
        f'"messageID": "{v}"', f'cache_key = "{v}"', f'"itemId": "{v}"',
    ]
    for t in hits:
        out, rep = redact_text(t)
        assert v not in out and rep.counts["high_entropy_secret_context"] == 1, t
    for t in misses:
        assert redact_text(t)[0] == t, t


# --------------------------------------------------------------------------------------------------
# Fail closed
# --------------------------------------------------------------------------------------------------


def _crashing_detector() -> Detector:
    def boom(m, s):
        raise ValueError(f"validator saw {s}")

    return Detector("boom", re.compile(r"(?P<s>hunter\w+)"), ("s",), ("hunter",), boom)


def test_crashing_detector_stores_nothing() -> None:
    dets = (*DEFAULT_DETECTORS, _crashing_detector())
    out = redact_capture({"messages": [{"text": "the password is hunter2xyz"}]}, detectors=dets)
    assert not out.ok and out.value is None and out.report is None
    assert "hunter2xyz" not in out.error and out.error.startswith("ValueError")
    with pytest.raises(ValueError):
        redact_text("hunter2xyz", detectors=dets)
    clean = redact_capture({"messages": [{"text": "nothing to see"}]}, detectors=dets)
    assert clean.ok


def test_non_converging_detector_fails_closed() -> None:
    loop = Detector("aa", re.compile(r"a+"), (0,), ("a",))
    out = redact_capture("banana", detectors=(loop,))
    assert not out.ok and out.value is None and "converge" in out.error
    with pytest.raises(RedactionError):
        redact_text("aa", detectors=(loop,))


class _Opaque:
    def __str__(self) -> str:
        return "password=hunter2xyz"


def _cyclic_dict() -> dict[str, Any]:
    d: dict[str, Any] = {"a": 1}
    d["self"] = d
    return d


def _cyclic_list() -> list[Any]:
    lst: list[Any] = [1]
    lst.append([lst])
    return lst


def _deep(n: int) -> Any:
    v: Any = "leaf"
    for _ in range(n):
        v = [v]
    return v


@pytest.mark.parametrize(
    "obj",
    [
        {"a": {1, 2}},
        {"a": b"password=hunter2xyz"},
        {"a": _Opaque()},
        {1: "x"},
        {"a": [{"b": (1, {2: 3})}]},
        _cyclic_dict(),
        _cyclic_list(),
        _deep(MAX_DEPTH + 5),
        {"part": {"state": {"input": {"path": ".env"}, "output": {"x": {1, 2}}}}},
    ],
    ids=["set", "bytes", "object", "int-key", "nested-int-key", "cyclic-dict", "cyclic-list", "too-deep", "untraversable-under-denylisted-record"],
)
def test_untraversable_input_stores_nothing(obj: Any) -> None:
    out = redact_capture(obj)
    assert not out.ok and out.value is None and out.report is None
    assert "hunter2xyz" not in out.error


def test_unreadable_record_stream_stores_nothing() -> None:
    def gen():
        yield {"type": "text", "text": "ok"}
        raise OSError("disk")

    out = redact_records(gen())
    assert not out.ok and out.value is None
    ok = redact_records(iter([{"type": "text", "text": "ok"}]))
    assert ok.ok and ok.value == [{"type": "text", "text": "ok"}]


def test_shared_subtrees_are_not_cycles() -> None:
    shared = {"k": "v"}
    out = redact_capture({"a": shared, "b": [shared, shared]})
    assert out.ok and out.value == {"a": {"k": "v"}, "b": [{"k": "v"}, {"k": "v"}]}


# --------------------------------------------------------------------------------------------------
# Path denylist
# --------------------------------------------------------------------------------------------------


def test_denylisted_paths_drop_record_content() -> None:
    cases = build_denylist_cases(DEFAULT_SEED)
    assert len(cases) >= 30
    for c in cases:
        out = redact_capture(c.payload)
        assert out.ok, c.case_id
        strings = list(iter_strings(out.value))
        for h in c.hidden:
            assert all(h not in s for s in strings), c.case_id
        assert c.rule in out.report["dropped"].values(), (c.case_id, out.report["dropped"])
        part = out.value["part"]
        assert part["tool"] == c.payload["part"]["tool"] and part["id"] == c.payload["part"]["id"]
        assert part["state"]["status"] == "completed"
        inp = c.payload["part"]["state"]["input"]
        if "path" in inp:
            assert part["state"]["input"]["path"] == inp["path"]
        assert any(DROPPED in s for s in strings)


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        (".env", "env_file"), ("a/b/.env.production", "env_file"), ("k8s/prod.env", "env_file"), ("certs/x.pem", "key_file"),
        ("x.key", "key_file"), ("store.jks", "keystore"), ("C:\\Users\\u\\.ssh\\id_ed25519", "ssh_key"), ("~/.npmrc", "credentials_file"),
        ("/home/u/.docker/config.json", "credentials_file"), ("$HOME/.aws/credentials", "cloud_credentials"),
        ("gcp/service-account.json", "cloud_credentials"), ("credentials.json", "cloud_credentials"), (".git-credentials", "credentials_file"),
        ("README.md", None), ("src/main/java/com/google/gson/JsonReader.java", None), ("environment.md", None), ("docs/keys.md", None),
        ("src/test/resources/keystore-howto.txt", None), ("pom.xml", None),
    ],
)
def test_path_denylist_rules(path: str, rule: str | None) -> None:
    assert sensitive_path_reason(path) == rule


def test_diff_sections_for_sensitive_files_are_dropped_and_others_kept() -> None:
    import random

    rng = random.Random(3)
    plain = "v" + rs(rng, "abcdefghijklmnopqrstuvwxyz", 12, mixed=False)
    diff = (
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -1 +1 @@\n-int a = 1;\n+int a = 2;\n"
        f"diff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-X=1\n+X={plain}\n"
        "diff --git a/src/B.java b/src/B.java\n--- a/src/B.java\n+++ b/src/B.java\n@@ -1 +1 @@\n-b\n+c\n"
    )
    out, rep = redact_text(diff)
    assert plain not in out and "+int a = 2;" in out and "+c\n" in out and "diff --git a/.env b/.env" in out
    assert rep.dropped_strings == 1


# --------------------------------------------------------------------------------------------------
# Benign false-positive rate (+ report)
# --------------------------------------------------------------------------------------------------


def _benign_sources(full: bool) -> dict[str, list[Path]]:
    gson = sorted(p for p in GSON_SOURCES.rglob("*") if p.is_file() and ".git" not in p.parts) if GSON_SOURCES.is_dir() else []
    traj = sorted(PILOT.rglob("trajectory.md")) if PILOT.is_dir() else []
    streams = sorted(p for p in PILOT.rglob("stdout.jsonl") if p.parent.name == "episode") if PILOT.is_dir() else []
    if not full:
        traj, streams = traj[::12], streams[::20]
    return {"gson_sources": gson, "trajectories": traj, "event_streams": streams}


def _measure_benign(full: bool) -> dict[str, Any]:
    t0 = time.monotonic()
    per_source: dict[str, dict[str, Any]] = {}
    det_counts: Counter[str] = Counter()
    file_hits: list[tuple[str, str, int]] = []
    files = size = hit_files = 0
    sources = _benign_sources(full)

    def account(source: str, label: str, nbytes: int, report: dict[str, Any]) -> None:
        nonlocal files, size, hit_files
        s = per_source.setdefault(source, {"files": 0, "bytes": 0, "redactions": 0, "dropped_strings": 0, "files_with_redactions": 0})
        s["files"] += 1
        s["bytes"] += nbytes
        files += 1
        size += nbytes
        n = int(report["total"])
        s["redactions"] += sum(report["counts"].values())
        s["dropped_strings"] += report["dropped_strings"]
        if n:
            hit_files += 1
            s["files_with_redactions"] += 1
            for det, c in report["counts"].items():
                file_hits.append((label, det, c))
            if report["dropped_strings"]:
                file_hits.append((label, "dropped_sensitive_path", report["dropped_strings"]))
        det_counts.update(report["counts"])
        if report["dropped_strings"]:
            det_counts["dropped_sensitive_path"] += report["dropped_strings"]

    for source in ("gson_sources", "trajectories"):
        for p in sources[source]:
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            out = redact_capture(text)
            assert out.ok, p
            account(source, str(p.relative_to(REPO_ROOT)), len(text.encode()), out.report)
    for p in sources["event_streams"]:
        raw = p.read_text(encoding="utf-8", errors="replace")
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        out = redact_capture(events)
        assert out.ok, p
        account("event_streams", str(p.relative_to(REPO_ROOT)), len(raw.encode()), out.report)
    for label, text in generated_benign_texts(DEFAULT_SEED):
        out = redact_capture(text)
        assert out.ok
        account("generated", label, len(text.encode()), out.report)
    total = sum(det_counts.values())
    mb = size / 1e6
    top_files = Counter()
    for label, det, c in file_hits:
        top_files[(label, det)] += c
    return {
        "mode": "full" if full else "subset",
        "files": files,
        "bytes": size,
        "mb": round(mb, 3),
        "redactions": total,
        "redactions_per_mb": round(total / mb, 4) if mb else 0.0,
        "redactions_per_file": round(total / files, 5) if files else 0.0,
        "files_with_redactions": hit_files,
        "file_fp_rate": round(hit_files / files, 5) if files else 0.0,
        "top_detectors": det_counts.most_common(10),
        "top_files": [[f, d, c] for (f, d), c in top_files.most_common(15)],
        "per_source": per_source,
        "wall_seconds": round(time.monotonic() - t0, 2),
        "throughput_mb_per_s": round(mb / max(time.monotonic() - t0, 1e-6), 2),
    }


def _secret_corpus_summary(corpus, redacted) -> dict[str, Any]:
    per_type: dict[str, dict[str, Any]] = {}
    for d in corpus:
        out = redacted[d.doc_id]
        for p in d.secrets:
            t = per_type.setdefault(p.secret_type, {"planted": 0, "redacted": 0, "leaked": 0, "contexts": set(), "detectors": Counter()})
            t["planted"] += 1
            t["contexts"].add(d.context)
            if leaked_cores(out.value, p):
                t["leaked"] += 1
            else:
                t["redacted"] += 1
        if len(d.secrets) == 1:
            per_type[d.secret_type]["detectors"].update(out.report["counts"])
            if out.report["dropped_strings"]:
                per_type[d.secret_type]["detectors"]["dropped_sensitive_path"] += out.report["dropped_strings"]
    for t in per_type.values():
        t["contexts"] = sorted(t["contexts"])
        t["detectors"] = dict(t["detectors"].most_common())
    planted = sum(t["planted"] for t in per_type.values())
    return {
        "seed": DEFAULT_SEED,
        "documents": len(corpus),
        "secret_types": len([k for k in per_type if k != "mixed_session"]),
        "planted_secrets": planted,
        "unredacted": sum(t["leaked"] for t in per_type.values()),
        "context_kinds": sorted({d.context for d in corpus}),
        "per_type": dict(sorted(per_type.items())),
    }


def test_benign_false_positive_rate_and_report(corpus, redacted) -> None:
    sources = _benign_sources(FULL)
    if not any(sources.values()):
        pytest.skip("benign corpus (gson sources, pilot runs) missing")
    benign = _measure_benign(FULL)
    assert benign["files"] > 50
    # Measured on the full corpus: 8 redactions in 78.8 MB, all a hard-coded test password in Gson's
    # InterceptorTest (all Gson sources are in the subset too, hence ~1.4/MB there). Fail loudly if a
    # detector starts firing on benign text.
    assert benign["redactions_per_mb"] <= 2.0, benign["top_detectors"]
    assert benign["file_fp_rate"] <= 0.02, benign["top_files"]
    if not FULL:
        return
    deny = build_denylist_cases(DEFAULT_SEED)
    deny_rules = Counter(c.rule for c in deny)
    report = {
        "schema": "evoh.redaction_report/v1",
        "redactor_version": REDACTOR_VERSION,
        "generated_by": "prototypes/evoh-a/tests/test_redaction.py (EVOH_WRITE_REDACTION_REPORT=1)",
        "detectors": list(DETECTOR_NAMES) + ["sensitive_field"],
        "entropy_threshold": (
            "high_entropy_secret_context: value >= 16 chars of [A-Za-z0-9+/=_-.~], digit and letter present, "
            "Shannon entropy >= 3.5 bits/char (>= 3.0 for pure hex of >= 32 chars), assigned to a key with a "
            "secret-context word; dotted identifiers, paths and URLs excluded"
        ),
        "secret_corpus": _secret_corpus_summary(corpus, redacted),
        "denylist": {"cases": len(deny), "rules": dict(sorted(deny_rules.items())), "all_dropped": True},
        "fail_closed": [
            "crashing detector -> ok=False, value=None, error names only the exception type",
            "non-converging detector (3 passes) -> ok=False",
            "untraversable input (set, bytes, objects, non-str keys, cycles, depth > 256) -> ok=False",
            "unreadable record stream -> ok=False",
        ],
        "benign_false_positives": benign,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
