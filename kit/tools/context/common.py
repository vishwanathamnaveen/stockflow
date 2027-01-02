"""Shared helpers for the brownfield context tools (paths, config, git, symbol index).

The tools are written in Python; the code they analyse can be in any language. Source files are read by a language
adapter (tools/context/lang_python.py for .py, tools/context/lang_treesitter.py for Java, Kotlin, C#, TypeScript,
JavaScript, Go, Ruby, PHP, Rust, Scala, Swift, Groovy, C and C++), and framework idioms (routes, events, clients,
tables) by tools/context/conventions.py. Everything downstream reads the neutral `Symbol` facts below.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from fnmatch import fnmatch, fnmatchcase
from functools import lru_cache, wraps
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def utf8_stdout():
    """Emit guidance and source text losslessly, including redirected Windows output."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")


def _layout() -> dict:
    """`brownfield.layout` of .claude/config.yaml: where services and the optional shared library live."""
    path = ROOT / ".claude" / "config.yaml"
    cfg = ((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("brownfield") or {}) if path.exists() else {}
    return {"services_root": "services", "common_root": "libs/common", "common_package": None, **(cfg.get("layout") or {})}


LAYOUT = _layout()
SERVICES = ROOT / LAYOUT["services_root"]
# Shared library graphed as the extra target "common"; brownfield.layout.common_root: null when the repo has none.
COMMON = ROOT / LAYOUT["common_root"] if LAYOUT["common_root"] else None
GRAPHS = ROOT / "graphs"
CHANGES = ROOT / "artifacts" / "changes"
MEMORY = ROOT / "artifacts" / "memory" / "episodes.jsonl"
QUALITY = ROOT / "var" / "quality"
TRACES = ROOT / "var" / "traces"
LOCAL_STATE = ROOT / "var" / "context"          # refresh lock + last snapshot (local, git-ignored)

# A freshness *read* can share work. Never carry these values across a build,
# a retry or a second check. No timestamp is used as a substitute for content.
_INSPECTION = ContextVar("context_inspection", default=None)


@contextmanager
def inspection():
    if _INSPECTION.get() is not None:
        yield
        return
    token = _INSPECTION.set({})
    try:
        yield
    finally:
        _INSPECTION.reset(token)


def once_per_inspection(fn):
    """Memoize immutable results within one synchronous, read-only assessment."""
    @wraps(fn)
    def read(*args, **kwargs):
        cache = _INSPECTION.get()
        if cache is None:
            return fn(*args, **kwargs)
        key = (fn, args, tuple(kwargs.items()))
        if key not in cache:
            cache[key] = fn(*args, **kwargs)
        return cache[key]
    return read


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_json(path: Path) -> dict:
    if _INSPECTION.get() is not None and path == GRAPHS / "service-graph.json":
        return _shared_graph(path)
    return json.loads(path.read_text(encoding="utf-8"))


@once_per_inspection
def _shared_graph(path):
    return json.loads(path.read_text(encoding="utf-8"))


@once_per_inspection
def _physical(path):
    return path.resolve()


@once_per_inspection
def rel(path: Path) -> str:
    if _INSPECTION.get() is not None and path.name not in ("", "..") and not path.is_symlink():
        physical = _physical(path.parent) / path.name
    else:
        physical = path.resolve()
    if physical.parts[:len(ROOT.parts)] == ROOT.parts:
        return "/".join(physical.parts[len(ROOT.parts):]) or "."
    if os.name == "nt" and physical.is_relative_to(ROOT):
        return physical.relative_to(ROOT).as_posix()
    return physical.as_posix()


@lru_cache
def registry() -> dict[str, dict]:
    """config/services.yaml `services:`. Per service: `path` (default <services_root>/<name>), `package` (source
    folder inside it, optional), `owner`, `description`, and optionally `port`, `tests`, `test_command`, `coverage`,
    `conventions`, `exclude` (see docs/context-engine/starter-kit/LAYOUT-RECIPES.md)."""
    path = ROOT / "config" / "services.yaml"
    if not path.exists():
        raise SystemExit(f"{rel(path)} not found under {ROOT.as_posix()}: the tools run from an application the "
                         "starter kit is installed in. Draft the registry with `python tools/context/discover.py "
                         "--write` (docs/context-engine/starter-kit/01-SETUP.md).")
    from discover import resolve_registry
    return resolve_registry(load_yaml(path))


@lru_cache
def brownfield_config() -> dict:
    """`brownfield:` block of .claude/config.yaml, with defaults when absent."""
    defaults = {
        "enabled_services": [],
        "confidence": {"execute": 0.80, "plan": 0.60},
        "risk_levels": {"low": 2, "medium": 6, "high": 10},
        "transitive_depth": 3,
    }
    path = ROOT / ".claude" / "config.yaml"
    if path.exists():
        for key, value in (load_yaml(path).get("brownfield") or {}).items():
            if value is None and key in defaults:
                continue                                  # `enabled_services:` left empty: the default (no restriction), not None
            if isinstance(value, dict) and isinstance(defaults.get(key), dict):
                # one level deep: `confidence: {execute: 0.9}` keeps the default `plan`
                defaults[key] = {**defaults[key], **{k: v for k, v in value.items() if v is not None}}
            else:
                defaults[key] = value
    return defaults


# Bump when the extraction/enrichment output shape changes: graphs built by an older version read as stale,
# so a tool upgrade forces a rebuild even when no source file changed (feedback #8 — version the artifacts).
# v3: enrichment stamps normalised source hashes + the non-code inputs it read (business rules, coverage, publishes).
# v4: language adapters (any language) + convention presets; symbols carry language and route.
# v5: graphify[sql] extracts .sql files (tables, views, routines, foreign keys); graph hashes include them, and
#     graphify_all.py builds incrementally (`graphify update`) once a graph of this version exists.
# v6: full extractions exclude Markdown-like documents (graphify records the patterns for `update`); a v5 graph may
#     hold heading nodes an incremental update added, so it is rebuilt in full once.
# v7: graphify 0.9.130 (procedure writes_to and trigger edges, overloads as separate nodes); YAML excluded from the
#     code graph; data tables joined to their SQL definitions.
# v8: relative client calls, resource registrations and separate test/tooling paths.
CONTEXT_ENGINE_VERSION = 8


def build_config() -> dict:
    """The config that changes what the graphs/index contain. Stamped into artifacts; freshness compares it."""
    cfg = brownfield_config()
    conventions_file = ROOT / "config" / "conventions.yaml"
    return {
        "context_engine_version": CONTEXT_ENGINE_VERSION,
        "embedding_model": (cfg.get("semantic") or {}).get("model", "BAAI/bge-small-en-v1.5"),
        "transitive_depth": cfg.get("transitive_depth", 3),
        "knowledge_exclude": sorted(cfg.get("knowledge_exclude") or DEFAULT_KNOWLEDGE_EXCLUDE),
        "test_patterns": test_patterns(),
        "conventions": {s: c.get("conventions", "auto") for s, c in sorted(registry().items())}
        if (ROOT / "config" / "services.yaml").exists() else {},
        "custom_conventions": normalized_md5(conventions_file)[:12] if conventions_file.exists() else None,
    }


@once_per_inspection
def build_config_hash() -> str:
    return hashlib.sha1(json.dumps(build_config(), sort_keys=True).encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------------------- workflow policy (rule 40.3)

# One policy for every reader (manifest.py, evaluate.py, record_episode.py): governance, evaluation and memory must
# agree on the workflow a change ran under. Bump WORKFLOW_POLICY_VERSION when the rule below changes.
WORKFLOW_POLICY_VERSION = 2   # 2: a human answer (clarifications.yaml) closes a question-type unknown
WORKFLOW_STRICTNESS = {"fast-track": 0, "plan-approve-execute": 1, "guarded": 2, "clarify": 3, "analyze-only": 4}


class InvalidWorkflow(ValueError):
    """A workflow name outside rule 40.3 (typo, or a hand-edited manifest)."""


def stricter(*workflows: str) -> str:
    for w in workflows:
        if w not in WORKFLOW_STRICTNESS:
            raise InvalidWorkflow(f"unknown workflow {w!r}; expected one of {', '.join(WORKFLOW_STRICTNESS)}")
    return max(workflows, key=lambda w: WORKFLOW_STRICTNESS[w])


def effective_workflow(manifest: dict) -> str:
    """The stricter of the generated workflow and the builder agent's escalation (builder_notes.final_workflow, a
    mapping with `selected` or a bare name). The agent may escalate, never downgrade: a weaker note is ignored."""
    generated = manifest["workflow"]["selected"]
    final = (manifest.get("builder_notes") or {}).get("final_workflow") or {}
    escalated = final.get("selected") if isinstance(final, dict) else final
    return stricter(generated, escalated or generated)


def workflow_downgrade(manifest: dict) -> str | None:
    """The builder note's workflow when it is weaker than the generated one (an attempted downgrade), else None."""
    generated = manifest["workflow"]["selected"]
    final = (manifest.get("builder_notes") or {}).get("final_workflow") or {}
    noted = final.get("selected") if isinstance(final, dict) else final
    if noted and stricter(generated, noted) == generated and noted != generated:
        return noted
    return None


DEFAULT_KNOWLEDGE_EXCLUDE = ["docs/context-engine/*", "docs/harness/*"]


def knowledge_excluded(path: Path) -> bool:
    """True for docs that describe the tooling, samples or presenter material (brownfield.knowledge_exclude)."""
    patterns = brownfield_config().get("knowledge_exclude") or DEFAULT_KNOWLEDGE_EXCLUDE
    return any(fnmatch(rel(path), p) for p in patterns)


def has_common() -> bool:
    return COMMON is not None and COMMON.is_dir()


def analysis_targets(services=None) -> dict:
    """Code owners and paths for analysis only. This never extends execution permission."""
    services = registry() if services is None else services
    return {name: ({**shared_suite(), "path": rel(COMMON)} if name == "common" and has_common()
                   else services[name]) for name in code_targets(services)}


def code_targets(services=None) -> list[str]:
    """Every per-target code graph: the registered services plus "common" when the repo has a shared library."""
    names = list(registry() if services is None else services)
    if has_common() and "common" not in names:
        names.append("common")
    return names


@once_per_inspection
def shared_suite() -> dict:
    """A shared library is a test target, never a second service or an authorization override."""
    path = ROOT / "config" / "services.yaml"
    cfg = load_yaml(path).get("shared_suite", {}) if path.is_file() else {}
    if not isinstance(cfg, dict):
        raise ValueError("shared_suite must be a mapping")
    return cfg


def common_package() -> str:
    """Source folder of the shared library: brownfield.layout.common_package, else its only Python package, else
    the library folder itself (non-Python libraries have no package marker)."""
    if LAYOUT.get("common_package"):
        return LAYOUT["common_package"]
    found = sorted(p.parent.name for p in COMMON.glob("*/__init__.py")) if has_common() else []
    if len(found) > 1:
        raise SystemExit(f"set brownfield.layout.common_package in .claude/config.yaml (found under "
                         f"{LAYOUT['common_root']}: {found})")
    if not found and has_common() and any(COMMON.glob("*.py")):
        raise SystemExit(f"set brownfield.layout.common_package in .claude/config.yaml (no package under "
                         f"{LAYOUT['common_root']})")
    return found[0] if found else "."


@once_per_inspection
def service_dir(name: str) -> Path:
    if name == "common":
        return COMMON
    cfg = registry().get(name) or {}
    return (ROOT / cfg["path"]).resolve() if cfg.get("path") else SERVICES / name


def package_dir(name: str) -> Path:
    """The service's source folder: <service>/<package> (Python import package, `src/main/java`, `src`, ...), or
    the service folder itself when no package is registered."""
    if name == "common":
        return COMMON / common_package()
    package = (registry().get(name) or {}).get("package")
    return service_dir(name) / package if package else service_dir(name)


def service_prefix(name: str) -> str:
    """Repo-relative path prefix of a service's files: "services/orders/", or "" for a service at the repo root."""
    base = rel(service_dir(name))
    return "" if base in ("", ".") else base + "/"


def in_service(file: str, name: str) -> bool:
    prefix = service_prefix(name)
    return file.startswith(prefix) if prefix else not any(
        file.startswith(service_prefix(o)) for o in code_targets() if o != name and service_prefix(o))


def git(*args: str) -> str:
    try:
        result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                errors="replace")
    except OSError:                                      # git is not installed: the same as "not a repository"
        return ""
    return (result.stdout if "-z" in args else result.stdout.strip()) if result.returncode == 0 else ""


@lru_cache
def has_git() -> bool:
    """git is optional: freshness is content-based everywhere. Without it there is no change history and no commit
    stamp, and the files a change touched come from content snapshots (artifacts/changes/<id>/baseline.json)."""
    return git("rev-parse", "--is-inside-work-tree") == "true"


def head_commit() -> str:
    return git("rev-parse", "--short", "HEAD") if has_git() else ""


# --------------------------------------------------------------------------- source files


# build output, dependencies and tool state in any ecosystem: never source
SKIP_PARTS = {"graphify-out", "__pycache__", ".venv", ".venv-context", "venv", ".pytest_cache", "node_modules", "target", "build",
              "dist", "out", "bin", "obj", ".gradle", ".mvn", ".idea", ".vs", ".vscode", "vendor", ".git", ".tox",
              "coverage", ".next", ".nuxt", ".terraform", ".dart_tool", "Pods", ".angular", ".svelte-kit"}
# the kit's own files and the artifacts it writes: never part of a service, even a service at the repo root
KIT_PARTS = ["tools/context", "tools/token-report.mjs", ".claude", "artifacts", "graphs", "var", "docs/context-engine", "knowledge",
             "scripts/_paths.py", "scripts/graphify_all.py", "scripts/run_tests.py", "scripts/intake-safety-scan.py",
             "scripts/setup_toolchain.py"]


def _adapters():
    import lang_python
    import lang_treesitter
    return lang_python, lang_treesitter


def source_extensions() -> set[str]:
    _, ts = _adapters()
    return {".py"} | set(ts.EXTENSIONS)


def language_of(path: Path | str) -> str | None:
    if Path(path).suffix.lower() == ".py":
        return "python"
    _, ts = _adapters()
    return ts.language_of(path)


def _excluded(path: Path, base: Path, extra: list[str]) -> bool:
    if SKIP_PARTS.intersection(path.parts[len(base.parts):]):
        return True
    r = rel(path)
    if any(r == k or r.startswith(k + "/") for k in KIT_PARTS):
        return True
    return any(fnmatchcase(r, pattern) for pattern in extra)


# Files graphify puts in the code graph that no kit adapter parses: they count for graph freshness only.
GRAPH_ONLY_SUFFIXES = (".sql",)


@once_per_inspection
def _inventory(base: Path, nested: tuple) -> tuple:
    paths = []
    for directory, dirs, files in os.walk(base):
        folder = Path(directory)
        dirs[:] = [d for d in dirs if d not in SKIP_PARTS and folder / d not in nested]
        paths.extend(folder / name for name in files)
    return tuple(paths)


@once_per_inspection
def _nested_roots(base: Path) -> tuple:
    depth = len(base.parts)
    return tuple(n for n in map(service_dir, code_targets())
                 if n and len(n.parts) > depth and (n.parts[:depth] == base.parts or os.name == "nt" and base in n.parents))


@once_per_inspection
def _eligible(path, base, exclude):
    return path.is_file() and not _excluded(path, base, exclude)


def source_files(base: Path, *, exclude: list[str] | None = None, extra_suffixes: tuple[str, ...] = ()) -> list[Path]:
    """Every source file an adapter can read under `base` (plus `extra_suffixes`), minus build output, the kit and
    `exclude` globs."""
    if base is None or not base.is_dir():
        return []
    exts = source_extensions() | set(extra_suffixes)
    patterns = tuple(exclude or ())
    return sorted(p for p in _inventory(base, _nested_roots(base))
                  if p.suffix.lower() in exts and _eligible(p, base, patterns))


def service_excludes(name: str) -> list[str]:
    cfg = {} if name == "common" else (registry().get(name) or {})
    return list(cfg.get("exclude") or []) + list((brownfield_config().get("layout") or {}).get("exclude") or [])


# --------------------------------------------------------------------------- tests


DEFAULT_TEST_PATTERNS = [
    "*/e2e/*", "*/visual-tests/*", "*/__fixtures__/*", "*/integration-tests/*",
    "*/tests/*", "*/test/*", "*/__tests__/*", "*/spec/*", "*/testing/*", "*/src/test/*", "*/src/androidTest/*",
    "*/test_*.py", "*_test.py", "*Test.java", "*Tests.java", "*IT.java", "*Test.kt", "*Tests.kt", "*Spec.groovy",
    "*Test.groovy", "*Tests.cs", "*Test.cs", "*.Tests/*", "*.Test/*", "*_test.go", "*.test.ts", "*.test.tsx",
    "*.test.js", "*.test.jsx", "*.spec.ts", "*.spec.tsx", "*.spec.js", "*.spec.jsx", "*_spec.rb", "*_test.rb",
    "*Test.php", "*Spec.scala", "*Test.scala", "*Tests.swift",
]


def test_patterns() -> list[str]:
    """brownfield.tests.patterns (globs over "/" + repo-relative path); defaults cover the common ecosystems."""
    return list(((brownfield_config().get("tests") or {}).get("patterns")) or DEFAULT_TEST_PATTERNS)


@lru_cache(maxsize=None)
def is_test_path(path: str) -> bool:
    """Case-sensitive on every OS (fnmatch folds case on Windows: `*IT.java` would match BusinessUnit.java)."""
    probe = "/" + path.replace("\\", "/").lstrip("/")
    return any(fnmatchcase(probe, p) for p in test_patterns())


# --------------------------------------------------------------------------- content hashes / source state


@once_per_inspection
def normalized_md5(path: Path) -> str:
    """MD5 of a text file with CRLF folded to LF, so a Windows working tree (autocrlf) and a Linux CI checkout of the
    same commit hash alike. graphify's own manifest.json hashes raw bytes and is not portable."""
    return hashlib.md5(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def data_digest(value) -> str:
    """Stable hash of JSON-able data (parsed inputs, so formatting-only edits do not count)."""
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def files_digest(paths) -> str:
    return data_digest(sorted((rel(p), normalized_md5(p)) for p in paths if p.is_file()))


@once_per_inspection
def _target_paths():
    return {service_dir(t).resolve(): t for t in code_targets() if service_dir(t) is not None}


@once_per_inspection
def source_hashes(base: Path) -> dict[str, str]:
    """Normalised hash of every source file under a service/lib dir, keyed relative to it (what the code graph is
    built from, .sql files included)."""
    name = _target_paths().get(base.resolve())
    excludes = service_excludes(name) if name else []
    return {"/".join(p.parts[len(base.parts):]): normalized_md5(p)
            for p in source_files(base, exclude=excludes, extra_suffixes=GRAPH_ONLY_SUFFIXES)}


# Everything any context artifact is built from. Traces are left out on purpose: runtime evidence only ever proves
# presence, so new traffic refreshes it opportunistically but never makes the intelligence "stale".
SOURCE_STATE_FIXED = ["contracts", "config", "docs", "README.md", ".claude/config.yaml", "var/quality"]
SOURCE_STATE_SUFFIXES = {".py", ".json", ".yaml", ".yml", ".md", ".xml", ".properties", ".gradle", ".toml",
                         ".feature", ".csv", ".sql"}


def source_state_paths() -> list[str]:
    paths = list(SOURCE_STATE_FIXED)
    catalog = brownfield_config().get("external_catalog")
    if isinstance(catalog, str) and "://" not in catalog and (ROOT/catalog).resolve().is_relative_to(ROOT):
        paths.append(catalog)
    for target in code_targets():
        d = service_dir(target)
        if d is not None:
            r = rel(d)
            paths.append("." if r in ("", ".") else r)
    paths += [s["path"] for s in test_case_sources()]
    return list(dict.fromkeys(paths))


SOURCE_STATE_PATHS = SOURCE_STATE_FIXED   # kept for callers that read the constant; see source_state_paths()

# Document knowledge base (tools/context/knowledge_base.py): PDFs, spreadsheets and notes dropped under these roots.
KB_SUFFIXES = {".pdf", ".xlsx", ".xlsm", ".csv", ".md", ".txt"}
KB_BINARY_SUFFIXES = {".pdf", ".xlsx", ".xlsm"}


def kb_roots() -> list[Path]:
    return [ROOT / r for r in ((brownfield_config().get("knowledge_base") or {}).get("roots") or ["knowledge"])]


# Generated output the engine writes (repository wiki, local state, graphs): never an input, even when a docs or
# knowledge root is widened to include it. A generated page re-read as a document would count as independent
# grounding for the very facts it was generated from.
GENERATED_OUTPUT = ("artifacts/", "var/", "graphs/")


def is_generated_output(path: Path) -> bool:
    name = rel(path)
    return name.startswith(GENERATED_OUTPUT) or "graphify-out" in Path(name).parts


def graph_root_matches(directory: Path) -> bool:
    """Both absolute extraction markers and relative Graphify update markers are valid."""
    marker = directory / "graphify-out/.graphify_root"
    if not marker.exists():
        return True
    try:
        value = marker.read_text(encoding="utf-8-sig").strip()
        return bool(value) and (directory / value).resolve() == directory.resolve()
    except (OSError, ValueError):
        return False


def load_faiss():
    """Initialise Torch first on Apple silicon. Keep lightweight discovery imports model-free."""
    import platform
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        import torch  # noqa: F401
    import faiss
    return faiss


def flat_search(index, vector):
    """Rank every row of the kit's flat inner-product index for one query."""
    import platform
    import numpy as np
    query = np.ascontiguousarray(vector, dtype="float32")
    if query.shape != (index.d,) or not index.ntotal:
        raise ValueError("invalid query dimension or empty index")
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        return index.search(query[None, :], index.ntotal)
    # On Apple silicon the pinned Torch + FAISS wheels can abort in the
    # parallel IndexFlat search region. The single-query FAISS kernel uses
    # the same resident vectors without starting a second OpenMP runtime.
    faiss = load_faiss()
    if not isinstance(index, faiss.IndexFlatIP):
        raise ValueError("expected an inner-product index")
    scores = np.empty(index.ntotal, dtype="float32")
    faiss.fvec_inner_products_ny(faiss.swig_ptr(scores), faiss.swig_ptr(query),
                                 index.get_xb(), index.d, index.ntotal)
    # FAISS orders equal scores by descending row ID.
    ids = np.argsort(scores, kind="stable")[::-1]
    return scores[ids][None, :], ids[None, :]


def file_digest(path: Path) -> str:
    """Raw bytes for binary documents (a CRLF fold would corrupt nothing but means nothing either); normalised text otherwise."""
    return hashlib.md5(path.read_bytes()).hexdigest() if path.suffix.lower() in KB_BINARY_SUFFIXES else normalized_md5(path)


def _state_excluded(p: Path) -> bool:
    r = rel(p)
    if SKIP_PARTS & set(Path(r).parts):
        return True
    # var/quality and .claude/config.yaml are inputs; the rest of var/, .claude/ and the kit's outputs are not
    if r.startswith("var/quality/") or r == ".claude/config.yaml":
        return False
    return any(r == k or r.startswith(k + "/") for k in KIT_PARTS)


def scanned_paths(root: Path):
    """Prune non-source directories before walking, including toolchain environments."""
    for directory, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_PARTS]
        yield from (Path(directory) / name for name in files)


def source_state_files() -> dict[str, str]:
    files = {}
    suffixes = SOURCE_STATE_SUFFIXES | source_extensions()
    for entry in source_state_paths():
        path = (ROOT / entry).resolve()
        candidates = [path] if path.is_file() else sorted(scanned_paths(path)) if path.is_dir() else []
        for p in candidates:
            if p.is_file() and p.suffix.lower() in suffixes and not _state_excluded(p):
                files[rel(p)] = normalized_md5(p)
    for root in kb_roots():
        for p in sorted(root.rglob("*")) if root.is_dir() else []:
            if p.is_file() and p.suffix.lower() in KB_SUFFIXES and not is_generated_output(p):
                files[rel(p)] = file_digest(p)
    return files


def source_state(files: dict[str, str] | None = None) -> dict:
    """Identity of the inputs an artifact was built from. Before a commit exists there is no SHA to stamp, so record
    the base commit, whether the working tree differs from it, and a digest of the captured inputs."""
    files = source_state_files() if files is None else files
    if not has_git():   # no version control: the digest alone identifies the inputs
        return {"source_state_digest": data_digest(files), "base_commit": "", "working_tree": None}
    tracked = [p for p in source_state_paths() if not p.startswith("var/") and not p.startswith("..")]
    dirty = git("status", "--porcelain", "--", *tracked, ":(exclude)artifacts", ":(exclude)graphs", ":(exclude)var",
                ":(exclude)graphify-out", ":(exclude,glob)**/graphify-out/**")
    return {"source_state_digest": data_digest(files), "base_commit": head_commit(), "working_tree": bool(dirty)}


def test_revision() -> dict:
    """Bind suite results to this checkout's revision and inputs, excluding reports they write."""
    files = {p: h for p, h in source_state_files().items() if not p.startswith("var/quality/")}
    configs = dict(registry())
    if has_common():
        configs["common"] = shared_suite()
    for name, cfg in configs.items():
        for pattern in (cfg.get("junit"), (cfg.get("coverage") or {}).get("path")):
            if pattern and not Path(pattern).is_absolute():
                for path in service_dir(name).glob(pattern):
                    if path.suffix.lower() in (".xml", ".json") and not path.name.endswith("Mapper.xml"):
                        files.pop(rel(path), None)
    return {"commit": head_commit(), "inputs": data_digest(files), "checkout": data_digest(str(ROOT))}


def product_files(hashes: dict | None = None) -> dict[str, str]:
    """Normalised hash of every product file a change can touch: each code target's source and tests, contracts,
    config and business-rule files. Written as a change's baseline; diffed to find what the change touched across revisions."""
    return {name: hashes[name] if hashes is not None and name in hashes else normalized_md5(ROOT/name)
            for name in product_paths()}


@inspection()
def product_paths(*, include_service_config: bool = True) -> set[str]:
    """Hash service config for change detection. Raw source retrieval opts out of these extra files."""
    out = set()
    def remember(path):
        out.add(rel(path))

    for target in code_targets():
        base = service_dir(target)
        excluded = service_excludes(target)
        for p in source_files(base, exclude=excluded, extra_suffixes=(".sql", ".xml")):
            if p.suffix.lower() != ".xml" or p.name.lower().endswith("mapper.xml"):
                remember(p)
        if include_service_config:
            for p in config_files(target):
                if (p.is_file() and not _excluded(p, base, excluded) and not is_generated_output(p)
                        and p.resolve().is_relative_to(ROOT)):
                    remember(p)
    for entry in ["contracts", "config"]:
        root = ROOT / entry
        for p in sorted(root.rglob("*")) if root.is_dir() else []:
            if p.is_file() and not SKIP_PARTS & set(p.relative_to(ROOT).parts):
                remember(p)
    for p in business_rule_files():
        if p.is_file():
            remember(p)
    return out


# --------------------------------------------------------------------------- safe writes / refresh lock


def write_atomic(path: Path, data: str | bytes) -> None:
    """Write to a sibling temp file, then os.replace: readers see the old file or the new one, never half of one.
    Retries the replace because Windows refuses it while a scanner (DLP/AV) briefly holds the target open."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # A unique name keeps concurrent writers in the same process independent.
    fd, name = tempfile.mkstemp(prefix=path.name + ".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") if isinstance(data, str) else os.fdopen(fd, "wb") as out:
            out.write(data)
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.2 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


LOCK_PATH = LOCAL_STATE / "refresh.lock"


class RefreshLocked(RuntimeError):
    pass


def refresh_in_progress() -> bool:
    # No writes or timeout-based guesses during checks. A crashed writer's
    # marker is cleared when the next writer acquires the kernel lock.
    return LOCK_PATH.exists()


def _exclusive(handle):
    """Nonblocking local lock. Closing the descriptor releases it even on process death."""
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def refresh_lock():
    """Lock a stable file, never unlink its inode. The separate marker is for readers."""
    path = LOCK_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    guard = path.with_suffix(".guard")
    if guard.is_symlink() or path.is_symlink():
        raise RefreshLocked("refresh state must be local")
    with guard.open("a+b") as handle:
        try:
            _exclusive(handle)
        except OSError as exc:
            raise RefreshLocked(f"refresh lock unavailable: {rel(path)} ({exc})") from None
        # Never steal an old-format marker from a different version still running.
        if path.exists() and not path.read_bytes().startswith(b"guard-v1 "):
            raise RefreshLocked(f"unrecognized or legacy refresh lock: {rel(path)}")
        token = f"guard-v1 pid {os.getpid()} since {time.time_ns()}".encode()
        write_atomic(path, token)
        try:
            yield
        finally:
            if path.exists() and path.read_bytes() == token:
                path.unlink(missing_ok=True)


def openapi_path_regex(path: str) -> re.Pattern:
    return re.compile("^" + re.sub(r"\\\{[^}]+\\\}", r"[^/]+", re.escape(path)) + "$")


def openapi_file(service: str) -> Path | None:
    """contracts/openapi/<service>.json|yaml|yml (the first that exists), or the service's `openapi:` path."""
    cfg = registry().get(service) or {}
    if cfg.get("openapi"):
        path = ROOT / cfg["openapi"]
        return path if path.exists() else None
    for suffix in (".json", ".yaml", ".yml"):
        path = ROOT / "contracts" / "openapi" / f"{service}{suffix}"
        if path.exists():
            return path
    return None


def load_openapi(path: Path) -> dict:
    return load_json(path) if path.suffix == ".json" else load_yaml(path)


# --------------------------------------------------------------------------- business rules


def business_rule_files() -> list[Path]:
    """brownfield.business_rules.files (default docs/business-rules.md): markdown tables `| BR-nnn | rule | where |`."""
    cfg = brownfield_config().get("business_rules") or {}
    return [ROOT / f for f in (cfg.get("files") or ["docs/business-rules.md"])]


def business_rule_id_pattern() -> str:
    return (brownfield_config().get("business_rules") or {}).get("id_pattern") or r"BR-\d+"


def is_business_rule_file(path: Path) -> bool:
    return path.resolve() in {p.resolve() for p in business_rule_files()}


def doc_paths() -> list[Path]:
    """Markdown the manifest searches for references: docs/ (brownfield.docs.roots) plus each service's own docs/
    and README.md."""
    roots = [ROOT / r for r in ((brownfield_config().get("docs") or {}).get("roots") or ["docs"])]
    out = [p for r in roots if r.is_dir() for p in r.rglob("*.md")]
    for service in registry():
        base = service_dir(service)
        if base != ROOT:
            out += sorted((base / "docs").rglob("*.md")) if (base / "docs").is_dir() else []
            out += [base / "README.md"] if (base / "README.md").exists() else []
    return [p for p in out if not is_generated_output(p)]


# --------------------------------------------------------------------------- configuration files

DEFAULT_CONFIG_FILES = ["**/application*.yml", "**/application*.yaml", "**/application*.properties",
                        "**/bootstrap*.yml", "**/appsettings*.json", "**/config/*.yml", "**/config/*.yaml",
                        "**/settings*.toml", "**/.env.example"]
# values of these keys never leave the file (not embedded, not written to a manifest)
SECRET_KEY = re.compile(r"passw|secret|token|credential|api[-_.]?key|private[-_.]?key|access[-_.]?key", re.I)


@once_per_inspection
def config_files(service: str) -> list[Path]:
    """Configuration files of a service (brownfield.config_files globs, relative to the service folder)."""
    base = service_dir(service)
    out = set()
    patterns = brownfield_config().get("config_files")
    if not patterns:
        # The defaults are suffix globs under **/. Match them in one pruned
        # walk. Preserve pathlib's full glob semantics for user patterns.
        suffixes = [pattern.removeprefix("**/").rpartition("/") for pattern in DEFAULT_CONFIG_FILES]
        for path in _inventory(base, ()):
            if any(fnmatch(path.name, name) and (not folder or (
                    path.parent != base and fnmatch(path.parent.name, folder)))
                   for folder, _, name in suffixes) and path.is_file():
                out.add(path)
    for pattern in patterns or ():
        for path in base.glob(pattern):
            if path.is_file() and not set(path.relative_to(base).parts) & SKIP_PARTS:
                out.add(path)
    return sorted(out)


def config_key_norm(key: str) -> str:
    """Relaxed binding: max-active, maxActive, max_active and MAX_ACTIVE are the same key segment."""
    return ".".join(re.sub(r"[-_]", "", seg).lower() for seg in key.split("."))


def config_value(key: str, value: str | None) -> str | None:
    return "<redacted>" if value and SECRET_KEY.search(key) else value


def _profile_of(path: Path) -> str | None:
    m = re.match(r"(?:application|bootstrap|appsettings|settings)[-.]([A-Za-z0-9_]+)\.", path.name)
    return m.group(1) if m and m.group(1).lower() not in {"yml", "yaml", "properties", "json", "toml"} else None


def config_entries(path: Path) -> list[dict]:
    """Every leaf key of a config file: {key (full dotted path), line, value, comment, profile}. Line-based, so
    comments and line numbers survive (a YAML loader drops both). Values of secret-looking keys are redacted."""
    text = path.read_text(encoding="utf-8", errors="replace")
    file_profile = profile = _profile_of(path)
    if path.suffix.lower() == ".json":
        return _json_entries(text, profile)
    yaml_like = path.suffix.lower() in {".yml", ".yaml"}
    out: list[dict] = []
    stack: list[tuple[int, str]] = []         # (indent, key) of the open YAML mappings
    section = ""                              # TOML [section]
    comment: list[str] = []
    doc_start = 0
    block = None                              # indent of a YAML block scalar (| or >) whose text is being skipped
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        stripped = line.strip()
        if block is not None:
            if not stripped or len(line) - len(line.lstrip()) > block:
                continue
            block = None
        if yaml_like and stripped == "---":
            stack, comment, doc_start, profile = [], [], len(out), file_profile
            continue
        if not stripped or stripped.startswith(("#", "!", "//", ";")):
            if stripped.startswith(("#", "!")):
                comment.append(stripped.lstrip("#! ").strip())
            elif not stripped:
                comment = []
            continue
        if not yaml_like and re.match(r"^\[[^\]]+\]$", stripped):
            section, comment = stripped.strip("[]").strip(), []
            continue
        if yaml_like:
            m = re.match(r"^(\s*)(?:-\s+)?[\"']?([^\"':#][^\"':#]*?)[\"']?\s*:(?:\s+(.*))?$", line)
            if not m or stripped.startswith("- ") and ":" not in stripped:
                continue
            indent = len(m.group(1))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            key, value = m.group(2).strip(), (m.group(3) or "").strip()
            trailing = ""
            if " #" in value:
                value, trailing = value.split(" #", 1)
                value, trailing = value.strip(), trailing.strip()
            full = ".".join([k for _, k in stack] + [key])
            if not value:                     # a mapping: its children carry the keys
                stack.append((indent, key))
                comment = []
                continue
            if value[0] in "|>":
                block, value = indent, None
            else:
                value = value.strip("\"'")
        else:
            m = re.match(r"^(?:export\s+)?([A-Za-z0-9_.\-\[\]]+)\s*[=:]\s*(.*)$", stripped)
            if not m:
                continue
            key, value = m.group(1), m.group(2).strip().strip("\"'")
            trailing = ""
            full = f"{section}.{key}" if section else key
        out.append({"key": full, "line": n, "value": config_value(full, value or None),
                    "comment": " ".join(comment + ([trailing] if trailing else [])) or None, "profile": profile})
        comment = []
        if full in ("spring.config.activate.on-profile", "spring.profiles") and value:
            profile = value                   # a YAML document that activates a profile: every key in it
            for entry in out[doc_start:]:
                entry["profile"] = value
    return out


def config_readers(service: str, key: str) -> list["Symbol"]:
    """Product symbols that read a configuration key: by its full path (`@Value("${a.b-c}")`, `getProperty("a.b_c")`)
    or by a bound prefix (`@ConfigurationProperties(prefix = "a.b")`). The READS_CONFIG edge, matched with relaxed
    binding on whole dotted paths, so `a.b` never reads `a.bc.d`."""
    want = config_key_norm(key)

    def reads(text: str) -> bool:
        return any(p == want or want.startswith(p + ".")
                   for p in (config_key_norm(t) for t in re.findall(r"[\w-]+(?:\.[\w-]+)+", text)))
    return [s for s in symbol_index(service).product_symbols()
            if any(reads(text) for text in (*s.strings, *s.decorators) if "." in text)]


def _json_entries(text: str, profile: str | None) -> list[dict]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    lines = text.splitlines()
    out = []

    def walk(node, prefix):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{prefix}.{k}" if prefix else str(k))
        else:
            leaf = prefix.split(".")[-1]
            line = next((i for i, l in enumerate(lines, 1) if f'"{leaf}"' in l), 1)
            out.append({"key": prefix, "line": line, "value": config_value(prefix, None if node is None else str(node)),
                        "comment": None, "profile": profile})
    walk(data, "")
    return out


# --------------------------------------------------------------------------- test-case sources (QA repositories)


def test_case_sources() -> list[dict]:
    """brownfield.test_cases: [{path, format}] — external test cases (Zephyr / Xray JSON, Gherkin, CSV) linked to
    code by their `Covers` field or step text (tools/context/test_cases.py)."""
    out = []
    for entry in brownfield_config().get("test_cases") or []:
        if isinstance(entry, str):
            entry = {"path": entry}
        out.append({"format": "auto", **entry})
    return out


# --------------------------------------------------------------------------- symbol index


_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_GENERATED_HEADER = re.compile(
    r"(?im)^[ \t\ufeff]*(?:[/*#!;-]+|<!--)[ \t]*(?:@generated\b|<auto-generated\b|"
    r"(?:(?:this )?(?:file|code) (?:(?:was|is) )?)?(?:auto(?:matically)?[ -]?generated\b|generated by\b))")


def generated_source(text: str) -> bool:
    """An explicit generator notice in the source header. File names alone are not proof."""
    return bool(_GENERATED_HEADER.search(text[:2048]))


def split_words(identifier: str) -> list[str]:
    """snake_case, camelCase, PascalCase, kebab-case -> lower-case words."""
    return [w.lower() for w in re.split(r"[_\-\s.]+", _CAMEL.sub("_", identifier)) if w]


@dataclass
class Symbol:
    service: str
    file: str            # repo-relative
    qualname: str        # e.g. "update_order", "BillingClient.get_invoice", "OrderServiceImpl.approve"
    kind: str            # function | class | method
    start: int
    end: int
    refs: set[str] = field(default_factory=set)       # identifiers referenced in the body
    strings: set[str] = field(default_factory=set)    # string constants (topics, dict keys, flags)
    decorators: list[str] = field(default_factory=list)
    signature: str = ""                               # "def f(a: int) -> Out" / "public Order place(Long id)"
    docstring: str = ""
    bases: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)   # class attributes: name -> type
    language: str = "python"
    route: tuple[str, str] | None = None              # (METHOD, path), set by the service's conventions

    @property
    def name(self) -> str:
        return self.qualname.rsplit(".", 1)[-1]

    @property
    def module(self) -> str:
        return Path(self.file).stem

    @property
    def key(self) -> str:
        return f"{self.service}:{self.file}::{self.qualname}"

    @property
    def is_test(self) -> bool:
        return is_test_path(self.file)

    @property
    def words(self) -> list[str]:
        """Name words for task matching. Python keeps snake_case splitting only (its class names are matched as
        entities), other languages also split camelCase / PascalCase."""
        return self.name.lower().split("_") if self.language == "python" else split_words(self.name)

    def label(self) -> str:
        return label_for(self.file, self.qualname)


