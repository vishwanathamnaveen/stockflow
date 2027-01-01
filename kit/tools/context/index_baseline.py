"""Seed a checkout with a private, trusted CI copy of the graph and semantic index.

    python tools/context/index_baseline.py export /private/seed.zip --project ORG/REPO
    python tools/context/index_baseline.py restore /private/seed.zip --project ORG/REPO --sha256 PIN
    python tools/context/refresh.py --check

Obtain PIN from the protected job separately from the download. A digest supplied
by the archive distributor is not authorization. The archive contains private
source excerpts. Never commit it. No workflow, suite, quality or approval state
is restored. The caller still runs normal freshness and release checks.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

from common import (CONTEXT_ENGINE_VERSION, LOCAL_STATE, ROOT, RefreshLocked, build_config_hash,
                    business_rule_files, code_targets, config_files, doc_paths, git, inspection, load_json,
                    refresh_lock, registry, service_dir, source_state_files)
import semantic_index
from semantic_corpus import content, fingerprint
import service_graph


def _version(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


@inspection()
def identity(project):
    if not project.strip():
        raise ValueError("a stable project identifier is required")
    # Coverage is an enrichment input. It belongs to a specific test job and
    # cannot be detached from the graph, or copied as evidence into another.
    quality = ROOT / "var/quality"
    if quality.resolve() != quality or (quality.exists() and (not quality.is_dir() or any(quality.iterdir()))):
        raise ValueError("use a clean analysis checkout without local quality reports")
    stamp = ROOT / ".claude/brownfield-kit.json"
    kit = load_json(stamp) if stamp.is_file() else {}
    kit.pop("installed", None)
    inputs = {ROOT / p for p in source_state_files()}
    inputs.update(service_graph.input_files())
    inputs.update(doc_paths())
    inputs.update(business_rule_files())
    for name in registry():
        inputs.update(config_files(name))
    inputs.update((ROOT / "tools/context").glob("*.py"))
    inputs.add(ROOT / "scripts/graphify_all.py")
    sources = {}
    for path in sorted(inputs):
        if path.resolve() != path.absolute() or not path.is_relative_to(ROOT):
            raise ValueError("baseline requires checkout-local inputs")
        sources[path.relative_to(ROOT).as_posix()] = content(path)
    model = semantic_index.settings()["model"]
    encoder = semantic_index.encoder_profile(model)
    if not encoder.get("local") and not encoder.get("revision"):
        raise ValueError("pin or cache the embedding model revision before using a baseline")
    runtime = {name: _version(name) for name in ("graphifyy", "faiss-cpu", "numpy", "tree-sitter")}
    return fingerprint({
        "format": 1, "project": project, "origin": git("remote", "get-url", "origin"),
        "revision": git("rev-parse", "HEAD"), "sources": sources, "kit": kit,
        "engine": CONTEXT_ENGINE_VERSION, "config": build_config_hash(),
        "model": model, "encoder": encoder, "embedding": semantic_index.EMBED_VERSION,
        "runtime": runtime, "python": list(sys.version_info[:2]), "byteorder": sys.byteorder,
    })


def _paths(overall):
    """Only fixed destinations from local configuration can be written."""
    paths = {f"graphs/semantic/{name}" for name in
             ("meta.json", "docs.jsonl", "index.faiss", "vectors.npy", "sources.json")}
    paths.add("graphs/service-graph.json")
    directories = {service_dir(service) for service in code_targets()}
    if overall:
        paths.add("var/context/aggregate.json")
        directories.add(ROOT)
    for base in directories:
        if base.resolve() != base.absolute() or not base.is_relative_to(ROOT):
            raise ValueError("baseline requires checkout-local targets")
        directory = (base / "graphify-out").relative_to(ROOT)
        for name in ("graph.json", "manifest.json", ".graphify_build.json", "GRAPH_REPORT.md"):
            paths.add((directory / name).as_posix())
    return sorted(paths)


def _local(name):
    path = ROOT / name
    if not path.is_relative_to(ROOT) or path.resolve() != path.absolute() or path.is_symlink():
        raise ValueError("linked or external baseline destination")
    return path


def _verify():
    import refresh
    report = refresh.status(refresh.targets())
    # The knowledge-base index has independent inputs and is never transferred.
    report.pop("knowledge-base", None)
    if refresh.is_stale(report, coverage=False):
        raise ValueError("baseline graph or semantic index is stale")


def export(path, project):
    before = identity(project)
    _verify()
    overall = (ROOT / 'graphify-out/graph.json').is_file()
    paths = _paths(overall)
    # An interrupted export never replaces an existing archive.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "seed.zip"
        with zipfile.ZipFile(stage, 'w', compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("baseline.json", json.dumps(dict(identity=before, overall=overall)))
            for name in paths:
                archive.write(_local(name), name)
        if before != identity(project):
            raise ValueError("inputs moved during export")
        stage.chmod(0o600)
        digest = content(stage)
        # Exclusive creation prevents accidental replacement of unrelated files.
        os.link(stage, path)
    return dict(sha256=digest, files=len(paths))


def restore(path, project, pin):
    with tempfile.TemporaryDirectory(dir=LOCAL_STATE) as tmp:
        work = Path(tmp)
        # Only inspect a private, already verified copy, never a mutable remote path.
        private = work / "seed.zip"
        shutil.copyfile(path, private)
        if not pin or content(private) != pin.lower():
            raise ValueError("archive differs from the trusted CI digest")
        with zipfile.ZipFile(private) as archive:
            manifest = json.loads(archive.read("baseline.json"))
            if manifest["identity"] != identity(project):
                raise ValueError("foreign or incompatible baseline")
            paths = _paths(manifest["overall"])
            if sorted(archive.namelist()) != sorted(["baseline.json", *paths]):
                raise ValueError("unexpected or missing baseline entries")
            staged = {}
            for number, name in enumerate(paths):
                target = _local(name)
                staged[target] = work / f"new-{number}"
                with archive.open(name) as source, staged[target].open("wb") as dest:
                    shutil.copyfileobj(source, dest)
                if name.endswith("/graphify-out/graph.json") or name == "graphify-out/graph.json":
                    marker = _local(str(Path(name).parent / ".graphify_root"))
                    staged[marker] = work / f"marker-{number}"
                    staged[marker].write_text(".", encoding="utf-8")
        previous = {}
        try:
            # Publish semantic metadata last, using local copies rather than writable hard links.
            for n, target in enumerate(sorted(staged, key=lambda p: p.name == "meta.json")):
                target.parent.mkdir(parents=True, exist_ok=True)
                backup = work / f"original-{n}" if target.exists() else None
                if backup:
                    os.replace(target, backup)
                previous[target] = backup
                os.replace(staged[target], target)
            semantic_index._loaded.cache_clear()
            _verify()
            if manifest["identity"] != identity(project):
                raise ValueError("inputs moved during restore")
        except BaseException:
            for target, backup in reversed(previous.items()):
                if backup:
                    os.replace(backup, target)
                else:
                    target.unlink(missing_ok=True)
            semantic_index._loaded.cache_clear()
            raise
    return dict(restored=len(paths))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["export", "restore"])
    parser.add_argument("archive", type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--sha256")
    args = parser.parse_args(argv)
    path = Path(os.path.abspath(args.archive))
    if path.resolve() != path or path.is_relative_to(ROOT) or LOCAL_STATE.resolve() != LOCAL_STATE:
        parser.error("use an unlinked archive outside the checkout and local private state")
    if args.action == "restore" and not args.sha256:
        parser.error("restore requires --sha256 from trusted CI")
    try:
        with refresh_lock():
            result = (export(path, args.project) if args.action == "export"
                      else restore(path, args.project, args.sha256))
        print(json.dumps(result))
    except (RefreshLocked, ValueError, OSError, zipfile.BadZipFile, KeyError) as error:
        print(f"baseline unavailable: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
