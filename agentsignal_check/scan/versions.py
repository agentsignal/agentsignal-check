"""Find the langgraph / openai-agents version a project pins or resolves (uv.lock > requirements*.txt >
pyproject.toml). Pure file parsing: nothing is installed, imported or resolved. openai-agents alone falls back to
the installed package when the project has no pin or lockfile; langgraph never does (board 53)."""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass

FIXED = (1, 2, 16)
VERIFIED_FROM = (1, 1, 0)
FIX_NOTE = "fixed in 1.2.16; pin >=1.2.16"
REQ_RE = re.compile(r"^\s*langgraph\s*(?:\[[^\]]*\])?\s*(?![\w.-])([^;#]*)", re.I)
OAI_REQ_RE = re.compile(r"^\s*openai[-_.]agents\s*(?:\[[^\]]*\])?\s*(?![\w.-])([^;#]*)", re.I)
OAI_WARN, OAI_FIXED = (0, 26, 1), (0, 26, 2)
CLAUSE_RE = re.compile(r"(===|==|~=|!=|>=|<=|>|<)\s*([0-9][0-9A-Za-z.*+!-]*)")


@dataclass
class LgVersion:
    status: str                 # affected | fixed | unknown
    version: str | None = None  # exact version when pinned / resolved
    spec: str | None = None     # requirement spec when only a range is known (None for a bare `langgraph`)
    source: str | None = None   # file it came from ("installed": openai-agents fallback, no project pin)
    pkg: str = "langgraph"

    @property
    def what(self):
        """'1.2.15', '>=1.0', 'unpinned' (listed with no version constraint) or 'version unknown' (not listed)."""
        return self.version or self.spec or ("unpinned" if self.source else "version unknown")

    def describe(self):
        return f"{self.pkg} {self.what}" + (f" ({os.path.basename(self.source)})" if self.source else "")


def _spec_or_unpinned(spec, path, pkg):
    """A requirement with no version constraint (`langgraph`, `langgraph = "*"`) is 'unpinned': spec None."""
    spec = (spec or "").strip()
    if spec in ("", "*"):
        return LgVersion("unknown", spec=None, source=path, pkg=pkg.name)
    return LgVersion(pkg.spec(spec), spec=spec, source=path, pkg=pkg.name)


def parse_ver(s):
    out = []
    for part in s.split(".")[:3]:
        m = re.match(r"\d+", part)
        if not m:
            break
        out.append(int(m.group()))
    while len(out) < 3:
        out.append(0)
    return tuple(out)


def classify_exact(v: str) -> str:
    t = parse_ver(v)
    if t >= FIXED:
        return "fixed"
    return "affected" if t >= VERIFIED_FROM else "unknown"     # < 1.1.0: not verified -> medium


def _bounds(spec):
    """(exact, lower, upper) from a requirement spec; upper is (tuple, inclusive). None when it has no clause."""
    clauses = CLAUSE_RE.findall(spec or "")
    if not clauses:
        return None
    lower = upper = None
    for op, v in clauses:
        if op in ("==", "===") and "*" not in v:
            return v, None, None
        t = parse_ver(v.replace(".*", ""))
        if op in (">=", ">") or (op == "==" and "*" in v) or op == "~=":
            if lower is None or t > lower:
                lower = t
        if op == "<":
            upper = (t, False) if upper is None or t < upper[0] else upper
        elif op == "<=":
            upper = (t, True) if upper is None or t < upper[0] else upper
        elif op == "~=":
            parts = [p for p in v.split(".") if p]
            if len(parts) >= 2:
                head = [int(re.match(r"\d+", p).group()) for p in parts[:-1]]
                head[-1] += 1
                ut = tuple((head + [0, 0, 0])[:3])
                upper = (ut, False) if upper is None or ut < upper[0] else upper
    return None, lower, upper


def _below(upper, t):
    """The newest release the upper bound allows is below t."""
    return upper is not None and (upper[0] < t or (upper[0] == t and not upper[1]))


def classify_spec(spec: str) -> str:
    b = _bounds(spec)
    if b is None:
        return "unknown"
    exact, lower, upper = b
    if exact:
        return classify_exact(exact)
    if lower is not None and lower >= FIXED:
        return "fixed"
    if _below(upper, FIXED):
        # the resolver picks the newest allowed release, which is below 1.2.16
        return "affected" if upper[0] > VERIFIED_FROM else "unknown"
    return "unknown"


def oai_classify_exact(v: str) -> str:
    """openai-agents#6072: <= 0.26.0 unsafe, 0.26.1 warn (fail-safe mirror case), >= 0.26.2 ok."""
    t = parse_ver(v)
    return "ok" if t >= OAI_FIXED else "warn" if t >= OAI_WARN else "unsafe"


def oai_classify_spec(spec: str) -> str:
    exact, lower, upper = _bounds(spec) or (None, None, None)
    if exact:
        return oai_classify_exact(exact)
    if lower is not None and lower >= OAI_FIXED:
        return "ok"
    if _below(upper, OAI_WARN):
        return "unsafe"
    if _below(upper, OAI_FIXED):
        return "warn"
    return "unknown"


