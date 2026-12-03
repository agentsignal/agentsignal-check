"""AS205 (openai-agents#6072, PR 6293): sticky always_approve / always_reject mixed with a per-call approve / reject.
Verdict follows the project's pinned or installed openai-agents: <= 0.26.0 UNSAFE (high), 0.26.1 WARN (medium),
>= 0.26.2 OK + INFO (never fail the scan). Counts are Tester's (Dec 2 2026, N=30, ScriptedModel, no network)."""
import importlib.metadata as md
import json
import os
import re
import shutil

import pytest

from agentsignal_check import cli
from agentsignal_check.scan import core, versions
from agentsignal_check.scan import openai_agents as oai

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures")
V = os.path.join(FX, "scan", "versioned")
RTS = os.path.join(V, "oai_reject_then_sticky.py")
ATSR = os.path.join(V, "oai_approve_then_sticky_reject.py")
SCENARIOS = {"reject_then_sticky": RTS, "approve_then_sticky_reject": ATSR}
VERDICT = {"high": "UNSAFE", "medium": "WARN", "ok": "OK", "info": "INFO"}
UV_LOCK = 'version = 1\n[[package]]\nname = "openai-agents"\nversion = "{v}"\n[[package]]\nname = "openai"\nversion = "9.9.9"\n'
PYPROJECT = '[project]\nname="x"\ndependencies=["openai-agents{s}"]\n'


def installed(monkeypatch, v):
    """Fake importlib.metadata.version("openai-agents"): a version string, or None for not installed."""
    real = md.version

    def fake(name):
        if name == "openai-agents":
            if v is None:
                raise md.PackageNotFoundError(name)
            return v
        return real(name)
    monkeypatch.setattr(md, "version", fake)


def repo(tmp_path, srcs, files=None):
    (tmp_path / ".git").mkdir(exist_ok=True)
    for src in srcs:
        shutil.copy(src, tmp_path / os.path.basename(src))
    for name, body in (files or {}).items():
        (tmp_path / name).write_text(body)
    return str(tmp_path)


def as205(r):
    out = [(f.severity, f.message) for f in r["_findings"] if f.rule == "AS205"]
    for sev, msg in out:
        print(f"AS205 {VERDICT[sev]} ({sev}): {msg}")
    return out


UNSAFE = [("high", oai.UNSAFE_MSG)]
WARN = [("medium", oai.WARN_MSG)]
OK_INFO = [("ok", oai.OK_MSG), ("info", oai.INFO_MSG)]


@pytest.mark.parametrize("scen", sorted(SCENARIOS))
@pytest.mark.parametrize("files,expected,verdict", [
    ({"requirements.txt": "openai-agents==0.24.0\n"}, UNSAFE, "UNSAFE"),
    ({"requirements.txt": "openai-agents==0.26.0\n"}, UNSAFE, "UNSAFE"),
    ({"uv.lock": UV_LOCK.format(v="0.26.0")}, UNSAFE, "UNSAFE"),
    ({"pyproject.toml": PYPROJECT.format(s="==0.26.0")}, UNSAFE, "UNSAFE"),
    ({"uv.lock": UV_LOCK.format(v="0.26.0"), "requirements.txt": "openai-agents==0.26.2\n"}, UNSAFE, "UNSAFE"),  # lock wins
    ({"requirements.txt": "openai-agents==0.26.1\n"}, WARN, "WARN"),
    ({"uv.lock": UV_LOCK.format(v="0.26.1")}, WARN, "WARN"),
    ({"requirements.txt": "openai-agents==0.26.2\n"}, OK_INFO, "OK+INFO"),
    ({"uv.lock": UV_LOCK.format(v="0.26.2")}, OK_INFO, "OK+INFO"),
    ({"pyproject.toml": PYPROJECT.format(s=">=0.26.2")}, OK_INFO, "OK+INFO"),
    ({"requirements.txt": "openai_agents[viz]==0.27.0\n"}, OK_INFO, "OK+INFO"),
], ids=lambda x: x if isinstance(x, str) else None)
def test_pinned_verdicts(tmp_path, monkeypatch, scen, files, expected, verdict):
    installed(monkeypatch, "0.26.2" if expected == UNSAFE else "0.24.0")    # a pin always beats the install
    r = core.scan(repo(tmp_path, [SCENARIOS[scen]], files))
    assert as205(r) == expected, verdict
    assert {f.line for f in r["_findings"] if f.rule == "AS205"} == {26}


