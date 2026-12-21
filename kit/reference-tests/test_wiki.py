"""Repository wiki tests (tools/context/wiki.py, wiki_evidence.py, wiki_store.py, wiki_query.py).

    python -m pytest tools/context/reference-tests/test_wiki.py -q

Portable: every file is written under tmp_path and the wiki paths are pointed there; the application's own graphs,
wiki and documents are never read or touched.

  W1 evidence hashes follow content, not position       W7 a page whose parent is missing / duplicate ids fail
  W2 explanation drafts: fabrications are rejected      W8 publication switches the pointer, prunes, keeps current
  W3 Markdown renders safely (no HTML, script-safe JSON) W9 explanations: fresh / stale / absent by fingerprint
  W4 diagrams draw recorded edges only                  W10 Q&A never mixes a stale wiki into an answer
  W5 page fingerprint ignores line moves, digest doesn't W11 cross-service and interface hops are labelled
  W6 a generation with a broken citation, a changed span, W12 generated output is never an engine input;
     a prohibited path or an unrecorded edge is rejected     refresh skips the wiki when none is published
  W13 level simple vs detailed: precedence (command line > published > config), shorter tables and explanations
  W14 a file outside the source root (a script under resources/) keeps the package modules intact
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import common  # noqa: E402
import wiki  # noqa: E402
import wiki_evidence as we  # noqa: E402
import wiki_query  # noqa: E402
import wiki_store as store  # noqa: E402
from common import Symbol, data_digest  # noqa: E402


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A tiny application root: the wiki store and the evidence readers point at tmp_path."""
    for module in (we, store):
        monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(store, "WIKI", tmp_path / "artifacts" / "wiki")
    monkeypatch.setattr(store, "GENERATIONS", tmp_path / "artifacts" / "wiki" / "generations")
    monkeypatch.setattr(store, "NARRATIVE", tmp_path / "artifacts" / "wiki" / "narrative")
    monkeypatch.setattr(store, "CURRENT", tmp_path / "artifacts" / "wiki" / "current.json")
    monkeypatch.setattr(store, "VAR", tmp_path / "var" / "wiki")
    monkeypatch.setattr(store, "business_rule_id_pattern", lambda: r"BR-\d+")
    we.reset_cache()
    src = tmp_path / "src" / "orders.py"
    src.parent.mkdir(parents=True)
    src.write_text("def place(order):\n    check(order)\n    return save(order)\n\n\ndef check(order):\n"
                   "    if not order.lines:\n        raise ValueError('empty')\n", encoding="utf-8")
    return tmp_path


def record(rid="code:orders:src/orders.py::place", start=1, end=3, path="src/orders.py", kind="code", **facts):
    rec = we.make(kind, rid, service="orders", path=path, symbol=rid.rsplit("::", 1)[-1], start=start, end=end,
                  facts=facts)
    return rec


# --------------------------------------------------------------------------- W1


def test_w1_hash_covers_text_not_position(repo):
    a = we.make("code", "x", text="def f():\n    return 1")
    b = we.make("code", "x", text="def f():\r\n    return 1")
    c = we.make("code", "x", text="def f():\n    return 2")
    assert a["hash"] == b["hash"] != c["hash"]
    span = record()
    assert span["verify"] == "span" and span["excerpt"].startswith("def place(order):")
    assert we.current_span_hash("src/orders.py", 1, 3) == span["hash"]
    (repo / "src" / "orders.py").write_text("# moved\n" + (repo / "src" / "orders.py").read_text(), encoding="utf-8")
    assert we.current_span_hash("src/orders.py", 2, 4) == span["hash"]      # same text, new lines
    assert we.current_span_hash("src/orders.py", 1, 3) != span["hash"]
    assert we.current_span_hash("src/orders.py", 90, 95) is None             # out of range: never "valid"


# --------------------------------------------------------------------------- W2


