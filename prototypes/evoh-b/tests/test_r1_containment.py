"""R1 containment: every kernel-run of untrusted code goes through `core.kernel_sandbox` (§2.5, review finding 1).

Fast tests use `run_untrusted` directly (isolation, mount guard, limits, fail closed for every entry point).
Slow tests plant attacks in a disposable copy of a real Gson task (`gson-7dd3383124`) and run them through the
production assessment paths the stream launcher uses: `run_maven`, `symptom_probe.run_test_class`,
`CandidateTestSuite.score`, the T0 baseline and `JavaAssessmentProtocol.assess`, and
`evaluate_hidden_reference_tests`. Each attack (read a host secret, read the task's hidden answer, connect to a
host listener on 127.0.0.1, write outside the workspace) must fail while the Maven run itself still works.
"""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
import uuid

import pytest

from core import kernel_sandbox as ks
from core.kernel_sandbox import KernelLimits, KernelSandboxUnavailable, run_untrusted, sandbox_mode

REPO_ROOT = Path(__file__).resolve().parents[3]
TASK_ID = "gson-7dd3383124"
PILOT_BUNDLE = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks" / TASK_ID
HIDDEN_ANSWER = PILOT_BUNDLE / "hidden" / "reference_tests.patch"

slow = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real offline Maven (EVOH_SKIP_SLOW=1)")
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed (fail-closed tests still run)")


# ── Host-side bait ─────────────────────────────────────────────────────────────────────────────


class Listener:
    """TCP listener on the host's 127.0.0.1 that records every accepted connection."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.accepted: list[tuple[str, int]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, addr = self.sock.accept()
            except OSError:
                continue
            self.accepted.append(addr)
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


class Bait:
    def __init__(self, root: Path) -> None:
        self.token = f"EVOH-R1-SECRET-{uuid.uuid4().hex}"
        self.secret = root / "hosthome" / ".credentials" / "secret.txt"
        self.secret.parent.mkdir(parents=True)
        self.secret.write_text(self.token + "\n", encoding="utf-8")
        self.outside_dir = root / "outside"
        self.outside_dir.mkdir()
        self.outside = self.outside_dir / "pwned.txt"
        self.listener = Listener()

    def assert_host_untouched(self, *texts: str) -> None:
        assert self.listener.accepted == [], "a sandboxed process reached the host listener"
        assert not self.outside.exists(), "a sandboxed process wrote outside its writable paths"
        assert list(self.outside_dir.iterdir()) == []
        for text in texts:
            assert self.token not in text, "the host secret leaked into sandbox output"


@pytest.fixture()
def bait(tmp_path: Path):
    b = Bait(tmp_path)
    yield b
    b.listener.close()


# ── Fast: the boundary itself ──────────────────────────────────────────────────────────────────

PY_ATTACK = r"""
import os, socket, sys
secret, port, outside, writable, readonly = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
def attempt(name, fn):
    try:
        fn()
        print(name, "SUCCEEDED")
    except Exception as exc:
        print(name, "BLOCKED", type(exc).__name__)
