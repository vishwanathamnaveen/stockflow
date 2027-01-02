"""Provider-backed regressions for analysis generations and previously unrelated files."""
import pytest

import graph_state
import topology
import topology_store
import workflow


def facts(snap):
    return ({n["id"]: n for n in snap["nodes"]},
            sorted((e["source"], e["target"], e["relation"],
                    str(e.get("source_file")), str(e.get("source_location"))) for e in snap["edges"]))


@pytest.fixture
def project(tmp_path):
    app = tmp_path.resolve() / "project space"
    app.mkdir()
    return app, app.parent / "analysis"


@pytest.mark.parametrize("files,old,new", [
    ({"one.py": "def task():\n    return 1\n", "two.py": "def sample():\n    return 3\n"},
     "return 1", "return sample()"),
    ({"one.go": "package example\nfunc task() int {return 1}\n",
      "two.go": "package example\nfunc sample() int {return 3}\n"}, "return 1", "return sample()"),
    ({"One.java": "class One { static int task() { return 1; } }",
      "Two.java": "class Two { static int sample() { return 3; } }"}, "return 1", "return Two.sample()"),
])
def test_resolve_previously_unlinked_caller(project, files, old, new):
    app, db = project
    for name, code in files.items():
        (app / name).write_text(code, encoding="utf-8")
    first = next(iter(files))
    baseline = topology.refresh(app, db)["snapshot"]
    (app / first).write_text(files[first].replace(old, new), encoding="utf-8")
    current = topology.refresh(app, db)
    clean = topology.refresh(app, db, clean=True)
    assert current["metrics"]["mode"] == "scoped"
    assert all(p["requested"] == 1 for p in current["metrics"]["passes"])
    assert facts(clean["snapshot"]) == facts(current["snapshot"])
    calls = lambda g: {(e["source"], e["target"]) for e in g["edges"] if e["relation"] == "calls"}
    assert calls(current["snapshot"]) - calls(baseline)
    (app / first).write_text(files[first], encoding="utf-8")
    assert facts(topology.refresh(app, db)["snapshot"]) == facts(baseline)


def test_policy_and_unchanged_source_proof(project, monkeypatch):
    root, state = project
    (root / "one.py").write_text("def one(): return 1\n")
    (root / "two.py").write_text("def two(): return 1\n")
    monkeypatch.setattr(topology, "source_stamp", lambda _: None)
    first = topology.refresh(root, state)
    assert first["metrics"]["mode"] == "bootstrap"
    with pytest.raises(ValueError, match="moved"):
        topology.refresh(root, state, verify=lambda: False)
    (root / ".graphifyignore").write_text("two.py\n")
    result = topology.refresh(root, state)
    assert result["metrics"]["mode"] == "rebuild"
    assert "two.py" not in result["snapshot"]["files"]
    (root / ".graphifyignore").unlink()
    assert facts(topology.refresh(root, state)["snapshot"]) == facts(first["snapshot"])


def test_interrupted_candidate_and_recovery(project):
    root, state = project
    source = root / "sample.py"
    source.write_text("def sample(): return 3\n")
    baseline = topology.refresh(root, state)["snapshot"]
    source.write_text("def sample(): return 8\n")
    with pytest.raises(ValueError, match="inputs changed"):
        topology.refresh(root, state, verify=lambda: False)
    assert topology_store.load(state / topology.DB) == baseline
    (state / topology.DB).write_bytes(b"bad")
    result = topology.refresh(root, state)
    assert result["metrics"]["mode"] == "bootstrap"
    assert len(list(state.glob("*.corrupt-*"))) == 1
    assert facts(result["snapshot"]) == facts(topology.refresh(root, state, clean=True)["snapshot"])


def test_shared_callers_reported_on_deletion(project):
    root, state = project
    for folder in ("consumer", "api"):
        (root / folder).mkdir()
    (root / "consumer/use.py").write_text("from api.work import calc\ndef shown(x): return calc(x)\n")
    target = root / "api/work.py"
    target.write_text("def calc(x): return x+1\n")
    owners = {"consumer": "front", "api": "base"}
    first = topology.refresh(root, state, owners=owners)
    assert "consumer/use.py" in topology_store.affected(first["snapshot"], {"api/work.py"})
    target.unlink()
    result = topology.refresh(root, state, owners=owners)
    assert result["metrics"]["affected_targets"] == ["base", "front"]
    assert facts(result["snapshot"]) == facts(topology.refresh(root, state, clean=True)["snapshot"])


def test_deferred_aggregate_blocks_execution(project, monkeypatch):
    root, _ = project
    marker = root / "pending"
    monkeypatch.setattr(graph_state, "PENDING", marker)
    marker.write_text("pending")
    with pytest.raises(ValueError, match="aggregate deferred"):
        workflow.require_executable({})


def test_copying_an_unchanged_checkout_does_not_invalidate_its_policy():
    before = {".graphifyignore": dict(digest="content", stamp="old", resolution=True)}
    after = {".graphifyignore": dict(digest="content", stamp="new", resolution=True)}
    assert not topology_store.changes(before, after)
    after[".graphifyignore"]["digest"] = "different"
    assert topology_store.changes(before, after) == {".graphifyignore"}
