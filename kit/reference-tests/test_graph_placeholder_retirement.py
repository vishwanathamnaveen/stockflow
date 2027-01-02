"""Provenance requirements when reconciling a fresh native graph."""
from pathlib import Path
import sys

import pytest

APP = next(p for p in Path(__file__).resolve().parents if (p / "scripts/graphify_all.py").is_file())
sys.path.insert(0, str(APP / "scripts"))
import graphify_all  # noqa: E402


@pytest.fixture
def retirement():
    keeper = dict(id="k", label="Other", source_file="stable", _origin="ast")
    client = dict(id="c", label="Client", source_file="pkg/client", _origin="ast")
    stub = dict(id="dep", label="pkg.Dependency", source_file="", _origin="ast")
    link = dict(source="c", target="dep", source_file="pkg/client", relation="imports", _origin="ast")
    previous = {"nodes": [keeper, client, stub],
                "links": [link, dict(link, source_file="pkg\\client", relation="references")]}
    current = {"nodes": [keeper, client], "links": []}
    old = {"pkg/client": {"ast_hash": "v1"}, "stable": {"ast_hash": "always"}}
    new = {**old, "pkg/client": {"ast_hash": "v2"}}
    return previous, current, old, new


@pytest.mark.parametrize("deleted", [False, True])
def test_placeholder_loses_all_references_from_changed_or_deleted_input(retirement, deleted):
    previous, current, old, new = retirement
    if deleted:
        del new["pkg/client"]
        current["nodes"].pop()
    graphify_all._validate_clean(previous, current, old, new)


def test_merged_contributor_must_also_change(retirement):
    from graphify.build import build

    previous, current, old, new = retirement
    link = previous["links"][0]
    graph = build([dict(nodes=previous["nodes"], edges=[
        dict(link, source_file=path, confidence="EXTRACTED", source_location="L1")
        for path in ("pkg/client", "stable")])])
    row = graph["c"]["dep"]
    previous["links"] = [dict(row, source="c", target="dep")]
    assert {row["source_file"], row["also_seen"][0]["source_file"]} == set(old)
    new = dict(old)
    new[row["source_file"]] = {"ast_hash": "v2"}
    with pytest.raises(ValueError, match="unexplained symbol loss"):
        graphify_all._validate_clean(previous, current, old, new)
    new[row["also_seen"][0]["source_file"]] = {"ast_hash": "v2"}
    graphify_all._validate_clean(previous, current, old, new)


@pytest.mark.parametrize("metadata", [
    {"reverse_call": {"source_file": "stable"}},
    {"reverse_call": {"source_file": "pkg/client", "also_seen": [{"source_file": "stable"}]}},
    {"reverse_import": True},
    {"also_seen": [{"source_location": "L2"}]},
    {"also_seen": [None]},
])
def test_hidden_or_incomplete_contributor_blocks_retirement(retirement, metadata):
    previous, current, old, new = retirement
    previous["links"][0].update(metadata)
    with pytest.raises(ValueError, match="unexplained symbol loss"):
        graphify_all._validate_clean(previous, current, old, new)


@pytest.mark.parametrize("case", ["unchanged", "no-edges", "shared", "unknown", "missing-source",
                                  "other-origin", "located", "lost-definition", "missing-hash", "dangling"])
def test_sourceless_exception_needs_complete_provenance(retirement, case):
    previous, current, old, new = retirement
    if case == "unchanged":
        new = old
    elif case == "no-edges":
        previous["links"].clear()
    elif case == "shared":
        previous["links"].append(dict(source="dep", target="k", source_file="stable", _origin="ast"))
    elif case == "unknown":
        previous["links"][0]["source_file"] = "unknown"
    elif case == "missing-source":
        del previous["links"][0]["source_file"]
    elif case == "other-origin":
        previous["nodes"][-1]["origin_file"] = "stable"
    elif case == "located":
        previous["nodes"][-1]["source_location"] = "L12"
    elif case == "lost-definition":
        previous["nodes"][-1]["source_file"] = "stable"
    elif case == "missing-hash":
        new["pkg/client"] = {}
    elif case == "dangling":
        current["links"].append(previous["links"][0])
    with pytest.raises(ValueError):
        graphify_all._validate_clean(previous, current, old, new)
