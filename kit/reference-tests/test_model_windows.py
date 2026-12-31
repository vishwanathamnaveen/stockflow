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


@pytest.mark.parametrize("available,requested,active", [(8, None, 4), (2, None, 2), (8, 6, 6)])
def test_cpu_build_threads_restore_after_failure(monkeypatch, available, requested, active):
    import sys
    from types import SimpleNamespace
    from embedding_batches import build_threads
    changes = [available]
    runtime = SimpleNamespace(get_num_threads=lambda: changes[-1], set_num_threads=changes.append)
    monkeypatch.setitem(sys.modules, "torch", runtime)
    with pytest.raises(InterruptedError):
        with build_threads("cpu", requested) as threads:
            assert changes[-1] == active == threads
            raise InterruptedError()
    assert changes[-1] == available
    with build_threads("accelerator", requested) as threads:
        assert threads is None and changes[-1] == available


@pytest.mark.parametrize("value", [0, True, 257, 1.5, "4"])
def test_invalid_thread_limit(value):
    from embedding_batches import build_threads
    with pytest.raises(ValueError, match="cpu_threads"):
        with build_threads("cpu", value):
            pytest.fail("invalid value accepted")


def test_window_progress_counts_unique_and_resumed(tmp_path, capsys):
    from embedding_batches import Batches
    for resumed in (0, 3):
        batches = Batches(tmp_path, "profile", 2, resume=True)
        batches.progress = True
        vectors, count = si.encode_texts(Encoder(), ["a", "b", "!", "a"], batches=batches)
        log = capsys.readouterr().err
        assert len(vectors) == count == 4
        assert "3 unique windows, duplicates 1" in log
        assert f"Semantic windows 3/3 ({resumed} resumed" in log
        assert batches.encoded == 3 - resumed
