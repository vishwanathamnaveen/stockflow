"""Score paired discovery results. Proposed seeds are unconfirmed until source review."""
import csv
from pathlib import Path
import sys


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


here = Path(__file__).resolve().parent
targets = {r["id"]: r["target"] for r in read(here.parent / "story/cases.csv")}
prior = read(here.parent / "story/pipeline.csv")
observed = read(Path(sys.argv[1]) if len(sys.argv) > 1 else here / "results.csv")
arms = [f"{mode}-{variant}" for mode in "GE" for variant in ("clean", "route")]
assert len(observed) == len(targets) * len(arms)
assert {(r["case"], r["arm"]) for r in observed} == {(k, a) for k in targets for a in arms}
for r in observed:
    assert r["unresolved_labels"] == "0"
    assert int(r["delegates"]) <= min(2, int(r["review_paths"])) and int(r["review_paths"]) <= 5
    assert bool(r["proposal"]) == (r["review_required"] == "1")
    if r["proposal"]:
        assert r["arm"].endswith("-route") and r["workflow"] == "clarify"
        assert r["seeds"] == "1" and r["first_symbol"] == r["proposal"]
        assert int(r["target_seed"]) == int(r["proposal"] == targets[r["case"]] and r["target_primary"] == "1")

print("Arm        Seed Controller Files Clarify Proposals Matched ProposalsWithCallees")
for arm in ("G", "G-clean", "G-route", "E", "E-clean", "E-route"):
    rows = [r for r in prior + observed if r["arm"] == arm]
    assert len(rows) == len(targets)
    proposals = [r for r in rows if r.get("proposal")]
    print(f"{arm:10}", *(sum(int(r[k]) for r in rows) for k in ("target_seed", "target_file", "files")),
          sum(r["workflow"] == "clarify" for r in rows), len(proposals),
          sum(int(r["target_seed"]) for r in proposals), sum(int(r["delegates"]) > 0 for r in proposals))
    hits = {r["case"] for r in rows if r["target_seed"] == "1"}
    if "-" not in arm:
        base = hits
    else:
        print("  gained", sorted(hits-base), "lost", sorted(base-hits), "missed", sorted(targets.keys()-hits))
