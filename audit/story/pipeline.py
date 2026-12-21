"""Secondary diagnostic. Exercise actual seed confirmation and impact with the same questions."""
import csv
import sys
import time
from pathlib import Path

app = Path(sys.argv[1]).resolve()
sys.path.insert(0,str(app/"tools/context"))
import manifest as m
import story
from common import source_state_files

writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow(["case","arm","target_seed","target_file","seeds","files","service","workflow","seconds"])
snapshot = source_state_files()
for row in csv.DictReader(Path(__file__).with_name("cases.csv").open(encoding="utf-8")):
    case,target,title = (row.pop(k) for k in ("id","target","title"))
    for arm,mode in [("A",None),("G","action"),("E","compact"),("H",None)]:
        facts = {} if arm=="A" else {"action":row["action"]} if arm=="G" else row
        objective = title
        if facts:
            objective += "\n\nAccepted product decisions\n" + "\n".join(f"{k} — {v}" for k,v in facts.items())
        q = story.search_text(title,facts,mode) if mode else None
        t = time.monotonic()
        result = m.analyse(objective,"CR-"+case,None,[],None,"execute",semantic="on",input_hashes=snapshot,
                           story_query=q)
        seeds = result["seeds"]["symbols"]
        seed = any(s["symbol"]==target and s["file"].startswith("dolphinscheduler-api/") for s in seeds)
        file = any(f.endswith("/"+target.split(".")[0]+".java") for f in result["files"])
        writer.writerow([case,arm,int(seed),int(file),len(seeds),len(result["files"]),
                         result["services"]["primary"],result["workflow"]["selected"],round(time.monotonic()-t,3)])
        sys.stdout.flush()
assert snapshot == source_state_files()
