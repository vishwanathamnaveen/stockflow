"""Community names (tools/context/community_names.py): derived from the indexed symbols, stable, overridable."""
from __future__ import annotations

import json

import community_names as cn


def node(node_id, label, community, folder="", kind="class", qualname=None, is_test=False, file_type="code"):
    out = {"id": node_id, "label": label, "community": community, "file_type": file_type,
           "source_file": f"svc/src/main/java/com/acme/{folder}/{label.split('.')[0]}.java" if folder else None}
    if kind:
        out.update({"kind": kind, "qualname": qualname or label, "is_test": is_test})
    return out


def graph():
    nodes = [
        # 0: a feature across API + service
        node("sc", "ShipmentController", 0, "controller"),
        node("sc.ship", ".ship()", 0, "controller", kind="method", qualname="ShipmentController.ship"),
        node("ss", "ShipmentService", 0, "service"),
        node("ssi", "ShipmentServiceImpl", 0, "service/impl"),
        node("ssi.complete", ".complete()", 0, "service/impl", kind="method", qualname="ShipmentServiceImpl.complete"),
        # 1: persistence of another feature
        node("qr", "QcReview", 1, "domain/entity"),
        node("qrr", "QcReviewRepository", 1, "repository"),
        # 2: tests only
        node("t1", "SlaCalculatorTest", 2, "util", is_test=True),
        node("t2", "SlaCalculatorTest.adds", 2, "util", kind="method", is_test=True),
        # 3: nothing the index knows (imports of a library)
        node("x1", "arrays", 3, kind=None, file_type="concept"),
        node("x2", "PostMapping", 3, kind=None, file_type="concept"),
        # 4 and 5: would get the same name
        node("pa", "ProjectService", 4, "service"),
        node("pb", "ProjectServiceImpl", 5, "service"),
    ]
    links = [{"source": a, "target": b, "relation": "calls"} for a, b in
             [("sc.ship", "ssi.complete"), ("sc", "ss"), ("ssi", "ss"), ("qrr", "qr"), ("ssi", "qrr"), ("x2", "sc"),
              ("x2", "x1"), ("t2", "t1"), ("pa", "pb")]]
    return {"directed": True, "multigraph": False, "graph": {}, "nodes": nodes, "links": links}


def test_name_is_feature_and_layers():
    names, source, warnings = cn.name_communities(graph())
    assert names[0] == "Shipment: services + API"            # 3 service symbols, 2 controller symbols
    assert names[1] == "Qc Review: persistence"
    assert set(source.values()) == {"derived"} and not warnings


def test_tests_only_and_unindexed_communities():
    names, _, _ = cn.name_communities(graph())
    assert names[2] == "Sla Calculator: tests"
    assert names[3] == "External: PostMapping"                # no indexed symbol, no source file: the hub


def test_same_name_twice_gets_the_hub_class():
    names, _, _ = cn.name_communities(graph())
    assert names[4] == "Project: services [ProjectService]"
    assert names[5] == "Project: services [ProjectServiceImpl]"


def test_acronyms_and_extra_layers():
    overrides = {"names": {}, "acronyms": ["qc"], "layers": {"entity": "entities"}}
    names, _, _ = cn.name_communities(graph(), overrides)
    assert names[1] == "QC Review: entities + persistence"


def test_override_is_keyed_by_a_class_and_wins():
    overrides = {"names": {"QcReviewRepository": "Quality checks (data)", "Missing": "x",
                           "QcReview": "second entry, same community"}, "acronyms": [], "layers": {}}
    names, source, warnings = cn.name_communities(graph(), overrides)
    assert names[1] == "Quality checks (data)" and source[1] == "override"
    assert len(warnings) == 2 and "Missing" in warnings[0] and "already named" in warnings[1]


def test_saved_labels_are_kept_but_placeholders_are_not():
    names, source, _ = cn.name_communities(graph(), None, {0: "Shipping flow", 1: "Community 1"})
    assert (names[0], source[0]) == ("Shipping flow", "saved")
    assert (names[1], source[1]) == ("Qc Review: persistence", "derived")


