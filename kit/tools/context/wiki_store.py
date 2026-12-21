"""Wiki storage: page records, explanation drafts, validation, atomic publication and freshness status.

Layout (application-relative; never under a document root, never read back by the engine):

    config/wiki.yaml                                   human steering: page selection, purposes, limits (optional)
    artifacts/wiki/current.json                        pointer to the published generation (atomic)
    artifacts/wiki/index.html                          opens the current generation in a browser
    artifacts/wiki/status.js                           last freshness check, shown as a banner on every page
    artifacts/wiki/assets/                             Mermaid bundle (versioned file name, shared by generations)
    artifacts/wiki/narrative/<page>.json               accepted explanations (agent-written, validated, kept across
                                                       generations while the page's evidence fingerprint holds)
    artifacts/wiki/generations/<gen>/registry.json     navigation, page states, snapshot
    artifacts/wiki/generations/<gen>/pages/<page>.md   page Markdown (citations are cite:E-n links)
    artifacts/wiki/generations/<gen>/evidence/<page>.json   page record + the evidence it cites (captured spans)
    artifacts/wiki/generations/<gen>/site/             the HTML
    var/wiki/                                          packs, drafts, lock, last status (local)

A generation is written to a temporary folder, validated as a whole, then renamed into place and the pointer is
switched. A failed build leaves the previous generation current; status says whether it still matches the code.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from common import ROOT, business_rule_id_pattern, data_digest, rel, write_atomic
from wiki_evidence import current_span_hash, prohibited

SCHEMA_VERSION = "1.0"
PROMPT_VERSION = "wiki-page-v1"
WIKI = ROOT / "artifacts" / "wiki"
GENERATIONS = WIKI / "generations"
NARRATIVE = WIKI / "narrative"
CURRENT = WIKI / "current.json"
VAR = ROOT / "var" / "wiki"
LOCK = VAR / "build.lock"
LOCK_STALE_SECONDS = 30 * 60

PAGE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,120}$")
GEN_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")
CITE = re.compile(r"\(cite:(E-\d+)\)")
MAX_DIAGRAM_NODES = 40
# explanation drafts: bounded so a page stays readable and every sentence stays reviewable
MAX_SECTIONS, MAX_CLAIMS, MAX_CLAIM_CHARS, MAX_UNKNOWNS = 8, 40, 500, 15
SUPPORT = {"direct", "inference"}
FORBIDDEN_IN_CLAIMS = re.compile(r"```|<[a-zA-Z/!]|\]\(|^#|\bmermaid\b", re.M)


class Locked(RuntimeError):
    pass


@contextmanager
def build_lock():
    """One wiki build at a time. Independent of the core refresh lock: a wiki build never blocks a refresh."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        age = time.time() - LOCK.stat().st_mtime
        if age >= LOCK_STALE_SECONDS:
            LOCK.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise Locked(f"another wiki build is running; lock {rel(LOCK)}") from None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"pid {os.getpid()} since {time.strftime('%Y-%m-%dT%H:%M:%S')}")
    try:
        yield
    finally:
        LOCK.unlink(missing_ok=True)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def generation_id(snapshot_id: str) -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{snapshot_id[:8]}"


def current() -> dict | None:
    if not CURRENT.exists():
        return None
    pointer = json.loads(CURRENT.read_text(encoding="utf-8"))
    gen = GENERATIONS / pointer["generation"]
    return {**pointer, "dir": gen} if (gen / "registry.json").exists() else None


def current_registry() -> dict | None:
    cur = current()
    return json.loads((cur["dir"] / "registry.json").read_text(encoding="utf-8")) if cur else None


def page_record(generation_dir: Path, page_id: str) -> dict | None:
    path = generation_dir / "evidence" / f"{page_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# --------------------------------------------------------------------------- explanation drafts


def _known_tokens(record: dict) -> set[str]:
    """Identifiers a claim citing this record may name in backticks."""
    out = set()
    values = [record.get("symbol"), record.get("path")] + [v for v in record["facts"].values() if isinstance(v, str)]
    values += list((record["facts"].get("fields") or {}).keys()) + list((record["facts"].get("fields") or {}).values())
    values += record["facts"].get("decorators") or []
    for v in values:
        if not v:
            continue
        v = str(v)
        out.add(v)
        out |= set(re.split(r"\s*->\s*|\s+", v))
        out |= {p for p in re.split(r"[.:/#]", v) if p}
        out.add(Path(v).name)
        if " " in v and re.match(r"^(GET|POST|PUT|PATCH|DELETE) ", v):
            out.add(v.split(" ", 1)[1])
    if record["facts"].get("method") and record["facts"].get("path"):
        out.add(f"{record['facts']['method']} {record['facts']['path']}")
    return {t.strip() for t in out if t and t.strip()}


