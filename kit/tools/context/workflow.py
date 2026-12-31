"""Read an existing change, or journal an authorized phase. Never executes a plan or grants approval."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import yaml

from common import (CHANGES, LOCAL_STATE, ROOT, WORKFLOW_POLICY_VERSION, RefreshLocked, effective_workflow,
                    head_commit, load_json, load_yaml, product_files, refresh_lock, utf8_stdout, write_atomic)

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


def _focused_dependencies(group):
    """Only collapse weak descendants in the brief. Preserve all leads in the full manifest."""
    if not isinstance(group, dict):
        return group
    result = dict(group)
    paths = group.get("transitive", [])
    keep = [row for row in paths if not isinstance(row, dict) or not row.get("review_only")]
    if len(keep) != len(paths):
        result.update(transitive=keep, review_only_count=len(paths) - len(keep))
    if "must_change_services" in group:
        result["must_change_services"] = [_focused_dependencies(s) for s in group["must_change_services"]]
    return result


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
        if "dependencies" in m:
            data["evidence"]["dependencies"] = _focused_dependencies(m["dependencies"])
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


# Read-only model handoff. This never changes routing, grants scope or records approvals.
BUILD_ROLE = "context-builder-agent"
HANDOFF_ROLES = (BUILD_ROLE, "change-agent", "goldfish-reviewer", "change-judge",
                 "code-review-agent", "security-agent")


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def dispatch_limits(role, policy, selected=None):
    """Only the host needs these settings. Never attach them to a reviewer's launch text."""
    if role not in HANDOFF_ROLES:
        raise ValueError("unknown handoff role")
    review = role not in (BUILD_ROLE, "change-agent")
    limits = policy.get("handoff", {})
    size = limits.get("max_context_bytes", 131072)
    cap = limits.get("max_output_tokens", 4096)
    if any(type(n) is not int or n <= 0 for n in (size, cap)):
        raise ValueError("invalid handoff budget")
    return dict(role=role, model=model_for(role, policy, selected), max_output_tokens=cap,
                independent_review=review, max_context_bytes=size)


def require_executable(m):
    if route(m) == "investigate" or m["workflow"]["policy_version"] != WORKFLOW_POLICY_VERSION:
        raise ValueError("investigation or obsolete policy cannot enter execution")


def pending_intake(folder):
    """Use the same product decisions as manifest --triage before any source or index reads."""
    from manifest import CLARIFICATIONS, product_decisions
    path = folder / CLARIFICATIONS
    if path.resolve() != path:
        raise ValueError("linked clarification file")
    pending, _ = product_decisions(folder)
    return pending


def handoff(m, role, policy, *, selected=None, prior=None, receipt=None, plan=None):
    """Send all decisions, and only changed evidence to a builder retaining the confirmed prior."""
    controls = dispatch_limits(role, policy, selected)
    size = controls.pop("max_context_bytes")
    packet = view(m, None)
    # Retain full decision fields and required review leads even on the lite route.
    evidence = packet.pop("evidence", {})
    evidence.update({k: m[k] for k in ("evidence_review", "edit_evidence", "focus_review") if k in m})
    packet.update(controls, manifest_sha256=digest(m))
    if plan is not None:
        packet["plan_binding"] = digest([m, plan])
    if prior is not None or receipt:
        if (role != BUILD_ROLE or not isinstance(prior, dict) or not receipt or receipt != digest(prior)
                or not m["task"].get("id") or prior["task"].get("id") != m["task"]["id"]):
            raise ValueError("need a confirmed same-task builder snapshot")
        # A prior lite view might not have contained a newly required standard section.
        old = view(prior, None).get("evidence", {})
        old.update({k: prior[k] for k in ("evidence_review", "edit_evidence", "focus_review") if k in prior})
        packet["removed"] = sorted(old.keys() - evidence.keys())
        packet["since"] = receipt
        evidence = {k: v for k, v in evidence.items() if k not in old or old[k] != v}
    packet["evidence"] = evidence
    if len(compact(packet).encode()) + 1 > size:
        raise ValueError("context budget exceeded, review scope or explicitly increase the cap")
    return packet


def check_receipt(packet, usage):
    """The host applies the generation limit. Reject an overrun before using its result."""
    if (usage["models"] != [packet["model"]] or usage["calls"] != 1
            or usage["tokens"]["output"] > packet["max_output_tokens"]):
        raise ValueError("model, call count or output budget mismatch")
    return {"verified": True, "tokens": usage["tokens"]}


