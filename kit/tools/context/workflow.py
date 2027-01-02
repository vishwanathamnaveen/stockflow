"""Read an existing change, or journal an authorized phase. Never executes a plan or grants approval."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import yaml

import scope_proposals

from common import (CHANGES, LOCAL_STATE, ROOT, WORKFLOW_POLICY_VERSION, RefreshLocked, effective_workflow,
                    head_commit, inspection, load_json, load_yaml, product_files, refresh_in_progress, refresh_lock,
                    utf8_stdout, write_atomic)

MANAGED_PROTOCOL = 1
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
    keys = ("task", "revision", "notes_require_review", "scope_proposal", "services", "files", "supporting_files", "edit_candidates", "unknowns",
            "conflicts", "risk", "workflow", "tests", "scope_changes", "dependency_proposal", "rollout")
    decision = {k:m[k] for k in keys if k in m}
    decision["effective_workflow"] = effective_workflow(m)
    notes = m.get("builder_notes") or {}
    decision["behavior"] = {k:notes.get(k, []) for k in ("before", "after", "preserve", "constraints")}
    decision["behavior"] = {k:v for k,v in decision["behavior"].items() if v}
    data = {"route":r, "decision":decision, "decision_sha256":digest(decision)}
    if detail == "standard":
        data["evidence"] = {k:m[k] for k in ("dependencies","apis","events","data","config","confidence") if k in m}
        if "dependencies" in m:
            data["evidence"]["dependencies"] = _focused_dependencies(m["dependencies"])
    elif detail == "full":
        data["evidence"] = m
    elif detail == "lite":
        # A clarification or focused handoff still needs the source of the
        # proposed cross-service boundary. Do not make it an execution grant.
        leads = {k: m["dependencies"][k] for k in ("service_call_review", "review_links")
                 if (m.get("dependencies") or {}).get(k)}
        if leads:
            data["evidence"] = {"dependencies": leads}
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
        if phase == "repair" and state.get("repairs", 0) >= repair_budget(policy):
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
    import graph_state
    if graph_state.pending():
        raise ValueError("aggregate deferred; run refresh.py --stale before execution or review")
    if route(m) == "investigate" or m["workflow"]["policy_version"] != WORKFLOW_POLICY_VERSION:
        raise ValueError("investigation or obsolete policy cannot enter execution")


def _require_dispatch(m):
    # The aggregate can be synchronized while the writer is still validating
    # the semantic index and its snapshot. Dispatch is read-only.
    if refresh_in_progress():
        raise RefreshLocked("refresh in progress, retry after validation")
    require_executable(m)


def pending_intake(folder):
    """Use the same product decisions as manifest --triage before any source or index reads."""
    from manifest import CLARIFICATIONS, product_decisions
    path = folder / CLARIFICATIONS
    if path.resolve() != path:
        raise ValueError("linked clarification file")
    pending, _ = product_decisions(folder)
    return pending


def packet_page(packet, size, page, expected):
    """Lossless paging of oversized JSON. Splits at Unicode boundaries.

    Each fragment carries a binding to the entire packet, including policy, role
    and the plan. Never authorize work from an individual fragment.
    """
    if type(page) is not int or page < 1:
        raise ValueError("invalid handoff page")
    raw = compact(packet)
    if len(raw.encode()) + 1 <= size:
        if page != 1 or expected:
            raise ValueError("stale page request")
        return packet
    binding = digest(packet)
    if (expected and expected != binding) or (page != 1 and expected != binding):
        raise ValueError("need matching --packet-sha256 from page one")
    frame = {k: packet[k] for k in ("route", "decision_sha256", "manifest_sha256", "role",
                                      "model", "independent_review", "max_output_tokens")}
    frame.update(packet_sha256=binding, requires_assembly=True,
                 instructions="Join fragment strings in page order, parse JSON, verify packet_sha256 before use.")
    # Reserve enough digits for both counters. The outer encoder escapes quotes
    # and backslashes in each serialized fragment.
    space = size - len(compact(dict(frame, page=len(raw), pages=len(raw), fragment="")).encode()) - 1
    if space < 16:
        raise ValueError("context budget too small for a bound page")
    pages, used, start = [], 0, 0
    for i, char in enumerate(raw):
        width = 2 if char in ('"', '\\') else len(char.encode())
        if used + width > space:
            pages.append(raw[start:i])
            used, start = 0, i
        used += width
    pages.append(raw[start:])
    if page > len(pages):
        raise ValueError("unknown handoff page")
    return dict(frame, page=page, pages=len(pages), fragment=pages[page - 1])


def handoff(m, role, policy, *, selected=None, prior=None, receipt=None, plan=None,
            page=1, expected=None):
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
        if (m.get("freshness") == prior.get("freshness") and m.get("revision") == prior.get("revision")
                and m["task"].get("commit") == prior["task"].get("commit")):
            packet["since"] = receipt
            evidence = {k: v for k, v in evidence.items() if k not in old or old[k] != v}
        else:
            packet["reset_evidence"] = True
    packet["evidence"] = evidence
    return packet_page(packet, size, page, expected)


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


def decision(m, baseline, doc, targets, *, today=None):
    """Display the current human record. This never authorizes execution or writes to the plan."""
    from datetime import date
    from common import section_body

    today = today or date.today()
    record = section_body(doc, "Decision") or ""
    fields = {}
    for line in record.splitlines():
        match = re.fullmatch(r"\|\s*\**([\w -]+?)\**\s*\|\s*([^|]*)\|", line)
        if match:
            key = match[1].strip().lower()
            if key in fields:
                raise ValueError(f"ambiguous decision row: {key}")
            fields[key] = match[2].strip()
    if len(re.findall(r"^## Decision\s*$", doc, re.M)) != 1:
        raise ValueError("expected one Decision section")
    workflow = effective_workflow(m)
    required = sorted(set(m["services"]["must_change"]) | set(m["services"].get("impacted", [])))
    owners = {s: {k: targets.get(s, {}).get(k) for k in ("owner", "delegates")} for s in required}
    plan = scope_proposals.review_digest(m, baseline, doc)
    binding = digest([plan, owners, fields.get("implementer"), fields.get("approval expires"),
                      fields.get("change nature"), fields.get("human gates")])
    result = dict(revision=m.get("revision", 0), review_digest=binding, workflow=workflow,
                  status="Pending Approval", missing_signers=[], authorization=False)

    def valid(value, *, expiry=False):
        try:
            day = date.fromisoformat(str(value))
            return day >= today if expiry else day <= today
        except ValueError:
            return False

    def signer(value):
        match = re.fullmatch(r"([^|<>{}\n]+?) (\d{4}-\d{2}-\d{2})", value)
        if match and valid(match[2]):
            return match[1].strip().casefold()
        return ""

    approval = fields.get("approval", "")
    if re.search(r"\b(rejected|denied|revoked)\b", approval, re.I):
        return dict(result, status="Rejected")
    if workflow in ("clarify", "analyze-only") or fields.get("status", "").casefold() == "clarify":
        return dict(result, status="Clarify")
    # A blank decision or the unfilled multi-choice template cannot approve a run.
    if not fields.get("status"):
        return result
    if fields["status"] not in ("Ready", "Pending Approval"):
        return dict(result, status="Invalid status")
    if workflow == "fast-track":
        return dict(result, status="Ready" if fields.get("status") == "Ready" else "Pending Approval")
    expiry = fields.get("approval expires")
    if expiry and not valid(expiry, expiry=True):
        return dict(result, status="Expired or invalid expiry")
    author = fields.get("implementer", "").casefold()
    if not approval.startswith("Approved by "):
        return result
    approver = signer(approval.removeprefix("Approved by "))
    if not approver or approver == author or fields.get("review digest") != binding:
        return result
    if workflow == "guarded":
        signers = {}
        if not author or re.search(r"[{}<>]", author):
            return dict(result, status="Implementer required")
        for entry in re.split(r";|<br\s*/?>", fields.get("owner sign-off", "")):
            target, _, value = entry.strip().partition(":")
            if target in signers:
                raise ValueError("duplicate owner sign-off")
            signers[target] = signer(value.strip())
        for name, policy in owners.items():
            owner = str(policy["owner"] or "").strip().casefold()
            allowed = set()
            if owner not in ("", "tbd", "unknown"):
                allowed.add(owner)
                for item in policy.get("delegates") or ():
                    if (isinstance(item, dict) and valid(item.get("expires"), expiry=True)
                            and str(item.get("approved_by", "")).casefold() == owner):
                        allowed.add(str(item.get("name") or "").strip().casefold())
            who = signers.get(name)
            if not who or who == author or who not in allowed:
                result["missing_signers"].append(name)
    if not result["missing_signers"]:
        result["status"] = "Approval recorded"
    return result



def repair_budget(policy):
    limit = policy.get("repair_budget", 3)
    if type(limit) is not int or not 0 <= limit <= 3:
        raise ValueError("repair_budget must be an integer from 0 to 3")
    return limit


def _reviews(m, state, receipt, phase):
    """The trusted host attests distinct fresh sessions. Store only identities' digests."""
    writer = receipt.get("writer")
    if not isinstance(writer, str) or not writer.strip():
        raise ValueError("missing host writer session")
    previous = {context for row in state.get("completed", []) for context in row.get("contexts", [])}
    contexts = {digest(writer.strip())}
    if phase == "baseline":
        required = {"goldfish-reviewer"}
    else:
        required = {"change-judge", "code-review-agent"}
        if effective_workflow(m) == "guarded":
            required.add("security-agent")
    failed = blocked = False
    for row in receipt["reviews"]:
        role, session, verdict = row["role"], row["session"], row["verdict"]
        if role not in required or not isinstance(session, str) or not session.strip():
            raise ValueError("invalid or duplicate reviewer")
        key = digest(session.strip())
        if key in contexts or key in previous:
            raise ValueError("use independent fresh review sessions")
        required.remove(role)
        contexts.add(key)
        if verdict == "FAIL" and (phase == "baseline" or role == "security-agent"):
            blocked = True
        elif verdict == "FAIL" and isinstance(row.get("finding"), str) and row["finding"].strip():
            failed = True
        elif verdict != "PASS":
            raise ValueError("needs_human: incomplete independent review")
    if required:
        raise ValueError(f"missing independent reviews: {sorted(required)}")
    return failed, sorted(contexts), blocked