def pack_and_draft(repo):
    place = record()
    rule = we.make("rule", "rule:BR-7", path="src/orders.py", symbol="BR-7", start=6, end=8,
                   facts={"rule": "An order needs at least one line."})
    pack = {"page_id": "services.orders", "input_fingerprint": "fp1", "snapshot_id": "s1",
            "evidence": [place, rule]}
    draft = {"schema_version": store.SCHEMA_VERSION, "page_id": "services.orders", "input_fingerprint": "fp1",
             "generator": "documentation-agent (test)",
             "sections": [{"heading": "Placing an order", "claims": [
                 {"id": "C-1", "support": "direct", "text": "`place` checks the order, then saves it.",
                  "evidence_refs": [place["id"]]},
                 {"id": "C-2", "support": "inference", "text": "Empty orders are refused (BR-7).",
                  "evidence_refs": [rule["id"]]}]}],
             "unknowns": ["Whether save retries is not shown."]}
    return pack, draft


def test_w2_a_grounded_draft_is_valid(repo):
    pack, draft = pack_and_draft(repo)
    assert store.validate_draft(draft, pack) == []


@pytest.mark.parametrize("mutate, expected", [
    (lambda d: d["sections"][0]["claims"][0].update(text="`place_legacy` saves twice."), "does not appear"),
    (lambda d: d["sections"][0]["claims"][0].update(text="`place` enforces BR-99."), "without citing rule:BR-99"),
    (lambda d: d["sections"][0]["claims"][0].update(evidence_refs=["code:orders:x.py::invented"]), "not in the pack"),
    (lambda d: d["sections"][0]["claims"][0].update(evidence_refs=[]), "no evidence_refs"),
    (lambda d: d["sections"][0]["claims"][0].update(text="see <script>x</script>"), "no code fences, HTML"),
    (lambda d: d["sections"][0]["claims"][0].update(text="see [docs](http://x)"), "no code fences, HTML"),
    (lambda d: d["sections"][0]["claims"][0].update(support="certain"), "support must be"),
    (lambda d: d["sections"][0]["claims"][1].update(id="C-1"), "unique"),
    (lambda d: d.update(input_fingerprint="old"), "evidence changed"),
    (lambda d: d.update(page_id="services.other"), "is not the pack's"),
    (lambda d: d.update(generator=""), "generator is required"),
])
def test_w2_fabrications_and_malformed_drafts_are_rejected(repo, mutate, expected):
    pack, draft = pack_and_draft(repo)
    mutate(draft)
    errors = store.validate_draft(draft, pack)
    assert any(expected in e for e in errors), errors


# --------------------------------------------------------------------------- W3


def test_w3_markdown_is_rendered_without_html_and_links_are_rewritten():
    md = ("# T\n\n<script>alert(1)</script> [place](cite:E-1) [orders](page:services.orders)\n\n"
          "```mermaid\nflowchart LR\n  n0[\"a\"] --> n1[\"b\"]\n```\n")
    out = wiki.to_html(md, {"services.orders": "services.orders.html"})
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert 'class="cite" data-cite="E-1"' in out and 'href="services.orders.html"' in out
    assert '<pre class="mermaid">' in out
    assert "<" not in wiki.script_json({"excerpt": "</script><!-- x"})


# --------------------------------------------------------------------------- W4 / W5


class FakeCatalog:
    def __init__(self, records):
        self.records = {r["id"]: r for r in records}


def test_w4_diagrams_only_draw_edges_with_evidence_and_sanitise_labels():
    ev = record()
    page = wiki.Page(FakeCatalog([ev]), "p", "P", "service")
    page.diagram("d", {"a": 'Orders "svc" | <x>', "b": "Billing"},
                 [{"from": "a", "to": "b", "label": "POST /x|y", "evidence": ev["id"]},
                  {"from": "a", "to": "missing", "label": "", "evidence": ev["id"]}])
    md = page.markdown()
    assert '"Orders \'svc\' \' \'x\'"' in md and "POST /x'y" in md
    assert md.count("-->") == 1                                  # the edge to an unknown node is not drawn
    assert page.diagrams[0]["edges"] == [{"from": 'Orders "svc" | <x>', "to": "Billing", "evidence": ev["id"]}]
    assert page.local == {ev["id"]: "E-1"}                       # its evidence is carried by the page


