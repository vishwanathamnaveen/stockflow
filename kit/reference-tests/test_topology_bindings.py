"""Structural scope follows possible bindings, including uses without a prior edge."""
from collections import Counter

import pytest

import topology


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "example"
    root.mkdir()
    (root / "other.py").write_text("def fetch(): return 1\n", encoding="utf-8")
    (root / "independent.py").write_text("def unrelated(): return 0\n", encoding="utf-8")
    return root, root.parent / "state"


def _facts(result):
    graph = result["snapshot"]
    nodes = {n["id"]: n for n in graph["nodes"]}
    links = Counter(tuple(e.get(k) for k in ("source", "target", "relation", "source_file", "source_location"))
                    for e in graph["edges"])
    return nodes, links


def _calls(result):
    graph = result["snapshot"]
    paths = {n["id"]: n.get("source_file") for n in graph["nodes"]}
    return {(paths[e["source"]], paths[e["target"]]) for e in graph["edges"] if e["relation"] == "calls"}


def test_comment_only_edit_uses_local_scope(project):
    root, state = project
    caller = root / "caller.py"
    caller.write_text("def run(): return 1\n", encoding="utf-8")
    topology.refresh(root, state)
    caller.write_text("def run(): return 1  # new documentation\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert after["metrics"]["mode"] == "scoped"
    assert max(p["requested"] for p in after["metrics"]["passes"]) == 1
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))