def _regression(folder, m, baseline, doc, files):
    """A task-only pass or a deferred result cannot authorize an unattended transition."""
    from common import code_targets, scope_check_result, test_revision
    from verification import evidence

    check = scope_check_result(folder) or {}
    if (check.get("task_id") != m["task"]["id"] or check.get("within_scope") is not True
            or check.get("blocked") or check.get("grew")
            or check.get("input_digest") != scope_proposals.check_digest(m, baseline, doc, files)):
        raise ValueError("needs_human: missing, stale or failed scope check")
    suites = code_targets()
    outcome, problems, run = evidence(suites, LOCAL_STATE, ROOT / "var/quality", test_revision)
    if (outcome not in ("passed", "assertion_failure") or run.get("task") is not None
            or not run.get("attempt") or set(run["suites"]) != set(suites)):
        raise ValueError(f"needs_human: full regression evidence required ({outcome}): {problems}")
    for name, row in run["suites"].items():
        if not isinstance(row, dict) or row.get("tests_executed", 0) < 1:
            raise ValueError(f"needs_human: no executed tests for {name}")
        if row.get("verification") == "assertion_failure":
            # A mixed failed/missing run must never be treated as repairable.
            from common import file_digest
            report = ROOT / "var/quality" / f"{name}-junit.xml"
            if (row.get("status") != "failed" or report.resolve() != report
                    or not report.is_file() or row.get("junit") != file_digest(report)):
                raise ValueError("needs_human: missing or stale failing test report")
        elif row.get("status") != "passed" or row.get("verification") != "passed":
            raise ValueError(f"needs_human: incomplete regression for {name}")
    return dict(attempt=run["attempt"], outcome=outcome, evidence=digest(run))


