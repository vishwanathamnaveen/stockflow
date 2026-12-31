from copy import deepcopy
from qualification import CHECKS, evaluate
from extraction_trial import workers
import pytest

reviewed = {"services":["orders"],"owners":{"orders":"c"},"task":"A","commit":"a","hashes":{"plan":"p","registry":"r"}}
approval = dict(client="org",runner="linux",author="a",reviewer="b",approval_id="review42",reviewed=reviewed,
                services=["orders"],owners={"orders":"c"},signoffs={"orders":"c"},allowlist=["orders"],
                approved_runners=["linux"],isolated=True,ephemeral=True,read_only_token=True,no_secrets=True,
                protected_policy=True,clean_checkout=True,approved_commands=True,approved_egress=True,
                retention_days=7,max_retention_days=14,private_artifacts=True)
results = {k:approval[k] for k in ("client","runner","approval_id","reviewed","services")}
results.update(checks={k:dict(passed=True,evidence="a"*64) for k in CHECKS},protected_merge=True,
               release_owner="d",release_approved=True,pilot_sufficient=True,residual_risks=[],retention_days=7,private_artifacts=True)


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


def test_compressed_exports_and_limits(tmp_path):
    import gzip, io, zipfile
    import canary
    marker = "never-print-this-marker"
    with zipfile.ZipFile(tmp_path/"assets.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("logs.gz", gzip.compress(marker.encode()))
    (tmp_path/"summary.gz").write_bytes(gzip.compress(marker.encode()))
    assert canary.scan(tmp_path, marker)["matches"] == 2
    with pytest.raises(ValueError, match="limit"):
        canary.contains(io.BytesIO(gzip.compress(b"a" * 256)), marker.encode(), limit=32)
    with pytest.raises(ValueError):
        canary.contains(io.BytesIO(b"PK\x03\x04broken"), marker.encode())


def test_retention_and_access_are_release_requirements():
    for change in [dict(private_artifacts=False),dict(retention_days=0),
                   dict(retention_days=15),dict(max_retention_days=None)]:
        assert evaluate(reviewed, {**approval, **change}, results)["decision"] == "STOP"
    for change in [dict(private_artifacts=False),dict(retention_days=8)]:
        assert evaluate(reviewed, approval, {**results, **change})["decision"] == "STOP"


def test_release_binds_each_receipt_to_approval_and_content(tmp_path, monkeypatch):
    import hashlib, sys, json
    import qualification as q
    root = tmp_path/"app"
    root.mkdir()
    monkeypatch.setattr(q, "record", lambda *_: reviewed)
    ap, res = tmp_path/"approval", tmp_path/"results"
    ap.write_text(json.dumps(approval))
    monkeypatch.setattr(sys, "argv", ["qualification", str(root), "A", "--release", "--approval",
                                    str(ap), "--results", str(res), "--evidence", str(tmp_path)])
    r = deepcopy(results)
    for key in CHECKS:
        path = tmp_path / (key + ".json")
        path.write_text(json.dumps(dict(check=key, reviewed=reviewed,
                                        approval_id=approval["approval_id"], passed=True)))
        r["checks"][key]["evidence"] = hashlib.sha256(path.read_bytes()).hexdigest()
    res.write_text(json.dumps(r))
    assert q.main() == 0
    res.write_text("null")
    assert q.main() == 1
    res.write_text(json.dumps(r))
    path.write_text("{}")
    assert q.main() == 1
    path.unlink()
    assert q.main() == 1
