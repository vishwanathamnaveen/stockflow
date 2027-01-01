"""Reconcile a refined story's source leads with plan decisions, without granting scope."""

import hashlib
import re
from pathlib import Path

from common import is_test_path
import focus


def _signals(evidence):
    # Query and intent rankings of the same text do not independently corroborate it.
    families = set()
    for item in evidence:
        label = item.partition(":")[0]
        if label in {"query", "intent", "anchor", "compound", "type"}:
            label = "lexical"
        elif label in {"call", "uses", "contract", "definition", "shared", "endpoint", "origin",
                       "exchange", "operation"}:
            label = "symbol"
        elif label in {"graph", "linked", "reference"}:
            label = "relationship"
        families.add(label)
    return families


def retain(manifest, packet, functional, hashes):
    """Keep candidate provenance separate from manifest.files and edit_candidates."""
    scope = set(manifest["files"]) | set(manifest.get("supporting_files", []))
    edits = set(manifest.get("edit_candidates", []))
    candidates = {}

    def add(path, line, evidence, required=False, via=""):
        if not path or path not in hashes or type(line) is not int or line < 1:
            return
        row = candidates.setdefault(path, dict(file=path, line=line, sha256=hashes[path],
                                               in_scope=path in scope, required=False, evidence=[]))
        # Keep a single decision per file, but let the reviewer inspect each
        # distinct operation, even after a more general hit in the same file.
        if via and line == row["line"]:
            row.setdefault("via", via)
        focus.add_location(row, line, via)
        row["evidence"] = sorted(set(row["evidence"]).union(evidence))
        row["required"] |= required or path in edits or len(_signals(row["evidence"])) >= 2

    for row in focus.locations(packet["rows"]):
        add(row.get("file"), row.get("line"), row.get("evidence") or [packet["search"]],
            via=row.get("via", ""))
    for row in manifest.get("edit_evidence", []):
        add(row["file"], row["line"], ["edit_evidence"], True)

    # Confirmed seed files are independent of focus ranking. Require a path for
    # each seeded service, even if that service missed the small focus shortlist.
    deps = manifest["dependencies"]
    services = {}
    for group in [dict(service=manifest["services"]["primary"], direct=deps["direct"]),
                  *deps.get("must_change_services", [])]:
        for item in group["direct"]:
            path = item.get("file")
            if not path or path not in edits or path not in scope or is_test_path(path):
                continue
            # A graph can cover files outside the advisory index's size or
            # inventory limits. They still require a checked source citation.
            services.setdefault(group["service"], set()).add(path)
            line = str(item.get("lines", "")).partition("-")[0]
            if line.isdigit():
                add(path, int(line), ["direct"], True, item.get("symbol", ""))

    return dict(criteria={f"AC-{i}": text for i, text in enumerate(functional["acceptance"], 1)},
                candidates=list(candidates.values()), services={k: sorted(v) for k, v in services.items()})


def summary(review):
    required = [row for row in review["candidates"] if row["required"]]
    out = ["", "**Evidence to reconcile in the plan**",
           "Check the cited lines against the acceptance criteria. Verify and re-seed before adding an outside edit."]
    for row in required:
        suffix = "" if row["in_scope"] else " (outside scope)"
        other = [f"L{r['line']} {r['via']}".strip() for r in row.get("alternates", [])]
        extra = " · also check " + ", ".join(other) if other else ""
        out.append(f"- `{row['file']}:{row['line']}`{suffix}{extra}")
    for row in review["candidates"]:
        if not row["required"] and any(tag.startswith("reference:") for tag in row["evidence"]):
            out.append(f"- `{row['file']}:{row['line']}` (optional reference, verify before use)")
    for service, paths in review["services"].items():
        if not any(r["file"] in paths for r in required):
            out.append(f"- Check `{paths[0]}` for `{service}` directly. No indexed location is available.")
    return out


def _verify(root, path, number, digest):
    try:
        target = (root / path).resolve()
        if not target.is_relative_to(root.resolve()) or Path(path).is_absolute() or not target.is_file():
            return "not a repository file"
        text = target.read_text(encoding="utf8")
    except (OSError, ValueError, RuntimeError):
        return "unreadable source"
    if digest and hashlib.sha256(text.encode()).hexdigest() != digest:
        return "source changed since focus, refresh and verify the affected evidence"
    lines = text.splitlines()
    if not 1 <= number <= len(lines) or not lines[number - 1].strip():
        return "cite an existing nonblank source line"
    return None


