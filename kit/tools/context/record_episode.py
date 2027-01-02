"""Append a completed (or abandoned) change to episodic memory.

    python tools/context/record_episode.py CR-042 --outcome success --lessons "billing caches order totals; invalidate on order.updated"

Reads artifacts/changes/<id>/context-manifest.yaml, adds the files actually changed
(compared with its pre-edit baseline) and appends one JSON line to
artifacts/memory/episodes.jsonl. tools/context/manifest.py surfaces earlier
episodes that touched the same files in the `memory` section of new manifests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (CHANGES, LOCAL_STATE, MEMORY, ROOT, WORKFLOW_POLICY_VERSION, effective_workflow, git, has_git,  # noqa: E402
                    code_targets, in_service, is_test_path, load_json, load_yaml, product_files, rel,
                    scope_check_result)
import scope_proposals  # noqa: E402
from verification import task_verification  # noqa: E402


def _local(name):
    path = LOCAL_STATE / name
    if path.resolve() != path:
        raise ValueError(f"unsafe local metadata: {path}")
    return load_json(path) if path.is_file() else {}


def attribution(task, manifest, baseline, explicit):
    """Compare to the immutable task snapshot, even in Git. Setup never masks subsequent edits."""
    setup, unresolved = set(), {}
    if explicit:
        changed = {rel(Path(f) if Path(f).is_absolute() else ROOT / f) for f in explicit}
        mode = "explicit"
    else:
        now = scope_proposals.snapshot(ROOT, manifest, product_files())
        mode = "baseline"
        if baseline is None:
            if not has_git():
                raise ValueError("no git or original baseline, pass --files")
            base = manifest["task"].get("commit") or "HEAD"
            if not re.fullmatch(r"[0-9a-fA-F]{4,64}|HEAD", base) or not git("rev-parse", "--verify", f"{base}^{{commit}}"):
                raise ValueError("unresolved manifest commit, pass --files")
            mode = "legacy_git"
        else:
            if baseline.get("revision", 0) != 0 or not isinstance(baseline.get("files"), dict):
                raise ValueError("restore the original baseline or pass --files")
            before = baseline["files"]
            changed = {p for p in before.keys() | now.keys() if before.get(p) != now.get(p)}
        if has_git():
            # NUL delimiters preserve spaces and non-ASCII names. Both lists use the application root.
            base = base if baseline is None else "HEAD"
            names = set(git("diff", "--relative", "-z", "--no-renames", "--name-only", base, "--", ".").split("\0"))
            names.update(git("ls-files", "-z", "--others", "--exclude-standard", "--", ".").split("\0"))
            inventory = _local("installer-inventory.json").get("files", {})
            for name in names & inventory.keys():
                path = ROOT / name
                if path.is_file() and path.resolve() == path and hashlib.sha256(path.read_bytes()).hexdigest() == inventory[name]:
                    setup.add(name)
            if baseline is None:
                # Old manifests have no dirty-tree snapshot. Preserve deletes via tracked base paths.
                tracked = set(git("ls-tree", "-r", "-z", "--name-only", base, "--", ".").split("\0"))
                candidates = (names - setup) & (now.keys() | tracked)
                changed = {f for f in candidates if f and (f in now or f.startswith(("config/", "contracts/"))
                           or any(in_service(f, target) for target in code_targets()))}
            setup -= changed
    owners = _local("writers.json")
    for name in changed:
        owner = owners.get(name.casefold())
        if owner and owner != task:
            unresolved[name] = owner
    return sorted(changed - unresolved.keys()), {"basis": mode, "unchanged_setup": sorted(setup),
                                                "other_writers": unresolved}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task_id")
    parser.add_argument("--outcome", required=True, choices=["success", "failed", "blocked", "deferred", "abandoned", "clarify"])
    parser.add_argument("--lessons", default="", help="what the next change in this area should know")
    parser.add_argument("--repair-iterations", type=int, default=0)
    parser.add_argument("--files", nargs="+", help="files the change touched (default: product paths changed since "
                                                   "the pre-edit snapshot); pass explicitly when the tree has unrelated work")
    args = parser.parse_args()

    if not re.fullmatch(r"[\w.-]+", args.task_id) or args.task_id in (".", ".."):
        parser.error("invalid task id")
    path = CHANGES / args.task_id / "context-manifest.yaml"
    if not path.exists():
        raise SystemExit(f"no manifest at {rel(path)}; run tools/context/manifest.py first")
    manifest = load_yaml(path)
    source = path.with_name("baseline.json")
    if source.resolve() != source or path.resolve() != path or manifest["task"].get("id") != args.task_id:
        parser.error("task requires a matching unlinked manifest and baseline")
    baseline = load_json(source) if source.is_file() else None
    try:
        changed, audit = attribution(args.task_id, manifest, baseline, args.files)
    except ValueError as exc:
        parser.error(str(exc))
    verification = task_verification(args.task_id)
    state = verification["verification"]
    if args.outcome == "success":
        if state != "passed" or audit["other_writers"]:
            parser.error(f"success requires current passing suites and resolved ownership: {state}, {audit['other_writers']}")
        from common import brownfield_config
        journal = _local(f"phases/{args.task_id}.json")
        if journal or "phase_policy" in brownfield_config():
            from workflow import managed_success
            if args.files:
                parser.error("managed success uses the complete observed diff")
            try:
                args.repair_iterations = managed_success(path.parent, manifest, baseline, journal)
            except (ValueError, TypeError, KeyError, OSError) as exc:
                parser.error(str(exc))
        if manifest.get("scope_proposal"):
            check = scope_check_result(path.parent) or {}
            doc = path.with_name("change.md").read_text(encoding="utf-8")
            current = scope_proposals.snapshot(ROOT, manifest, product_files())
            if check.get("within_scope") is not True or scope_proposals.verify(
                    ROOT, manifest, baseline, current, doc, check.get("reviewed_scope")):
                parser.error("success requires a current externally reviewed scope check")
    elif args.outcome in ("blocked", "deferred"):
        required = "environment_blocked" if args.outcome == "blocked" else "deferred"
        if state != required:
            parser.error(f"requested outcome requires {required}, got {state}")
    # Expected scope = manifest files + supporting files + the tests of the services whose files are in scope.
    predicted = set(manifest.get("files", [])) | set(manifest.get("supporting_files", []))
    scoped = {s for s in code_targets() if any(in_service(f, s) for f in manifest.get("files", []))}
    expected = lambda f: f in predicted or (is_test_path(f) and any(in_service(f, s) for s in scoped))  # noqa: E731
    episode = {
        "task_id": args.task_id,
        "date": date.today().isoformat(),
        "objective": manifest["task"]["objective"],
        "type": manifest["task"]["type"],
        "service": manifest["services"]["primary"],
        "impacted": manifest["services"]["impacted"],
        "workflow": effective_workflow(manifest),            # what governance enforced, not just what was generated
        "generated_workflow": manifest["workflow"]["selected"],
        "workflow_policy_version": WORKFLOW_POLICY_VERSION,
        "confidence": manifest["confidence"]["overall"],
        "risk": manifest["risk"]["level"],
        "files": sorted(set(manifest.get("files", [])) | set(changed)),
        "files_changed": changed,
        "attribution": audit,
        "verification": verification,
        "unpredicted_files": sorted(f for f in changed if not expected(f)),
        "manifest_revision": manifest.get("revision", 0),
        "outcome": args.outcome,
        "repair_iterations": args.repair_iterations,
        "lessons": args.lessons,
    }
    MEMORY.parent.mkdir(parents=True, exist_ok=True)
    with MEMORY.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(episode) + "\n")
    print(f"recorded {args.task_id} ({args.outcome}); unpredicted files: {episode['unpredicted_files'] or 'none'} -> {rel(MEMORY)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
