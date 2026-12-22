"""Independent HTTP comparison on the pinned DolphinScheduler source layout."""
import csv
import json
from pathlib import Path
import re
import subprocess
import sys

app = Path(sys.argv[1])
inventory = []
for path in sorted((app / "dolphinscheduler-api/src/main/java").rglob("*Controller.java")):
    code = path.read_text(encoding="utf-8")
    prefix = re.search(r'^@RequestMapping\("(.*?)"\)', code, re.M)
    base = prefix[1] if prefix else ""
    for annotation in re.finditer(r'^ +@(Get|Post|Put|Delete|Patch)Mapping(?:\((?:value = )?(?:"(.*?)")?\))?\s*$',
                                  code, re.M):
        name = re.search(r'\bpublic\s+[^;(]+?\s+(\w+)\s*\(', code[annotation.end():])
        route = "/" + "/".join(p.strip("/") for p in (base, annotation[2]) if p and p.strip("/"))
        inventory.append(("route", annotation[1].upper(), route, path.stem+"."+name[1]))

root = app / "dolphinscheduler-ui/src"
sites = {}
additional = set()
for path in sorted((root / "service/modules").rglob("*.ts")) + [
        root / "views/projects/workflow/components/dynamic-dag/task/use-form-request.ts"]:
    lines = path.read_text(encoding="utf-8").splitlines()
    for n, line in enumerate(lines):
        if "return axios" not in line:
            continue
        location = path.relative_to(app).as_posix() + ":" + str(n+1)
        snippet = "\n".join(lines[n:n+6]).split("\n  }")[0]
        direct = re.search(r"axios\.(get|put|post|delete)\(\s*[`']([^`']+)", snippet)
        if direct:
            verb, url = direct.groups()
        else:
            method = re.search(r"method:\s*'([a-z]+)'", snippet)
            literal = re.search(r"url:\s*[`']([^`']+)", snippet)
            verb, url = (method[1] if method else "unknown"), (literal[1] if literal else "")
        # Axios joins a relative URL onto the configured /dolphinscheduler base.
        # Spring matches the portion after that context path.
        assert "://" not in url
        sites[location] = (verb.upper(), "/" + url.lstrip("/") if url else "")
        if "axios.request<" in line or path.name == "use-form-request.ts":
            additional.add(location)

cases = [("probe", verb, re.sub(r"\$\{[^}]+\}", "42", url)) for verb, url in sites.values() if url]
data = "".join("\t".join(row)+"\n" for row in inventory + cases)
probe = subprocess.run(["java","-cp",sys.argv[2],"SpringRoutes"],input=data,text=True,
                       capture_output=True)
if probe.returncode:
    sys.exit(probe.stderr)
answers = iter(probe.stdout.splitlines())
expected = {key: next(answers) if url else "dynamic" for key, (_,url) in sites.items()}
assert next(answers,None) is None

# Consult the kit only after deriving the expected results from both source trees.
graph = json.loads((app / "graphs/service-graph.json").read_text(encoding="utf-8"))
handlers = {a["id"]:a["operation_id"] for a in graph["apis"]}
actual = {e["location"]:handlers[e["api"]] for e in graph["edges"] if e["type"]=="rest"}
for check in graph["checks"]:
    if check["kind"] == "ui_call_unresolved":
        assert check["evidence"] not in actual
        actual[check["evidence"]] = "review"
assert sites.keys()==actual.keys(), (sites.keys()-actual.keys(), actual.keys()-sites.keys())
writer = csv.writer(sys.stdout,lineterminator="\n")
writer.writerow(["site","method","path","spring","kit","sample"])
for key,(verb,url) in sites.items():
    writer.writerow([key,verb,url,expected[key],actual[key],"additional" if key in additional else "original"])
