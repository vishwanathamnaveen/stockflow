"""Optional local counters. Missing provider data is never inferred from bytes."""

from contextlib import contextmanager
import hashlib
import json
import os
import time


def enabled():
    return bool(os.getenv("BROWNFIELD_TASK_ID") and os.getenv("BROWNFIELD_SESSION_ID"))


@contextmanager
def measure(phase):
    stats = {}
    if not enabled():
        yield stats
        return
    start = time.monotonic_ns()
    success = False
    try:
        yield stats
        success = True
    finally:
        from common import ROOT

        def tag(key):
            return hashlib.sha256(os.environ[key].encode()).hexdigest()

        row = dict(
            task=tag("BROWNFIELD_TASK_ID"),
            run=tag("BROWNFIELD_SESSION_ID"),
            phase=phase,
            success=success,
            elapsed_ns=time.monotonic_ns() - start,
            ended_ns=time.time_ns(),
        )
        for name in ("windows", "embedding_tokens"):
            if type(stats.get(name)) is int:
                row[name] = stats[name]
        try:
            folder = ROOT / "var/context/retrieval"
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "metrics.jsonl").open("a", encoding="utf8") as out:
                out.write(json.dumps(row) + "\n")
        except OSError:
            pass
