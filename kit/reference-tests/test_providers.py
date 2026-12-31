"""Optional local graph evidence and usage counters."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import common
import focus
import providers
import retrieval
import retrieval_metrics
import semantic_index


def scip_fixture(root):
    if not os.getenv("SCIP_DESCRIPTOR"):
        pytest.skip("set SCIP_DESCRIPTOR to an official scip.proto descriptor set")
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    raw = Path(os.environ["SCIP_DESCRIPTOR"]).read_bytes()
    (root / "schema").write_bytes(raw)
    pool = descriptor_pool.DescriptorPool()
    for item in descriptor_pb2.FileDescriptorSet.FromString(raw).file:
        pool.Add(item)
    index = message_factory.GetMessageClass(pool.FindMessageTypeByName("scip.Index"))()
    doc = index.documents.add(relative_path="a")
    doc.occurrences.add(symbol="pkg payNow().", symbol_roles=1, range=[0, 0, 6])
    use = index.documents.add(relative_path="b").occurrences.add(symbol="pkg payNow().")
    use.single_line_range.end_character = 6
    return index.SerializeToString()


@pytest.mark.parametrize("kind", ["codegraph", "spannercg", "scip"])
def test_provider(tmp_path, kind):
    cfg = dict(
        kind=kind, path="index", metadata="meta", descriptor="schema", toolchain="v1"
    )
    raw = (
        scip_fixture(tmp_path)
        if kind == "scip"
        else json.dumps(
            dict(
                occurrences=[
                    ["a", 1, "pkg payNow().", True],
                    ["b", 1, "pkg payNow().", False],
                ]
            )
        ).encode()
    )
    (tmp_path / "index").write_bytes(raw)
    docs = {"a": "payNow()", "b": "payNow()"}
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        epoch = snap.epoch
        meta = dict(
            version=1,
            toolchain="v1",
            sha256=hashlib.sha256(raw).hexdigest(),
            files=snap.hashes,
        )
        if kind == "scip":
            meta["descriptor_sha256"] = hashlib.sha256(
                (tmp_path / "schema").read_bytes()
            ).hexdigest()
        (tmp_path / "meta").write_text(json.dumps(meta))
        providers.attach(snap, tmp_path, [cfg])
        graph = snap.provider
        key = (kind, "", "pkg payNow().")
        assert graph.resolve(key) == [("a", 1)] and graph.refs(key) == [("b", 1)]
        assert snap.epoch != epoch and graph.revision == snap.epoch
        assert graph.neighbors("a", "in")[0][-1] == "in:" + kind + "_reference"
        assert not graph.neighbors("b", kinds=["calls"])
        assert not graph.neighbors("a", budget=0)
        assert list(focus.trace(snap, [dict(file="a", line=1)], {"pay"}))[0][0] == "b"
    docs["b"] = "payNow(2)"
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        assert not snap.edges["a"] and snap.provider.coverage[0]["skipped"] == 1
    (tmp_path / "index").write_bytes(b"bad")
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        assert snap.provider.coverage[0]["unavailable"]
        assert "payNow" in snap.references


def test_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.delenv("BROWNFIELD_SESSION_ID", raising=False)
    with retrieval_metrics.measure("manifest"):
        pass
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("BROWNFIELD_TASK_ID", "private-task")
    monkeypatch.setenv("BROWNFIELD_SESSION_ID", "private-run")

    class Encoder:
        max_seq_length = 10
        tokenizer = str

        def encode(self, windows, **kwargs):
            return [[1.0, 0.0] for w in windows]

    encoder = Encoder()

    class Tokenizer:
        def encode(self, text, **kwargs):
            return list(text)

    encoder.tokenizer = Tokenizer()
    semantic_index.encode_texts(encoder, ["abc", "def"], prefix="!")
    raw = (tmp_path / "var/context/retrieval/metrics.jsonl").read_text()
    assert "private" not in raw
    row = json.loads(raw)
    assert row["success"] and row["embedding_tokens"] == 8 and row["windows"] == 2


@pytest.mark.skipif(not shutil.which("node"), reason="requires node")
def test_streamed_usage(tmp_path):
    path = tmp_path / "session.jsonl"
    events = []
    for i in ("1", "2"):
        call = dict(
            type="assistant",
            message=dict(
                id=i,
                model="test",
                role="assistant",
                usage=dict(input_tokens=8, output_tokens=2, cache_read_input_tokens=5),
                content=[
                    dict(
                        type="tool_use",
                        id=i,
                        name="Read",
                        input=dict(file_path="private-source"),
                    )
                ],
            ),
        )
        events.extend(
            [
                call,
                call,
                dict(
                    type="user",
                    message=dict(
                        role="user",
                        content=[dict(type="tool_result", tool_use_id=i, content="ok")],
                    ),
                ),
            ]
        )
    path.write_text("\n".join(map(json.dumps, events)))
    script = """import {parseSession,toRecord} from './.claude/hooks/lib/token-usage.mjs';
console.log(JSON.stringify(toRecord(parseSession(process.argv[1]))));"""
    raw = subprocess.check_output(
        ["node", "--input-type=module", "-e", script, str(path)],
        cwd=Path(__file__).resolve().parents[3 if Path(__file__).resolve().parents[1].name == "context" else 1],
        text=True,
    )
    payload = json.loads(raw)["payload"]
    assert "private-source" not in raw
    assert len(payload["calls"]) == 2 and payload["repeatedReadRequests"] == 1
    assert payload["calls"][0]["reasoning"] is None
    assert payload["calls"][0]["cacheRead"] == 5
    assert payload["resultBytesByPhase"] == {"investigation": 8}
