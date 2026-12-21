"""Read-only replay with the installed kit and its configured encoder. Run after refreshing the fixture."""
import csv
from pathlib import Path
import sys
import json

here = Path(__file__).resolve().parent
app = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(app/"tools/context"))
import story
import semantic_index as si

api = "dolphinscheduler-api"
operations = {r["operation_id"] for r in json.loads((app/"graphs/service-graph.json").read_bytes())["apis"]
              if r["service"]==api}
model = si.model(si.settings()["model"])
prefix = si.settings()["query_prefix"]
writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow(["case","arm","queries","tokens","windows","rank","first","suggestions"])
for row in csv.DictReader((here/"cases.csv").open(encoding="utf-8")):
    case, target, title = (row.pop(k) for k in ("id","target","title"))
    assert target in operations and target not in str(row)
    facts = story.fields({"product:"+k:dict(answer=v,answered_by="fixture") for k,v in row.items()})
    arms = {"A":[title],"B":["As a user, I want to "+title+"."],
            "C":["\n".join([title,*facts.values()])], "D":[story.narrative(title,facts)],
            "E":[story.search_text(title,facts)],
            "F":["\n".join([title,facts["action"],facts["surface"]]), *story.criteria(facts)],
            "G":[story.search_text(title,facts,"action")]}
    for arm, queries in arms.items():
        chunks = [w for q in queries for w in si.token_windows(q,prefix,model.tokenizer,model.max_seq_length)]
        tokens = sum(len(model.tokenizer.encode(w,add_special_tokens=True,truncation=False)) for w in chunks)
        hits, trace = si.seed_search(queries[0],k=10,expansions=queries[1:])
        ranked = list(dict.fromkeys((h["service"],h["symbol"]) for h in hits))
        rank = ranked.index((api,target))+1 if (api,target) in ranked else ""
        writer.writerow([case,arm,len(queries),tokens,len(chunks),rank,
                         ":".join(ranked[0]) if ranked else "",len(trace.get("review_only",[]))])
        sys.stdout.flush()
