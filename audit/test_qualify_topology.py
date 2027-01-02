"""Exercise the local story runner without the private dataset or a graph installation."""
from copy import deepcopy
import json

import pytest

from qualify_topology import compare, facts, git, replay, slice_paths


def snapshot(names):
    return {
        "files": {name: {} for name in names},
        "nodes": [{"id": name, "label": name, "source_file": name,
                   "source_location": "L1"} for name in names],
        "edges": [{"source": names[0], "target": name, "relation": "calls",
                   "source_file": names[0], "source_location": "L2"} for name in names[1:]],
    }


def test_all_graph_facts_include_unchanged_sources_and_multiplicity():
    base = snapshot(["caller", "changed", "other"])
    assert slice_paths(base, {"changed"}) == {"caller", "changed"}
    next_graph = deepcopy(base)
    next_graph["nodes"][0]["source_location"] = "L3"
    next_graph["edges"][1].update(source="other", target="caller")
    next_graph["edges"].append(base["edges"][0])
    differences = compare(facts(base), facts(next_graph))
    assert differences["nodes"]["missing"] == 1
    assert differences["links"] == dict(expected=2, matched=1, missing=1, extra=2)
    with pytest.raises(ValueError):
        facts(snapshot(["single"]))


@pytest.mark.parametrize("sliced", [True, False])
def test_forward_reverse_replay_isolated(tmp_path, sliced, capsys):
    source = tmp_path / "demo project"
    source.mkdir()
    git(source, "init", "--quiet")
    for name in ("caller", "changed", "other"):
        (source / name).write_text("source line\n", encoding="utf-8")
    git(source, "add", ".")
    git(source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "baseline")
    revision = git(source, "rev-parse", "HEAD").decode().strip()
    (source / "changed").write_text("private line\n", encoding="utf-8")
    (source / "added").write_text("new line\n", encoding="utf-8")
    git(source, "add", ".")
    patch = tmp_path / "sample.patch"
    patch.write_bytes(git(source, "diff", "--cached"))
    graph = tmp_path / "previous.json"
    graph.write_text(json.dumps(snapshot(["caller", "changed", "other"])), encoding="utf-8")
    work = tmp_path / "scratch"
    work.mkdir()
    history = []

    def refresh(root, state, clean=False):
        state.mkdir(exist_ok=True)
        marker = state / "prior"
        before = marker.read_text() if marker.exists() else "none"
        after = "forward" if (root / "added").exists() else "base"
        history.append((before, after, clean))
        marker.write_text(after)
        print("private line")
        names = sorted(p.name for p in root.iterdir() if p.is_file())
        result = snapshot(names)
        if not clean and after == "forward":
            result["edges"][0]["source_location"] = "L4"
        return {"snapshot": result, "metrics": {"mode": "resolve", "log": "private line",
                                                "passes": [{"parsed": 2, "reused": 1, "requested": 3},
                                                           {"parsed": 1, "reused": 4, "requested": 5}]}}

    result = replay(source, {"one": patch, "two": patch}, work, refresh,
                    revision=revision, slice_graph=graph if sliced else None)
    assert result["scope"] == ("slice" if sliced else "full")
    assert not result["passed"]
    assert [row["match"] for row in result["runs"]] == [False, True, False, True]
    assert history.count(("base", "forward", False)) == 2
    assert history.count(("forward", "base", False)) == 2
    assert history.count(("none", "forward", True)) == 2
    assert result["runs"][0]["incremental"]["mode"] == "resolve"
    assert result["runs"][0]["incremental"]["counts"] == dict(parsed=3, reused=5, requested=8, passes=2)
    assert "private line" not in capsys.readouterr().out
    assert (source / "added").exists()
    assert (source / "changed").read_text() == "private line\n"