def label_for(file: str, qualname: str) -> str:
    """`domain.update_order` (module + qualname); a Java/Kotlin/C# class already named like its file is not
    repeated: `OrderServiceImpl.approve`, not `OrderServiceImpl.OrderServiceImpl.approve`."""
    module = Path(file).stem
    return qualname if qualname == module or qualname.startswith(module + ".") else f"{module}.{qualname}"


class SymbolIndex:
    """Functions/classes/methods of one service with line ranges and referenced identifiers, any language.

    Complements the graphify code graph: graphify gives the symbol graph and
    communities; this index maps lines/fields/strings to their enclosing symbol.
    """

    def __init__(self, service: str) -> None:
        import conventions
        self.service = service
        self.symbols: list[Symbol] = []
        self.class_fields: dict[str, list[str]] = {}
        self.module_docs: dict[str, str] = {}         # file -> module docstring
        self.tables: dict[str, str] = {}              # class name -> table
        self.axios_objects: dict[str, list[dict]] = {}
        self.texts: dict[str, str] = {}               # file -> source text
        self.languages: set[str] = set()
        self.unparsed: list[str] = []                 # files no adapter could read (reported, never guessed)
        root = service_dir(service)
        for path in source_files(root, exclude=service_excludes(service)):
            self._index_file(path)
        cfg = {} if service == "common" else (registry().get(service) or {})
        self.conventions = conventions.select(cfg.get("conventions", "auto"), self.languages,
                                              list(self.texts.values()), ROOT)
        # Graphify nodes are resolved repeatedly during enrichment and traversal.
        # Keep all overloads in source order for the existing line disambiguation.
        self._by_file_name: dict[tuple[str, str], list[Symbol]] = {}
        self._by_name: dict[str, list[Symbol]] = {}
        self._by_file: dict[str, list[Symbol]] = {}
        self._modules: set[str] = set()
        for symbol in self.symbols:
            self._modules.add(symbol.module)
            self._by_file.setdefault(symbol.file, []).append(symbol)
            self._by_name.setdefault(symbol.name, []).append(symbol)
            if symbol.qualname != symbol.name:
                self._by_name.setdefault(symbol.qualname, []).append(symbol)
            self._by_file_name.setdefault((symbol.file, symbol.name), []).append(symbol)

        self.registration_checks = []
        self.registered_routes = {}
        self._apply_conventions(conventions)
        if "python" in self.languages:
            self._resource_routes(conventions)

    def _resource_routes(self, conventions):
        """Bind literal resource registrations only to unambiguous local definitions."""
        for file, text in self.texts.items():
            if not file.endswith(".py") or is_test_path(file):
                continue
            for name, module, urls, line, wrapped in conventions.resource_calls(text):
                site = f"{file}:{line}"
                candidates = [s for s in self._by_name.get(name, ()) if s.kind == "class"
                              and not s.is_test and s.language == "python" and
                              (s.file == file if not module else
                               ("/" + s.file).endswith("/" + module.replace(".", "/") + ".py"))]
                methods = [] if len(candidates) != 1 else [
                    s for s in self._by_file[candidates[0].file]
                    if s.qualname == name + "." + s.name and
                    s.name in {"get", "post", "put", "patch", "delete", "head", "options"}]
                inherited = set()
                if len(candidates) == 1 and len(candidates[0].bases) == 1:
                    parent = candidates[0].bases[0]
                    same_module = self._by_file[candidates[0].file]
                    if sum(s.kind == "class" and s.qualname == parent for s in same_module) == 1:
                        for s in same_module:
                            if (s.qualname == parent + "." + s.name
                                    and s.name in {"get", "post", "put", "patch", "delete", "head", "options"}
                                    and not any(m.name == s.name for m in methods)):
                                methods.append(s)
                                inherited.add(s.key)
                if not methods or not urls or None in urls:
                    self.registration_checks.append(dict(kind="route_registration_unresolved",
                        severity="info", services=[self.service], evidence=site,
                        message=f"Verify resource binding or dynamic path for {name} at {site}"))
                for sym in methods:
                    for url in filter(None, urls):
                        route = (sym.name.upper(), conventions.join_path("", url))
                        if sym.route is None and sym.key not in inherited:
                            sym.route = route
                        self.registered_routes.setdefault(sym.key, []).append((route, site, wrapped))

    def _index_file(self, path: Path) -> None:
        language = language_of(path)
        py, ts = _adapters()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="utf-8", errors="replace")
        try:
            out = py.extract(text) if language == "python" else ts.extract(text, language)
        except ts.Unsupported:
            self.unparsed.append(rel(path))
            return
        file = rel(path)
        self.texts[file] = text
        if out.get("axios_objects"):
            self.axios_objects[file] = out["axios_objects"]
        self.languages.add(language)
        self.module_docs[file] = out.get("module_doc") or ""
        for s in out["symbols"]:
            self.symbols.append(Symbol(self.service, file, s["qualname"], s["kind"], s["start"], s["end"],
                                       set(s["refs"]), set(s["strings"]), list(s["decorators"]), s["signature"],
                                       s["docstring"], list(s["bases"]), dict(s["fields"]), language))
        for cls, fields in out.get("class_fields", {}).items():
            self.class_fields[cls] = list(fields)
        self.tables.update(out.get("tables") or {})

    def owner_of(self, sym: Symbol) -> Symbol | None:
        if "." not in sym.qualname:
            return None
        owner = sym.qualname.rsplit(".", 1)[0]
        return next((s for s in self._by_name.get(owner, ())
                     if s.file == sym.file and s.qualname == owner and s.kind == "class"), None)

    def _apply_conventions(self, conventions) -> None:
        names = self.conventions
        route_rules = conventions.rules(names, ROOT, "routes")
        table_rules = conventions.rules(names, ROOT, "tables")
        consume_rules = conventions.rules(names, ROOT, "consumes")
        self.handlers: dict[str, str] = {}
        for sym in self.symbols:
            if sym.kind == "class":
                table = conventions.class_table(sym, conventions.for_language(table_rules, sym.language)) if table_rules else None
                if table:
                    self.tables.setdefault(sym.name, table)
                continue
            if route_rules:
                sym.route = conventions.decorator_route(sym, self.owner_of(sym), self.texts.get(sym.file, ""), route_rules)
            for topic in conventions.decorator_topics(sym, consume_rules) if consume_rules else []:
                self.handlers.setdefault(topic, sym.qualname)
        if any(r.get("on") == "source" for r in route_rules):
            for file, text in self.texts.items():
                for found in conventions.source_routes(text, conventions.for_language(route_rules, language_of(file))):
                    target = self._handler_symbol(file, found)
                    if target is not None and target.route is None:
                        target.route = (found["method"], found["path"])

    def _handler_symbol(self, file: str, found: dict) -> Symbol | None:
        """The function a call-style route names (`router.get('/x', listItems)`), else the enclosing symbol."""
        handler = (found.get("handler") or "").split(".")[-1]
        if handler:
            cands = [s for s in self._by_name.get(handler, ()) if not s.is_test and s.kind != "class" and s.name == handler
                     and (not found.get("class") or s.qualname.startswith(found["class"] + "."))]
            same_file = [s for s in cands if s.file == file]
            if same_file or cands:
                return (same_file or cands)[0]
        return None

    # lookups ---------------------------------------------------------------

    def product_symbols(self) -> list[Symbol]:
        return [s for s in self.symbols if not s.is_test]

    def enclosing(self, file: str, line: int) -> Symbol | None:
        best = None
        for sym in self._by_file.get(file, ()):
            if sym.start <= line <= sym.end:
                if best is None or sym.start >= best.start:
                    best = sym
        return best

    def for_graph_node(self, file: str, node: dict) -> Symbol | None:
        """The symbol a graphify node stands for: same file and name, disambiguated by the node's line
        (several classes in one file each have an `__init__`)."""
        name = node["label"].strip(".").rstrip("()")
        candidates = self._by_file_name.get((file, name), [])
        line = str(node.get("source_location") or "").lstrip("L")
        if len(candidates) > 1 and line.isdigit():
            inside = [s for s in candidates if s.start <= int(line) <= s.end]
            candidates = sorted(inside, key=lambda s: -s.start) or candidates
        return candidates[0] if candidates else None

    def find(self, name: str) -> list[Symbol]:
        """Resolve 'update_order', 'domain.update_order', 'BillingClient.get_invoice' or 'OrderServiceImpl.approve'."""
        name = name.strip().rstrip("()")
        module = None
        if "." in name:
            head, tail = name.split(".", 1)
            if head in self._modules:
                module, name = head, tail
        return [s for s in self._by_name.get(name, ()) if module is None or s.module == module]

    def referencing(self, identifiers: set[str], *, include_tests: bool = True) -> list[Symbol]:
        out = []
        for s in self.symbols:
            if not include_tests and s.is_test:
                continue
            hits = (s.refs | s.strings) & identifiers
            if s.kind == "class":
                hits -= set(self.class_fields.get(s.qualname, []))   # declaring a field is not reading it
            if hits:
                out.append(s)
        return out

    def dependents(self, seeds: list[Symbol], depth: int) -> dict[str, tuple[Symbol, int, str]]:
        """Reverse reference traversal: symbols that (transitively) reference the seeds."""
        found: dict[str, tuple[Symbol, int, str]] = {}
        frontier = seeds
        seed_keys = {s.key for s in seeds}
        for level in range(1, depth + 1):
            names = {s.name for s in frontier}
            nxt = []
            for sym in self.symbols:
                if sym.key in found or sym.key in seed_keys:
                    continue
                hit = sym.refs & names
                if hit:
                    found[sym.key] = (sym, level, sorted(hit)[0])
                    nxt.append(sym)
            frontier = nxt
            if not frontier:
                break
        return found


