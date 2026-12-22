"""W01. Intake uses the same clarification file as the full workflow."""
import sys
import pytest
import yaml
import manifest


def test_mobile_triage_before_source_scan_and_resume(tmp_path, monkeypatch):
    change = tmp_path / "change.md"
    change.write_text("## Task text\n> Enable mobile checkout\n\n## Another heading\nIgnored")
    path = tmp_path / "clarifications.yaml"
    rows = [{"key": "product:" + k, "question": k + "?", "answer": a, "answered_by": ""}
            for k, a in [("offline", "Queue offline orders"), ("actor", "Signed-in buyers"),
                         ("payment", "Card only")]]
    path.write_text(yaml.safe_dump({"answers": rows}))
    argv = ["manifest.py", "--task-file", str(change), "--id", "CR-MOBILE", "--out", str(tmp_path)]
    monkeypatch.setattr(manifest, "source_state_files", lambda: pytest.fail("scanned sources"))
    monkeypatch.setattr(manifest, "semantic_required", lambda: pytest.fail("checked model policy"))
    for flags in (["--triage"], ["--discover"], []):
        monkeypatch.setattr(sys, "argv", argv + flags)
        assert manifest.main() == 3
    assert len(list(tmp_path.iterdir())) == 2
    for row in rows:
        row["answered_by"] = "owner"
    path.write_text(yaml.safe_dump({"answers": rows}))
    monkeypatch.setattr(sys, "argv", argv + ["--triage"])
    assert manifest.main() == 0
    monkeypatch.setattr(sys, "argv", argv)
    captured = []
    monkeypatch.setattr(manifest, "_build", lambda args, parser: captured.append(args.task) or 0)
    assert manifest.main() == 0
    assert all(row["answer"] in captured[0] for row in rows)
    assert captured[0].startswith("Enable mobile checkout") and "Ignored" not in captured[0]
    assert "Queue offline orders" not in change.read_text()


def test_intake_rejects_duplicates_and_leaves_technical_questions_for_discovery(tmp_path):
    path = tmp_path / "clarifications.yaml"
    path.write_text("answers: [{key: missing_tests}]")
    assert manifest.product_decisions(tmp_path) == ([], [])
    row = {"key": "product:actor", "question": "Who?"}
    path.write_text(yaml.safe_dump({"answers": [row, row]}))
    with pytest.raises(ValueError, match="unique"):
        manifest.product_decisions(tmp_path)


def test_story_preview_and_confirmed_query_are_separate(tmp_path, monkeypatch, capsys):
    import story
    doc = tmp_path/"clarifications.yaml"
    base = ["manifest.py","--task","Improve listing","--id","CR-1","--out",str(tmp_path)]
    row = dict(key="product:action",question="Which listing?",answer="list tokens for a selected user",answered_by="")
    doc.write_text(yaml.safe_dump({"answers":[row]}))
    monkeypatch.setattr(sys,"argv",base+["--story"])
    monkeypatch.setattr(manifest,"source_state_files",lambda: pytest.fail("source read"))
    assert manifest.main()==3
    assert row["answer"] not in capsys.readouterr().out
    row["answered_by"]="requester"
    entries = [row]+[dict(row,key="product:"+key,answer=value) for key,value in [
        ("actor","support analyst"),("benefit","check access"),("surface","user details"),
        ("accept_2","Empty result for a new user"),("accept_1","Return only matching tokens"),
        ("preserve","Never change global search")]]
    doc.write_text(yaml.safe_dump({"answers":entries}))
    before = doc.read_bytes()
    assert manifest.main()==0
    out = capsys.readouterr().out
    assert "As a support analyst" in out and "AC1 — Return only matching tokens" in out
    assert doc.read_bytes()==before and list(tmp_path.iterdir())==[doc]
    captured = []
    monkeypatch.setattr(manifest,"_build",lambda args,parser: captured.append(args) or 0)
    for mode in ("action","compact"):
        monkeypatch.setattr(sys,"argv",base+["--story-query",mode])
        assert manifest.main()==0
    assert captured[0].original_task == "Improve listing"
    assert captured[0].query_text=="Improve listing\nlist tokens for a selected user"
    assert "Return only matching tokens" in captured[1].query_text
    assert "Never change global search" in captured[1].task and "global search" not in captured[1].query_text
    assert not story.fields({"product:action":dict(row,answer="TBD")})
    with pytest.raises(SystemExit):
        monkeypatch.setattr(sys,"argv",base+["--story-query","action","--expand","extra"])
        manifest.main()


