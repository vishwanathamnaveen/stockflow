"""Interpret fresh suite evidence and optional human authorization for review only.

No workflow, release or strict check can be satisfied by a deferral.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from common import (CHANGES, LOCAL_STATE, ROOT, file_digest, load_json, load_yaml,
                    product_files, test_revision, write_atomic)
from suite_policy import task_suites


def evidence(services, local_state, quality, revision):
    """One interpretation of a run for task, readiness and strict checks. Never read a waiver here."""
    path = local_state / "test-results.json"
    if path.resolve() != path or not path.is_file():
        return "missing", ["missing or linked suite evidence"], {}
    try:
        run = load_json(path)
        if not isinstance(run, dict) or not isinstance(run.get("suites"), dict):
            return "invalid", ["invalid suite evidence"], {}
    except (OSError, ValueError):
        return "invalid", ["unreadable suite evidence"], {}
    problems, outcomes = [], set()
    if run.get("revision") != revision() or run.get("unchanged") is not True:
        problems.append("test revision differs from current inputs")
        outcomes.add("stale")
    if not services:
        return "no_tests", ["no required suites"], run
    for name in services:
        row = run["suites"].get(name)
        if not isinstance(row, dict):
            problems.append(f"{name} has no passing suite")
            outcomes.add("missing")
            continue
        state = row.get("verification", row.get("status"))
        if row.get("status") != "passed" or state != "passed" or row.get("exit_code", 0) != 0:
            outcomes.add(state if isinstance(state, str) and state != "passed" else "invalid")
            problems.append(f"{name} has no passing suite ({state}): {row.get('reason', 'rerun required')}")
            continue
        for key, suffix in (("junit", "junit.xml"), ("coverage", "coverage.json")):
            report = quality / f"{name}-{suffix}"
            if (not row.get(key) or report.resolve() != report or not report.is_file()
                    or row[key] != file_digest(report)):
                problems.append(f"{name} missing or changed {key}")
                outcomes.add("stale")
    # Authorize review only if the sole obstacle across all required suites is environmental.
    for outcome in ("stale", "assertion_failure", "build_failure", "no_tests", "missing", "invalid"):
        if outcome in outcomes:
            return outcome, problems, run
    return ("environment_blocked" if outcomes == {"environment_blocked"} else
            "failed" if outcomes else "passed"), problems, run


def _external(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path or path.is_relative_to(ROOT) or not path.is_file():
        raise ValueError("use an absolute, unlinked policy and allowed signers file outside the checkout")
    return path


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _deferral(task, suites, run, request):
    """Return signed approval details. Independent administrators control the policy and allowed signers."""
    policy = load_json(_external(os.environ.get("BROWNFIELD_VERIFICATION_POLICY", "")))
    if policy.get("allow_deferred_review") is not True:
        raise ValueError("deferred review disabled")
    signers = _external(policy["allowed_signers"])
    actor = policy["requester"]
    folder = CHANGES / task
    manifest = load_yaml(folder / "context-manifest.yaml")
    before = load_json(folder / "baseline.json")
    now = product_files()
    if manifest.get("scope_proposal"):
        from scope_proposals import snapshot
        snapshot(ROOT, manifest, now)
    changes = {k: [before["files"].get(k), now.get(k)] for k in before["files"].keys() | now.keys()
               if before["files"].get(k) != now.get(k)}
    binding = {"task": task, "suites": sorted(suites), "requester": actor,
               "revision": manifest.get("revision", 0), "manifest": _digest(manifest),
               "diff": _digest(changes), "attempt": _digest(run), "inputs": run["revision"]}
    path = LOCAL_STATE / "verification" / f"{task}.json"
    signature = path.with_suffix(".json.sig")
    if path.resolve() != path or signature.resolve() != signature:
        raise ValueError("refusing linked deferral files")
    if request:
        payload = {**binding, **{k: request[k] for k in ("owner", "reason", "expires", "rerun")}}
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
    else:
        raw = path.read_bytes()
        payload = json.loads(raw)
        if any(payload.get(k) != v for k, v in binding.items()):
            raise ValueError("deferral no longer matches task, diff or suite run")
    for field in ("requester", "owner", "reason", "expires", "rerun"):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            raise ValueError(f"missing deferral {field}")
    if payload["owner"].strip().casefold() == actor.strip().casefold():
        raise ValueError("independent human approval required")
    expires = datetime.fromisoformat(payload["expires"].replace("Z", "+00:00"))
    if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
        raise ValueError("supply a future expiry with time zone")
    if request:
        signature.unlink(missing_ok=True)
        write_atomic(path, raw)
        return {"request": str(path)}
    if not signature.is_file():
        raise ValueError("awaiting independent human signature")
    result = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", payload["owner"],
                             "-n", "brownfield-verification", "-s", str(signature)],
                            input=raw, capture_output=True, timeout=15)
    if result.returncode:
        raise ValueError("untrusted signature")
    return {k: payload[k] for k in ("owner", "reason", "expires", "rerun")}


def task_verification(task, request=None):
    errors = (OSError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError)
    try:
        suites = task_suites(task)
        state, problems, run = evidence(suites, LOCAL_STATE, ROOT / "var/quality", test_revision)
    except errors as exc:
        return {"verification": "invalid", "problems": [str(exc)]}
    result = {"verification": state, "problems": problems, "suites": sorted(suites), "attempt": run.get("attempt")}
    if state == "environment_blocked" and (request or os.environ.get("BROWNFIELD_VERIFICATION_POLICY")):
        try:
            approval = _deferral(task, suites, run, request)
            if request:
                result.update(approval)
            else:
                result.update(verification="deferred", review_only=True, approval=approval)
        except errors as exc:
            result["problems"].append(f"no deferred review: {exc}")
    elif request:
        result["problems"].append("only a current environment-blocked run may request review")
    return result
