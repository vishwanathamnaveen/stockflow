"""Compare both kit search paths to the full inner-product ranking."""
import platform

import numpy as np
import pytest

import common


def test_single_query_kernel_preserves_all_rows_and_ties(faiss_runtime, monkeypatch):
    faiss = faiss_runtime
    rows = np.eye(5, dtype="float32")
    index = faiss.IndexFlatIP(5)
    index.add(rows)
    index = faiss.deserialize_index(faiss.serialize_index(index))
    query = np.array([0.25, 1, -1, 0.25, 0.5], dtype="float32")
    for force_kernel in (False, True):
        if force_kernel:
            monkeypatch.setattr(common, "load_faiss", lambda: faiss)
            monkeypatch.setattr(platform, "system", lambda: "Darwin")
            monkeypatch.setattr(platform, "machine", lambda: "arm64")
        scores, ids = common.flat_search(index, query)
        assert ids.tolist() == [[1, 4, 3, 0, 2]]
        np.testing.assert_allclose(scores, [[1, 0.5, 0.25, 0.25, -1]])


def test_flat_search_rejects_empty_or_mismatched_queries(faiss_runtime):
    index = faiss_runtime.IndexFlatIP(2)
    with pytest.raises(ValueError):
        common.flat_search(index, [0, 1])
    index.add(np.eye(2, dtype="float32"))
    with pytest.raises(ValueError):
        common.flat_search(index, [1])
