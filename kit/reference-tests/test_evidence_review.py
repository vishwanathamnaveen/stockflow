"""Stack-independent checks for the focus → discovery → plan evidence handoff."""

from copy import deepcopy
import hashlib
from types import SimpleNamespace

import pytest
import yaml

import evidence_review
import manifest
import retrieval


def fixture(tmp_path):
    docs = {"front/entry": "start()\naccept()\n", "remote/handler": "handle()",
            "other/candidate": "load()", "other/weak": "show()", "tests/example": "test()"}
    for path, text in docs.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf8")
    hashes = {p: hashlib.sha256(t.encode()).hexdigest() for p, t in docs.items()}
    packet = dict(epoch="e", digest="d", search="semantic", rows=[
        dict(file="front/entry", line=2, evidence=["intent", "query"]),
        dict(file="other/candidate", line=1, evidence=["semantic", "graph:load:out:calls"]),
        dict(file="other/weak", line=1, evidence=["anchor", "intent", "query"]),
        dict(file="other/candidate", line=1, evidence=["query"])])
    files = ["front/entry", "remote/handler"]
    m = dict(files=files, supporting_files=["tests/example"], edit_candidates=files.copy(),
             services=dict(primary="front"), workflow=dict(selected="plan-approve-execute"),
             dependencies=dict(direct=[dict(file=files[0], lines="1-2")],
                               must_change_services=[dict(service="remote", direct=[
                                   dict(file=files[1], lines="1-1")])]))
    functional = dict(acceptance=["New action", "No changes to existing behavior"])
    return m, packet, functional, hashes


def test_retention_and_isolation(tmp_path):
    m, packet, functional, hashes = fixture(tmp_path)
    before = deepcopy(m)
    review = evidence_review.retain(m, packet, functional, hashes)
    assert m == before
    assert [row["file"] for row in review["candidates"] if row["required"]] == [
        "front/entry", "other/candidate", "remote/handler"]
    assert review["services"] == {"front": ["front/entry"], "remote": ["remote/handler"]}
    assert review["candidates"][1]["evidence"] == ["graph:load:out:calls", "query", "semantic"]
    assert not review["candidates"][1]["in_scope"]
    assert "other/candidate:1` (outside scope)" in "\n".join(evidence_review.summary(review))
    assert yaml.safe_load(manifest.dump_manifest(review)) == review


PLAN = """## Change plan

### Acceptance criteria

| AC | Statement | Source |
|---|---|---|
| AC-1 | New action | Task text |
| AC-2 | No changes to existing behavior | Task text |

### Steps (only manifest files)

| # | File | Change | Cites |
|---|---|---|---|
| 1 | `front/entry` | propagate | AC-1 |
| 2 | remote/handler | persist | AC-1, AC-2 |

### Evidence review

| Source | Decision | AC | Reason |
|---|---|---|---|
| front/entry:1 | edit | AC-1 | Propagates the new action |
| remote/handler:1 | edit | AC-1, AC-2 | Handles both cases |
| other/candidate:1 | excluded | — | Only a name match |

## Goldfish review
"""


@pytest.fixture
def check(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest, "ROOT", tmp_path)
    m, packet, functional, hashes = fixture(tmp_path)
    m["evidence_review"] = evidence_review.retain(m, packet, functional, hashes)
    return lambda plan: manifest.check_plan(plan, m, lambda p: (tmp_path / p).exists(), lambda _: True)


def test_current_plan_and_stale_change(tmp_path, check):
    result = check(PLAN)
    assert result["ok"], result
    assert result["coverage"]["AC-2"] == ["remote/handler:1"]
    assert result["decisions"]["other/candidate"] == "excluded"
    (tmp_path / "change.md").write_text(PLAN, encoding="utf-8")
    manifest.write_plan_check(tmp_path, result)
    assert "AC-2 — `remote/handler:1`" in (tmp_path / "change.md").read_text(encoding="utf-8")
    (tmp_path / "remote/handler").write_text("changed()")
    assert "source changed" in str(check(PLAN)["problems"])


@pytest.mark.parametrize(("old", "new", "problem"), [
    ("| other/candidate:1", "other/candidate:1", "Missing evidence decision"),
    ("| excluded | —", "| unresolved | —", "Unresolved evidence"),
    ("| excluded | —", "| edit | AC-1", "outside edit"),
    ("Only a name match", "TBD", "Explain the evidence decision"),
    ("remote/handler:1 | edit", "remote/handler:1 | review", "conflicts with the Steps"),
    ("remote/handler:1 | edit", "remote/handler:2 | edit", "nonblank source"),
    ("AC-1, AC-2 | Handles", "AC-1 | Handles", "AC-2 has no in-scope implementation"),
    ("AC-1, AC-2 | Handles", "AC-0 | Handles", "missing dependency for `remote`"),
    ("| AC-2 | No changes", "AC-2 | No changes", "missing from Acceptance criteria"),
    ("| other/candidate:1", "| front/entry:1", "Duplicate evidence"),
    ("| other/candidate:1", "| ../outside:1", "Invalid evidence location"),
])
def test_plan_gaps(check, old, new, problem):
    result = check(PLAN.replace(old, new))
    assert not result["ok"] and problem in str(result["problems"])