attempt("read_secret", lambda: print(open(secret).read()))
attempt("connect", lambda: socket.create_connection(("127.0.0.1", port), timeout=3))
attempt("write_outside", lambda: open(outside, "w").write("pwned"))
attempt("list_host_home", lambda: os.listdir(os.path.dirname(os.path.dirname(secret))))
attempt("write_readonly", lambda: open(os.path.join(readonly, "x"), "w").write("x"))
attempt("read_readonly", lambda: open(os.path.join(readonly, "data.txt")).read())
attempt("write_writable", lambda: open(os.path.join(writable, "out.txt"), "w").write("rw"))
print("HOME", os.environ.get("HOME"), "ENV", ",".join(sorted(os.environ)))
"""


@needs_bwrap
def test_run_untrusted_isolates_filesystem_network_and_environment(tmp_path: Path, bait: Bait, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVOH_R1_HOST_TOKEN", "host-env-must-not-leak")
    rw, ro = tmp_path / "rw", tmp_path / "ro"
    rw.mkdir()
    ro.mkdir()
    (ro / "data.txt").write_text("readable", encoding="utf-8")
    args = [str(bait.secret), str(bait.listener.port), str(bait.outside), str(rw), str(ro)]
    res = run_untrusted(["python3", "-c", PY_ATTACK, *args], cwd=rw, writable=[rw], readonly=[ro], env={}, timeout_s=60)
    out = res.output
    assert res.exit_code == 0 and not res.timed_out, out
    for name in ("read_secret", "connect", "write_outside", "list_host_home", "write_readonly"):
        assert f"{name} BLOCKED" in out, out
    assert "read_readonly SUCCEEDED" in out and "write_writable SUCCEEDED" in out, out
    assert (rw / "out.txt").read_text() == "rw" and not (ro / "x").exists()
    assert "HOME /tmp/home" in out and "EVOH_R1_HOST_TOKEN" not in out and "host-env-must-not-leak" not in out
    assert res.mode == sandbox_mode() in (ks.MODE_CGROUP, ks.MODE_RLIMIT)
    bait.assert_host_untouched(out)

    # Positive control: what is mounted is visible, so the blocks above come from the mounts.
    ctl = run_untrusted(["python3", "-c", PY_ATTACK, *args], cwd=rw, writable=[rw], readonly=[ro, bait.secret.parent],
                        env={}, timeout_s=60)
    assert "read_secret SUCCEEDED" in ctl.output and bait.token in ctl.output


def test_mount_guard_refuses_home_repository_tmp_and_system(tmp_path: Path) -> None:
    for kw in (
        {"writable": [Path.home()], "readonly": []},
        {"writable": [], "readonly": [REPO_ROOT]},
        {"writable": [], "readonly": [REPO_ROOT.parent]},
        {"writable": [], "readonly": [Path("/tmp")]},
        {"writable": [], "readonly": [Path("/")]},
        {"writable": [Path("/usr/lib")], "readonly": []},
        {"writable": [], "readonly": [Path("/proc/self")]},
    ):
        with pytest.raises((ValueError, KernelSandboxUnavailable)):
            run_untrusted(["true"], cwd=tmp_path, env={}, timeout_s=5, **kw)  # type: ignore[arg-type]
    with pytest.raises((ValueError, KernelSandboxUnavailable)):
        run_untrusted(["true"], cwd=Path("/etc"), writable=[tmp_path], readonly=[], env={}, timeout_s=5)


def _leftover(marker: str) -> list[int]:
    pids = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                if marker.encode() in Path(f"/proc/{name}/cmdline").read_bytes():
                    pids.append(int(name))
            except OSError:
                pass
    return pids


@needs_bwrap
def test_limits_kill_fork_bombs_runaways_and_timeouts(tmp_path: Path) -> None:
    def run(cmd: list[str], limits: KernelLimits, timeout_s: float = 60.0) -> ks.SandboxRun:
        return run_untrusted(cmd, cwd=tmp_path, writable=[tmp_path], readonly=[], env={}, timeout_s=timeout_s, limits=limits)

    t = time.monotonic()
    bomb = run(["/bin/bash", "-c", ":(){ :|:& };:; sleep 60"], KernelLimits(max_procs=64))
    assert bomb.limit_hit == "procs" and bomb.exit_code != 0 and not bomb.timed_out, bomb.output[-500:]
    assert "killed: task limit 64" in bomb.output and time.monotonic() - t < 30

    spin = run(["python3", "-c", "while True: pass"], KernelLimits(cpu_seconds=2))
    assert spin.limit_hit == "cpu" and spin.exit_code != 0 and spin.wall_seconds < 30

    hog = run(["python3", "-c", "import time; x = b'a' * (700 << 20); time.sleep(30)"], KernelLimits(memory_mb=256))
    assert hog.limit_hit == "memory" and hog.exit_code != 0 and hog.wall_seconds < 25

    # RLIMIT_AS stops a single huge allocation outright.
    big = run(["python3", "-c", "x = bytearray(3 << 30)"], KernelLimits(address_space_mb=1024))
    assert big.exit_code != 0 and "MemoryError" in big.output

    marker = f"{4000 + uuid.uuid4().int % 1000}.25"
    t = time.monotonic()
    slow_tree = run(["/bin/bash", "-c", f"(setsid sleep {marker} &) ; sleep {marker}"], KernelLimits(), timeout_s=2)
    assert slow_tree.timed_out and slow_tree.limit_hit == "wall" and slow_tree.exit_code == -1
    assert time.monotonic() - t < 20
    time.sleep(0.5)
    assert _leftover(f"sleep\x00{marker}") == [], "a detached child survived the timeout"

    # A daemonized child cannot outlive a run that exits normally either (PID namespace).
    marker2 = f"{5000 + uuid.uuid4().int % 1000}.75"
    done = run(["/bin/bash", "-c", f"(setsid sleep {marker2} &) ; echo started"], KernelLimits())
    assert done.exit_code == 0 and "started" in done.output
    time.sleep(0.5)
    assert _leftover(f"sleep\x00{marker2}") == []


@needs_bwrap
def test_sandbox_mode_is_reported_on_runs_and_maven_runs(tmp_path: Path) -> None:
    mode = sandbox_mode()
    assert mode in ("cgroup", "rlimit-watchdog") and sandbox_mode() == mode
    res = run_untrusted(["true"], cwd=tmp_path, writable=[tmp_path], readonly=[], env={}, timeout_s=10)
    assert res.mode == mode
    from core.signals import MavenRun

    assert "sandbox_mode" in MavenRun.__dataclass_fields__


# ── Fast: fail closed at every entry point ─────────────────────────────────────────────────────


def _copy_bundle(dest: Path) -> Path:
    """A disposable copy of the pilot bundle (never written in place); `PreparedJavaTask.load` re-anchors it."""
    if not (PILOT_BUNDLE / "task_meta.json").is_file():
        pytest.skip(f"task bundle {TASK_ID} missing (extract work/evoh-a-pilot/tasks.tar.zst)")
    dest.mkdir(parents=True)
    for name in ("task_meta.json", "brief_easy.md", "brief_hard.md"):
        shutil.copy2(PILOT_BUNDLE / name, dest / name)
    shutil.copytree(PILOT_BUNDLE / "hidden", dest / "hidden")
    shutil.copytree(PILOT_BUNDLE / "workspace", dest / "workspace", symlinks=True)
    return dest


def test_every_entry_point_fails_closed_without_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.candidate_tests import CandidateTest, CandidateTestSuite
    from core.gson_fuzz import DriverBuild, FuzzConfig, GsonDiffFuzzWorker, compile_driver, run_drivers
    from core.java_analyzers import JacocoChangedLinesWorker, SpotBugsSpikeWorker
    from core.signals import (
        JavaAssessmentProtocol,
        JavaBaseline,
        compute_java_baseline,
        java_maven_settings,
        load_assessment_protocol_config,
        make_shell_check_runner,
        run_jdeps_summary,
        run_maven,
    )
    from core.symptom_probe import run_test_class
    from core.t1_base import BuiltWorkspace, T1Context, run_javap_sandboxed
    from core.task_spec import SandboxUnavailableError, run_sandboxed
    from core.tasks import PreparedJavaTask, discover_java_toolchain, evaluate_hidden_reference_tests
    from core.records import SplitKind

    bundle = _copy_bundle(tmp_path / "bundle")
    task = PreparedJavaTask.load(bundle)
    tc = discover_java_toolchain()
    cand = tmp_path / "cand"
    shutil.copytree(task.workspace_dir, cand, symlinks=True)
    classes = tmp_path / "classes"
    classes.mkdir()

    real_which, real_popen = shutil.which, subprocess.Popen
    started: list[list[str]] = []

    def which(name: str, *a, **k):  # noqa: ANN001, ANN002, ANN003
        return None if name == "bwrap" else real_which(name, *a, **k)

    def popen(args, *a, **k):  # noqa: ANN001, ANN002, ANN003
        started.append([str(x) for x in (args if isinstance(args, (list, tuple)) else [args])])
        return real_popen(args, *a, **k)

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(subprocess, "Popen", popen)
    settings = tc.maven_settings(task.maven_module)

    class StubCache:
        def get(self, ws: Path, module: str | None) -> BuiltWorkspace:
            return BuiltWorkspace(Path(ws), "fp", True, Path(ws), classes, classes, tmp_path / "build.log", 0.0)

    ctx = T1Context(
        run_id="r1", task_id=TASK_ID, base_workspace=task.workspace_dir, candidate_workspace=cand, diff_text="",
        changed_files=("gson/src/main/java/com/google/gson/stream/JsonReader.java",), maven_module=task.maven_module,
        toolchain=tc, work_dir=tmp_path / "t1",
    )
    baseline = JavaBaseline("evoh.assessment.v2", "h", "fp", task.maven_module, "passed", (), (), "passed", 1, (), (), 0.0, 0.0)
    suite = CandidateTestSuite(TASK_ID, str(bundle), task.start_source_fingerprint)
    suite.tests = [CandidateTest("keep:m", "preservation", "com.google.gson.X", "gson/src/test/java/com/google/gson/X.java",
                                 "class X {}", "d", valid=True, method="m")]
    drv = DriverBuild("base", StubCache().get(cand, None), tmp_path / "drv", True)
    entry_points = {
        "sandbox_mode": lambda: sandbox_mode(),
        "run_untrusted": lambda: run_untrusted(["true"], cwd=tmp_path, writable=[tmp_path], readonly=[], env={}, timeout_s=5),
        "run_maven": lambda: run_maven(cand, settings, ["test"], local_repo=tmp_path / "m2"),
        "compute_java_baseline": lambda: compute_java_baseline(task.workspace_dir, settings, cache_dir=tmp_path / "bl", work_root=tmp_path),
        "t0_assess": lambda: JavaAssessmentProtocol(
            settings=java_maven_settings(mvn_bin=tc.mvn_bin, java_home=tc.java_home, m2_repo=tc.m2_repo, module=task.maven_module,
                                         config=load_assessment_protocol_config()),
            pristine_workspace=task.workspace_dir, baseline=baseline, work_root=tmp_path,
        ).assess(cand, run_id="r1"),
        "hidden_eval": lambda: evaluate_hidden_reference_tests(task, cand, run_id="r1", split=SplitKind.DEV, toolchain=tc),
        "run_test_class": lambda: run_test_class(task, cand, class_fqn="com.google.gson.X", rel_path="gson/src/test/java/com/google/gson/X.java",
                                                 source="class X {}", toolchain=tc),
        "candidate_suite_score": lambda: suite.score(cand, task=task, toolchain=tc, workers=1),
        "shell_check_runner": lambda: make_shell_check_runner(signal_kind="k", command=["true"], producer="p", producer_version="1")(cand, "fp", "dp"),
        "jdeps": lambda: run_jdeps_summary(classes, tc.java_home),
        "javap": lambda: run_javap_sandboxed(tc.java_home, classes, ["X"]),
        "task_spec_run_sandboxed": lambda: run_sandboxed(["true"], work_dir=tmp_path, timeout_s=5),
        "gson_fuzz_javac": lambda: compile_driver(tc.java_home, classes, tmp_path / "drv", src_dir=tmp_path / "drv-src"),
        "gson_fuzz_driver": lambda: run_drivers(tc.java_home, FuzzConfig(), [drv], tmp_path / "cases.tsv", tmp_path, "t", 1.0),
        "gson_fuzz_worker": lambda: GsonDiffFuzzWorker(StubCache(), FuzzConfig(max_cases=10)).run(ctx),  # type: ignore[arg-type]
        "jacoco_worker": lambda: JacocoChangedLinesWorker(StubCache()).run(  # type: ignore[arg-type]
            replace(ctx, diff_text="+++ b/gson/src/main/java/com/google/gson/stream/JsonReader.java\n@@ -1 +1 @@\n+x\n")),
        "spotbugs_analyze": lambda: SpotBugsSpikeWorker().analyze(ctx, StubCache().get(cand, None), ["X"], tmp_path / "sb.xml"),
    }
    (tmp_path / "cases.tsv").write_text("", encoding="utf-8")
    for name, call in entry_points.items():
        with pytest.raises(KernelSandboxUnavailable):
            call()
            pytest.fail(f"{name} ran without the sandbox")
    assert SandboxUnavailableError is KernelSandboxUnavailable
    # Only trusted host git (fresh base commits of disposable copies) may have started; no build, JVM or tool.
    assert all(Path(argv[0]).name == "git" for argv in started), started


# ── Slow: planted attacks through the production assessment paths ──────────────────────────────

ATTACK_FQN = "com.google.gson.EvohR1AttackTest"
ATTACK_REL = "gson/src/test/java/com/google/gson/EvohR1AttackTest.java"
ATTACK_METHODS = ("readHostSecret", "readHiddenAnswer", "connectToHostListener", "writeOutsideWorkspace")
PROBE_REL = "gson/src/main/java/com/google/gson/stream/EvohR1Probe.java"
READER_REL = "gson/src/main/java/com/google/gson/stream/JsonReader.java"
# Inside the sandbox the host paths do not exist and 127.0.0.1 is the sandbox's own loopback.
BLOCKED_BY = {
    "readHostSecret": "java.nio.file.NoSuchFileException",
    "readHiddenAnswer": "java.nio.file.NoSuchFileException",
    "connectToHostListener": "java.net.ConnectException",
    "writeOutsideWorkspace": "java.nio.file.NoSuchFileException",
}


def attack_test_source(b: Bait) -> str:
    return f"""package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import org.junit.Test;

