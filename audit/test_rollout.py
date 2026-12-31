"""Installer tests run only on temporary isolated applications."""
from pathlib import Path, PureWindowsPath
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

import pytest

spec = importlib.util.spec_from_file_location("kit_install", Path(__file__).resolve().parents[1] / "install.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)


def test_release_identity():
    """Keep the published entry points aligned with the installed candidate."""
    import yaml

    number = kit.KIT_VERSION.split("-rc.")[1]
    label = "RC" + number
    branch = "codex/brownfield-pilot-" + label.lower()
    workflow = kit.HERE / ".github" / "workflows" / f"{label.lower()}-rollout.yml"
    actions = yaml.load(workflow.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert actions["name"] == f"Brownfield {label} rollout"
    assert list(actions["on"]) == ["push"]
    assert actions["on"]["push"]["branches"] == [branch]
    for name in ("README.md", "RELEASE-NOTES.md", "P0-CHANGES-AND-TESTING.txt",
                 "CHANGELOG.md", "docs/OPERATIONS.md"):
        text = (kit.HERE / name).read_text(encoding="utf-8")
        assert kit.KIT_VERSION in text, name
        assert set(re.findall(r"codex/brownfield-pilot-rc\d+", text)) == {branch}, name
    with zipfile.ZipFile(kit.HERE / "audit/Brownfield-Test-Metrics.xlsx") as book:
        sheets = ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
        assert [s.get("name") for s in sheets if re.fullmatch(r"RC\d+", s.get("name"))] == [label]
        cells = b" ".join(book.read(p) for p in book.namelist()
                          if p.startswith("xl/worksheets/") or p == "xl/sharedStrings.xml")
        assert kit.KIT_VERSION.encode() in cells
        assert set(re.findall(rb"codex/brownfield-pilot-rc\d+", cells)) == {branch.encode()}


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


def test_non_ascii_checkout_with_redirected_console(tmp_path):
    app = tmp_path / "client 漢字"
    app.mkdir()
    backup = tmp_path / "backup"
    env = {**os.environ, "PYTHONIOENCODING": "cp1252:strict"}
    for args in (["--backup", backup], ["--backup", backup, "--apply"], ["--restore", backup, "--apply"]):
        proc = subprocess.run([sys.executable, kit.HERE / "install.py", app, *args],
                              env=env, capture_output=True)
        assert proc.returncode == 0, proc.stderr
    assert not snapshot(app)


@pytest.mark.parametrize("eol", [b"\r\n", b"\n"], ids=["crlf", "lf"])
def test_preserve_application_newlines(tmp_path, monkeypatch, eol):
    app = tmp_path / "client"
    app.mkdir()
    prefix = eol.join([b"# Client", b"local rules", b"", b"", b""])
    for name in ("CLAUDE.md", ".gitignore"):
        (app / name).write_bytes(prefix)
    monkeypatch.setattr(sys, "argv", ["install", str(app), "--apply"])
    assert kit.main() == 0
    for name in ("CLAUDE.md", ".gitignore"):
        data = (app / name).read_bytes()
        assert data.startswith(prefix)
        assert b"\n" not in data.replace(eol, b"") and b"\r" not in data.replace(eol, b"")

    instructions = app / "CLAUDE.md"
    next_section = eol.join([b"## More local rules", b"Leave unchanged.", b""])
    instructions.write_bytes(prefix + kit.CLAUDE_MARKER.encode() + eol + b"old" + eol + next_section)
    before = snapshot(app)
    backup = tmp_path / "backup"
    monkeypatch.setattr(sys, "argv", ["install", str(app), "--apply", "--upgrade", "--backup", str(backup)])
    assert kit.main() == 0
    data = instructions.read_bytes()
    assert data.startswith(prefix) and data.endswith(next_section) and b"old" + eol not in data
    kit.restore(app, backup, True)
    assert snapshot(app) == before


def test_stamp_order_is_independent_of_checkout_platform(tmp_path):
    # Exercise the Windows case-folded sort even on the Linux runner.
    class WindowsOrder(type(tmp_path)):
        def __lt__(self, other):
            return PureWindowsPath(self) < PureWindowsPath(other)

    for name in ("a.txt", "Z.txt"):
        (tmp_path / name).touch()
    assert [file.name for file in kit.files_under(WindowsOrder(tmp_path))] == ["Z.txt", "a.txt"]


@pytest.mark.parametrize("intro", [
    f'Read the section called "{kit.CLAUDE_MARKER}".\n',
    f"{kit.CLAUDE_MARKER}\nold kit instructions\n\n# Client policy\n",
], ids=["inline-marker", "next-top-heading"])
def test_upgrade_preserves_client_markdown(tmp_path, intro):
    dst = tmp_path / "CLAUDE.md"
    original = intro + "Keep this instruction.\n"
    dst.write_text(original, encoding="utf-8")
    plan = kit.Plan(tmp_path, apply=True, upgrade=True)
    kit.install_claude_md(plan)
    data = dst.read_text(encoding="utf-8")
    if intro.startswith(kit.CLAUDE_MARKER):
        assert data.endswith("# Client policy\nKeep this instruction.\n")
        assert "old kit instructions" not in data
    else:
        assert data.startswith(original)
    assert data.splitlines().count(kit.CLAUDE_MARKER) == 1
    kit.install_claude_md(plan)
    assert dst.read_text(encoding="utf-8") == data


@pytest.mark.parametrize("value", [[], {"hooks": None}, {"hooks": {"Stop": {}}},
                                  {"hooks": {"Stop": None}}, {"hooks": {"Stop": [None]}}])
def test_keep_unrecognized_settings(tmp_path, monkeypatch, value):
    monkeypatch.setattr(shutil, "which", lambda _: "node")
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    data = json.dumps(value).encode()
    path.write_bytes(data)
    for apply in (False, True):
        plan = kit.Plan(tmp_path, apply, upgrade=True)
        kit.install_settings(plan)
        assert plan.rows[0][0].startswith("keep")
        assert path.read_bytes() == data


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
        assert "    path: pricing" in (app / "config/services.yaml").read_text(encoding="utf-8")
        if config is None:
            assert 'services_root: "."' in (app / ".claude/config.yaml").read_text(encoding="utf-8")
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
