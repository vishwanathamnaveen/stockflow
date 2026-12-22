"""Read-only per-case diagnostics against an installed DolphinScheduler fixture."""
import csv
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).resolve() / "tools/context"))
import manifest as m
from common import source_state_files
import story

assert m.brownfield_config()["semantic"]["story_entry"] is True
snapshot = source_state_files()
writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow("case arm handler controller files workflow proposal corroboration paths calls bytes elapsed_ms mapper_review mismatch".split())
for row in csv.DictReader((Path(__file__).parent.parent/"story/cases.csv").open(encoding="utf-8")):
    case, target, title = (row.pop(k) for k in ("id", "target", "title"))
    for mode in sys.argv[2:]:
        facts = {"action": row["action"]} if mode == "action" else row
        answers = {"product:"+k: dict(answer=v, answered_by="fixture") for k,v in facts.items()}
        task = title + "\n\nAccepted product decisions\n" + "\n".join(f"{k} — {v}" for k,v in facts.items())
        start = time.monotonic()
        result = m.analyse(task, "CR-"+case, None, [], None, "execute", semantic="on",
                           story_query=story.search_text(title, facts, mode), answers=answers, input_hashes=snapshot)
        report = m.discovery_report(result)
        ms = round(1000*(time.monotonic()-start))
        trace = result["retrieval"]["semantic_index"]
        paths = trace.get("review_only", [])
        assert len(paths) <= 5 and len(trace["queries"]) == 1
        handler = any(s["symbol"] == target and s["file"].startswith("dolphinscheduler-api/")
                      for s in result["seeds"]["symbols"])
        controller = any(f.endswith("/"+target.split(".")[0]+".java") for f in result["files"])
        info = result["seeds"].get("story_entry", {})
        check = result["dependencies"].get("entry_check", {})
        if info:
            assert any(u["key"] == "confirm_story_entry" and u["severity"]=="blocking" for u in result["unknowns"])
            assert result["workflow"]["selected"] == "clarify"
        writer.writerow([case,mode,int(handler),int(controller),len(result["files"]),result["workflow"]["selected"],
                         info.get("operation",""), " / ".join(info.get("corroboration", [])),
                         len(paths),len(trace["queries"]), len(report.encode("utf-8")), ms,
                         " / ".join(link["statement"].split(".")[-1] for link in check.get("mapper_links", [])),
                         " / ".join(edge["actual"] for edge in check.get("route_mismatches", []))])
        sys.stdout.flush()
assert snapshot == source_state_files()
