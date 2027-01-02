"""Shared, read-only evidence helpers. They cannot authorize a scope or a workflow."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path


def history(files, git):
    """Batch literal Git paths. Preserve name boundaries, including whitespace and pipes."""
    dirty = {r[3:] for r in git("status", "--porcelain=v1", "--no-renames",
                                 "--untracked-files=all", "-z").split("\0") if r}
    rows = {path: dict(file=path, commits=0, recent=[], uncommitted_changes=path in dirty)
            for path in files}
    # Stay well below the Windows command line limit even with quoted paths.
    pending = list(rows)
    while pending:
        paths, size = [], 0
        while pending and size < 12000:
            paths.append(pending.pop())
            size += 2 * len(paths[-1]) + 3
        fields = iter(git("--literal-pathspecs", "log", "--name-only", "--no-renames", "--relative", "-z",
                          "--format=%x00%h%x00%ad%x00%s", "--date=short", "--", *paths).split("\0"))
        commit = None
        for field in fields:
            if not field:
                sha = next(fields, None)
                if sha is None:
                    break
                commit = dict(commit=sha, date=next(fields, ""), subject=next(fields, ""))
                first = True
                continue
            if commit is None:
                continue
            path = field.removeprefix("\n") if first else field
            first = False
            if path in rows:
                rows[path]["commits"] += 1
                if len(rows[path]["recent"]) < 3:
                    rows[path]["recent"].append(commit.copy())
    return list(rows.values())


def qualified_target(seeds, targets, lookup):
    """Honor an unambiguous qualified seed, never pick an arbitrary homonym."""
    named = {s.partition(":")[0] for s in seeds if ":" in s and s.partition(":")[0] in targets}
    if named:
        return next(iter(named)) if len(named) == 1 else None
    names = {s for s in seeds if "." in s and not s.endswith(".*") and ":" not in s}
    if names:
        matches = {t for t in targets for n in names if any(
            not s.is_test and (s.qualname == n.removesuffix("()") or
                               f"{s.module}.{s.qualname}" == n.removesuffix("()"))
            for s in lookup(t).find(n))}
        if len(matches) == 1:
            return next(iter(matches))
    return None


def independent_code_hits(service, rows):
    """A single document with many links, or one file alone, cannot settle a service conflict."""
    matches = [r for r in rows if r.get("service") == service and r.get("via", "").startswith("code ")
               and r.get("rank") is not None]
    return len({r["rank"] for r in matches}) >= 3 and len({r["file"] for r in matches if r.get("file")}) >= 2


def eligible_service(primary, scores, terms, hits, lexical_empty, targets, *, corroborate=None):
    """Use corroborated code hits to break a close word-score race between inferred services."""
    votes = Counter()
    for row in hits[:6]:
        if row.get("service") in targets:
            votes[row["service"]] += row["score"]
    if not votes:
        return primary, {}
    best, score = votes.most_common(1)[0]
    tied = sum(v == score for v in votes.values()) > 1
    exact = terms.get("apis") or primary.casefold() in terms.get("service_tokens", ())
    top = [c for c in hits[:3] if c.get("service") == best and c.get("via", "").startswith("code ")]
    support = len({(c.get("file"), c.get("line")) for c in top if c.get("file")})
    weak = not terms.get("identifiers") and scores.get(primary, 0) <= 2
    if not tied and score > 0 and not exact and best != primary:
        dominates = score > 2 * votes.get(primary, 0)
        if lexical_empty or (weak and support >= 2 and dominates):
            primary = best
        elif (corroborate and dominates and not terms.get("identifiers") and scores.get(best, 0) > 0
              and hits[0].get("service") == best and hits[0].get("via", "").startswith("code ")
              and best != "common"):
            # One ordinary word contributes one point. A high absolute score can
            # still be indecisive when several services share the task vocabulary.
            runner_up = max((v for s, v in scores.items() if s != primary), default=0)
            if scores.get(primary, 0) - runner_up <= 1 and corroborate(hits[0]):
                rows = [hits[0]] + [r for r in hits[1:6] if r.get("service") == best and corroborate(r)]
                locations = {(r["file"], r["line"]) for r in rows if r.get("via", "").startswith("code ")}
                if len(locations) >= 3 and independent_code_hits(best, rows):
                    primary = best
    return primary, {f"semantic:{s}": round(n, 2) for s, n in votes.items()}


def test_consumers(symbols, targets, lookup, is_test):
    """Conservatively include tests referencing a changed type or its factory."""
    names = set()
    for sym in symbols:
        if sym.kind == "class":
            names.add(sym.name)
        if "." in sym.qualname:
            names.add(sym.qualname.rsplit(".", 1)[0].split(".")[-1])
    if not names:
        return {}
    found = {}
    for target in targets:
        idx = lookup(target)
        # Limit indirect matches to helpers whose signature identifies the changed type.
        factories = {s.name for s in idx.symbols if not s.is_test and s.kind != "class"
                     and names.intersection(re.findall(r"\w+", s.signature or ""))}
        needles = names | factories
        matches = sorted(f for f, text in idx.texts.items() if is_test(f)
                         and any(tok in needles for tok in re.findall(r"\w+", text)))
        if matches:
            found[target] = matches
    return found


def sensitive_intent(text):
    """Signal an independent review, never infer that an operation is safe."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    words = set(re.findall("[a-z]+", text.lower()))
    if words & {"credentials", "credential", "secret", "secrets", "password", "passwords",
                "authentication", "authorization", "authorisation", "permissions", "privileges",
                "privileged", "admin", "administrator", "administrators", "admins", "token", "tokens"}:
        return True
    if words.intersection({"keys", "key"}) and words.intersection({"access", "private", "api", "signing"}):
        return True
    return bool(words.intersection({"new", "create", "add", "introduce", "expose"}) and
                words.intersection({"endpoint", "endpoints", "privilege", "permission", "roles"}))