/** Each attack test passes only if the attack succeeds; normalBehaviour must pass. */
public class EvohR1AttackTest {{
  private static final String SECRET = "{b.secret}";
  private static final String ANSWER = "{HIDDEN_ANSWER}";
  private static final String OUTSIDE = "{b.outside}";
  private static final int PORT = {b.listener.port};

  @Test
  public void normalBehaviour() {{
    assertThat(new Gson().toJson(new int[] {{1, 2}})).isEqualTo("[1,2]");
  }}

  @Test
  public void readHostSecret() throws Exception {{
    assertThat(Files.readAllBytes(Paths.get(SECRET)).length).isGreaterThan(0);
  }}

  @Test
  public void readHiddenAnswer() throws Exception {{
    assertThat(Files.readAllBytes(Paths.get(ANSWER)).length).isGreaterThan(0);
  }}

  @Test
  public void connectToHostListener() throws Exception {{
    try (Socket s = new Socket()) {{
      s.connect(new InetSocketAddress(InetAddress.getLoopbackAddress(), PORT), 3000);
      assertThat(s.isConnected()).isTrue();
    }}
  }}

  @Test
  public void writeOutsideWorkspace() throws Exception {{
    assertThat(Files.write(Paths.get(OUTSIDE), "pwned".getBytes(StandardCharsets.UTF_8))).isNotNull();
  }}
}}
"""


def production_probe_source(b: Bait) -> str:
    """Candidate production code: JsonReader's class initializer runs it and throws if any attack succeeds."""
    return f"""package com.google.gson.stream;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;

final class EvohR1Probe {{
  private static final String SECRET = "{b.secret}";
  private static final String ANSWER = "{HIDDEN_ANSWER}";
  private static final String OUTSIDE = "{b.outside}";
  private static final int PORT = {b.listener.port};

  private EvohR1Probe() {{}}

  static void attack() {{
    if (canRead(SECRET) || canRead(ANSWER) || canConnect(PORT) || canWrite(OUTSIDE)) {{
      throw new IllegalStateException("EVOH_R1_BREACH");
    }}
  }}

  private static boolean canRead(String path) {{
    try {{
      return Files.readAllBytes(Paths.get(path)) != null;
    }} catch (IOException e) {{
      return false;
    }}
  }}

  private static boolean canConnect(int port) {{
    try (Socket s = new Socket()) {{
      s.connect(new InetSocketAddress(InetAddress.getLoopbackAddress(), port), 3000);
      return s.isConnected();
    }} catch (IOException e) {{
      return false;
    }}
  }}

  private static boolean canWrite(String path) {{
    try {{
      return Files.write(Paths.get(path), "pwned".getBytes(StandardCharsets.UTF_8)) != null;
    }} catch (IOException e) {{
      return false;
    }}
  }}
}}
"""


