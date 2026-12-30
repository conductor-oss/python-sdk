"""Read-only tools over a cloned repository, for example 127.

clone_repo makes a shallow clone under ``.repos/`` next to this file, of a public GitHub
repository or of a git repository on this machine. The other tools work only inside a
clone made that way: they read files, search code, and list the repository's
dependencies with their known vulnerabilities from OSV (https://osv.dev): Python from
poetry.lock, Java from the runtime classpath Gradle resolves for one module. Nothing
here changes a repository. The Python scan only reads files. The Gradle scan runs
``./gradlew dependencies`` in the clone, and that runs the repository's code: its
Gradle wrapper, the Gradle version the wrapper names, and its build scripts, which are
programs. Scan a Gradle build only if you trust the repository.

The dependency scan is deterministic, so it is a tool rather than work for the model:
the model gets the facts (packages, versions, groups, advisories) and judges what they
mean for the code.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from packaging.version import InvalidVersion, Version

from conductor.ai.agents import tool

REPOS = Path(__file__).parent / ".repos"
GITHUB_URL = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
OSV_BATCH = "https://api.osv.dev/v1/querybatch"
OSV_VULN = "https://api.osv.dev/v1/vulns/"
MAX_READ_LINES = 400
MAX_SEARCH_LINES = 200
ADVISORIES_SHOWN = 6
MAX_CHAIN = 8  # dependency chains longer than this are not followed
MAX_CHAINS = 20  # chains who_requires returns at most
GRADLE_TIMEOUT_SECONDS = 1200
CLONE_TIMEOUT_SECONDS = 300
OSV_TIMEOUT_SECONDS = 60
OSV_VULN_TIMEOUT_SECONDS = 30
SEARCH_TIMEOUT_SECONDS = 60
OSV_BATCH_SIZE = 500  # packages per querybatch request
GRADLE_LINE = re.compile(r"^(?P<prefix>[| ]*)[+\\]--- (?P<coord>.+?)(?: -> (?P<resolved>[\w.\-]+))?(?P<rest>(?: \([cn*]\))*)\s*$")
STRICTLY = re.compile(r"\{strictly ([^}]+)\}")
MODULE = "(module)"  # parent of what the scanned module declares itself


def _repo_dir(repo: str) -> Path:
    """The clone named *repo*, such as ``conductor-oss__python-sdk``; it must exist."""
    path = (REPOS / repo).resolve()
    if path.parent != REPOS.resolve() or not path.is_dir():
        raise ValueError(f"no cloned repository {repo!r}; call clone_repo first")
    return path


def _inside(root: Path, relative: str) -> Path:
    path = (root / relative.lstrip("/")).resolve()
    if path != root and root not in path.parents:
        raise ValueError(f"{relative!r} is outside the repository")
    return path


def _normal(name: str) -> str:
    """PEP 503 name: lower case, runs of '-', '_' and '.' as one '-'."""
    return re.sub(r"[-_.]+", "-", name).lower()


@tool
def clone_repo(url: str) -> dict:
    """Clone a repository (shallow, read-only) and list its dependency files.

    Args:
        url: A public GitHub URL, such as "https://github.com/conductor-oss/python-sdk",
            or the absolute path of a git repository on this machine, for a private one.
    """
    url = url.strip()
    m = GITHUB_URL.match(url)
    if m:
        repo, source = f"{m.group(1)}__{m.group(2)}", f"https://github.com/{m.group(1)}/{m.group(2)}.git"
    elif url.startswith("/") and (Path(url) / ".git").exists():
        # A clean clone of what is committed there: no local changes or build output.
        repo, source = f"local__{Path(url).resolve().name}", Path(url).resolve().as_uri()
    else:
        return {"error": "url must be https://github.com/<owner>/<repo> or the path of a local git repository"}
    target = REPOS / repo
    if not target.is_dir():
        REPOS.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(
            ["git", "clone", "--depth", "1", "--quiet", source, str(target)],
            capture_output=True, text=True, timeout=CLONE_TIMEOUT_SECONDS, check=False,
        )
        if done.returncode != 0:
            return {"error": f"git clone failed: {done.stderr.strip()[:300]}"}
    names = ("poetry.lock", "uv.lock", "requirements.txt", "pyproject.toml", "setup.py", "package.json",
             "pnpm-lock.yaml", "build.gradle", "pom.xml")
    found = sorted(str(p.relative_to(target)) for n in names for p in target.rglob(n)
                   if ".git" not in p.parts and "node_modules" not in p.parts)
    return {"repo": repo, "dependency_files": found[:50]}


# ── dependencies ─────────────────────────────────────────────────────


def _poetry(root: Path) -> Tuple[Dict[str, dict], Dict[str, List[str]]]:
    """Packages from poetry.lock (name -> version, groups, optional) and its dependency graph."""
    lock = tomllib.load(open(root / "poetry.lock", "rb"))
    packages, graph = {}, {}
    for p in lock.get("package", []):
        name = _normal(p["name"])
        packages[name] = {"name": p["name"], "version": p["version"],
                          "groups": p.get("groups", ["main"]), "optional": bool(p.get("optional"))}
        graph[name] = [_normal(d) for d in (p.get("dependencies") or {})]
    return packages, graph


def _direct(root: Path) -> Dict[str, str]:
    """Direct dependencies declared in pyproject.toml, with where: main, an extra, or a group."""
    data = tomllib.load(open(root / "pyproject.toml", "rb"))
    out: Dict[str, str] = {}
    poetry = data.get("tool", {}).get("poetry", {})
    for name, spec in (poetry.get("dependencies") or {}).items():
        if name != "python":
            out[_normal(name)] = "optional (extras)" if isinstance(spec, dict) and spec.get("optional") else "main"
    for group, body in (poetry.get("group") or {}).items():
        for name in body.get("dependencies") or {}:
            out.setdefault(_normal(name), f"group {group}")
    for dep in data.get("project", {}).get("dependencies", []) or []:
        out.setdefault(_normal(re.split(r"[\s\[<>=!~;]", dep, maxsplit=1)[0]), "main")
    for extra, deps in (data.get("project", {}).get("optional-dependencies") or {}).items():
        for dep in deps:
            out.setdefault(_normal(re.split(r"[\s\[<>=!~;]", dep, maxsplit=1)[0]), f"extra {extra}")
    return out


@lru_cache(maxsize=1024)
def _advisory(vuln_id: str) -> dict:
    data = json.load(urllib.request.urlopen(OSV_VULN + vuln_id, timeout=OSV_VULN_TIMEOUT_SECONDS))
    severity = (data.get("database_specific") or {}).get("severity") or ""
    return {"id": vuln_id, "aliases": [a for a in data.get("aliases", []) if a.startswith("CVE-")],
            "summary": (data.get("summary") or data.get("details") or "")[:160],
            "severity": severity, "affected": data.get("affected", [])}


def _version_key(v: str):
    try:
        return (0, Version(v))
    except InvalidVersion:
        return (1, v)


def _fixed_in(advisory: dict, name: str) -> List[str]:
    """Versions that fix *advisory* for package *name*; GIT ranges give commits, not versions."""
    fixed = []
    for affected in advisory["affected"]:
        if _normal((affected.get("package") or {}).get("name", "")) != _normal(name):
            continue
        for r in affected.get("ranges", []):
            if r.get("type") in ("ECOSYSTEM", "SEMVER"):
                fixed += [e["fixed"] for e in r.get("events", []) if "fixed" in e]
    return sorted(set(fixed), key=_version_key)


def _gradle_modules(root: Path) -> List[str]:
    settings = root / "settings.gradle"
    if not settings.exists():
        return []
    text = settings.read_text()
    return re.findall(r"include\s*\(?\s*['\"]([^'\"]+)['\"]", text)


def _gradle_tree(root: Path, repo: str, module: str) -> Tuple[Dict[str, dict], Dict[str, List[str]]]:
    """The runtime classpath Gradle resolves for *module*: artifacts and who pulls each in."""
    return _parse_gradle_tree(_gradle_report(root, repo, module))


def _gradle_report(root: Path, repo: str, module: str) -> str:
    """Gradle's ``dependencies`` report of *module*'s runtime classpath.

    Runs once per clone and module; the report is kept next to the clone.
    """
    report = REPOS / f"{repo}{module.replace(':', '_')}.runtimeClasspath.txt"
    if report.exists():
        return report.read_text()
    env = dict(os.environ)
    if "JAVA_HOME" not in env:
        java_home = _macos_java_home()
        if java_home:
            env["JAVA_HOME"] = java_home
    done = subprocess.run(
        ["./gradlew", "-q", f"{module}:dependencies", "--configuration", "runtimeClasspath"],
        cwd=root, capture_output=True, text=True, timeout=GRADLE_TIMEOUT_SECONDS, check=False, env=env,
    )
    if done.returncode != 0:
        raise RuntimeError(f"gradle failed: {(done.stderr or done.stdout).strip()[-500:]}")
    report.write_text(done.stdout)
    return done.stdout


def _parse_gradle_tree(text: str) -> Tuple[Dict[str, dict], Dict[str, List[str]]]:
    """Packages (name, version, declared directly or not) and, for each, who pulls it in."""
    packages: Dict[str, dict] = {}
    parents: Dict[str, List[str]] = {}
    stack: List[str] = []
    for line in text.splitlines():
        m = GRADLE_LINE.match(line)
        if not m:
            continue
        depth = len(m.group("prefix")) // 5
        coord, rest = STRICTLY.sub(r"\1", m.group("coord")), m.group("rest")
        if coord.startswith("project "):
            name = coord
        else:
            parts = coord.split(":")
            if len(parts) < len("group:artifact:version".split(":")) and not m.group("resolved"):
                # A platform or constraint without a version: nothing to look up.
                continue
            name = ":".join(parts[:2])
            version = m.group("resolved") or parts[2]
            if "(c)" not in rest and "(n)" not in rest:
                packages.setdefault(name, {"name": name, "version": version, "direct": depth == 0})
                packages[name]["direct"] = packages[name]["direct"] or depth == 0
        del stack[depth:]
        pulled_by = parents.setdefault(name, [])
        parent = stack[-1] if stack else MODULE
        if parent not in pulled_by:
            pulled_by.append(parent)
        stack.append(name)
    return packages, parents


def _macos_java_home() -> Optional[str]:
    """A JDK 25 or newer from macOS's java_home, or None where there is no such tool."""
    try:
        found = subprocess.run(
            ["/usr/libexec/java_home", "-v", "25+"], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return found.stdout.strip() if found.returncode == 0 else None


def _query_osv(items: List[Tuple[str, str]], ecosystem: str) -> Dict[Tuple[str, str], List[str]]:
    hits: Dict[Tuple[str, str], List[str]] = {}
    for i in range(0, len(items), OSV_BATCH_SIZE):
        chunk = items[i:i + OSV_BATCH_SIZE]
        body = json.dumps({"queries": [{"package": {"name": n, "ecosystem": ecosystem}, "version": v}
                                       for n, v in chunk]}).encode()
        req = urllib.request.Request(OSV_BATCH, data=body, headers={"Content-Type": "application/json"})
        for item, r in zip(chunk, json.load(urllib.request.urlopen(req, timeout=OSV_TIMEOUT_SECONDS))["results"]):
            if r.get("vulns"):
                hits[item] = [v["id"] for v in r["vulns"]]
    return hits


def _advisory_rows(hits: Dict[Tuple[str, str], List[str]], match_name) -> List[dict]:
    ids = sorted({i for v in hits.values() for i in v})
    with ThreadPoolExecutor(max_workers=8) as pool:
        details = dict(zip(ids, pool.map(_advisory, ids)))
    rows = []
    for (name, version), vuln_ids in sorted(hits.items(), key=lambda kv: -len(kv[1])):
        advisories = [details[i] for i in vuln_ids]
        fixes = sorted({f for a in advisories for f in _fixed_in(a, match_name(name))}, key=_version_key)
        rows.append({"name": name, "version": version, "advisory_count": len(advisories),
                     "fixed_versions": fixes[-5:],
                     "advisories": [{k: a[k] for k in ("id", "aliases", "severity", "summary")}
                                    | {"fixed_in": _fixed_in(a, match_name(name))} for a in advisories[:ADVISORIES_SHOWN]]})
    return rows


def _scan_gradle(root: Path, repo: str, module: Optional[str]) -> dict:
    if not module:
        return {"error": "a Gradle build: pass module, the Gradle path of the module to scan, such as "
                         "':server'. Projects renamed in settings.gradle use the new name.",
                "modules_in_settings_gradle": _gradle_modules(root)}
    packages, _ = _gradle_tree(root, repo, module)
    hits = _query_osv(sorted((p["name"], p["version"]) for p in packages.values()), "Maven")
    rows = _advisory_rows(hits, lambda n: n)
    for row in rows:
        row["scope"] = f"runtime classpath of {module}"
        row["declared_by_module"] = "direct" if packages[row["name"]]["direct"] else "no (transitive)"
    return {"repo": repo, "module": module, "packages_scanned": len(packages), "vulnerable_packages": len(rows),
            "vulnerable": rows,
            "note": f"Each package shows at most {ADVISORIES_SHOWN} advisories; read the rest at {OSV_VULN}<id>. "
                    "Everything here is on the runtime classpath; whether it is used depends on configuration."}


@tool
def scan_dependencies(repo: str, module: Optional[str] = None) -> dict:
    """List the repository's packages that have known vulnerabilities, from OSV.

    Python: reads poetry.lock and pyproject.toml. For each vulnerable package it gives
    the version, the dependency groups it is in (main or dev), whether it is optional
    (installed only with an extra), whether pyproject.toml declares it directly, and
    its advisories with the versions that fix them.

    Java (Gradle): resolves the runtime classpath of *module*, the module that is
    deployed, such as a server. The first call can take minutes; later calls reuse it.

    Args:
        repo: The repository name clone_repo returned.
        module: For a Gradle build, the Gradle path of the module to scan, such as ":server".
    """
    root = _repo_dir(repo)
    if not (root / "poetry.lock").exists():
        if (root / "settings.gradle").exists() or (root / "build.gradle").exists():
            try:
                return _scan_gradle(root, repo, module)
            except (RuntimeError, subprocess.TimeoutExpired) as e:
                return {"error": str(e)}
        return {"error": "supported: poetry.lock (Python) and Gradle (Java)"}
    packages, _ = _poetry(root)
    direct = _direct(root)
    # Look packages up by the name poetry.lock spells; rows come back under that name.
    by_spelling = {p["name"]: n for n, p in packages.items()}
    hits = _query_osv(sorted((p["name"], p["version"]) for p in packages.values()), "PyPI")
    vulnerable = []
    for row in _advisory_rows(hits, lambda name: name):
        n = by_spelling[row["name"]]
        vulnerable.append({
            **{k: packages[n][k] for k in ("name", "version", "groups", "optional")},
            "declared_in_pyproject": direct.get(n, "no (transitive)"),
            **{k: row[k] for k in ("advisory_count", "fixed_versions", "advisories")},
        })
    return {"repo": repo, "packages_scanned": len(packages), "vulnerable_packages": len(vulnerable),
            "vulnerable": vulnerable,
            "note": f"Each package shows at most {ADVISORIES_SHOWN} advisories; read the rest at {OSV_VULN}<id>."}


def _gradle_chains(root: Path, repo: str, module: str, package: str) -> dict:
    packages, parents = _gradle_tree(root, repo, module)
    if package not in packages:
        return {"package": package, "chains": f"not on the runtime classpath of {module}"}
    chains, queue = [], deque([[package]])
    while queue and len(chains) < MAX_CHAINS:
        path = queue.popleft()
        above = [p for p in parents.get(path[-1], []) if p not in path]
        if MODULE in above or not above or len(path) >= MAX_CHAIN:
            chains.append(" <- ".join([*path, module]))
        queue.extend([*path, p] for p in above if p != MODULE)
    return {"package": package, "chains": chains}


@tool
def who_requires(repo: str, package: str, module: Optional[str] = None) -> dict:
    """Show which dependencies pull a package in.

    Python: from poetry.lock's dependency graph, the chains from packages declared in
    pyproject.toml down to *package*. Java (Gradle): the chains from *module* down to
    *package*, a "group:artifact" such as "io.netty:netty-codec-http", including the
    project modules it comes through.

    Args:
        repo: The repository name clone_repo returned.
        package: The package name.
        module: For a Gradle build, the module scan_dependencies scanned.
    """
    root = _repo_dir(repo)
    if not (root / "poetry.lock").exists():
        if not module:
            return {"error": "a Gradle build: pass the module scan_dependencies scanned"}
        try:
            return _gradle_chains(root, repo, module, package)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            return {"error": str(e)}
    _, graph = _poetry(root)
    direct = _direct(root)
    target = _normal(package)
    parents: Dict[str, List[str]] = {}
    for name, deps in graph.items():
        for d in deps:
            parents.setdefault(d, []).append(name)
    chains, queue, seen = [], deque([[target]]), {target}
    while queue and len(chains) < MAX_CHAINS:
        path = queue.popleft()
        if path[-1] in direct:
            chains.append({"via": " <- ".join(path), "declared_as": direct[path[-1]]})
        for p in parents.get(path[-1], []):
            if p not in seen and len(path) < MAX_CHAIN:
                seen.add(p)
                queue.append([*path, p])
    return {"package": package, "chains": chains or "not reached from any package declared in pyproject.toml"}


# ── code ─────────────────────────────────────────────────────────────


@tool
def read_repo_file(repo: str, path: str, offset: int = 0, limit: int = 200) -> dict:
    """Read lines of a file in a cloned repository.

    Args:
        repo: The repository name clone_repo returned.
        path: The file path inside the repository, such as "src/conductor/client/http/rest.py".
        offset: First line to return, counting from 0.
        limit: Maximum number of lines, at most 400.
    """
    try:
        file = _inside(_repo_dir(repo), path)
    except ValueError as e:
        return {"error": str(e)}
    if not file.is_file():
        return {"error": f"no file {path}"}
    lines = file.read_text(errors="replace").splitlines()
    chunk = lines[max(0, offset): max(0, offset) + min(max(1, limit), MAX_READ_LINES)]
    return {"path": path, "total_lines": len(lines), "offset": offset, "content": "\n".join(chunk)}


@tool
def search_repo(repo: str, pattern: str, glob: Optional[str] = None) -> dict:
    """Search a cloned repository's files with a regular expression (ripgrep).

    Args:
        repo: The repository name clone_repo returned.
        pattern: A regular expression, such as "import orjson|orjson\\." .
        glob: Optional file filter, such as "*.py".
    """
    try:
        root = _repo_dir(repo)
    except ValueError as e:
        return {"error": str(e)}
    cmd = ["rg", "--line-number", "--no-heading", "--max-columns", "300", "-e", pattern]
    if glob:
        cmd += ["--glob", glob]
    done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=SEARCH_TIMEOUT_SECONDS, check=False)
    lines = done.stdout.splitlines()
    return {"pattern": pattern, "matches": len(lines), "lines": lines[:MAX_SEARCH_LINES],
            "truncated": len(lines) > MAX_SEARCH_LINES}
