"""Declared command-task environments, with no host-execution fallback.

Schema: ``kind`` is ``host-mounts`` (default) or ``container``; ``env`` is a
string map, ``path_prefix`` a list of absolute sandbox directories, ``setup`` a
shell command (or list), and ``setup_timeout_s`` a positive number. Host mounts
are ``mounts: [{source: absolute-host-path, target: absolute-path, read_only: true}]``.
Container ``image`` and service images must be sha256-pinned. Services are
``{name, image, healthcheck, env?}``; healthcheck is a shell command.
``network: {setup: online|none, checks: none|services}`` defaults to online setup
and offline checks (services-only when services are declared). Host checks are
always offline. ``setup_layer: read_only|copy`` (default ``read_only``) says how
the setup output reaches checks.

Setup runs once per (task, environment) on a copy of the pristine start state,
never on a candidate. Its output (the paths it created under /work, plus a Maven
profile's private repository) is cached as a layer and given to every check and
acceptance: mounted read-only (default), or copied into each disposable candidate
copy (``copy``). Service state and the container's /tmp are per session, not part
of the layer. Host-mounts setup has the same filesystem boundary and gets
user-mode networking without host loopback (kernel_sandbox); without a working
helper it shares the host network and records a warning. Container setup runs in
its own container without services (podman: slirp4netns without host loopback, or
pasta without the gateway mapping; docker: a bridge network, recorded as a
warning). The executor shell is NOT in this environment. Task containers run as
the invoking uid, with a read-only image root; setup must write its output under
/work, not into system directories.

Host mounts: credential stores are refused anywhere in a mount's path or below
it (the mount is walked, names only, bounded). Mounts inside the home directory
must lie in a toolchain directory (``HOME_TOOLCHAIN_DIRS``) or in a path the
operator lists in the user-level configuration (``[toolchain]
host_mount_allowlist`` in ``$XDG_CONFIG_HOME/evoh/evoh.toml``; repository
configuration cannot extend it). Outside home, ``/srv``, ``/mnt``, ``/media``,
other users' homes and ``/root`` are refused unless allowlisted. Declarations
containing recognizable secrets, sensitive host mounts or redaction markers are
refused, never silently rewritten. For disposable private PostgreSQL fixtures use
the literal public placeholder ``example`` for POSTGRES_PASSWORD and PGPASSWORD;
arbitrary passwords are not accepted. No host-environment expansion or production
credential injection is supported.

Invariant: no check starts before setup and service health succeed; no check has
internet access; every resource created by a container session is removed even
after a timeout. No ports, runtime socket, host environment or home are exposed.
Images already present by digest are never pulled again.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import threading
import time
from typing import Any, Mapping, Sequence
import uuid

from .kernel_sandbox import DEFAULT_LIMITS, KernelSandboxUnavailable, _execute, _guard_source
from .redaction import is_placeholder_value, key_class, redact_capture, sensitive_path_reason


class EnvironmentError(ValueError):
    """Invalid declaration; nothing should be run."""


_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")

# Home-relative toolchain directories that may be mounted (each part is an fnmatch pattern).
HOME_TOOLCHAIN_DIRS = (
    ".cache/pip", ".cache/uv", ".cache/pypoetry", ".m2/repository", ".gradle/caches", ".gradle/wrapper/dists",
    ".cargo/registry", ".rustup", ".npm", ".local/lib/python*", ".local/bin", ".pyenv/versions", ".nvm/versions",
    ".sdkman/candidates", "go/pkg/mod", ".local/share/uv/python", ".local/share/mise/installs", ".virtualenvs",
    ".local/share/virtualenvs", ".jdks",
)
# Outside home: refused unless the operator allowlists them.
OUTSIDE_HOME_REFUSED = ("/srv", "/mnt", "/media", "/home", "/root")
# Credential stores: refused anywhere in a mount path or below a mount, even when allowlisted.
_CREDENTIAL_DIRS = frozenset({".aws", ".azure", ".kube", ".docker", ".ssh", ".gnupg", ".password-store", ".terraform.d",
                              ".mozilla"})
_CREDENTIAL_SEQUENCES = ((".config", "gcloud"), (".config", "gh"), (".config", "google-chrome"), (".config", "chromium"),
                         (".config", "bravesoftware"), (".config", "evoh"), (".config", "containers"),
                         (".local", "share", "opencode"), (".local", "share", "evoh"), (".local", "share", "keyrings"))
# Directories whose conventional contents include a credential file: the directory itself is not a mount
# (their cache subdirectories, such as .m2/repository or .gradle/caches, are).
_CREDENTIAL_PARENT_DIRS = frozenset({".m2", ".gradle", ".cargo", ".gem", ".composer", ".config", ".local", ".cache"})
_CREDENTIAL_FILES = frozenset({
    ".netrc", "_netrc", ".git-credentials", ".pgpass", ".pypirc", ".npmrc", ".vault-token", ".boto", ".s3cfg",
    ".dockercfg", ".my.cnf", ".htpasswd", "settings-security.xml", ".bash_history", ".zsh_history", ".zhistory",
    ".histfile", ".sh_history", ".ksh_history", ".history", ".python_history", ".node_repl_history", ".psql_history",
    ".mysql_history", ".sqlite_history", ".rediscli_history", ".irb_history", ".lesshst", ".viminfo", "fish_history",
})
# Inside toolchains, these redaction-denylist families name public material (CA bundles, test fixtures, the Python
# `secrets` module), so the mount walk does not refuse them. Private-key stores (*.kdbx, *.keytab) stay refused.
_TOOLCHAIN_TOLERATED = {"key_file": ("*.pem", "*.key"), "keystore": ("*.p12", "*.pfx", "*.jks", "*.keystore", "*.bks"),
                        "secrets_file": ("secrets.py", "secrets.pyi", "secrets.pyc", "secret.py", "secrets.js",
                                         "secrets.d.ts", "secrets.rb", "secrets.go", "secrets.rs", "secrets.h")}
MOUNT_SCREEN_LIMIT = 2_000_000  # entries walked per mount before it is refused as unscreenable


def _positive(value: Any, label: str) -> float:
    try:
        n = float(value)
    except (ValueError, TypeError):
        raise EnvironmentError(f"{label} must be a positive finite number") from None
    if not math.isfinite(n) or n <= 0:
        raise EnvironmentError(f"{label} must be a positive finite number")
    return n


def _env(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict) or any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
                                      or not isinstance(v, str) or "\0" in v for k, v in raw.items()):
        raise EnvironmentError("environment.env must map variable names to strings")
    # These conventional variable names do not split into password-like words in
    # the general redactor's key classifier. Supply their missing context for
    # screening only; the accepted declaration itself is never rewritten.
    for key, value in raw.items():
        if (key_class(key) in {"strong", "header"} or key.upper() in {"PGPASSWORD", "REDISCLI_AUTH"}) and not is_placeholder_value(value):
            raise EnvironmentError("environment contains a sensitive credential value; use public test placeholders only")
        if key.upper() in {"PGPASSWORD", "REDISCLI_AUTH"}:
            checked = redact_capture({"password": value})
            if not checked.ok or checked.value != {"password": value}:
                raise EnvironmentError("environment contains a sensitive credential value; use public test placeholders only")
    return dict(raw)


def _credential_namespace(parts: Sequence[str]) -> str | None:
    lower = [p.casefold() for p in parts]
    if any(p in _CREDENTIAL_DIRS for p in lower):
        return "credential_directory"
    for seq in _CREDENTIAL_SEQUENCES:
        n = len(seq)
        if any(tuple(lower[i:i + n]) == seq for i in range(len(lower) - n + 1)):
            return "credential_directory"
    if lower and (lower[-1] in _CREDENTIAL_FILES or any(p in _CREDENTIAL_FILES for p in lower[:-1])):
        return "credential_file"
    return None


def _mount_path_reason(path: Path) -> str | None:
    """The file denylist plus its conservative credential-directory closure.

    Mixed cache directories such as ~/.m2/repository remain usable; mounting
    ~/.m2 itself exposes settings.xml and is not. A suffix probe counts only when
    the directory makes the difference: a probe whose bare basename is denied
    everywhere (gradle.properties, credentials.json) would classify every
    directory as sensitive. Matching remains in sensitive_path_reason.
    """
    text = path.as_posix()
    reason = sensitive_path_reason(text) or _credential_namespace(path.parts)
    if reason:
        return reason
    if path.name.casefold() in _CREDENTIAL_PARENT_DIRS:
        return "credential_directory"
    for suffix in ("credentials", "config", "config.json", "settings.xml", "gradle.properties", "hosts.yml",
                   "credentials.toml", "credentials.db", "auth.json", "gcloud/credentials.db", "gh/hosts.yml"):
        if sensitive_path_reason("evoh-neutral-dir/" + suffix):
            continue
        reason = sensitive_path_reason((path / suffix).as_posix())
        if reason:
            return reason
    return None


def _descendant_reason(path: Path) -> str | None:
    """Why a file or directory found while walking a mount is sensitive (names only, never contents)."""
    reason = _credential_namespace(path.parts)
    if reason:
        return reason
    reason = sensitive_path_reason(path.as_posix())
    if reason in _TOOLCHAIN_TOLERATED and any(fnmatch.fnmatchcase(path.name.casefold(), pat)
                                              for pat in _TOOLCHAIN_TOLERATED[reason]):
        return None
    return reason


def operator_mount_allowlist() -> tuple[Path, ...]:
    """Absolute paths from the user-level `[toolchain] host_mount_allowlist` (never repository or `--config` layers;
    none in isolated mode)."""
    from .config import ISOLATED_ENV, load_toml_layer, user_config_path

    if os.environ.get(ISOLATED_ENV, "") not in ("", "0", "false"):
        return ()
    try:
        raw = (load_toml_layer(user_config_path()).get("toolchain") or {}).get("host_mount_allowlist") or []
    except (OSError, ValueError) as exc:
        raise EnvironmentError(f"user configuration is unreadable; host mounts cannot be checked ({type(exc).__name__})") from None
    if not isinstance(raw, list) or not all(isinstance(p, str) and p.strip() for p in raw):
        raise EnvironmentError("[toolchain] host_mount_allowlist must be a list of paths")
    out = []
    for p in raw:
        q = Path(p).expanduser()
        if not q.is_absolute():
            raise EnvironmentError("[toolchain] host_mount_allowlist entries must be absolute paths")
        out.append(Path(os.path.abspath(q)))
    return tuple(out)


def _within(path: PurePosixPath, root: PurePosixPath) -> bool:
    return path == root or root in path.parents


def _placement_reason(path: Path, allowlist: Sequence[Path]) -> str | None:
    """Home mounts must be toolchain directories; listed outside-home roots need the operator's allowlist."""
    p = PurePosixPath(os.path.abspath(path))
    if any(_within(p, PurePosixPath(a)) or _within(p, PurePosixPath(os.path.realpath(a))) for a in allowlist):
        return None
    home = PurePosixPath(os.path.realpath(Path.home()))
    for h in dict.fromkeys((home, PurePosixPath(os.path.abspath(Path.home())))):
        if _within(p, h):
            rel = p.relative_to(h).parts
            for allowed in HOME_TOOLCHAIN_DIRS:
                pat = allowed.split("/")
                if len(rel) >= len(pat) and all(fnmatch.fnmatchcase(r, a) for r, a in zip(rel, pat)):
                    return None
            return "home_not_toolchain"
    if any(_within(p, PurePosixPath(r)) for r in OUTSIDE_HOME_REFUSED):
        return "outside_home_refused"
    return None