def repair_plan(doc, m, delta, exists, known_symbol):
    """Apply exact table row substitutions to a draft. Validate the whole reconstructed plan."""
    from manifest import check_plan
    if delta.get("plan_binding") != digest([m, doc]):
        raise ValueError("stale plan or manifest")
    if re.search(r"(?im)^## (?:Verification|Evaluation)\s*$|\bapproved by\b", doc):
        raise ValueError("use the amendment and reapproval flow")
    edits = delta.get("edits")
    if not isinstance(edits, list) or not edits or set(delta) != {"plan_binding", "edits"}:
        raise ValueError("supply changed rows only")
    lines = doc.split("\n")
    allowed = set()
    current = section = ""
    for i, line in enumerate(lines):
        if line.startswith("## "):
            current, section = line.strip(), ""
        if line.startswith("### "):
            section = line[4:].split(" (")[0].strip()
        if current == "## Change plan" and section in {"Steps", "Evidence review", "Consumers and compatibility"}:
            if (line.startswith("|") and i and lines[i - 1].startswith("|")
                    and not re.fullmatch(r"[|\s:-]+", line)):
                allowed.add(i)
    pending = {}
    for entry in edits:
        a, b = entry["from"], entry["to"]
        if (not all(isinstance(s, str) and s.startswith("|") and s.endswith("|")
                    and len(s.splitlines()) == 1 and "<!--" not in s for s in (a, b))
                or a == b or lines.count(a) != 1 or lines.index(a) not in allowed
                or lines.index(a) in pending or a.count("|") != b.count("|")
                or a.split("|")[1] != b.split("|")[1]):
            raise ValueError("invalid, repeated or ambiguous draft row")
        pending[lines.index(a)] = b
    for i, replacement in pending.items():
        lines[i] = replacement
    candidate = "\n".join(lines)
    result = check_plan(candidate, m, exists, known_symbol)
    if not result["ok"]:
        raise ValueError("reconstructed plan failed full validation: " + "; ".join(result["problems"]))
    return candidate


def propose(folder, m, delta):
    from manifest import _symbol_lookup
    path = folder / "change.md"
    if path.resolve() != path:
        raise ValueError("linked plan")
    doc = path.read_text(encoding="utf-8")
    candidate = repair_plan(doc, m, delta, lambda p: (ROOT / p).exists(), _symbol_lookup(m))
    # Never overwrite the decision, an approved plan, or the actual review record.
    if (load_yaml(folder / "context-manifest.yaml") != m or path.read_text(encoding="utf-8") != doc):
        raise ValueError("changed while checking the plan")
    return {"validated": True, "plan_binding": digest([m, doc]), "candidate_sha256": digest(candidate),
            "changed_rows": len(delta["edits"]), "requires_review": True}


def main():
    utf8_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--view", choices=("lite","standard","full"))
    action.add_argument("--handoff", choices=HANDOFF_ROLES)
    action.add_argument("--dispatch", choices=HANDOFF_ROLES,
                        help="host-only role settings, exit 3 for pending intake before the builder")
    action.add_argument("--validate-repair", type=Path, metavar="DELTA_JSON")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--confirmed", help="digest from the builder's previous handoff")
    parser.add_argument("--usage", type=Path, help="single provider call for this handoff or dispatch")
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
        if (args.previous or args.confirmed) and not args.handoff:
            parser.error("snapshot options require --handoff")
        if args.usage and not (args.handoff or args.dispatch):
            parser.error("--usage requires --handoff or --dispatch")
        if args.dispatch == BUILD_ROLE:
            if not args.usage and (pending := pending_intake(folder)):
                print(compact({"route": "clarify", "pending": pending}))
                return 3
        else:
            m = load_yaml(folder / "context-manifest.yaml")
            if m["task"]["id"] != args.task:
                raise ValueError("manifest mismatch")
            if args.dispatch and not args.usage:
                require_executable(m)
        if args.handoff or args.dispatch:
            policy = load_yaml(ROOT / ".claude/config.yaml")["brownfield"].get("phase_policy", {})
            if args.dispatch:
                packet = dispatch_limits(args.dispatch, policy, args.model)
            else:
                doc = folder / "change.md"
                packet = handoff(m, args.handoff, policy, selected=args.model,
                                 prior=load_yaml(args.previous) if args.previous else None, receipt=args.confirmed,
                                 plan=doc.read_text(encoding="utf-8") if doc.is_file() else None)
            if args.usage:
                from benchmark import read_usage
                packet = check_receipt(packet, read_usage(args.usage))
            print(compact(packet))
            return 0
        if args.validate_repair:
            with refresh_lock():
                data = propose(folder, m, load_json(args.validate_repair))
        elif not (args.begin or args.finish):
            data = (load_json(journal) if journal.exists() else {}) if args.status else view(m,args.view)
        else:
            if (args.finish and (not args.token or args.spent is None or args.reserve or args.model)
                    or args.begin and (args.token or args.spent is not None)):
                parser.error("finish needs --token and --spent, begin takes --model and --reserve")
            require_executable(m)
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
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RefreshLocked, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