@dataclass(frozen=True)
class _Pkg:
    name: str
    req: re.Pattern
    exact: object
    spec: object

    def matches(self, name):
        return re.sub(r"[-_.]+", "-", name.lower()) == self.name


LANGGRAPH = _Pkg("langgraph", REQ_RE, classify_exact, classify_spec)
OPENAI_AGENTS = _Pkg("openai-agents", OAI_REQ_RE, oai_classify_exact, oai_classify_spec)


def _from_uv_lock(path, pkg=None):
    pkg = pkg or LANGGRAPH
    try:
        import tomllib
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore
    try:
        data = tomllib.load(open(path, "rb"))
    except Exception:
        return None
    for p in data.get("package", []) or []:
        if pkg.matches(p.get("name", "")) and p.get("version"):
            v = p["version"]
            return LgVersion(pkg.exact(v), version=v, source=path, pkg=pkg.name)
    return None


def _from_req_lines(lines, path, pkg=None):
    pkg = pkg or LANGGRAPH
    for line in lines:
        m = pkg.req.match(line)
        if m:
            spec = m.group(1).strip()
            exact = re.fullmatch(r"===?\s*([0-9][0-9A-Za-z.+!-]*)", spec.replace(" ", ""))
            if exact:
                return LgVersion(pkg.exact(exact.group(1)), version=exact.group(1), source=path, pkg=pkg.name)
            return _spec_or_unpinned(spec, path, pkg)
    return None


def _from_requirements(path, pkg=None):
    pkg = pkg or LANGGRAPH
    try:
        return _from_req_lines(open(path, encoding="utf-8", errors="replace").read().splitlines(), path, pkg)
    except OSError:
        return None


def _from_pyproject(path, pkg=None):
    pkg = pkg or LANGGRAPH
    try:
        import tomllib
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore
    try:
        data = tomllib.load(open(path, "rb"))
    except Exception:
        return None
    proj = data.get("project", {}) or {}
    reqs = list(proj.get("dependencies", []) or [])
    for v in (proj.get("optional-dependencies", {}) or {}).values():
        reqs += list(v or [])
    for v in (data.get("dependency-groups", {}) or {}).values():
        reqs += [x for x in (v or []) if isinstance(x, str)]
    found = _from_req_lines(reqs, path, pkg)
    if found:
        return found
    poetry = ((data.get("tool", {}) or {}).get("poetry", {}) or {}).get("dependencies", {}) or {}
    for k, v in poetry.items():
        if pkg.matches(k):
            spec = v if isinstance(v, str) else (v.get("version", "") if isinstance(v, dict) else "")
            spec = spec.strip()
            if re.fullmatch(r"[0-9][0-9A-Za-z.+!-]*", spec):        # poetry bare version = exact
                return LgVersion(pkg.exact(spec), version=spec, source=path, pkg=pkg.name)
            if spec.startswith("^"):
                spec = f">={spec[1:]}"
            return _spec_or_unpinned(spec, path, pkg)
    return None


def _in_dir(d, pkg=None):
    pkg = pkg or LANGGRAPH
    p = os.path.join(d, "uv.lock")
    if os.path.isfile(p):
        r = _from_uv_lock(p, pkg)
        if r:
            return r
    for p in sorted(glob.glob(os.path.join(d, "requirements*.txt"))):
        r = _from_requirements(p, pkg)
        if r:
            return r
    p = os.path.join(d, "pyproject.toml")
    if os.path.isfile(p):
        return _from_pyproject(p, pkg)
    return None


_CACHE: dict = {}


def _project_version(file_path, pkg):
    """Nearest project file at or above the scanned file's directory (stops at the repo root / filesystem root)."""
    d = os.path.dirname(os.path.abspath(file_path))
    seen = []
    while True:
        if (pkg.name, d) in _CACHE:
            res = _CACHE[(pkg.name, d)]
            break
        seen.append(d)
        res = _in_dir(d, pkg)
        if res is not None or os.path.isdir(os.path.join(d, ".git")) or os.path.isfile(os.path.join(d, ".git")):
            res = res or LgVersion("unknown", pkg=pkg.name)
            break
        nd = os.path.dirname(d)
        if nd == d:
            res = LgVersion("unknown", pkg=pkg.name)
            break
        d = nd
    for s in seen:
        _CACHE[(pkg.name, s)] = res
    return res


def langgraph_version(file_path: str) -> LgVersion:
    """Project pin only: the langgraph installed next to the scanner is never used (board 53)."""
    return _project_version(file_path, LANGGRAPH)


def openai_agents_version(file_path: str) -> LgVersion:
    """Project pin or lockfile first (it always wins); with none, the installed openai-agents (source "installed")."""
    v = _project_version(file_path, OPENAI_AGENTS)
    if v.source:
        return v
    import importlib.metadata as md
    try:
        iv = md.version("openai-agents")
    except Exception:
        return v
    return LgVersion(oai_classify_exact(iv), version=iv, source="installed", pkg=OPENAI_AGENTS.name)


def clear_cache():
    _CACHE.clear()