def _cli(capsys, path, *flags):
    before = capsys.readouterr().out
    code = cli.main(["check", "--scan", path, *flags])
    out = capsys.readouterr().out
    print(before, end="")
    return code, out


def test_unsafe_0_26_0_exit_1_terminal_and_json(tmp_path, monkeypatch, capsys):
    installed(monkeypatch, "0.26.2")
    p = repo(tmp_path, [RTS], {"requirements.txt": "openai-agents==0.26.0\n"})
    code, out = _cli(capsys, p)
    print(out)
    assert code == 1
    head = out.splitlines()[0]
    assert head.endswith("detected: openai-agents 0.26.0 (requirements.txt)") and "0.26.2" not in head, head
    assert re.search(r"UNSAFE: rejected call runs after always_approve +AS205 high\n", out)
    assert "1 place hits a known openai-agents bug for your version:" in out
    assert oai.UNSAFE_MSG not in out        # full message is in --json
    assert core.OAI_VERSION_NOTE in out and core.VERSION_NOTE not in out and "langgraph" not in out
    code, out = _cli(capsys, p, "--json")
    d = json.loads(out)["scan"]
    assert code == 1
    assert d["frameworks"]["openai-agents"] == {"files": 1, "version": "0.26.0", "spec": None, "source": "requirements.txt"}
    f = [x for x in d["findings"] if x["rule"] == "AS205"]
    assert [(x["severity"], x["confidence"], x["message"]) for x in f] == [("high", "high", oai.UNSAFE_MSG)]
    print("json:", f[0]["message"])


@pytest.mark.parametrize("scen", sorted(SCENARIOS))
def test_warn_0_26_1_exit_0_strict_1(tmp_path, monkeypatch, capsys, scen):
    installed(monkeypatch, "0.24.0")
    p = repo(tmp_path, [SCENARIOS[scen]], {"requirements.txt": "openai-agents==0.26.1\n"})
    code, out = _cli(capsys, p)
    print(out)
    assert code == 0
    assert re.search(r"WARN: always_reject drops earlier approve \(fail-safe\) +AS205 medium\n", out)
    assert "1 place may hit a known openai-agents bug:" in out
    assert core.OAI_VERSION_NOTE in out and core.VERSION_NOTE not in out
    assert _cli(capsys, p, "--strict")[0] == 1
    code, out = _cli(capsys, p, "--json")
    assert code == 0
    assert [x["message"] for x in json.loads(out)["scan"]["findings"] if x["rule"] == "AS205"] == [oai.WARN_MSG]


@pytest.mark.parametrize("scen", sorted(SCENARIOS))
def test_ok_info_0_26_2_exit_0_even_strict(tmp_path, monkeypatch, capsys, scen):
    installed(monkeypatch, "0.24.0")
    p = repo(tmp_path, [SCENARIOS[scen]], {"requirements.txt": "openai-agents==0.26.2\n"})
    for flags in ([], ["--strict"], ["--json"], ["--json", "--strict"], ["--verbose"]):
        code, out = _cli(capsys, p, *flags)
        print(out)
        assert code == 0, flags
    code, out = _cli(capsys, p, "--json")
    d = json.loads(out)["scan"]
    f = [(x["severity"], x["confidence"], x["message"]) for x in d["findings"] if x["rule"] == "AS205"]
    assert f == [("ok", "ok", oai.OK_MSG), ("info", "info", oai.INFO_MSG)]
    assert d["summary"] == core.CLEAN_LINE and d["fix_url"] is None
    _, out = _cli(capsys, p)
    assert "AS205" not in out and "1 OK/INFO note" not in out and "2 OK/INFO notes hidden (use --verbose or --json)." in out
    _, out = _cli(capsys, p, "--verbose")
    assert re.search(r"OK: per-call decisions preserved \(0\.26\.2\+\) +AS205 ok\n", out)
    assert re.search(r"INFO: RunState schema 1\.26; 0\.26\.1 can't load it +AS205 info\n", out)
    assert "1 place uses sticky approvals; your openai-agents version has the #6072 fix:" in out
    assert core.OAI_VERSION_NOTE not in out and "hits a known" not in out