@lru_cache
def symbol_index(service: str) -> SymbolIndex:
    return SymbolIndex(service)


def route_of(sym: Symbol) -> tuple[str, str] | None:
    """(METHOD, path) of an HTTP entry point, from the service's convention presets (FastAPI, Spring, JAX-RS,
    ASP.NET, NestJS, Express, gin, ... or config/conventions.yaml)."""
    return sym.route


def handler_topics(service: str) -> dict[str, str]:
    """topic -> handler qualname: a `HANDLERS` dict (python-servicekit) and handler annotations such as
    @KafkaListener / @RabbitListener / @EventPattern."""
    import conventions
    index = symbol_index(service)
    out = {}
    if "handlers_dict" in conventions.natives(index.conventions, ROOT):
        out.update(conventions.native_handlers_dict(package_dir(service) / "handlers.py"))
    for topic, qualname in index.handlers.items():
        out.setdefault(topic, qualname)
    return out


def publishers(service: str) -> list[dict]:
    """Event publications in the service's code -> [{topic, file, line, symbol}]."""
    import conventions
    index = symbol_index(service)
    found = []
    if "publish_event" in conventions.natives(index.conventions, ROOT):
        for path in sorted(p for p in scanned_paths(package_dir(service)) if p.suffix == ".py"):
            if is_test_path(rel(path)) or SKIP_PARTS & set(path.parts):
                continue
            for topic, line in conventions.native_publish_event(path):
                sym = index.enclosing(rel(path), line)
                found.append({"topic": topic, "file": rel(path), "line": line, "symbol": sym.label() if sym else None})
    publish_rules = conventions.rules(index.conventions, ROOT, "publishes")
    if publish_rules:
        for file, text in sorted(index.texts.items()):
            if is_test_path(file):
                continue
            for topic, line in conventions.source_topics(text, publish_rules):
                sym = index.enclosing(file, line)
                found.append({"topic": topic, "file": file, "line": line, "symbol": sym.label() if sym else None})
    return found