def validate_draft(draft: dict, pack: dict) -> list[str]:
    """Errors in an explanation draft against the evidence pack it was written from (empty = valid).

    A citation that resolves only proves the source exists: whether the sentence says what the source says is the
    claim review (sampled by a human in the pilot). What this rejects mechanically: a draft for other evidence, a
    claim with no evidence, evidence outside the pack, an identifier or rule id that the cited evidence does not
    contain (fabricated names), diagrams, links, HTML or headings inside claim text."""
    errors = []
    evidence = {e["id"]: e for e in pack["evidence"]}
    if draft.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION!r}")
    if draft.get("page_id") != pack["page_id"]:
        errors.append(f"page_id {draft.get('page_id')!r} is not the pack's {pack['page_id']!r}")
    if draft.get("input_fingerprint") != pack["input_fingerprint"]:
        errors.append("input_fingerprint differs from the pack: the evidence changed; re-run `wiki.py pack`")
    if not str(draft.get("generator") or "").strip():
        errors.append("generator is required (agent and model that wrote the draft)")
    # the pack may ask for shorter explanations (wiki level simple), never longer ones
    limits = {k: min(int((pack.get("limits") or {}).get(k) or cap), cap) for k, cap in
              (("sections", MAX_SECTIONS), ("claims", MAX_CLAIMS), ("claim_chars", MAX_CLAIM_CHARS),
               ("unknowns", MAX_UNKNOWNS))}
    sections = draft.get("sections")
    if not isinstance(sections, list) or not 1 <= len(sections) <= limits["sections"]:
        errors.append(f"sections: 1..{limits['sections']} required")
        sections = sections if isinstance(sections, list) else []
    rule_id = re.compile(rf"\b{business_rule_id_pattern()}\b")
    seen, total = set(), 0
    for s_i, section in enumerate(sections, 1):
        heading = str((section or {}).get("heading") or "").strip()
        if not heading or len(heading) > 80 or FORBIDDEN_IN_CLAIMS.search(heading):
            errors.append(f"section {s_i}: heading missing, too long or not plain text")
        claims = (section or {}).get("claims")
        if not isinstance(claims, list) or not claims:
            errors.append(f"section {s_i}: at least one claim")
            continue
        for claim in claims:
            total += 1
            cid = str(claim.get("id") or "")
            where = f"section {s_i} claim {cid or '?'}"
            if not re.fullmatch(r"C-\d+", cid) or cid in seen:
                errors.append(f"{where}: id must be C-<n> and unique")
            seen.add(cid)
            text = str(claim.get("text") or "").strip()
            if not text or len(text) > limits["claim_chars"]:
                errors.append(f"{where}: text missing or longer than {limits['claim_chars']} characters")
            if FORBIDDEN_IN_CLAIMS.search(text):
                errors.append(f"{where}: no code fences, HTML, links, headings or diagrams in claim text")
            if claim.get("support") not in SUPPORT:
                errors.append(f"{where}: support must be one of {sorted(SUPPORT)}")
            refs = claim.get("evidence_refs")
            if not isinstance(refs, list) or not refs:
                errors.append(f"{where}: no evidence_refs (a claim without evidence is not published; "
                              "put it under unknowns instead)")
                continue
            outside = [r for r in refs if r not in evidence]
            if outside:
                errors.append(f"{where}: evidence not in the pack: {outside[:3]}")
                continue
            cited = [evidence[r] for r in refs]
            known = set().union(*(_known_tokens(e) for e in cited))
            excerpts = "\n".join(e.get("excerpt") or "" for e in cited)
            for token in re.findall(r"`([^`]+)`", text):
                t = token.strip().rstrip("()")
                if t not in known and t not in excerpts:
                    errors.append(f"{where}: `{token}` does not appear in the evidence it cites")
            cited_rules = {e["symbol"] for e in cited if e["kind"] == "rule"}
            for rid in set(rule_id.findall(text)) - cited_rules:
                errors.append(f"{where}: names {rid} without citing rule:{rid}")
    if total > limits["claims"]:
        errors.append(f"{total} claims; at most {limits['claims']}")
    unknowns = draft.get("unknowns") or []
    if not isinstance(unknowns, list) or len(unknowns) > limits["unknowns"] or \
            any(not isinstance(u, str) or len(u) > 300 or FORBIDDEN_IN_CLAIMS.search(u) for u in unknowns):
        errors.append(f"unknowns: up to {limits['unknowns']} plain strings of at most 300 characters")
    return errors