def test_w5_fingerprint_survives_a_line_move_but_the_page_digest_does_not(repo):
    before = record()
    moved = {**before, "start": 2, "end": 4}
    p1, p2 = wiki.Page(FakeCatalog([before]), "p", "P", "service"), wiki.Page(FakeCatalog([moved]), "p", "P", "service")
    for p in (p1, p2):
        p.add(f"Placed by {p.cite(before['id'])}")
    assert p1.fingerprint("pol") == p2.fingerprint("pol")
    e1, e2 = wiki._page_entry(p1, "f", "absent", None), wiki._page_entry(p2, "f", "absent", None)
    assert e1["markdown_digest"] != e2["markdown_digest"]        # citations moved: republish, keep explanation
    changed = wiki.Page(FakeCatalog([{**before, "hash": "other"}]), "p", "P", "service")
    changed.add(changed.cite(before["id"]))
    assert changed.fingerprint("pol") != p1.fingerprint("pol")


# --------------------------------------------------------------------------- W6 / W7 / W8


def write_generation(root: Path, gen_id: str, snapshot_id: str, *, md: str | None = None, evidence=None,
                     diagrams=None, pages=None) -> Path:
    gen = root / "artifacts" / "wiki" / "generations" / gen_id
    (gen / "pages").mkdir(parents=True)
    (gen / "evidence").mkdir()
    ev = evidence or {record()["id"]: record()}
    md = md if md is not None else f"# Orders\n\n[place](cite:E-1)\n"
    pages = pages or [{"page_id": "application", "title": "A", "parent_id": None, "file": "index.html"}]
    for entry in pages:
        rec = {"source_snapshot_id": snapshot_id, "content_digest": data_digest(md), "evidence": ev,
               "citations": {"E-1": next(iter(ev))}, "diagrams": diagrams or [], "claims": []}
        (gen / "pages" / f"{entry['page_id']}.md").write_text(md, encoding="utf-8")
        (gen / "evidence" / f"{entry['page_id']}.json").write_text(json.dumps(rec), encoding="utf-8")
    (gen / "registry.json").write_text(json.dumps({"generation": gen_id, "snapshot_id": snapshot_id,
                                                   "pages": pages}), encoding="utf-8")
    return gen


def test_w6_a_valid_generation_passes(repo):
    gen = write_generation(repo, "20260101T000000Z-aaaaaaaa", "s1")
    assert store.validate_generation(gen, "s1") == []


def test_w6_broken_generations_are_rejected(repo):
    ev = record()
    cases = {
        "citation E-2 does not resolve": dict(md="# O\n\n[x](cite:E-2)\n"),
        "changed while the wiki was built": dict(evidence={ev["id"]: {**ev, "hash": "0" * 16}}),
        "prohibited path": dict(evidence={"x": {**ev, "id": "x", "path": "var/context/snapshot.json"}}),
        "missing file": dict(evidence={"x": {**ev, "id": "x", "path": "src/gone.py"}}),
        "edge without recorded evidence": dict(diagrams=[{"id": "d", "nodes": ["a", "b"],
                                                          "edges": [{"from": "a", "to": "b", "evidence": "nope"}]}]),
    }
    for n, (expected, kw) in enumerate(cases.items()):
        gen = write_generation(repo, f"20260101T00000{n}Z-aaaaaaaa", "s1", **kw)
        errors = store.validate_generation(gen, "s1")
        assert any(expected in e for e in errors), (expected, errors)
    gen = write_generation(repo, "20260101T000009Z-aaaaaaaa", "s1")
    assert any("built from snapshot" in e for e in store.validate_generation(gen, "s2"))
    (gen / "pages" / "application.md").write_text("# tampered\n", encoding="utf-8")
    assert any("content digest" in e for e in store.validate_generation(gen, "s1"))


def test_w7_page_tree_must_be_consistent(repo):
    gen = write_generation(repo, "20260101T000000Z-aaaaaaaa", "s1", pages=[
        {"page_id": "application", "title": "A", "parent_id": None},
        {"page_id": "services.orders", "title": "O", "parent_id": "services.missing"},
        {"page_id": "Bad Id", "title": "B", "parent_id": None}])
    errors = store.validate_generation(gen, "s1")
    assert any("parent services.missing" in e for e in errors) and any("invalid page id" in e for e in errors)


