"""Exact file proposals. Review is external; no digest calculated here grants approval."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PureWindowsPath
import re

import common

PHASES = ("expand", "compatible", "cutover", "rollback", "cleanup")
FIELDS = {"action", "target", "path", "reason", "owner", "migration", "dependencies"}


def portable_path(root: Path, name: str) -> str:
    """The plan, writer ledger and post-edit check must agree on the physical path."""
    if not isinstance(name, str):
        raise ValueError("a repository file name is required")
    portable = name.replace("\\", "/")
    parts = portable.split("/")
    win = PureWindowsPath(portable)
    if (win.drive or win.root or re.search(r'[<>:"|?*\x00-\x1f]', portable)
            or any(part in ("", ".", "..") or part.endswith((" ", "."))
                   or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0]) for part in parts)):
        raise ValueError(f"unsafe reservation path {name!r}")
    path = root / portable
    if path.resolve() != path or any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
        raise ValueError(f"cannot reserve through a symlink: {name}")
    if path.exists() and (not path.is_file() or path.stat().st_nlink > 1):
        raise ValueError(f"expected an unaliased file: {name}")
    folder = root
    for part in parts:
        if not folder.exists():
            break
        if not folder.is_dir() or any(p.name != part and p.name.casefold() == part.casefold() for p in folder.iterdir()):
            raise ValueError(f"path collision: {name}")
        folder /= part
    return portable


def _text(value):
    return isinstance(value, str) and value.strip() and "\n" not in value and "\r" not in value


def path_owner(name, prefixes):
    """Prefer a nested target to its enclosing service or the checkout root."""
    matches = [t for t, prefix in prefixes.items() if name.startswith(prefix)]
    return max(matches, key=lambda t: len(prefixes[t]), default=None)


def validate(root, entries, targets, *, baseline=None, previous=()):
    """Validate a new declaration before discovery. Keep the pre-edit baseline on amendments."""
    if not isinstance(entries, list) or not entries:
        raise ValueError("--scope-proposal requires a nonempty YAML list")
    seen = {}
    prefixes = {t: common.service_prefix(t) for t in targets}
    for item in entries:
        if not isinstance(item, dict) or item.get("action") not in ("create", "edit", "create_table"):
            raise ValueError("scope action must be create, edit or create_table")
        table = item["action"] == "create_table"
        required = FIELDS | ({"table", "rollout"} if table else set())
        if set(item) != required or not all(_text(item[k]) for k in FIELDS - {"dependencies"}):
            raise ValueError(f"expected scope fields {sorted(required)} with nonempty values")
        name = portable_path(root, item["path"])
        if name != item["path"] or name.casefold() in seen:
            raise ValueError(f"expected one canonical repository path per proposal: {name}")
        seen[name.casefold()] = name
        target = item["target"]
        if target != path_owner(name, prefixes):
            raise ValueError(f"{name} is outside target {target}")
        if (common._excluded(root/name, common.service_dir(target), common.service_excludes(target))
                or common.is_generated_output(root/name)):
            raise ValueError(f"excluded path {name}")
        if not isinstance(item["dependencies"], list) or not all(map(_text, item["dependencies"])):
            raise ValueError(f"{name}: dependencies must be a list of names")
        if item["migration"] not in PHASES + ("none",) or (table and item["migration"] != "expand"):
            raise ValueError(f"{name}: invalid migration phase (new tables require expand)")
        if table:
            rollout = item["rollout"]
            if not _text(item["table"]) or not isinstance(rollout, dict) or set(rollout) != set(PHASES) or not all(
                    map(_text, rollout.values())):
                raise ValueError(f"{name}: specify the table and rollout for {', '.join(PHASES)}")
        if item in previous:
            continue
        present = (root / name).is_file()
        before = baseline["files"] if baseline is not None else None
        if before is not None and (common.normalized_md5(root/name) if present else None) != before.get(name):
            raise ValueError(f"{name}: no matching original baseline; restore before proposing")
        if item["action"] == "edit" and not present:
            raise ValueError(f"{name}: edit needs an existing path")
        if item["action"] == "create" and present:
            raise ValueError(f"{name}: create collides with an existing file")
        if table and common.sql_table(item["table"])["defined_in"]:
            raise ValueError(f"{name}: table {item['table']} already exists in the schema catalog")
    return entries


def snapshot(root, manifest, current):
    """Supplement product_files with exact paths, e.g. an uncommon config format."""
    for item in manifest.get("scope_proposal", []):
        name = portable_path(root, item["path"])
        if (root/name).is_file():
            current[name] = common.normalized_md5(root/name)
        else:
            current.pop(name, None)
    return current


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def review_digest(manifest, baseline, doc):
    plan = common.section_body(doc, "Change plan")
    if not plan or not baseline or baseline.get("revision") != 0 or "files" not in baseline:
        raise ValueError("restore the original baseline and change plan before review")
    return digest({"baseline": baseline, "plan": plan.strip(), "manifest": manifest})


def check_digest(manifest, baseline, doc, current):
    """Tie a scope verdict to the reviewed inputs and actual post-edit product files."""
    return digest([review_digest(manifest, baseline, doc), current])


def admitted(manifest):
    return set(manifest.get("files") or []) | set(manifest.get("supporting_files") or [])


def in_scope(manifest, name):
    return name in admitted(manifest) or (not manifest.get("scope_proposal") and common.is_test_path(name))


def verify(root, manifest, baseline, current, doc, reviewed):
    """Check proposal identity against external review and confirm materialized paths."""
    if not manifest.get("scope_proposal"):
        return ["restore the original proposal before review"] if (baseline or {}).get("scope_review_required") else []
    if not doc or review_digest(manifest, baseline, doc) != reviewed:
        return ["missing or stale external review of the exact proposal, plan and baseline"]
    issues = []
    for item in manifest["scope_proposal"]:
        name = portable_path(root, item["path"])
        if name not in admitted(manifest) or name not in current or current[name] == baseline["files"].get(name):
            issues.append(f"{name}: proposed change missing")
        elif item["action"] == "create_table":
            locations = common.sql_table(item["table"])["defined_in"]
            if not any(loc.rsplit(":", 1)[0] == name for loc in locations):
                issues.append(f"{name}: missing refreshed schema evidence for {item['table']}")
    return issues
