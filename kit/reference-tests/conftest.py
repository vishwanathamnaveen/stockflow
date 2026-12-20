"""Portable reference tests of the context engine: inline fixtures only, so they pass in any repository.

  test_languages.py       language adapters, convention presets, coverage formats, QA test cases
  test_knowledge_base.py  document knowledge base (PDF, Excel, CSV, notes), exclusion of unsafe passages
  test_discovery.py       layout discovery used by install.py
  test_manifest_output.py manifest output trims (graph_node, tests.by_symbol, QA case links and tier, static test
                          refs by class, transitive lines in change.md)
  test_scope_rules.py     precision on edit candidates, one-document change layout
  test_plan_check.py      the mechanical plan check the goldfish reviewer starts from (manifest.py --check-plan)
  test_discovery_run.py   discovery run that writes nothing (manifest.py --discover), replay benchmark (evaluate.py)
  test_community_names.py community names (feature + layers), overrides, report rename, label files
  test_graphify_build.py  incremental graphify builds, graphify's wiki export, .sql freshness, the [sql] grammar

Installed as tools/context/reference-tests/; run with `python -m pytest tools/context/reference-tests -q`.
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[1]))                     # installed: tools/context/reference-tests -> tools/context
if not (_HERE.parents[1] / "discover.py").exists():           # kit source: kit/reference-tests -> kit/tools/context
    sys.path.insert(0, str(_HERE.parents[1] / "tools" / "context"))
