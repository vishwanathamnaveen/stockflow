"""Recoverable, content-bound local batches. No serialized Python objects or input text."""
from __future__ import annotations

import hashlib
import io
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from common import write_atomic
from semantic_corpus import fingerprint


# A checkpoint can contain many inference batches. Limit CPU activation sizes
# independently of checkpoint frequency and the encoder's maximum input length.
CPU_BATCH_TOKENS = 2304


def cpu_budget(cfg):
    budget = cfg.get("cpu_batch_tokens", CPU_BATCH_TOKENS)
    if type(budget) is not int or budget < 0:
        raise ValueError("semantic.cpu_batch_tokens must be a nonnegative integer")
    return budget


@contextmanager
def build_threads(device, requested=None):
    """Limit intra-op CPU parallelism for a blocking build, never for queries."""
    if requested is not None and (type(requested) is not int or not 1 <= requested <= 256):
        raise ValueError("semantic.cpu_threads must be between 1 and 256")
    # A real Torch encoder already loaded its runtime. Leave other backends alone.
    torch = sys.modules.get("torch")
    if device != "cpu" or torch is None:
        yield None
        return
    original = torch.get_num_threads()
    threads = requested or min(4, original)
    if threads != original:
        torch.set_num_threads(threads)
    try:
        yield threads
    finally:
        if threads != original:
            torch.set_num_threads(original)


class Batches:
    def __init__(self, root: Path, profile, size: int, *, resume: bool, token_budget=0):
        if type(size) != int or not 1 <= size <= 8192:
            raise ValueError("semantic.checkpoint_windows must be between 1 and 8192")
        self.folder = root / ".pending"
        self.profile = fingerprint([profile, token_budget]) if token_budget else fingerprint(profile)
        self.token_budget = token_budget
        self.size = size
        self.resume = resume
        self.encoded = self.resumed = self.duplicates = self.tokens = 0
        self.forwards = self.padded_tokens = self.peak_tokens = 0
        self.progress = False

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

    def _groups(self, indices, lengths, batch_size):
        """Preserve token ordering even if the encoder internally sorts by character count."""
        if not self.token_budget:
            yield indices  # Existing backend controls its own batching.
            return
        first = 0
        for i, index in enumerate(indices):
            # Already sorted by token length, so this is the padded cost of
            # the entire candidate batch. A large single window stays intact.
            if i > first and (i - first == batch_size or (i - first + 1) * lengths[index] > self.token_budget):
                yield indices[first:i]
                first = i
        yield indices[first:]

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
        started = last = time.monotonic()
        if self.progress:
            print(f"  Encoding {len(order)} unique windows, duplicates {self.duplicates}", file=sys.stderr, flush=True)
        for start in range(0, len(order), self.size):
            group = order[start:start + self.size]
            path = self.folder / (fingerprint([self.profile, group]) + ".batch")
            vec = self._read(path, len(group))
            if vec is None:
                chunks = []
                for indices in self._groups([unique[k] for k in group], lengths, batch_size):
                    chunk = np.asarray(encoder.encode([windows[i] for i in indices], normalize_embeddings=True,
                                                     batch_size=batch_size, show_progress_bar=False), dtype='float32')
                    if chunk.ndim != 2 or len(chunk) != len(indices) or not chunk.shape[1] or not np.isfinite(chunk).all():
                        raise ValueError("incomplete or invalid embedding batch")
                    if self.token_budget:
                        padded = len(indices) * lengths[indices[-1]]
                        self.forwards += 1
                        self.padded_tokens += padded
                        self.peak_tokens = max(self.peak_tokens, padded)
                    chunks.append(chunk)
                vec = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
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
            if self.progress:
                now = time.monotonic()
                done = self.encoded + self.resumed
                if start == 0 or done == len(order) or now - last >= 10:
                    print(f"  Semantic windows {done}/{len(order)} ({self.resumed} resumed, {now-started:.1f}s)",
                          file=sys.stderr, flush=True)
                    last = now
        return [cache[k] for k in keys]

    def clear(self):
        if self.folder.resolve() == self.folder.absolute():
            for path in self.folder.glob('*.batch'):
                if path.is_file() and not path.is_symlink():
                    path.unlink(missing_ok=True)
