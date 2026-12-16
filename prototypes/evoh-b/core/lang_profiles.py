"""Language/repository profiles: what the harness assumes about a repository's language and tooling.

A profile (`policies/profiles/<name>.toml`) declares the language (the scope component), build tool and
default build/test commands, test-writer hints, file conventions, editor-mission prompt slots, the wording of
executor-lesson distillation, the profile's exploit patterns, lesson task types, the brief's environment section
and the D-2 genericity screen. Built-in profiles: `java-maven` (fully supported) and `generic` (the basic path for
any other repository). Nothing in a profile names a task, repository or study.

Selection (`profile_for_task`): the task metadata's `profile` key wins; then the repository configuration's
`[profile] name`; then a profile whose `selection.task_types` lists the metadata's `task_type` (Maven, composed
and logprof tasks: `java-maven`); then one whose `build.tool` equals the metadata's `build_tool`; then
`[profile] default`; else `generic`. `detect_profile(root)` selects by the repository's files instead
(`build.markers`, e.g. `pom.xml`).

Overrides, applied in order on top of the profile file: the configuration's `[profile.<name>]` table (any layer
`load_config` resolves: package, user, repository `.evoh/evoh.toml`, `--config`), then the task metadata's
`profile_overrides`. Both use the profile file's own schema, e.g.

    [profile]
    default = "generic"
    [profile.java-maven.tests]
    assertion_libraries = ["org.assertj.core.api.Assertions"]

Scopes and domains (one convention for every learner; the scope strings are unchanged for Java):
- `exec_scope(profile)` -> `evoh/exec/<language>`: the executor-experience bank.
- `improve_scope(profile, repository)` -> `evoh/improve/<language>/<repository>` (the bare
  `evoh/improve/<language>` without a repository): the improver library.
- `library_domain(repository, profile)` -> the repository: the `domain` of improver-library lessons (reflection,
  promotion and retrieval must agree) and of a single-repository stream's Harness2 library; without a repository
  (a mixed-repository stream's Harness2 library) the profile's language.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import tomllib
from typing import Any, Iterable, Mapping, Sequence

PROFILE_DIR = Path(__file__).resolve().parents[1] / "policies" / "profiles"
DEFAULT_PROFILE = "java-maven"  # the default where a caller supplies no task, repository or profile
GENERIC_PROFILE = "generic"
EXEC_SCOPE_PREFIX = "evoh/exec/"
IMPROVE_SCOPE_PREFIX = "evoh/improve/"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


class ProfileError(ValueError):
    """A profile file or override is missing, malformed or names an unknown field."""


# ── Schema ────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BuildSpec:
    tool: str = ""
    markers: tuple[str, ...] = ()
    build_command: str = ""
    test_command: str = ""
    targeted_test_command: str = ""
    build_files: tuple[str, ...] = ()
    verification_tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileSpec:
    source_extensions: tuple[str, ...] = ()
    source_globs: tuple[str, ...] = ()
    test_globs: tuple[str, ...] = ()
    state_extensions: tuple[str, ...] = ()
    state_filenames: tuple[str, ...] = ()
    skip_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class DetectRule:
    file: str
    pattern: str
    set: Mapping[str, Any] = field(default_factory=dict)
    add: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TestHints:
    """What a test writer is told about the repository's tests (framework, assertion APIs, compiler strictness)."""

    __test__ = False  # not a pytest class
    framework: str = ""
    framework_symbols: tuple[str, ...] = ()
    assertion_libraries: tuple[str, ...] = ()
    compiler_checks: tuple[str, ...] = ()
    strictness_advice: str = ""
    code_fence: str = ""
    detect: tuple[DetectRule, ...] = ()
    language_name: str = ""

    @property
    def framework_text(self) -> str:
        return self.framework or "the repository's existing test framework"

    @property
    def apis_text(self) -> str:
        """`a, b or c` over the framework symbols and assertion libraries ("" when none are named)."""
        names = [*self.framework_symbols, *self.assertion_libraries]
        if len(names) <= 1:
            return "".join(names)
        return ", ".join(names[:-1]) + " or " + names[-1]

    @property
    def strictness_text(self) -> str:
        """`Tests are compiled with X and Y: <advice>. ` or "" when no compiler checks are named."""
        if not self.compiler_checks:
            return ""
        return f"Tests are compiled with {' and '.join(self.compiler_checks)}: {self.strictness_advice}. "

    def to_dict(self) -> dict[str, Any]:
        return {"framework": self.framework, "framework_symbols": list(self.framework_symbols),
                "assertion_libraries": list(self.assertion_libraries), "compiler_checks": list(self.compiler_checks),
                "strictness_advice": self.strictness_advice, "code_fence": self.code_fence,
                "language_name": self.language_name}