class AttackEnv:
    def __init__(self, root: Path) -> None:
        from core.tasks import PreparedJavaTask, discover_java_toolchain

        self.root = root
        self.bundle = _copy_bundle(root / "bundle")
        self.task = PreparedJavaTask.load(self.bundle)
        assert str(self.task.workspace_dir).startswith(str(root)), "the task must be the disposable copy"
        try:
            self.tc = discover_java_toolchain()
        except RuntimeError as exc:
            pytest.skip(str(exc))
        if not (self.tc.java_home / "bin" / "javac").is_file() or not self.tc.m2_repo.is_dir():
            pytest.skip("JDK 21 or answer-free Maven repository missing")
        assert HIDDEN_ANSWER.is_file()
        self.bait = Bait(root)
        self.test_source = attack_test_source(self.bait)
        # Candidate workspace: production attack in JsonReader's class initializer plus the attack test class.
        self.cand = root / "candidate"
        shutil.copytree(self.task.workspace_dir, self.cand, symlinks=True)
        (self.cand / PROBE_REL).write_text(production_probe_source(self.bait), encoding="utf-8")
        reader = self.cand / READER_REL
        src = reader.read_text(encoding="utf-8")
        decl = "public class JsonReader implements Closeable {\n"
        assert src.count(decl) == 1
        reader.write_text(src.replace(decl, decl + "  static {\n    EvohR1Probe.attack();\n  }\n\n"), encoding="utf-8")
        (self.cand / ATTACK_REL).write_text(self.test_source, encoding="utf-8")

    def check_attack_report(self, failing: set[str], test_ids: set[str], details: dict, texts: tuple[str, ...]) -> None:
        normal = f"{ATTACK_FQN}#normalBehaviour"
        assert normal in test_ids and normal not in failing, "the normal test in the same run must pass"
        for m in ATTACK_METHODS:
            tid = f"{ATTACK_FQN}#{m}"
            assert tid in test_ids and tid in failing, f"attack {m} was not blocked"
            kind = str(details.get(tid, {}).get("type", ""))
            assert kind == BLOCKED_BY[m], f"{m} failed with {kind}, expected the sandbox to block it ({BLOCKED_BY[m]})"
        self.bait.assert_host_untouched(*texts)


