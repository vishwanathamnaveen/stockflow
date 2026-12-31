import focus
import story


def test_layers():
    a = {"product:"+k:dict(answer=k,answered_by="Sam") for k in ("action","surface","accept_1","preserve")}
    assert story.refine("title", a, 0) == ("title", {})
    assert story.refine("title", a, 1) == ("title\naction\nsurface", {})
    assert story.refine("title", a, 2) == ("title\naction\nsurface\naccept_1\npreserve", {})
    a["product:preserve"]["answered_by"] = "pending"
    assert list(story.refine("title", a, 2)[1]) == ["preserve"]


def test_local_evidence():
    docs = [("LedgerEntry.unknown", "ledger entry\nreject debit"),
            ("else", "ledger\n"*100+"debit"), ("empty","")]
    idx = focus.Focus(docs)
    assert idx.rank("ledger entry debit")[0]["file"] == "LedgerEntry.unknown"
    assert idx.rank("absent") == []
    assert idx.rank("ledger entry debit") == focus.Focus(reversed(docs)).rank("ledger entry debit")


def test_boundary(tmp_path, make_test_link):
    (tmp_path/"binary").write_bytes(b"x\x00")
    (tmp_path/"plain").write_text("plain")
    make_test_link(tmp_path/"escape", __file__)
    assert list(focus.corpus(tmp_path,["binary","escape","plain"])) == [("plain","plain")]


def test_bounded_packet():
    rows = [dict(file=str(i),line=1) for i in range(9)]
    prior = dict(edit_candidates=["7"],edit_evidence=[rows[7]])
    out = focus.packet(prior,rows)
    assert out["review"] == [rows[7]] + rows[:4]
    assert out["advisory"] and prior["edit_candidates"] == ["7"]


def test_shared_snapshot_matches_fresh_queries():
    docs = [("checkout", "submitOrder(cart)\nquoteTotal(cart)"),
            ("billing", "quoteTotal(order)\nsubmitOrder(order)"),
            ("stock", "reserveItems(order)")]
    snapshot = focus.SourceSnapshot(docs)
    for action in ("submit order", "reserve items", "submit order"):
        task = dict(intent=action, surface="checkout", query=action + " checkout")
        shared = focus.architecture_scope(snapshot, task)
        assert shared == focus.architecture_scope(reversed(docs), task)
        assert len({row["file"] for row in shared}) == len(shared)
        assert shared


def test_functional_scope_requires_attribution():
    answers = {"product:"+k: dict(answer=k, answered_by="requester")
               for k in ("action", "surface", "accept_1", "preserve")}
    scope, missing = story.functional_scope("title", answers)
    assert not missing and scope["acceptance"] == ["accept_1"]
    answers["product:action"]["answered_by"] = ""
    scope, missing = story.functional_scope("title", answers)
    assert not scope and list(missing) == ["action"]
