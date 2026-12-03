"""OpenAI Agents SDK rules AS201-AS205 (pure ``ast``). AS205 is version-aware (openai-agents#6072)."""
from __future__ import annotations

import ast
import os

from .effects import dotted, last_name
from .rules_common import (func_evidence, effect_evidence, effects_in, is_handler, has_dedupe_before, finding,
                           is_function_tool, pos)

FW = "openai-agents"
UNSAFE_MSG = ("UNSAFE: a rejected tool call can run after a later sticky always_approve of the same tool. Reproduced on "
              "openai-agents 0.26.0 and 0.24.0 (reject_then_sticky, in-process, c1 ran 5/5). openai-agents#6072.")
WARN_MSG = ("WARN: fail-safe. Approving c1 and then always_reject on c2 loses c1's approval, so c1 does not run. On 0.26.1, "
            "approve_then_sticky_reject was c1 0/30 and c2 0/30 (in-process and serialized). reject_then_sticky did not "
            "reproduce (c1 0/30, c2 30/30). openai-agents#6072.")
OK_MSG = ("OK: per-call decisions are preserved. On 0.26.2, reject_then_sticky was c1 0/30 and c2 30/30; "
          "approve_then_sticky_reject was c1 30/30 and c2 0/30 (in-process and serialized). openai-agents#6072. "
          "Fixed in PR 6293 (f59a0893), released in 0.26.2.")
INFO_MSG = ("INFO: RunState is saved as schema 1.26, including exact_only with no sticky flag. openai-agents 0.26.1 cannot "
            "load it (UserError: Run state schema version is not supported, 150/150 from_string failures across five "
            "scenarios). Rolling back from 0.26.2 to 0.26.1 strands pending-approval snapshots. Upgrading 0.26.1 to "
            "0.26.2 loads and resumes (30/30).")
UNKNOWN_MSG = ("WARN: openai-agents version unknown ({what}). Sticky approvals (always_approve / always_reject) mixed "
               "with per-call approve / reject can lose a per-call decision on releases without the fix "
               "(openai-agents#6072). Pin openai-agents>=0.26.2.")
AS205 = {   # status -> (confidence, message, short)
    "unsafe": [("high", UNSAFE_MSG, "UNSAFE: rejected call runs after always_approve")],
    "warn": [("medium", WARN_MSG, "WARN: always_reject drops earlier approve (fail-safe)")],
    "ok": [("ok", OK_MSG, "OK: per-call decisions preserved (0.26.2+)"),
           ("info", INFO_MSG, "INFO: RunState schema 1.26; 0.26.1 can't load it")],
    "unknown": [("medium", UNKNOWN_MSG, "WARN: openai-agents version unknown (#6072)")],
}
STICKY = {"approve": "always_approve", "approve_tool": "always_approve",
          "reject": "always_reject", "reject_tool": "always_reject"}


def _sticky(call):
    """True/False for an approve/reject method call (sticky kwarg set and not a False/None constant), else None."""
    kw = STICKY.get(last_name(call.func)) if isinstance(call.func, ast.Attribute) else None
    if kw is None:
        return None
    k = next((k for k in call.keywords if k.arg == kw), None)
    return k is not None and not (isinstance(k.value, ast.Constant) and k.value.value in (False, None))


def sticky_mix(fctx):
    """AS205 (#6072): the first sticky approve/reject in a module that also makes a per-call approve/reject."""
    decisions = [(n, _sticky(n)) for n in fctx.nodes if isinstance(n, ast.Call)]
    sticky = sorted((n for n, s in decisions if s), key=pos)
    return sticky[0] if sticky and any(s is False for _, s in decisions) else None


def as205(fctx):
    from .versions import openai_agents_version
    call = sticky_mix(fctx)
    if call is None:
        return []
    v = openai_agents_version(getattr(fctx, "abspath", fctx.path))
    what = f"{v.what} in {os.path.basename(v.source)}" if v.source else "no pin found"
    fn = fctx.enclosing(call) or fctx.tree
    return [finding(fctx, "AS205", conf, FW, fn, call.lineno, call.col_offset, msg.replace("{what}", what), short,
                    group="oai_version") for conf, msg, short in AS205[v.status]]


def run(fctx, clf):
    out = []
    has_approval_tools = False
    # AS201 / AS202: tool effect without an idempotency key
    for fn in fctx.funcs:
        is_tool, needs = is_function_tool(fn, fctx)
        if not is_tool:
            continue
        has_approval_tools |= needs
        if func_evidence(fn):
            continue
        fi = fctx.funcs.get(fn)
        for e in effects_in(fctx, clf, fn):
            ev = effect_evidence(e, fi)
            if ev == "ok":
                continue
            rule, sev = ("AS201", "high") if needs else ("AS202", "medium")
            what = "approved tool" if needs else "tool"
            if ev == "random":
                msg = (f"{what} `{fn.name}()` calls `{e.name}()` with an idempotency key that is random per call; "
                       f"a resumed or retried run repeats it.")
                short = f"{what}: key is random per call"
            else:
                msg = (f"{what} `{fn.name}()` calls `{e.name}()` with no idempotency key; a duplicate resume of the "
                       f"saved RunState or a whole-run retry repeats it.")
                short = f"{what} has no idempotency key"
            out.append(finding(fctx, rule, sev, FW, fn, e.line, e.call.col_offset, msg, short, effect=e))
    # AS203: RunState restored + approved/run inside a web handler / queue consumer without dedupe
    for fn in fctx.funcs:
        if not is_handler(fn):
            continue
        calls = fctx.own_calls(fn)
        restore = next((c for c in calls if last_name(c.func) in ("from_json", "from_string")
                        and "RunState" in (fctx.expand(dotted(c.func) or ""))), None)
        if restore is None:
            continue
        resumed = any(pos(c) > pos(restore) and (last_name(c.func) == "approve" or
                      (last_name(c.func) in ("run", "run_sync", "run_streamed") and "Runner" in (dotted(c.func) or "")))
                      for c in calls)
        if resumed and not has_dedupe_before(fctx, fn, restore, allow_get_state=False):
            out.append(finding(
                fctx, "AS203", "medium", FW, fn, restore.lineno, restore.col_offset,
                f"`{fn.name}()` restores a RunState and resumes it with no processed-id or ledger check first; "
                f"a double-click or redelivery resumes the same run twice.",
                "RunState resumed with no processed-id check", group="handler"))
    # AS204: needs_approval tools + interruptions handled, but the state is never serialized
    if has_approval_tools:
        handled = [n for n in fctx.nodes if (isinstance(n, ast.Attribute) and n.attr == "interruptions")
                   or (isinstance(n, ast.Call) and last_name(n.func) == "get_interruptions")]
        persisted = any(isinstance(n, ast.Call) and last_name(n.func) in ("to_json", "to_string")
                        for n in fctx.nodes)
        if handled and not persisted:
            first = min(handled, key=pos)
            fn = fctx.enclosing(first) or fctx.tree
            out.append(finding(
                fctx, "AS204", "low", FW, fn, first.lineno, first.col_offset,
                "approval-gated tools pause the run, but the RunState is never saved with to_json()/to_string(); "
                "a restart loses the pending approval.",
                "pending approval never persisted", group="persist"))
    out.extend(as205(fctx))
    return out