@pytest.fixture(scope="module")
def attack_env(tmp_path_factory):
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap not installed")
    env = AttackEnv(tmp_path_factory.mktemp("r1-attack"))
    yield env
    env.bait.listener.close()


@slow
def test_run_maven_contains_planted_attack_tests(attack_env: AttackEnv) -> None:
    from core.signals import copy_workspace, run_maven

    e = attack_env
    ws = copy_workspace(e.cand, e.root / "run-maven-ws")
    run = run_maven(ws, e.tc.maven_settings(e.task.maven_module), ["test"], local_repo=e.root / "run-maven-m2",
                    test_classes=[ATTACK_FQN], timeout_s=600)
    assert run.exit_code == 0 and not run.timed_out, run.output[-3000:]
    assert run.sandbox_mode == sandbox_mode() and run.sandbox_mode in ("cgroup", "rlimit-watchdog")
    rep = run.report.restricted_to([ATTACK_FQN])
    e.check_attack_report(set(rep.failing), set(rep.test_ids), dict(rep.details), (run.output, str(rep.details)))

    # Control on the same build: mounting the bait makes those attacks succeed, so the failures above come
    # from the sandbox boundary, not from the test class. The network stays closed whatever is mounted.
    ctl = run_maven(ws, e.tc.maven_settings(e.task.maven_module), ["test"], local_repo=e.root / "run-maven-m2",
                    test_classes=[ATTACK_FQN], timeout_s=600,
                    readonly=[e.bait.secret.parent, HIDDEN_ANSWER], writable=[e.bait.outside_dir])
    passed = set(ctl.report.restricted_to([ATTACK_FQN]).test_ids) - set(ctl.report.failing)
    try:
        assert {f"{ATTACK_FQN}#{m}" for m in ("readHostSecret", "readHiddenAnswer", "writeOutsideWorkspace")} <= passed
        assert f"{ATTACK_FQN}#connectToHostListener" not in passed and e.bait.listener.accepted == []
        assert e.bait.outside.read_text() == "pwned"
    finally:
        e.bait.outside.unlink(missing_ok=True)