def test_both_scenarios_scanned(tmp_path, monkeypatch):
    installed(monkeypatch, None)
    r = core.scan(repo(tmp_path, [RTS, ATSR], {"requirements.txt": "openai-agents==0.26.0\n"}))
    got = sorted((os.path.basename(f.file), f.severity) for f in r["_findings"] if f.rule == "AS205")
    as205(r)
    assert got == [("oai_approve_then_sticky_reject.py", "high"), ("oai_reject_then_sticky.py", "high")]
    assert r["frameworks"]["openai-agents"]["files"] == 2


@pytest.mark.parametrize("ver,expected", [("0.26.0", UNSAFE), ("0.26.1", WARN), ("0.26.2", OK_INFO), ("0.24.0", UNSAFE)])
@pytest.mark.parametrize("scen", sorted(SCENARIOS))
def test_installed_fallback(tmp_path, monkeypatch, capsys, scen, ver, expected):
    installed(monkeypatch, ver)
    p = repo(tmp_path, [SCENARIOS[scen]])
    r = core.scan(p)
    assert as205(r) == expected
    assert core.public(r)["frameworks"]["openai-agents"] == {"files": 1, "version": ver, "spec": None, "source": "installed"}
    head = core.render_text(r).splitlines()[0]
    assert head.endswith(f"detected: openai-agents {ver} (installed)"), head
    assert _cli(capsys, p)[0] == (1 if expected == UNSAFE else 0)


def test_pin_wins_over_installed(tmp_path, monkeypatch):
    installed(monkeypatch, "0.26.2")
    r = core.scan(repo(tmp_path, [RTS], {"requirements.txt": "openai-agents==0.26.0\n"}))
    assert as205(r) == UNSAFE
    head = core.render_text(r).splitlines()[0]
    assert head.endswith("detected: openai-agents 0.26.0 (requirements.txt)") and "(installed)" not in head
    assert core.public(r)["frameworks"]["openai-agents"]["source"] == "requirements.txt"


def _assert_unknown(found):
    assert len(found) == 1
    sev, msg = found[0]
    msg = msg.split(")", 1)[1]       # after "(<spec> in <file>)": no measured counts or versions
    assert sev == "medium"
    assert found[0][1].startswith("WARN: openai-agents version unknown (") and "openai-agents>=0.26.2" in msg
    assert msg not in (oai.UNSAFE_MSG, oai.WARN_MSG, oai.OK_MSG, oai.INFO_MSG)
    for s in ("/30", "5/5", "Reproduced", "0.26.0", "0.26.1", "0.24.0", "schema"):
        assert s not in msg, s


@pytest.mark.parametrize("files,what", [
    ({"requirements.txt": "openai-agents>=0.24\n"}, ">=0.24 in requirements.txt"),
    ({"requirements.txt": "openai-agents==0.26.*\n"}, "==0.26.* in requirements.txt"),
    ({"requirements.txt": "openai-agents\n"}, "unpinned in requirements.txt"),
    ({"pyproject.toml": PYPROJECT.format(s="~=0.26.0")}, "~=0.26.0 in pyproject.toml"),
])
def test_unknown_open_range_never_uses_install(tmp_path, monkeypatch, capsys, files, what):
    installed(monkeypatch, "0.26.0")
    p = repo(tmp_path, [RTS], files)
    r = core.scan(p)
    found = as205(r)
    _assert_unknown(found)
    assert f"({what})" in found[0][1]
    assert core.public(r)["frameworks"]["openai-agents"]["source"] != "installed"
    out = core.render_text(r)
    assert "may hit a known openai-agents bug" in out and core.OAI_VERSION_NOTE in out
    assert _cli(capsys, p)[0] == 0 and _cli(capsys, p, "--strict")[0] == 1


def test_unknown_no_pin_not_installed(tmp_path, monkeypatch):
    installed(monkeypatch, None)
    r = core.scan(repo(tmp_path, [ATSR]))
    found = as205(r)
    _assert_unknown(found)
    assert "(no pin found)" in found[0][1]
    assert core.public(r)["frameworks"]["openai-agents"] == {"files": 1, "version": None, "spec": None, "source": None}
    assert core.render_text(r).splitlines()[0].endswith("detected: openai-agents version unknown (no pin found)")


HEAD = "from agents import Agent, RunState\n\n\ndef decide(state, a, b):\n"


