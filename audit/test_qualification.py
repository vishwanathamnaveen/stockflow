from copy import deepcopy
from qualification import CHECKS, evaluate
from extraction_trial import workers
import pytest

reviewed = {"services":["orders"],"owners":{"orders":"c"},"task":"A","commit":"a","hashes":{"plan":"p","registry":"r"}}
approval = dict(client="org",runner="linux",author="a",reviewer="b",approval_id="review42",reviewed=reviewed,
                services=["orders"],owners={"orders":"c"},signoffs={"orders":"c"},allowlist=["orders"],
                approved_runners=["linux"],isolated=True,ephemeral=True,read_only_token=True,no_secrets=True,
                protected_policy=True,clean_checkout=True,approved_commands=True,approved_egress=True)
results = {k:approval[k] for k in ("client","runner","approval_id","reviewed","services")}
results.update(checks={k:dict(passed=True,evidence="a"*64) for k in CHECKS},protected_merge=True,
               release_owner="d",release_approved=True,pilot_sufficient=True,residual_risks=[])


def test_authority_and_qualification():
    assert evaluate(reviewed,approval)["decision"]=="BUILD_ONLY"
    assert evaluate(reviewed,approval,results)["decision"]=="GO"
    for change in [dict(reviewer="a"),dict(signoffs={}),dict(owners={"orders":"TBD"}),dict(allowlist=[]),
                   dict(no_secrets=False),dict(approved_commands=False),dict(isolated=False),dict(runner="prod")]:
        assert evaluate(reviewed,{**approval,**change})["decision"]=="STOP"
    for change in [dict(commit="b"),dict(hashes={"plan":"edited"}),dict(task="another")]:
        assert evaluate({**reviewed,**change},approval)["decision"]=="STOP"
    for change in [dict(client="another"),dict(protected_merge=False),dict(release_owner="a")]:
        assert evaluate(reviewed,approval,{**results,**change})["decision"]=="STOP"
    for key in CHECKS:
        r = deepcopy(results)
        r["checks"][key]["passed"] = False
        assert evaluate(reviewed,approval,r)["decision"]=="STOP"
        del r["checks"][key]
        assert evaluate(reviewed,approval,r)["decision"]=="EXTEND"


def test_overlap_and_pressure(tmp_path):
    roots = [tmp_path/"a",tmp_path/"b"]
    assert workers(roots,2,2,512,500)==1
    assert workers(roots,2,2,1024,500)==2
    with pytest.raises(ValueError):
        workers([roots[0],roots[0]/"child"],2,2,1024,500)


def test_marker_scan_finds_staged_and_exported_markers_without_echo(tmp_path):
    import subprocess
    import json
    from canary import scan
    marker="test-marker-2026-only"
    subprocess.run(["git","init","-q"],cwd=tmp_path,check=True)
    for path in ("graphs/semantic/docs.jsonl","graphs/kb/chunks.jsonl","logs/output","artifacts/wiki/page",
                 "graphify-out/graph.json","exports/report.html"):
        dest = tmp_path/path
        dest.parent.mkdir(exist_ok=True,parents=True)
        dest.write_text(marker)
    subprocess.run(["git","add","--force","exports/report.html"],cwd=tmp_path,check=True)
    (tmp_path/"exports/report.html").write_text("redacted")
    result=scan(tmp_path,marker,True)
    assert result["matches"]==5 and result["staged_matches"]==1 and marker not in json.dumps(result)


def test_owner_change_requires_updated_record_and_new_signoff():
    changed = {**reviewed, "owners": {"orders": "next-owner"}}
    assert evaluate(changed, approval)["decision"] == "STOP"
    renewed = {**approval, "reviewed": changed, "owners": changed["owners"]}
    assert evaluate(changed, renewed)["decision"] == "STOP"
    renewed["signoffs"] = changed["owners"]
    assert evaluate(changed, renewed)["decision"] == "BUILD_ONLY"
    assert evaluate(changed, renewed, results)["decision"] == "STOP"
