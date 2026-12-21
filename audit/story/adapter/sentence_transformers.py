"""Isolated CPU replay only. This directory must stay off the normal kit import path."""
import os
from pathlib import Path

import faiss
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

ASSETS = Path(os.environ["STORY_FIXTURE_ASSETS"])


class Counter:
    def __init__(self):
        self.tokenizer = Tokenizer.from_file(str(ASSETS / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()

    def encode(self, text, **kwargs):
        return self.tokenizer.encode(text).ids


class SentenceTransformer:
    max_seq_length = 256
    tokenizer = Counter()

    def __init__(self, name, **kwargs):
        if name != "BAAI/bge-small-en-v1.5":
            raise ValueError("Fixture model mismatch")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.model = ort.InferenceSession(str(ASSETS / "int8.onnx"), options)
        self.tok = Tokenizer.from_file(str(ASSETS / "tokenizer.json"))
        self.tok.enable_padding()
        self.tok.enable_truncation(max_length=self.max_seq_length)

    def encode(self, texts, **kwargs):
        vectors = []
        for start in range(0, len(texts), 24):
            batch = self.tok.encode_batch(texts[start:start + 24])
            inputs = {"input_ids": np.array([t.ids for t in batch]),
                      "attention_mask": np.array([t.attention_mask for t in batch]),
                      "token_type_ids": np.array([t.type_ids for t in batch])}
            feeds = {p.name: inputs[p.name] for p in self.model.get_inputs()}
            cls = self.model.run(None, feeds)[0][:, 0, :].copy()
            faiss.normalize_L2(cls)
            vectors.extend(cls)
        return np.array(vectors)