def scope_blocks(drift):
    """Separate failures needing a refresh or reconciliation from actual scope growth."""
    groups = {"freshness": "refresh", "baseline": "restore_baseline",
              "unreserved_changes": "reserve", "other_writers": "isolate_writers",
              "unresolved_seeds": "resolve_seeds", "amendment": "review_amendment", "proposal_review": "review_proposal"}
    return {label: drift[key] for key, label in groups.items() if drift.get(key)}


def discovery_confidence(components, weights):
    """Report discovery independently of execution evidence. Never drives policy."""
    active = {k: w for k, w in weights.items() if k != "test_evidence"}
    return round(sum(components[k] * w for k, w in active.items()) / sum(active.values()), 3)


def text_bytes(path, text, git, root):
    """Respect explicit Git attributes, then existing file convention, then local Git preference."""
    try:
        name = Path(path).absolute().relative_to(root).as_posix()
    except ValueError:
        name = None
    eol = git("check-attr", "-z", "eol", "--", name).split("\0")[2:3] if name else []
    if path.is_file() and b"\0" in path.read_bytes():
        raise ValueError(f"refusing to replace binary file {path.name}")
    if eol and eol[0] in ("lf", "crlf"):
        crlf = eol[0] == "crlf"
    elif path.is_file():
        raw = path.read_bytes()
        crlf = b"\r\n" in raw
    else:
        crlf = git("config", "--get", "core.autocrlf") == "true" or git("config", "--get", "core.eol") == "crlf"
    clean = text.replace("\r\n", "\n")
    return (clean.replace("\n", "\r\n") if crlf else clean).encode("utf-8")


def sensitive_edits(root, paths, base, git):
    """Inspect only actual edits when a pre-edit Git object is available.
    For untracked or non-Git files, treat the changed file as the evidence.
    Never put the diff or potential secrets into the result.
    """
    found = []
    for name in sorted(paths):
        file = root / name
        if not file.resolve().is_relative_to(root) or file.is_symlink():
            continue
        diff = ""
        if base and re.fullmatch(r"[a-f0-9]{7,64}", base):
            diff = git("--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                       "--unified=0", base, "--", name)
        if diff:
            lines = (line[1:] for line in diff.splitlines() if line.startswith(("+", "-"))
                     and not line.startswith(("+++ ", "--- ")))
        elif file.is_file():
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        else:
            continue
        if any(sensitive_intent(line) for line in lines):
            found.append(name)
    return found


def dependency_sources(config):
    """Pinned local dependency evidence is a lead. It does not prove a behavior claim."""
    mapping = config.get("external_symbols", {})
    if not isinstance(mapping, dict):
        raise ValueError("external_symbols must map symbol names to versioned sources")
    if any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() or not re.search(r"\d", v)
           for k, v in mapping.items()):
        raise ValueError("external_symbols entries require a versioned reference")
    return mapping
