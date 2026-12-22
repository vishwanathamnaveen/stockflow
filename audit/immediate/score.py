"""Reconcile paired development replays. Run from the repository root."""
import csv
from pathlib import Path

HERE = Path(__file__).resolve().parent


def read(path):
    with (HERE / path).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


targets = {row["id"]: row["target"] for row in read("../story/cases.csv")}
prior = {row["case"]: row for row in read("../selection/results.csv") if row["arm"] == "G-route"}
before = read("before.csv")
after = read("after.csv")
assert len(before) == len(targets) == 16 and len(after) == 32
for row in before:
    old = prior[row["case"]]
    for new_key, old_key in [("handler", "target_seed"), ("controller", "target_file"),
                             ("files", "files"), ("workflow", "workflow"), ("proposal", "proposal"),
                             ("paths", "review_paths")]:
        assert row[new_key] == old[old_key], (row["case"], new_key)
for version, arm, rows in [("before", "action", before), ("after", "action", after), ("after", "compact", after)]:
    sample = [r for r in rows if r["arm"] == arm]
    assert sorted(r["case"] for r in sample) == sorted(targets)
    for row in sample:
        assert row["calls"] == "1" and 0 <= int(row["paths"]) <= 5
        if row["proposal"]:
            assert row["proposal"] == targets[row["case"]] and row["handler"] == "1"
            assert row["workflow"] == "clarify"
        if version == "after":
            assert row["workflow"] == "clarify"
    print(version, arm, {k: sum(int(r[k]) for r in sample)
          for k in ("handler", "controller", "files", "paths", "calls", "bytes", "elapsed_ms")},
          "proposals", sum(bool(r["proposal"]) for r in sample),
          "paused", sum(r["workflow"] == "clarify" for r in sample),
          "missed", [r["case"] for r in sample if r["handler"] == "0"])
action = {r["case"]: r for r in after if r["arm"] == "action"}
assert action["01"]["mismatch"] == "dolphinscheduler-api:GET /access-tokens"
assert "queryVisibleProjectListPaging" in action["04"]["mapper_review"]
assert "queryAuditLog" in action["15"]["mapper_review"]
assert all(action[k]["corroboration"] for k in ["04", "15"])
print("Action reports growing in bytes", sum(int(action[r["case"]]["bytes"]) > int(r["bytes"]) for r in before))
