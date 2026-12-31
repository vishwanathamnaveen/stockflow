"""Paired accounting tests use fabricated local events and never assert real savings."""
import json
import sys

import pytest

import benchmark


def write(path, *rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def usage(call, amount):
    return dict(type="usage", id=call, model="private-model", content="never publish",
                usage=dict(input_tokens=amount - 3, cache_read_input_tokens=1, output_tokens=2))


def trial(folder, run, elapsed_ms, selected, story="private-story"):
    child = usage(run + "-agent", 10)
    write(folder / (run + "-parent.jsonl"), usage(run + "-host", 20), child)
    write(folder / (run + "-child.jsonl"), child)
    return dict(case=story, revision="private-revision", run=run, complete=True,
                gold=["a", "b"], selected=selected, elapsed_ms=elapsed_ms,
                parent=run + "-parent.jsonl", children=[run + "-child.jsonl"])


def execute(monkeypatch, folder, old, new):
    before = write(folder / "before.jsonl", *old)
    after = write(folder / "after.jsonl", *new)
    monkeypatch.setattr(sys, "argv", ["benchmark.py", "compare", str(before), str(after)])
    return benchmark.main()


def test_comparison_joins_cases_by_id_and_counts_unique_calls(tmp_path, monkeypatch, capsys):
    old = [trial(tmp_path, "one", 200, ["a", "other"]),
           trial(tmp_path, "two", 100, [], "second")]
    new = [trial(tmp_path, "three", 120, ["a", "b", "b"], "second"),
           trial(tmp_path, "four", 30, ["a"])]
    new[0]["children"] = []
    write(tmp_path / new[0]["parent"], usage("single", 12))
    assert execute(monkeypatch, tmp_path, old, new) == 0
    raw = capsys.readouterr().out
    assert all(secret not in raw for secret in ("private-", "never publish", "jsonl", "other", "one-host"))
    report = json.loads(raw)
    assert (report["cases"], report["token_savings_pct"], report["time_savings_pct"]) == (2, 30, 50)
    before, after = report["before"], report["after"]
    assert before["tokens"] == dict(input=52, output=8, total=60, cache_read=4,
                                     cache_write=None, reasoning=None)
    assert (before["calls"], after["calls"], after["agents"]) == (4, 3, 3)
    assert (before["recall"], before["precision"]) == (0.25, 0.5)
    assert (after["recall"], after["precision"]) == (0.75, 1)


@pytest.mark.parametrize("change", [
    {"case": "unmatched"}, {"run": "one"}, {"revision": "different"}, {"gold": ["other"]},
    {"elapsed_ms": False}, {"elapsed_ms": 0}, {"complete": False}, {"selected": "a"},
    {"children": ["not-found"]}, {"parent": "../outside.jsonl"}, {"parent": "one-parent.jsonl"}, {"gold": []},
])
def test_refuse_unmatched_or_incomplete_cases(tmp_path, monkeypatch, capsys, change):
    old = trial(tmp_path, "one", 100, [])
    new = trial(tmp_path, "two", 120, [])
    new.update(change)
    assert execute(monkeypatch, tmp_path, [old], [new]) == 2
    assert not json.loads(capsys.readouterr().out)["ready"]


@pytest.mark.parametrize("bad", [
    [dict(type="error", message="private")], [], [dict(type="turn.started")],
    [dict(usage("x", 4), status="failed")], [dict(usage("x", 4), type="unknown")],
    [usage("one-host", 20)], [usage("two-agent", 99)], [dict(usage("x", 4), model="other")],
    [dict(usage("x", 4), model=None)], [dict(usage("x", 4), id="")],
    [dict(type="turn.completed", model="private-model", usage={"input_tokens": 3, "output_tokens": 2})],
])
def test_propagate_invalid_child_evidence(tmp_path, monkeypatch, capsys, bad):
    old = trial(tmp_path, "one", 100, [])
    new = trial(tmp_path, "two", 120, [])
    write(tmp_path / new["children"][0], *bad)
    assert execute(monkeypatch, tmp_path, [old], [new]) == 2
    error = capsys.readouterr().out
    assert "private" not in error and "tokens" not in json.loads(error)


def test_duplicate_missed_and_empty_predictions(tmp_path, monkeypatch, capsys):
    a = trial(tmp_path, "one", 100, [])
    b = trial(tmp_path, "two", 120, [])
    c = trial(tmp_path, "three", 80, [], "third")
    assert execute(monkeypatch, tmp_path, [a, a], [b]) == 2
    assert execute(monkeypatch, tmp_path, [a, c], [b]) == 2
    capsys.readouterr()
    assert execute(monkeypatch, tmp_path, [a], [b]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["after"]["precision"] is None
    assert result["after"]["recall"] == 0 and result["time_savings_pct"] == -20
