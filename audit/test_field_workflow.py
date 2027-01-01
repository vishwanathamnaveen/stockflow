"""Check the shipped workflow against the CLI, template and role contracts."""
from datetime import date
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

KIT = Path(__file__).resolve().parents[1] / "kit"
TOOLS = KIT / "tools/context"
DOCS = KIT / ".claude"
sys.path.insert(0, str(TOOLS))
import common
import scope_proposals
import workflow


def read(path):
    return (DOCS / path).read_text(encoding="utf-8")


def test_k20_product_answers_have_one_author():
    skill = read("skills/brownfield-context/SKILL.md")
    builder = read("agents/context-builder-agent.md")
    intake = read("commands/prepare-story.md")
    assert all("only the main session" in doc.lower() for doc in (skill, builder, intake))
    assert "Append one row per such choice" not in skill
    assert "return each key, question and affected decision" in builder
    assert "attributed product decisions" in read("agents/orchestrator-agent.md")


def test_k26_registered_roles_and_read_only_review_boundaries():
    scope = yaml.safe_load(read("scope.yaml"))["agents"]
    for role in workflow.HANDOFF_ROLES:
        path = DOCS / "agents" / f"{role}.md"
        assert workflow.load_yaml_header(path)["name"] == role
        assert role in scope
        if role not in (workflow.BUILD_ROLE, "change-agent"):
            assert scope[role].get("brownfield_write", scope[role]["write"]) == []
        for ref in re.findall(r"\.claude/subagents/([\w-]+\.md)", path.read_text(encoding="utf-8")):
            assert (DOCS / "subagents" / ref).is_file()
    for reviewer in ("code-review-agent", "security-agent", "change-judge"):
        text = read(f"agents/{reviewer}.md")
        assert "Hashes identify" in text and "trusted" in text
    shared = scope["change-agent"]["shared_write"]
    assert shared["default"] == "deny" and "task_reservation" in shared["require"]


def test_k32_real_template_keeps_independent_verdict_outside_generated_check():
    template = read("templates/change-template.md")
    verdict = "Revision 2 · Reviewer independent · Date 2027-01-01 · Repair rounds 0\n\nVerdict: CLEAR"
    current = re.sub(r"Revision \{\{revision\}\}.*?Verdict: [^\n]+", verdict, template, flags=re.S)
    for result in ("pending", "passed"):
        current = common.put_section_block(current, "Goldfish review", "plan-check", result, "manifest")
    record = common.section_body(current, "Goldfish review")
    assert record.count(verdict) == 1
    assert common.read_generated_block(record, "plan-check").strip() == "passed"
    assert "one independent verdict per reviewed revision" in read("commands/build-context.md")


def test_k33_skill_proposal_runs_against_real_admission(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    for name in ("orders", "shared"):
        (root / name).mkdir()
    (root / "shared/application.yaml").write_text("# inactive: true\n", encoding="utf-8")
    monkeypatch.setattr(common, "ROOT", root)
    monkeypatch.setattr(common, "COMMON", root / "shared")
    monkeypatch.setattr(common, "registry", lambda: {"orders": {"path": "orders"}})
    monkeypatch.setattr(common, "sql_table", lambda _: {"defined_in": []})
    skill = read("skills/brownfield-context/SKILL.md")
    sample = skill.split("## Proposing exact paths", 1)[1].split("```yaml\n", 1)[1].split("\n```", 1)[0]
    entries = scope_proposals.validate(root, yaml.safe_load(sample), common.analysis_targets())
    assert [entry["action"] for entry in entries] == ["edit", "create", "create_table"]
    assert '--seed "limits.request.*"' in skill and '--service common --seed common:' in skill


def test_k39_redirected_cli_help_matches_installed_workflow(tmp_path):
    directory = tmp_path / "équipe 工程"
    directory.mkdir()
    docs = "\n".join(read(name) for name in ("agents/context-builder-agent.md", "agents/change-agent.md",
                                              "commands/refresh-context.md", "commands/implement-change.md",
                                              "skills/brownfield-context/SKILL.md"))
    for tool, options in (
        (TOOLS / "workflow.py", ("--decision", "--previous", "--confirmed", "--page", "--packet-sha256")),
        (TOOLS / "manifest.py", ("--focus-status", "--read-only", "--scope-proposal", "--reviewed-scope",
                                 "--service", "--seed", "--recover-created")),
        (KIT / "scripts/run_tests.py", ("--verification", "--task")),
    ):
        run = subprocess.run([sys.executable, str(tool), "--help"], cwd=directory, capture_output=True,
                             timeout=45, env={**os.environ, "PYTHONIOENCODING": "ascii"})
        assert run.returncode == 0, run.stderr
        help_text = run.stdout.decode("utf-8")
        for option in options:
            assert option in docs and option in help_text


def test_k22_real_decision_table_accepts_two_owners_and_detects_substitution():
    manifest = dict(task={"id": "R"}, workflow={"selected": "guarded"},
                    services={"must_change": ["common"], "impacted": ["orders"]}, revision=2)
    owners = {"common": {"owner": "One"}, "orders": {"owner": "Two"}}

    def status(doc):
        return workflow.decision(manifest, {"revision": 0, "files": {}}, doc, owners, today=date(2027, 1, 1))

    def update(doc, key, value):
        pattern = r"(?m)^\| \*\*" + key + r"\*\* \| .*$"
        assert len(re.findall(pattern, doc)) == 1
        return re.sub(pattern, f"| **{key}** | {value} |", doc)

    doc = read("templates/change-template.md")
    assert status(doc)["status"] == "Pending Approval"
    for key, value in (("Status", "Ready"), ("Implementer", "Developer"), ("Approval expires", "2027-01-31"),
                       ("Approval", "Approved by Reviewer 2027-01-01"),
                       ("Owner sign-off", "common: One 2027-01-01<br>orders: Two 2027-01-01")):
        doc = update(doc, key, value)
    signed = update(doc, "Review digest", status(doc)["review_digest"])
    assert status(signed)["status"] == "Approval recorded" and not status(signed)["authorization"]
    assert status(update(signed, "Implementer", "Other"))["status"] == "Pending Approval"
