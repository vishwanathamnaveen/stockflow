"""Review and admission across proposal, plan, reservation and verification."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

import common
import manifest
import scope_proposals as proposals


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def proposal(path, action="create", target="common", **more):
    return dict(path=path, target=target, action=action, reason="Implement AC-1",
                owner="platform", dependencies=[], migration="none") | more


def schema():
    return proposal("shared/sql/upgrade/2.1.0_schema/a.sql", "create_table", table="entries",
                    migration="expand", rollout={phase: "Check " + phase for phase in proposals.PHASES})


def plan(entries):
    return ("## Change plan\n\n### Steps\n\n| # | File | Change | Cites |\n|---|---|---|---|\n"
            + "".join(f"| {i} | {p['path']} | update {p.get('table', '')} | AC-1 |\n"
                      for i, p in enumerate(entries, 1)))


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    common_root = root / "shared"
    write(common_root / "settings.yml", "# disabled: true\n")
    targets = {"app": {"path": "."}}
    for module in (common, manifest):
        monkeypatch.setattr(module, "ROOT", root)
        monkeypatch.setattr(module, "COMMON", common_root)
        monkeypatch.setattr(module, "registry", lambda: targets)
        monkeypatch.setattr(module, "symbol_index", lambda _: SimpleNamespace(conventions=[], symbols=[],
                                                                             class_fields={}, texts={}))
    monkeypatch.setattr(common, "brownfield_config", lambda: {})
    monkeypatch.setattr(common, "LOCK_PATH", root / "var/refresh.lock")
    monkeypatch.setattr(common, "sql_table", lambda _: {"defined_in": []})
    monkeypatch.setattr(manifest, "LOCAL_STATE", root / "var")
    monkeypatch.setattr(manifest, "CHANGES", root / "artifacts/changes")
    return root


def prepare(root, entries):
    folder = manifest.CHANGES / "A"
    base = dict(files={}, dependencies={}, revision=0)
    prior = {"files": [item["path"] for item in entries], "task": {"id": "A"},
             "scope_proposal": proposals.validate(root, entries, manifest.analysis_targets())}
    proposals.snapshot(root, prior, base["files"])
    doc = plan(entries)
    write(folder / "change.md", doc)
    write(folder / "context-manifest.yaml", yaml.safe_dump(prior))
    write(folder / "baseline.json", json.dumps(base))
    return folder, prior, base, doc, proposals.review_digest(prior, base, doc)


def test_k07_k08_nested_create_dormant_config_schema_review_and_verify(repo, monkeypatch):
    entries = [proposal("shared/settings.yml", "edit"), proposal("shared/deep/module.new"), schema(),
               proposal("shared/tests/deep/test_handler.src")]
    folder, prior, base, doc, review = prepare(repo, entries)
    exists = lambda path: (repo / path).exists()
    assert manifest.check_plan(doc, prior, exists, lambda s: True)["ok"]
    assert not manifest.check_plan(plan(entries[:-1]), prior, exists, lambda s: True)["ok"]
    assert not manifest.check_plan(plan(entries + [proposal("shared/tests/test_x.src")]),
                                   prior, exists, lambda s: True)["ok"]
    assert not manifest.check_plan(doc.replace("entries", "replacement"), prior, exists, lambda s: True)["ok"]
    assert common.config_entries(repo / "shared/settings.yml") == []
    with pytest.raises(ValueError, match="reviewed-scope"):
        manifest.update_reservations(folder, "A", prior["files"])
    manifest.update_reservations(folder, "A", prior["files"], review)
    for item in entries:
        write(repo / item["path"], "changed\n")
    current = proposals.snapshot(repo, prior, {})
    assert "proposal_review" in manifest.scope_drift(prior, {}, base, current, review, doc)
    monkeypatch.setattr(common, "sql_table", lambda table: {"defined_in": [schema()["path"] + ":1"]})
    assert manifest.scope_drift(prior, {}, base, current, review, doc) == {}
    for modified in (doc.replace("update", "remove"), ""):
        assert "proposal_review" in manifest.scope_drift(prior, {}, base, current, review, modified)
    prior["scope_proposal"][1]["owner"] = "different"
    assert "proposal_review" in manifest.scope_drift(prior, {}, base, current, review, doc)


@pytest.mark.parametrize("entry", [
    proposal("shared/../x"), proposal("shared/./x"), proposal("shared/SETTINGS.yml"),
    proposal("shared/settings.yml"), proposal("shared/a", "edit"), proposal("shared/active", target="app"),
    proposal(".claude/config.yaml", target="app"), proposal("shared/a", owner=""),
    schema() | dict(rollout={"expand": "expand only"}), schema() | dict(migration="none"),
])
def test_k07_unsafe_or_incomplete_is_refused(repo, entry):
    with pytest.raises(ValueError):
        proposals.validate(repo, [entry], manifest.analysis_targets())


def test_k07_symlink_escape_before_and_after_approval(repo, make_test_link):
    entry = proposal("shared/link/new.src")
    folder, prior, base, doc, approved = prepare(repo, [entry])
    make_test_link(repo / "shared/link", repo / "var" if (repo / "var").is_dir() else repo)
    with pytest.raises(ValueError, match="symlink"):
        proposals.validate(repo, [entry], manifest.analysis_targets())
    with pytest.raises(ValueError, match="symlink"):
        manifest.update_reservations(folder, "A", prior["files"], approved)


def test_k23_atomic_retry_reviewed_recovery_and_owned_records(repo):
    path = "shared/deep/new.src"
    folder, prior, base, doc, review = prepare(repo, [proposal(path)])
    with pytest.raises(ValueError) as exc:
        manifest.update_reservations(folder, "A", [path, path.upper(), "extra.src", "shared/tests/test_extra.py"], review)
    for name in (path.upper(), "extra.src", "shared/tests/test_extra.py"):
        assert name in str(exc.value)
    assert not manifest.reservations()
    write(repo / path, "created before reservation")
    with pytest.raises(ValueError, match="--recover-created") as exc:
        manifest.update_reservations(folder, "A", [path], review)
    recovery = re.search(r"--recover-created ([0-9a-f]+)", str(exc.value))[1]
    write(repo / path, "substitution")
    with pytest.raises(ValueError, match="--recover-created"):
        manifest.update_reservations(folder, "A", [path], review, recovery)
    write(repo / path, "created before reservation")
    manifest.update_reservations(folder, "A", [path], review, recovery)
    records = ["artifacts/changes/A/change.md", "artifacts/changes/A/decision-ledger.md"]
    manifest.update_reservations(folder, "A", [path, *records], review)
    assert len(manifest.reservations()) == 3
    with pytest.raises(ValueError, match="outside planned scope"):
        manifest.update_reservations(folder, "A", ["artifacts/changes/B/change.md"], review)
    assert len(manifest.reservations()) == 3
    manifest.update_reservations(folder, "A", [])
    assert not manifest.reservations()


@pytest.mark.parametrize("relative", ["sql/upgrade/2.1.0_schema/a.sql", "upgrades/v32/next.sql"])
def test_k31_versioned_upgrades_and_configured_roots(repo, relative, monkeypatch):
    ddl = "CREATE TABLE reports (id int);"
    write(repo / "shared/examples" / relative, ddl)
    write(repo / "shared" / relative, "-- CREATE TABLE ignored")
    assert not common.migration_markers(["common"])
    write(repo / "shared" / relative, ddl)
    assert common.migration_markers(["common"])
    write(repo / "app/patches/run", "process")
    monkeypatch.setattr(common, "brownfield_config", lambda: {"migrations": {"paths": ["app/patches"]}})
    assert common.migration_markers(["app"])


def test_k06_shared_target_real_discovery_amendment_and_cli_proposal(tmp_path):
    # Run the CLI in a separate installation so cached registry and graph metadata cannot leak.
    root = tmp_path.resolve()
    tools = root / "tools/context"
    tools.mkdir(parents=True)
    for script in Path(manifest.__file__).parent.glob("*.py"):
        shutil.copyfile(script, tools / script.name)
    write(root / ".claude/config.yaml", "brownfield:\n  layout: {common_root: shared, common_package: '.'}\n")
    write(root / "config/services.yaml",
          "services:\n  alpha: {path: alpha}\n  beta: {path: beta}\nshared_suite: {owner: library-owner}\n")
    write(root / "shared/formatting.py", "def safe_label(value):\n    return value.strip()\n")
    for target in ("alpha", "beta"):
        write(root / target / "handler.py",
              "from formatting import safe_label\ndef handle(text):\n    return safe_label(text)\n")
        write(root / target / "tests/test_handler.py",
              "from handler import handle\ndef test_handle():\n    assert handle(' a ') == 'a'\n")
    write(root / "shared/application.yaml", "# inactive: true\n")
    entries = [proposal("shared/application.yaml", "edit"), proposal("shared/new/sub.src"), schema()]
    write(root / "proposal.yaml", yaml.safe_dump(entries))

    def cli(*args, code=0):
        run = subprocess.run([sys.executable, str(tools / "manifest.py"), *args], cwd=root,
                             capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        assert run.returncode == code, run.stderr + run.stdout
        return run.stdout

    build = ["--id", "A", "--task", "Refine display processing", "--semantic", "off"]
    cli(*build, "--service", "missing", code=2)
    cli(*build, "--service", "common", "--seed", "common:safe_label")
    folder = root / "artifacts/changes/A"
    m = common.load_yaml(folder / "context-manifest.yaml")
    assert m["services"]["primary"] == "common" and not m["seeds"]["unresolved"]
    assert set(m["services"]["impacted"]) == {"alpha", "beta"}
    assert len(m["tests"]["review_candidates"]) == 2
    assert m["config"]["service_registry"]["common"]["owner"] == "library-owner"
    cli("--amend", "A", "--add-seed", "alpha:handle", "--reason", "review callers",
        "--scope-proposal", "proposal.yaml", "--semantic", "off")
    amended = common.load_yaml(folder / "context-manifest.yaml")
    assert "alpha" in amended["services"]["must_change"]
    assert {p["path"] for p in entries} <= set(amended["files"])
    assert any(g["gate"] == "schema_rollout" for g in amended["risk"]["mandatory_gates"])
    doc = folder / "change.md"
    write(doc, doc.read_text(encoding="utf-8") + "\n" + plan(entries))
    output = cli("--check-plan", "A")
    digest = re.search(r"approval required\): ([0-9a-f]{64})", output)[1]
    cli("--reserve-files", "A", "--file", entries[1]["path"], code=2)
    cli("--reserve-files", "A", "--file", entries[1]["path"], "--reviewed-scope", digest)


def test_k31_expansion_precedes_provider_and_consumer_or_reports_cycle(repo):
    entries = [schema(), proposal("consumer/new", target="consumer", dependencies=["provider"]),
               proposal("provider/new", target="provider")]
    targets = ["consumer", "provider", "common"]
    steps = manifest.rollout_order(targets, [], "consumer", {}, [], [], [], entries)
    assert [s["service"] for s in steps] == ["common", "provider", "consumer"]
    assert steps[0]["files"] == [schema()["path"]]
    cyclic = {"dependencies": [{"provider": "consumer", "consumer": "provider"}]}
    steps = manifest.rollout_order(targets, [], "consumer", cyclic, [], [], [], entries)
    assert [s["service"] for s in steps if s.get("order_unresolved")] == ["consumer", "provider"]


def test_k07_amendment_preserves_owner_and_baseline_proof(repo, monkeypatch):
    old = proposal("shared/settings.yml", "edit")
    new = proposal("shared/new/file")
    original = {"files": {old["path"]: common.normalized_md5(repo / old["path"])}}
    entries = [old, new]
    proposals.validate(repo, entries, manifest.analysis_targets(), baseline=original)
    write(repo / new["path"], "unverified")
    with pytest.raises(ValueError, match="original baseline"):
        proposals.validate(repo, entries, manifest.analysis_targets(), baseline=original)
    monkeypatch.setattr(common, "sql_table", lambda name: {"defined_in": ["shared/existing.sql:1"]})
    with pytest.raises(ValueError, match="already exists"):
        proposals.validate(repo, [schema()], manifest.analysis_targets())
