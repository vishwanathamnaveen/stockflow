"""Disposable public fixtures. The application revision and tests belong only to this benchmark."""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tempfile
from xml.etree import ElementTree

KIT = Path(__file__).resolve().parents[2]
BASE = "2422397970ed28d12c78e21eee9a3cf79df521bf"
CONTROL = "7725c6f24740bd3a500a47ee06297c09a2df0877"
UPSTREAM = "https://github.com/apache/dolphinscheduler.git"
MODULES = ("dolphinscheduler-api", "dolphinscheduler-dao")
CASES = {
    "DS-106": (
        "eeee51aa19f49ac9e46e06d6a06d8c43eadf7c13",
        "Return typed project parameter and preference read results. Keep the existing API response shape, "
        "pagination and project view-permission checks. A missing parameter or one belonging to a different "
        "project should report the existing not-found error. Unconfigured project preferences should return "
        "a successful empty result. Leave writes unchanged.",
        "ProjectPreferenceDaoTest,ProjectParameterControllerTest,ProjectPreferenceControllerTest,"
        "ProjectParameterServiceTest,ProjectPreferenceServiceTest",
    ),
    "DS-107": (
        "0d4e909cb4107e07ac64ef0f7a6db67e39181a41",
        "Retire the unused direct user grants for Kubernetes namespaces. Remove obsolete lookups for personally "
        "granted and ungranted namespaces, the user-to-namespace relation accesses and stale test references. "
        "Preserve the existing namespace operations, project-based authorization and database tables.",
        "K8sNamespaceMapperTest,K8sNamespaceResourcePermissionCheckTest,K8sNamespaceControllerTest,"
        "K8SNamespaceServiceTest,UsersServiceTest",
    ),
}


def run(folder, *command, **options):
    start = time.monotonic()
    subprocess.run(command, cwd=folder, check=True, **options)
    return round(time.monotonic() - start, 3)


def prepare(work):
    work.mkdir()
    source = work / "public"
    run(work, "git", "init", "-q", source)
    run(source, "git", "config", "core.autocrlf", "false")
    run(source, "git", "fetch", "-q", "--depth=2", UPSTREAM, BASE, *(v[0] for v in CASES.values()))
    run(source, "git", "checkout", "-q", "--detach", BASE)
    for name, (rev, _, _) in CASES.items():
        patch = work / (name + ".diff")
        with patch.open("wb") as output:
            run(source, "git", "diff", "--no-renames", rev + "^", rev, "--", *MODULES, stdout=output)
        run(source, "git", "apply", "--check", patch)
    if sys.platform == "linux":
        return
    # Keep application dependencies out of the Python environment and graph inputs.
    app = work / "app"
    app.mkdir()
    for module in MODULES:
        shutil.copytree(source / module, app / module)
    registry = app / "config/services.yaml"
    registry.parent.mkdir()
    registry.write_text("services:\n" + "".join(
        f"  {m}:\n    path: {m}\n    package: src/main/java\n" for m in MODULES), encoding="utf-8")
    # Install both releases against the same application and locked toolchain.
    # Fetch only the pinned public control into a disposable checkout.
    prior = work / "kit-before"
    run(work, "git", "init", "-q", prior)
    run(prior, "git", "config", "core.autocrlf", "false")
    remote = subprocess.check_output(["git", "remote", "get-url", "origin"], cwd=KIT, text=True).strip()
    run(prior, "git", "fetch", "-q", "--depth=1", remote, CONTROL)
    run(prior, "git", "checkout", "-q", "--detach", CONTROL)
    shutil.copytree(app, work / "uninstalled")
    run(prior, sys.executable, "install.py", app, "--apply", "--no-dashboard", "--no-discover")
    app.rename(work / "control")
    (work / "uninstalled").rename(app)
    run(KIT, sys.executable, "install.py", app, "--apply", "--no-dashboard", "--no-discover")
    run(app, sys.executable, "scripts/setup_toolchain.py", "--venv", work / "env", "--installer", "pip")


