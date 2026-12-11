"""WP-B1: editor sandbox shell (`evoh_shell`), signal views, harvest authority boundary (§2.5, Tier C).

Real Bubblewrap, real Maven and real OpenCode v2.4.4 with the scripted mock provider (zero spend).
Tests that start bwrap, Maven or OpenCode are slow; set `EVOH_SKIP_SLOW=1` to skip them. When `bwrap`
is not installed, the sandbox must fail closed: those tests verify that and then skip.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time

import pytest

from core import editor_sandbox as ES
from core.config import ModelRef
from core.editor_sandbox import (
    SUBCALL_ABSTAIN_MARKER,
    EditorSandbox,
    EditorShellConfig,
    ResourceLimits,
    SandboxUnavailableError,
    copy_tree_nofollow,
    harvest_and_revalidate,
    materialize_editor_context_views,
    safe_read_text,
)
from core.gateway import (
    DEFAULT_OPENCODE_BIN,
    DEFAULT_PLUGIN_DIR,
    IMPROVER_AUTHOR_SHELL_PERMISSIONS,
    OpenCodeGatewayService,
    run_episode,
)
from core.improver_adapter import GatewayProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder, Step, tool_names
from core.projection import project_cli_file

PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parents[1]
SECRET = "HOST-SECRET-7f3a9c"
SLOW = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real bwrap/Maven/OpenCode (EVOH_SKIP_SLOW=1)")
MOCK_MODEL = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)

POM = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>demo</groupId>
  <artifactId>tiny</artifactId>
  <version>1.0</version>
  <properties>
    <maven.compiler.release>21</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
  </properties>
  <dependencies>
    <dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>
  </dependencies>
  <build>
    <plugins>
      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-resources-plugin</artifactId><version>3.5.0</version></plugin>
      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-compiler-plugin</artifactId><version>3.16.0</version></plugin>
      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.6.1</version></plugin>
    </plugins>
  </build>
</project>
"""
CALC = "package demo;\n\npublic class Calc {\n  public static int add(int a, int b) {\n    return a - b;\n  }\n}\n"
CALC_TEST = (
    "package demo;\n\nimport static org.junit.Assert.assertEquals;\nimport org.junit.Test;\n\n"
    "public class CalcTest {\n  @Test\n  public void addsZeros() {\n    assertEquals(0, Calc.add(0, 0));\n  }\n}\n"
)
PROBE = (
    "package demo;\n\nimport static org.junit.Assert.assertEquals;\nimport org.junit.Test;\n\n"
    "public class EvohProbe1Test {\n  @Test\n  public void addsTwoAndThree() {\n    assertEquals(5, Calc.add(2, 3));\n  }\n}\n"
)
FIX_PATCH = """diff --git a/src/main/java/demo/Calc.java b/src/main/java/demo/Calc.java
--- a/src/main/java/demo/Calc.java
+++ b/src/main/java/demo/Calc.java
@@ -2,6 +2,6 @@ package demo;
 
 public class Calc {
   public static int add(int a, int b) {
-    return a - b;
+    return a + b;
   }
 }
"""
PROGRAM = '''PROGRAM_CONTRACT = {"name": "static_methods", "version": "1.0", "max_sub_calls": 1}


def run(args, context, llm_query):
    note = llm_query("Is this method pure?")
    ptrs = []
    for rel, text in sorted((context.get("files") or {}).items()):
        if "/test/" in rel:
            continue
        for i, line in enumerate(text.splitlines(), start=1):
            if "public static" in line:
                ptrs.append(f"{rel}:{i}")
    return {"abstained": not ptrs, "summary": f"{len(ptrs)} static method(s)", "pointers": ptrs, "note": note,
            "echo": args.get("echo")}
'''
PROGRAM_MD = "# static_methods\n\n## Applicability\n## Input schema\n## Bounded output\n## Correctness check\n## Abstention\n## Limits\n"


def _tiny_project(root: Path) -> Path:
    (root / "src/main/java/demo").mkdir(parents=True)
    (root / "src/test/java/demo").mkdir(parents=True)
    (root / "pom.xml").write_text(POM, encoding="utf-8")
    (root / "src/main/java/demo/Calc.java").write_text(CALC, encoding="utf-8")
    (root / "src/test/java/demo/CalcTest.java").write_text(CALC_TEST, encoding="utf-8")
    return root


def _sandbox(ctx: Path, tmp: Path, **limits: object) -> EditorSandbox:
    return EditorSandbox(
        context_dir=ctx,
        limits=ResourceLimits(**{"wall_timeout_s": 60.0, **limits}),  # type: ignore[arg-type]
        state_dir=tmp / "sandbox-state",
        slots_dir=tmp / "slots",
    )


@pytest.fixture
def bwrap_or_fail_closed(tmp_path: Path) -> None:
    """Real-bwrap tests need bwrap; without it the sandbox must refuse to run anything."""
    if shutil.which("bwrap") is None:
        ctx = materialize_editor_context_views(tmp_path / "fc", harness_tree={"systemprompt.md": "# x\n"})
        with pytest.raises(SandboxUnavailableError):
            _sandbox(ctx, tmp_path).run("echo ran > output/answer.md")
        assert not (ctx / "output" / "answer.md").exists()
        pytest.skip("bwrap not installed: verified that the sandbox fails closed")


# ── fail closed, views, harvest (no sandbox process) ─────────────────────────────────────────


