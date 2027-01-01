"""Disposable Git integration for the installed kit. Does not access the developer checkout."""
import json
from pathlib import Path
import sys

import pytest

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "kit/tools/context"))
import evaluate  # noqa: E402


@pytest.mark.parametrize("miss,explicit", [(False, False), (True, False), (True, True)],
                         ids=["fresh-install", "real-miss", "explicit-control"])
def test_k05_episode_after_install(tmp_path, monkeypatch, miss, explicit):
    """Fresh tooling is not an edit. A genuine unplanned product file must still count."""
    import os
    import subprocess

    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def run(*args):
        return subprocess.check_output(args, cwd=tmp_path, text=True, encoding="utf-8").strip()

    run("git", "init", "-q")
    tmp_path = tmp_path / "application folder"
    tmp_path.mkdir()
    unit, extra = "svc/unit.py", "svc/other.py"
    (tmp_path / "svc").mkdir()
    (tmp_path / unit).write_text("value = 1\n", encoding="utf-8")
    run("git", "add", "--", unit)
    run("git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
    base = run("git", "rev-parse", "--short", "HEAD")
    run(sys.executable, KIT / "install.py", tmp_path, "--apply", "--no-discover", "--no-dashboard")
    (tmp_path / "config/services.yaml").write_text("services:\n  svc:\n    path: svc\n", encoding="utf-8")
    folder = tmp_path / "artifacts/changes/CASE-1"
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"task": {"id": "CASE-1", "commit": base, "type": "bug", "objective": "Change value"},
                "workflow": {"selected": "guarded"}, "risk": {"level": "low"}, "confidence": {"overall": 0.6},
                "services": {"primary": "svc", "impacted": []}, "files": [unit]}
    (folder / "context-manifest.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    snapshot = run(sys.executable, "-c", "import json,sys; sys.path.insert(0,'tools/context'); "
                   "import common; print(json.dumps(common.product_files()))")
    (folder / "baseline.json").write_text(json.dumps({"files": json.loads(snapshot), "revision": 0,
                                                     "commit": base, "dependencies": {}}), encoding="utf-8")
    inventory = tmp_path / "var/context/installer-inventory.json"
    receipt = json.loads(inventory.read_text(encoding="utf-8"))
    assert "config/services.yaml" in receipt["files"] and unit not in receipt["files"]
    run(sys.executable, KIT / "install.py", tmp_path, "--apply", "--upgrade", "--no-discover", "--no-dashboard")
    assert json.loads(inventory.read_text(encoding="utf-8")) == receipt
    (tmp_path / unit).write_text("value = 2\n", encoding="utf-8")
    if miss:
        (tmp_path / extra).write_text("other = True\n", encoding="utf-8")
    files = [unit, extra] if miss else [unit]
    run(sys.executable, "tools/context/record_episode.py", "CASE-1", "--outcome", "failed",
        *(["--files", *files] if explicit else []))
    episode = json.loads((tmp_path / "artifacts/memory/episodes.jsonl").read_text(encoding="utf-8"))
    score = evaluate.scope_accuracy(manifest, episode)
    assert score["recall"] == (0.5 if miss else 1.0), score
    assert set(episode["files_changed"]) == set(files)
    assert episode["unpredicted_files"] == ([extra] if miss else [])
    if not explicit:
        assert "docs/business-rules.md" in episode["attribution"]["unchanged_setup"]
        with (tmp_path / "docs/business-rules.md").open("a", encoding="utf-8") as rules:
            rules.write("\nProject rule\n")
        run(sys.executable, "tools/context/record_episode.py", "CASE-1", "--outcome", "failed")
        latest = json.loads((tmp_path / "artifacts/memory/episodes.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert set(latest["files_changed"]) == set(files) | {"docs/business-rules.md"}