def _safe_mount_paths(source: str, target: str, allowlist: Sequence[Path] = ()) -> None:
    for label, raw in (("source", source), ("target", target)):
        lexical = Path(raw)
        try:
            resolved = lexical.resolve()
        except (OSError, RuntimeError):
            raise EnvironmentError(f"cannot safely resolve host mount {label}") from None
        for path in (lexical, resolved):
            reason = _mount_path_reason(path)
            if reason:
                # Never echo credential-bearing paths or values into diagnostics.
                raise EnvironmentError(f"sensitive host mount {label} refused ({reason})")
            if label == "source":
                reason = _placement_reason(path, allowlist)
                if reason == "home_not_toolchain":
                    raise EnvironmentError("host mount source inside the home directory is not a toolchain directory "
                                           "(allowlist it in the user-level [toolchain] host_mount_allowlist)")
                if reason:
                    raise EnvironmentError(f"host mount source under {', '.join(OUTSIDE_HOME_REFUSED)} needs the user-level "
                                           "[toolchain] host_mount_allowlist")


def _screen_environment(environment: Mapping[str, Any]) -> None:
    """Fail closed before persistence, image pulls, mounts, setup or checks."""
    record = {"environment": dict(environment)}
    clean = redact_capture(record)
    if not clean.ok or clean.value != record:
        raise EnvironmentError("environment contains sensitive material or could not be safely screened")
    # Already-redacted input is not a usable declaration and must not silently
    # turn into executable placeholder credentials/commands after daily capture.
    encoded = json.dumps(record, sort_keys=True)
    if "<redacted:" in encoded or "<dropped:" in encoded:
        raise EnvironmentError("environment contains redaction markers; replace it with an explicit safe declaration")