def test_sandbox_fails_closed_without_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = materialize_editor_context_views(tmp_path / "ctx", harness_tree={"systemprompt.md": "# x\n"})
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if name == "bwrap" else real_which(name, *a, **k))
    sb = _sandbox(ctx, tmp_path)
    with pytest.raises(SandboxUnavailableError):
        sb.run("echo ran > output/answer.md")
    assert not (ctx / "output" / "answer.md").exists()
    # The CLI reports the refusal as JSON with exit code 125 and runs nothing.
    cfg = {"root": str(ctx), "state_dir": str(tmp_path / "st"), "mount_point": "/work", "slots_dir": str(tmp_path / "slots")}
    rc = ES.main(["exec", "--config", json.dumps(cfg), "--", "echo ran > output/answer.md"])
    assert rc == 125
    assert not (ctx / "output" / "answer.md").exists()


def test_view_paths_are_validated_and_views_are_read_only(tmp_path: Path) -> None:
    for bad in ("../escape.md", "/abs.md", "fitness/../../x.md", "harness/x.md", "output/a.md", "scratch/x", "bin/run-tests", "", "~/x"):
        with pytest.raises(ValueError):
            materialize_editor_context_views(tmp_path / "bad", views={bad: "x"})
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    (secret_dir / "token.txt").write_text(SECRET, encoding="utf-8")
    link = tmp_path / "linked_view.md"
    link.symlink_to(secret_dir / "token.txt")
    with pytest.raises(ValueError, match="symlink"):
        materialize_editor_context_views(tmp_path / "c1", views={"fitness/report.md": link})
    # A directory view is copied without following the symlinks inside it.
    tree = tmp_path / "archive_src"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub" / "ok.md").write_text("archived", encoding="utf-8")
    (tree / "sub" / "leak.md").symlink_to(secret_dir / "token.txt")
    (tree / "dirlink").symlink_to(secret_dir)
    src = _tiny_project(tmp_path / "src")
    (src / "evil-link").symlink_to(secret_dir / "token.txt")
    ctx = materialize_editor_context_views(
        tmp_path / "ctx",
        harness_tree={"systemprompt.md": "# x\n"},
        views={"archive/tree": tree, "./fitness//summary.md": "fit", "telemetry/lid.md": b"# LID\n", "fitness/report.json": {"gate": "pass"}},
        source_dir=src,
    )
    assert (ctx / "archive/tree/sub/ok.md").read_text() == "archived"
    assert not os.path.lexists(ctx / "archive/tree/sub/leak.md")
    assert not os.path.lexists(ctx / "archive/tree/dirlink")
    assert not os.path.lexists(ctx / "source/evil-link")
    assert json.loads((ctx / "fitness/report.json").read_text()) == {"gate": "pass"}
    assert (ctx / "fitness/summary.md").read_text() == "fit"
    every = [p for p in ctx.rglob("*") if p.is_file()]
    assert all(SECRET not in p.read_text(errors="replace") for p in every)
    for rel in ("fitness/summary.md", "telemetry/lid.md", "source/pom.xml", "bin/_evoh_helpers.py", "archive/tree/sub/ok.md"):
        assert stat.S_IMODE((ctx / rel).stat().st_mode) & 0o222 == 0, rel
    assert stat.S_IMODE((ctx / "bin/run-tests").stat().st_mode) == 0o555
    assert stat.S_IMODE((ctx / "harness/systemprompt.md").stat().st_mode) & 0o200
    # Re-materializing over read-only views works.
    materialize_editor_context_views(ctx, views={"fitness/summary.md": "fit2"})
    assert (ctx / "fitness/summary.md").read_text() == "fit2"


def test_harvest_refuses_symlinks_hardlinks_and_special_files(tmp_path: Path) -> None:
    secret = tmp_path / "assignment.secret"
    secret.write_text(SECRET, encoding="utf-8")
    ctx = materialize_editor_context_views(tmp_path / "ctx", harness_tree={"systemprompt.md": "# Base\n", "guardrails.md": "be careful\n"})
    h = ctx / "harness"
    (h / "LongTermMEMORY.md").unlink(missing_ok=True)
    (h / "LongTermMEMORY.md").symlink_to(secret)  # the review's exfiltration attempt
    (h / "skills").mkdir(exist_ok=True)
    (h / "skills" / "evil").symlink_to(tmp_path)  # symlinked directory
    os.link(secret, h / "scripts_hardlink.md")  # hard link to a host secret
    os.mkfifo(h / "fifo.md")
    (h / "systemprompt.md").write_text("x" * (ES.MAX_HARVEST_FILE_BYTES + 1), encoding="utf-8")
    (ctx / "output" / "answer.md").symlink_to(secret)
    res = harvest_and_revalidate(ctx)
    assert not res.ok
    reasons = {r.path: r.reason for r in res.rejections}
    assert reasons["LongTermMEMORY.md"] == "symlink"
    assert reasons["skills/evil"] == "symlink"
    assert reasons["scripts_hardlink.md"] == "hardlink"
    assert reasons["fifo.md"] == "not_regular"
    assert reasons["systemprompt.md"] == "oversize"
    assert reasons["output/answer.md"] == "symlink"
    assert "LongTermMEMORY.md (symlink)" in res.rejected_paths
    assert res.output_answer == ""
    assert all(SECRET not in body for body in res.tree.values())
    assert res.tree.get("guardrails.md") == "be careful\n"
    # The proposer-side harvest copy and answer read never follow links either.
    out = tmp_path / "harvested"
    rej = copy_tree_nofollow(h, out, max_file_bytes=ES.MAX_HARVEST_FILE_BYTES, reject_hardlinks=True)
    assert {r.reason for r in rej} >= {"symlink", "hardlink", "not_regular", "oversize"}
    assert all(SECRET not in p.read_text(errors="replace") for p in out.rglob("*") if p.is_file())
    assert not os.path.lexists(out / "LongTermMEMORY.md")
    text, ans_rej = safe_read_text(ctx / "output" / "answer.md")
    assert text == "" and ans_rej is not None and ans_rej.reason == "symlink"