def _bound_inputs(folder, m, baseline, doc, cfg, writes=()):
    from common import analysis_targets
    from manifest import execution_enabled, load_answers
    if pending_intake(folder):
        raise ValueError("needs_human: pending product decision")
    targets = analysis_targets()
    approval = decision(m, baseline, doc, targets)
    if m["task"].get("commit") and m["task"]["commit"] != head_commit():
        raise ValueError("needs_human: task commit changed")
    if approval["status"] not in ("Ready", "Approval recorded"):
        raise ValueError("needs_human: " + approval["status"])
    enabled = cfg.get("enabled_services")
    must = m["services"]["must_change"]
    owners = set()
    if writes:
        from common import service_prefix
        prefixes = {key: service_prefix(key).casefold() for key in targets}
        for path in writes:
            owner = scope_proposals.path_owner(path, prefixes)
            if owner:
                owners.add(owner)
            elif enabled and path not in {f.casefold() for f in scope_proposals.admitted(m)}:
                raise ValueError("needs_human: unknown write target")
        if "common" in owners and "common" not in must:
            raise ValueError("needs_human: shared writes require common in must_change")
    allowed = execution_enabled(set(must) | owners, enabled)
    if (not allowed or not all(allowed.values()) or not set(allowed) <= targets.keys()
            or not all(m["services"].get("execution_enabled", {}).values())):
        raise ValueError("needs_human: unknown or disabled execution target")
    plan = re.split(r"^## (?:Verification|Evaluation)\s*$", doc, maxsplit=1, flags=re.M)[0].rstrip()
    return digest([m, plan, baseline, load_answers(folder), cfg, load_yaml(ROOT / "config/services.yaml"), head_commit()])


