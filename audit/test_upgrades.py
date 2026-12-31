"""Exercise the published predecessors with the existing isolated restore drill."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
PREDECESSORS = (
    "4dfcefac003992fae8c9e54742bd3d10c89b8abe",  # 2.15.0
    "314e72f1a56d8ed83603fb11c59cdfcaab540888",  # incremental retrieval
    "ab17ec9b3ed4ab500d8dc72ae69854eb12f1bf4b",  # RC1
    "3cd4ac9788f532c87b5f2282304db2c9866f89eb",  # RC2
    "89250352a4cf29a13397dd3bf2a5db11dd40059b",  # RC3
    "4699103e813b846ba38e83062e0488ccba87ff02",  # Initial RC4 baseline
)


@pytest.mark.parametrize("revision", PREDECESSORS, ids=lambda rev: rev[:7])
def test_published_upgrade_and_restore(revision):
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        pytest.skip("release upgrades require a full Git checkout")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    if git("rev-parse", "--is-shallow-repository") == "true":
        pytest.skip("release upgrades require a full Git checkout")
    git("merge-base", "--is-ancestor", revision, "HEAD")
    # Keep checkout paths short on Windows. A detached worktree uses the host's
    # real Git line-ending and filesystem behavior without moving any branch.
    with tempfile.TemporaryDirectory(prefix="bf-") as scratch:
        prior = Path(scratch).resolve() / "prior"
        git("worktree", "add", "--quiet", "--detach", str(prior), revision)
        try:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
            env.pop("PYTHONOPTIMIZE", None)  # the existing drill verifies hashes with assert
            subprocess.run([sys.executable, "audit/upgrade_check.py", str(prior)],
                           cwd=ROOT, env=env, check=True)
        finally:
            git("worktree", "remove", str(prior))
