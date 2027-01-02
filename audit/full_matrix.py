"""Run the complete kit test inventory in a disposable locked installation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "https://raw.githubusercontent.com/sourcegraph/scip/d92b944f412fa49ffcd2bd246ed3be5b34d2da2f/scip.proto"
DIGEST = "b38021b65ef90cbbf6af9c829ff75192859ad9b5da05439ef154bea4ceb2bf03"


def descriptor(base):
    # Descriptor tooling is test-only. Do not change the application's dependency lock.
    folder = base / "schema"
    folder.mkdir()
    with urllib.request.urlopen(SCHEMA, timeout=45) as response:
        raw = response.read()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise RuntimeError("Unexpected SCIP schema")
    (folder / "scip.proto").write_bytes(raw)
    subprocess.run([sys.executable, "-m", "pip", "install", "--only-binary=:all:",
                    "grpcio-tools==1.86.1", "protobuf==7.37.1"], check=True)
    path = folder / "scip.desc"
    subprocess.run([sys.executable, "-m", "grpc_tools.protoc", "-I.", "--descriptor_set_out=scip.desc",
                    "scip.proto"], cwd=folder, check=True)
    return path


def run(base):
    app = base / "app with spaces"
    app.mkdir()
    subprocess.run([sys.executable, ROOT / "install.py", app, "--apply", "--no-dashboard"],
                   check=True, stdout=subprocess.DEVNULL)
    cmd = [sys.executable, "scripts/setup_toolchain.py", "--installer", "pip", "--venv", base / "env"]
    env = dict(os.environ, HF_HOME=str(base / "hub"), PIP_ONLY_BINARY=":all:")
    subprocess.run(cmd + ["--diagnostics"], cwd=app, env=env, check=True)
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1")
    subprocess.run(cmd + ["--check"], cwd=app, env=env, check=True)
    exe = base / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env.update(SCIP_DESCRIPTOR=str(descriptor(base)), PYTHONDONTWRITEBYTECODE="1",
               PATH=str(exe.parent) + os.pathsep + env["PATH"])
    # Make protobuf available to the optional reader only, without shadowing any locked package.
    import google.protobuf
    extra = base / "extra"
    import shutil
    shutil.copytree(Path(google.protobuf.__file__).parent, extra / "google/protobuf")
    env.update(PYTHONPATH=str(extra), PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION="python")
    results = {}
    bad = False
    names = {}
    for label, cwd, path in (("source", ROOT, "kit/reference-tests"), ("audit", ROOT, "audit"),
                             ("installed", app, "tools/context/reference-tests")):
        report = base / (label + ".xml")
        status = subprocess.run([exe, "-m", "pytest", "-q", "-ra", "--tb=short", path,
                                 "--junitxml", report], env=env, cwd=cwd).returncode
        if not report.is_file():
            bad = True
            print(f"{label} did not produce a report")
            continue
        suite = ET.parse(report).getroot()
        rows = suite.findall(".//testcase")
        names[label] = sorted((r.get("classname").split(".")[-1], r.get("name")) for r in rows)
        results[label] = {"tests": len(rows), "seconds": sum(float(s.get("time")) for s in suite.iter("testsuite")),
                          **{k: len(suite.findall(".//" + k)) for k in ("failure", "skipped", "error")}}
        bad |= bool(status or not rows or any(results[label][k] for k in ("failure", "skipped", "error")))
    if not names.get("source") or names["source"] != names.get("installed"):
        print("Source and installed case inventories differ")
        bad = True
    scripts = sorted(p for p in (ROOT / "audit").rglob("*.test.*") if p.suffix in {".mjs", ".cjs", ".js"})
    results["node"] = {p.name: subprocess.run(["node", p], cwd=ROOT, env=env).returncode for p in scripts}
    bad |= not scripts or any(results["node"].values())
    results.update(os=platform.system(), revision=subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(), passed=not bad)
    print("RC4_RESULTS " + json.dumps(results), flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            print("```json", json.dumps(results, indent=2), "```", sep="\n", file=out)
    # The opt-in experiment uses the existing locked environment and cached
    # encoder. The regular rollout workflow pays no extra installation cost.
    if not bad and (revision := os.getenv("TOPOLOGY_BASE")):
        import tarfile
        archive = base / "baseline.tar"
        subprocess.run(["git", "archive", "--format=tar", f"--output={archive}", revision],
                       cwd=ROOT, check=True)
        with tarfile.open(archive) as source:
            source.extractall(base / "release", filter="data")
        print("Topology baseline", revision, flush=True)
        subprocess.run([exe, ROOT / "audit/topology_store_trial.py", base / "release"],
                       cwd=ROOT, env=env, check=True)
        env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                   PYTHONHASHSEED="0", GRAPHIFY_MAX_WORKERS="1")
        subprocess.run([exe, ROOT / "kit/tools/context/semantic_index.py", "session", "--",
                        exe, ROOT / "audit/test_topology_install.py", "--scale", "--pairs", "5",
                        "--release", base / "release", "--previous-local"], cwd=ROOT, env=env, check=True)
    return int(bad)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bf-") as work:
        sys.exit(run(Path(work).resolve()))
