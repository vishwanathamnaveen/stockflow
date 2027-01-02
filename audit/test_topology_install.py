"""Exercise the opt-in CLI in an installed application. Substitute only the offline encoder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ENCODER = """
from types import SimpleNamespace
import numpy as np

class SentenceTransformer:
    max_seq_length = 512
    tokenizer = SimpleNamespace(encode=lambda text, **kw: text.split())

    def __init__(self, name, **kwargs):
        pass

    def encode(self, texts, **kwargs):
        return np.tile(np.array([[1, 0, 0]], dtype="float32"), (len(texts), 1))
"""


def test_installed_topology_refresh_and_catch_up():
    with tempfile.TemporaryDirectory(prefix="bf-local-") as work:
        folder = Path(work).resolve()
        app = folder / "Team space"
        app.mkdir()
        offline = folder / "encoder"
        offline.mkdir()
        (offline / "sentence_transformers.py").write_text(ENCODER, encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                   GRAPHIFY_MAX_WORKERS="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=os.pathsep.join(filter(None, (str(offline), os.getenv("PYTHONPATH")))))

        def run(*args, expected=0):
            proc = subprocess.run([sys.executable, *args], env=env, cwd=app, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=180)
            output = proc.stdout + proc.stderr
            assert proc.returncode == expected, (args, output[-5000:])
            return output

        run(ROOT / "install.py", app, "--apply", "--no-dashboard", "--no-discover")
        config = app / "config/services.yaml"
        config.write_text("services:\n  billing:\n    path: billing\n    owner: commerce\n"
                          "  profiles:\n    path: profiles\n    owner: identity\n", encoding="utf-8")
        billing = app / "billing" / "totals.py"
        profiles = app / "profiles" / "users.py"
        for source, function in ((billing, "total"), (profiles, "count")):
            source.parent.mkdir()
            source.write_text(f"def {function}(n):\n    return n + 1\n", encoding="utf-8")

        refresh = "tools/context/refresh.py"
        local = (refresh, "--stale", "--incremental-topology")
        check = (refresh, "--check", "--analysis")
        state = app / "var/context"
        db = state / "topology/topology.sqlite3"
        pending = state / "aggregate-pending.json"
        snapshot = state / "snapshot.json"
        overall = app / "graphify-out/graph.json"
        other = profiles.parent / "graphify-out/graph.json"
        run(refresh, "--stale")
        run(*check)
        baseline, untouched = overall.read_bytes(), other.read_bytes()
        first = run(*local)
        assert db.is_file() and not pending.exists(), first
        assert "graphify_all.py" not in first, first
        billing.write_text("def total(n):\n    return n + 2\n", encoding="utf-8")
        run(*check, "--incremental-topology", expected=2)
        changed = run(*local)
        evidence = json.loads(snapshot.read_bytes())
        assert evidence["analysis_only"] and pending.is_file(), changed
        assert evidence["refreshed"]["graphify"] == ["billing"], changed
        assert evidence["refreshed"]["topology"]["mode"] == "scoped", changed
        assert overall.read_bytes() == baseline and other.read_bytes() == untouched
        generation = db.stat().st_mtime_ns, snapshot.read_bytes()
        assert "No refresh needed" in run(*local)
        run(*check, "--incremental-topology")
        run(*check, expected=2)
        assert generation == (db.stat().st_mtime_ns, snapshot.read_bytes())
        run(refresh, "--stale")
        run(*check)
        assert not pending.exists()
        assert json.loads(snapshot.read_bytes())["status"]["overall-graph"]["state"] == "fresh"