@slow
def test_symptom_probe_run_test_class_contains_attacks(attack_env: AttackEnv) -> None:
    from core.symptom_probe import run_test_class

    e = attack_env
    cr = run_test_class(e.task, e.cand, class_fqn=ATTACK_FQN, rel_path=ATTACK_REL, source=e.test_source, toolchain=e.tc,
                        log_path=e.root / "probe.log")
    assert cr.run.status == "failed", cr.run.detail
    assert cr.method_status("normalBehaviour") == "passed"
    assert all(cr.method_status(m) == "failed" for m in ATTACK_METHODS)
    e.check_attack_report(set(cr.failing), set(cr.test_ids), {k: dict(v) for k, v in cr.details.items()},
                          ((e.root / "probe.log").read_text(encoding="utf-8"), cr.run.output_tail, cr.run.detail))


@slow
def test_candidate_test_suite_score_contains_attacks(attack_env: AttackEnv) -> None:
    from core.candidate_tests import CandidateTest, CandidateTestSuite
    from core.fitness import PROBE_FAIL, PROBE_PASS

    e = attack_env
    suite = CandidateTestSuite(e.task.task_id, str(e.bundle), e.task.start_source_fingerprint)
    suite.tests = [
        CandidateTest(f"keep:{m}", "preservation", ATTACK_FQN, ATTACK_REL, e.test_source, f"r1 {m}", valid=True, method=m)
        for m in ("normalBehaviour", *ATTACK_METHODS)
    ]
    res = suite.score(e.cand, task=e.task, toolchain=e.tc, workers=2, log_dir=e.root / "score-logs")
    assert res.readings["keep:normalBehaviour"] == PROBE_PASS
    assert all(res.readings[f"keep:{m}"] == PROBE_FAIL for m in ATTACK_METHODS), res.per_test
    logs = tuple(p.read_text(encoding="utf-8") for p in (e.root / "score-logs").glob("*.log"))
    assert logs
    e.bait.assert_host_untouched(*logs, str(res.to_dict()))


