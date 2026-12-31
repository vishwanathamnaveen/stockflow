"""Exercise contention without waiting for a slow build or requiring system privileges."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

import common
import enrich_graph


@pytest.fixture
def marker(tmp_path, monkeypatch):
    path = tmp_path / "refresh.lock"
    monkeypatch.setattr(common, "LOCK_PATH", path)
    return path


def child(marker, crash=False):
    program = """
import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import common
common.LOCK_PATH=Path(sys.argv[2])
try:
    with common.refresh_lock():
        if sys.argv[3]=='crash': os._exit(17)
except common.RefreshLocked:
    sys.exit(3)
"""
    return subprocess.run([sys.executable, "-c", program, str(Path(common.__file__).parent),
                           str(marker), "crash" if crash else "probe"], timeout=30).returncode


def test_old_live_lock_is_exclusive(marker):
    with common.refresh_lock():
        before = marker.read_bytes()
        stamp = time.time() - 3601
        os.utime(marker, (stamp, stamp))
        assert child(marker) == 3
        assert common.refresh_in_progress() and marker.read_bytes() == before
    assert not common.refresh_in_progress() and child(marker) == 0


def test_recover_after_process_death(marker):
    assert child(marker, crash=True) == 17
    with common.refresh_lock():
        assert common.refresh_in_progress()
    assert not marker.exists()


def test_never_remove_another_owners_marker(marker):
    with common.refresh_lock():
        marker.write_bytes(b"other writer")
    assert marker.read_bytes() == b"other writer"


def test_clean_temp_on_interrupted_replace(tmp_path, monkeypatch):
    dest = tmp_path / "file"
    dest.write_bytes(b"original")
    def interrupt(*args):
        raise InterruptedError()
    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(InterruptedError):
        common.write_atomic(dest, b"changed")
    assert dest.read_bytes() == b"original" and list(tmp_path.iterdir()) == [dest]


def test_enrichment_uses_existing_parsed_text(monkeypatch):
    from types import SimpleNamespace
    index = SimpleNamespace(texts={"mod": "header\nfirst\nsecond\nend\n"})
    monkeypatch.setattr(enrich_graph, "symbol_index", lambda _: index)
    sym = SimpleNamespace(file="mod", service="module", start=2, end=3)
    assert enrich_graph._source(sym) == "first\nsecond"


def test_apple_silicon_native_load_order(monkeypatch):
    import builtins
    import platform
    modules = []
    previous = builtins.__import__
    def observe(name, *args, **kwargs):
        if name in ("torch", "faiss"):
            modules.append(name)
            return object()
        return previous(name, *args, **kwargs)
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(builtins, "__import__", observe)
    common.load_faiss()
    assert modules == ["torch", "faiss"]