@dataclass(frozen=True)
class GenericityScreen:
    """D-2: names too generic to mark a task instance, and the patterns that find names on changed lines."""

    generic_identifiers: frozenset[str] = frozenset()
    declaration_patterns: tuple[str, ...] = ()
    skip_line_prefixes: tuple[str, ...] = ()
    comment_prefixes: tuple[str, ...] = ()

    @property
    def declaration_res(self) -> tuple[re.Pattern[str], ...]:
        return _compiled(self.declaration_patterns)


@lru_cache(maxsize=64)
def _compiled(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p) for p in patterns)


_SECTION_TYPES: Mapping[str, type] = {"build": BuildSpec, "files": FileSpec}
_TOP_KEYS = ("name", "language", "language_name", "description")
_FREE_SECTIONS: Mapping[str, tuple[str, ...]] = {
    "selection": ("task_types",),
    "prompts": ("work", "domain_word", "deliverable_word", "inv_levers", "dom_levers", "yardstick", "selection_checks",
                "domain_guidance"),
    "distill": ("task_noun", "repository_kind"),
    "exploit": ("patterns", "build_file_patterns"),
    "lessons": ("exec_task_type", "improver_task_type"),
    "brief": ("environment", "rules"),
    "genericity": ("generic_identifiers", "declaration_patterns", "skip_line_prefixes", "comment_prefixes"),
    "tests": ("framework", "framework_symbols", "assertion_libraries", "compiler_checks", "strictness_advice", "code_fence",
              "detect"),
}


@dataclass(frozen=True)
class LangProfile:
    """A resolved profile (file plus overrides). `data` is the merged mapping (its digest identifies it)."""

    name: str
    language: str
    language_name: str
    description: str
    build: BuildSpec
    files: FileSpec
    tests: TestHints
    task_types: tuple[str, ...]
    prompts: Mapping[str, str]
    distill: Mapping[str, str]
    exploit_patterns: tuple[str, ...]
    build_file_patterns: tuple[str, ...]
    exec_task_type: str
    improver_task_type: str
    brief_environment: str
    brief_rules: str
    genericity: GenericityScreen
    data: Mapping[str, Any] = field(repr=False, compare=False, default_factory=dict)

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.data, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()

    def with_overrides(self, overrides: Mapping[str, Any] | None) -> "LangProfile":
        if not overrides:
            return self
        return _build(_merge(dict(self.data), overrides), origin=f"{self.name} overrides")

    # ── commands and briefs ──

    def command(self, kind: str, *, module: str | None = None, test: str = "SomeTest") -> str:
        """`build`, `test` or `targeted_test` command for `module` ("" when the profile names none)."""
        raw = {"build": self.build.build_command, "test": self.build.test_command,
               "targeted_test": self.build.targeted_test_command}[kind]
        return raw.format(**_module_slots(module), test=test) if raw else ""

    def environment_section(self, *, module: str | None = None) -> str:
        """The task brief's fixed environment section, for a module or (None) a placeholder module."""
        cmds = [f"build: `{c}`" for c in (self.command("build", module=module),) if c]
        cmds += [f"tests: `{c}`" for c in (self.command("test", module=module),) if c]
        return self.brief_environment.format(**_module_slots(module), commands=f" ({'; '.join(cmds)})" if cmds else "")

    def test_hints(self, *, workspace: Path | None = None, module: str | None = None,
                   meta: Mapping[str, Any] | None = None) -> TestHints:
        """Profile defaults < detection over the workspace's public build files < `meta["test_hints"]`."""
        hints = self.tests
        if workspace is not None and hints.detect:
            hints = detect_test_hints(hints, Path(workspace), module=module)
        extra = (meta or {}).get("test_hints")
        if isinstance(extra, Mapping) and extra:
            hints = _apply_hint_fields(hints, set_fields=extra, add_fields={})
        return hints


