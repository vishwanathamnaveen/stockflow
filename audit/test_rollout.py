"""Installer tests run only on temporary isolated applications."""
from pathlib import Path
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

spec = importlib.util.spec_from_file_location("kit_install", Path(__file__).resolve().parents[1] / "install.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)


def test_guide_revisions_resolve_in_release_history():
    """A fresh clone must contain every kit revision used in the upgrade instructions."""
    if not (kit.HERE / ".git").exists() or not shutil.which("git"):
        pytest.skip("release history requires a Git checkout")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=kit.HERE, text=True).strip()

    if git("rev-parse", "--is-shallow-repository") == "true":
        pytest.skip("check the upgrade history in a full release clone")
    guide = (kit.HERE / "P0-CHANGES-AND-TESTING.txt").read_text(encoding="utf-8")
    revisions = set(re.findall(r"\b[0-9a-f]{7,12}\b", guide))
    assert revisions, "missing upgrade revisions"
    history = git("rev-list", "HEAD").splitlines()
    invalid = [rev for rev in sorted(revisions) if sum(h.startswith(rev) for h in history) != 1]
    assert not invalid, f"Unknown or ambiguous guide revisions: {invalid}"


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
    if layout == "monorepo":
        labels = app / "core/graphify-out/.graphify_labels.json"
        labels.parent.mkdir()
        labels.write_text('{"1":"Reviewed name"}')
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
    if layout == "monorepo":
        for name in (".graphify_build_state.json", ".graphify_labels.pending.json"):
            git(app, "check-ignore", f"core/graphify-out/{name}")
        assert ".graphify_labels.json" not in (app / ".gitignore").read_text()
    assert set(before.items()) <= set(snapshot(app).items())
    kit.restore(app,backup,True)
    assert snapshot(app) == before


@pytest.mark.parametrize("registry,config,flags", [
    ("host: app.example.invalid\nservices: {}\n", None, ["--backup"]),
    ("tenants:\n  pricing:\n    description: ''\n", None, []),
    (None, "project:\n  nested:\n    services_root: keep\nbrownfield:\n  layout:\n    common_root: shared\n",
     ["--upgrade", "--backup"]),
    ("services:\n  pricing:\n    path: pricing\n    owner: TBD\n    description: TBD\n", "", ["--upgrade"]),
    (None, None, ["--backup"]),
    (None, None, ["--no-discover"]),
], ids=["custom-host", "unrelated-section", "existing-layout", "both-existing", "fresh", "no-discover"])
def test_layout_preview_matches_install(tmp_path, monkeypatch, capsys, registry, config, flags):
    app, backup = tmp_path / "app", tmp_path / "backup"
    unit = app / "pricing"
    unit.mkdir(parents=True)
    (unit / "pyproject.toml").write_text('[project]\nname = "pricing"\n')
    (unit / "quote.py").write_text("def quote(value): return value\n")
    files = {"config/services.yaml": registry, ".claude/config.yaml": config}
    for name, content in files.items():
        if content is not None:
            (app / name).parent.mkdir(exist_ok=True)
            (app / name).write_bytes(content.encode())
    before = snapshot(app)
    argv = ["install", str(app), *flags]
    if "--backup" in flags:
        argv.append(str(backup))
    monkeypatch.setattr(sys, "argv", argv)
    assert kit.main() == 0
    preview = capsys.readouterr().out
    assert snapshot(app) == before and not backup.exists()
    argv.append("--apply")
    assert kit.main() == 0
    applied = capsys.readouterr().out
    assert before.items() <= snapshot(app).items()
    auto = registry is None and "--no-discover" not in flags
    for name, content in files.items():
        action = "keep (yours)" if content is not None else ("draft" if auto else "copy")
        for output in (preview, applied):
            assert [line.strip().removesuffix(name).strip() for line in output.splitlines()
                    if line.endswith("  " + name)] == [action]
    if auto:
        assert "    path: pricing" in (app / "config/services.yaml").read_text()
        if config is None:
            assert 'services_root: "."' in (app / ".claude/config.yaml").read_text()
    elif config is None:
        assert (app / ".claude/config.yaml").read_bytes() == (kit.KIT / ".claude/config.yaml").read_bytes()
        if registry is None:
            assert (app / "config/services.yaml").read_bytes() == (kit.SCAFFOLD / "config/services.yaml").read_bytes()
    if "--backup" in flags:
        kit.restore(app, backup, True)
        assert snapshot(app) == before


def test_guide_names_current_version_and_installed_commands(tmp_path, monkeypatch, capsys):
    guide = (kit.HERE / "P0-CHANGES-AND-TESTING.txt").read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["install", str(tmp_path), "--apply", "--no-dashboard"])
    assert kit.main() == 0
    stamp = json.loads((tmp_path/".claude/brownfield-kit.json").read_text())
    assert stamp["version"] in guide and stamp["version"] == kit.KIT_VERSION
    output = capsys.readouterr().out
    assert "run_tests.py --preflight" in output and "refresh.py --check --analysis" in output
    installed = tmp_path / "docs/context-engine/starter-kit"
    assert "docs/context-engine/starter-kit/01-SETUP.md" in output
    for path in (kit.HERE / "README.md", installed / "01-SETUP.md", installed / "03-EVALUATION.md"):
        text = path.read_text(encoding="utf-8")
        assert "--check --analysis" in text, path
        assert "only listed coverage gaps" not in text and "only coverage gaps the setup report" not in text
    for flag in ("--check --analysis", "--check --task", "--check --strict"):
        assert flag in guide
    for name in ("refresh", "harness", "index_baseline", "workflow", "manifest"):
        entry = f"tools/context/{name}.py"
        assert entry in guide
        assert (tmp_path / entry).read_bytes() == (kit.KIT / entry).read_bytes()
    for name in ("evidence_review", "boundary_evidence", "semantic_corpus", "embedding_batches", "suite_policy"):
        assert (tmp_path / "tools/context" / (name + ".py")).is_file()
