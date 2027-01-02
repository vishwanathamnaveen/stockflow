"""A module appearing or disappearing must rebind a cached, unchanged importer."""
from collections import Counter

import graphify.extract as provider
import topology


def test_pending_import_changes_without_reparsing_unrelated_modules(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    state = root.parent / "state"
    sources = {
        "client.ts": "import { price } from './pending'; export function quote(){return price()}",
        "spare.ts": "export function unrelated(){return 1}",
        "formatter.ts": "export function render(){return 4}",
        "report.ts": "import { render } from './formatter'; export function report(){return render()}",
    }
    for name, source in sources.items():
        (root / name).write_text(source, encoding="utf-8")
    target = root / "pending.ts"

    def facts(graph):
        def rows(section, fields):
            return Counter(tuple(item.get(k) for k in fields) for item in graph[section])
        return (set(graph["files"]),
                rows("nodes", ("id", "label", "source_file", "source_location")),
                rows("edges", ("source", "target", "relation", "source_file", "source_location")))

    def check():
        parsed = set()
        original = provider._safe_extract_with_xaml_root

        def record(extractor, path, anchor):
            parsed.add(path.name)
            return original(extractor, path, anchor)

        with monkeypatch.context() as patch:
            patch.setattr(provider, "_safe_extract_with_xaml_root", record)
            candidate = topology.refresh(root, state)
        graph = candidate["snapshot"]
        assert facts(graph) == facts(topology.refresh(root, state, clean=True)["snapshot"])
        assert candidate["metrics"]["mode"] == "scoped"
        assert "client.ts" in parsed
        assert not parsed.intersection({"spare.ts", "formatter.ts", "report.ts"})
        owners = {node["id"]: node.get("source_file") for node in graph["nodes"]}
        calls = {(owners[e["source"]], owners[e["target"]])
                 for e in graph["edges"] if e["relation"] == "calls"}
        assert ("report.ts", "formatter.ts") in calls
        assert (("client.ts", "pending.ts") in calls) == target.exists()
        return graph

    baseline = topology.refresh(root, state)["snapshot"]
    target.write_text("export function price(){return 7}", encoding="utf-8")
    check()
    target.unlink()
    assert facts(check()) == facts(baseline)
