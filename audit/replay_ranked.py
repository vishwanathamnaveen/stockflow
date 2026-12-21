"""Replay admission and review ordering on the archived DolphinScheduler pools."""
import csv
import json
import sys
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "kit/tools/context"))
import semantic_index as si  # noqa: E402


def replay(relative=False):
    with ZipFile(HERE / "Review-Validation-Evidence.zip") as z:
        def rows(name):
            return [json.loads(s) for s in z.read(name + ".jsonl").splitlines()]
        pool = {r["query"]: r for r in rows("analysis/pool")}
        for size, split in [(48, "development"), (24, "comparison")]:
            cases = rows(f"dsbench/retrieval/new{size}")
            assert len(cases) == size
            for case in cases:
                data = pool[case["query"]]
                assert case["changed"] == data["changed"]
                cfg = si.DEFAULTS.copy()
                if relative:
                    # Experimental arm only. Retain exact and strong lexical admission.
                    cfg["min_dense_score"] = max(h["dense"] for h in data["hits"]) - 0.10
                with patch.object(si, "settings", return_value=cfg), \
                     patch.object(si, "_loaded", return_value=(None, [], {"model": "fixture"}, None)), \
                     patch.object(si, "search", return_value=data["hits"]) as search:
                    seeds, trace = si.seed_search(case["query"])
                    search.assert_called_once()
                paths = list(dict.fromkeys(c["file"] for c in seeds + trace.get("review_only", [])))
                budget = len(case["equal"])
                if not relative:
                    assert paths[:budget] == case["equal"], case["id"]
                changed = set(case["changed"])
                yield [case["id"], split, len(changed), len(paths[:budget]), len(changed.intersection(paths[:budget])),
                       len(paths), len(changed.intersection(paths))]


if __name__ == "__main__":
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["commit", "split", "changed", "matched_budget", "matched_hits", "default_paths", "default_hits"])
    writer.writerows(replay(relative=sys.argv[1:] == ["--relative"]))
