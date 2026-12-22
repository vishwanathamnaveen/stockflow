"""Discovery run without artifacts (manifest.py --discover) and the replay benchmark (evaluate.py replay).

    python -m pytest tools/context/reference-tests/test_discovery_run.py -q

  D  kit 2.15.0  --discover prints where the task lands and writes nothing (no change folder, baseline, manifest or
                 change.md); its seed list is the one change.md shows, plus each seed's file; replay scores a fresh
                 discovery against the builder's confirmed seeds and the files the change edited

Portable: inline fixtures, tmp_path and a stubbed analysis only, no code graph or semantic index.
"""
from __future__ import annotations

import sys

import evaluate
import manifest

SEED = {"symbol": "Resolver.resolve", "file": "svc/src/Resolver.java", "matched": "task identifier `resolve`"}


def fake_manifest(symbols=None, unknowns=None, source="lexical") -> dict:
    return {
        "task": {"id": "CR-1", "type": "feature", "mode": "execute", "objective": "Add CMS orders"},
        "intake": {"service_scores": {"svc": 9, "other": 0}},
        "services": {"primary": "svc", "must_change": ["svc"], "impacted": []},
        "seeds": {"source": source, "symbols": [SEED] if symbols is None else symbols, "expansions": [],
                  "identifiers": ["resolve"], "local_identifiers": [], "candidate_fields": ["orderType"],
                  "unresolved": ["cmsFlag"], "unconfirmed_word_matches": [],
                  "semantic_candidates": [{"service": "svc", "symbol": "Resolver.resolve", "score": 0.81,
                                           "via": "code svc:Resolver.resolve"},
                                          {"service": "svc", "symbol": "OrderType", "score": 0.77,
                                           "via": "code svc:OrderType"}],
                  "semantic_search": {"ran": True, "required": True, "candidates": 2, "note": None}},
        "dependencies": {"direct": [{"symbol": "Resolver.resolve"}], "transitive": [{"symbol": "Api.get"}],
                         "cross_service": []},
        "files": ["svc/src/Resolver.java", "svc/src/Api.java"], "edit_candidates": ["svc/src/Resolver.java"],
        "apis": [], "config": {},
        "unknowns": unknowns if unknowns is not None else [
            {"id": "U-1", "severity": "major", "text": "`cmsFlag` is a new concept"},
            {"id": "U-2", "severity": "minor", "text": "knowledge base absent"}],
        "confidence": {"overall": 0.62}, "risk": {"level": "medium", "score": 4, "mandatory_gates": []},
        "workflow": {"selected": "plan-approve-execute"},
    }


def test_d1_seed_lines_are_the_change_doc_list_plus_files():
    m = fake_manifest()
    plain, with_files = manifest.seed_lines(m), manifest.seed_lines(m, files=True)
    assert plain[0] == "- `Resolver.resolve` — task identifier `resolve`"
    assert with_files[0] == "- `Resolver.resolve` (svc/src/Resolver.java) — task identifier `resolve`"
    assert plain[1:] == with_files[1:]                                   # only the seed lines gain the file
    assert "- **unresolved (new concepts):** `cmsFlag`" in plain
    assert manifest.seed_lines(fake_manifest(symbols=[]))[0] == "- none resolved"


def test_d3_discovery_report_keeps_the_decision_facts_and_drops_minor_unknowns():
    report = manifest.discovery_report(fake_manifest())
    assert report.startswith("CR-1 discovery — nothing written.")
    for fact in ("primary=svc", "confidence=0.62", "risk=medium(4)", "workflow=plan-approve-execute",
                 "1 direct symbol(s), 1 transitive, 2 file(s)", "(svc/src/Resolver.java)",
                 "0.81 `svc:Resolver.resolve`", "U-1 major", "1 minor unknown(s) not listed"):
        assert fact in report, fact
    assert "knowledge base absent" not in report                       # minor: counted, not listed
    assert "service scores" not in report                             # one service scored: no table of zeros