def _resolve_target(host: str | None) -> str | None:
    """A URL host / client name / property key -> registered service (name, or one of its `aliases`)."""
    if not host:
        return None
    services = registry()
    for name, cfg in services.items():
        names = {name, *(cfg.get("aliases") or [])}
        if host in names or host.split(".")[0] in names or any(host.startswith(n + "-") or host.startswith(n + ".")
                                                                for n in names):
            return name
    return None


def browser_base(root: Path):
    """Only accept a unique root-relative base with static evidence. Config overrides take precedence."""
    configured = (brownfield_config().get("service_graph") or {}).get("browser_base")
    if configured is not None:
        return (configured, ".claude/config.yaml") if isinstance(configured, str) and re.fullmatch(
            r"/(?:[\w.-]+/)*", configured) else (None, None)
    values = {}
    for p in sorted(root.glob("*.config.*")):
        if p.is_file() and p.suffix in {".js", ".ts", ".mjs", ".cjs"}:
            for i, text in enumerate(p.read_text(errors="replace").splitlines(), 1):
                m = re.match(r"""^\s*(?:const|let|var)\s+baseHref\s*=\s*(?:[\w.]+\s*\|\|\s*)?['"](/(?:[\w.-]+/)*)['"]\s*;?\s*$""", text)
                if m:
                    values[m[1]] = f"{rel(p)}:{i}"
    return next(iter(values.items())) if len(values) == 1 else (None, None)