@inspection()
def managed_transition(folder, m, state, phase, *, receipt=None, **options):
    """Run the existing journal under the checkout lock, conditioned on live evidence."""
    import manifest
    from verification import task_verification
    if state and state.get("managed_protocol") != MANAGED_PROTOCOL:
        raise ValueError("needs_human: reconcile old journal before starting managed execution")
    if load_yaml(folder / "context-manifest.yaml") != m:
        raise ValueError("manifest changed while loading the phase")
    cfg = load_yaml(ROOT / ".claude/config.yaml")["brownfield"]
    policy = cfg.get("phase_policy", {})
    limit = repair_budget(policy)
    baseline = load_json(folder / "baseline.json")
    doc = (folder / "change.md").read_text(encoding="utf-8")
    files = scope_proposals.snapshot(ROOT, m, product_files())
    before = baseline["files"]
    changed = {k for k in files.keys() | before.keys() if files.get(k) != before.get(k)}
    owners = manifest.reservations()
    writes = {p for p, task in owners.items() if task == folder.name}
    writes.difference_update((folder / name).relative_to(ROOT).as_posix().casefold()
                             for name in ("change.md", "decision-ledger.md"))
    binding = _bound_inputs(folder, m, baseline, doc, cfg, writes)
    if phase == "baseline" and changed:
        raise ValueError("sources differ from the pre-edit snapshot")
    if any(not scope_proposals.in_scope(m, f) or owners.get(f.casefold()) != folder.name for f in changed):
        raise ValueError("needs_human: out-of-scope or unreserved edits")
    inputs = digest(files)
    data = advance(state, phase, binding, inputs, policy, **options)
    data["managed_protocol"] = MANAGED_PROTOCOL
    finishing = bool(options.get("finish"))
    if receipt is not None and (not finishing or receipt.get("token") != options["finish"]):
        raise ValueError("stale host receipt")
    result = {}
    if (phase == "baseline" and finishing) or (phase == "implement" and not finishing):
        if not m["seeds"].get("explicit_seeds") or m["seeds"].get("semantic_search", {}).get("ran") is not True:
            raise ValueError("confirm seeds and refresh semantic evidence before execution")
        if task_verification(folder.name)["verification"] != "passed":
            raise ValueError("needs_human: baseline task suites must pass")
        if phase == "baseline":
            plan = manifest.check_plan(doc, m, lambda p: (ROOT / p).exists(), manifest._symbol_lookup(m))
            if not plan["ok"]:
                raise ValueError("blocked plan: " + "; ".join(plan["problems"]))
        elif not writes.intersection(f.casefold() for f in scope_proposals.admitted(m)):
            raise ValueError("reserve planned writes before implementation")
    if phase in ("implement", "repair") and finishing and inputs == state["inputs"]:
        raise ValueError("no edit recorded")
    if phase == "verify" and not finishing:
        earlier = LOCAL_STATE / "test-results.json"
        if earlier.resolve() != earlier:
            raise ValueError("linked suite evidence")
        data["pending"]["prior_attempt"] = load_json(earlier).get("attempt") if earlier.is_file() else None
    if phase == "verify" and finishing:
        result = _regression(folder, m, baseline, doc, files)
        if result["attempt"] == state["pending"]["prior_attempt"] or any(
                row.get("attempt") == result["attempt"] for row in state["completed"]):
            raise ValueError("run a new full regression after each edit")
        if result["outcome"] == "assertion_failure":
            data["next"] = "repair"
        else:
            checks = m["workflow"]["required_checks"] + (m.get("builder_notes") or {}).get("extra_required_checks", [])
            if receipt is None or receipt.get("passed_checks") != checks:
                raise ValueError("needs_human: host must attest all required and additional checks")
        data["regression"] = result
    if phase in ("review", "close") or (phase == "repair" and not finishing):
        current = _regression(folder, m, baseline, doc, files)
        if current != state.get("regression") or (phase != "repair" and current["outcome"] != "passed"):
            raise ValueError("regression evidence changed, repeat verification")
    if phase in ("baseline", "review") and finishing:
        if receipt is None:
            raise ValueError("missing host receipt for independent review")
        failed, result["contexts"], blocked = _reviews(m, state, receipt, phase)
        if blocked:
            data.update(stopped=True, next="needs_human", reason="independent review blocked")
        elif failed != bool(options.get("repair")):
            raise ValueError("only failed independent reviews with findings require --repair")
    if finishing:
        data["completed"][-1].update(result, receipt=digest(receipt) if receipt else None)
    if data["next"] == "repair" and data["repairs"] >= limit:
        data.update(stopped=True, next="needs_human", reason="repair limit reached")
    return data