def test_shortlist_preserves_ambiguity_and_avoids_analysis(monkeypatch,tmp_path,capsys):
    import json
    import semantic_index
    hits = [dict(service="shop",symbol=s,file=f,line=2,via="code")
            for s,f in [("list","a"),("list","b"),("get","c"),("save","d"),("remove","e")]]
    monkeypatch.setattr(manifest,"analyse",lambda *a,**kw:pytest.fail("expanded dependencies"))
    monkeypatch.setattr(semantic_index,"INDEX_DIR",tmp_path)
    monkeypatch.setattr(manifest,"refresh_in_progress",lambda:False)
    monkeypatch.setattr(manifest,"semantic_seeds",lambda *args:(hits,None,{}))
    monkeypatch.setattr(manifest,"source_state",lambda:dict(source_state_digest="current"))
    monkeypatch.setattr(sys,"argv",["manifest.py","--task","List items","--shortlist","--out",str(tmp_path)])
    (tmp_path/"meta.json").write_text('{"source_state_digest":"current"}')
    assert manifest.main()==0
    rows=json.loads(capsys.readouterr().out)["review_only"]
    assert len(rows)==3 and len(rows[0]["locations"])==2 and rows[0]["symbol"]=="list"
    assert not (tmp_path/"baseline.json").exists()
    (tmp_path/"meta.json").write_text('{"source_state_digest":"old"}')
    with pytest.raises(SystemExit):
        manifest.main()


@pytest.mark.parametrize("field,value", [("answer", " TBD "), ("answered_by", "unknown"), ("answer", ["draft"])])
def test_unresolved_answers_stay_out_of_query_and_story(tmp_path, field, value):
    import story
    row = dict(key="product:action", question="Which?", answer="list tokens", answered_by="owner")
    row[field] = value
    (tmp_path / "clarifications.yaml").write_text(yaml.safe_dump({"answers": [row]}))
    assert manifest.product_decisions(tmp_path) == (["product:action"], [])
    assert story.fields({"product:action": row}) == {}


def test_intake_labels_are_not_identifiers_or_seed_words():
    import story
    title = "Change the `invoiceId` field"
    answers = {"product:action": {"answer": "list invoices", "answered_by": "owner"},
               "product:accept_1": {"answer": "Keep `tax_code`", "answered_by": "owner"}}
    task = title + "\n\nAccepted product decisions\naction — list invoices\naccept_1 — Keep `tax_code`"
    text = "\n\n".join(story.lexical_parts(task, answers))
    assert text == title + "\n\nlist invoices\n\nKeep `tax_code`"
    assert manifest.extract_terms(text)["identifiers"] == ["invoiceId", "tax_code"]
    assert story.lexical_parts(task, {}) == [task]
    assert story.lexical_parts(task + " and fees", answers) == [task + " and fees"]


def test_phrases_cannot_bridge_separate_answers():
    answers = {"product:action": {"answer": "list invoices", "answered_by": "owner"},
               "product:accept_1": {"answer": "Sort invoices", "answered_by": "owner"}}
    task = "Export queue\n\nAccepted product decisions\naction — list invoices\naccept_1 — Sort invoices"
    terms = manifest.intake_terms(task, answers)
    assert "queue_list" not in terms["bigrams"] and ("queue", "list") not in terms["phrases"]
    assert ("invoices", "sort") not in terms["phrases"]
    assert ("list", "invoices") in terms["phrases"] and "sort_invoices" in terms["bigrams"]