def rest_calls(service: str) -> list[dict]:
    """Outbound HTTP calls -> [{client, target, method, path, file, line}]. target is None for a relative URL or a
    base-URL variable (a browser or frontend calling an API): service_graph.py matches it to a route by path."""
    import conventions
    index = symbol_index(service)
    calls = []
    if "service_client" in conventions.natives(index.conventions, ROOT):
        path = package_dir(service) / "clients.py"
        for call in conventions.native_service_client_calls(path):
            calls.append({**call, "file": rel(path)})
    client_rules = conventions.rules(index.conventions, ROOT, "clients")
    if not client_rules:
        return calls
    for sym in index.product_symbols():                      # declarative clients: Feign-style interfaces
        if sym.kind != "class":
            continue
        target = _resolve_target(conventions.client_target(sym, conventions.for_language(client_rules, sym.language)))
        if not target:
            continue
        for method in (s for s in index.product_symbols() if s.file == sym.file and s.qualname.startswith(sym.qualname + ".")):
            if method.route:
                calls.append({"client": method.qualname, "target": target, "method": method.route[0],
                              "path": method.route[1], "file": method.file, "line": method.start, "declarative": True})
    browser = None
    for file, text in sorted(index.texts.items()):             # imperative calls with the target in the URL
        if is_test_path(file):
            continue
        rules = conventions.for_language(client_rules, language_of(file))
        for found in conventions.source_calls(text, rules, index.axios_objects.get(file, ())):
            origin_note = {}
            if found.get("relative") and not found.get("unresolved") and not found["path"].startswith("/"):
                if browser is None:
                    browser = browser_base(service_dir(service))
                base, origin = browser
                if not base or ".." in found["path"].split("/"):
                    found["unresolved"] = "relative URL without verified browser base"
                else:
                    found["path"] = base + found["path"]
                    origin_note["base_source"] = origin
            target = _resolve_target(found["host"])
            if target == service or not (target or found.get("relative")):
                continue   # target None: a relative URL (UI -> API), matched to a route by path in service_graph.py
            sym = index.enclosing(file, found["line"])
            calls.append({"client": sym.qualname if sym else Path(file).stem, "target": target,
                          "method": found["method"], "path": found["path"], "file": file, "line": found["line"], **origin_note,
                          **({"unresolved": found["unresolved"]} if found.get("unresolved") else {})})
    return calls


