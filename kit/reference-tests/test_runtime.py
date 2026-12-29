"""Stack-neutral regression tests for retrieval, usage and benchmark integrity."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from functools import lru_cache

import numpy as np
import pytest
import benchmark
import focus
import focus_runtime as runtime
import retrieval
import semantic_index as si


def test_advisory_reuse_and_invalidation(tmp_path, monkeypatch):
    model = tmp_path / "model"
    model.mkdir()
    weights = model / "weights"
    weights.write_bytes(b"old")
    monkeypatch.setattr(
        si, "settings", lambda: dict(model=str(model), query_prefix="query:")
    )
    monkeypatch.setattr(si, "INDEX_DIR", tmp_path / "index")
    loads = []

    @lru_cache
    def fake(name):
        loads.append(name)
        return object()

    monkeypatch.setattr(si, "model", fake)
    encoded = []

    def encode(encoder, texts, prefix="", **kw):
        encoded.extend(texts)
        return np.asarray([[1.0, 0.0] for _ in texts]), len(texts)

    monkeypatch.setattr(si, "encode_texts", encode)
    docs = {"x": "calculate cost", "y": "cost total"}
    task = dict(query="calculate cost", intent="calculate", surface="cost")

    def run(ident="one", mode="on"):
        with retrieval.snapshot(tmp_path, docs.items()) as snap:
            return retrieval.evidence(snap, ident, task, mode, {})

    original, reused = run()
    assert not reused and encoded and len(loads) == 1
    encoded.clear()
    assert run() == (original, True)
    assert not run("two")[1] and not encoded
    docs["x"] = "calculate cost again"
    assert not run()[1] and len(encoded) == 1 and len(loads) == 1
    weights.write_bytes(b"other")
    assert not run()[1] and len(loads) == 2
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        snap.db.execute("UPDATE focus_vectors SET data=x'00'")
    encoded.clear()
    assert not run("three")[1] and encoded
    assert not run(mode="off")[1]


def test_semantic_adds_independent_candidate(monkeypatch):
    snap = focus.SourceSnapshot(
        [("one", "calculate charge"), ("two", "invoice settlement")]
    )
    monkeypatch.setattr(si, "available", lambda: True)
    monkeypatch.setattr(
        runtime, "vectors", lambda s, items, f: np.ones((len(items), 1))
    )

    def seeds(query, k, query_vector):
        assert query_vector.tolist() == [1.0]
        return [
            dict(file="two", line=1, symbol="settlement"),
            dict(file="bad", line=3),
        ], {}

    monkeypatch.setattr(si, "seed_search", seeds)
    task = dict(query="calculate charge", intent="calculate", surface="charge")
    rows, reason = focus.shortlist(snap, task, "on")
    assert reason == "semantic" and any(
        r["file"] == "two" and "semantic" in r["evidence"] for r in rows
    )
    assert not any(r["file"] == "bad" for r in rows)


def test_cross_boundary(tmp_path):
    docs = {
        "entry": "calculate charge\ncomputeCharge(ChargePayload)",
        "ChargePayload": "ChargePayload",
        "far": "computeCharge(ChargePayload)",
    }
    file = tmp_path / "g"
    file.write_text(
        json.dumps(
            dict(
                nodes=[
                    dict(
                        id="d",
                        qualname="computeCharge",
                        source_file="far",
                        source_location="L1",
                    )
                ],
                links=[],
            )
        )
    )
    with retrieval.snapshot(tmp_path, docs.items(), [("", file)]) as snap:
        result, _ = focus.shortlist(
            snap,
            dict(
                intent="calculate charge",
                surface="payload",
                query="calculate charge payload",
            ),
            "off",
        )
        assert any(
            "endpoint:computeCharge" in row["evidence"]
            for row in result
            if row["file"] == "far"
        )


def test_batch_isolation(monkeypatch):
    import io, sys, manifest

    before = sys.argv
    monkeypatch.setattr(manifest, "main", lambda: print(json.dumps(sys.argv)))
    row = runtime.request(dict(id="ticket", task="read"))
    assert "ticket" in row["result"] and sys.argv is before
    with pytest.raises(ValueError):
        runtime.request(dict(id="../escape", task="read"))


@pytest.mark.parametrize(
    "event",
    [
        dict(
            type="turn.completed",
            turn_id="r",
            usage=dict(input_tokens=10, cached_input_tokens=3, output_tokens=2),
        ),
        dict(
            type="assistant",
            message=dict(
                id="r",
                usage=dict(
                    input_tokens=6,
                    cache_read_input_tokens=3,
                    cache_creation_input_tokens=1,
                    output_tokens=2,
                ),
            ),
        ),
        dict(
            type="response.completed",
            response=dict(
                id="r",
                usage=dict(
                    input_tokens=10,
                    input_tokens_details=dict(cached_tokens=3),
                    output_tokens=2,
                ),
            ),
        ),
        dict(
            object="chat.completion",
            id="r",
            usage=dict(
                prompt_tokens=10,
                prompt_tokens_details=dict(cached_tokens=3),
                completion_tokens=2,
            ),
        ),
        dict(
            type="usage",
            id="r",
            usage=dict(input_tokens=7, cache_read_input_tokens=3, output_tokens=2),
        ),
    ],
)
def test_provider_usage(event):
    r = benchmark.summarize([event, event])
    assert (
        r["calls"] == 1
        and r["tokens"]["total"] == 12
        and r["tokens"]["cache_read"] == 3
    )
    assert r["tokens"]["reasoning"] is None


@pytest.mark.parametrize(
    "events",
    [
        [],
        [dict(type="turn.started")],
        [dict(type="error")],
        [
            dict(
                type="turn.completed",
                usage=dict(input_tokens=2, output_tokens=1, cached_input_tokens=3),
            )
        ],
        [dict(type="usage", id="one", usage=dict(input_tokens=1, output_tokens=-1))],
    ],
)
def test_missing_usage(events):
    with pytest.raises(ValueError):
        benchmark.summarize(events)


def test_preflight(tmp_path):
    import shutil

    src = Path(benchmark.__file__).resolve().parents[2]
    base = tmp_path / "baseline"
    kit = tmp_path / "kit"

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q", str(base))
    git(
        "-C",
        str(base),
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "source",
        "--allow-empty",
    )
    git("clone", "-q", str(base), str(kit))
    for part in ("tools/context", ".claude/hooks", ".claude/agents"):
        shutil.copytree(
            src / part,
            kit / part,
            ignore=shutil.ignore_patterns("__pycache__", "reference-tests"),
        )
    (kit / ".claude/settings.json").write_text(
        json.dumps(
            {
                "hooks": dict(
                    Stop=["token-metrics.mjs"], SessionEnd=["token-metrics.mjs"]
                )
            }
        )
    )
    (kit / ".claude/config.yaml").write_text("brownfield: {semantic: {model: sample}}")
    probes = [tmp_path / "a", tmp_path / "b"]
    for i, p in enumerate(probes):
        p.write_text(
            json.dumps(
                dict(
                    type="usage",
                    model="test",
                    id=str(i),
                    usage=dict(input_tokens=1, output_tokens=1),
                )
            )
        )
    args = SimpleNamespace(
        baseline=base,
        kit=kit,
        revision=git("-C", str(base), "rev-parse", "HEAD"),
        model="test",
        encoder="sample",
        probes=probes,
        index=False,
    )
    assert benchmark.preflight(args)["ready"]
    (kit / ".claude/hooks/lib/token-usage.mjs").write_text("stale")
    with pytest.raises(ValueError, match="installation mismatch"):
        benchmark.preflight(args)