def test_w8_publish_switches_pointer_and_prunes_old_generations(repo):
    snap = {"snapshot_id": "s1", "source_state_digest": "d", "base_commit": "", "working_tree": None}
    published = []
    for n in range(4):
        gen_id = f"2026010{n + 1}T000000Z-aaaaaaaa"
        tmp = repo / "artifacts" / "wiki" / "generations" / f".tmp-{gen_id}"
        write_generation(repo, f".tmp-{gen_id}", "s1")
        store.publish(tmp, gen_id, snap, keep=2)
        published.append(gen_id)
        assert store.current()["generation"] == gen_id
    left = sorted(p.name for p in store.GENERATIONS.iterdir())
    assert left == published[-2:]
    assert f"generations/{published[-1]}/site/index.html" in (store.WIKI / "index.html").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- W9 / W10


def test_w9_explanations_are_fresh_only_for_the_evidence_they_were_written_for(repo):
    pack, draft = pack_and_draft(repo)
    assert store.narrative("services.orders", "fp1") == ("absent", None)
    assert store.accept_draft(draft, pack) == []
    state, stored = store.narrative("services.orders", "fp1")
    assert state == "fresh" and stored["accepted_at"]
    assert store.narrative("services.orders", "fp2") == ("stale", None)
    bad = {**draft, "sections": [{"heading": "x", "claims": [{"id": "C-1", "support": "direct", "text": "t",
                                                               "evidence_refs": []}]}]}
    assert store.accept_draft(bad, pack) and store.narrative("services.orders", "fp1")[0] == "fresh"   # not replaced


def test_w10_query_uses_wiki_pages_only_from_a_fresh_published_generation(repo):
    ev = record()
    gen_id = "20260101T000000Z-aaaaaaaa"
    tmp = write_generation(repo, f".tmp-{gen_id}", "s1", evidence={ev["id"]: ev})
    snap = {"snapshot_id": "s1", "source_state_digest": "d", "base_commit": "", "working_tree": None}
    store.publish(tmp, gen_id, snap, keep=3)
    status = {"generation": gen_id, "core": {"state": "fresh"}, "stale_pages": [], "removed_pages": []}
    store.VAR.mkdir(parents=True, exist_ok=True)
    (store.VAR / "status.json").write_text(json.dumps(status), encoding="utf-8")
    assert [p["page_id"] for p in wiki_query._wiki_pages({ev["id"]})] == ["application"]
    assert all(p["derived"] for p in wiki_query._wiki_pages({ev["id"]}))
    for stale in ({**status, "stale_pages": ["application"]}, {**status, "core": {"state": "stale"}},
                  {**status, "generation": "other"}):
        (store.VAR / "status.json").write_text(json.dumps(stale), encoding="utf-8")
        assert wiki_query._wiki_pages({ev["id"]}) == []


# --------------------------------------------------------------------------- W11


def sym(qualname, file="services/orders/orders/domain.py", service="orders", refs=()):
    return Symbol(service, file, qualname, "method" if "." in qualname else "function", 1, 3, refs=set(refs))


def test_w11_outbound_rest_and_event_edges_are_labelled_by_how_they_were_found():
    cat = object.__new__(we.Catalog)
    cat.sg = {"edges": [
        {"type": "rest", "source": "orders", "target": "catalog", "api": "catalog:GET /p/{sku}",
         "client": "CatalogClient.get_product", "evidence": ["static"]},
        {"type": "publishes", "source": "orders", "target": "topic:order.placed", "symbol": "domain.place",
         "evidence": ["static"]},
        {"type": "rest", "source": "billing", "target": "catalog", "api": "catalog:GET /p/{sku}",
         "client": "CatalogClient.get_product", "evidence": ["static"]}]}
    place = sym("place", refs={"get_product", "save"})
    found = {(e["type"], how) for e, how in cat.outbound(place)}
    assert found == {("rest", "inferred (name-based)"), ("publishes", "static")}
    client = sym("CatalogClient.get_product", file="services/orders/orders/clients.py")
    assert [(e["target"], how) for e, how in cat.outbound(client)] == [("catalog", "static")]
    assert cat.outbound(sym("unrelated", refs={"save"})) == []


