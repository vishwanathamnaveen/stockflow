"""Recalculate the Linux fixture comparison from published records without model dependencies."""
import csv
import io
import json
from pathlib import Path
import zipfile

here = Path(__file__).resolve().parent


def rows(name):
    with (here / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


cold, warm = [json.loads((here / name).read_text()) for name in ("cold.json", "warm.json")]
assert cold["documents"] == cold["embedded_now"] == warm["reused"] == warm["documents"] == 4207
assert warm["embedded_now"] == cold["reused"] == 0
assert all(cold[k] == warm[k] for k in ("docs_sha", "index_sha", "vectors_sha", "encoder", "source_state_digest"))
print("Cold and warm index agree", cold["documents"], "documents", cold["windows_encoded"], "windows")

labels = {r["id"]: r["target"] for r in rows("../story/cases.csv")}
ranks = rows("shipping-ranks.csv")
discovery = rows("shipping.csv")
assert len(ranks) == 112 and len(discovery) == 32
for arm in "ABCDEFG":
    sample = [r for r in ranks if r["arm"] == arm]
    assert sorted(r["case"] for r in sample) == sorted(labels)
    print(arm, "top 1 / 3 / 10", *[sum(1 <= int(r["rank"] or 99) <= k for r in sample) for k in (1,3,10)],
          "queries", sum(int(r["queries"]) for r in sample))
for arm in ("action", "compact"):
    sample = [r for r in discovery if r["arm"] == arm]
    assert sorted(r["case"] for r in sample) == sorted(labels)
    for r in sample:
        assert r["workflow"] == "clarify" and int(r["paths"]) <= 5 and r["calls"] == "1"
        if r["proposal"]:
            assert r["proposal"] == labels[r["case"]] and r["handler"] == "1"
    print(arm, {k:sum(int(r[k]) for r in sample) for k in ("handler","controller","files","paths","bytes")},
          "proposals", sum(bool(r["proposal"]) for r in sample),
          "misses", [r["case"] for r in sample if r["handler"] == "0"])

with zipfile.ZipFile(here.parent / "Review-Validation-Evidence.zip") as archive:
    with archive.open("dsbench/impact-check/http.csv") as f:
        original = list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))
observations = rows("routes.csv")
by_site = {r["site"]:r for r in observations}
assert len(by_site) == len(observations) == len(original) == 224
assert set(by_site) == {r["client_location"] for r in original}
ties = 0
for old in original:
    row = by_site[old["client_location"]]
    assert row["sample"] == old["sample"]
    if row["kit"] == "review":
        assert row["spring"] in ("unmapped", "dynamic")
    else:
        assert row["kit"] == row["spring"]
    if old["initial_candidates"] == "2":
        assert row["spring"] == old["controller_or_issue"]
        ties += 1
print("Previously disputed bindings matching the Spring probe", ties)
for sample in ("original", "additional"):
    part = [r for r in observations if r["sample"] == sample]
    print(sample, sum(r["kit"] == r["spring"] for r in part), "matched of", len(part))

sql = rows("sql.csv")
assert len(sql) == 8
assert {(r["method"],r["admin"],r["search"]) for r in sql} == {
    (m,a,s) for m in ("queryVisibleProjects","queryVisibleProjectListPaging")
    for a in ("true","false") for s in ("true","false")}
for r in sql:
    assert (r["permission_table"] == "true") == (r["admin"] == "false")
    assert (r["search_filter"] == "true") == (r["search"] == "true" and r["method"].endswith("Paging"))
print("MyBatis permission and filter checks", len(sql))

findings = rows("mapper-review.csv")
assert len(findings) == 13
for issue in ("namespace not indexed", "method not indexed", "conditional table access", "dynamic or unresolved SQL"):
    print(issue, sum(issue in r["issues"] for r in findings))
