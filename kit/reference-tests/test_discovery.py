"""Layout discovery from an application folder (tools/context/discover.py).

    python -m pytest tools/context/reference-tests/test_discovery.py -q

Portable: every repository shape is built under tmp_path. No git anywhere (git is optional).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import discover  # noqa: E402


def put(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


JAVA_PKG = "src/main/java/com/acme/{m}/deep/er/still/{c}.java"
POM = "<project><artifactId>{a}</artifactId>{deps}</project>"


def maven_multi(root: Path) -> Path:
    return put(root, {
        "pom.xml": "<project><artifactId>parent</artifactId><packaging>pom</packaging>"
                   "<modules><module>orders-service</module><module>billing-service</module><module>shared-lib</module></modules></project>",
        "orders-service/pom.xml": POM.format(a="orders-service", deps="<dependencies><dependency><artifactId>shared-lib</artifactId></dependency></dependencies>"),
        "orders-service/" + JAVA_PKG.format(m="orders", c="OrdersApp"): "@SpringBootApplication public class OrdersApp { public static void main(String[] a) {} }",
        "orders-service/src/test/java/com/acme/orders/OrdersAppTest.java": "class OrdersAppTest {}",
        "billing-service/pom.xml": POM.format(a="billing-service", deps="<dependencies><dependency><artifactId>shared-lib</artifactId></dependency></dependencies>"),
        "billing-service/" + JAVA_PKG.format(m="billing", c="BillingApp"): "@SpringBootApplication class BillingApp {}",
        "shared-lib/pom.xml": POM.format(a="shared-lib", deps=""),
        "shared-lib/" + JAVA_PKG.format(m="shared", c="Money"): "public record Money(long cents) {}",
        "docs/business-rules.md": "| ID | Rule | Where |\n|---|---|---|\n| BR-1 | a | `OrdersApp` |\n| BR-2 | b | `BillingApp` |\n",
    })


def test_d1_maven_multi_module_with_shared_library(tmp_path):
    p = discover.plan(maven_multi(tmp_path))
    by_path = {s["path"]: s for s in p["services"]}
    assert set(by_path) == {"orders-service", "billing-service"}            # the parent POM is a container
    assert p["common"]["path"] == "shared-lib" and p["common"]["package"] == "src/main/java"
    assert set(p["common"]["used_by"]) == {"billing-service", "orders-service"}
    orders = by_path["orders-service"]
    assert orders["name"] == "orders" and orders["package"] == "src/main/java" and orders["language"] == "java"
    assert orders["test_command"].startswith("mvn -q -B -pl orders-service -am ") and orders["test_cwd"] == ".."
    assert "jacoco-maven-plugin" in orders["test_command"]                 # no plugin in the POM: run it from the CLI
    assert orders["coverage"] == {"format": "jacoco", "path": "target/site/jacoco/jacoco.xml"}
    assert p["business_rules"] == ["docs/business-rules.md"] and p["git"] is False


def test_d2_npm_workspace_dotnet_go_and_qa_in_one_folder(tmp_path):
    put(tmp_path, {
        "package.json": json.dumps({"name": "mono", "private": True, "workspaces": ["apps/*", "packages/*"]}),
        "apps/web/package.json": json.dumps({"name": "web", "dependencies": {"@acme/common": "*", "@nestjs/core": "1"},
                                             "devDependencies": {"jest": "29"}, "scripts": {"test": "jest"}}),
        "apps/web/src/main.ts": "async function bootstrap() { await NestFactory.create(AppModule); }",
        "apps/web/src/orders.controller.ts": "export class OrdersController {}",
        "packages/common/package.json": json.dumps({"name": "@acme/common"}),
        "packages/common/src/money.ts": "export const cents = 1;",
        "dotnet/Orders.Api/Orders.Api.csproj": "<Project Sdk=\"Microsoft.NET.Sdk.Web\"></Project>",
        "dotnet/Orders.Api/Program.cs": "var app = WebApplication.CreateBuilder(args).Build();",
        "dotnet/Orders.Api.Tests/Orders.Api.Tests.csproj": '<Project><ItemGroup><PackageReference Include="xunit" />'
                                                           '<ProjectReference Include="..\\Orders.Api\\Orders.Api.csproj" /></ItemGroup></Project>',
        "dotnet/Orders.Api.Tests/OrdersTests.cs": "public class OrdersTests {}",
        "stock/go.mod": "module github.com/acme/stock\n",
        "stock/main.go": "package main\nfunc main() {}\n",
        "qa/features/orders.feature": "Feature: Orders\n  @ORD-T1\n  Scenario: x\n",
        "qa/cases/ORD-T2.json": json.dumps({"key": "ORD-T2", "name": "y", "testScript": {"steps": []}}),
        "qa/tools/score.py": "print(1)\n",
    })
    p = discover.plan(tmp_path)
    by_path = {s["path"]: s for s in p["services"]}
    assert set(by_path) == {"apps/web", "dotnet/Orders.Api", "stock"}      # workspace root and the test project: not services
    assert p["common"]["path"] == "packages/common"                         # the workspace package web depends on
    web = by_path["apps/web"]
    assert web["package"] == "src" and web["coverage"] == {"format": "lcov", "path": "coverage/lcov.info"}
    api = by_path["dotnet/Orders.Api"]
    assert "dotnet test ../../dotnet/Orders.Api.Tests/Orders.Api.Tests.csproj" in api["test_command"]
    assert by_path["stock"]["coverage"]["format"] == "go"
    assert sorted((t["path"], t["format"]) for t in p["test_cases"]) == [("qa/cases", "zephyr-json"), ("qa/features", "gherkin")]
    assert p["unassigned_source"] == {"python": 1}                         # qa/tools/score.py: reported, not a service


def test_d3_python_services_without_build_files(tmp_path):
    put(tmp_path, {
        "requirements.txt": "fastapi\n",
        "services/orders/orders_service/__init__.py": "", "services/orders/orders_service/api.py": "from shop_common import db\n",
        "services/orders/tests/test_api.py": "def test_x(): pass\n",
        "services/billing/billing_service/__init__.py": "", "services/billing/billing_service/api.py": "import shop_common\n",
        "services/billing/tests/test_api.py": "def test_y(): pass\n",
        "libs/common/shop_common/__init__.py": "", "libs/common/shop_common/db.py": "def app(): return FastAPI()\n",
        "libs/common/tests/test_db.py": "def test_z(): pass\n",
        "scripts/run_local.py": "print(1)\n",
    })
    p = discover.plan(tmp_path)
    assert {s["path"]: s["package"] for s in p["services"]} == {"services/orders": "orders_service",
                                                                "services/billing": "billing_service"}
    assert all("test_command" not in s for s in p["services"])               # Python default: pytest --cov per test
    assert p["common"]["path"] == "libs/common" and p["common"]["package"] == "shop_common"   # an app factory is not a main


def test_d4_a_single_application_without_any_build_file(tmp_path):
    put(tmp_path, {"app/handlers.go": "package app\n", "app/routes.go": "package app\n"})
    p = discover.plan(tmp_path)
    assert [(s["path"], s["language"]) for s in p["services"]] == [(".", "go")] and "gap" in p["services"][0]


def test_d5_write_registry_and_layout_keeps_comments(tmp_path):
    root = maven_multi(tmp_path)
    put(root, {".claude/config.yaml": "brownfield:\n  layout:                # where\n    services_root: services  # c1\n"
                                      "    common_root: libs/common  # c2\n    common_package: null\n"
                                      "  business_rules:\n    files: [docs/business-rules.md]\n    id_pattern: 'BR-\\d+'\n"
                                      "  test_cases: []                       # external QA\n"})
    p = discover.plan(root)
    written = discover.write(root, p)
    assert written[0] == "config/services.yaml"
    reg = (root / "config" / "services.yaml").read_text(encoding="utf-8")
    assert "  orders:\n    path: orders-service\n    package: src/main/java\n    owner: ''   # none declared in a CODEOWNERS file\n" in reg
    assert "TBD" not in reg and "    description: 'Java service, built with maven: " in reg
    assert "test_cwd: .." in reg and "coverage: {format: jacoco, path: target/site/jacoco/jacoco.xml}" in reg
    cfg = (root / ".claude" / "config.yaml").read_text(encoding="utf-8")
    assert 'services_root: "."  # c1' in cfg and "common_root: shared-lib  # c2" in cfg
    assert "common_package: src/main/java" in cfg
    assert discover.write(root, p) == []                                     # an existing registry is kept
    assert discover.write(root, p, force=True)[0] == "config/services.yaml"


# --------------------------------------------------------------------------- owner and description (never guessed)


def one_service(root: Path, extra: dict[str, str]) -> dict:
    put(root, {"orders-service/pom.xml": POM.format(a="orders-service", deps=""),
               "orders-service/" + JAVA_PKG.format(m="orders", c="OrdersApp"): "@SpringBootApplication class OrdersApp {}", **extra})
    return discover.plan(root)["services"][0]


def test_d20_the_description_comes_from_the_build_file_first(tmp_path):
    s = one_service(tmp_path, {
        "orders-service/pom.xml": "<project><parent><description>Parent text, not this unit</description></parent>"
                                  "<artifactId>orders-service</artifactId><description>Customer orders and their status.</description></project>",
        "orders-service/README.md": "# Orders\n\nSomething else entirely.\n"})
    assert (s["description"], s["description_source"]) == ("Customer orders and their status.", "build file")


def test_d21_a_template_placeholder_is_not_a_description(tmp_path):
    s = one_service(tmp_path, {
        "orders-service/pom.xml": "<project><artifactId>orders-service</artifactId><description>Demo project for Spring Boot</description></project>",
        "orders-service/openapi.json": json.dumps({"info": {"title": "Orders API", "description": "Places and tracks customer orders.\n\nLong text."}})})
    assert (s["description"], s["description_source"]) == ("Places and tracks customer orders.", "OpenAPI file")


def test_d22_the_readme_gives_its_first_paragraph_of_prose(tmp_path):
    s = one_service(tmp_path, {"orders-service/README.md":
                               "# Orders service\n\n[![build](https://x/badge.svg)](https://x)\n\nTakes customer orders and\n"
                               "reserves stock for them. See the [guide](docs/guide.md).\n\n## Run\n\nmvn test\n"})
    assert s["description"] == "Takes customer orders and reserves stock for them. See the guide."
    assert s["description_source"] == "README"


def test_d23_with_nothing_written_the_description_states_what_was_found(tmp_path):
    s = one_service(tmp_path, {})
    assert s["description"].startswith("Java service, built with maven: ")
    assert "no description found" in s["description_source"]


def test_d24_the_owner_comes_only_from_codeowners(tmp_path):
    assert one_service(tmp_path / "a", {})["owner"] is None
    s = one_service(tmp_path / "b", {".github/CODEOWNERS": "# owners\n*  @acme/platform\n/orders-service/  @acme/orders-team @acme/leads\n"
                                                           "/orders-service/src/main/resources/  @acme/config-team\n*.md  @acme/docs\n"})
    assert s["owner"] == "@acme/orders-team, @acme/leads"
    assert one_service(tmp_path / "c", {"CODEOWNERS": "*  @acme/platform\n"})["owner"] == "@acme/platform"
    # a clone inside the application folder speaks for itself
    assert one_service(tmp_path / "d", {"orders-service/CODEOWNERS": "* @acme/orders-team\n"})["owner"] == "@acme/orders-team"


def test_d25_the_registry_is_valid_yaml_and_blocks_nothing(tmp_path):
    put(tmp_path, {"CODEOWNERS": "* @acme/platform\n", "orders-service/README.md": "It's the orders service: places orders # and more.\n"})
    one_service(tmp_path, {})
    p = discover.plan(tmp_path)
    text = discover.services_yaml(p)
    assert "TBD" not in text
    assert "    owner: '@acme/platform'" in text
    assert "    description: 'It''s the orders service: places orders # and more.'" in text
    try:
        import yaml
    except ImportError:
        return
    assert yaml.safe_load(text)["services"]["orders"]["description"] == "It's the orders service: places orders # and more."


def test_d26_placeholders_of_an_existing_registry_are_filled_and_written_values_are_kept(tmp_path):
    one_service(tmp_path, {"CODEOWNERS": "* @acme/platform\n",
                           "orders-service/README.md": "Takes customer orders and reserves stock.\n",
                           "config/services.yaml": "services:\n  orders:\n    path: orders-service\n    owner: TBD\n"
                                                   "    description: TBD   # service, java\n  legacy:\n    path: old\n"
                                                   "    owner: team-legacy\n    description: Written by a person.\n"})
    written = discover.write(tmp_path, discover.plan(tmp_path))
    text = (tmp_path / "config" / "services.yaml").read_text(encoding="utf-8")
    assert written and "TBD" not in text
    assert "    owner: '@acme/platform'" in text and "    description: 'Takes customer orders and reserves stock.'" in text
    assert "    owner: team-legacy\n    description: Written by a person.\n" in text
    assert discover.write(tmp_path, discover.plan(tmp_path)) == []          # nothing left to fill


def test_d27_the_preview_reports_what_the_registry_already_says(tmp_path):
    one_service(tmp_path, {"config/services.yaml": "services:\n  orders:\n    path: orders-service\n    owner: team-orders\n"
                                                   "    description: \"Written by a person: orders.\"\n"})
    text = discover.report(discover.plan(tmp_path))
    assert "description of orders (config/services.yaml, kept): Written by a person: orders." in text
    assert "owner: orders = team-orders (config/services.yaml, kept)" in text and "no owner found" not in text


def test_roles_distinguish_plugins_from_deployment_evidence(tmp_path):
    root = put(tmp_path, {
        "payments/api/pom.xml": "<project/>",
        "payments/api/src/main/java/API.java": "@SpringBootApplication class Api {}",
        "payments/plugins/pay-card/pom.xml": "<project/>",
        "payments/plugins/pay-card/src/main/java/Card.java": "class Card {}",
        "payments/ui/package.json": "{}",
        "payments/ui/src/main.ts": "export const run = true;",
        "compose.yaml": "services:\n  api:\n    image: api\n  postgres:\n    image: db\n",
        "k8s/api.yaml": "kind: Deployment\nmetadata:\n  name: api\n",
        "tests/compose.yaml": "services:\n  pay-card:\n    image: fixture\n",
    })
    p = discover.plan(root)
    assert p["inventory"]["targets"] == 3
    assert p["inventory"]["groups"] == {"payments": ["payments-api", "pay-card", "payments-ui"]}
    assert p["inventory"]["kinds"] == {"candidate": 1, "plugin": 1, "module": 1}
    assert p["inventory"]["declared_deployments"] == []
    assert p["inventory"]["deployment_hints"] == ["payments-api"]
    assert set(p["services"][0]["deployment_hints"]) == {"compose.yaml", "k8s/api.yaml"}
    assert "test_command" not in p["services"][2]
    discover.write(root, p)
    assert discover.main([str(root), "--check"]) == 0


def test_ambiguous_deployment_name_never_selects_the_first_match(tmp_path):
    put(tmp_path, {"foo/api/go.mod": "", "foo/api/lib.go": "package lib",
                   "bar/api/go.mod": "", "bar/api/lib.go": "package lib",
                   "compose.yml": "services:\n  api:\n    image: api\n"})
    p = discover.plan(tmp_path)
    assert p["inventory"]["deployment_hints"] == []
    assert {s["name"] for s in p["services"]} == {"foo-api", "bar-api"}


def test_nonempty_parent_stays_separate_and_does_not_inherit_child_contract(tmp_path):
    root = put(tmp_path, {"pom.xml": "<project><modules><module>child</module></modules></project>",
                          "src/main/java/Server.java": "class Server {}",
                          "child/pom.xml": "<project/>", "child/src/main/java/C.java": "class C {}",
                          "child/openapi.yaml": "openapi: 3.0.0"})
    parent, child = discover.plan(root)["services"]
    assert parent["files"] == child["files"] == 1
    assert not parent["openapi"] and child["openapi"] == "child/openapi.yaml"


def test_gradle_scripts_are_not_services_and_missing_modules_are_visible(tmp_path):
    root = put(tmp_path, {"settings.gradle.kts": 'include(":mobile:ui", ":mobile:data", ":absent")',
                          "mobile/ui/build.gradle.kts": "plugins {}",
                          "mobile/ui/src/main/kotlin/Ui.kt": "class Ui",
                          "mobile/data/build.gradle.kts": "plugins {}",
                          "mobile/data/src/androidTest/Example.kt": "class Test"})
    p = discover.plan(root)
    assert [s["name"] for s in p["services"]] == ["mobile-ui"]
    assert {f["issue"] for f in p["findings"]} == {"missing-module", "tests-only"}
    discover.write(root, p)
    assert discover.main([str(root), "--check"]) == 2


def test_registry_check_reports_drift_without_writes(tmp_path, capsys):
    root = put(tmp_path, {
        "orders/go.mod": "", "orders/main.go": "package main\nfunc main(){}",
        "added/go.mod": "", "added/main.go": "package main",
        "empty/pom.xml": "<project/>", "batch/ledger.cbl": "IDENTIFICATION DIVISION.",
        "migrations/one.sql": "create table t(id int);",
        "config/services.yaml": "services:\n  orders: {path: orders}\n  duplicate: {path: ./orders}\n"
                                "  gone: {path: missing}\n  empty: {path: empty}\n  bad: {path: ../escape}\n"
                                "  batch: {path: batch}\n",
    })
    before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    assert discover.main([str(root), "--check", "--json"]) == 2
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert {"missing-path", "duplicate-path", "empty", "unsupported", "outside-root",
            "no-supported-source", "unregistered"} <= {f["issue"] for f in findings}
    assert {f["path"] for f in findings if f["issue"] == "unsupported"} == {"batch", "migrations"}
    assert {f: f.read_bytes() for f in root.rglob("*") if f.is_file()} == before


def test_reviewed_yaml_anchors_preserve_layer_boundaries_and_names(tmp_path):
    root = put(tmp_path, {"orders/ui/go.mod": "", "orders/ui/main.go": "package main",
                          "orders/data/go.mod": "", "orders/data/source.go": "package data",
                          "config/services.yaml": "defaults: &defaults\n  module_group: orders\n  deployment: checkout\n"
                                                  "services:\n  legacy-ui:\n    <<: *defaults\n    path: orders/ui\n"
                                                  "    owner: frontend\n  db:\n    <<: *defaults\n    path: orders/data\n"
                                                  "    owner: backend\n",
                          ".claude/config.yaml": "brownfield:\n  layout:\n    services_root: foo\n"})
    p = discover.plan(root)
    discover.check_registry(root, p)
    assert not p["findings"]
    assert p["inventory"]["declared_deployments"] == ["checkout"]
    assert p["inventory"]["groups"] == {"orders": ["db", "legacy-ui"]}
    assert {e["registered"]["owner"] for e in p["services"]} == {"frontend", "backend"}
    assert discover.write(root, p) == []


def test_inline_registry_never_replaced_and_duplicate_keys_block(tmp_path):
    root = put(tmp_path, {"orders/go.mod": "", "orders/main.go": "package main",
                          "config/services.yaml": "services: {old: {path: orders}, old: {path: orders}}"})
    p = discover.plan(root)
    discover.check_registry(root, p)
    assert "duplicate-key" in {f["issue"] for f in p["findings"]}
    assert discover.write(root, p) == []


def test_legacy_id_preserved_after_new_sibling_and_bridge_build_reports_test_gap(tmp_path):
    root = put(tmp_path, {"orders-api/pom.xml": "<project/>", "orders-api/src/main/java/Api.java": "class Api {}",
                          "orders/pom.xml": "<project/>", "orders/src/main/java/Other.java": "class Other {}",
                          "ui/pom.xml": "<project/>", "ui/package.json": "{}", "ui/src/main.ts": "export {}",
                          "ui/index.html": "<html></html>",
                          "config/services.yaml": "services:\n  orders:\n    path: orders-api\n"})
    entries = {e["path"]: e for e in discover.plan(root)["services"]}
    assert entries["orders-api"]["name"] == "orders"
    assert entries["orders"]["name"] != "orders"
    assert entries["ui"]["kind"] == "frontend"
    assert "test_command" not in entries["ui"] and "JavaScript" in entries["ui"]["gap"]


def test_registry_gaps_block_and_graph_counts_only_explicit_deployments(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import manifest
    import service_graph

    rows = {"one": {"deployment": "app"}, "two": {"deployment": "app"}, "gone": {}, "empty": {}}
    (tmp_path / "one").mkdir()
    (tmp_path / "empty").mkdir()
    monkeypatch.setattr(manifest, "registry", lambda: rows)
    monkeypatch.setattr(manifest, "brownfield_config", lambda: {})
    monkeypatch.setattr(manifest, "service_dir", lambda s: tmp_path / ("one" if s == "two" else s))
    monkeypatch.setattr(manifest, "symbol_index", lambda s: SimpleNamespace(texts={} if s == "empty" else {"a": "x"}))
    assert manifest.incomplete_targets() == ["two duplicates one", "gone missing", "empty has no readable source"]
    assert service_graph.inventory_summary({"services": rows}) == "4 analysis targets, 1 declared deployment"


def test_source_only_export_uses_its_reviewed_paths_and_ignores_release_entry_point(tmp_path):
    root = put(tmp_path, {"config/services.yaml": "services:\n  a:\n    path: orders\n  b:\n    path: billing\n",
                          "orders/X.java": "class X {}", "billing/Y.java": "class Y {}",
                          "tools/release.py": "if __name__ == '__main__': main()"})
    p = discover.plan(root)
    assert {s["name"] for s in p["services"]} == {"a", "b"}
    assert p["inventory"]["kinds"] == {"module": 2}
    assert p["unassigned_source"] == {"python": 1}


def test_grouped_preview_keeps_all_targets_and_does_not_invent_deployments(tmp_path):
    for i in range(21):
        put(tmp_path, {f"orders/layer-{i}/go.mod": "", f"orders/layer-{i}/data.go": "package data"})
    plan = discover.plan(tmp_path)
    text = discover.report(plan)
    assert "orders (21)" in text and "discover.py --json" in text
    assert len(plan["services"]) == 21 and plan["inventory"]["declared_deployments"] == []
    assert discover.services_yaml(plan).count("    test_command:") == 21


def test_exact_unregistered_exclusion_requires_owner_reason_and_expiry(tmp_path):
    root = put(tmp_path, {"a/go.mod": "", "a/main.go": "package main", "b/go.mod": "", "b/main.go": "package main"})
    def check(rule):
        put(root, {"config/services.yaml": "services: {a: {path: a}}\nreviewed_exclusions:\n  " + rule})
        plan = discover.plan(root)
        discover.check_registry(root, plan)
        return plan["findings"]
    valid = "b: {owner: ops, reason: external build, expires: 2999-12-31}"
    assert [f["issue"] for f in check(valid)] == ["reviewed-exclusion"]
    assert not check(valid)[0]["blocking"]
    for bad in (valid.replace("2999", "2001"), valid.replace("ops", "TBD"), "b: {}",
                valid.replace("b:", "a:"), valid.replace("b:", "'*':")):
        assert any(f.get("blocking") and f["issue"]=="unregistered" for f in check(bad))


def test_missing_target_downgrade_only_for_independent_read_only_analysis():
    import manifest
    def severity(gap, edge=None, scoped=True):
        return manifest.registry_gap_severity([gap], ["orders"], {"edges": [edge] if edge else []}, scoped)
    assert severity("billing missing") == "major"
    assert severity("billing missing", scoped=False) == "blocking"
    assert severity("orders missing") == "blocking"
    assert severity("configured shared root missing") == "blocking"
    assert severity("billing duplicates orders") == "blocking"
    assert severity("billing missing", {"source": "orders", "target": "billing"}) == "blocking"


def test_registry_gap_follows_shared_tables_and_databases():
    import manifest
    for graph in [
        {"services": {name: {"database": "shop"} for name in ["orders", "billing"]}},
        {"mapper_statements": [{"service": "orders", "reads": ["item"]},
                               {"service": "billing", "writes": ["item"]}]},
        {"dependencies": [{"consumer": "orders", "provider": "billing"}]},
    ]:
        assert manifest.registry_gap_severity(["billing missing"], ["orders"], graph, True) == "blocking"


def test_common_library_cannot_be_waived(tmp_path):
    root = put(tmp_path, {"a/go.mod": "", "a/main.go": "package main",
                          "common/go.mod": "", "common/lib.go": "package common",
                          "config/services.yaml": "services: {a: {path: a}}\nreviewed_exclusions:\n"
                          "  common: {owner: ops, reason: exclude, expires: 2999-12-31}"})
    plan = discover.plan(root)
    assert plan["common"]["path"] == "common"
    discover.check_registry(root, plan)
    assert any(f["issue"] == "invalid-exclusion" and f["blocking"] for f in plan["findings"])


def test_resolved_group_defaults_preserve_boundaries():
    import pytest
    group = {"description":"Manage orders", "conventions":["spring"]}
    doc = {"module_defaults":{"orders":group}, "services":{
        "web":{"module_group":"orders","description":"UI","conventions":["express"],"owner":"a"},
        "api":{"module_group":"orders","description":"API","owner":"b"}}}
    rows = discover.resolve_registry(doc)
    assert rows["web"]["description"]=="Manage orders UI"
    assert rows["api"]["description"]=="Manage orders API"
    assert rows["web"]["conventions"]==["express"] and rows["api"]["owner"]=="b"
    for key in ("owner","path","test_command","deployment"):
        with pytest.raises(ValueError):
            discover.resolve_registry(dict(doc,module_defaults={"orders":{key:"x"}}))


def test_source_peers_are_drafted_for_analysis_and_reviewed_before_execution(tmp_path, monkeypatch):
    import manifest
    import yaml
    from types import SimpleNamespace

    root = put(tmp_path, {"units/known/go.mod": "", "units/known/server.go": "package main",
                          "units/worker/deep/handler.rb": "class Handler; end",
                          "units/other/main.cpp": "int main() {}",
                          "units/spec/sample.py": "", "units/worker/tests/test_app.py": "",
                          "tools/token-report.mjs": "", "graphify-out/sample.py": ""})
    plan = discover.plan(root)
    candidates = [s for s in plan["services"] if s.get("boundary_review_required")]
    assert {s["path"] for s in candidates} == {"units/other", "units/worker"}
    assert all(s["kind"] == "candidate" and "test_command" not in s and not s.get("deployment")
               for s in candidates)
    assert not plan["unassigned_source"]
    discover.write(root, plan)
    registry = root / "config/services.yaml"
    rows = yaml.safe_load(registry.read_text())["services"]
    assert rows["worker"]["boundary_review_required"]
    again = discover.plan(root)
    discover.check_registry(root, again)
    assert {(f["issue"], f["path"]) for f in again["findings"]} == {
        ("unreviewed-boundary", "units/other"), ("unreviewed-boundary", "units/worker")}
    assert discover.services_yaml(again).count("boundary_review_required: true") == 2
    monkeypatch.setattr(manifest, "registry", lambda: rows)
    monkeypatch.setattr(manifest, "brownfield_config", lambda: {})
    monkeypatch.setattr(manifest, "service_dir", lambda name: root / rows[name]["path"])
    monkeypatch.setattr(manifest, "symbol_index", lambda name: SimpleNamespace(texts={"a": "x"}))
    assert not manifest.incomplete_targets(["known"])
    assert manifest.incomplete_targets(["worker"]) == ["worker needs source boundary review"]
    registry.write_text(registry.read_text().replace("boundary_review_required: true", "boundary_review_required: false"))
    assert discover.main([str(root), "--check"]) == 0


def test_omitted_sources_show_paths_in_readiness_without_changing_existing_registry(tmp_path, monkeypatch):
    import refresh

    root = put(tmp_path, {"units/known/go.mod": "", "units/known/main.go": "package main",
                          "units/new/handler.py": "pass", "standalone/task.ts": "export {}",
                          "config/services.yaml": "services:\n  own:\n    path: units/known\n"})
    assert discover.write(root, discover.plan(root)) == []
    monkeypatch.setattr(refresh, "ROOT", root)
    monkeypatch.setattr(refresh, "status", lambda _: {"own": {"code_graph": "fresh"}})
    monkeypatch.setattr(refresh, "test_problems", lambda _: [])
    result = refresh.readiness(["own"])
    assert result["freshness"] == "fresh" and result["analysis"]["state"] == "partial"
    assert {(f["issue"], f["path"]) for f in result["analysis"]["findings"]} == {
        ("unregistered", "units/new"), ("unassigned-source", "standalone")}
    put(root, {"config/services.yaml": "services:\n  own:\n    path: units/known\n  new:\n    path: units/new\n"
                                      "reviewed_exclusions:\n  standalone: {owner: ops, reason: archived, expires: 2999-12-31}\n"})
    assert not refresh.readiness(["own", "new"])["analysis"]["gaps"]


def test_source_peer_in_workspace_does_not_change_existing_build_or_absorb_nested_units(tmp_path):
    root = put(tmp_path, {"package.json": '{"workspaces":["units/*"]}', "units/a/package.json": "{}",
                          "units/a/lib/x.ts": "", "units/b/start.py": "",
                          "units/c/nested/go.mod": "", "units/c/nested/main.go": "package main"})
    services = {s["path"]: s for s in discover.plan(root)["services"]}
    assert set(services) == {"units/a", "units/b", "units/c/nested"}
    assert services["units/b"]["boundary_review_required"]