def test_w11_interface_methods_lead_to_their_implementations():
    iface = sym("OrderService", file="s/OrderService.java")
    iface_m = sym("OrderService.place", file="s/OrderService.java")
    impl = sym("OrderServiceImpl", file="s/OrderServiceImpl.java")
    impl_m = sym("OrderServiceImpl.place", file="s/OrderServiceImpl.java")
    table = {s.key: s for s in (iface, iface_m, impl, impl_m)}
    cat = object.__new__(we.Catalog)
    cat.exclude, cat.records = [], {}
    cat.links = {"orders": [(impl.key, iface.key, {"relation": "implements", "confidence": "EXTRACTED",
                                                   "source_location": "L1"})]}
    cat.symbol = table.get
    we._LINES["s/OrderServiceImpl.java"] = ("public class OrderServiceImpl implements OrderService {",)
    try:
        [(found, ev)] = cat.implementations(iface_m)
        [(back, ev_back)] = cat.interfaces_of(impl_m)
    finally:
        we._LINES.pop("s/OrderServiceImpl.java", None)
    assert found.key == impl_m.key and cat.records[ev]["facts"]["relation"] == "implements"
    assert back.key == iface_m.key and ev_back == ev                 # the same recorded edge, read backwards
    assert cat.implementations(impl_m) == [] and cat.interfaces_of(iface_m) == []


# --------------------------------------------------------------------------- W12


def test_w12_generated_output_is_never_an_input(repo, monkeypatch):
    monkeypatch.setattr(common, "ROOT", repo)
    assert common.is_generated_output(repo / "artifacts" / "wiki" / "generations" / "g" / "pages" / "x.md")
    assert common.is_generated_output(repo / "var" / "wiki" / "packs" / "p.json")
    assert not common.is_generated_output(repo / "docs" / "guide.md")
    assert we.is_generated("artifacts/wiki/narrative/p.json") and we.prohibited("artifacts/wiki/current.json")
    assert we.prohibited("../elsewhere/secret.py") and we.prohibited(".env") and not we.prohibited("src/orders.py")


def test_w12_refresh_skips_the_wiki_when_none_is_published(repo, monkeypatch, capsys):
    import refresh
    monkeypatch.setattr(refresh, "ROOT", repo)
    calls = []
    monkeypatch.setattr(refresh.subprocess, "run", lambda *a, **k: calls.append(a))
    refresh._wiki_status()
    assert calls == [] and capsys.readouterr().out == ""


# --------------------------------------------------------------------------- W13


