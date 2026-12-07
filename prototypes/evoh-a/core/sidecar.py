"""The evoh sidecar: the plugin's link to the Python core (full-p-plan §3.2).

One sidecar process serves one OpenCode location (repository). The plugin starts it lazily and talks
JSON lines over stdio:

    plugin -> sidecar   {"id": 7, "method": "session.render", "params": {...}}
    sidecar -> plugin   {"id": 7, "ok": true, "result": {...}}  |  {"id": 7, "ok": false, "error": {...}}
    sidecar -> plugin   {"call": "c3", "method": "generate", "params": {...}}   (model calls)
    plugin -> sidecar   {"reply": "c3", "ok": true, "result": {"text": ..., "cost": ...}}

Model calls go back through the plugin to a role session's `session.generate`, so OpenCode stays the
single gateway and every call is costed. Fast methods are answered on the reader thread; slow ones
(capture, distillation, rlm_query) run on a small worker pool. Calls for one session are serialized.

Failure behaviour (§3.3): the plugin treats any error or timeout as "feature unavailable" for that
call and records the omission; capture fails closed on redaction.
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sys
import threading
import time
import traceback
from typing import Any, Callable, IO, Mapping

from .bpe_se import DeclarativePolicies, StatePlacement, VisibilityArm
from .daily import RepoData, capture_session, distill_pending, load_or_create_secret, memory_block, render_card, SECRET_PATH
from .executor_state import ExecutorSession, ExperienceItem, VerbError
from .memory_backend import ExplicitStoreBackend
from .profiles import CONFIG_REL, Profile, RepoConfig, SessionSettings, load_repo_config
from .records import SplitKind

PROTOCOL_VERSION = 1
SIDECAR_VERSION = "evoh-sidecar-0.1"
MAX_LINE_BYTES = 8 * 1024 * 1024
SLOW_METHODS = frozenset({"session.capture", "daily.distill", "rlm.query"})


class RpcError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


PluginCall = Callable[[str, Mapping[str, Any], float], Mapping[str, Any]]


class SidecarApp:
    """Request handlers; testable without a process (`handle(method, params)`)."""

    def __init__(
        self,
        *,
        directory: Path,
        data_root: Path | None = None,
        forced: Mapping[str, Any] | None = None,
        exec_store: Path | None = None,
        exec_scope: str = "evoh/exec/java",
        exec_snapshot: str | None = None,
        policies_path: Path | None = None,
        secret_path: Path = SECRET_PATH,
        plugin_call: PluginCall | None = None,
        distill_model: str = "github-copilot/gpt-6.1-sol#high",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory).resolve()
        self.config: RepoConfig = load_repo_config(self.directory)
        self._config_stamp = self._config_mtime()
        self.data = RepoData(self.config.repo_root, data_root)
        self.forced = dict(forced or {})
        if self.forced.get("state_placement"):
            StatePlacement(str(self.forced["state_placement"]))  # reject an unknown placement at startup
        self.exec_backend = ExplicitStoreBackend(Path(exec_store)) if exec_store else None
        self.exec_scope = exec_scope
        self.exec_snapshot = exec_snapshot
        self.policies = DeclarativePolicies.load_toml(policies_path) if policies_path else DeclarativePolicies()
        self.secret_path = Path(secret_path)
        self.plugin_call = plugin_call
        self.distill_model = distill_model
        self.clock = clock
        self.sessions: dict[str, ExecutorSession] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    # ---- plumbing --------------------------------------------------------------------------

    def lock_for(self, session_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(session_id, threading.Lock())

    def _config_mtime(self) -> tuple[int, int, int, int] | None:
        try:
            st = (self.config.repo_root / CONFIG_REL).stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)

    def _refresh_config(self) -> None:
        """Pick up `.evoh/config.toml` edits (e.g. `evoh daily profile …`) without restarting OpenCode."""
        stamp = self._config_mtime()
        if stamp != self._config_stamp:
            self.config = load_repo_config(self.directory)
            self._config_stamp = stamp

    def handle(self, method: str, params: Mapping[str, Any]) -> Any:
        with self._guard:
            self._refresh_config()
        fn = {
            "hello": self.hello,
            "session.open": self.session_open,
            "session.set": self.session_set,
            "session.observe": self.session_observe,
            "session.render": self.session_render,
            "session.verb": self.session_verb,
            "session.activity": self.session_activity,
            "session.capture": self.session_capture,
            "session.status": self.session_status,
            "daily.distill": self.daily_distill,
            "rlm.query": self.rlm_query,
            "sources.load": self.sources_load,
        }.get(method)
        if fn is None:
            raise RpcError("unknown_method", f"unknown method {method!r}")
        sid = params.get("sessionID")
        if isinstance(sid, str) and sid:
            with self.lock_for(sid):
                return fn(params)
        return fn(params)

    def _settings(self, session_id: str) -> SessionSettings:
        if self.forced:
            return SessionSettings(
                profile=Profile(str(self.forced.get("profile", Profile.STOCK.value))),
                capture=bool(self.forced.get("capture", False)),
                arm=VisibilityArm(str(self.forced.get("arm", self.config.arm.value))),
                forced=True,
            )
        saved = self.data.load_session(session_id).get("overrides") or {}
        profile = Profile(saved["profile"]) if saved.get("profile") in {p.value for p in Profile} else self.config.profile
        capture = bool(saved["capture"]) if isinstance(saved.get("capture"), bool) else self.config.capture
        return SessionSettings(profile=profile, capture=capture, arm=self.config.arm)

    def _session(self, params: Mapping[str, Any]) -> ExecutorSession:
        sid = str(params.get("sessionID") or "")
        if not sid:
            raise RpcError("bad_request", "sessionID required")
        if sid not in self.sessions:
            self.session_open({"sessionID": sid})
        return self.sessions[sid]

    def _persist(self, sid: str) -> None:
        if self.forced and not self.forced.get("persist", True):
            return
        sess = self.sessions.get(sid)
        m = self.meta.get(sid, {})
        prior = self.data.load_session(sid)
        record = {
            **prior,
            "session_id": sid,
            "settings": sess.settings.to_dict() if sess else prior.get("settings"),
            "opened_at": m.get("opened_at", prior.get("opened_at")),
            "last_activity_at": m.get("last_activity_at", prior.get("last_activity_at")),
            "injected_ids": m.get("injected_ids", prior.get("injected_ids", [])),
            "omissions": m.get("omissions", prior.get("omissions", [])),
            "rlm_calls": m.get("rlm_calls", prior.get("rlm_calls", 0)),
            "codemode_source_calls": m.get("codemode_source_calls", prior.get("codemode_source_calls", 0)),
            "summary": sess.summary() if sess else prior.get("summary"),
            "notes": list(sess.notes) if sess else prior.get("notes", []),
            "exposures": list(sess.exposures) if sess else prior.get("exposures", []),
        }
        self.data.ensure()
        self.data.save_session(sid, record)

    # ---- methods ---------------------------------------------------------------------------

    def hello(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "sidecar": SIDECAR_VERSION,
            "repoKey": self.data.key,
            "repoRoot": str(self.config.repo_root),
            "config": self.config.to_dict(),
            "forced": bool(self.forced),
        }

    def session_open(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionID") or "")
        if not sid:
            raise RpcError("bad_request", "sessionID required")
        if sid not in self.sessions:
            settings = self._settings(sid)
            recall = self._make_recall() if (settings.features.views or settings.features.memory) else None
            self.sessions[sid] = ExecutorSession(
                session_id=sid, root=self.config.repo_root if not self.forced else self.directory,
                settings=settings, policies=self.policies, recall_fn=recall,
            )
            now = self.clock()
            prior = {} if self.forced else self.data.load_session(sid)
            self.meta[sid] = {
                "opened_at": prior.get("opened_at", now),
                "last_activity_at": now,
                "injected_ids": [],
                "omissions": [],
                "rlm_calls": prior.get("rlm_calls", 0),
                "rendered_memory": None,
                "rendered_experience": None,
                "parent": params.get("parentID"),
            }
        return self.sessions[sid].settings.to_dict() | {"repoKey": self.data.key}

    def session_set(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        if sess.settings.forced:
            raise RpcError("forced", "this session's settings are fixed by a controlled run")
        overrides = dict(self.data.load_session(sid).get("overrides") or {})
        if "profile" in params:
            try:
                overrides["profile"] = Profile(str(params["profile"])).value
            except ValueError:
                raise RpcError("bad_request", f"unknown profile {params['profile']!r}") from None
        if "capture" in params:
            overrides["capture"] = bool(params["capture"])
        record = self.data.load_session(sid) | {"overrides": overrides}
        self.data.ensure()
        self.data.save_session(sid, record)
        sess.settings = self._settings(sid)
        if (sess.settings.features.views or sess.settings.features.memory) and sess._recall_fn is None:
            sess._recall_fn = self._make_recall()
        self._persist(sid)
        return sess.settings.to_dict()

    def session_observe(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        ids = sess.observe_tool(
            tool=str(params.get("tool") or ""),
            status=str(params.get("status") or ""),
            tool_input=params.get("input") if isinstance(params.get("input"), Mapping) else {},
            output=str(params.get("output") or ""),
            metadata=params.get("metadata") if isinstance(params.get("metadata"), Mapping) else None,
        )
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        return {"beliefIds": ids}

    def _make_recall(self) -> Callable[[str, int], list[ExperienceItem]] | None:
        """`recall` searches the session's memory source as of session start: the experience store in
        controlled runs, else (daily use only) this repository's own lessons. Controlled runs without
        an experience store never read daily scopes."""
        if self.exec_backend is not None:
            backend, scope, snap = self.exec_backend, self.exec_scope, self.exec_snapshot
        elif not self.forced:
            backend, scope, snap = self.data.backend, self.data.scope, None
        else:
            return None
        as_of = self.clock()

        def _recall(query: str, top_k: int) -> list[ExperienceItem]:
            items = backend.retrieve_as_of(query, scopes=[scope], as_of_time=as_of, top_k=top_k, snapshot_id=snap)
            return [ExperienceItem(i.item_id, i.cue, i.procedure, i.score) for i in items]

        return _recall

    def state_placement(self) -> StatePlacement:
        """Per-turn state placement: a controlled run's forced value, else the C9 policy."""
        forced = self.forced.get("state_placement")
        return StatePlacement(str(forced)) if forced else self.policies.state_placement

    def session_render(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        m = self.meta[sid]
        turn = int(params.get("turn") or 1)
        blocks: list[dict[str, str]] = []
        features = sess.settings.features
        first_user = str(params.get("firstUserText") or "")
        # Controlled runs use a fresh per-run data root, so their memory holds only executor experience.
        wants_memory = features.memory
        wants_experience = features.views and self.exec_backend is not None and sess.settings.arm != VisibilityArm.NO_VIEWS
        if (wants_memory or wants_experience) and m["rendered_memory"] is None and first_user:
            m["rendered_memory"], m["rendered_experience"] = self._prepare_memory(sess, first_user, memory=wants_memory,
                                                                                  experience=wants_experience)
        # Blocks prepared once per session never change between turns: they stay in the system prompt.
        if m.get("rendered_memory"):
            blocks.append({"key": "evoh.memory", "text": m["rendered_memory"], "placement": StatePlacement.SYSTEM.value})
        if m.get("rendered_experience"):
            blocks.append({"key": "evoh.experience", "text": m["rendered_experience"], "placement": StatePlacement.SYSTEM.value})
        placement = self.state_placement().value
        for key, text in sess.render(turn=turn):
            blocks.append({"key": key, "text": text, "placement": placement})
        comp = params.get("composition")
        if isinstance(comp, Mapping):
            sess.record_composition(comp)
            if not (self.forced and not self.forced.get("persist", True)):
                self.data.append_telemetry(sid, {"at": self.clock(), "turn": turn, **{k: v for k, v in comp.items() if isinstance(v, (int, float, str))},
                                                 "evoh_chars": sum(len(b["text"]) for b in blocks),
                                                 "tail_chars": sum(len(b["text"]) for b in blocks if b["placement"] == StatePlacement.TAIL.value)})
        m["last_activity_at"] = self.clock()
        return {"blocks": blocks, "tools": list(sess.settings.tools()), "profile": sess.settings.profile.value}

    def _prepare_memory(self, sess: ExecutorSession, query: str, *, memory: bool, experience: bool) -> tuple[str, str]:
        """Prepare the session's memory and experience blocks once (as of session start); log exposures.

        `memory` is daily memory (plus admitted executor experience) for `evoh-memory`; `experience` is the
        small always-on block of admitted `evoh/exec` entries for views sessions (design §10.2).
        """
        sid = sess.session_id
        m = self.meta[sid]
        as_of = float(m["opened_at"])
        memory_text = experience_text = ""
        items: list[Any] = []
        try:
            # Executor experience goes to the Experience block when that block is shown, never to both.
            if memory:
                memory_text, mem_items = memory_block(self.data, query, as_of_time=as_of)
                if self.exec_backend is not None and not experience:
                    # Controlled runs read the arm's frozen block snapshot (P11), merged by score.
                    exec_items = self.exec_backend.retrieve_as_of(query, scopes=[self.exec_scope], as_of_time=as_of, top_k=5,
                                                                  snapshot_id=self.exec_snapshot)
                    mem_items = sorted([*mem_items, *exec_items], key=lambda i: (-i.score, i.item_id))[:5]
                    memory_text = self.data.backend.render(mem_items, max_chars=4000)
                items.extend(mem_items)
            if experience and self.exec_backend is not None:
                exp_items = self.exec_backend.retrieve_as_of(query, scopes=[self.exec_scope], as_of_time=as_of, top_k=3,
                                                             snapshot_id=self.exec_snapshot)
                if exp_items:
                    experience_text = self.exec_backend.render(exp_items, max_chars=2000).replace(
                        "Prior experience in this repository", "Experience from earlier tasks", 1)
                items.extend(i for i in exp_items if i.item_id not in {x.item_id for x in items})
        except Exception as exc:  # fail visibly: the session continues without memory
            m["omissions"].append(f"memory: {type(exc).__name__}: {str(exc)[:120]}")
            self._persist(sid)
            return "", ""
        sess.experience_block = tuple(ExperienceItem(i.item_id, i.cue, i.procedure, i.score) for i in items)
        m["injected_ids"] = [i.item_id for i in items]
        for i in items:
            backend = self.exec_backend if (self.exec_backend is not None and i.scope == self.exec_scope) else self.data.backend
            backend.record_event(i.item_id, "exposure", pointer=f"session:{sid}", record_time=self.clock())
        self._persist(sid)
        return memory_text, experience_text

    def session_verb(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        name = str(params.get("name") or "")
        if name not in sess.settings.tools():
            raise RpcError("not_enabled", f"{name} is not enabled for this session")
        args = params.get("args") if isinstance(params.get("args"), Mapping) else {}
        try:
            out = sess.verb(name, args)
        except VerbError as exc:
            raise RpcError("verb_error", str(exc)) from None
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        if name == "evoh_recall" and sess.exposures:
            # Exposure events, as for the memory block; folded into the store only at consolidation (P7).
            backend = self.exec_backend if self.exec_backend is not None else self.data.backend
            for item_id in sess.exposures[-1].get("ids") or ():
                backend.record_event(str(item_id), "exposure", pointer=f"session:{sess.session_id}:recall", record_time=self.clock())
        if name in ("evoh_note", "evoh_recall"):
            self._persist(sess.session_id)
        return {"output": out}

    def session_activity(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        self._persist(sess.session_id)
        return {"captureEnabled": sess.settings.features.capture, "idleMinutes": self.config.idle_minutes}

    def session_capture(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        if not sess.settings.features.capture:
            return {"stored": False, "reason": "capture disabled for this session"}
        payload = {
            "session": params.get("session") if isinstance(params.get("session"), Mapping) else {},
            "messages": list(params.get("messages") or []),
            "tool_events": list(params.get("toolEvents") or []),
            "state_summary": sess.summary(),
            "notes": list(sess.notes),
            "head_commit": params.get("headCommit"),
        }
        res = capture_session(self.data, sid, payload, reason=str(params.get("reason") or "idle"),
                              secret=load_or_create_secret(self.secret_path), now=self.clock())
        self._persist(sid)
        out = res.to_dict()
        if res.stored and res.split == SplitKind.DEV.value and self.plugin_call is not None and self.config.distill_cap_usd_per_day > 0:
            out["distill"] = self.daily_distill({})
        return out

    def daily_distill(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.plugin_call is None:
            raise RpcError("unavailable", "no model gateway for distillation")

        def model_fn(system: str, user: str) -> tuple[str, float]:
            res = self.plugin_call("generate", {"role": "distill", "model": self.distill_model, "system": [system],
                                                "messages": [{"role": "user", "text": user}]}, 180.0)
            return str(res.get("text") or ""), float(res.get("cost") or 0.0)

        return distill_pending(self.data, model_fn, cap_usd_per_day=self.config.distill_cap_usd_per_day, now=self.clock())

    def session_status(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionID") or "")
        if sid in self.sessions:
            self._persist(sid)
        card = render_card(self.config.repo_root, sid, data_root=self.data.root.parent.parent) if sid else ""
        settings = self.sessions[sid].settings.to_dict() if sid in self.sessions else None
        out = {"repoKey": self.data.key, "settings": settings, "card": card, "configWarnings": list(self.config.warnings)}
        if not sid:
            # No session on screen yet: report what a new session will start with.
            s = self._settings("")
            splits = self.data.root / "splits.jsonl"
            out["defaults"] = {
                "profile": s.profile.value, "capture": s.features.capture, "arm": s.arm.value, "forced": s.forced,
                "captured_sessions": sum(1 for line in splits.read_text(encoding="utf-8").splitlines() if line.strip())
                if splits.is_file() else 0,
            }
        return out

    def rlm_query(self, params: Mapping[str, Any]) -> dict[str, Any]:
        from .rlm_tool import render_rlm_result, run_rlm_query

        sess = self._session(params)
        sid = sess.session_id
        if "evoh_rlm_query" not in sess.settings.tools():
            raise RpcError("not_enabled", "rlm_query is not enabled for this session")
        if self.plugin_call is None:
            raise RpcError("unavailable", "no model gateway for rlm_query")
        cap = float(self.forced.get("rlm_cap_usd", self.config.rlm_session_cap_usd))
        spent = self.data.spend_for_session(sid)
        result = run_rlm_query(
            question=str(params.get("question") or ""),
            sources=[str(s) for s in params.get("sources") or []],
            root=sess.root,
            plugin_call=self.plugin_call,
            budget_usd=max(0.0, cap - spent),
            session_id=sid,
        )
        self.data.ensure()
        self.data.record_spend("rlm", result.get("cost_usd", 0.0), session_id=sid)
        self.meta[sid]["rlm_calls"] = int(self.meta[sid].get("rlm_calls", 0)) + 1
        self._persist(sid)
        return result | {"output": render_rlm_result(result)}

    def sources_load(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Workspace files for a Code Mode script (RQ-A2 `codemode` arm): rlm_query's loader, read-only.

        Same confinement and limits as `evoh_rlm_query` (session root and saved tool output, sensitive
        paths refused, JFR converted to text), so both tool arms see the same evidence.
        """
        from .rlm_tool import load_sources

        if not self.forced.get("codemode_sources"):
            raise RpcError("not_enabled", "Code Mode sources are enabled only in controlled codemode runs")
        sess = self._session(params)
        files, omitted = load_sources([str(s) for s in params.get("sources") or []], sess.root)
        m = self.meta[sess.session_id]
        m["codemode_source_calls"] = int(m.get("codemode_source_calls", 0)) + 1
        self._persist(sess.session_id)
        return {"files": files, "omitted": omitted}


# --------------------------------------------------------------------------------------------------
# stdio server
# --------------------------------------------------------------------------------------------------


class StdioServer:
    def __init__(self, app_factory: Callable[[PluginCall], SidecarApp], *, stdin: IO[str], stdout: IO[str], workers: int = 3) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._wlock = threading.Lock()
        self._pending: dict[str, Future[Mapping[str, Any]]] = {}
        self._plock = threading.Lock()
        self._seq = 0
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="evoh-sidecar")
        self.app = app_factory(self.plugin_call)

    def _write(self, obj: Mapping[str, Any]) -> None:
        line = json.dumps(obj, default=str)
        with self._wlock:
            self._stdout.write(line + "\n")
            self._stdout.flush()

    def plugin_call(self, method: str, params: Mapping[str, Any], timeout_s: float) -> Mapping[str, Any]:
        with self._plock:
            self._seq += 1
            cid = f"c{self._seq}"
            fut: Future[Mapping[str, Any]] = Future()
            self._pending[cid] = fut
        self._write({"call": cid, "method": method, "params": dict(params)})
        try:
            return fut.result(timeout=timeout_s)
        finally:
            with self._plock:
                self._pending.pop(cid, None)

    def _respond(self, rid: Any, method: str, params: Mapping[str, Any]) -> None:
        try:
            result = self.app.handle(method, params)
            self._write({"id": rid, "ok": True, "result": result})
        except RpcError as exc:
            self._write({"id": rid, "ok": False, "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # report, never crash the loop
            sys.stderr.write(traceback.format_exc())
            self._write({"id": rid, "ok": False, "error": {"code": "internal", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}})

    def serve(self) -> None:
        for raw in self._stdin:
            if len(raw) > MAX_LINE_BYTES:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if "reply" in msg:
                with self._plock:
                    fut = self._pending.get(str(msg["reply"]))
                if fut is not None and not fut.done():
                    if msg.get("ok"):
                        fut.set_result(msg.get("result") or {})
                    else:
                        err = msg.get("error") or {}
                        fut.set_exception(RpcError(str(err.get("code") or "plugin_error"), str(err.get("message") or "")))
                continue
            method = str(msg.get("method") or "")
            if method == "shutdown":
                break
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method in SLOW_METHODS:
                self._pool.submit(self._respond, msg.get("id"), method, params)
            else:
                self._respond(msg.get("id"), method, params)
        self._pool.shutdown(wait=False, cancel_futures=True)


def main_sidecar(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="evoh sidecar")
    ap.add_argument("--directory", required=True)
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--forced-json", default=None,
                    help="Controlled-run settings: profile, arm, capture, persist, rlm_cap_usd, state_placement, codemode_sources")
    ap.add_argument("--exec-store", default=None)
    ap.add_argument("--exec-scope", default="evoh/exec/java")
    ap.add_argument("--exec-snapshot", default=None)
    ap.add_argument("--policies", default=None)
    ap.add_argument("--secret-path", default=None, help="Assignment secret (default ~/.config/evoh/assignment.secret)")
    args = ap.parse_args(argv)

    def factory(call: PluginCall) -> SidecarApp:
        return SidecarApp(
            directory=Path(args.directory),
            data_root=Path(args.data_root) if args.data_root else None,
            forced=json.loads(args.forced_json) if args.forced_json else None,
            exec_store=Path(args.exec_store) if args.exec_store else None,
            exec_scope=args.exec_scope,
            exec_snapshot=args.exec_snapshot,
            policies_path=Path(args.policies) if args.policies else None,
            secret_path=Path(args.secret_path) if args.secret_path else SECRET_PATH,
            plugin_call=call,
        )

    StdioServer(factory, stdin=sys.stdin, stdout=sys.stdout).serve()
    return 0