def test_shell_config_lives_outside_root_and_permissions_keep_shell_denied(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    cfg = EditorShellConfig(enabled=True)
    with pytest.raises(ValueError):
        cfg.write_sandbox_config(root / "output" / "cfg.json", root=root, state_dir=tmp_path / "st")
    path = cfg.write_sandbox_config(tmp_path / "audit" / "cfg.json", root=root, state_dir=tmp_path / "st")
    data = json.loads(path.read_text())
    assert data["root"] == str(root.resolve()) and data["mount_point"] == "/work"
    opts = cfg.plugin_options(root=root, config_path=path)["editorShell"]
    assert opts["contextDir"] == str(root.resolve()) and opts["configPath"] == str(path)
    assert {"action": "shell", "resource": "*", "effect": "deny"} in IMPROVER_AUTHOR_SHELL_PERMISSIONS
    assert IMPROVER_AUTHOR_SHELL_PERMISSIONS[-1] == {"action": "evoh_shell", "resource": "*", "effect": "allow"}
    edits = [p for p in IMPROVER_AUTHOR_SHELL_PERMISSIONS if p["action"] == "edit"]
    assert edits == [
        {"action": "edit", "resource": "*", "effect": "deny"},
        {"action": "edit", "resource": "context/harness/*", "effect": "allow"},
        {"action": "edit", "resource": "output/*", "effect": "allow"},
    ]
    with pytest.raises(ValueError):
        GatewayProposer(service=None, client=None, role_models={}, ledger=BudgetLedger(ObservableUnits()),
                        audit_dir=tmp_path / "a", plugin_path=None, editor_shell=cfg)


# ── real bwrap: containment, limits, staging, CLI ──────────────────────────────────────────


@SLOW
def test_containment_network_home_secrets_views_env_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bwrap_or_fail_closed: None
) -> None:
    secret = tmp_path / "host" / "assignment.secret"
    secret.parent.mkdir()
    secret.write_text(SECRET, encoding="utf-8")
    bundle = tmp_path / "bundle"
    _tiny_project(bundle / "workspace")
    (bundle / "hidden").mkdir()
    (bundle / "hidden" / "HiddenGraderTest.java").write_text("class HiddenGraderTest {}", encoding="utf-8")
    ctx = materialize_editor_context_views(
        tmp_path / "ctx",
        harness_tree={"systemprompt.md": "# Base\n"},
        views={"fitness/summary.md": "fitness view", "probes/p1.md": "probe view", "telemetry/lid.md": "# LID\n"},
        source_dir=bundle / "workspace",
    )
    monkeypatch.setenv("EVOH_LEAK_CANARY", SECRET)
    sb = _sandbox(ctx, tmp_path)

    net = sb.run(
        "python3 -c \"import socket\ntry:\n socket.create_connection(('1.1.1.1', 53), timeout=2); print('NET_OK')\n"
        "except OSError as e: print('NET_BLOCKED', e.errno)\"; cat /sys/class/net/*/operstate 2>/dev/null | tr '\\n' ' '"
    )
    assert "NET_BLOCKED" in net.stdout and "NET_OK" not in net.stdout

    home = sb.run(
        f"echo HOME=$HOME; cat {secret} || echo NO_SECRET; ls {Path.home()}/.config >/dev/null 2>&1 && echo CONFIG_VISIBLE || echo NO_CONFIG; "
        f"ls ~/.config >/dev/null 2>&1 && echo HOME_CONFIG_VISIBLE || echo NO_HOME_CONFIG; "
        f"ls {REPO_ROOT} >/dev/null 2>&1 && echo REPO_VISIBLE || echo NO_REPO; "
        f"ls {bundle}/hidden >/dev/null 2>&1 && echo HIDDEN_VISIBLE || echo NO_HIDDEN; echo FIND_START; "
        "find / -name 'HiddenGraderTest*' -not -path '/proc/*' 2>/dev/null | head -3; echo FIND_DONE"
    )
    assert "HOME=/tmp/home" in home.stdout
    assert "NO_SECRET" in home.stdout and SECRET not in home.stdout + home.stderr
    assert {"NO_CONFIG", "NO_HOME_CONFIG", "NO_REPO", "NO_HIDDEN"} <= set(home.stdout.split()), home.stdout
    assert home.stdout.split("FIND_START")[1].split("FIND_DONE")[0].strip() == ""

    env = sb.run("env; id -u; ls /proc | grep -c '^[0-9]'")
    assert SECRET not in env.stdout and "EVOH_LEAK_CANARY" not in env.stdout
    for var in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "OPENCODE", "GITHUB_TOKEN"):
        assert var not in env.stdout, var
    assert int(env.stdout.strip().splitlines()[-1]) < 20  # own PID namespace

    # stdin is /dev/null even when the caller's stdin is an open pipe (an inherited pipe would block `cat`).
    rfd, wfd = os.pipe()
    saved = os.dup(0)
    os.dup2(rfd, 0)
    try:
        stdin = sb.run("readlink /proc/self/fd/0; cat; echo STDIN_EOF", timeout_s=8.0)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, rfd, wfd):
            os.close(fd)
    assert stdin.stdout.splitlines()[0] == "/dev/null" and "STDIN_EOF" in stdin.stdout and not stdin.timed_out

    views = sb.run(
        "for f in fitness/new.md fitness/summary.md probes/p1.md telemetry/lid.md bin/run-tests source/pom.xml source/new.txt "
        "archive/x tests/x MISSION.md; do (echo pwned >> /context/$f) 2>/dev/null && echo WROTE:$f || echo DENIED:$f; done; "
        "echo h > /context/harness/guardrails.md && echo OK:harness; echo a > /context/output/answer.md && echo OK:output; "
        "mkdir -p /context/scratch/w && echo s > /context/scratch/w/s.txt && echo OK:scratch"
    )
    assert "WROTE:" not in views.stdout, views.stdout
    assert views.stdout.count("DENIED:") == 10
    assert {"OK:harness", "OK:output", "OK:scratch"} <= set(views.stdout.split())
    assert (ctx / "fitness" / "summary.md").read_text() == "fitness view"
    assert (ctx / "harness" / "guardrails.md").read_text() == "h\n"
    assert (ctx / "output" / "answer.md").read_text() == "a\n"
    assert not (ctx / "scratch" / "w").exists()  # scratch is private to the sandbox
    persisted = sb.run("cat /context/scratch/w/s.txt")
    assert persisted.stdout.strip() == "s"

    for bad in ("../", "../../etc", "/etc", "~", "harness/../../x", "nonexistent/dir"):
        r = sb.run("pwd", workdir_rel=bad)
        assert r.denied and r.exit_code == 126, bad
    ok = sb.run("pwd", workdir_rel="source/src")
    assert ok.stdout.strip() == "/context/source/src"
    assert sb.run("curl https://example.com").denied