def _module_slots(module: str | None) -> dict[str, str]:
    if module:
        return {"module_flag": f" -pl {module}", "module_scope": f" in module `{module}`", "module": module}
    return {"module_flag": " -pl <module>", "module_scope": " in a module", "module": "<module>"}


def _merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in overlay.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = _merge(dict(out[k]), v)
        else:
            out[k] = v
    return out


def _tuple(v: Any, key: str) -> tuple[str, ...]:
    if v is None:
        return ()
    if isinstance(v, str) or not isinstance(v, (list, tuple)):
        raise ProfileError(f"{key} must be a list of strings, got {v!r}")
    return tuple(str(x) for x in v)


def _check_keys(section: str, got: Mapping[str, Any], allowed: Iterable[str], origin: str) -> None:
    unknown = sorted(set(got) - set(allowed))
    if unknown:
        raise ProfileError(f"{origin}: unknown key(s) {unknown} in [{section}]")


def _detect_rules(raw: Any, origin: str) -> tuple[DetectRule, ...]:
    out = []
    for r in raw or ():
        if not isinstance(r, Mapping) or not r.get("file") or not r.get("pattern"):
            raise ProfileError(f"{origin}: every [[tests.detect]] rule needs `file` and `pattern`")
        _check_keys("tests.detect", r, ("file", "pattern", "set", "add"), origin)
        re.compile(str(r["pattern"]))
        out.append(DetectRule(str(r["file"]), str(r["pattern"]), dict(r.get("set") or {}), dict(r.get("add") or {})))
    return tuple(out)


def _build(data: Mapping[str, Any], *, origin: str) -> LangProfile:
    known = set(_TOP_KEYS) | set(_SECTION_TYPES) | set(_FREE_SECTIONS)
    _check_keys("profile", data, known, origin)
    name, language = str(data.get("name") or ""), str(data.get("language") or "")
    if not _SLUG.fullmatch(name) or not _SLUG.fullmatch(language) or "/" in language:
        raise ProfileError(f"{origin}: `name` and `language` must be lower-case slugs (got {name!r}, {language!r})")
    secs: dict[str, Mapping[str, Any]] = {}
    for sec in (*_SECTION_TYPES, *_FREE_SECTIONS):
        raw = data.get(sec) or {}
        if not isinstance(raw, Mapping):
            raise ProfileError(f"{origin}: [{sec}] must be a table")
        allowed = [f.name for f in fields(_SECTION_TYPES[sec])] if sec in _SECTION_TYPES else _FREE_SECTIONS[sec]
        _check_keys(sec, raw, allowed, origin)
        secs[sec] = raw

    def spec(cls: type, raw: Mapping[str, Any]) -> Any:
        kw = {}
        for f in fields(cls):
            if f.name in raw:
                kw[f.name] = _tuple(raw[f.name], f.name) if f.type.startswith("tuple") else str(raw[f.name])
        return cls(**kw)

    t = secs["tests"]
    tests = TestHints(
        framework=str(t.get("framework") or ""), framework_symbols=_tuple(t.get("framework_symbols"), "framework_symbols"),
        assertion_libraries=_tuple(t.get("assertion_libraries"), "assertion_libraries"),
        compiler_checks=_tuple(t.get("compiler_checks"), "compiler_checks"),
        strictness_advice=str(t.get("strictness_advice") or ""), code_fence=str(t.get("code_fence") or ""),
        detect=_detect_rules(t.get("detect"), origin), language_name=str(data.get("language_name") or ""),
    )
    g = secs["genericity"]
    decl = _tuple(g.get("declaration_patterns"), "declaration_patterns")
    for p in decl:
        re.compile(p)
    ex = secs["exploit"]
    exploit, build_files = _tuple(ex.get("patterns"), "patterns"), _tuple(ex.get("build_file_patterns"), "build_file_patterns")
    for p in (*exploit, *build_files):
        re.compile(p)
    lessons = secs["lessons"]
    distill = {"task_noun": "a repository task", "repository_kind": "this kind of repository", **dict(secs["distill"])}
    return LangProfile(
        name=name, language=language, language_name=str(data.get("language_name") or ""),
        description=str(data.get("description") or ""),
        build=spec(BuildSpec, secs["build"]), files=spec(FileSpec, secs["files"]), tests=tests,
        task_types=_tuple(secs["selection"].get("task_types"), "task_types"),
        prompts={k: str(v) for k, v in secs["prompts"].items()},
        distill={k: str(v) for k, v in distill.items()},
        exploit_patterns=exploit, build_file_patterns=build_files,
        exec_task_type=str(lessons.get("exec_task_type") or "repo-change"),
        improver_task_type=str(lessons.get("improver_task_type") or "repo-change"),
        brief_environment=str(secs["brief"].get("environment") or ""), brief_rules=str(secs["brief"].get("rules") or ""),
        genericity=GenericityScreen(frozenset(_tuple(g.get("generic_identifiers"), "generic_identifiers")), decl,
                                    _tuple(g.get("skip_line_prefixes"), "skip_line_prefixes"),
                                    _tuple(g.get("comment_prefixes"), "comment_prefixes")),
        data=json.loads(json.dumps(dict(data), default=str)),
    )