def managed_success(folder, m, baseline, state):
    """Do not promote pending, stale, or bypassed managed work to a successful episode."""
    require_executable(m)
    cfg = load_yaml(ROOT / ".claude/config.yaml")["brownfield"]
    doc = (folder / "change.md").read_text(encoding="utf-8")
    files = scope_proposals.snapshot(ROOT, m, product_files())
    if (state.get("managed_protocol") != MANAGED_PROTOCOL
            or state.get("next") != "done" or state.get("pending") or state.get("stopped")
            or not state.get("completed") or state["completed"][-1]["phase"] != "close"
            or state.get("binding") != _bound_inputs(folder, m, baseline, doc, cfg)
            or state.get("inputs") != digest(files)
            or state.get("regression", {}).get("outcome") != "passed"
            or _regression(folder, m, baseline, doc, files) != state["regression"]):
        raise ValueError("success requires a completed managed review for the current inputs")
    return state["repairs"]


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
    parser.add_argument("--page", type=int, default=1, help="retrieve one bounded handoff page")
    parser.add_argument("--packet-sha256", help="binding returned by page one for subsequent pages")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--confirmed", help="digest from the builder's previous handoff")
    parser.add_argument("--usage", type=Path, help="single provider call for this handoff or dispatch")
    action.add_argument("--begin", choices=ROLES)
    action.add_argument("--finish", choices=ROLES)
    action.add_argument("--decision", action="store_true", help="read-only review status and digest")
    action.add_argument("--status", action="store_true")
    parser.add_argument("--receipt", type=Path, help="host review or required-check receipt bound to --finish")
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
        if (args.previous or args.confirmed or args.page != 1 or args.packet_sha256) and not args.handoff:
            parser.error("snapshot options require --handoff")
        if args.receipt:
            if not args.finish:
                parser.error("--receipt requires --finish")
            path = args.receipt.absolute()
            if path.resolve() != path or path.is_relative_to(ROOT) or not path.is_file():
                parser.error("host receipt requires an unlinked file outside the checkout")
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
                _require_dispatch(m)
        if args.decision:
            from common import analysis_targets
            data = decision(m, load_json(folder / "baseline.json"),
                            (folder / "change.md").read_text(encoding="utf-8"), analysis_targets())
            print(compact(data))
            return 0
        if args.handoff or args.dispatch:
            policy = load_yaml(ROOT / ".claude/config.yaml")["brownfield"].get("phase_policy", {})
            if args.dispatch:
                packet = dispatch_limits(args.dispatch, policy, args.model)
            else:
                doc = folder / "change.md"
                packet = handoff(m, args.handoff, policy, selected=args.model, page=args.page, expected=args.packet_sha256,
                                 prior=load_yaml(args.previous) if args.previous else None, receipt=args.confirmed,
                                 plan=doc.read_text(encoding="utf-8") if doc.is_file() else None)
            if args.usage:
                from benchmark import read_usage
                packet = check_receipt(packet, read_usage(args.usage))
            elif args.dispatch and args.dispatch != BUILD_ROLE:
                # A refresh may have started while loading the role settings.
                _require_dispatch(m)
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
            with refresh_lock():
                require_executable(m)
                state = load_json(journal) if journal.exists() else {}
                data = managed_transition(folder, m, state, args.begin or args.finish,
                                          receipt=load_json(args.receipt) if args.receipt else None,
                                          finish=args.token, model=args.model, reserve=args.reserve,
                                          spent=args.spent or 0, repair=args.repair)
                write_atomic(journal, json.dumps(data))
        print(json.dumps(data, default=str, indent=2))
        return 4 if data.get("stopped") else 0
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RefreshLocked, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