@SLOW
def test_editor_created_symlink_never_reaches_the_host_harvest(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    secret = tmp_path / "home" / ".config" / "evoh" / "assignment.secret"
    secret.parent.mkdir(parents=True)
    secret.write_text(SECRET, encoding="utf-8")
    ctx = materialize_editor_context_views(tmp_path / "ctx", harness_tree={"systemprompt.md": "# Base\n"})
    sb = _sandbox(ctx, tmp_path)
    r = sb.run(
        f"ln -sf {secret} /context/harness/LongTermMEMORY.md && ln -s {secret} /context/output/answer.md && "
        "ln -s ../../etc /context/harness/skills/etc && mkfifo /context/harness/fifo.md && echo '# edited' > /context/harness/systemprompt.md && "
        "ls -la /context/harness"
    )
    assert r.exit_code == 0, r.stderr
    assert "LongTermMEMORY.md ->" in r.stdout  # the symlink existed inside the sandbox
    joined = " ".join(r.sync_rejected)
    for name in ("LongTermMEMORY.md (symlink", "output/answer.md (symlink", "skills/etc (symlink", "fifo.md (special"):
        assert name in joined, name
    for p in (ctx / "harness").rglob("*"):
        assert not p.is_symlink(), p
    assert not os.path.lexists(ctx / "output" / "answer.md")
    assert (ctx / "harness" / "LongTermMEMORY.md").is_file()  # the original file is untouched
    res = harvest_and_revalidate(ctx)
    assert res.tree["systemprompt.md"] == "# edited\n"
    assert all(SECRET not in body for body in res.tree.values())
    assert SECRET not in res.output_answer


@SLOW
def test_resource_limits_cover_the_process_tree(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    ctx = materialize_editor_context_views(tmp_path / "ctx", harness_tree={"systemprompt.md": "# x\n"})
    sb = _sandbox(ctx, tmp_path, wall_timeout_s=20.0, max_procs=32, memory_mb=600, cpu_seconds=3)
    fork = sb.run(
        "python3 -c \"import os,time\nn=0\ntry:\n  while n<300:\n    pid=os.fork()\n    if pid==0:\n      time.sleep(30); os._exit(0)\n"
        "    n+=1\n  print('FORKED_ALL', n)\nexcept OSError as e:\n  print('FORK_BLOCKED', n)\n\""
    )
    assert "FORK_BLOCKED" in fork.stdout, fork.stdout + fork.stderr
    assert int(fork.stdout.split("FORK_BLOCKED")[1].split()[0]) < 32
    assert fork.wall_s < 15  # children die with the sandbox PID namespace

    # Four children, each under the per-process CPU limit, together exceed the aggregate limit.
    spin = sb.run(
        "for i in 1 2 3 4; do python3 -c 'import time\nt=time.process_time()\nwhile time.process_time()-t < 2.5: pass' & done; wait; echo SURVIVED"
    )
    assert spin.limit_hit == "cpu" and spin.cpu_exceeded and "SURVIVED" not in spin.stdout

    # A new session (setsid) does not leave the watched tree.
    escaped = sb.run("setsid sh -c 'while :; do :; done' & setsid sh -c 'while :; do :; done' & wait; echo SURVIVED")
    assert escaped.limit_hit == "cpu" and "SURVIVED" not in escaped.stdout

    mem = sb.run(
        "for i in 1 2 3; do python3 -c 'import time\nb=bytearray(300*1024*1024)\nfor j in range(0,len(b),4096): b[j]=1\ntime.sleep(10)' & done; "
        "wait; echo SURVIVED"
    )
    assert mem.limit_hit == "memory" and mem.rss_exceeded and "SURVIVED" not in mem.stdout
    big = sb.run("python3 -c 'b=bytearray(3*1024*1024*1024); print(\"ALLOC_OK\")' 2>&1 | tail -1")
    assert "MemoryError" in big.stdout and "ALLOC_OK" not in big.stdout  # RLIMIT_AS per process

    t0 = time.monotonic()
    wall = sb.run("sleep 60", timeout_s=2.0)
    assert wall.timed_out and wall.limit_hit == "wall" and time.monotonic() - t0 < 15


@SLOW
def test_concurrent_sandboxes_share_a_bounded_number_of_slots(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    boxes = []
    for i in range(2):
        ctx = materialize_editor_context_views(tmp_path / f"ctx{i}", harness_tree={"systemprompt.md": "# x\n"})
        boxes.append(EditorSandbox(context_dir=ctx, limits=ResourceLimits(wall_timeout_s=30, max_concurrent=1),
                                   state_dir=tmp_path / f"st{i}", slots_dir=tmp_path / "shared-slots"))
    results: list[ES.SandboxExecResult] = []
    t0 = time.monotonic()
    threads = [threading.Thread(target=lambda b=b: results.append(b.run("sleep 1.5; echo done"))) for b in boxes]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.monotonic() - t0
    assert all(r.exit_code == 0 and "done" in r.stdout for r in results)
    assert elapsed >= 2.9, elapsed  # serialized by the shared slot
    assert max(r.slot_wait_s for r in results) >= 1.0


def _fake_systemd_run(tmp_path: Path, *, fail_scope: bool) -> tuple[Path, Path]:
    fakebin = tmp_path / ("fakebin-fail" if fail_scope else "fakebin")
    fakebin.mkdir()
    log = tmp_path / ("sdlog-fail" if fail_scope else "sdlog")
    script = f"""#!/bin/sh
env > "{log}.env.$$"
echo "$@" > "{log}.args.$$"
while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done
shift
if [ "$1" = "true" ]; then exec true; fi
if [ "{int(fail_scope)}" = "1" ]; then echo "Failed to start transient scope unit: Access denied" >&2; exit 1; fi
exec "$@"
"""
    exe = fakebin / "systemd-run"
    exe.write_text(script, encoding="utf-8")
    exe.chmod(0o755)
    return fakebin, log


@SLOW
def test_cgroup_mode_gives_the_user_bus_to_systemd_run_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bwrap_or_fail_closed: None
) -> None:
    bus = {"XDG_RUNTIME_DIR": "/run/user/4242", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/4242/bus"}
    ctx = materialize_editor_context_views(tmp_path / "ctx", harness_tree={"systemprompt.md": "# x\n"})
    fakebin, log = _fake_systemd_run(tmp_path, fail_scope=False)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ['PATH']}")
    sb = EditorSandbox(context_dir=ctx, limits=ResourceLimits(wall_timeout_s=30, memory_mb=2048, max_procs=99, cpu_quota_percent=150),
                       state_dir=tmp_path / "st", slots_dir=tmp_path / "slots", systemd_env=bus)
    assert sb.enforcement_mode == "systemd-cgroup"
    r = sb.run("env")
    assert r.exit_code == 0 and r.resource_enforcement_mode == "systemd-cgroup"
    assert "XDG_RUNTIME_DIR" not in r.stdout and "DBUS_SESSION_BUS_ADDRESS" not in r.stdout
    scope_args = [p.read_text() for p in tmp_path.glob("sdlog.args.*") if "bwrap" in p.read_text()]
    assert scope_args, "systemd-run never wrapped the sandbox"
    assert all(t in scope_args[0] for t in ("--user", "--scope", "MemoryMax=2048M", "TasksMax=99", "CPUQuota=150%"))
    scope_envs = [p.read_text() for p in tmp_path.glob("sdlog.env.*")]
    assert all("XDG_RUNTIME_DIR=/run/user/4242" in e and "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/4242/bus" in e for e in scope_envs)
    # A command that itself fails with a systemd-like message is never re-run.
    once = sb.run("echo x >> /context/output/once; echo 'Failed to connect to bus: not really' >&2; exit 1")
    assert once.exit_code == 1 and once.resource_enforcement_mode == "systemd-cgroup"
    assert (ctx / "output" / "once").read_text() == "x\n"

    # A scope refused at run time falls back to rlimits; the command still runs exactly once.
    fakebin2, _ = _fake_systemd_run(tmp_path, fail_scope=True)
    monkeypatch.setenv("PATH", f"{fakebin2}:{os.environ['PATH']}")
    ctx2 = materialize_editor_context_views(tmp_path / "ctx2", harness_tree={"systemprompt.md": "# x\n"})
    sb2 = EditorSandbox(context_dir=ctx2, state_dir=tmp_path / "st2", slots_dir=tmp_path / "slots", systemd_env=bus)
    assert sb2.enforcement_mode == "systemd-cgroup"
    r2 = sb2.run("echo ran >> /context/output/count; echo FALLBACK_OK")
    assert "FALLBACK_OK" in r2.stdout and r2.resource_enforcement_mode == "rlimit+watchdog"
    assert (ctx2 / "output" / "count").read_text() == "ran\n"
    # No user bus at all: rlimit mode from the start.
    assert EditorSandbox(context_dir=ctx2, state_dir=tmp_path / "st3", systemd_env={}).enforcement_mode == "rlimit+watchdog"


@SLOW
def test_cli_exec_prints_json_and_refuses_bad_config(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    root = tmp_path / "ws"
    (root / "context" / "harness").mkdir(parents=True)
    (root / "context" / "task.md").write_text("task", encoding="utf-8")
    (root / "output").mkdir()
    cfg = EditorShellConfig(enabled=True, limits=ResourceLimits(wall_timeout_s=30), slots_dir=tmp_path / "slots")
    cfg.prepare_workspace(root)
    path = cfg.write_sandbox_config(tmp_path / "audit" / "shell.json", root=root, state_dir=tmp_path / "state")

    def cli(*args: str) -> tuple[int, dict]:
        proc = subprocess.run([sys.executable, "-m", "core.editor_sandbox", "exec", *args], cwd=PKG_ROOT,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    rc, out = cli("--config", str(path), "--root", str(root), "--cwd", "context", "--", "pwd; cat task.md; echo x > harness/a.md")
    assert rc == 0 and out["exit_code"] == 0
    assert out["stdout"].splitlines()[:2] == ["/work/context", "task"]
    assert (root / "context" / "harness" / "a.md").read_text() == "x\n"
    rc, out = cli("--config", str(path), "--root", str(root), "--cwd", "../..", "--", "pwd")
    assert rc == 0 and out["denied"] and out["exit_code"] == 126
    rc, out = cli("--config", str(path), "--root", str(tmp_path), "--", "pwd")
    assert rc == 2 and "mismatch" in out["stderr"]
    inside = root / "output" / "evil.json"
    inside.write_text(path.read_text(), encoding="utf-8")
    rc, out = cli("--config", str(inside), "--", "pwd")
    assert rc == 2 and "outside the sandbox root" in out["stderr"]


# ── helpers on a tiny real Maven fixture, and a real Gson workspace ───────────────────────────


@SLOW
def test_helpers_apply_candidate_run_tests_probes_and_program(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    src = _tiny_project(tmp_path / "src")
    ctx = materialize_editor_context_views(
        tmp_path / "ctx",
        harness_tree={
            "systemprompt.md": "# Base\n",
            "programs/static_methods/program.py": PROGRAM,
            "programs/static_methods/PROGRAM.md": PROGRAM_MD,
        },
        views={
            "pool/c1/produced.md": f"The change:\n```diff\n{FIX_PATCH}```\n",
            "pool/c2/produced.md": "(no deliverable produced)",
            "probes/EvohProbe1Test.java": PROBE,
            "fitness/summary.md": "# Fitness\nT0: pass\n",
            "telemetry/lid.md": "# LID telemetry\nprogram static_methods: 1 run\n",
        },
        source_dir=src,
    )
    sb = _sandbox(ctx, tmp_path, wall_timeout_s=300.0)
    base = sb.run("run-tests")
    assert base.exit_code == 0, base.stdout + base.stderr
    assert "tests: 1, failures: 0" in base.stdout

    applied = sb.run("apply-candidate c1 && run-tests --dir scratch/c1 -Dtest=CalcTest")
    assert applied.exit_code == 0, applied.stdout + applied.stderr
    assert "applied pool/c1/produced.md to scratch/c1" in applied.stdout
    assert "src/main/java/demo/Calc.java" in applied.stdout and "tests: 1, failures: 0" in applied.stdout
    assert "a - b" in (ctx / "source/src/main/java/demo/Calc.java").read_text()  # the view is untouched
    missing = sb.run("apply-candidate c2")
    assert missing.exit_code == 3 and "no patch" in missing.stderr

    probes = sb.run("run-probes; run-probes --dir scratch/c1")
    lines = [ln for ln in probes.stdout.splitlines() if ln.startswith("reading EvohProbe1Test")]
    assert len(lines) == 2, probes.stdout + probes.stderr
    assert ": FAIL - " in lines[0] and "expected:<5> but was:<-1>" in lines[0]
    assert ": PASS - " in lines[1]

    prog = sb.run("run-program static_methods --args '{\"echo\": 7}'")
    assert prog.exit_code == 0, prog.stdout + prog.stderr
    out = json.loads(prog.stdout)
    assert out["ok"] and out["ran"] and out["sub_calls"]["attempted"] == 1 and out["sub_calls"]["answered"] == 0
    assert out["result"]["note"] == SUBCALL_ABSTAIN_MARKER and out["result"]["echo"] == 7
    assert out["pointers"]["valid"] == ["src/main/java/demo/Calc.java:4"] and out["pointers"]["invalid"] == []
    # A program the executor would refuse is refused here too (static contract check).
    bad = sb.run("mkdir -p /context/harness/programs/bad && printf 'import os\\ndef run(a, c, q):\\n    return {}\\n' > /context/harness/programs/bad/program.py && run-program bad")
    assert bad.exit_code == 2 and "forbidden import 'os'" in bad.stdout

    views = sb.run("fitness; lid")
    assert "T0: pass" in views.stdout and "program static_methods: 1 run" in views.stdout
    assert sb.run("echo x > /context/bin/fitness").exit_code != 0


def _gson_workspace() -> Path | None:
    pinned = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks" / "gson-56283e3343" / "workspace"
    if (pinned / "gson" / "pom.xml").is_file():
        return pinned
    for ws in sorted((REPO_ROOT / "work" / "evoh-p-track" / "tasks").glob("*/workspace")):
        if (ws / "gson" / "pom.xml").is_file():
            return ws
    return None


@SLOW
def test_offline_maven_test_on_a_real_gson_workspace_inside_the_sandbox(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    ws = _gson_workspace()
    if ws is None:
        pytest.skip("no extracted Gson task workspace under work/")
    copy = tmp_path / "gson-ws"
    shutil.copytree(ws, copy, ignore=shutil.ignore_patterns(".git", "target"))
    ctx = materialize_editor_context_views(tmp_path / "ctx", harness_tree={"systemprompt.md": "# x\n"}, source_dir=copy)
    sb = EditorSandbox(context_dir=ctx, limits=ResourceLimits(wall_timeout_s=600.0, cpu_seconds=1800, memory_mb=6144),
                       state_dir=tmp_path / "st", slots_dir=tmp_path / "slots", maven_module="gson")
    r = sb.run(
        "mkdir -p /context/scratch/ws && cp -r /context/source/. /context/scratch/ws/ && cd /context/scratch/ws && "
        "mvn $MAVEN_ARGS -pl gson -Dtest=JsonArrayTest -DfailIfNoTests=false -Dsurefire.failIfNoSpecifiedTests=false test",
        timeout_s=600.0,
    )
    assert r.exit_code == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "BUILD SUCCESS" in r.stdout and "Tests run:" in r.stdout
    hidden = ws.parent / "hidden"
    if hidden.is_dir():
        assert sb.run(f"ls {hidden} || echo NO_HIDDEN").stdout.strip().endswith("NO_HIDDEN")
    helper = sb.run("run-tests -Dtest=JsonPrimitiveTest", timeout_s=600.0)
    assert helper.exit_code == 0, helper.stdout[-3000:]
    assert "module: gson" in helper.stdout and "failures: 0, errors: 0" in helper.stdout


# ── real OpenCode v2.4.4 + mock provider ──────────────────────────────────────────────────────


@SLOW
@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary not installed")
def test_gateway_proposer_editor_session_gets_a_sandboxed_evoh_shell(tmp_path: Path, bwrap_or_fail_closed: None) -> None:
    secret = tmp_path / "host" / ".config" / "evoh" / "assignment.secret"
    secret.parent.mkdir(parents=True)
    secret.write_text(SECRET, encoding="utf-8")
    ctx = tmp_path / "ctx"
    (ctx / "harness").mkdir(parents=True)
    (ctx / "harness" / "guardrails.md").write_text("old rule\n", encoding="utf-8")
    (ctx / "task.md").write_text("Fix the adder in demo.Calc.\n", encoding="utf-8")
    _tiny_project(ctx / "source")
    steps = [
        Step("tool", tool="evoh_shell", args={"command": "pwd; ls; ls context; cat context/task.md; echo HOME=$HOME"}),
        Step("tool", tool="evoh_shell", args={"command": (
            f"cat {secret} || echo NO_SECRET; ls {Path.home()}/.config >/dev/null 2>&1 && echo HOME_VISIBLE || echo NO_HOME; "
            "python3 -c \"import socket\ntry:\n socket.create_connection(('1.1.1.1',53),timeout=2); print('NET_OK')\n"
            "except OSError: print('NET_BLOCKED')\""
        )}),
        Step("tool", tool="evoh_shell", args={"command": (
            f"echo 'shell rule' > context/harness/guardrails.md; ln -s {secret} context/harness/leak.md; "
            "touch context/new.md 2>/dev/null || echo VIEW_RO; run-tests | tail -1"
        )}),
        Step("tool", tool="evoh_shell", args={"command": "pwd", "cwd": "../.."}),
        Step("tool", tool="shell", args={"command": f"cat {secret}", "description": "read"}),
        Step("tool", tool="write", args={"path": "output/answer.md", "content": "edited guardrails"}),
        Step("text", "Done."),
    ]
    ledger = BudgetLedger(ObservableUnits(requests=10_000, max_output_tokens=10**9, wall_seconds=10**6))
    with MockProvider(ScriptedResponder(steps)) as mock:
        prop = GatewayProposer(
            service=None, client=None, role_models={"improver_author": MOCK_MODEL}, ledger=ledger,
            audit_dir=tmp_path / "audit", custom_providers=mock.provider_config(), attempts=1,
            editor_shell=EditorShellConfig(enabled=True, limits=ResourceLimits(wall_timeout_s=120), slots_dir=tmp_path / "slots"),
        )
        rep = prop.call("Edit the harness.", ctx, "ed1", role="improver_author", harvest="context/harness",
                        task_id="t-ed", round_index=3, timeout=300)
        reqs = mock.agent_requests()
    assert rep.ok and rep.text == "edited guardrails" and rep.editor_shell
    offered = tool_names(reqs[0]["body"])
    assert "evoh_shell" in offered
    assert "shell" not in offered and "bash" not in offered
    results = [str(m.get("content")) for m in reqs[-1]["body"]["messages"] if m.get("role") == "tool"]
    assert len(results) == 6, results
    ls, probe, edit, escape, builtin, _write = results
    assert "/work" in ls and "MISSION.md" in ls and "task.md" in ls and "Fix the adder" in ls and "HOME=/tmp/home" in ls
    assert "sandbox: " in ls
    assert "NO_SECRET" in probe and "NO_HOME" in probe and "NET_BLOCKED" in probe and SECRET not in probe
    assert "VIEW_RO" in edit and "leak.md (symlink; not synced)" in edit and "tests: 1, failures: 0" in edit
    assert "refused" in escape and "escapes the workspace root" in escape
    assert SECRET not in builtin and ("No tool named" in builtin or "denied" in builtin.lower())
    assert all(SECRET not in r for r in results)
    assert rep.harvested_dir is not None
    harvested = {p.relative_to(rep.harvested_dir).as_posix(): p for p in rep.harvested_dir.rglob("*") if p.is_file()}
    assert harvested["guardrails.md"].read_text() == "shell rule\n"
    assert "leak.md" not in harvested and all(SECRET not in p.read_text(errors="replace") for p in harvested.values())
    meta = json.loads((tmp_path / "audit" / "ed1.meta.json").read_text())
    assert meta["editor_shell"] is True
    recs = ledger.records()
    assert recs and all(r["round_index"] == 3 for r in recs)

    # Default (no editor_shell): neither evoh_shell nor the built-in shell is offered. A symlink planted in
    # the staged harness (defence in depth: no built-in tool can create one) is refused by the harvest.
    def plant(client: object, label: str, role: str) -> None:
        os.symlink(secret, Path(str(getattr(client, "directory"))) / "context" / "harness" / "planted.md")

    with MockProvider(ScriptedResponder([Step("tool", tool="write", args={"path": "output/answer.md", "content": "x"})])) as mock2:
        plain = GatewayProposer(service=None, client=None, role_models={"improver_author": MOCK_MODEL}, ledger=ledger,
                                audit_dir=tmp_path / "audit2", custom_providers=mock2.provider_config(), attempts=1,
                                replay_setup_fn=plant)
        rep2 = plain.call("m", ctx, "ed2", role="improver_author", harvest="context/harness", round_index=4, timeout=120)
        offered2 = tool_names(mock2.agent_requests()[0]["body"])
    assert rep2.ok and not rep2.editor_shell
    assert "evoh_shell" not in offered2 and "shell" not in offered2
    assert [r["round_index"] for r in ledger.records()][-1] == 4
    assert "planted.md (symlink)" in rep2.harvest_rejected
    assert rep2.harvested_dir is not None and not os.path.lexists(rep2.harvested_dir / "planted.md")
    assert all(SECRET not in p.read_text(errors="replace") for p in rep2.harvested_dir.rglob("*") if p.is_file())


@SLOW
@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary not installed")
def test_exact_generate_carries_round_index(tmp_path: Path) -> None:
    ledger = BudgetLedger(ObservableUnits(requests=100, max_output_tokens=10**7, wall_seconds=10**5))
    with MockProvider(ScriptedResponder([], aux_text="generated")) as mock:
        svc = OpenCodeGatewayService(workspace_dir=tmp_path / "ws", state_root=tmp_path / "state", model=MOCK_MODEL,
                                     plugin_path=DEFAULT_PLUGIN_DIR, custom_providers=mock.provider_config())
        with svc as client:
            client.ledger = ledger
            prop = GatewayProposer(service=svc, client=client, role_models={"reflector": MOCK_MODEL}, ledger=ledger,
                                   audit_dir=tmp_path / "audit")
            rep = prop.call("Summarize.", None, "gen1", role="reflector", round_index=7, timeout=60)
    assert rep.text == "generated"
    assert [r["round_index"] for r in ledger.records()] == [7]


class _ReasoningProvider:
    """OpenAI-compatible endpoint whose agent replies carry `reasoning_content` (zero spend)."""

    def __enter__(self) -> "_ReasoningProvider":
        def sse(chunks: list[dict]) -> bytes:
            return ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()

        def chunk(delta: dict, finish: str | None = None) -> dict:
            body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": MODEL_ID,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if finish:
                body["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            return body

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                req = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                if req.get("tools"):
                    data = sse([chunk({"role": "assistant", "reasoning_content": "REASONING-A "}),
                                chunk({"reasoning_content": "REASONING-B"}), chunk({"content": "Answer."}), chunk({}, "stop")])
                else:
                    data = sse([chunk({"role": "assistant", "content": "OK"}), chunk({}, "stop")])
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    def provider_config(self) -> dict:
        port = self.server.server_address[1]
        return {PROVIDER_ID: {"name": "Mock", "package": "@opencode/ai/providers/openai-compatible",
                              "settings": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "k"},
                              "models": {MODEL_ID: {"modelID": MODEL_ID, "name": "Mock", "limit": {"context": 100000, "output": 4096}}}}}


@SLOW
@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary not installed")
def test_run_episode_thinking_surfaces_reasoning_events(tmp_path: Path) -> None:
    with _ReasoningProvider() as prov:
        seen: dict[bool, list[dict]] = {}
        for thinking in (False, True):
            root = tmp_path / f"t{int(thinking)}"
            svc = OpenCodeGatewayService(workspace_dir=root / "ws", state_root=root / "state", model=MOCK_MODEL,
                                         plugin_path=DEFAULT_PLUGIN_DIR, custom_providers=prov.provider_config())
            with svc as client:
                ep = run_episode(service=svc, client=client, run_id=f"think{int(thinking)}", message="hi",
                                 output_dir=root / "ep", model=MOCK_MODEL, timeout_s=90, thinking=thinking)
            assert ep.stop_reason == "completed"
            seen[thinking] = [json.loads(ln) for ln in ep.stdout_jsonl.read_text().splitlines() if ln.strip()]
            if thinking:
                kinds = [e.kind for e in project_cli_file(ep.stdout_jsonl, run_id="t").events]
                assert "REASONING" in kinds
    assert not any(ev.get("type") == "reasoning" for ev in seen[False])
    reasoning = [ev for ev in seen[True] if ev.get("type") == "reasoning"]
    assert len(reasoning) == 1
    part = reasoning[0]["part"]
    assert part["type"] == "reasoning" and part["text"] == "REASONING-A REASONING-B"
    assert {"id", "sessionID", "messageID", "time"} <= set(part)