def graphs(work):
    app = work / "app"
    exe = work / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    os.environ.update(PATH=str(exe.parent) + os.pathsep + os.environ["PATH"],
                      HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1")
    refresh = (exe, "tools/context/refresh.py")
    edit = (*refresh, "--stale", "--incremental-topology")
    check = (*refresh, "--check", "--analysis")
    app.rename(work / "candidate")
    for arm in ("control", "candidate"):
        (work / arm).rename(app)
        print("Preparing", arm, flush=True)
        run(app, *refresh, "--stale")
        run(app, *edit)
        run(app, *check)
        run(app, exe, Path(__file__).resolve(), "queries", arm)
        app.rename(work / arm)
    mismatches = []
    pending = app / "var/context/aggregate-pending.json"
    receipt = app / "var/context/snapshot.json"
    # Alternate order and restore each run at its original absolute path.
    trials = [(name, arm) for i, name in enumerate(CASES)
              for arm in (("control", "candidate") if i % 2 == 0 else ("candidate", "control"))]
    for name, arm in trials:
        control = arm == "control"
        shutil.copytree(work / arm, app)
        print("Running", name, arm, flush=True)
        run(app, "git", "apply", work / (name + ".diff"))
        seconds = run(app, *edit)
        snapshot = json.loads(receipt.read_bytes())
        metrics = snapshot["refreshed"].get("topology")
        recovery = 0
        fallback = snapshot["refreshed"].get("topology_fallback")
        if metrics is None:
            # A successful aggregate fallback has no local topology of this revision.
            # Check that result, then explicitly update the local store before comparing.
            print("REPLAY_FALLBACK", json.dumps(dict(case=name, edit_s=seconds, reason=fallback,
                  semantic=snapshot["semantic_index"])), flush=True)
            run(app, *check)
            recovery = run(app, *edit)
            rebuilt = json.loads(receipt.read_bytes())
            metrics = rebuilt["refreshed"].get("topology")
            if not metrics:
                raise SystemExit(f"No local topology after recovery for {name} ({arm})")
        run(app, *check, "--incremental-topology")
        noop = run(app, *edit)
        deferred = pending.is_file()
        started = time.monotonic()
        completion = subprocess.run([*refresh, "--stale"], cwd=app, check=True, stdout=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace")
        sync = round(time.monotonic() - started, 3)
        print(completion.stdout, flush=True)
        reused = "Aggregate: verified local topology" in completion.stdout
        shared = json.loads(receipt.read_bytes())
        if not control and (fallback or not reused):
            mismatches.append(name + " (unexpected extraction)")
        if (not control and not deferred) or pending.exists():
            mismatches.append(name + " (incorrect publication state)")
        if not control and (not metrics.get("indexed") or metrics.get("repository_resolution") is not False):
            mismatches.append(name + " (unverified scoped resolution)")
        run(app, *check)
        print("REPLAY_CONTROL" if control else "REPLAY_RESULT", json.dumps(dict(
              case=name, edit_s=seconds, noop_s=noop, sync_s=sync,
              recovery_s=recovery, fallback=fallback, sync_reused=reused, passes=metrics["passes"],
              deferred=deferred, edit_stages=snapshot["stages"], sync_stages=shared["stages"],
              mode=metrics["mode"], gaps=metrics["gaps"], indexed=metrics.get("indexed"),
              broad=metrics.get("repository_resolution"), semantic=snapshot["semantic_index"])), flush=True)
        app.rename(work / (name + "-" + arm))
    for name in CASES:
        # Baseline graph mismatches are measured defects. Only the candidate
        # must match both clean references. Compare after all timed trials.
        (work / (name + "-control")).rename(app)
        run(app, exe, Path(__file__).resolve(), "control", name)
        app.rename(work / (name + "-control"))
        (work / (name + "-candidate")).rename(app)
        # A mismatch on one story must fail this job without suppressing
        # evidence from the next independent warm checkout.
        try:
            run(app, exe, Path(__file__).resolve(), "compare", name)
        except subprocess.CalledProcessError:
            mismatches.append(name)
        finally:
            app.rename(work / (name + "-candidate"))
    if mismatches:
        raise SystemExit("Topology comparison failed for " + ", ".join(mismatches))


def published(name):
    """Compare the actual shared artifact to a separate native build, outside refresh timing."""
    from qualify_topology import facts, compare
    import graph_state
    exe = shutil.which("graphify")
    def load(folder):
        data = json.loads((folder / "graph.json").read_bytes())
        rows = json.loads((folder / "manifest.json").read_bytes())
        return facts(dict(files=rows, nodes=data["nodes"], edges=data["links"]))
    with tempfile.TemporaryDirectory(prefix="native-check-") as work:
        excludes = [v for pattern in graph_state.DOC_EXCLUDES for v in ("--exclude", pattern)]
        run(Path.cwd(), exe, "extract", ".", "--out", work, "--code-only", *excludes)
        stage = Path(work) / "graphify-out"
        run(Path.cwd(), exe, "cluster-only", ".", "--no-label", "--graph", str(stage / "graph.json"))
        left = load(stage)
    right = load(Path("graphify-out"))
    print("REPLAY_PUBLISHED", json.dumps(dict(case=name, counts=compare(left, right),
          exact=left == right)), flush=True)
    return left == right


def inspect(mode):
    sys.path[:0] = [str(Path.cwd() / "tools/context"), str(KIT / "audit")]
    if mode == "queries":
        import semantic_index as si
        index, docs, meta, _ = si._loaded()
        assert index.d == 384 and index.ntotal == len(docs) and meta["model"] == "BAAI/bge-small-en-v1.5"
        for name, (_, query, _) in CASES.items():
            hits = si.search(query, k=100, types=si.SEED_TYPES)
            paths = list(dict.fromkeys(link["file"] for h in hits for link in h["links"] if link.get("file")))
            assert paths
            print("REPLAY_QUERY", json.dumps(dict(case=name, arm=sys.argv[2], model=meta["model"], docs=len(docs),
                  revision=meta["encoder"].get("revision"), files=paths[:10])), flush=True)
        return
    import topology
    from qualify_topology import facts, compare
    cached = topology.store.load(Path.cwd() / "var/context/topology" / topology.DB)
    fresh = topology.refresh(Path.cwd(), Path.cwd(), clean=True)["snapshot"]
    left, right = facts(fresh), facts(cached)
    same_gaps = fresh["meta"]["gaps"] == cached["meta"]["gaps"]
    details = {}
    for label, diff in (("missing", left["links"] - right["links"]),
                        ("extra", right["links"] - left["links"])):
        details[label] = dict(relations=Counter(row[2] for row in diff.elements()),
                              source_files=len({row[3] for row in diff}))
    if mode == "control":
        print("REPLAY_BASELINE", json.dumps(dict(case=sys.argv[2], revision=CONTROL,
              counts=compare(left, right), same_gaps=same_gaps)), flush=True)
        return
    print("REPLAY_PARITY", json.dumps(dict(case=sys.argv[2], counts=compare(left, right),
          same_gaps=same_gaps, link_differences=details)), flush=True)
    exported = published(sys.argv[2])
    if not exported or left != right or not same_gaps:
        raise SystemExit("Incremental output differs from a clean graph")


def tests(work):
    env = os.environ.copy()
    run(work, "mvn", "--version", env=env)
    failures = []
    for name, (_, _, classes) in CASES.items():
        app = work / name
        run(work, "git", "clone", "-q", "--no-hardlinks", work / "public", app)
        run(app, "git", "apply", work / (name + ".diff"))
        try:
            elapsed = run(app, "mvn", "-B", "-ntp", "-pl", MODULES[0], "-am", "-Dspotless.skip=true",
                          "-Djacoco.skip=true", "-Danalyze.skip=true", "-Dsurefire.failIfNoSpecifiedTests=false",
                          "-DfailIfNoTests=false", "-Dtest=" + classes, "test", env=env)
        except subprocess.CalledProcessError:
            failures.append(name)
            elapsed = None
        suites = [ElementTree.parse(p).getroot() for m in MODULES for p in
                  (app / m / "target/surefire-reports").glob("TEST-*.xml")]
        totals = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "skipped", "errors", "failures")}
        missing = set(classes.split(",")) - {s.get("name").split(".")[-1] for s in suites}
        print("REPLAY_TESTS", json.dumps(dict(case=name, seconds=elapsed, missing=sorted(missing), **totals)), flush=True)
        if missing or not totals["tests"] or any(totals[k] for k in ("skipped", "errors", "failures")):
            failures.append(name)
    if failures:
        raise SystemExit("Check test results for " + ", ".join(sorted(set(failures))))


if __name__ == "__main__":
    action = sys.argv[1]
    if action in ("queries", "compare", "control"):
        inspect(action)
    else:
        {"prepare": prepare, "tests": tests, "graphs": graphs}[action](Path(os.environ["RUNNER_TEMP"]) / "public-ds")