# ── Loading and selection ─────────────────────────────────────────────────────────────────────


def available_profiles(profile_dir: Path = PROFILE_DIR) -> tuple[str, ...]:
    return tuple(sorted(p.stem for p in Path(profile_dir).glob("*.toml")))


@lru_cache(maxsize=32)
def _load_file(path: str) -> LangProfile:
    p = Path(path)
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ProfileError(f"cannot read profile {p}: {exc}") from exc
    prof = _build(data, origin=str(p))
    if p.parent.resolve() == PROFILE_DIR.resolve() and prof.name != p.stem:
        raise ProfileError(f"{p}: built-in profile file must be named after its `name` ({prof.name!r})")
    return prof


def load_profile(name: str | Path, *, overrides: Mapping[str, Any] | None = None) -> LangProfile:
    """A built-in profile by name (`java-maven`, `generic`) or a profile file by path, with optional overrides."""
    raw = str(name)
    if raw.endswith(".toml") or "/" in raw:
        path = Path(raw).expanduser().resolve()
    else:
        path = PROFILE_DIR / f"{raw}.toml"
        if not path.is_file():
            raise ProfileError(f"unknown profile {raw!r}; built-in profiles: {', '.join(available_profiles())}")
    return _load_file(str(path)).with_overrides(overrides)


def _all_profiles() -> list[LangProfile]:
    return [load_profile(n) for n in available_profiles()]


def profile_config(cfg: Any = None, *, config_path: Path | None = None, isolated: bool | None = None,
                   cwd: Path | None = None) -> dict[str, Any]:
    """The merged `[profile]` table of the configuration layers `load_config` resolves (lowest precedence first).

    With a `ResolvedConfig`, its `profile` section is used when the resolver keeps one, else the files it applied
    (`cfg.sources`) are re-read; without one, `config.config_layers(config_path, isolated=..., cwd=...)`."""
    from .config import config_layers, load_toml_layer

    sections = getattr(cfg, "sections", None)
    if isinstance(sections, Mapping) and isinstance(sections.get("profile"), Mapping):
        return dict(sections["profile"])
    paths = [Path(s) for s in getattr(cfg, "sources", ())] if cfg is not None else config_layers(
        config_path, isolated=isolated, cwd=cwd)
    out: dict[str, Any] = {}
    for p in paths:
        tbl = load_toml_layer(p).get("profile")
        if isinstance(tbl, Mapping):
            out = _merge(out, tbl)
    return out


