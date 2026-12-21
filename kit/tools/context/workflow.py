"""Read an existing change, or journal an authorized phase. Never executes a plan or grants approval."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from common import (CHANGES, LOCAL_STATE, ROOT, WORKFLOW_POLICY_VERSION, RefreshLocked, effective_workflow,
                    head_commit, load_json, load_yaml, product_files, refresh_lock, write_atomic)

PHASES = ("baseline", "implement", "verify", "review", "close")
ROLES = {"baseline": "change-agent", "implement": "change-agent", "repair": "change-agent",
         "verify": "change-agent", "review": "change-judge", "close": "orchestrator-agent"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def route(m):
    workflow = effective_workflow(m)
    if workflow in ("clarify", "analyze-only"):
        return "investigate"
    if (workflow == "guarded" or m["risk"]["level"] in ("high", "critical")
            or len(m["services"]["must_change"]) != 1 or m["services"].get("impacted")
            or m.get("apis") or any(m.get("events", {}).values()) or m.get("data", {}).get("tables")
            or m["risk"].get("mandatory_gates") or m.get("conflicts")
            or m["task"]["type"] not in ("bug", "refactor")):
        return "coordinated"
    return "focused"


def view(m, detail):
    # Only context is optional. All views retain the same authoritative decision fields.
    r = route(m)
    detail = detail or {"investigate":"lite", "focused":"lite", "coordinated":"standard"}[r]
    keys = ("task", "revision", "services", "files", "supporting_files", "edit_candidates", "unknowns",
            "conflicts", "risk", "workflow", "tests", "scope_changes", "dependency_proposal", "rollout")
    decision = {k:m[k] for k in keys if k in m}
    decision["effective_workflow"] = effective_workflow(m)
    notes = m.get("builder_notes") or {}
    decision["behavior"] = {k:notes.get(k, []) for k in ("before", "after", "preserve", "constraints")}
    data = {"route":r, "decision":decision, "decision_sha256":digest(decision)}
    if detail == "standard":
        data["evidence"] = {k:m[k] for k in ("dependencies","apis","events","data","config","confidence") if k in m}
    elif detail == "full":
        data["evidence"] = m
    return data


def model_for(role, policy, selected):
    role_file = ROOT / ".claude/agents" / (role + ".md")
    default = "inherit" if role == "orchestrator-agent" else load_yaml_header(role_file).get("model")
    allowed = policy.get("models", {}).get(role, [default])
    if not isinstance(allowed, list) or not allowed or not all(isinstance(v, str) and v.strip() for v in allowed):
        raise ValueError("missing approved role model")
    if selected is not None and selected not in allowed:
        raise ValueError("model outside approved role list")
    return selected or allowed[0]


def load_yaml_header(path: Path):
    import yaml
    if not path.is_file():
        return {}
    parts = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(parts[1]) if len(parts) == 3 else {}


def advance(state, phase, binding, inputs, policy, *, finish=None, model=None, reserve=0, spent=0, repair=False):
    """Compare-and-set under the caller's checkout lock. Never replay a pending operation."""
    if phase not in ROLES or any(type(n) is not int or n < 0 for n in (reserve, spent)):
        raise ValueError("invalid phase or cost")
    state = dict(state)
    if state and (state.get("schema") != 1 or state.get("binding") != binding):
        raise ValueError("plan, revision or policy changed, re-review before resuming")
    if state.get("next", "baseline") != phase:
        raise ValueError("unexpected or completed phase")
    if repair and (phase != "review" or finish is None):
        raise ValueError("only the reviewer can request a repair at completion")
    if state.get("stopped"):
        raise ValueError("budget exceeded")
    limit = policy.get("limit_micros")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("invalid spending limit")
    if finish is None:
        if state.get("pending") or spent or (state and state["inputs"] != inputs):
            raise ValueError("pending phase or changed source, reconcile before proceeding")
        if phase == "repair" and state.get("repairs", 0) >= 3:
            raise ValueError("repair limit reached, human review required")
        if limit is not None and (not reserve or state.get("spent", 0) + reserve > limit):
            raise ValueError("missing reservation or budget exceeded")
        selected = model_for(ROLES[phase], policy, model)
        token = digest([binding, inputs, phase, len(state.get("completed", [])), selected, reserve])
        return {**state, "schema":1, "binding":binding, "inputs":inputs, "next":phase,
                "pending":{"token":token, "model":selected, "reserve":reserve}}
    pending = state.get("pending")
    if not pending or finish != pending["token"]:
        raise ValueError("missing or stale phase token")
    if phase not in ("baseline", "implement", "repair") and inputs != state["inputs"]:
        raise ValueError("unexpected edits during read-only phase")
    total = state.get("spent", 0) + spent
    next_phase = ("repair" if repair else "verify" if phase == "repair" else
                  "done" if phase == "close" else PHASES[PHASES.index(phase)+1])
    row = {**state.pop("pending"), "phase":phase, "spent":spent}
    return {**state, "next":next_phase, "inputs":inputs, "spent":total,
            "stopped":limit is not None and (total > limit or spent > pending["reserve"]),
            "completed":[*state.get("completed", []), row], "repairs":state.get("repairs", 0)+int(phase=="repair")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--view", choices=("lite","standard","full"))
    action.add_argument("--begin", choices=ROLES)
    action.add_argument("--finish", choices=ROLES)
    action.add_argument("--status", action="store_true")
    parser.add_argument("--token")
    parser.add_argument("--model")
    parser.add_argument("--reserve", type=int, default=0)
    parser.add_argument("--spent", type=int)
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[\w-][\w.-]*", args.task):
        parser.error("invalid task id")
    folder = CHANGES / args.task
    journal = LOCAL_STATE / "phases" / (args.task + ".json")
    try:
        if journal.resolve() != journal or folder.resolve() != folder:
            raise ValueError("linked change state")
        m = load_yaml(folder / "context-manifest.yaml")
        if m["task"]["id"] != args.task:
            raise ValueError("manifest mismatch")
        if not (args.begin or args.finish):
            data = (load_json(journal) if journal.exists() else {}) if args.status else view(m,args.view)
        else:
            if (args.finish and (not args.token or args.spent is None or args.reserve or args.model)
                    or args.begin and (args.token or args.spent is not None)):
                parser.error("finish needs --token and --spent, begin takes --model and --reserve")
            if route(m) == "investigate" or m["workflow"]["policy_version"] != WORKFLOW_POLICY_VERSION:
                raise ValueError("investigation or obsolete policy cannot enter execution")
            with refresh_lock():
                cfg = load_yaml(ROOT / ".claude/config.yaml")["brownfield"]
                policy = cfg.get("phase_policy", {})
                plan = (folder / "change.md").read_text(encoding="utf-8")
                plan = re.split(r"^## (?:Verification|Evaluation)\s*$", plan, maxsplit=1, flags=re.M)[0].rstrip()
                baseline = load_json(folder / "baseline.json")
                binding = digest([m, plan, baseline, cfg, load_yaml(ROOT / "config/services.yaml"), head_commit()])
                state = load_json(journal) if journal.exists() else {}
                files = product_files()
                if not state and baseline["files"] != files:
                    raise ValueError("sources differ from the pre-edit snapshot")
                data = advance(state, args.begin or args.finish, binding, digest(files), policy,
                               finish=args.token, model=args.model, reserve=args.reserve,
                               spent=args.spent or 0, repair=args.repair)
                write_atomic(journal, json.dumps(data))
        print(json.dumps(data, default=str, indent=2))
        return 4 if data.get("stopped") else 0
    except (OSError, KeyError, ValueError, RefreshLocked) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
