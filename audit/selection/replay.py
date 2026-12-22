"""Compare intake cleanup with optional endpoint selection using the frozen story fixture."""
import csv
import sys
from pathlib import Path
from contextlib import nullcontext
from unittest.mock import patch

sys.path.insert(0, str(Path(sys.argv[1]).resolve() / "tools/context"))
import manifest as m
import story
from common import source_state_files

here = Path(__file__).resolve().parent.parent / "story"
writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow(["case","arm","target_seed","target_file","seeds","files","service","workflow",
                 "proposal","review_required","unresolved_labels","first_symbol","target_primary","delegates","review_paths"])
config = m.brownfield_config()
snapshot = source_state_files()
for row in csv.DictReader((here / "cases.csv").open(encoding="utf-8")):
    case, target, title = (row.pop(k) for k in ("id","target","title"))
    for arm, mode in [("G","action"), ("E","compact")]:
        facts = {"action":row["action"]} if arm=="G" else row
        objective = title + "\n\nAccepted product decisions\n" + "\n".join(f"{k} — {v}" for k,v in facts.items())
        answers = {"product:"+k: dict(answer=v, answered_by="fixture") for k,v in facts.items()}
        query = story.search_text(title, facts, mode)
        for variant in sys.argv[2:]:
            assert variant in ("clean","route")
            if config["semantic"].get("story_entry") is not True:
                raise SystemExit("Enable brownfield.semantic.story_entry and refresh the isolated fixture first")
            # The clean control keeps label/phrase corrections, disabling only the route proposal.
            control = patch.object(m, "propose_story_entry", return_value=None) if variant=="clean" else nullcontext()
            with control:
                result = m.analyse(objective, "CR-"+case, None, [], None, "execute", semantic="on",
                                   input_hashes=snapshot, story_query=query, answers=answers)
            seeds = result["seeds"]["symbols"]
            found = any(s["symbol"]==target and s["file"].startswith("dolphinscheduler-api/") for s in seeds)
            file = any(f.endswith("/"+target.split(".")[0]+".java") for f in result["files"])
            proposal = result["seeds"].get("story_entry", {}).get("operation", "")
            review = any(u["key"]=="confirm_story_entry" and u["severity"]=="blocking" for u in result["unknowns"])
            if proposal:
                assert review and result["workflow"]["selected"] in ("clarify", "analyze-only")
            review_paths = result["retrieval"]["semantic_index"].get("review_only", [])
            delegates = sum(r.get("reason","").startswith("possible delegate") for r in review_paths)
            assert len(review_paths) <= 5 and delegates <= 2
            writer.writerow([case,arm+"-"+variant,int(found),int(file),len(seeds),len(result["files"]),
                             result["services"]["primary"], result["workflow"]["selected"],proposal,int(review),
                             sum(k.startswith("accept_") for k in result["seeds"]["unresolved"]),
                             seeds[0]["symbol"] if seeds else "",int(result["services"]["primary"]=="dolphinscheduler-api"),
                             delegates,len(review_paths)])
            sys.stdout.flush()
assert snapshot == source_state_files()
