"""Real FAISS serialization with deterministic, offline fixture embeddings."""
import pytest
import semantic_index as si


def test_incremental_vectors_match_clean_after_edit_move_and_deletion(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    pytest.importorskip("faiss")
    encoded = []

    class Encoder:
        max_seq_length = 12

        class tokenizer:
            @staticmethod
            def encode(s, **kwargs):
                return [0, *s.encode(), 1]

        def encode(self, windows, **kwargs):
            assert all(len(self.tokenizer.encode(w)) <= self.max_seq_length for w in windows)
            encoded.extend(windows)
            values = np.asarray([[1, len(w), sum(w.encode()) % 31] for w in windows], dtype="float32")
            return values / np.linalg.norm(values, axis=1, keepdims=True)

    def doc(i, text, line=1):
        return {"id": i, "type": "code", "text": text, "links": [{"file": i, "line": line}]}

    docs = [doc("a", "first"), doc("b", "second"), doc("c", "third")]
    monkeypatch.setattr(si, "INDEX_DIR", tmp_path)
    monkeypatch.setattr(si, "settings", lambda: {"model": "fixture"})
    monkeypatch.setattr(si, "source_state", dict)
    monkeypatch.setattr(si, "head_commit", lambda: "")
    monkeypatch.setattr(si, "corpus", lambda: [dict(d) for d in docs])
    monkeypatch.setattr(si, "model", lambda name: Encoder())
    assert si.build()["embedded_now"] == 3
    docs[:] = [doc("a", "first", 9), doc("b", "second revised"), doc("d", "fourth")]
    encoded.clear()
    inc = si.build()
    assert (inc["reused"], inc["embedded_now"], inc["removed"]) == (1, 2, 1)
    assert inc["windows_encoded"] > 2 and "first" not in encoded
    full = si.build(full=True)
    assert all(inc[key] == full[key] for key in ("docs_sha", "vectors_sha", "index_sha"))
    monkeypatch.setattr(si, "model", lambda name: pytest.fail("model loaded on warm build"))
    assert si.build()["embedded_now"] == 0