def validate(root, review, rows, acs, scope, steps):
    """Check source citations and coverage only. The independent reviewer checks meaning."""
    candidates = {row["file"]: row for row in review["candidates"]}
    required = {p for p, row in candidates.items() if row["required"]}
    problems = []
    decisions = {}
    criteria = set(review["criteria"]) | set(acs)
    coverage = {ac: [] for ac in sorted(criteria)}
    for ac in sorted(criteria - set(acs)):
        problems.append(f"{ac} from the refined story is missing from Acceptance criteria")
    if len(set(acs)) != len(acs):
        problems.append("Acceptance criteria must use distinct AC numbers")
    for cells in rows:
        if len(cells) != 4:
            problems.append("Evidence review needs Source, Decision, AC and Reason columns")
            continue
        location, decision, ids, reason = cells
        decision = decision.lower()
        path, _, line = location.strip("`").rpartition(":")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", line) or path not in candidates and path not in scope:
            problems.append(f"Invalid evidence location `{location}`, cite a candidate or in-scope file:line")
            continue
        if path in decisions:
            problems.append(f"Duplicate evidence decision for `{path}`")
            continue
        if decision not in {"edit", "review", "excluded", "unresolved"}:
            problems.append(f"Unknown evidence decision for `{path}`")
            continue
        issue = _verify(root, path, int(line), candidates.get(path, {}).get("sha256"))
        if issue:
            problems.append(f"`{location}` {issue}")
            continue
        if reason.casefold() in {"", "-", "—", "?", "unknown", "tbd", "n/a"} or "{{" in reason:
            problems.append(f"Explain the evidence decision for `{path}`")
            continue
        decisions[path] = decision
        if decision == "unresolved":
            problems.append(f"Unresolved evidence at `{location}`, inspect this dependency before approval")
        if decision == "edit" and path not in scope:
            problems.append(f"Verify and re-seed `{path}` before planning an outside edit")
        if (decision == "edit") != (path in steps):
            problems.append(f"Evidence decision for `{path}` conflicts with the Steps file column")
        links = set(re.split(r"[,\s]+", ids)) if ids not in {"", "—", "-"} else set()
        if links - criteria or (decision in {"edit", "review"} and not links):
            problems.append(f"Link `{path}` to valid acceptance criteria")
            continue
        if decision in {"edit", "review"} and path in scope and not is_test_path(path):
            for ac in sorted(links):
                coverage[ac].append(location)

    for path in sorted(required - decisions.keys()):
        problems.append(f"Missing evidence decision for `{path}:{candidates[path]['line']}`")
    for ac, locations in coverage.items():
        if not locations:
            problems.append(f"{ac} has no in-scope implementation evidence, inspect that behavior or re-seed")
    supported = {loc.rpartition(":")[0] for values in coverage.values() for loc in values}
    for service, paths in review["services"].items():
        if not supported.intersection(paths):
            problems.append(f"Check the missing dependency for `{service}` at `{paths[0]}` or correct the seeds")
    return dict(decisions=decisions, coverage=coverage, problems=problems)


def validate_behavior(root, claims, rows):
    """Bind plan claims to evidence without treating line existence as proof of meaning."""
    missing = claims.copy()
    problems = []
    for row in rows:
        if len(row) != 5:
            problems.append("Behavior evidence needs Step, Symbol, Source, SHA256 and Outcome")
            continue
        step, symbol, location, digest, outcome = (cell.strip("`") for cell in row)
        path, _, line = location.rpartition(":")
        if (step, symbol) not in claims:
            problems.append(f"step {step}: no behavior claim for {symbol}")
            continue
        if (not re.fullmatch("[a-f0-9]{64}", digest) or not re.fullmatch("[1-9][0-9]{0,8}", line)
                or not outcome.strip() or path.startswith(("/", "\\")) or ".." in Path(path).parts):
            problems.append(f"step {step}: invalid versioned behavior citation for {symbol}")
            continue
        reason = _verify(root, path, int(line), digest)
        if reason:
            problems.append(f"step {step}: {symbol} — {reason}")
        else:
            missing.discard((step, symbol))
    for step, symbol in sorted(missing):
        problems.append(f"step {step}: cite checked source, pinned API metadata or contract test for {symbol} in Behavior evidence")
    return problems
