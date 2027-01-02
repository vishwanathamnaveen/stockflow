"""Exercise padded CPU inference limits without changing the encoder or checkpoint unit."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from embedding_batches import Batches, cpu_budget
import semantic_index as si


class Encoder:
    tokenizer = SimpleNamespace(encode=lambda text, **opts: ["start", *text.split(), "end"])
    max_seq_length = 10

    def __init__(self, stop=None):
        self.calls = []
        self.stop = stop

    def encode(self, texts, **options):
        self.calls.append(texts)
        if len(self.calls) == self.stop:
            raise InterruptedError()
        assert options["normalize_embeddings"]
        v = np.array([(1., sum(map(ord, text)) % 37) for text in texts], dtype="float32")
        return v / np.linalg.norm(v, axis=1, keepdims=True)


def build(path: Path, budget, *, size=128):
    return Batches(path, ["model", "revision"], size, resume=True, token_budget=budget)


def test_budget_counts_padding_and_preserves_duplicate_windows_and_document_order(tmp_path):
    # Actual lengths 3 and 5 sum to eight but need ten padded tokens. One
    # string has more characters yet fewer tokens than its neighbours.
    rows = ["a b c", "longidentifier", "d e f", "a b c", "two", "a b c d e f g", "z"]
    encoder = Encoder()
    b = build(tmp_path, 8)
    results, count = si.encode_texts(encoder, rows, batches=b, batch_size=2)
    expected, _ = si.encode_texts(Encoder(), rows)
    assert np.array_equal(results, expected)
    assert count == 7 and b.encoded == 6 and b.duplicates == 1
    assert b.tokens == 28
    assert (b.forwards, b.padded_tokens, b.peak_tokens) == (5, 28, 9)
    assert encoder.calls == [["longidentifier", "two"], ["z"], ["a b c"], ["d e f"], ["a b c d e f g"]]


def test_checkpoint_published_only_after_every_forward_and_bound_to_budget(tmp_path):
    rows = ["one", "two", "three", "four", "five", "six"]
    with pytest.raises(InterruptedError):
        si.encode_texts(Encoder(stop=5), rows, batches=build(tmp_path, 3, size=3))
    assert len(list((tmp_path / ".pending").glob("*.batch"))) == 1
    resumed = build(tmp_path, 3, size=3)
    result, _ = si.encode_texts(Encoder(), rows, batches=resumed)
    assert resumed.resumed == 3 and resumed.encoded == 3
    changed = build(tmp_path, 0, size=3)
    encoder = Encoder()
    other, _ = si.encode_texts(encoder, rows, batches=changed)
    assert changed.resumed == 0 and encoder.calls == [rows[:3], rows[3:]]
    assert np.array_equal(result, other)


def test_budget_never_discards_a_window_or_its_prefix(tmp_path):
    rows = ["one two three four five six seven eight nine ten eleven", "two"]
    encoder = Encoder()
    result, count = si.encode_texts(encoder, rows, "request ", batches=build(tmp_path, 6))
    reference, n = si.encode_texts(Encoder(), rows, "request ")
    assert count == n > len(rows)
    assert np.array_equal(result, reference)
    assert all(w.startswith("request ") for group in encoder.calls for w in group)


@pytest.mark.parametrize("value", [True, -1, 1.5, "32", None])
def test_invalid_cpu_budget(value):
    with pytest.raises(ValueError, match="cpu_batch_tokens"):
        cpu_budget({"cpu_batch_tokens": value})
