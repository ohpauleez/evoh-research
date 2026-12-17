"""Host JDK discovery; importing this module never runs Java or requires an installation."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Sequence


def _release_major(home: Path) -> int | None:
    try:
        text = (home / 'release').read_text()
    except OSError:
        return None
    match = re.search(r'''(?m)^JAVA_VERSION=["']?(?:1\.)?(\d+)''', text)
    return int(match.group(1)) if match else None


def validate_jdk(home: Path, major: int | None = None) -> Path:
    """Validate at use: require java/javac, and the requested major if specified."""
    home = Path(home).expanduser().resolve()
    if not all((home / 'bin' / name).is_file() and os.access(home / 'bin' / name, os.X_OK) for name in ('java', 'javac')):
        raise RuntimeError(f'JDK missing under {home}; set JAVA_HOME or the version-specific JDK override')
    actual = _release_major(home)
    if major is not None and actual is None:
        try:
            result = subprocess.run([str(home / 'bin/java'), '-version'], capture_output=True, text=True, timeout=10, check=True)
            match = re.search(r'''\b(?:openjdk|java)\s+(?:version\s+)?["']?(?:1\.)?(\d+)''', result.stdout + result.stderr)
            actual = int(match.group(1)) if match else None
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f'cannot determine JDK major under {home}') from exc
    if major is not None and actual != major:
        raise RuntimeError(f'required JDK {major}, found {actual if actual is not None else "unknown"} under {home}')
    return home


def jdk_home(major: int | None = None, *, home: Path | None = None,
             env_vars: Sequence[str] = ('EVOH_JAVA21_HOME', 'JAVA_HOME'), required: bool = False) -> Path:
    """Explicit home, named environment overrides, then PATH-derived JDKs (and adjacent installations).

    Discovery reads release metadata, never executes tools at import. With required=False, an
    unavailable JDK has the documented configured-not-installed location ~/.local/share/evoh/jdks/<major>
    (or current). Explicit invalid overrides are not silently replaced. required=True validates
    tools/major and fails clearly; only that mode may probe a JDK without release metadata.
    """
    selected = home if home is not None else next((os.environ[v] for v in env_vars if os.environ.get(v)), None)
    if selected is not None:
        path = Path(selected).expanduser().resolve()
        return validate_jdk(path, major) if required else path
    names = ([f'javac-{major}', f'javac{major}'] if major is not None else []) + ['javac', 'java']
    candidates = list(dict.fromkeys(Path(found).resolve().parent.parent for name in names if (found := shutil.which(name))))
    fallback = Path.home() / '.local/share/evoh/jdks' / (str(major) if major is not None else 'current')
    candidates.append(fallback)
    for path in list(candidates):
        candidates.extend(p.parent for p in sorted(path.parent.glob('*/release')))
    for path in dict.fromkeys(candidates):
        if not all((path / 'bin' / name).is_file() for name in ('java', 'javac')):
            continue
        if major is None or _release_major(path) == major:
            return validate_jdk(path, major) if required else path.resolve()
        if required and _release_major(path) is None:
            try:
                return validate_jdk(path, major)
            except RuntimeError:
                continue
    if required:
        raise RuntimeError(f'JDK {major if major is not None else "installation"} not found; set {" or ".join(env_vars) or "an explicit JDK home"}')
    return fallback


def java_tool(name: str, *, home: Path | None = None, env_vars: Sequence[str] = ('EVOH_JAVA21_HOME', 'JAVA_HOME')) -> Path:
    """Find one executable; explicit JDK overrides win over PATH. No subprocess is started."""
    selected = home if home is not None else next((os.environ[v] for v in env_vars if os.environ.get(v)), None)
    if selected is not None:
        path = Path(selected).expanduser() / 'bin' / name
    else:
        found = shutil.which(name)
        path = Path(found) if found else jdk_home(env_vars=env_vars) / 'bin' / name
    if not path.is_file() or not os.access(path, os.X_OK):
        raise FileNotFoundError(f'{name} not found; set JAVA_HOME or put {name} on PATH')
    return path.resolve()