# --------------------------------------------------------------------------- SQL objects (graphify [sql])
# graphify parses .sql files (DDL, migrations, procedures) into tables, views, routines, triggers and indexes, with
# references (foreign key), reads_from, writes_to, triggers, indexes and executes edges. The kit only reads them: names
# come from the repo's own SQL, never from framework knowledge. A table whose DDL is not in the repo is unknown.
SQL_RELATIONS = ("references", "reads_from", "writes_to", "triggers", "indexes", "executes")


def sql_name(label: str) -> str:
    """Comparable SQL name: `[dbo].[Orders]`, `"orders"`, `dbo.orders()` and `ORDERS` all give `orders`."""
    name = label.strip().removesuffix("()")
    name = name.replace("[", "").replace("]", "").replace('"', "").replace("`", "")
    return name.rsplit(".", 1)[-1].strip().lower()


@lru_cache
def sql_catalog() -> dict[str, list[dict]]:
    """SQL objects graphify found in every code graph (services, common library, whole application), keyed by
    sql_name -> [{name, kind, location, used_by: [(other name, relation)]}]. A name defined in several files (a
    migration that recreates a table) has one entry per definition. Empty when the repo has no .sql files or no graph."""
    dirs = [service_dir(t) for t in code_targets()] + [ROOT]
    nodes: dict[tuple[str, str], dict] = {}           # (repo-relative file, line) -> object
    edges: set[tuple[tuple[str, str], str, tuple[str, str]]] = set()
    for base in dict.fromkeys(d.resolve() for d in dirs):
        path = base / "graphify-out" / "graph.json"
        if not path.exists():
            continue
        graph = load_json(path)
        here: dict[str, tuple[str, str]] = {}
        for node in graph["nodes"]:
            source, line = node.get("source_file") or "", node.get("source_location") or ""
            if source.lower().endswith(".sql") and line:
                key = (rel(base / source), line)
                here[node["id"]] = key
                nodes.setdefault(key, {"name": node["label"], "location": f"{key[0]}:{line.lstrip('L')}"})
        for link in graph.get("links") or []:
            if link["relation"] in SQL_RELATIONS and link["source"] in here and link["target"] in here:
                edges.add((here[link["source"]], link["relation"], here[link["target"]]))
    sources = {(a, relation) for a, relation, _ in edges}
    catalog: dict[str, list[dict]] = {}
    for key, obj in sorted(nodes.items()):
        kind = ("routine" if obj["name"].endswith("()") else "trigger" if (key, "triggers") in sources
                else "index" if (key, "indexes") in sources else "view" if (key, "reads_from") in sources else "table")
        used_by = sorted({(nodes[a]["name"], relation) for a, relation, b in edges if b == key})
        catalog.setdefault(sql_name(obj["name"]), []).append({**obj, "kind": kind, "used_by": used_by})
    return catalog


