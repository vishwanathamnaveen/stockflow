"""Local receipts for a complete, separate repository graph and generated report backups."""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from datetime import date
from fnmatch import fnmatchcase
from pathlib import Path

from common import (GRAPH_ONLY_SUFFIXES, KIT_PARTS, data_digest, normalized_md5, once_per_inspection, scanned_paths, source_extensions,
                    LOCAL_STATE, ROOT, build_config_hash, code_targets, graph_root_matches,
                    load_json, rel, service_dir, write_atomic)

RECEIPT = LOCAL_STATE / "aggregate.json"
PENDING = LOCAL_STATE / "aggregate-pending.json"


def pending():
    return PENDING.exists() or PENDING.is_symlink()


def digest(path: Path):
    if path.resolve() != path.absolute() or not path.is_file():
        raise ValueError(f"missing or linked graph artifact {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tracked():
    return (ROOT / "config/services.yaml").is_file() and bool(code_targets())


def separate():
    return tracked() and all(service_dir(name).resolve() != ROOT for name in code_targets())


def manifest(folder):
    return {k.replace("\\", "/"): v for k, v in load_json(folder / "manifest.json").items()}


def publish_staged(out, stage, companions):
    """Commit graph.json last. Restore its previous companions if a file replacement fails."""
    replaced = []
    with tempfile.TemporaryDirectory(dir=stage, ignore_cleanup_errors=True) as undo:
        try:
            for name in companions:
                source, target = stage / name, out / name
                if not source.is_file():
                    continue
                if target.is_symlink():
                    raise ValueError(f"linked graph artifact {target}")
                saved = Path(undo) / name if target.exists() else None
                if saved:
                    shutil.copyfile(target, saved)
                write_atomic(target, source.read_bytes())
                replaced.append((target, saved))
            write_atomic(out / "graph.json", (stage / "graph.json").read_bytes())
        except BaseException as failure:
            for target, saved in reversed(replaced):
                try:
                    if saved:
                        write_atomic(target, saved.read_bytes())
                    else:
                        target.unlink(missing_ok=True)
                except OSError as exc:
                    failure.add_note(f"Could not restore {target}: {exc}")
            raise


# Shared with the Graphify CLI. Do not copy provider-specific package or language lists.
DOC_EXCLUDES = ("*.md", "*.mdx", "*.qmd", "*.skill", "*.yml", "*.yaml", ".venv-context/**", "**/.venv-context/**")
POLICY = {".graphifyignore", ".graphifyrc", ".gitignore"}


@once_per_inspection
def native_inputs():
    """Cover provider inputs outside the kit's adapter inventory.

    Conservative membership: a possible new Graphify input costs one refresh even if a
    repository ignore would filter it. Do not run detect(), which writes scan caches.
    Group by owning target so an unrelated change never dirties every leaf.
    """
    from graphify.detect import FileType, classify_file, is_resolution_input
    root_depth = len(ROOT.parts)
    folders = {service_dir(name).parts[root_depth:]: name for name in code_targets()}
    omitted = tuple(k + "/" for k in KIT_PARTS)
    adapter_suffixes = source_extensions() | set(GRAPH_ONLY_SUFFIXES)
    groups, policies = {}, {}
    local_ignore = ROOT / ".git/info/exclude"
    if local_ignore.is_file() and not local_ignore.is_symlink():
        policies[".git/info/exclude"] = normalized_md5(local_ignore)
    for path in scanned_paths(ROOT):
        parts = path.parts[root_depth:]
        name = "/".join(parts)
        if name.startswith(omitted) or name in KIT_PARTS or path == RECEIPT:
            continue
        if path.name in POLICY:
            if not path.is_symlink():
                policies[name] = normalized_md5(path)
            continue
        owner = next((folders[parts[:i]] for i in range(len(parts)-1, -1, -1) if parts[:i] in folders), "overall")
        if owner != "overall" and path.suffix.lower() in adapter_suffixes:
            continue  # already checked by graph_freshness against normalized source_hashes
        if any(fnmatchcase(name, p) for p in DOC_EXCLUDES) or path.is_symlink() or not path.is_file():
            continue
        if is_resolution_input(path) or classify_file(path) == FileType.CODE:
            groups.setdefault(owner, {})[name] = normalized_md5(path)
    return {"policy": data_digest(policies), "groups": {k: data_digest(v) for k, v in groups.items()}}


@once_per_inspection
def inventory():
    """Bind the aggregate to the actual named outputs, including additions, removals and moves."""
    return dict(format=2, config=build_config_hash(), overall=digest(ROOT / "graphify-out/graph.json"),
                leaves={name: [rel(service_dir(name)), digest(service_dir(name) / "graphify-out/graph.json")]
                        for name in code_targets()}, native=native_inputs())


def freshness():
    if not tracked():
        return None
    try:
        if RECEIPT.resolve() != RECEIPT or not graph_root_matches(ROOT):
            raise ValueError("invalid aggregate location")
        saved, now = load_json(RECEIPT), inventory().copy()
        if saved == now and not pending():
            return {"state": "fresh"}
        old, current = saved.pop("native", {}), now.pop("native")
        if saved.get("format") != now["format"] or old.get("policy") != current["policy"]:
            return {"state": "stale", "reason": "graph scan policy or format changed",
                    "full": True, "reconcile": saved == now, "native_changed": sorted(code_targets())}
        before, after = old["groups"], current["groups"]
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        if pending():
            return {"state": "stale", "pending": True, "native_changed": changed,
                    "reason": "aggregate deferred during local analysis"}
        return {"state": "stale", "native_changed": changed, "reuse": saved == now,
                "reconcile": bool(changed) and saved == now,
                "reason": "native graph inputs changed" if changed else "graph contents or registered targets changed"}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {"state": "stale", "reason": "missing or unreadable graph receipt or graph",
                "native_changed": sorted(code_targets()), "full": True}


def publish():
    if RECEIPT.resolve() != RECEIPT:
        raise ValueError("linked aggregate receipt")
    write_atomic(RECEIPT, json.dumps(inventory(), sort_keys=True))
    if pending():
        if PENDING.resolve() != PENDING or PENDING.is_symlink():
            raise ValueError("linked aggregate marker")
        PENDING.unlink()


# Graphify creates dated backups of protected graphs. Never claim pre-existing folders,
# manual or semantic graphs, unknown files, or anything which has changed since creation.
BACKUP_NAMES = {"graph.json", "manifest.json", "GRAPH_REPORT.md", ".graphify_analysis.json",
                ".graphify_labels.json", "graph.html"}
MARKER = ".brownfield-archive.json"


def backup_candidate(out, graph):
    folder = out / date.today().isoformat()
    names = (graph.get("graph") or {}).get("community_names") or {}
    if (folder.exists() or folder.is_symlink() or (out / ".graphify_semantic_marker").exists()
            or names.get("tool") != "tools/context/community_names.py"
            or set((names.get("named_by") or {}).values()) - {"derived"}):
        return None
    return folder, digest(out / "graph.json")


def _members(folder):
    files = {p.name: p for p in folder.iterdir() if p.name != MARKER}
    if not {"graph.json", "GRAPH_REPORT.md"} <= files.keys() <= BACKUP_NAMES:
        raise ValueError("unrecognized backup")
    return {name: digest(p) for name, p in files.items()}


def remember_backup(candidate):
    if not candidate:
        return
    folder, prior = candidate
    try:
        members = _members(folder)
        marker = folder / MARKER
        if members["graph.json"] == prior and not marker.exists() and not marker.is_symlink():
            write_atomic(marker, json.dumps({"format": 1, "files": members}))
    except (OSError, ValueError):
        return  # backups can be disabled or partial


def retain(out, keep):
    if keep is None or keep < 0 or out.resolve() != out or not out.is_dir():
        return 0
    removed = 0
    for folder in sorted(out.iterdir(), reverse=True):
        marker = folder / MARKER
        try:
            if (date.fromisoformat(folder.name).isoformat() != folder.name or marker.resolve() != marker
                    or not marker.is_file()):
                continue
            members = _members(folder)
            if load_json(marker) != {"format": 1, "files": members}:
                continue
            if keep:
                keep -= 1
                continue
            for name in members:
                (folder / name).unlink()
            marker.unlink()
            folder.rmdir()
            removed += 1
        except (OSError, ValueError):
            continue
    return removed
