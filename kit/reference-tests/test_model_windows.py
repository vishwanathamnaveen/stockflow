"""Model limits are checked before encode, including special tokens and query prefixes."""
import numpy as np
import pytest

import enrich_graph
import semantic_index as si


class Tokenizer:
    def encode(self, s, add_special_tokens, truncation):
        assert add_special_tokens and not truncation
        return ["start", *s, "end"]


class Encoder:
    max_seq_length = 15
    tokenizer = Tokenizer()

    def encode(self, texts, **kwargs):
        self.seen = texts
        assert all(len(t) + 2 <= self.max_seq_length for t in texts)
        return np.array([[0., 1.] if "!" in t else [1., 0.] for t in texts], dtype="float32")


def test_long_query_keeps_suffix_and_prefix_per_window():
    encoder = Encoder()
    text = "change\nfield in a long story that ends in 界!"
    vectors, count = si.encode_texts(encoder, [text, "ok"], "task: ")
    assert count == len(encoder.seen) > 2
    assert all(t.startswith("task: ") for t in encoder.seen)
    assert "".join(t[6:] for t in encoder.seen[:-1]) == text
    assert vectors[0][1] > 0 and np.linalg.norm(vectors[0]) == pytest.approx(1)
    assert vectors[1].tolist() == [1., 0.]


def test_no_truncation_when_prefix_cannot_fit():
    with pytest.raises(ValueError, match="prefix"):
        si.encode_texts(Encoder(), ["x"], "way too long for this model")
    with pytest.raises(ValueError, match="tokenizer"):
        si.encode_texts(object(), ["x"])


def test_license_boilerplate_stays_out_of_summary():
    assert not enrich_graph.summary_doc("Licensed to the Apache Software Foundation (ASF) under one or more")
    assert enrich_graph.summary_doc("Copyright 2024\n\nRead pending orders") == "Read pending orders"
    assert enrich_graph.summary_doc("License renewal checks") == "License renewal checks"
