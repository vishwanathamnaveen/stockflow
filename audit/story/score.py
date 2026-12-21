"""Check a balanced replay, then report paired changes. A blank rank means no match."""
import csv
from pathlib import Path
import sys

path = Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).with_name("results.csv")
rows = list(csv.DictReader(path.open()))
ids = {r["id"] for r in csv.DictReader(Path(__file__).with_name("cases.csv").open())}
assert len(rows)==len(ids)*7 and {(r["case"],r["arm"]) for r in rows}=={(i,a) for i in ids for a in "ABCDEFG"}
print("| Arm | Top 1 | Top 3 | Top 10 | Gained vs A | Lost vs A | Queries | Input tokens |")
print("|---|---:|---:|---:|---|---|---:|---:|")
for arm in "ABCDEFG":
    part = [r for r in rows if r["arm"]==arm]
    hits = [{r["case"] for r in part if 1<=int(r["rank"] or 100)<=k} for k in (1,3,10)]
    if arm=="A":
        base = hits[1]
    print("",arm,*(len(h) for h in hits),*(", ".join(sorted(t)) or "–" for t in (hits[1]-base,base-hits[1])),
          *(sum(int(r[k]) for r in part) for k in ("queries","tokens")), "",sep=" | ")

pipeline = Path(sys.argv[2]) if len(sys.argv)>2 else Path(__file__).with_name("pipeline.csv")
runs = list(csv.DictReader(pipeline.open()))
assert len(runs)==len(ids)*4 and {(r["case"],r["arm"]) for r in runs}=={(i,a) for i in ids for a in "AGEH"}
print("\n| Arm | Exact seed | Controller file | All seeds | All files | Clarify |")
print("|---|---:|---:|---:|---:|---:|")
for arm in "AGEH":
    part = [r for r in runs if r["arm"]==arm]
    totals = [sum(int(r[field]) for r in part) for field in ("target_seed","target_file","seeds","files")]
    print("",arm,*totals,sum(r["workflow"]=="clarify" for r in part),"",sep=" | ")
