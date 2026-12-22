"""A model name alone does not make two sets of embeddings interchangeable."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

import semantic_index as si


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.setattr(si, "INDEX_DIR", tmp_path)
    monkeypatch.setattr(si, "source_state", lambda: {})
    monkeypatch.setattr(si, "head_commit", lambda: "")
    monkeypatch.setattr(si, "settings", lambda: si.DEFAULTS)
    monkeypatch.setattr(si, "corpus", lambda: [dict(id="one", type="code", text="find the right handler")])
    monkeypatch.setattr(si, "encoder_profile", lambda _: {"loader": "fixture"})
    encoder = SimpleNamespace(max_seq_length=32, tokenizer=SimpleNamespace(encode=lambda t, **kw: t.split()),
                              encode=lambda rows, **kw: np.ones((len(rows), 3), dtype="float32"))
    monkeypatch.setattr(si, "model", lambda _: encoder)
    si._loaded.cache_clear()
    yield tmp_path
    si._loaded.cache_clear()


@pytest.mark.parametrize("profile", [None, {"loader": "other"}, {"loader": "fixture", "revision": "other"}])
def test_foreign_or_legacy_vectors_cannot_be_searched_or_reused(index, profile):
    meta = si.build()
    if profile is None:
        del meta["encoder"]
    else:
        meta["encoder"] = profile
    (index / "meta.json").write_text(json.dumps(meta))
    assert si.freshness()["encoder_changed"]
    with pytest.raises(si.IndexInconsistent, match="encoder"):
        si._read_consistent()
    assert si.build()["embedded_now"] == 1
    assert si.freshness()["state"] == "fresh"


def test_compatible_cache_does_not_load_weights(index, monkeypatch):
    si.build()
    monkeypatch.setattr(si, "model", lambda _: pytest.fail("loaded weights on warm refresh"))
    assert si.build()["reused"] == 1
    assert si._read_consistent()[0].ntotal == 1


def test_damaged_index_rejected_before_faiss_read(index, monkeypatch):
    si.build()
    (index / "index.faiss").write_bytes(b"bad")
    monkeypatch.setattr(si.time, "sleep", lambda _: None)
    monkeypatch.setattr(si.load_faiss(), "deserialize_index", lambda _: pytest.fail("loaded damaged bytes"))
    with pytest.raises(si.IndexInconsistent):
        si._read_consistent()


@pytest.mark.parametrize("filename", ["meta.json", "docs.jsonl", "vectors.npy", "index.faiss"])
def test_interrupted_build_recovers_when_only_one_artifact_is_damaged(index, filename):
    si.build()
    (index / filename).write_bytes(b"{")
    assert si.freshness() == {"state": "stale", "damaged": filename}
    repaired = si.build()
    assert repaired["reused"] == int(filename == "index.faiss")
    assert si.freshness()["state"] == "fresh"
    assert si._read_consistent()[0].ntotal == 1