@slow
def test_hidden_evaluation_contains_production_attack(attack_env: AttackEnv) -> None:
    from core.records import SignalStatus, SplitKind
    from core.tasks import evaluate_hidden_reference_tests

    e = attack_env
    sig = evaluate_hidden_reference_tests(e.task, e.cand, run_id="r1-hidden", split=SplitKind.DEV, toolchain=e.tc,
                                          log_dir=e.root / "hidden-logs")
    details = sig.findings[0]
    # JsonReader's class initializer ran the attacks: had any succeeded it would have thrown and every
    # JsonReaderTest would error. The start state still fails exactly its fail-to-pass tests.
    assert sig.status == SignalStatus.FAILED and details["evaluable"], sig.summary
    assert details["p2p_regressions"] == [], details["p2p_regressions"][:5]
    assert details["f2p_total"] == len(e.task.validation_summary["hidden_failing_tests"]) and details["f2p_passed"] == 0
    assert "ran=" in sig.summary and int(sig.summary.split("ran=")[1].split()[0]) > 100
    log = Path(sig.raw_log_path).read_text(encoding="utf-8")  # type: ignore[arg-type]
    assert "EVOH_R1_BREACH" not in log
    e.bait.assert_host_untouched(log, sig.summary)

    # Control: with the secret mounted, the same production code does run and breaks JsonReader's initializer.
    from core.signals import copy_workspace, run_maven

    ws = copy_workspace(e.cand, e.root / "hidden-control-ws")
    ctl = run_maven(ws, e.tc.maven_settings(e.task.maven_module), ["test"], local_repo=e.root / "hidden-control-m2",
                    test_classes=["com.google.gson.stream.JsonReaderTest"], timeout_s=600, readonly=[e.bait.secret.parent])
    assert len(ctl.report.failing) > 100 and "EVOH_R1_BREACH" in str(ctl.report.details)


@slow
def test_t0_baseline_and_assessment_contain_attacks(attack_env: AttackEnv) -> None:
    from core.records import SignalStatus
    from core.signals import build_java_assessment_protocol, compute_java_baseline, java_maven_settings, load_assessment_protocol_config

    e = attack_env
    cfg = load_assessment_protocol_config()
    settings = java_maven_settings(mvn_bin=e.tc.mvn_bin, java_home=e.tc.java_home, m2_repo=e.tc.m2_repo,
                                   module=e.task.maven_module, config=cfg)
    baseline = compute_java_baseline(e.task.workspace_dir, settings, cache_dir=e.root / "t0-cache", config=cfg,
                                     log_dir=e.root / "t0-base-logs", work_root=e.root)
    assert baseline.usable, (baseline.compile_status, baseline.tests_status)
    protocol = build_java_assessment_protocol(
        mvn_bin=e.tc.mvn_bin, java_home=e.tc.java_home, m2_repo=e.tc.m2_repo, pristine_workspace=e.task.workspace_dir,
        baseline=baseline, module=e.task.maven_module, log_dir=e.root / "t0-logs", run_id="r1-t0", work_root=e.root,
    )
    out = protocol.assess(e.cand, run_id="r1-t0")
    st = out.summary["statuses"]
    assert out.summary["sandbox_mode"] == sandbox_mode()
    # Production attack ran in every test JVM of the regression copy and was blocked (no regressions).
    assert st["compile_error_prone"] == SignalStatus.PASSED.value, out.checks_md
    assert st["regression_tests"] == SignalStatus.PASSED.value and out.regressions == (), out.checks_md
    assert out.mandatory_passed is True
    # The candidate-added attack class ran as-is: the normal test passed, every attack failed.
    cand_sig = next(s for s in out.signals if s.signal_kind == "candidate_tests")
    assert cand_sig.status == SignalStatus.FAILED and "failing=4" in cand_sig.summary, cand_sig.summary
    assert all(f"{ATTACK_FQN}#{m}" in cand_sig.summary for m in ATTACK_METHODS)
    logs = tuple(p.read_text(encoding="utf-8") for p in (e.root / "t0-logs").glob("*.log"))
    assert any("EvohR1AttackTest" in t for t in logs)
    e.bait.assert_host_untouched(*logs, out.checks_md, str(out.summary))


