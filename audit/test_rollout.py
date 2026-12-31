"""Installer tests run only on temporary isolated applications."""
from pathlib import Path
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys

import pytest

spec = importlib.util.spec_from_file_location("kit_install", Path(__file__).resolve().parents[1] / "install.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)


def snapshot(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*")
            if p.is_file() and ".git" not in p.parts}


def test_interrupted_upgrade_can_resume_rollback(tmp_path, monkeypatch):
    app = tmp_path/"code with spaces"
    app.mkdir()
    (app/"CLAUDE.md").write_text("Keep these instructions")
    (app/"entry.ext").write_text("product")
    before = snapshot(app)
    backup = tmp_path/"private"
    original = kit.publish_file
    changes = []
    def interrupted(src, dst, expected):
        if len(changes) == 5:
            raise OSError("interrupted")
        original(src, dst, expected)
        changes.append(dst)
    monkeypatch.setattr(kit, "publish_file", interrupted)
    monkeypatch.setattr(sys, "argv", ["install",str(app),"--upgrade","--apply","--backup",str(backup)])
    with pytest.raises(OSError, match="interrupted"):
        kit.main()
    assert snapshot(app) != before and not (app/".claude/brownfield-kit.json").exists()
    monkeypatch.setattr(kit, "publish_file", original)
    kit.restore(app, backup, True)
    kit.restore(app, backup, True)
    assert snapshot(app) == before


@pytest.mark.parametrize("layout", ["plain","nested","parent","monorepo","worktree","submodule","no-node"])
def test_onboarding_layouts_preserve_native_files(tmp_path, layout, monkeypatch):
    app = tmp_path/"app"
    app.mkdir()
    def git(folder, *args):
        subprocess.run(["git","-c","user.name=Fixture","-c","user.email=qa@example.invalid",*args],
                       check=True,cwd=folder,capture_output=True)
    (app/"README.md").write_text("test")
    if layout != "plain":
        git(app, "init", "-q")
        git(app, "add", "README.md")
        git(app, "commit", "-qm", "baseline")
    if layout == "worktree":
        git(app, "worktree", "add", "--detach", str(tmp_path/"second"))
        app = tmp_path/"second"
    elif layout in ("parent","monorepo","submodule"):
        for name in ["core", "client"]:
            part = app/name
            part.mkdir()
            (part/"sample.ext").write_text(name)
            if layout == "parent":
                git(part,"init","-q")
        if layout == "submodule":
            git(app, "-c","protocol.file.allow=always","submodule","add",str(app), "child")
    elif layout == "nested":
        app = app/"application"
        app.mkdir()
    elif layout == "no-node":
        monkeypatch.setattr(shutil,"which",lambda _: None)
    for name in ["requirements.txt","pytest.ini",".coveragerc"]:
        (app/name).write_text("# keep custom config")
    before = snapshot(app)
    backup = tmp_path/"recovery"
    argv = ["install",str(app),"--backup",str(backup)]
    monkeypatch.setattr(sys, "argv",argv)
    assert kit.main() == 0 and snapshot(app) == before and not backup.exists()
    argv.append("--apply")
    assert kit.main() == 0
    assert json.loads((app/".claude/brownfield-kit.json").read_text())["version"] == kit.KIT_VERSION
    if layout == "no-node":
        assert not (app/".claude/settings.json").exists()
    if layout == "worktree":
        assert not (tmp_path/"app/.claude").exists()
    assert set(before.items()) <= set(snapshot(app).items())
    kit.restore(app,backup,True)
    assert snapshot(app) == before


def test_guide_names_current_version_and_installed_commands(tmp_path, monkeypatch):
    guide = (kit.HERE / "P0-CHANGES-AND-TESTING.txt").read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["install", str(tmp_path), "--apply", "--no-dashboard"])
    assert kit.main() == 0
    stamp = json.loads((tmp_path/".claude/brownfield-kit.json").read_text())
    assert stamp["version"] in guide and stamp["version"] == kit.KIT_VERSION
    for name in ("refresh", "harness", "index_baseline", "workflow", "manifest"):
        entry = f"tools/context/{name}.py"
        assert entry in guide
        assert (tmp_path / entry).read_bytes() == (kit.KIT / entry).read_bytes()
    for name in ("evidence_review", "boundary_evidence", "semantic_corpus", "embedding_batches", "suite_policy"):
        assert (tmp_path / "tools/context" / (name + ".py")).is_file()