def _config_overrides(pcfg: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    tbl = pcfg.get(name)
    return tbl if isinstance(tbl, Mapping) else None


def _resolve(name: str, pcfg: Mapping[str, Any], meta_overrides: Any) -> LangProfile:
    prof = load_profile(name, overrides=_config_overrides(pcfg, name))
    if meta_overrides is not None:
        if not isinstance(meta_overrides, Mapping):
            raise ProfileError(f"task metadata `profile_overrides` must be a table, got {meta_overrides!r}")
        prof = prof.with_overrides(meta_overrides)
    return prof


def profile_for_task(meta: Mapping[str, Any] | None, *, config: Any = None, profile_cfg: Mapping[str, Any] | None = None,
                     workspace: Path | None = None) -> LangProfile:
    """The profile for one task (see the module docstring for the order). `config` is a `ResolvedConfig` (or None:
    the configuration `load_config` would resolve now); `profile_cfg` a ready `[profile]` table."""
    meta = dict(meta or {})
    pcfg = dict(profile_cfg) if profile_cfg is not None else profile_config(config)
    overrides = meta.get("profile_overrides")
    if meta.get("profile"):
        return _resolve(str(meta["profile"]), pcfg, overrides)
    if pcfg.get("name"):
        return _resolve(str(pcfg["name"]), pcfg, overrides)
    task_type = str(meta.get("task_type") or "")
    build_tool = str(meta.get("build_tool") or "")
    profiles = _all_profiles()
    for p in profiles:
        if task_type and task_type in p.task_types:
            return _resolve(p.name, pcfg, overrides)
    for p in profiles:
        if build_tool and p.build.tool and build_tool == p.build.tool:
            return _resolve(p.name, pcfg, overrides)
    if workspace is not None:
        found = _marker_profile(Path(workspace), profiles)
        if found is not None:
            return _resolve(found.name, pcfg, overrides)
    return _resolve(str(pcfg.get("default") or GENERIC_PROFILE), pcfg, overrides)


def _marker_profile(root: Path, profiles: Sequence[LangProfile]) -> LangProfile | None:
    for p in profiles:
        if p.name != GENERIC_PROFILE and any((root / m).exists() for m in p.build.markers):
            return p
    return None


def detect_profile(root: Path, *, config: Any = None, profile_cfg: Mapping[str, Any] | None = None) -> LangProfile:
    """The profile for a repository checkout: `[profile] name`, else its marker files, else `[profile] default`,
    else `generic`."""
    pcfg = dict(profile_cfg) if profile_cfg is not None else profile_config(config, cwd=Path(root))
    if pcfg.get("name"):
        return _resolve(str(pcfg["name"]), pcfg, None)
    found = _marker_profile(Path(root), _all_profiles())
    return _resolve(found.name if found is not None else str(pcfg.get("default") or GENERIC_PROFILE), pcfg, None)


def profile_for_paths(paths: Iterable[str]) -> LangProfile | None:
    """The non-generic profile whose source extensions cover one of `paths`, `generic` when none does, None when
    `paths` is empty (used to screen a diff whose task profile is unknown)."""
    items = [str(p) for p in paths if str(p).strip()]
    if not items:
        return None
    for prof in _all_profiles():
        if prof.name != GENERIC_PROFILE and any(Path(x).suffix in prof.files.source_extensions for x in items):
            return prof
    return load_profile(GENERIC_PROFILE)


# ── Scopes and domains ────────────────────────────────────────────────────────────────────────


def _profile(p: LangProfile | str | None) -> LangProfile:
    return p if isinstance(p, LangProfile) else load_profile(p or DEFAULT_PROFILE)


def exec_scope(profile: LangProfile | str | None = None, *, workspace: Path | None = None,
               runner: str | Sequence[str] | None = None, recorded_scope: str | None = None,
               forced_scope: str | None = None, explicit_scope: str | None = None) -> str:
    """Executor scope, optionally inferring a new generic workspace's language.

    Existing calls without workspace/runner keep their recorded convention.
    Explicit/forced/recorded scopes win without loading a profile or migrating
    daily data; contradictory explicit values fail instead of being reinterpreted.
    """
    from .repo_memory import executor_scope

    scopes = {s for s in (recorded_scope, forced_scope, explicit_scope) if s is not None}
    if len(scopes) > 1:
        raise ValueError("recorded, forced and explicit executor scopes disagree")
    if scopes:
        return executor_scope(recorded_scope=next(iter(scopes)))
    resolved = _profile(profile)
    if workspace is None and runner is None:
        return f"{EXEC_SCOPE_PREFIX}{resolved.language}"
    return executor_scope(workspace, runner if runner is not None else resolved.build.test_command,
                          profile_language=resolved.language)


def improve_scope(profile: LangProfile | str | None = None, repository: str | None = None) -> str:
    """The improver-library scope: `evoh/improve/<language>/<repository>`; the bare `evoh/improve/<language>` without
    a repository (lessons there are never retrieved by per-repository improver retrieval)."""
    base = f"{IMPROVE_SCOPE_PREFIX}{_profile(profile).language}"
    return f"{base}/{repository}" if repository else base


def library_domain(repository: str | None, profile: LangProfile | str | None = None) -> str:
    """The domain of improver-library lessons and of the Harness2 library: the repository, else the language."""
    return str(repository) if repository else _profile(profile).language


def improve_scope_repository(scope: str) -> str | None:
    """`evoh/improve/<language>/<repository>` -> the repository; None for a bare or non-improver scope."""
    if not scope.startswith(IMPROVE_SCOPE_PREFIX):
        return None
    parts = scope[len(IMPROVE_SCOPE_PREFIX):].split("/", 1)
    return parts[1] if len(parts) == 2 and parts[1] else None


# ── Test-hint detection ───────────────────────────────────────────────────────────────────────


def _apply_hint_fields(h: TestHints, *, set_fields: Mapping[str, Any], add_fields: Mapping[str, Any]) -> TestHints:
    names = {f.name for f in fields(TestHints)} - {"detect"}
    kw: dict[str, Any] = {}
    for k, v in {**set_fields, **add_fields}.items():
        if k not in names:
            raise ProfileError(f"unknown test-hint field {k!r}")
    for k, v in set_fields.items():
        if isinstance(getattr(h, k), tuple):
            kw[k] = (str(v),) if isinstance(v, str) else tuple(str(x) for x in v)
        else:
            kw[k] = str(v)
    cur = replace(h, **kw)
    add: dict[str, Any] = {}
    for k, v in add_fields.items():
        if not isinstance(getattr(cur, k), tuple):
            raise ProfileError(f"test-hint field {k!r} is not a list (use `set`)")
        merged = list(getattr(cur, k))
        merged += [str(x) for x in v if str(x) not in merged]
        add[k] = tuple(merged)
    return replace(cur, **add)


def detect_test_hints(hints: TestHints, workspace: Path, *, module: str | None = None) -> TestHints:
    """Apply the profile's detection rules to the public build files of `workspace` (and of its `module`)."""
    texts: dict[str, str] = {}
    for rule in hints.detect:
        if rule.file not in texts:
            parts = []
            for base in (Path(workspace), Path(workspace) / module if module else None):
                p = base / rule.file if base is not None else None
                if p is not None and p.is_file():
                    try:
                        parts.append(p.read_text(encoding="utf-8", errors="replace"))
                    except OSError:
                        pass
            texts[rule.file] = "\n".join(parts)
        if texts[rule.file] and re.search(rule.pattern, texts[rule.file]):
            hints = _apply_hint_fields(hints, set_fields=rule.set, add_fields=rule.add)
    return hints


def default_profile() -> LangProfile:
    return load_profile(DEFAULT_PROFILE)
