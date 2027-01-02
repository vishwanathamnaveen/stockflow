"""A file appearing or disappearing can change links in otherwise untouched callers."""
from collections import Counter

import pytest

import topology


def _write(root, name, source):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _facts(snapshot):
    def rows(items, fields):
        return Counter(tuple(row.get(k) for k in fields) for row in items)

    return (rows(snapshot["nodes"], ("id", "label", "source_file", "source_location")),
            rows(snapshot["edges"], ("source", "target", "relation", "source_file", "source_location")))


def _calls(snapshot, caller):
    files = {row["id"]: row.get("source_file") for row in snapshot["nodes"]}
    return {files[e["target"]] for e in snapshot["edges"]
            if e["relation"] == "calls" and files[e["source"]] == caller}


def _checked(root, state):
    current = topology.refresh(root, state)["snapshot"]
    reference = topology.refresh(root, state, clean=True)["snapshot"]
    assert _facts(current) == _facts(reference)
    return current


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "membership"
    root.mkdir()
    return root, root.parent / "analysis"


@pytest.mark.parametrize("fixtures,caller,added,implementation,prior", [
    pytest.param({"caller.py": "from service import produce\ndef run(): return produce()\n"},
                 "caller.py", "service.py", "def produce(): return 1\n", None, id="unresolved"),
    pytest.param({"caller.py": "from mod import produce\ndef run(): return produce()\n",
                  "mod.py": "def produce(): return 1\n"},
                 "caller.py", "mod/__init__.py", "def produce(): return 2\n", "mod.py",
                 id="package-shadows-module"),
    pytest.param({"caller.py": "from hub import produce\ndef run(): return produce()\n",
                  "hub/__init__.py": "from .service import produce\n"},
                 "caller.py", "hub/service.py", "def produce(): return 1\n", None, id="re-export"),
    pytest.param({"client.ts": "import { stuff } from './barrel'; export function run(){ return stuff(); }\n",
                  "barrel.ts": "export { stuff } from './service';\n"},
                 "client.ts", "service.ts", "export function stuff(){ return 1; }\n", None,
                 id="barrel-re-export"),
])
def test_membership_rebinds_unchanged_callers_and_undo(project, fixtures, caller, added, implementation, prior):
    root, state = project
    for name, source in fixtures.items():
        _write(root, name, source)
    before = topology.refresh(root, state)["snapshot"]
    assert added not in _calls(before, caller)
    if prior:
        assert prior in _calls(before, caller)
    target = _write(root, added, implementation)
    current = _checked(root, state)
    assert added in _calls(current, caller)
    if prior:
        assert prior not in _calls(current, caller)
    target.unlink()
    assert _facts(_checked(root, state)) == _facts(before)


def test_rename_and_restore_target(project):
    root, state = project
    _write(root, "caller.py", "from worker import execute\ndef run(): return execute()\n")
    original = _write(root, "worker.py", "def execute(): return 1\n")
    before = topology.refresh(root, state)["snapshot"]
    assert "worker.py" in _calls(before, "caller.py")
    renamed = original.rename(root / "moved.py")
    current = _checked(root, state)
    assert "worker.py" not in current["files"] and "moved.py" in current["files"]
    assert not any(n.get("source_file") == "worker.py" for n in current["nodes"])
    renamed.rename(original)
    assert _facts(_checked(root, state)) == _facts(before)


def test_unrelated_importer_reuses_its_parse(project, monkeypatch):
    from graphify import extract as provider

    root, state = project
    _write(root, "consumer.py", "from pending import calculate\ndef run(): return calculate()\n")
    _write(root, "util.py", "def format_label(): return 'ok'\n")
    unrelated = _write(root, "display.py", "from util import format_label\ndef show(): return format_label()\n")
    baseline = topology.refresh(root, state)["snapshot"]
    assert "util.py" in _calls(baseline, "display.py")
    _write(root, "pending.py", "def calculate(): return 3\n")

    # Count cache hits on the actual unrelated importer, not a percentage that
    # could also be satisfied by cache hits on files without dependencies.
    hits = set()
    load = provider.load_cached

    def track(path, *args, **kwargs):
        cached = load(path, *args, **kwargs)
        if cached is not None:
            hits.add(path)
        return cached

    with monkeypatch.context() as patch:
        patch.setattr(provider, "load_cached", track)
        result = topology.refresh(root, state)
    assert unrelated in hits
    assert "pending.py" in _calls(result["snapshot"], "consumer.py")
    assert _facts(result["snapshot"]) == _facts(topology.refresh(root, state, clean=True)["snapshot"])


def test_missing_invalidation_capability_reparses_live_inputs(project, monkeypatch):
    import graphify.watch
    root, state = project
    _write(root, "caller.py", "from worker import task\ndef run(): return task()\n")
    topology.refresh(root, state)
    _write(root, "worker.py", "def task(): return 44\n")
    monkeypatch.delattr(graphify.watch, "_incremental_partners")
    edit = topology.refresh(root, state)
    assert edit["metrics"]["partner_fallback"] == "ImportError"
    assert edit["metrics"]["passes"][0]["forced"] == 2
    assert _facts(edit["snapshot"]) == _facts(topology.refresh(root, state, clean=True)["snapshot"])