@pytest.mark.parametrize("body,hit", [
    ("    state.approve(a, always_approve=True)\n", False),                                     # sticky alone
    ("    state.approve(a)\n    state.approve(b)\n", False),                                    # two per-call
    ("    state.reject(a)\n    state.approve(b, always_approve=False)\n", False),               # sticky=False
    ("    state.reject(a, always_reject=True)\n    state.approve(b, always_approve=True)\n", False),
    ("    approve(a)\n    state.approve(b, always_approve=True)\n", False),                     # bare function
    ("    state.reject(a)\n    state.approve(b, always_approve=True)\n", True),
    ("    state.approve(b, always_approve=True)\n    state.reject(a)\n", True),
    ("    ctx.approve_tool(a)\n    ctx.reject_tool(b, always_reject=True)\n", True),
    ("    state.approve(b, always_approve=flag)\n    state.reject(a)\n", True),
])
def test_pattern(tmp_path, monkeypatch, body, hit):
    installed(monkeypatch, "0.26.0")
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.py").write_text(HEAD + body)
    assert bool(as205(core.scan(str(tmp_path)))) == hit


def test_same_module_different_functions(tmp_path, monkeypatch):
    installed(monkeypatch, "0.26.0")
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.py").write_text(HEAD + "    state.reject(a)\n\n\ndef later(state, b):\n"
                                   "    state.approve(b, always_approve=True)\n")
    assert as205(core.scan(str(tmp_path))) == UNSAFE


def test_ignore_as205(tmp_path, monkeypatch):
    installed(monkeypatch, "0.26.0")
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.py").write_text(HEAD + "    state.reject(a)\n"
                                   "    state.approve(b, always_approve=True)  # agentsignal: ignore[AS205]\n")
    r = core.scan(str(tmp_path))
    assert not as205(r) and r["suppressed"] == 1
    (tmp_path / "a.py").write_text(HEAD + "    state.reject(a)\n"
                                   "    state.approve(b, always_approve=True)  # agentsignal: ignore[AS204]\n")
    assert as205(core.scan(str(tmp_path))) == UNSAFE
    assert not as205(core.scan(str(tmp_path), ignore_rules=["AS205"]))


def test_new_strings_have_no_dollar_or_price():
    strings = [oai.UNSAFE_MSG, oai.WARN_MSG, oai.OK_MSG, oai.INFO_MSG, oai.UNKNOWN_MSG, core.OAI_VERSION_NOTE,
               *core.OAI_OK_HEADING,
               *(short for rows in oai.AS205.values() for _, _, short in rows), *core.GROUPS[-1][1]]
    for s in strings:
        assert "$" not in s and "price" not in s.lower(), s
    for name in (RTS, ATSR):
        src = open(name).read()
        assert "$" not in src and "price" not in src.lower() and "charge" not in src.lower()
    assert "PR 6293" in oai.OK_MSG and "#6293" not in oai.OK_MSG


@pytest.mark.parametrize("v,status", [
    ("0.24.0", "unsafe"), ("0.26.0", "unsafe"), ("0.25.9", "unsafe"), ("0.26.1", "warn"), ("0.26.2", "ok"),
    ("0.27.0", "ok"), ("1.0.0", "ok"),
])
def test_oai_classify_exact(v, status):
    assert versions.oai_classify_exact(v) == status


@pytest.mark.parametrize("spec,status", [
    ("==0.26.0", "unsafe"), ("==0.26.1", "warn"), ("==0.26.2", "ok"), (">=0.26.2", "ok"), (">=0.24", "unknown"),
    ("==0.26.*", "unknown"), ("~=0.26.0", "unknown"), ("<0.26.1", "unsafe"), ("<=0.26.0", "unsafe"),
    (">=0.24,<0.26.2", "warn"), ("<=0.26.1", "warn"), ("", "unknown"),
])
def test_oai_classify_spec(spec, status):
    assert versions.oai_classify_spec(spec) == status


def test_langgraph_lookup_unchanged_by_openai_agents_pin(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "requirements.txt").write_text("openai-agents==0.26.0\n")
    v = versions.langgraph_version(str(tmp_path / "g.py"))
    assert (v.status, v.version, v.source) == ("unknown", None, None)


@pytest.mark.parametrize("path", [os.path.join(FX, "scan", "corpus"), os.path.join(FX, "oai_naive.py"),
                                  os.path.join(FX, "oai_idem.py"), os.path.join(FX, "oai_async_naive.py"),
                                  os.path.join(FX, "oai_async_ledger.py")])
def test_precision_no_as205(path):
    assert not as205(core.scan(os.path.relpath(path)))