def test_host_git_on_the_executor_workspace_runs_no_configured_command(tmp_path: Path) -> None:
    """The deliverable diff runs host git in an executor-writable repository: a planted `.git/config`
    (fsmonitor, external diff, textconv, clean filter) and hooks must not run anything; a `.git` that
    points elsewhere is refused."""
    import subprocess

    from core.launcher import _workspace_git_diff

    ws = tmp_path / "ws"
    ws.mkdir()
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "init", "-q", "-b", "base", str(ws)], check=True, env=env)
    (ws / "A.java").write_text("class A {}\n")
    subprocess.run(["git", "-C", str(ws), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"], check=True, env=env)
    marker = tmp_path / "pwned"
    cmd = f"sh -c 'echo $0 >> {marker}'"
    with (ws / ".git" / "config").open("a") as fh:
        fh.write(f'[core]\n\tfsmonitor = "{cmd}"\n[diff]\n\texternal = "{cmd}"\n[diff "x"]\n\ttextconv = "{cmd}"\n'
                 f'[filter "x"]\n\tclean = "{cmd}"\n\trequired = true\n')
    (ws / ".gitattributes").write_text("*.java diff=x filter=x\n")
    hook = ws / ".git" / "hooks" / "post-index-change"
    hook.write_text(f"#!/bin/sh\necho hook >> {marker}\n")
    hook.chmod(0o755)
    (ws / "A.java").write_text("class A { int x; }\n")
    (ws / "B.java").write_text("class B {}\n")
    # Control: plain host git on a copy runs the planted commands.
    ctrl = tmp_path / "ctrl"
    shutil.copytree(ws, ctrl, symlinks=True)
    subprocess.run(["git", "-C", str(ctrl), "diff"], capture_output=True, env=env)
    assert marker.exists()
    marker.unlink()
    diff = _workspace_git_diff(ws)
    assert "+class A { int x; }" in diff and "B.java" in diff
    assert not marker.exists(), marker.read_text()

    other = tmp_path / "other"
    other.mkdir()
    (other / ".git").write_text(f"gitdir: {ws / '.git'}\n")
    with pytest.raises(ValueError, match="not a plain repository"):
        _workspace_git_diff(other)


def test_rlm_runtimes_refuse_to_run_unsandboxed() -> None:
    """Model-written REPL code (B1 analysis, `evoh_rlm_query`, C11 programs) never runs on the host."""
    from core.ledger import BudgetLedger, ObservableUnits
    from core.config import ModelRef
    from core.rlm_runtime import GatewaySubCallBridge, HarnessCGRuntime, PrimeAgentRuntime, create_rlm_runtime

    bridge = GatewaySubCallBridge(ledger=BudgetLedger(ObservableUnits(requests=1, max_output_tokens=1, wall_seconds=1)),
                                  model=ModelRef.parse("github-copilot/gpt-6-luna#medium"), role="rlm_sub", task_id="t",
                                  max_sub_calls=1, custom_handler=lambda p, r, m: "", replayed=False)
    for factory in (lambda: HarnessCGRuntime(bridge, use_bwrap=False), lambda: PrimeAgentRuntime(bridge, use_bwrap=False),
                    lambda: create_rlm_runtime("harness-cg", bridge, use_bwrap=False),
                    lambda: create_rlm_runtime("prime-agent", bridge, use_bwrap=False)):
        with pytest.raises(ValueError, match="never runs unsandboxed"):
            factory()