def test_d4_discover_writes_nothing(tmp_path, monkeypatch, capsys):
    out = tmp_path / "CR-1"
    monkeypatch.setattr(manifest, "registry", lambda: {"svc": {}})     # no application registry needed
    monkeypatch.setattr(manifest, "analyse", lambda *a, **k: fake_manifest())
    monkeypatch.setattr(sys, "argv", ["manifest.py", "--task", "Add CMS orders", "--id", "CR-1",
                                      "--out", str(out), "--discover"])
    assert manifest.main() == 0
    assert not out.exists()                                          # no folder, baseline, manifest or change.md
    assert "CR-1 discovery — nothing written." in capsys.readouterr().out


def test_d5_discover_refuses_follow_up_modes(monkeypatch):
    monkeypatch.setattr(manifest, "registry", lambda: {"svc": {}})
    monkeypatch.setattr(sys, "argv", ["manifest.py", "--check-plan", "CR-1", "--discover"])
    try:
        manifest.main()
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("--discover with --check-plan must be refused")


def test_d6_replay_scores_seeds_semantic_scope_and_size():
    prior = fake_manifest(source="explicit", symbols=[SEED, {"symbol": "OrderType", "file": "svc/src/OrderType.java",
                                                             "matched": "explicit --seed"}])
    fresh = fake_manifest(symbols=[SEED, {"symbol": "Api.get", "file": "svc/src/Api.java", "matched": "task word"}])
    episode = {"files_changed": ["svc/src/Resolver.java", "svc/src/OrderType.java"]}
    row = evaluate.replay_scores(prior, fresh, episode, {"manifest_chars": 10, "change_doc_chars": 5,
                                                         "discovery_chars": 2})
    assert (row["confirmed"], row["seeds"], row["seed_hit"]) == (2, 2, 1)
    assert (row["seed_recall"], row["seed_precision"]) == (0.5, 0.5)
    assert row["semantic_hit"] == 2 and row["semantic_recall"] == 1.0    # both confirmed seeds are candidates
    assert row["scope_recall"] == 0.5 and row["missed"] == ["svc/src/OrderType.java"]
    assert row["scope_precision"] == 1.0                                 # the one edit candidate was edited
    assert row["primary_matches"] and row["manifest_chars"] == 10


def test_d7_replay_has_no_seed_scores_without_confirmed_seeds():
    row = evaluate.replay_scores(fake_manifest(source="lexical"), fake_manifest(), None,
                                 {"manifest_chars": 1, "change_doc_chars": 1, "discovery_chars": 1})
    assert row["confirmed"] == 0 and row["seed_recall"] is None and row["seed_precision"] is None
    assert "scope_recall" not in row                                     # no episode: no scope scores
    assert "| CR-1 | 1 / — |" in evaluate.replay_md([row])


def test_discovery_shortens_only_suggestions_and_keeps_review_separate():
    m = fake_manifest()
    m["seeds"]["candidate_fields"] = [f"field{i}" for i in range(10)]
    m["retrieval"] = {"semantic_index": {"review_only": [
        {"service": "other", "symbol": "normalize", "line": 23, "call": ".lower()"}]}}
    report = manifest.discovery_report(m)
    assert "field9" not in report and "+4 in manifest" in report
    assert "field9" in "\n".join(manifest.seed_lines(m))
    assert "via code svc:Resolver.resolve" not in report
    assert "Inspect only" in report and "other:normalize" in report and "L23" in report
    assert m["seeds"]["symbols"] == [SEED]


def test_proposal_does_not_offer_automatic_confirmation():
    report = fake_manifest(source="story")
    report["seeds"]["story_entry"] = dict(previous_service="web", previous_seeds=[{"symbol":"page.save"}],
                                            previous_identifiers=[], previous_local_identifiers=[])
    text = manifest.discovery_report(report)
    assert "page.save" in text and "Previous matches in `web`" in text
    assert "cannot authorize edits" in text and "same arguments to keep" not in text