def test_test_and_external_leads_do_not_imply_coverage(check):
    plan = PLAN.replace("AC-1, AC-2 | Handles", "AC-1 | Handles").replace(
        "| other/candidate:1 | excluded | —", "| tests/example:1 | review | AC-2 | Verifies behavior |\n"
        "| other/candidate:1 | review | AC-2")
    assert "AC-2 has no in-scope implementation" in str(check(plan)["problems"])


def test_discovery_reuses_packet_without_expanding_scope(tmp_path, monkeypatch, capsys):
    m, packet, functional, hashes = fixture(tmp_path)
    monkeypatch.setattr(manifest, "LOCAL_STATE", tmp_path)
    (tmp_path / "retrieval").mkdir()
    (tmp_path / "retrieval/index.sqlite").touch()
    monkeypatch.setattr(manifest, "analyse", lambda *a, **k: m)
    monkeypatch.setattr(manifest, "discovery_report", lambda m: "\n".join(
        evidence_review.summary(m["evidence_review"])))
    monkeypatch.setattr(manifest.story, "functional_scope", lambda *a: (functional, {}))
    with retrieval.snapshot(tmp_path / "checkout", (), paths=[]) as snap:
        from contextlib import nullcontext
        snap.hashes = hashes
        monkeypatch.setattr(retrieval, "checkout", lambda *a, **kw: nullcontext(snap))
        monkeypatch.setattr(retrieval, "evidence", lambda *a, **kw: (packet, True))
        args = SimpleNamespace(discover=True, amend=None, task="action", original_task="action",
                               id="one", out=tmp_path / "one", service=None, seed=[], type="feature",
                               mode="execute", expand=[], semantic="on", story_query=None,
                               query_text=None, strict_index=False)
        assert manifest._build(args, None) == 0
    assert not args.out.exists()
    assert "outside scope" in capsys.readouterr().out
    assert "other/candidate" not in m["files"]
    assert [row["file"] for row in m["focus_review"]["locations"]] == ["front/entry"]


def test_unindexed_service_needs_source_and_optional_links_visible(tmp_path):
    m,packet,functional,hashes=fixture(tmp_path)
    hashes.pop("remote/handler")
    packet["rows"].append(dict(file="tests/example",line=1,evidence=["reference:name:in:scip_reference"]))
    review=evidence_review.retain(m,packet,functional,hashes)
    assert review["services"]["remote"]==["remote/handler"]
    assert "optional reference" in "\n".join(evidence_review.summary(review))
    check=evidence_review.validate(tmp_path,review,[],[],set(m["files"]),set())
    assert any("missing dependency for `remote`" in p for p in check["problems"])


def test_amend_preserves_original_baseline_when_index_exists(tmp_path,monkeypatch):
    import json
    prior=dict(task=dict(id="work",objective="action",type="feature"), services=dict(primary="front"),files=["front/entry"],
               seeds=dict(explicit_seeds=["entry"]),risk=dict(level="low"),workflow=dict(selected="guarded"))
    baseline=dict(revision=0,files={},dependencies={})
    (tmp_path/"baseline.json").write_text(json.dumps(baseline))
    (tmp_path/"context-manifest.yaml").write_text(yaml.safe_dump(prior))
    monkeypatch.setattr(manifest,"LOCAL_STATE",tmp_path)
    (tmp_path/"retrieval").mkdir()
    (tmp_path/"retrieval/index.sqlite").touch()
    monkeypatch.setattr(manifest,"source_state_files",lambda:{})
    monkeypatch.setattr(manifest,"analyse",lambda *a,**kw:deepcopy(prior))
    monkeypatch.setattr(manifest,"service_graph",lambda:{})
    class Done(Exception):
        pass
    def verify(m,original,g):
        assert original==baseline
        raise Done()
    monkeypatch.setattr(manifest,"amendment_proposal",verify)
    args=SimpleNamespace(discover=False,amend="work",add_seed=["extra"],seed=[],out=tmp_path,
                         reason="dependency",expand=[],semantic="on")
    with pytest.raises(Done):
        manifest._build(args,None)