def accept_draft(draft: dict, pack: dict) -> list[str]:
    errors = validate_draft(draft, pack)
    if not errors:
        stored = {**draft, "prompt_version": draft.get("prompt_version") or PROMPT_VERSION, "accepted_at": now(),
                  "pack_snapshot_id": pack["snapshot_id"]}
        write_atomic(NARRATIVE / f"{pack['page_id']}.json", json.dumps(stored, indent=2))
    return errors


def narrative(page_id: str, fingerprint: str) -> tuple[str, dict | None]:
    """("fresh", draft) when an accepted explanation was written for exactly this evidence, ("stale", None) when it
    was written for evidence that has since changed (never shown as current), ("absent", None) otherwise."""
    path = NARRATIVE / f"{page_id}.json"
    if not path.exists():
        return "absent", None
    draft = json.loads(path.read_text(encoding="utf-8"))
    return ("fresh", draft) if draft.get("input_fingerprint") == fingerprint else ("stale", None)


# --------------------------------------------------------------------------- generation validation


def validate_generation(gen_dir: Path, snapshot_id: str, exclude: list[str] | None = None) -> list[str]:
    """Whole-generation checks before the pointer moves: ids, parents, every citation resolves to captured evidence,
    evidence paths are allowed and still hash to what was captured, diagrams use only recorded edges."""
    errors = []
    registry = json.loads((gen_dir / "registry.json").read_text(encoding="utf-8"))
    ids = [p["page_id"] for p in registry["pages"]]
    if len(ids) != len(set(ids)):
        errors.append("duplicate page ids")
    known = set(ids)
    for entry in registry["pages"]:
        pid = entry["page_id"]
        if not PAGE_ID.match(pid):
            errors.append(f"{pid}: invalid page id")
        if entry.get("parent_id") and entry["parent_id"] not in known:
            errors.append(f"{pid}: parent {entry['parent_id']} is not a page")
        record = page_record(gen_dir, pid)
        md_path = gen_dir / "pages" / f"{pid}.md"
        if record is None or not md_path.exists():
            errors.append(f"{pid}: page record or Markdown missing")
            continue
        md = md_path.read_text(encoding="utf-8")
        if record["source_snapshot_id"] != snapshot_id:
            errors.append(f"{pid}: built from snapshot {record['source_snapshot_id']}, generation is {snapshot_id}")
        if record["content_digest"] != data_digest(md):
            errors.append(f"{pid}: Markdown does not match its content digest")
        evidence = record["evidence"]
        for local in set(CITE.findall(md)):
            gid = record["citations"].get(local)
            if gid is None or gid not in evidence:
                errors.append(f"{pid}: citation {local} does not resolve")
        for gid, ev in evidence.items():
            if ev.get("path"):
                if prohibited(ev["path"], exclude):
                    errors.append(f"{pid}: {gid} cites a prohibited path")
                elif not (ROOT / ev["path"]).is_file():
                    errors.append(f"{pid}: {gid} cites a missing file {ev['path']}")
                elif ev.get("verify") == "span" and current_span_hash(ev["path"], ev["start"], ev["end"]) != ev["hash"]:
                    errors.append(f"{pid}: {gid} changed while the wiki was built ({ev['path']}:{ev['start']})")
        for diagram in record.get("diagrams") or []:
            if len(diagram.get("nodes") or []) > MAX_DIAGRAM_NODES:
                errors.append(f"{pid}: diagram {diagram['id']} exceeds {MAX_DIAGRAM_NODES} nodes")
            for edge in diagram.get("edges") or []:
                if edge["evidence"] not in evidence:
                    errors.append(f"{pid}: diagram {diagram['id']} edge without recorded evidence")
        for claim in record.get("claims") or []:
            if not claim.get("evidence_refs") or any(r not in evidence for r in claim["evidence_refs"]):
                errors.append(f"{pid}: claim {claim.get('id')} cites evidence the page does not carry")
    return errors


# --------------------------------------------------------------------------- publication


def _replace_dir(src: Path, dst: Path) -> None:
    for attempt in range(10):     # Windows refuses the rename while a scanner briefly holds a file open
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.3 * (attempt + 1))


def publish(tmp_dir: Path, gen_id: str, snapshot: dict, keep: int) -> Path:
    final = GENERATIONS / gen_id
    _replace_dir(tmp_dir, final)
    pointer = {"generation": gen_id, "snapshot_id": snapshot["snapshot_id"],
               "source_state_digest": snapshot["source_state_digest"], "base_commit": snapshot["base_commit"],
               "working_tree": snapshot["working_tree"], "published_at": now(), "schema_version": SCHEMA_VERSION}
    write_atomic(CURRENT, json.dumps(pointer, indent=2))
    write_atomic(WIKI / "index.html",
                 f'<!doctype html><meta charset="utf-8"><title>Repository wiki</title>'
                 f'<meta http-equiv="refresh" content="0; url=generations/{gen_id}/site/index.html">'
                 f'<a href="generations/{gen_id}/site/index.html">Open the repository wiki</a>\n')
    prune(keep, gen_id)
    return final