def validate_environment(raw: Any = None, *, allowlist: Sequence[Path] | None = None) -> dict[str, Any]:
    """Strict normalization/screening. Never pull images or open mount contents.

    Path resolution checks link metadata only, to refuse aliases of credentials. Mount contents are screened (names
    only) by `screen_mount_tree`, which `environment_digest` runs.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise EnvironmentError("environment must be an object")
    bad = set(raw) - {"kind", "mounts", "env", "path_prefix", "setup", "setup_timeout_s", "network", "image", "services",
                      "setup_layer"}
    if bad:
        raise EnvironmentError(f"environment has unknown keys {sorted(bad)}")
    kind = raw.get("kind", "host-mounts")
    if kind not in ("host-mounts", "container"):
        raise EnvironmentError("environment.kind must be host-mounts or container")
    setup = raw.get("setup", [])
    setup = [setup] if isinstance(setup, str) else setup
    if not isinstance(setup, list) or any(not isinstance(c, str) or not c.strip() or "\0" in c for c in setup):
        raise EnvironmentError("environment.setup must be a command or a list of non-empty commands")
    prefix = raw.get("path_prefix", [])
    if not isinstance(prefix, list) or any(not isinstance(p, str) or not p.startswith("/") or ":" in p or "\0" in p
                                           or ".." in PurePosixPath(p).parts for p in prefix):
        raise EnvironmentError("environment.path_prefix must be a list of absolute directories")
    env = _env(raw.get("env", {}))
    services = raw.get("services", [])
    if not isinstance(services, list):
        raise EnvironmentError("environment.services must be a list")
    clean_services = []
    for service in services:
        if not isinstance(service, dict) or set(service) - {"name", "image", "healthcheck", "env"}:
            raise EnvironmentError("service supports name, image, healthcheck and env only")
        name, image, health = service.get("name", ""), service.get("image", ""), service.get("healthcheck", "")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in {s["name"] for s in clean_services}:
            raise EnvironmentError("service name must be a unique lowercase DNS label")
        if not isinstance(image, str) or not _IMAGE.fullmatch(image):
            raise EnvironmentError("service image must be digest-pinned (image@sha256:<64 hex>)")
        if not isinstance(health, str) or not health.strip() or "\0" in health:
            raise EnvironmentError("each service needs a healthcheck shell command")
        clean_services.append({"name": name, "image": image, "healthcheck": health, "env": _env(service.get("env", {}))})
    network = raw.get("network", {})
    if not isinstance(network, dict) or set(network) - {"setup", "checks"}:
        raise EnvironmentError("environment.network supports setup and checks only")
    network = {"setup": network.get("setup", "online"), "checks": network.get("checks", "services" if services else "none")}
    if network["setup"] not in ("online", "none") or network["checks"] not in ("none", "services"):
        raise EnvironmentError("network.setup must be online|none; network.checks must be none|services")
    layer = raw.get("setup_layer", "read_only")
    if layer not in ("read_only", "copy"):
        raise EnvironmentError("environment.setup_layer must be read_only|copy")
    result = {"kind": kind, "env": env, "path_prefix": list(prefix), "setup": list(setup),
              "setup_timeout_s": _positive(raw.get("setup_timeout_s", 900), "setup_timeout_s"), "network": network}
    if layer != "read_only":
        result["setup_layer"] = layer  # the default is omitted so earlier declarations keep their digests
    mounts = raw.get("mounts", [])
    if not isinstance(mounts, list):
        raise EnvironmentError("environment.mounts must be a list")
    if kind == "host-mounts":
        if "image" in raw or services or network["checks"] != "none":
            raise EnvironmentError("host-mounts supports neither images/services nor networked checks")
        clean_mounts = []
        allowed = tuple(allowlist) if allowlist is not None else (operator_mount_allowlist() if mounts else ())
        for mount in mounts:
            if not isinstance(mount, dict) or set(mount) - {"source", "target", "read_only"} or mount.get("read_only", True) is not True:
                raise EnvironmentError("host mounts must declare source, target and read_only=true")
            source, target = mount.get("source", ""), mount.get("target", mount.get("source", ""))
            if any(not isinstance(p, str) or not p.startswith("/") or "\0" in p or ".." in PurePosixPath(p).parts for p in (source, target)):
                raise EnvironmentError("mount source and target must be absolute paths")
            _safe_mount_paths(source, target, allowed)
            # Do not let a declaration hide /work or the sandbox's private system areas.
            if any(target == p or target.startswith(p + "/") for p in ("/work", "/tmp", "/proc", "/sys", "/dev", "/run", "/etc")) or target == "/":
                raise EnvironmentError(f"unsafe host mount target {target!r}")
            _guard_source(Path(source).resolve(), writable=False)
            if target in {m["target"] for m in clean_mounts}:
                raise EnvironmentError(f"duplicate mount target {target!r}")
            clean_mounts.append({"source": source, "target": target, "read_only": True})
        result["mounts"] = clean_mounts
    else:
        image = raw.get("image", "")
        if not isinstance(image, str) or not _IMAGE.fullmatch(image):
            raise EnvironmentError("container image must be digest-pinned (image@sha256:<64 hex>)")
        if mounts:
            raise EnvironmentError("container environments cannot expose host mounts")
        result.update(image=image, services=clean_services)
    _screen_environment(result)
    return result


def _mount_signature(root: Path, *, limit: int = MOUNT_SCREEN_LIMIT) -> str:
    """Walk a mount without following links: refuse sensitive names below it and return its metadata signature
    (path, mode, inode, size, mtime and ctime of every entry; link targets). Contents are never read."""
    h = hashlib.sha256(b"evoh-mount-signature/v1\0")
    count = 0

    def visit(path: Path, rel: str) -> None:
        nonlocal count
        count += 1
        if count > limit:
            raise EnvironmentError(f"host mount has more than {limit} entries; it cannot be screened")
        if rel:
            reason = _descendant_reason(path)
            if reason:
                # The name is withheld: it may itself reveal what the credential is.
                raise EnvironmentError(f"host mount contains sensitive material ({reason}); it is refused")
        st = os.lstat(path)
        h.update(f"{rel}\0{st.st_mode}\0{st.st_ino}\0{st.st_size}\0{st.st_mtime_ns}\0{st.st_ctime_ns}\0".encode())
        if stat.S_ISLNK(st.st_mode):
            h.update(b"L" + os.readlink(path).encode() + b"\0")

    root = Path(root)
    visit(root, "")
    if root.is_dir() and not root.is_symlink():
        for directory, dirs, names in os.walk(root, followlinks=False):
            dirs.sort()
            base = Path(directory)
            for name in sorted([*names, *dirs]):
                p = base / name
                visit(p, p.relative_to(root).as_posix())
    return "sig:" + h.hexdigest()


def screen_mount_tree(environment: Mapping[str, Any]) -> dict[str, str]:
    """Screen every existing host mount of a validated declaration (bounded walk, names only): `{source: signature}`.
    Missing mounts are skipped here (the digest fails closed on them)."""
    out = {}
    for mount in environment.get("mounts", []):
        root = Path(mount["source"])
        if root.exists():
            out[mount["source"]] = _mount_signature(root.resolve())
    return out


def environment_variables(environment: Mapping[str, Any], *, base_path: str = "/usr/local/bin:/usr/bin:/bin") -> dict[str, str]:
    env = dict(environment.get("env") or {})
    env["PATH"] = ":".join([*environment.get("path_prefix", []), env.get("PATH", base_path)])
    return env


_DIGEST_CACHE: dict[str, str] = {}
_DIGEST_LOCK = threading.Lock()


def _content_digest(env: Mapping[str, Any]) -> str:
    h = hashlib.sha256(json.dumps(env, sort_keys=True, separators=(",", ":")).encode())
    for mount in env.get("mounts", []):
        root = Path(mount["source"]).resolve(strict=True)
        _guard_source(root, writable=False)
        for p in [root, *sorted(root.rglob("*"))] if root.is_dir() else [root]:
            rel = str(p.relative_to(root))
            h.update(rel.encode() + b"\0")
            if p.is_symlink():
                h.update(b"L" + os.readlink(p).encode())
            elif p.is_file():
                h.update(b"F" + str(p.stat().st_mode & 0o777).encode() + b"\0")
                with p.open("rb") as f:
                    while chunk := f.read(1 << 20):
                        h.update(chunk)
            elif not p.is_dir():
                raise EnvironmentError(f"mount contains a non-regular file: {p}")
            h.update(b"\0")
    return "sha256:" + h.hexdigest()


def environment_digest(environment: Mapping[str, Any], *, cache_dir: Path | None = None) -> str:
    """Bind declarations, pinned images and host mount bytes (not only their names).

    Symlink targets are hashed but never followed while walking. Mount roots are
    resolved exactly as Bubblewrap resolves them. A missing mount fails closed.
    Every mount is screened for credential stores first. The byte digest is cached
    by each mount's metadata signature (inode, size, mtime and ctime of every entry),
    in memory and under `cache_dir`, so unchanged mounts are not re-read.
    System libraries implicit in host-mounts are not a hermetic image: the task
    author must pin setup dependencies, and declared mounts must not be modified
    concurrently by host processes. This digest identifies inputs, not a proof of
    network-reproducible setup output.
    """
    env = validate_environment(dict(environment))
    if not env.get("mounts"):
        return _content_digest(env)
    roots = []
    for mount in env["mounts"]:
        root = Path(mount["source"]).resolve(strict=True)
        _guard_source(root, writable=False)
        roots.append(root)
    signature = [(str(r), _mount_signature(r)) for r in roots]
    key = hashlib.sha256(json.dumps([env, signature], sort_keys=True).encode()).hexdigest()
    with _DIGEST_LOCK:
        hit = _DIGEST_CACHE.get(key)
    disk = Path(cache_dir) / f"{key}.json" if cache_dir is not None else None
    if hit is None and disk is not None and disk.is_file():
        try:
            doc = json.loads(disk.read_text(encoding="utf-8"))
            if doc.get("key") == key and re.fullmatch(r"sha256:[0-9a-f]{64}", str(doc.get("digest"))):
                hit = str(doc["digest"])
        except (OSError, ValueError):
            hit = None
    if hit is not None:
        with _DIGEST_LOCK:
            _DIGEST_CACHE[key] = hit
        return hit
    digest = _content_digest(env)
    if [(str(r), _mount_signature(r)) for r in roots] != signature:
        return digest  # changed while hashing: correct for this call, never cached
    with _DIGEST_LOCK:
        _DIGEST_CACHE[key] = digest
    if disk is not None:
        try:
            disk.parent.mkdir(parents=True, exist_ok=True)
            tmp = disk.with_name(f".{disk.name}.{uuid.uuid4().hex}")
            tmp.write_text(json.dumps({"key": key, "digest": digest}) + "\n", encoding="utf-8")
            os.replace(tmp, disk)
        except OSError:
            pass
    return digest


@dataclass(frozen=True)
class ContainerResult:
    exit_code: int
    output: str
    timed_out: bool
    wall_s: float

    @property
    def infrastructure_error(self) -> bool:
        if self.timed_out:
            return False  # candidate timeout is a failed check, not an unknown score
        return self.exit_code < 0 or self.exit_code in (125, 126, 127) or bool(re.search(
            r"(?im)^(?:Error response from daemon:|Cannot connect to the Docker daemon|error during connect:|"
            r"Error: .*container .*not running|Error:.*(?:OCI runtime|conmon|crun|runc))", self.output))


def _runtime_call(argv: Sequence[str], timeout: float) -> ContainerResult:
    """Bound the trusted CLI's output/host resources as well as container resources.

    subprocess.run(capture_output=True) is deliberately not used: a candidate
    printing indefinitely must not consume unbounded host RAM through docker exec.
    The context manager separately removes the actual container on a timeout.
    """
    result = _execute(list(argv), dict(os.environ), DEFAULT_LIMITS, timeout, True, "container-client")
    return ContainerResult(result.exit_code, result.output, result.timed_out, result.wall_seconds)


RUNTIME_DISCOVERY = ("podman", "docker")
_DISCOVERED: dict[str, str] = {}


def discover_runtime() -> str:
    """The first functional runtime of podman, then docker (`<runtime> info` succeeds); cached per process."""
    with _DIGEST_LOCK:
        if "path" in _DISCOVERED:
            return _DISCOVERED["path"]
    reasons = []
    for name in RUNTIME_DISCOVERY:
        path = shutil.which(name)
        if path is None:
            reasons.append(f"{name}: not installed")
            continue
        try:
            probe = _runtime_call([path, "info"], 30)
        except OSError as exc:
            reasons.append(f"{name}: {exc}")
            continue
        if probe.exit_code == 0 and not probe.timed_out:
            with _DIGEST_LOCK:
                _DISCOVERED["path"] = path
            return path
        reasons.append(f"{name}: `info` failed (exit {probe.exit_code})")
    raise KernelSandboxUnavailable("no functional container runtime (" + "; ".join(reasons) + "); no host fallback")


def configured_runtime(config: Any = None) -> str:
    """`[toolchain] container_runtime` (`podman`, `docker` or a path to either); empty or `auto` means discovery
    (podman, then docker; the first whose `info` succeeds)."""
    if config is None:
        from .config import load_config
        config = load_config()
    raw = str(config.section("toolchain").get("container_runtime") or "").strip()
    if not raw or raw == "auto":
        return discover_runtime()
    if Path(raw).name not in ("podman", "docker"):
        raise EnvironmentError("[toolchain] container_runtime must name podman or docker")
    path = shutil.which(raw)
    if path is None:
        raise KernelSandboxUnavailable(f"container runtime {raw!r} is unavailable; no host fallback")
    return path


class ContainerSession(AbstractContextManager):
    """One disposable task container per setup run or per assessment.

    `setup=True`: a setup-only session on a pristine start-state copy: no services, the declared setup network, the
    setup commands, then removal (the caller keeps what setup wrote under /work). `setup=False` (assessments): services
    on a private internal network, the cached setup layer bound read-only (`layer_mounts`: `(host path, /work/...)`),
    no setup commands and no outbound network.
    """

    def __init__(self, environment: Mapping[str, Any], work: Path, *, runtime: str, setup: bool = False,
                 layer_mounts: Sequence[tuple[Path, str]] = (), rw_mounts: Sequence[tuple[Path, str]] = ()) -> None:
        self.environment = validate_environment(dict(environment))
        self.work = Path(work).resolve()
        if "," in str(self.work):
            raise EnvironmentError("container workspace paths cannot contain commas")
        self.layer_mounts = [(Path(src).resolve(), str(dst)) for src, dst in layer_mounts]
        if any("," in str(s) or "," in d or not d.startswith("/work/") for s, d in self.layer_mounts):
            raise EnvironmentError("container setup-layer mounts need comma-free paths under /work")
        self.rw_mounts = [(Path(src).resolve(), str(dst)) for src, dst in rw_mounts]
        if any("," in str(s) or "," in d or not d.startswith("/evoh/") for s, d in self.rw_mounts):
            raise EnvironmentError("container kernel-owned mounts need comma-free paths under /evoh")
        self.runtime = runtime
        self.setup = setup
        self.name = "evoh-" + uuid.uuid4().hex
        self.containers: list[str] = []
        self.networks: list[str] = []
        self.pulled: list[str] = []
        self.setup_network = "none"
        self.setup_result: ContainerResult | None = None
        self.warnings: list[str] = []
        self.closed = False

    def _call(self, args: Sequence[str], timeout: float = 60, *, check: bool = True) -> ContainerResult:
        start = time.monotonic()
        try:
            result = _runtime_call([self.runtime, *args], timeout)
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or b"") + (exc.stderr or b"") if isinstance(exc.stdout or b"", bytes) else (exc.stdout or "") + (exc.stderr or "")
            result = ContainerResult(124, output.decode("utf-8", "replace") if isinstance(output, bytes) else output,
                                     True, time.monotonic() - start)
        except OSError as exc:
            raise KernelSandboxUnavailable(f"container runtime could not run: {exc}") from exc
        if check and (result.exit_code or result.timed_out):
            # Do not echo argv: it can contain explicitly declared service credentials.
            raise KernelSandboxUnavailable(f"container environment preparation failed ({args[0]}, exit {result.exit_code})")
        return result

    @staticmethod
    def _env_args(env: Mapping[str, str]) -> list[str]:
        return [arg for k, v in sorted(env.items()) for arg in ("--env", f"{k}={v}")]

    def _ensure_image(self, image: str) -> None:
        if self._call(["image", "inspect", image], check=False).exit_code == 0:
            return  # present by digest: never pulled again
        self._call(["pull", image], 900)
        self._call(["image", "inspect", image])  # exact pinned ref must resolve
        self.pulled.append(image)

    def _setup_network_args(self) -> list[str]:
        e = self.environment
        if not (e["setup"] and e["network"]["setup"] == "online"):
            return ["--network", "none"]
        if Path(self.runtime).name == "podman":
            if shutil.which("slirp4netns"):
                self.setup_network = "slirp4netns"
                return ["--network", "slirp4netns:allow_host_loopback=false"]
            if shutil.which("pasta"):
                self.setup_network = "pasta"
                return ["--network", "pasta:--no-map-gw"]
        outbound = self.name + "-setup"
        self.networks.append(outbound)
        self._call(["network", "create", outbound])
        self.setup_network = "bridge"
        self.warnings.append("container setup uses a bridge network; host services reachable from it are not blocked")
        return ["--network", outbound]

    def __enter__(self) -> "ContainerSession":
        e = self.environment
        try:
            self._call(["info"])
            services = [] if self.setup else e["services"]
            for image in dict.fromkeys([e["image"], *(s["image"] for s in services)]):
                self._ensure_image(image)
            network = ["--network", "none"]
            if services:
                internal = self.name + "-private"
                self.networks.append(internal)
                self._call(["network", "create", "--internal", internal])
                for s in services:
                    name = self.name + "-" + s["name"]
                    self.containers.append(name)
                    self._call(["run", "--detach", "--pull", "never", "--name", name, "--network", internal,
                                "--network-alias", s["name"], "--security-opt", "no-new-privileges", "--pids-limit", "512",
                                "--memory", "2g", *self._env_args(s["env"]), s["image"]])
                    # Bounded retries; each health command has its own wall bound.
                    for _ in range(30):
                        if self._call(["exec", name, "/bin/sh", "-c", s["healthcheck"]], 2, check=False).exit_code == 0:
                            break
                        time.sleep(0.2)
                    else:
                        raise KernelSandboxUnavailable(f"container service {s['name']} did not become healthy")
                if e["network"]["checks"] == "services":
                    network = ["--network", internal]
            if self.setup:
                network = self._setup_network_args()
            layer = [arg for src, dst in self.layer_mounts for arg in ("--mount", f"type=bind,src={src},dst={dst},readonly")]
            layer += [arg for src, dst in self.rw_mounts for arg in ("--mount", f"type=bind,src={src},dst={dst}")]
            self.containers.append(self.name)
            self._call(["run", "--detach", "--pull", "never", "--name", self.name, *network,
                        *(["--userns=keep-id"] if Path(self.runtime).name == "podman" else []),
                        "--user", f"{os.getuid()}:{os.getgid()}", "--read-only",
                        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "2048",
                        "--memory", "8g", "--cpus", "8", "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
                        "--mount", f"type=bind,src={self.work},dst=/work", *layer, "--workdir", "/work",
                        *self._env_args({"HOME": "/tmp/evoh-home", "TMPDIR": "/tmp", **environment_variables(e)}),
                        "--entrypoint", "/bin/sh", e["image"],
                        "-c", 'mkdir -p "$HOME" && while :; do sleep 3600; done'])
            if self.setup:
                for command in e["setup"]:
                    self.setup_result = self._call(["exec", "--workdir", "/work", self.name, "/bin/sh", "-c", command],
                                                   e["setup_timeout_s"], check=False)
                    if self.setup_result.exit_code or self.setup_result.timed_out:
                        raise KernelSandboxUnavailable(f"container task setup failed (exit {self.setup_result.exit_code}"
                                                       f"{', timed out' if self.setup_result.timed_out else ''})")
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def run(self, command: str, timeout_s: float, *, env: Mapping[str, str] | None = None) -> ContainerResult:
        if self.closed:
            raise KernelSandboxUnavailable("container environment is closed")
        result = self._call(["exec", "--workdir", "/work", *self._env_args(env or {}), self.name,
                             "/bin/sh", "-c", command], timeout_s, check=False)
        if result.timed_out:
            # Killing docker/podman exec alone would leave candidate descendants running.
            self.__exit__(None, None, None)
        return result

    def __exit__(self, *exc: Any) -> None:
        if self.closed:
            return
        self.closed = True
        failures = []
        for name in reversed(self.containers):
            try:
                result = self._call(["rm", "--force", "--volumes", name], check=False)
                missing = name in result.output and re.search(r"(?i)no such (?:container|network)|not found|does not exist", result.output)
                if result.exit_code and not missing:
                    failures.append(name)
            except KernelSandboxUnavailable:
                failures.append(name)
        for name in reversed(self.networks):
            try:
                result = self._call(["network", "rm", name], check=False)
                missing = name in result.output and re.search(r"(?i)no such (?:container|network)|not found|does not exist", result.output)
                if result.exit_code and not missing:
                    failures.append(name)
            except KernelSandboxUnavailable:
                failures.append(name)
        if failures:
            raise KernelSandboxUnavailable("container cleanup failed; operator must remove resources: " + ", ".join(failures))
