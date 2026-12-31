"""Recoverable, content-bound local batches. No serialized Python objects or input text."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from common import write_atomic
from semantic_corpus import fingerprint


class Batches:
    def __init__(self, root: Path, profile, size: int, *, resume: bool):
        if type(size) != int or not 1 <= size <= 8192:
            raise ValueError("semantic.checkpoint_windows must be between 1 and 8192")
        self.folder = root / ".pending"
        self.profile = fingerprint(profile)
        self.size = size
        self.resume = resume
        self.encoded = self.resumed = self.duplicates = self.tokens = 0

    def _read(self, path, count):
        import numpy as np
        if not self.resume or path.is_symlink():
            return
        try:
            raw = path.read_bytes()
            if raw[:32] != hashlib.sha256(path.name.encode() + raw[32:]).digest():
                return
            vectors = np.load(io.BytesIO(raw[32:]), allow_pickle=False)
            if (vectors.ndim == 2 and len(vectors) == count and vectors.shape[1] > 0
                    and vectors.dtype == np.float32 and np.isfinite(vectors).all()):
                return vectors
        except (OSError, ValueError, EOFError, AttributeError):
            pass

    def encode(self, encoder, windows, lengths, batch_size):
        import numpy as np
        if self.folder.resolve() != self.folder.absolute():
            raise ValueError("linked embedding checkpoint directory")
        keys = [hashlib.sha256(w.encode()).hexdigest() for w in windows]
        unique = {key: i for i, key in enumerate(keys)}
        self.duplicates = len(keys) - len(unique)
        # Bound padding within a batch, then scatter to original document order for pooling.
        order = sorted(unique, key=lambda key: lengths[unique[key]])
        cache = {}
        for start in range(0, len(order), self.size):
            group = order[start:start + self.size]
            path = self.folder / (fingerprint([self.profile, group]) + ".batch")
            vec = self._read(path, len(group))
            if vec is None:
                vec = np.asarray(encoder.encode([windows[unique[k]] for k in group], normalize_embeddings=True,
                                               batch_size=batch_size, show_progress_bar=False), dtype='float32')
                if vec.ndim != 2 or len(vec) != len(group) or not vec.shape[1] or not np.isfinite(vec).all():
                    raise ValueError("incomplete or invalid embedding batch")
                self.encoded += len(group)
                self.tokens += sum(lengths[unique[k]] for k in group)
                if len(order) > self.size:
                    out = io.BytesIO()
                    np.save(out, vec, allow_pickle=False)
                    data = out.getvalue()
                    write_atomic(path, hashlib.sha256(path.name.encode() + data).digest() + data)
            else:
                self.resumed += len(group)
            cache.update(zip(group, vec))
        return [cache[k] for k in keys]

    def clear(self):
        if self.folder.resolve() == self.folder.absolute():
            for path in self.folder.glob('*.batch'):
                if path.is_file() and not path.is_symlink():
                    path.unlink(missing_ok=True)