def prune(keep: int, current_id: str) -> list[str]:
    """Drop old generations beyond `keep` (never the current one) and leftovers of interrupted builds."""
    removed = []
    if not GENERATIONS.is_dir():
        return removed
    gens = sorted((p for p in GENERATIONS.iterdir() if p.is_dir() and GEN_ID.match(p.name)), key=lambda p: p.name)
    for old in gens[:-max(keep, 1)]:
        if old.name != current_id:
            shutil.rmtree(old, ignore_errors=True)
            removed.append(old.name)
    for tmp in GENERATIONS.glob(".tmp-*"):
        if time.time() - tmp.stat().st_mtime > 3600:
            shutil.rmtree(tmp, ignore_errors=True)
    return removed


def write_status(status: dict) -> None:
    """The last freshness check: var/wiki/status.json for tools, artifacts/wiki/status.js for the page banner."""
    write_atomic(VAR / "status.json", json.dumps(status, indent=2))
    banner = {k: status.get(k) for k in ("state", "checked_at", "generation", "stale_pages", "moved_pages", "new_pages",
                                         "removed_pages", "core", "verified_snapshot_id")}
    write_atomic(WIKI / "status.js", "window.WIKI_STATUS = " + json.dumps(banner) + ";\n")


def retained_generations():
    """Read-only status. Quarantine is local to this checkout and excluded from source snapshots."""
    cur = current()
    if not cur or not GEN_ID.fullmatch(cur["generation"]):
        raise ValueError("no valid current generation")
    rows = []
    for base in (GENERATIONS, VAR / "quarantine"):
        if base.resolve() != base:
            raise ValueError("linked generation storage")
        if not base.exists():
            continue
        for path in sorted(base.iterdir()):
            if not GEN_ID.fullmatch(path.name):
                continue
            size = 0
            if path.is_symlink() or not path.is_dir() or not (path/"registry.json").is_file():
                raise ValueError("linked or invalid generation")
            for item in path.rglob("*"):
                if item.is_symlink() or item.resolve() != item or item.name == ".git":
                    raise ValueError("linked or nested generation")
                if item.is_file():
                    size += item.stat().st_size
            rows.append(dict(generation=path.name, current=cur["generation"]==path.name,
                             quarantined=base != GENERATIONS, bytes=size,
                             age_days=int((time.time()-path.stat().st_mtime)//86400)))
    return rows


def retain(name, action, days=30):
    """Move a single expired generation or restore it. Never replace a destination."""
    import git_inventory
    if action not in ("quarantine","restore") or days < 1 or not GEN_ID.fullmatch(name):
        raise ValueError("invalid retention request")
    if any(p.is_symlink() or p.resolve() != p for p in (CURRENT, VAR, LOCK, GENERATIONS)):
        raise ValueError("linked state")
    if LOCK.exists() or (ROOT/"var/context/refresh.lock").exists():
        raise Locked("refresh or publication active")
    with build_lock():
        rows = [r for r in retained_generations() if r["generation"] == name]
        if len(rows) != 1 or rows[0]["current"]:
            raise ValueError("active, missing or conflicting generation")
        row = rows[0]
        if row["quarantined"] != (action == "restore") or (action == "quarantine" and row["age_days"] < days):
            raise ValueError("generation not eligible")
        source, destination = GENERATIONS/name, VAR/"quarantine"/name
        if action == "restore":
            source, destination = destination, source
        report = git_inventory.inventory(ROOT) if shutil.which("git") else {"git":False}
        if report["git"]:
            import subprocess
            if report["conflicts"] or report["operations"] or subprocess.check_output(
                    ["git","ls-files","-z","--",str(source),str(destination)],cwd=ROOT):
                raise ValueError("tracked generation or Git operation active")
        elif any((p/".git").exists() for p in (ROOT, *ROOT.parents)):
            raise ValueError("cannot verify Git state")
        if destination.exists() or destination.is_symlink():
            raise ValueError("destination already exists")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Preview or quarantine expired generated wiki data")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--quarantine")
    group.add_argument("--restore")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    try:
        if args.quarantine or args.restore:
            retain(args.quarantine or args.restore, "restore" if args.restore else "quarantine", args.days)
        print(json.dumps(retained_generations(), indent=2))
    except (Locked, ValueError, OSError) as exc:
        parser.error(str(exc))
