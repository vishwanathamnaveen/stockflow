"""Native generated cases for the installed analysis engine. No external application inputs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import sys
import tempfile

from topology_trial import fixture
from qualify_topology import facts

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kit" / "tools" / "context"))
import topology  # noqa: E402


def run(work):
    root = work / "Team space Ω"
    state = work / "state"
    files = fixture(root)
    # Keep the existing five cases and add a shared unresolved name.
    # The untouched holder must change identity on both edit and reversal.
    for path, body in (("Ledger.swift", "class Ledger {}"),
                       ("Report.swift", "class Report { func read() -> Horizon { fatalError() } }")):
        (root / path).write_text(body + "\n", encoding="utf-8")
        files = [*files, path]
    original = {k: (root / k).read_bytes() for k in files}
    rows = []

    def check(label):
        result = topology.refresh(root, state)
        oracle = topology.refresh(root, state, clean=True)
        if facts(result["snapshot"]) != facts(oracle["snapshot"]):
            for k,a in facts(result["snapshot"]).items():
                b = facts(oracle["snapshot"])[k]
                print(k, list((a-b).elements())[:4], list((b-a).elements())[:4])
            print(result['metrics'])
            raise AssertionError(f"{label} diverged from clean topology")
        stats = result["metrics"]
        row = dict(case=label, mode=stats["mode"], changed=stats["changed"],
                   requested=sum(p["requested"] for p in stats["passes"]),
                   support=stats.get("support_files", 0), ownership=stats.get("ownership_scoped", False),
                   delta=stats.get("delta", False),
                   nodes=stats["nodes"], edges=stats["edges"], gaps=stats["gaps"],
                   incremental_s=stats["seconds"], clean_s=oracle["metrics"]["seconds"],
                   parsed=sum(p["parsed"] for p in stats["passes"]),
                   reused=sum(p["reused"] for p in stats["passes"]))
        if row["gaps"]:
            raise AssertionError(f"{label} has unaccounted sources")
        rows.append(row)
        print("CASE_RESULT " + json.dumps(row), flush=True)
        return row

    check("initial")
    if check("unchanged")["mode"] != "reuse":
        raise AssertionError("unchanged analysis must reuse its generation")
    cases = {
        "shared-name": {"Ledger.swift": b"class Ledger { func read() -> Horizon { fatalError() } }\n"},
        "same-size": {"pricing.py": original["pricing.py"].replace(b"+ 1", b"+ 3"),
                      "other/unit_0.py": original["other/unit_0.py"].replace(b"return 0", b"return 2")},
        "new-caller": {"billing.py": original["billing.py"].replace(b"gross(x)", b"unrelated_4()")},
        "new-definition": {"lookup.py": b"def lookup(x):\n    return x\n",
                           "receipt.py": original["receipt.py"] + b"\ndef show(x):\n    return lookup(x)\n"},
        "delete-callee": {"pricing.py": None},
        "case-rename": {"receipt.py": None, "Receipt.py": original["receipt.py"]},
    }
    for case, edits in cases.items():
        for name, content in edits.items():
            path = root / name
            if content is None:
                path.unlink()
                continue
            stat = path.stat() if path.exists() else None
            path.write_bytes(content)
            if stat and case == "same-size":
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        row = check(case)
        if case == "same-size" and (row["mode"] != "scoped" or row["parsed"] != 2):
            raise AssertionError("stable definitions must parse just the two edited files")
        if case == "new-caller" and (not row["delta"] or row["requested"] >= len(files)):
            raise AssertionError("a new cross-file call should resolve using local context")
        if case == "case-rename" and row["changed"] != 2:
            raise AssertionError("case-only rename must remove and add an identity")
        for name in edits:
            (root / name).unlink(missing_ok=True)
        for name in edits.keys() & original.keys():
            (root / name).write_bytes(original[name])
        undo = check(case + "-reverse")
        if case == "shared-name":
            for step in (row, undo):
                if (not step["ownership"] or not step["delta"] or not 1 <= step["parsed"] <= 2
                        or step["requested"] >= len(files)):
                    raise AssertionError("shared-name changes must rebind the unchanged holder locally")
    return dict(platform=platform.system(), arch=platform.machine(), checks=len(rows),
                stories=len(cases), files=len(files), parity=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bf-") as tmp:
        summary = run(Path(tmp).resolve())
    print("NATIVE_TOPOLOGY " + json.dumps(summary), flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            print("~~~json", json.dumps(summary, indent=2), "~~~", sep="\n", file=f)