def test_names_do_not_depend_on_node_or_link_order():
    forward = graph()
    backward = {**forward, "nodes": forward["nodes"][::-1], "links": forward["links"][::-1]}
    assert cn.name_communities(forward)[0] == cn.name_communities(backward)[0]


REPORT = """# Graph Report

## Community Hubs (Navigation)
- Community 0
- Community 1

## God Nodes (most connected - your core abstractions)
1. `ShipmentService` - 3 edges

## Communities (2 total)

### Community 0 - "Community 0"
Cohesion: 0.50

### Community 1 - "Community 1"
Cohesion: 0.50

## Suggested Questions
- **Why does `ShipmentService` connect `Community 0` to `Community 1`?**
"""


def test_report_is_renamed_and_can_be_renamed_again():
    first = {0: "Shipment: services + API", 1: "Qc Review: persistence"}
    text = cn.rename_in_report(REPORT, first, {0: "Community 0", 1: "Community 1"})
    assert '### Community 0 - "Shipment: services + API"' in text
    assert "- Shipment: services + API\n- Qc Review: persistence\n" in text
    assert "connect `Shipment: services + API` to `Qc Review: persistence`" in text
    assert "1. `ShipmentService` - 3 edges" in text                      # a node label is never rewritten
    second = {0: "Shipping", 1: "Qc Review: persistence"}
    again = cn.rename_in_report(text, second, first)
    assert '### Community 0 - "Shipping"' in again and "- Shipping\n" in again
    assert cn.rename_in_report(again, second, second) == again


def test_apply_writes_graph_labels_signatures_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(cn, "OVERRIDES", tmp_path / "communities.yaml")   # no overrides file
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "graph.json").write_text(json.dumps(graph()), encoding="utf-8")
    (out / "GRAPH_REPORT.md").write_text(REPORT, encoding="utf-8")
    result = cn.apply(tmp_path)
    written = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert {n["community_name"] for n in written["nodes"] if n["community"] == 0} == {"Shipment: services + API"}
    assert written["graph"]["community_names"]["named_by"]["0"] == "derived"
    assert json.loads((out / ".graphify_labels.json").read_text(encoding="utf-8"))["1"] == result["names"][1]
    signatures = json.loads((out / ".graphify_labels.json.sig").read_text(encoding="utf-8"))
    assert set(signatures) == {"0", "1", "2", "3", "4", "5"} and all(len(s) == 16 for s in signatures.values())
    assert '### Community 1 - "Qc Review: persistence"' in (out / "GRAPH_REPORT.md").read_text(encoding="utf-8")
    before = (out / "graph.json").read_text(encoding="utf-8")
    assert cn.apply(tmp_path)["names"] == result["names"]                 # idempotent
    assert (out / "graph.json").read_text(encoding="utf-8") == before


def test_print_mode_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(cn, "OVERRIDES", tmp_path / "communities.yaml")
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "graph.json").write_text(json.dumps(graph()), encoding="utf-8")
    cn.apply(tmp_path, write=False)
    assert sorted(p.name for p in out.iterdir()) == ["graph.json"]


def test_edited_label_survives_direct_rename_until_overridden(tmp_path, monkeypatch):
    import common

    monkeypatch.setattr(common, "LOCAL_STATE", tmp_path / "var/context")
    monkeypatch.setattr(cn, "OVERRIDES", tmp_path / "communities.yaml")
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "graph.json").write_text(json.dumps(graph()))
    cn.apply(tmp_path)
    labels = out / cn.LABELS
    saved = json.loads(labels.read_text())
    saved["0"] = "Reviewed shipment"
    labels.write_text(json.dumps(saved))
    assert cn.apply(tmp_path, write=False)["names"][0] == "Reviewed shipment"
    assert cn.apply(tmp_path)["names"][0] == "Reviewed shipment"
    cn.OVERRIDES.write_text("communities:\n  names:\n    ShipmentController: Approved shipment\n")
    assert cn.apply(tmp_path)["names"][0] == "Approved shipment"
    assert json.loads(labels.read_text())["0"] == "Approved shipment"