def test_previous_comment_becomes_a_call_with_the_same_identifier_sequence(project):
    root, state = project
    caller = root / "caller.py"
    original = "def run(): return 1  # fetch()\n"
    caller.write_text(original, encoding="utf-8")
    before = topology.refresh(root, state)
    assert not _calls(before)
    caller.write_text("def run(): return fetch()\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert _calls(after) == {("caller.py", "other.py")}
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    caller.write_text(original, encoding="utf-8")
    assert _facts(topology.refresh(root, state)) == _facts(before)


def test_ambiguous_use_becomes_unique_and_ambiguous_again(project):
    root, state = project
    (root / "caller.py").write_text("def run(): return fetch()\n", encoding="utf-8")
    shadow = root / "shadow.py"
    original = "def fetch(): return 2\n"
    shadow.write_text(original, encoding="utf-8")
    before = topology.refresh(root, state)
    assert not _calls(before)
    shadow.write_text("def renamed(): return 2\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert _calls(after) == {("caller.py", "other.py")}
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    shadow.write_text(original, encoding="utf-8")
    assert _facts(topology.refresh(root, state)) == _facts(before)


def test_unowned_provider_symbols_preserve_scope_without_reparsing_unrelated_inputs(project):
    root, state = project
    source = root / "Report.java"
    original = "import example.Account;\nclass Report { public Account find() { return new Account(); }}\n"
    source.write_text(original, encoding="utf-8")
    (root / "format.ts").write_text("export function show(){return 1}", encoding="utf-8")
    topology.refresh(root, state)
    source.write_text(original.replace("find()", "lookup()"), encoding="utf-8")
    result = topology.refresh(root, state)
    stats = result["metrics"]
    assert stats["ownership_scoped"] and not stats["repository_resolution"]
    assert sum(p["parsed"] for p in stats["passes"]) == 1
    assert all(row["requested"] == 1 for row in stats["passes"])
    assert _facts(result) == _facts(topology.refresh(root, state, clean=True))


def test_verified_local_edit_never_loads_all_graph_rows(project, monkeypatch):
    root, state = project
    source = root / "caller.py"
    source.write_text("def run(): return 1\n", encoding="utf-8")
    topology.refresh(root, state)
    source.write_text("def run(): return 2\n", encoding="utf-8")

    def stop(*args, **kwargs):
        raise AssertionError("unexpected whole-graph read")

    with monkeypatch.context() as patch:
        patch.setattr(topology.store, "load", stop)
        result = topology.refresh(root, state, materialize=False)
    assert result["metrics"]["delta"]
    assert not result["metrics"]["repository_resolution"]
    assert result["metrics"]["indexed"]
    assert _facts({"snapshot": topology.store.load(state / topology.DB)}) == _facts(
        topology.refresh(root, state, clean=True))


def test_removing_one_leg_of_mutual_calls_restores_the_other_direction(project):
    root, state = project
    caller = root / "a.py"
    original = "def first(): return second()\n"
    caller.write_text(original, encoding="utf-8")
    (root / "b.py").write_text("def second(): return first()\n", encoding="utf-8")
    before = topology.refresh(root, state)
    assert _calls(before) == {("a.py", "b.py")}
    caller.write_text("def first(): return 1\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert _calls(after) == {("b.py", "a.py")}
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    caller.write_text(original, encoding="utf-8")
    restored = topology.refresh(root, state)
    assert _facts(restored) == _facts(before) == _facts(topology.refresh(root, state, clean=True))


def test_switching_a_reexport_rebinds_the_unchanged_consumer_and_undo(project):
    root, state = project
    package = root / "mod" / "__init__.py"
    package.parent.mkdir()
    original = "from a import action\n"
    package.write_text(original, encoding="utf-8")
    (root / "a.py").write_text("def action(): return 1\n", encoding="utf-8")
    (root / "b.py").write_text("def action(): return 2\n", encoding="utf-8")
    (root / "consume.py").write_text(
        "from mod import action\ndef run(): return action()\n", encoding="utf-8")
    before = topology.refresh(root, state)
    assert _calls(before) == {("consume.py", "a.py")}
    package.write_text("from b import action\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert _calls(after) == {("consume.py", "b.py")}
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    package.write_text(original, encoding="utf-8")
    restored = topology.refresh(root, state)
    assert _facts(restored) == _facts(before) == _facts(topology.refresh(root, state, clean=True))


@pytest.mark.parametrize("sources,provider,consumer,implementation", [
    pytest.param({
        "a.py": "def action(): return 1\n",
        "b.py": "def action(): return 2\n",
        "mod/__init__.py": "from a import action as alias\n",
        "consume.py": "from mod import alias\ndef run(): return alias()\n",
    }, "mod/__init__.py", "consume.py", "a.py", id="package"),
    pytest.param({
        "a.ts": "export function foo(){return 1}",
        "b.ts": "export function foo(){return 2}",
        "barrel.ts": "export { foo as alias } from './a'",
        "consumer.ts": "import { alias } from './barrel'; export function baz() {return alias()}",
    }, "barrel.ts", "consumer.ts", "a.ts", id="barrel"),
])
def test_renaming_only_the_export_alias_invalidates_consumers_and_undo(
        project, sources, provider, consumer, implementation):
    root, state = project
    for name, text in sources.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
    before = topology.refresh(root, state)
    assert (consumer, implementation) in _calls(before)
    # Both endpoints of the export relationship stay the same.
    source = root / provider
    source.write_text(sources[provider].replace("alias", "different"), encoding="utf-8")
    after = topology.refresh(root, state)
    assert (consumer, implementation) not in _calls(after)
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    source.write_text(sources[provider], encoding="utf-8")
    restored = topology.refresh(root, state)
    assert _facts(restored) == _facts(before) == _facts(topology.refresh(root, state, clean=True))


@pytest.mark.parametrize("original,changed,imported", [
    pytest.param("function foo(){return 1}; export { foo as alias }",
                 "function foo(){return 1}; export { foo as different }", "{ alias }", id="direct-alias"),
    pytest.param("export default function foo(){return 1}",
                 "export function foo(){return 1}", "alias", id="default"),
])
def test_direct_export_change_with_unchanged_definition_and_undo(project, original, changed, imported):
    root, state = project
    source = root / "impl.ts"
    source.write_text(original, encoding="utf-8")
    (root / "other.ts").write_text("export function foo(){return 2}", encoding="utf-8")
    (root / "consumer.ts").write_text(
        f"import {imported} from './impl'; export function baz() {{return alias()}}", encoding="utf-8")
    before = topology.refresh(root, state)
    assert ("consumer.ts", "impl.ts") in _calls(before)
    source.write_text(changed, encoding="utf-8")
    after = topology.refresh(root, state)
    assert ("consumer.ts", "impl.ts") not in _calls(after)
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    source.write_text(original, encoding="utf-8")
    restored = topology.refresh(root, state)
    assert _facts(restored) == _facts(before) == _facts(topology.refresh(root, state, clean=True))