def sql_table(table: str) -> dict:
    """What the repo's SQL says about one table an entity maps to: where it is defined and which SQL objects read,
    write, trigger on, index or reference it. `defined_in` is empty when no .sql file creates it."""
    found = [o for o in sql_catalog().get(sql_name(table), []) if o["kind"] in ("table", "view")]
    used_by = sorted({f"{name} {relation}" for o in found for name, relation in o["used_by"]})
    return {"defined_in": [o["location"] for o in found], "sql_used_by": used_by}


# Code -> SQL: statements inside string literals (any language: JDBC, Dapper, sqlx, psycopg, @Query(nativeQuery),
# text blocks) and literals that are exactly a procedure name (@Procedure("x"), withProcedureName("x"), callproc("x"),
# CommandText = "x"). Only objects the repo's .sql files define count, and only in SQL-shaped statements, so log
# messages such as "update project failed" never match. SQL built at run time from variables is not seen.
_QUOTED = re.compile(r'"""(.*?)"""|\'\'\'(.*?)\'\'\'|`([^`]*)`|"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'', re.S)
_SQL_NAME = r"([\w\[\]\"`]+(?:\.[\w\[\]\"`]+)*)"
_SQL_STATEMENTS = [  # (relation, pattern, required word in the same literal)
    ("calls_procedure", re.compile(r"^\s*\{?\s*\??=?\s*(?:call|exec|execute)\s+" + _SQL_NAME, re.I), None),
    ("writes_table", re.compile(r"\b(?:insert\s+into|merge\s+into|delete\s+from)\s+" + _SQL_NAME, re.I), None),
    ("writes_table", re.compile(r"\bupdate\s+" + _SQL_NAME + r"\s+(?:\w+\s+)?set\b", re.I), None),
    ("reads_table", re.compile(r"\b(?:from|join)\s+" + _SQL_NAME, re.I), re.compile(r"\bselect\b", re.I)),
]


@lru_cache
def sql_uses(service: str) -> list[dict]:
    """SQL objects the service's product code names: [{symbol, relation, object, kind, location}], relation one of
    calls_procedure, writes_table, reads_table. Empty when the repo's .sql files define nothing."""
    catalog = sql_catalog()
    if not catalog:
        return []
    index = symbol_index(service)
    found = {}
    for file, text in sorted(index.texts.items()):
        if is_test_path(file):
            continue
        for m in _QUOTED.finditer(text):
            literal = next(g for g in m.groups() if g is not None)
            hits = []
            if sql_name(literal) in catalog and re.fullmatch(r"[\w\[\]\"`.]+", literal.strip()):
                hits.append(("calls_procedure", literal.strip()))        # a literal that is a routine's name
            for relation, pattern, needs in _SQL_STATEMENTS:
                if needs is None or needs.search(literal):
                    hits += [(relation, h.group(1)) for h in pattern.finditer(literal)]
            line = text.count("\n", 0, m.start()) + 1
            for relation, name in hits:
                wanted = ("routine",) if relation == "calls_procedure" else ("table", "view")
                objects = [o for o in catalog.get(sql_name(name), []) if o["kind"] in wanted]
                if not objects:
                    continue
                sym = index.enclosing(file, line)
                label = sym.label() if sym else Path(file).stem
                found.setdefault((label, relation, objects[0]["name"]), {
                    "symbol": label, "relation": relation, "object": objects[0]["name"], "kind": objects[0]["kind"],
                    "location": f"{file}:{line}"})
    return sorted(found.values(), key=lambda u: (u["location"], u["relation"], u["object"]))


def sql_reach(name: str) -> list[str]:
    """Tables a routine writes or reads (graphify's writes_to / reads_from edges in the repo's SQL)."""
    reached = set()
    for objects in sql_catalog().values():
        for o in objects:
            reached |= {f"{o['name']} ({relation})" for other, relation in o["used_by"]
                        if relation in ("writes_to", "reads_from") and sql_name(other) == sql_name(name)}
    return sorted(reached)


def migration_markers(service_names: list[str]) -> bool:
    """Schema-migration tooling in the repo: Alembic / Django migrations, Flyway, Liquibase, EF Core, TypeORM,
    Prisma, Rails, or brownfield.migrations.paths."""
    import conventions
    if (ROOT / "alembic.ini").is_file():
        return True
    globs = ["**/prisma/migrations", "**/db/migrate", "**/db/migration", "**/db/changelog", "**/Migrations",
             "**/migrations", "**/flyway.conf", "**/liquibase.properties", "**/alembic.ini"]
    configured = list((brownfield_config().get("migrations") or {}).get("paths") or [])
    if any((ROOT / p).exists() and (ROOT / p).resolve().is_relative_to(ROOT) for p in configured):
        return True
    for service in service_names:
        if service in registry() or service == "common":
            globs += conventions.migration_globs(symbol_index(service).conventions, ROOT)
    for service in service_names:
        base = service_dir(service) if (service in registry() or service == "common") else None
        if base is None or not base.is_dir():
            continue
        def eligible(path):
            return (not _excluded(path, base, service_excludes(service))
                    and not is_test_path(rel(path)) and path.resolve().is_relative_to(ROOT)
                    and not {"samples", "sample", "example", "examples", "fixtures", "docs"}.intersection(
                        part.casefold() for part in path.relative_to(base).parts))
        for pattern in dict.fromkeys(globs):
            if any(eligible(p) for p in base.glob(pattern)):
                return True
        # Versioned upgrades may live outside any framework's conventional folders.
        for p in _inventory(base, _nested_roots(base)):
            if p.suffix.lower() != ".sql":
                continue
            parts = p.relative_to(base).parts
            if not any(part.casefold() in ("upgrade", "upgrades") and
                       any(re.match(r"(?i)^v?\d+(?:[._-]|$)", item) for item in parts[i + 1:])
                       for i, part in enumerate(parts[:-1])) or not eligible(p):
                continue
            with p.open(encoding="utf-8", errors="replace") as stream:
                ddl = stream.read(131072)
            if re.search(r"(?im)^\s*(?:create|alter|drop)\s+(?:table|view|index|schema)\b", ddl):
                return True
    return False


# --------------------------------------------------------------------------- one review document per change
# Kit 2.8.0: a change folder holds change.md, context-manifest.yaml and decision-ledger.md (plus
# clarifications.yaml when a person has questions to answer, and baseline.json when there is no git commit).
# What used to be separate files is a section of change.md or of the ledger:
#   verification.md   -> change.md `## Verification` (written by change-agent)
#   scope-check.yaml  -> the generated `scope-check` block inside `## Verification` (manifest.py --verify-scope)
#   evaluation.md     -> the generated `evaluation` block inside `## Evaluation` (evaluate.py change --write)
#   artifacts/audit/<date>-<command>-<id>.md -> a row under `## Command audit` in decision-ledger.md
# Folders written by an older kit keep their files; every reader below accepts both layouts.

CHANGE_DOC = "change.md"
VERIFICATION_SECTION = "Verification"
EVALUATION_SECTION = "Evaluation"
AUDIT_SECTION = "Command audit"


def _block_re(name: str) -> re.Pattern:
    return re.compile(rf"<!-- generated:{re.escape(name)}:start.*?<!-- generated:{re.escape(name)}:end -->", re.S)


def generated_block(name: str, body: str, tool: str) -> str:
    return (f"<!-- generated:{name}:start — rewritten by {tool}; write outside it -->\n"
            f"{body.rstrip()}\n<!-- generated:{name}:end -->")


def read_generated_block(doc: str, name: str) -> str | None:
    """Body of a generated block (without its two marker lines), or None when the document has none."""
    found = _block_re(name).search(doc)
    return "\n".join(found.group(0).splitlines()[1:-1]) if found else None


def section_body(doc: str, heading: str) -> str | None:
    """Text under `## <heading>` up to the next `## ` heading, or None when the section is absent."""
    found = re.search(rf"^##\s+{re.escape(heading)}\b[^\n]*$(.*?)(?=^##\s|\Z)", doc, re.M | re.S)
    return found.group(1) if found else None


def put_section_block(doc: str, section: str, name: str, body: str, tool: str, before: str | None = None) -> str:
    """Write a generated block into `## <section>` of a document and return the document. An existing block is
    replaced where it stands; otherwise it goes directly under the heading. A missing section is added at the end
    (or in front of `## <before>` when that section exists). Everything else in the document is kept."""
    block = generated_block(name, body, tool)
    if _block_re(name).search(doc):
        return _block_re(name).sub(lambda _: block, doc, count=1)
    heading = re.search(rf"^##\s+{re.escape(section)}\b[^\n]*$", doc, re.M)
    if heading:
        return f"{doc[:heading.end()]}\n\n{block}\n\n{doc[heading.end():].lstrip()}".rstrip() + "\n"
    later = re.search(rf"^##\s+{re.escape(before)}\b", doc, re.M) if before else None
    at = later.start() if later else len(doc)
    return f"{doc[:at].rstrip()}\n\n## {section}\n\n{block}\n\n{doc[at:]}".rstrip() + "\n"


def _change_doc(folder: Path) -> str:
    path = folder / CHANGE_DOC
    return path.read_text(encoding="utf-8") if path.exists() else ""


def scope_check_result(folder: Path) -> dict | None:
    """Result of the last `manifest.py --verify-scope`: the generated block in change.md, else scope-check.yaml
    (folders written before kit 2.8.0), else None."""
    body = read_generated_block(_change_doc(folder), "scope-check")
    fenced = re.search(r"```yaml\n(.*?)```", body or "", re.S)
    if fenced:
        return yaml.safe_load(fenced.group(1))
    legacy = folder / "scope-check.yaml"
    return load_yaml(legacy) if legacy.exists() else None


def verification_recorded(folder: Path) -> bool:
    """True when the change has verification evidence: text under `## Verification` in change.md beyond the
    generated scope check, comments and unfilled template placeholders, or a verification.md (older kits)."""
    if (folder / "verification.md").exists():
        return True
    body = section_body(_change_doc(folder), VERIFICATION_SECTION) or ""
    body = _block_re("scope-check").sub("", body)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = re.sub(r"\{\{.*?\}\}", "", body, flags=re.S)
    return bool(re.search(r"[A-Za-z0-9]", re.sub(r"^#+.*$", "", body, flags=re.M)))


def evaluation_recorded(folder: Path) -> bool:
    return (folder / "evaluation.md").exists() or read_generated_block(_change_doc(folder), "evaluation") is not None


def ledger_audit_rows(folder: Path) -> int:
    """Filled rows of the `## Command audit` table in decision-ledger.md (one per command run on this change)."""
    path = folder / "decision-ledger.md"
    body = section_body(path.read_text(encoding="utf-8"), AUDIT_SECTION) if path.exists() else None
    rows = [l for l in (body or "").splitlines() if l.lstrip().startswith("|") and "{{" not in l
            and not re.fullmatch(r"[\s|:-]+", l)]
    return max(0, len(rows) - 1)          # minus the header row