def test_w13_level_precedence_command_line_then_published_then_config(repo, monkeypatch):
    monkeypatch.setattr(wiki, "ROOT", repo)
    assert wiki.policy()["level"] == "simple"                                  # default
    (repo / "config").mkdir()
    (repo / "config" / "wiki.yaml").write_text("wiki:\n  level: detailed\n", encoding="utf-8")
    assert wiki.policy()["level"] == "detailed"
    assert wiki.policy("simple")["level"] == "simple"
    assert wiki.policy("simple")["narrative_kinds"] == ["application", "service"]
    gen_id = "20260101T000000Z-aaaaaaaa"
    tmp = write_generation(repo, f".tmp-{gen_id}", "s1")
    reg = json.loads((tmp / "registry.json").read_text(encoding="utf-8"))
    (tmp / "registry.json").write_text(json.dumps({**reg, "level": "simple"}), encoding="utf-8")
    store.publish(tmp, gen_id, {"snapshot_id": "s1", "source_state_digest": "d", "base_commit": "", "working_tree": None},
                  keep=3)
    assert wiki.policy(published=True)["level"] == "simple"                    # status describes what is published
    assert wiki.policy()["level"] == "detailed"                                # build follows the config
    assert wiki.policy("detailed", published=True)["level"] == "detailed"
    (repo / "config" / "wiki.yaml").write_text("wiki:\n  level: tiny\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        wiki.policy()


def test_w13_simple_level_shortens_tables_and_explanations(repo):
    simple = object.__new__(wiki.Planner)
    simple.simple = True
    detailed = object.__new__(wiki.Planner)
    detailed.simple = False
    assert (simple.limit(), simple.limit(40), simple.limit(5)) == (wiki.SIMPLE_ROWS, wiki.SIMPLE_ROWS, 5)
    assert (detailed.limit(), detailed.limit(40)) == (None, 40)
    cat = FakeCatalog([])
    cat.more_hint = " Full list: `/build-wiki level=detailed`."
    page = wiki.Page(cat, "p", "P", "service")
    page.table(["A"], [[str(i)] for i in range(12)], limit=simple.limit(), what="rows")
    assert "2 more rows not shown" in page.markdown() and "level=detailed" in page.markdown()
    pack, draft = pack_and_draft(repo)
    assert store.validate_draft(draft, {**pack, "limits": {"claims": 1}}) and \
        any("at most 1" in e for e in store.validate_draft(draft, {**pack, "limits": {"claims": 1}}))
    assert store.validate_draft(draft, {**pack, "limits": {"claims": 999}}) == []   # never above the hard cap


def test_w14_files_outside_the_source_root_do_not_collapse_the_modules(monkeypatch):
    # a Java service with one browser script under resources/: the script must not remove the shared package prefix
    files = ["svc/src/main/java/com/acme/orders/controller/OrderController.java",
             "svc/src/main/java/com/acme/orders/domain/Order.java",
             "svc/src/main/resources/static/js/app.js"]
    index = type("Index", (), {"product_symbols": lambda self: [type("Sym", (), {"file": f})() for f in files]})()
    monkeypatch.setattr(we, "package_dir", lambda service: Path("svc/src/main/java"))
    monkeypatch.setattr(we, "rel", lambda path: Path(path).as_posix())
    monkeypatch.setattr(we, "symbol_index", lambda service: index)
    monkeypatch.setattr(we, "_COMMON_DIRS", {})
    assert [we.module_of("svc", f) for f in files] == ["controller", "domain", "js"]


def test_generation_retention_guards_and_rollback(repo,monkeypatch):
    import os
    monkeypatch.setattr(store,"LOCK",store.VAR/"build.lock")
    old = "20260101T000000Z-aaaaaaaa"
    active = "20260201T000000Z-bbbbbbbb"
    for name in (old,active):
        write_generation(repo,name,"s")
    store.CURRENT.write_text(json.dumps({"generation":active}))
    assert len(store.retained_generations()) == 2
    for name in (old,active):
        with pytest.raises(ValueError):
            store.retain(name,"quarantine")
    os.utime(store.GENERATIONS/old,(1,1))
    with store.build_lock(), pytest.raises(store.Locked):
        store.retain(old,"quarantine")
    store.retain(old,"quarantine")
    assert not (store.GENERATIONS/old).exists()
    (store.GENERATIONS/old).mkdir()
    with pytest.raises(ValueError):
        store.retain(old,"restore")
    (store.GENERATIONS/old).rmdir()
    store.retain(old,"restore")
    assert (store.GENERATIONS/old/"registry.json").is_file()
    try:
        (store.GENERATIONS/old/"alias").symlink_to(store.CURRENT)
    except OSError:
        return
    with pytest.raises(ValueError):
        store.retain(old,"quarantine")


def test_query_refreshes_in_order_and_halts_before_stale_query(monkeypatch,repo):
    import subprocess
    called=[]
    monkeypatch.setattr(wiki,"policy",lambda *a,**kw:{"level":"simple"})
    monkeypatch.setattr(wiki_query,"main",lambda *_:called.append("query") or 0)
    monkeypatch.setattr(subprocess,"call",lambda args,**kw:called.append(Path(args[1]).name) or 0)
    assert wiki.main(["query","orders","--refresh"])==0
    assert called==["refresh.py","wiki.py","query"]
    monkeypatch.setattr(subprocess,"call",lambda *a,**kw:2)
    assert wiki.main(["query","orders","--refresh"])==2 and called.count("query")==1
