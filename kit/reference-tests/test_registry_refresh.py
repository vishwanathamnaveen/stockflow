"""Owner and description edits preserve graph extraction while recording the cause."""
import json

import refresh
import service_graph


def test_registry_metadata_changes_are_traced_without_reextracting(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(service_graph, "GRAPHS", tmp_path)
    previous = {"services": {"web": {"owner": "old", "description": "stable"},
                             "api": {"owner": "same", "description": "before"}}, "inputs_digest": "old"}
    (tmp_path / "service-graph.json").write_text(json.dumps(previous))
    monkeypatch.setattr(service_graph, "registry", lambda: {
        "web": {"owner": "new", "description": "stable"},
        "api": {"owner": "same", "description": "after"}})
    monkeypatch.setattr(service_graph, "inputs_digest", lambda: "new")
    expected = {"owner": ["web"], "description": ["api"]}
    assert service_graph.freshness()["registry_changes"] == expected
    calls = []
    monkeypatch.setattr(refresh, "_run", lambda cmd: calls.append(cmd[1]) or True)
    monkeypatch.setattr(refresh, "targets", lambda: ["web", "api"])
    monkeypatch.setattr(refresh, "graph_freshness", lambda _: {"code_graph": "fresh"})
    monkeypatch.setattr(refresh, "_kb_freshness", lambda: {"state": "absent"})
    ok, done = refresh.refresh_once([], stale=True)
    assert ok and done["registry_changes"] == expected
    assert calls == ["tools/context/service_graph.py", "tools/context/semantic_index.py"]
    output = capsys.readouterr().out
    assert "authorization before execution for web" in output
    assert "old" not in output and "after" not in output


def test_damaged_previous_registry_does_not_prevent_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr(service_graph, "GRAPHS", tmp_path)
    (tmp_path / "service-graph.json").write_text("{")
    assert service_graph.registry_changes() == {"baseline": "unreadable"}
