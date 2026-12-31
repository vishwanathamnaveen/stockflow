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

import errno
import sys
import warnings
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[1]))                     # installed: tools/context/reference-tests -> tools/context
if not (_HERE.parents[1] / "discover.py").exists():           # kit source: kit/reference-tests -> kit/tools/context
    sys.path.insert(0, str(_HERE.parents[1] / "tools" / "context"))


@pytest.fixture
def make_test_link(monkeypatch):
    """Exercise real links where permitted, otherwise emulate just the resolved test path."""
    def create(link, target):
        target = Path(target).resolve()
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314 and exc.errno not in (errno.EPERM, errno.EACCES):
                raise
        warnings.warn("Symlink privilege unavailable. Simulating the path redirect for this test.",
                      RuntimeWarning, stacklevel=2)
        # Supply a real local decoy. Without the production path check this would
        # be read, written or moved, failing the original assertions.
        if target.is_dir():
            link.mkdir()
        else:
            link.write_text("decoy", encoding="utf-8")
        resolve, is_link = Path.resolve, Path.is_symlink

        def redirect(path, *args, **kwargs):
            if path.is_relative_to(link):
                return target / path.relative_to(link)
            return resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", redirect)
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == link or is_link(p))
    return create


@pytest.fixture(scope="session")
def faiss_runtime():
    """Use the same native loader as installed code, including Apple silicon import order."""
    import importlib.util
    import common
    if importlib.util.find_spec("faiss") is None:
        pytest.skip("FAISS not installed")
    return common.load_faiss()
