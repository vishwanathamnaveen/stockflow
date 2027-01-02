"""Discover an application's layout from its folder: services, shared library, languages, source folders, test
commands, coverage reports, API contracts, business-rule tables and QA test cases. Writes the service registry and
the `brownfield:` layout so the context tools can run. Each service's description is taken from what the repository
already states (build file, OpenAPI file, README) and its owner from a CODEOWNERS file; neither is guessed.

    python tools/context/discover.py                 # print the plan for this repo (nothing written)
    python tools/context/discover.py --write         # write config/services.yaml + .claude/config.yaml layout
    python tools/context/discover.py --write --force # also replace an existing service registry
    python tools/context/discover.py --check         # read-only registry check after setup (requires PyYAML)
    python tools/context/discover.py --git-inventory # local Git state and generated paths by checkout
    python tools/context/discover.py --json          # the plan as JSON

The installer runs it on the target path, so a user only gives the application folder. Preview and drafting use only the standard library (runs
before `pip install`). It reads build files, never runs them, and never moves or edits product code.

What it recognises
  build units   Maven (pom.xml, <modules> aggregators), Gradle (settings.gradle include), npm / yarn / pnpm
                (package.json, workspaces), Go (go.mod), .NET (*.csproj; *Tests projects become the tests of the
                project they reference), Python (pyproject.toml / setup.py / setup.cfg, or a folder holding a package
                with __init__.py and a tests/ folder), Rust (Cargo.toml), PHP (composer.json), Ruby (Gemfile)
  containers    a unit whose source all lives in child units (a parent POM, a workspace root, a repo-level
                requirements.txt for tooling) is a container, not a service
  libraries     a unit other units depend on (Maven dependency, Gradle project(), npm workspace dependency,
                .NET ProjectReference) or named common / shared / core / lib(s) / commons / utils, with no entry point
                of its own -> the shared library (`common`); further libraries are registered as their own targets
  QA            folders of Gherkin features or JSON test cases (Zephyr / Xray shape) outside any unit ->
                brownfield.test_cases; a folder that is only QA is never a service
  rules         markdown tables `| BR-nn | rule | where |` -> brownfield.business_rules.files (+ id pattern)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

LANGUAGES = {".py": "python", ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".cs": "csharp", ".ts": "typescript",
             ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".go": "go",
             ".rb": "ruby", ".php": "php", ".rs": "rust", ".scala": "scala", ".swift": "swift", ".groovy": "groovy",
             ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp"}
SKIP = {".git", ".venv", "venv", ".venv-context", "node_modules", "target", "build", "dist", "out", "bin", "obj",
        ".gradle", ".mvn", "vendor", "__pycache__", "graphify-out", ".idea", ".vs", ".vscode", "coverage", ".next",
        ".nuxt", ".tox", ".pytest_cache", "site-packages", ".terraform", "TestResults"}
KIT = {"tools/context", "tools/token-report.mjs", ".claude", "artifacts", "graphs", "var", "knowledge", "docs/context-engine",
       "scripts/_paths.py", "scripts/graphify_all.py", "scripts/run_tests.py", "scripts/intake-safety-scan.py",
       "scripts/setup_toolchain.py"}
LIB_NAMES = re.compile(r"^(common|commons|shared|share|core|lib|libs|library|utils?|sdk|base|platform-common|.*-common|"
                       r".*-shared|.*-lib|.*-core|.*\.common|.*\.shared|.*\.core)$", re.I)
ENTRY_POINTS = re.compile(r"@SpringBootApplication|public static void main\(|fun main\(|func main\(\)|"
                          r"FastAPI\(|Flask\(__name__\)|express\(\)|NestFactory\.create|WebApplication\.Create|"
                          r"Host\.CreateDefaultBuilder|uvicorn\.run|app\.listen\(|@QuarkusMain|Micronaut\.run")
# a real process entry point; an app *factory* (FastAPI(), express()) inside a shared package does not make it a service
MAIN_POINTS = re.compile(r"@SpringBootApplication|public static void main\(|fun main\(|func main\(\)|__name__\s*==\s*['\"]__main__|"
                         r"NestFactory\.create|WebApplication\.Create|@QuarkusMain|Micronaut\.run")
JACOCO_CLI = ("org.jacoco:jacoco-maven-plugin:0.8.12:prepare-agent test org.jacoco:jacoco-maven-plugin:0.8.12:report")


# --------------------------------------------------------------------------- walking


def _kit_path(rel: str) -> bool:
    return any(rel == k or rel.startswith(k + "/") for k in KIT)


def walk(root: Path, max_depth: int = 25):
    """Files under root, skipping build output, dependencies and the kit (depth-limited for huge monorepos)."""
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except (PermissionError, OSError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            rel = entry.relative_to(root).as_posix()
            if entry.name in SKIP or _kit_path(rel) or entry.name.startswith(".") and entry.is_dir():
                continue
            if entry.is_dir():
                if depth < max_depth:
                    stack.append((entry, depth + 1))
            else:
                yield entry


def _read(path: Path, limit: int = 400_000) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            return stream.read(limit)
    except OSError:
        return ""


# --------------------------------------------------------------------------- build units


def _unit(root: Path, folder: Path, build: str, **extra) -> dict:
    rel = folder.relative_to(root).as_posix() if folder != root else "."
    return {"path": rel, "build": build, "folder": folder, **extra}


def find_units(root: Path, files: list[Path]) -> list[dict]:
    units: dict[str, dict] = {}
    by_dir: dict[Path, set[str]] = {}
    for f in files:
        by_dir.setdefault(f.parent, set()).add(f.name)
    for folder, names in sorted(by_dir.items(), key=lambda kv: len(kv[0].parts)):
        key = folder.as_posix()
        if "pom.xml" in names:
            pom = re.sub(r"<!--.*?-->", "", _read(folder / "pom.xml"), flags=re.S)
            modules = re.findall(r"<module>\s*([^<\s]+)\s*</module>", pom)
            artifact = _pom_artifact(pom)
            units[key] = _unit(root, folder, "maven", modules=modules, artifact=artifact,
                               deps=re.findall(r"<artifactId>\s*([^<\s]+)\s*</artifactId>", _strip_parent(pom)),
                               aggregator="<packaging>pom</packaging>" in pom.replace(" ", "") or bool(modules),
                               jacoco="jacoco-maven-plugin" in pom)
        elif names & {"build.gradle", "build.gradle.kts"} or names & {"settings.gradle", "settings.gradle.kts"}:
            settings = _read(folder / "settings.gradle") + _read(folder / "settings.gradle.kts")
            includes = [m.replace(":", "/").strip("/") for group in
                        re.findall(r"(?m)^\s*include\b\s*(?:\(([^)]*)\)|([^\n]+))", settings)
                        for m in re.findall(r"""['"]([^'"]+)['"]""", group[0] or group[1])]
            build = _read(folder / "build.gradle") + _read(folder / "build.gradle.kts")
            units[key] = _unit(root, folder, "gradle", modules=includes, aggregator=bool(includes) and not (folder / "src").is_dir(),
                               deps=re.findall(r"""project\(\s*['"]:?([^'"]+)['"]\s*\)""", build),
                               artifact=folder.name, jacoco="jacoco" in build,
                               wrapper=(folder / "gradlew").exists())
        elif "package.json" in names:
            try:
                pkg = json.loads(_read(folder / "package.json") or "{}")
            except json.JSONDecodeError:
                pkg = {}
            ws = pkg.get("workspaces") or []
            ws = ws.get("packages", []) if isinstance(ws, dict) else ws
            deps = list((pkg.get("dependencies") or {}).keys()) + list((pkg.get("devDependencies") or {}).keys())
            units[key] = _unit(root, folder, "npm", modules=ws, artifact=pkg.get("name") or folder.name, deps=deps,
                               aggregator=bool(ws), test_script=(pkg.get("scripts") or {}).get("test", ""),
                               runner="vitest" if "vitest" in deps else "jest" if "jest" in deps or "ts-jest" in deps else None)
        elif "go.mod" in names:
            units[key] = _unit(root, folder, "go", artifact=(re.findall(r"^module\s+(\S+)", _read(folder / "go.mod"), re.M)
                                                             or [folder.name])[0])
        elif any(n.endswith(".csproj") for n in names):
            proj = next(n for n in sorted(names) if n.endswith(".csproj"))
            text = _read(folder / proj)
            refs = [Path(r.replace("\\", "/")).stem for r in re.findall(r'ProjectReference\s+Include="([^"]+)"', text)]
            is_test = bool(re.search(r"(xunit|nunit|MSTest|Microsoft\.NET\.Test\.Sdk)", text)) or Path(proj).stem.endswith(("Tests", "Test"))
            units[key] = _unit(root, folder, "dotnet", artifact=Path(proj).stem, deps=refs, test_project=is_test,
                               project_file=proj)
        elif names & {"pyproject.toml", "setup.py", "setup.cfg"}:
            units[key] = _unit(root, folder, "python", artifact=folder.name)
        elif "Cargo.toml" in names:
            units[key] = _unit(root, folder, "cargo", artifact=folder.name)
        elif "composer.json" in names:
            units[key] = _unit(root, folder, "composer", artifact=folder.name)
        elif "Gemfile" in names:
            units[key] = _unit(root, folder, "bundler", artifact=folder.name)
    # Python services without build files: <dir>/<pkg>/__init__.py next to <dir>/tests/ (a common plain layout)
    for folder, names in by_dir.items():
        if folder != root and "__init__.py" in names and folder.parent.as_posix() not in units:
            parent = folder.parent
            if (parent / "__init__.py").exists():
                continue                                    # a sub-package, not the top package
            if (parent / "tests").is_dir() or (parent / "test").is_dir():
                units.setdefault(parent.as_posix(), _unit(root, parent, "python", artifact=parent.name,
                                                          package=folder.name))
    return list(units.values())


def _strip_parent(pom: str) -> str:
    return re.sub(r"<parent>.*?</parent>", "", re.sub(r"<build>.*", "", pom, flags=re.S), flags=re.S)


def _pom_artifact(pom: str) -> str | None:
    m = re.search(r"<artifactId>\s*([^<\s]+)\s*</artifactId>", _strip_parent(pom))
    return m.group(1) if m else None


# --------------------------------------------------------------------------- classification


# These artifacts may require investigation even without a supported code adapter.
REVIEW_EXTENSIONS = {".sql", ".cbl", ".cob", ".cpy", ".sh", ".ps1", ".tf"}
AUXILIARY = ("docs/", "tools/", "scripts/", "qa/")


def _is_test_path(rel: str) -> bool:
    return bool(re.search(r"(^|/)(tests?|__tests__|spec|src/test|src/androidTest|src/testFixtures)(/|$)|Tests?\.(java|kt|cs)$|_test\.(go|py|rb)$|"
                          r"\.(test|spec)\.[jt]sx?$|(^|/)test_[^/]*\.py$", rel))


def _source(f: Path) -> bool:
    return f.suffix.lower() in LANGUAGES and f.name not in ("build.gradle.kts", "settings.gradle.kts")


def _source_units(root: Path, units: list[dict], files: list[Path], kept: dict) -> None:
    """Fill holes in the observed sibling layout, without splitting any build or reviewed root."""
    roots = {u["folder"] for u in units}
    containers = {parent for folder in roots for parent in folder.parents}
    # Preserve manually registered source-only targets even in a mixed build.
    for path, cfg in kept.items():
        if not cfg.get("path"):
            continue
        folder = (root / path).resolve()
        if (folder.is_relative_to(root) and folder.is_dir() and folder not in roots
                and folder not in containers and roots.isdisjoint(folder.parents)):
            build = "inferred" if cfg.get("boundary_review_required") else "manual"
            units.append(_unit(root, folder, build, artifact=folder.name))
            roots.add(folder)
    # A named build owns its immediate source tree even when it also aggregates children.
    parents = {folder.parent for folder in roots if folder != root and folder.parent not in roots}
    if not parents:
        return
    containers.update(parent for folder in roots for parent in folder.parents)
    # A workspace may cover folders without a build declaration of their own.
    owned = {u["folder"] for u in units if not u.get("aggregator")}
    inferred = set()
    for f in files:
        if not _source(f) or not owned.isdisjoint(f.parents):
            continue
        rel = f.relative_to(root).as_posix()
        if rel.startswith(AUXILIARY) or _is_test_path(rel):
            continue
        peer = next((p for p in f.parents if p.parent in parents and p not in containers and p not in roots), None)
        if peer and not f.relative_to(peer).as_posix().startswith(AUXILIARY):
            inferred.add(peer)
    for folder in sorted(inferred):
        units.append(_unit(root, folder, "inferred", artifact=folder.name))


def classify(root: Path, units: list[dict], files: list[Path]) -> list[dict]:
    # Assign each file to its nearest build root once, even in deeply nested workspaces.
    folders = {u["folder"]: u for u in units}
    for u in units:
        u.update(source_files=[], product_files=[], nested=[], review_files=[], contracts=[])
        parent = next((folders[p] for p in u["folder"].parents if p in folders), None)
        if parent:
            parent["nested"].append(u["folder"])
    for f in files:
        unit = next((folders[p] for p in f.parents if p in folders), None)
        if unit is None:
            continue
        rel = f.relative_to(unit["folder"]).as_posix()
        ext = f.suffix.lower()
        if re.match(r"^(openapi|swagger)[\w.-]*\.(json|ya?ml)$", f.name, re.I):
            unit["contracts"].append(f)
        if ext in REVIEW_EXTENSIONS and not _is_test_path(rel):
            unit["review_files"].append(f)
        if not _source(f):
            continue
        # Documentation and release scripts at an aggregator root are not its product.
        if unit.get("aggregator") and rel.startswith(AUXILIARY):
            continue
        unit["source_files"].append(f)
        if not _is_test_path(rel):
            unit["product_files"].append(f)
    for u in units:
        u["languages"] = Counter(LANGUAGES[f.suffix.lower()] for f in u["product_files"])
        u["entry_point"] = u["main_point"] = False
        for f in u["product_files"]:
            text = _read(f, 60_000)
            if ENTRY_POINTS.search(text) or MAIN_POINTS.search(text):
                u.setdefault("entry_file", f.relative_to(root).as_posix())
                u["entry_point"] = True
                if MAIN_POINTS.search(text):
                    u["main_point"] = True
                    break
        u["container"] = bool(u["nested"] or u.get("aggregator")) and not u["product_files"]
    live = [u for u in units if u["product_files"] or u.get("test_project")]
    # .NET test projects belong to the project they reference
    for u in [u for u in live if u.get("test_project")]:
        owner = next((o for o in live if not o.get("test_project") and o["artifact"] in u.get("deps", [])), None)
        if owner:
            owner.setdefault("test_projects", []).append(u)
    live = [u for u in live if not u.get("test_project")]
    # Python has no dependency declarations between local packages: read the imports
    for u in live:
        if u["languages"].most_common(1) and u["languages"].most_common(1)[0][0] == "python":
            pkgs = {p.parent.name for p in u["folder"].glob("*/__init__.py")} | {p.parent.name for p in u["folder"].glob("src/*/__init__.py")}
            u["py_packages"] = pkgs
    for u in live:
        if u.get("py_packages") is not None:
            text = "\n".join(_read(f, 40_000) for f in u["source_files"][:300])
            u.setdefault("deps", [])
            u["deps"] = list(u["deps"]) + sorted({m for o in live if o is not u for m in o.get("py_packages", set())
                                                  if re.search(rf"^\s*(from|import)\s+{re.escape(m)}\b", text, re.M)})
    for u in live:
        dependents = [o for o in live if o is not u and (u.get("artifact") in o.get("deps", [])
                                                        or Path(u["path"]).name in o.get("deps", [])
                                                        or set(u.get("py_packages", ())) & set(o.get("deps", [])))]
        u["dependents"] = [o["path"] for o in dependents]
        u["kind"] = "library" if (dependents and not u["main_point"]) or (
            not u["entry_point"] and LIB_NAMES.match(Path(u["path"]).name or "")) else "module"
        if u["build"] == "inferred":
            u["kind"] = "candidate"
        # A JVM distribution may package its web UI as a dependency.
        elif (("typescript" in u["languages"] or "javascript" in u["languages"])
                and (u["folder"] / "package.json").is_file() and (u["folder"] / "index.html").is_file()
                and not u["main_point"]):
            u["kind"] = "frontend"
        elif u["kind"] == "module":
            if u["entry_point"]:
                u["kind"] = "candidate"
            elif any(re.search(r"(?:^|[-_])plugins?$", part, re.I) for part in Path(u["path"]).parts):
                u["kind"] = "plugin"
    return live


def source_folder(u: dict, root: Path) -> str | None:
    folder = u["folder"]
    lang = u["languages"].most_common(1)[0][0] if u["languages"] else None
    if u.get("package"):
        return u["package"]
    for cand in ({"java": ["src/main/java"], "kotlin": ["src/main/kotlin", "src/main/java"],
                  "scala": ["src/main/scala"], "groovy": ["src/main/groovy"]}.get(lang, [])):
        if (folder / cand).is_dir():
            return cand
    if lang == "python":
        pkgs = sorted(p.parent.name for p in folder.glob("*/__init__.py") if p.parent.name not in ("tests", "test"))
        src_pkgs = sorted(f"src/{p.parent.name}" for p in folder.glob("src/*/__init__.py"))
        found = pkgs or src_pkgs
        return found[0] if len(found) == 1 else None
    if lang in ("typescript", "javascript") and (folder / "src").is_dir():
        return "src"
    return None


def _sh(path: str) -> str:
    """A path as one shell argument: quoted when it holds a space or a character the shell would interpret
    (`My App.Tests/My App.Tests.csproj`, `a&calc`). Double quotes work in sh and in cmd.exe."""
    return f'"{path}"' if re.search(r"""[\s&|;<>()$`'^%!*?\[\]{}]""", path) else path


def tests_for(u: dict, root: Path) -> dict:
    """Proposed test_command + coverage (the human confirms; the tool never runs builds during discovery)."""
    folder, lang = u["folder"], (u["languages"].most_common(1)[0][0] if u["languages"] else None)
    b = u["build"]
    if b == "inferred":
        return {"gap": "inferred from source beside registered or build roots. Review boundary and test command"}
    if lang in ("javascript", "typescript") and b in ("maven", "gradle") and (folder / "package.json").exists():
        return {"gap": "UI sources with a JVM build wrapper. Confirm the JavaScript test script and coverage report."}
    if b == "maven":
        agg = _maven_root(u, root)
        mvn = "./mvnw" if (agg / "mvnw").exists() else "mvn"
        goals = "test jacoco:report" if u.get("jacoco") else JACOCO_CLI
        if agg != folder:
            module = folder.relative_to(agg).as_posix()
            cwd = Path(*[".."] * len(folder.relative_to(agg).parts)).as_posix()
            return {"test_command": f"{mvn} -q -B -pl {_sh(module)} -am {goals}", "test_cwd": cwd,
                    "coverage": {"format": "jacoco", "path": "target/site/jacoco/jacoco.xml"},
                    "junit": "target/surefire-reports/*.xml"}
        return {"test_command": f"{mvn} -q -B {goals}", "coverage": {"format": "jacoco", "path": "target/site/jacoco/jacoco.xml"},
                "junit": "target/surefire-reports/*.xml"}
    if b == "gradle":
        tasks = ["test"] + (["jacocoTestReport"] if u.get("jacoco") else [])
        parts = folder.relative_to(root).parts
        if not u.get("wrapper") and parts and (root / "gradlew").exists():
            # multi-project build with the wrapper only at the root: run it there, on this project's tasks (the
            # Gradle project path follows the folder path unless settings.gradle renames it: a human confirms)
            project = ":" + ":".join(parts)
            out = {"test_command": "./gradlew " + " ".join(_sh(f"{project}:{t}") for t in tasks),
                   "test_cwd": Path(*[".."] * len(parts)).as_posix(), "junit": "build/test-results/test/*.xml"}
        else:
            g = "./gradlew" if u.get("wrapper") or (root / "gradlew").exists() else "gradle"
            out = {"test_command": f"{g} " + " ".join(tasks), "junit": "build/test-results/test/*.xml"}
        if u.get("jacoco"):
            out["coverage"] = {"format": "jacoco", "path": "build/reports/jacoco/test/jacocoTestReport.xml"}
        else:
            out["gap"] = "no JaCoCo plugin in the Gradle build: tests run, coverage stays missing until it is applied"
        return out
    if b == "npm":
        if not u.get("runner") and not u.get("test_script"):
            return {"gap": "No test script or supported runner declared in package.json."}
        if u.get("runner") == "vitest":
            return {"test_command": "npx vitest run --coverage --coverage.reporter=lcov", "coverage": {"format": "lcov", "path": "coverage/lcov.info"}}
        if u.get("runner") == "jest" or "jest" in (u.get("test_script") or ""):
            return {"test_command": "npx jest --coverage --coverageReporters=lcov", "coverage": {"format": "lcov", "path": "coverage/lcov.info"}}
        return {"test_command": "npm test", "gap": "test runner not recognised: add lcov coverage to the test command"}
    if b == "go":
        return {"test_command": "go test ./... -coverprofile=cover.out", "coverage": {"format": "go", "path": "cover.out"}}
    if b == "dotnet":
        tp = (u.get("test_projects") or [None])[0]
        if tp is None:
            return {"gap": "no test project references this project"}
        rel = Path(*[".."] * len(folder.relative_to(root).parts), tp["path"], tp["project_file"]).as_posix() \
            if u["path"] != "." else f"{tp['path']}/{tp['project_file']}"
        return {"test_command": f'dotnet test {_sh(rel)} --collect:"XPlat Code Coverage" --results-directory TestResults',
                "coverage": {"format": "cobertura", "path": "TestResults/*/coverage.cobertura.xml"}}
    if lang == "python":
        if (folder / "tests").is_dir():
            return {}                                             # run_tests.py default: pytest --cov per test
        if (root / "tests").is_dir() and u["path"] != ".":
            return {"gap": "tests live outside the service folder: per-test coverage needs a test_command"}
        return {"gap": "no tests/ folder found"}
    if b == "cargo":
        return {"test_command": "cargo llvm-cov --lcov --output-path lcov.info", "coverage": {"format": "lcov", "path": "lcov.info"}}
    if b == "composer":
        return {"test_command": "vendor/bin/phpunit --coverage-cobertura=coverage.xml", "coverage": {"format": "cobertura", "path": "coverage.xml"}}
    if b == "bundler":
        return {"test_command": "bundle exec rspec", "gap": "add simplecov-lcov for coverage"}
    return {"gap": "no build tool recognised"}


def _maven_root(u: dict, root: Path) -> Path:
    """The outermost aggregator POM that lists this module (multi-module builds run from there)."""
    folder, best = u["folder"], u["folder"]
    for parent in folder.parents:
        if root not in parent.parents and parent != root:
            break
        pom = parent / "pom.xml"
        if pom.exists() and re.search(r"<module>", _read(pom)):
            best = parent
        if parent == root:
            break
    return best


# --------------------------------------------------------------------------- QA, rules, contracts


def find_test_cases(root: Path, files: list[Path], unit_folders: list[Path]) -> list[dict]:
    """Folders of Gherkin features or JSON test cases (outside the source trees of services)."""
    features, cases = Counter(), Counter()
    for f in files:
        if f.suffix == ".feature":
            features[f.parent] += 1
        elif f.suffix == ".json" and f.stat().st_size < 400_000:
            text = _read(f, 20_000)
            if re.search(r'"(testScript|steps|testSteps|precondition|objective)"', text) and \
                    re.search(r'"(key|testKey|name|summary)"', text):
                cases[f.parent] += 1
    out = []

    def top(counter: Counter) -> list[Path]:
        dirs = sorted(counter)
        roots = [d for d in dirs if not any(o in d.parents for o in dirs)]
        merged = []
        for r in roots:   # a folder of case sub-folders (testcases/<area>/*.json) is one source
            parent = r.parent
            siblings = [d for d in roots if d.parent == parent]
            pick = parent if len(siblings) > 1 and parent != root else r
            if pick not in merged:
                merged.append(pick)
        return merged

    for fmt, counter in (("zephyr-json", cases), ("gherkin", features)):
        for folder in top(counter):
            inside_source = any(u in folder.parents and (u / "src").is_dir() and "src" in folder.relative_to(u).parts
                                for u in unit_folders)
            if not inside_source:
                n = sum(c for d, c in counter.items() if d == folder or folder in d.parents)
                out.append({"path": folder.relative_to(root).as_posix(), "format": fmt, "files": n})
    return out


def find_rules(root: Path, files: list[Path]) -> tuple[list[str], str | None]:
    found, prefixes = [], Counter()
    for f in files:
        if f.suffix.lower() != ".md" or f.stat().st_size > 2_000_000:
            continue
        rows = re.findall(r"^\|\s*([A-Z]{2,5})-\d+\s*\|[^|\n]+\|[^|\n]+\|", _read(f), re.M)
        rows = [r for r in rows if r not in ("ADR", "FR", "NFR", "US")]
        if len(rows) >= 2:
            found.append(f.relative_to(root).as_posix())
            prefixes.update(rows)
    pattern = "|".join(f"{p}-\\d+" for p, _ in prefixes.most_common(2)) if prefixes else None
    return found, pattern


def find_openapi(folder: Path, files: list[Path], root: Path) -> str | None:
    for f in files:
        if folder in f.parents and re.match(r"^(openapi|swagger)[\w.-]*\.(json|ya?ml)$", f.name, re.I) \
                and "node_modules" not in f.parts:
            return f.relative_to(root).as_posix()
    return None


# --------------------------------------------------------------------------- owner and description
# Both come from what the repository already states, never from a guess. A description nobody wrote becomes one
# factual line about the unit; an owner nobody declared stays empty (nothing is blocked by that: manifest.py asks
# the approver of a guarded change to name the owner).

PLACEHOLDER_TEXT = re.compile(r"^(tbd|todo|n/?a|none|description|demo project for spring boot|add your description here|"
                              r"a short description[^.]*)\.?$", re.I)
BUILD_DESCRIPTIONS = [      # (build file name, where its description is; the text is group 1)
    (r"^pom\.xml$", r"<description>\s*([^<]+?)\s*</description>"),
    (r"^(package|composer)\.json$", r'"description"\s*:\s*"((?:[^"\\]|\\.)+)"'),
    (r"^(pyproject|Cargo)\.toml$", r'(?m)^description\s*=\s*"((?:[^"\\]|\\.)+)"'),
    (r"\.(cs|fs|vb)proj$", r"<Description>\s*([^<]+?)\s*</Description>"),
    (r"^build\.gradle(\.kts)?$", r"""(?m)^description\s*=?\s*['"]([^'"\n]+)['"]"""),
    (r"^setup\.cfg$", r"(?m)^description\s*=\s*(\S[^\n]*)"),
]
CODEOWNERS_FILES = ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS", ".gitlab/CODEOWNERS")


def _one_line(text: str | None) -> str | None:
    """One plain line of at most 200 characters, or None for nothing / a template placeholder."""
    if not text:
        return None
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)             # markdown link -> its text
    text = re.sub(r"\s+", " ", re.sub(r"[`*]", "", text)).strip()
    if len(text) < 8 or PLACEHOLDER_TEXT.match(text):
        return None
    if len(text) > 200:
        text = text[:200].rsplit(" ", 1)[0].rstrip(",;:") + " ..."
    return text


def _build_description(folder: Path) -> str | None:
    try:
        names = sorted(f.name for f in folder.iterdir() if f.is_file())
    except OSError:
        return None
    for pattern, where in BUILD_DESCRIPTIONS:
        for name in names:
            if re.search(pattern, name):
                text = _read(folder / name)
                m = re.search(where, _strip_parent(text) if name == "pom.xml" else text)
                line = _one_line(m.group(1)) if m else None
                if line:
                    return line
    return None


def _openapi_description(path: Path) -> str | None:
    text = _read(path)
    if not text:
        return None
    if path.suffix.lower() == ".json":
        try:
            info = json.loads(text).get("info") or {}
        except (ValueError, AttributeError):
            return None
        return _one_line(str(info.get("description") or "").split("\n\n")[0]) or _one_line(info.get("title"))
    block = re.search(r"(?m)^info:[ \t]*\n((?:[ \t]+[^\n]*\n|[ \t]*\n)+)", text)
    if not block:
        return None
    found = {}
    for key in ("description", "title"):
        m = re.search(rf"(?m)^[ \t]+{key}:[ \t]*([^\n|>][^\n]*)$", block.group(1))
        found[key] = _one_line(m.group(1).strip().strip("'\"")) if m else None
    return found["description"] or found["title"]


def _readme_description(folder: Path) -> str | None:
    """The first paragraph of prose in the unit's README: not a heading, badge, image, table or HTML."""
    try:
        readme = next((f for f in sorted(folder.iterdir()) if f.is_file() and re.match(r"(?i)^readme(\.(md|rst|txt))?$", f.name)), None)
    except OSError:
        readme = None
    if readme is None:
        return None
    paragraph, fenced = [], False
    for line in _read(readme, 20_000).split("\n"):
        stripped = line.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            continue
        if fenced or re.match(r"^(#|=+$|-+$|!\[|\[!\[|<|\||>|\.\. )", stripped):
            if paragraph:
                break
            continue
        if not stripped:
            if paragraph:
                break
            continue
        paragraph.append(stripped)
    return _one_line(" ".join(paragraph))


def describe(root: Path, entry: dict) -> tuple[str, str]:
    """(description, where it came from) for one service entry of the plan."""
    folder = root / entry["path"]
    candidates = [("build file", lambda: _build_description(folder))]
    for rel in filter(None, [entry.get("openapi")] + [f"contracts/openapi/{entry['name']}.{ext}" for ext in ("json", "yaml", "yml")]):
        candidates.append(("OpenAPI file", lambda rel=rel: _openapi_description(root / rel)))
    candidates.append(("README", lambda: _readme_description(folder)))
    for source, find in candidates:
        text = find()
        if text:
            return text, source
    kind = {"library": "shared library", "candidate": "service"}.get(entry["kind"], entry["kind"])
    language = (entry.get("language") or "unknown language").capitalize()
    build = f", built with {entry['build']}" if entry.get("build") else ""
    return f"{language} {kind}{build}: {entry.get('files', 0)} source files.", "the layout (no description found in the repository)"


def registered(root: Path) -> dict[str, dict]:
    """Owner and description a registry that already exists gives each service, by path and by name: what a person
    wrote there wins over anything discovered ("TBD" and empty count as not written)."""
    out: dict[str, dict] = {}
    name, block = None, {}

    def close() -> None:
        if name:
            out[block.get("path", name)] = {**block, "name": name}

    in_services = False
    for line in _read(root / "config" / "services.yaml").splitlines():
        if line and not line[0].isspace() and not line.startswith("#"):
            if in_services:
                break
            in_services = line.startswith("services:")
        if not in_services:
            continue
        start = re.match(r"^  ([A-Za-z0-9_.-]+):\s*(#.*)?$", line)
        if start:
            close()
            name, block = start.group(1), {}
            continue
        field = re.match(r"^    (path|owner|description|module_group|deployment|boundary_review_required):\s*(.*?)\s*$", line)
        if name and field:
            value = field.group(2)
            value = re.sub(r"""^(['"])(.*?)\1\s*(?:#.*)?$""", r"\2", value) if value.startswith(("'", '"')) else value.split(" #")[0].strip()
            if field.group(1) == "boundary_review_required":
                block[field.group(1)] = value.lower() != "false"
            elif value and value.upper() != "TBD":
                block[field.group(1)] = value
    close()
    return out


def _codeowners(base: Path) -> list[tuple[str, str]]:
    for rel in CODEOWNERS_FILES:
        text = _read(base / rel)
        if text:
            rules = []
            for line in text.split("\n"):
                parts = line.split("#", 1)[0].split()
                if parts and not parts[0].startswith("["):
                    rules.append((parts[0], ", ".join(parts[1:])))
            return rules
    return []


def owner_of(root: Path, service_path: str) -> str | None:
    """The owner a CODEOWNERS file declares for the service folder: the last rule that covers the whole folder.
    A clone of its own inside the application folder is read first (its file speaks for that repository)."""
    for base, rel in ((root / service_path, "."), (root, service_path)):
        owner = None
        for pattern, owners in _codeowners(base):
            covered = re.sub(r"/\*{1,2}$", "", pattern.strip("/"))
            if pattern in ("*", "/", "/*", "/**", "**") or (rel != "." and (rel == covered or rel.startswith(covered + "/"))):
                owner = owners or None
        if owner:
            return owner
    return None


# --------------------------------------------------------------------------- plan


def _name(u: dict, taken: set[str]) -> str:
    base = Path(u["path"]).name if u["path"] != "." else (u.get("artifact") or "app")
    if base.lower() in {"ui", "api", "app", "web", "data", "domain"} and len(Path(u["path"]).parts) > 1:
        parent = Path(u["path"]).parent.name
        if parent.lower() not in {"apps", "services", "packages", "modules", "libs"}:
            base = parent + "-" + base
    base = re.sub(r"[^a-z0-9-]+", "-", base.lower()).strip("-") or "app"
    base = re.sub(r"-(service|svc)$", "", base) or base
    if base in {"on", "off", "yes", "no", "true", "false", "null"} or base[0].isdigit():
        base = "unit-" + base
    name, i = base, 2
    while name in taken:
        name, i = f"{base}-{i}", i + 1
    taken.add(name)
    return name


def deployment_hints(root: Path, files: list[Path], entries: list[dict]) -> None:
    """Local evidence only. Match unique source names, never shortened registry IDs."""
    names = defaultdict(list)
    for entry in entries:
        folder = root / entry["path"]
        names[folder.name.lower()].append(entry)
        if (folder / "Dockerfile").is_file():
            entry["deployment_hints"] = [(folder / "Dockerfile").relative_to(root).as_posix()]
    for f in files:
        if f.suffix.lower() not in (".yml", ".yaml") or _is_test_path(f.relative_to(root).as_posix()):
            continue
        text = _read(f)
        labels = set()
        if re.fullmatch(r"(?:docker-)?compose(?:[.-].*)?", f.stem):
            section = re.search(r"(?m)^services:[ \t]*(?:#.*)?\n((?:[ \t].*\n?|\n)*)", text)
            if section:
                keys = re.findall(r"(?m)^( +)([\w.-]+):", section[1])
                labels.update(name for indent, name in keys if indent == keys[0][0])
        for doc in re.split(r"(?m)^---\s*$", text):
            if re.search(r"(?m)^kind:\s*(Deployment|StatefulSet|DaemonSet)\s*$", doc):
                name = re.search(r"(?m)^metadata:\s*\n(?:[ \t]+.*\n)*?[ \t]+name:\s*([\w.-]+)\s*$", doc)
                if name:
                    labels.add(name[1])
                elif "{{" in doc:
                    labels.add(re.sub(r"^(deployment|statefulset|daemonset)-", "", f.stem))
        for label in sorted(labels):
            targets = names.get(label.lower()) or names.get(label.lower() + "-server", [])
            if len(targets) == 1:
                hints = targets[0].setdefault("deployment_hints", [])
                path = f.relative_to(root).as_posix()
                if path not in hints:
                    hints.append(path)
    for entry in entries:
        if entry.get("deployment_hints") and entry["kind"] == "module":
            entry["kind"] = "candidate"


def layout_findings(root: Path, raw: list[dict], files: list[Path]) -> list[dict]:
    """Surface skipped and missing input without preventing analysis of independent units."""
    findings = []
    assigned = set()
    for u in raw:
        for module in u.get("modules", []):
            if not isinstance(module, str) or re.search(r"[*?$!{}]", module):
                continue
            child = u["folder"] / module
            if not child.is_dir():
                findings.append({"issue": "missing-module", "path": f"{u['path']}/{module}", "blocking": True})
        assigned.update(u["review_files"])
        if u["product_files"] or u.get("test_project"):
            continue
        if u["review_files"]:
            findings.append({"issue": "unsupported", "path": u["path"],
                             "extensions": sorted({f.suffix for f in u["review_files"]})})
        elif not u["container"]:
            findings.append({"issue": "tests-only" if u["source_files"] else "empty", "path": u["path"]})
    standalone = defaultdict(set)
    for f in files:
        if (f.suffix.lower() in REVIEW_EXTENSIONS and f not in assigned
                and not _is_test_path(f.relative_to(root).as_posix())):
            standalone[f.parent.relative_to(root).as_posix()].add(f.suffix)
    findings.extend({"issue": "unsupported", "path": path, "extensions": sorted(exts)}
                    for path, exts in sorted(standalone.items()))
    return findings


def inventory(entries: list[dict]) -> dict:
    groups = defaultdict(list)
    for s in entries:
        groups[s["module_group"]].append(s["name"])
    return {"targets": len(entries), "kinds": dict(Counter(s["kind"] for s in entries)),
            "groups": dict(groups), "deployment_hints": [s["name"] for s in entries if s.get("deployment_hints")],
            "declared_deployments": sorted({s["deployment"] for s in entries if s.get("deployment")})}


def plan(root: Path) -> dict:
    root = root.resolve()
    files = list(walk(root))
    raw = find_units(root, files)
    kept = registered(root)
    _source_units(root, raw, files, kept)
    units = classify(root, raw, files)
    libs = sorted((u for u in units if u["kind"] == "library"), key=lambda u: (-len(u["dependents"]), u["path"]))
    # the shared library: the one most depended on, else one named like a library (common, shared, core, ...)
    common = next((u for u in libs if u["dependents"]), None) or next(
        (u for u in libs if LIB_NAMES.match(Path(u["path"]).name or "")), None)
    if common and common["path"] in kept:
        common = None  # a reviewed target keeps its identity even when other modules depend on it
    services, taken = [], {"common", "overall"} | {v["name"] for v in kept.values() if v.get("path")}
    for u in sorted(units, key=lambda u: u["path"]):
        if u is common:
            continue
        lang = u["languages"].most_common(1)[0][0] if u["languages"] else None
        existing = kept.get(u["path"], {}).get("name")
        entry = {"name": existing or _name(u, taken), "path": u["path"], "package": source_folder(u, root), "language": lang,
                 "languages": dict(u["languages"]), "build": u["build"], "kind": u["kind"],
                 "files": len(u["product_files"]), "tests": len(u["source_files"]) - len(u["product_files"]),
                 "openapi": find_openapi(u["folder"], u["contracts"], root), **tests_for(u, root)}
        if u.get("entry_file"):
            entry["entry_file"] = u["entry_file"]
        if u["build"] == "inferred":
            entry.update(build=None, boundary_review_required=True)
        services.append(entry)
    qa = find_test_cases(root, files, [u["folder"] for u in units])
    rules, rule_pattern = find_rules(root, files)
    assigned = {f for u in raw for f in u["source_files"]}
    outside = [f for f in files if f not in assigned and _source(f)
               and not _is_test_path(f.relative_to(root).as_posix())]
    stray = Counter(LANGUAGES[f.suffix.lower()] for f in outside)
    unmatched = Counter(f.parent.relative_to(root).as_posix() for f in outside
                        if not f.relative_to(root).as_posix().startswith(AUXILIARY))
    out = {"root": root.as_posix(), "services": services, "test_cases": qa, "business_rules": rules,
           "business_rule_id_pattern": rule_pattern, "git": (root / ".git").exists(),
            "common": None if common is None else {"path": common["path"], "package": source_folder(common, root),
                "used_by": common["dependents"], "owner": owner_of(root, common["path"]),
                "tests": len(common["source_files"]) - len(common["product_files"]), **tests_for(common, root)},
           "unassigned_source": dict(stray), "unassigned_folders": dict(sorted(unmatched.items()))}
    if not raw and stray:
        # No build file anywhere. Retain a single fallback target and report entry-point evidence.
        lang = stray.most_common(1)[0][0]
        out["services"] = [{"name": kept.get(".", {}).get("name") or _name({"path": ".", "artifact": root.name}, taken), "path": ".", "package": None,
                            "language": lang, "languages": dict(stray), "build": None, "kind": "module",
                            "files": sum(stray.values()), "tests": 0, "openapi": None,
                            "gap": "no build file: add test_command / coverage by hand"}]
        out["unassigned_source"] = {}
        fallback = out["services"][0]
        for f in files:
            if f.suffix.lower() not in LANGUAGES or _is_test_path(f.relative_to(root).as_posix()):
                continue
            text = _read(f, 60_000)
            if ENTRY_POINTS.search(text) or MAIN_POINTS.search(text):
                fallback.update(kind="candidate", entry_file=f.relative_to(root).as_posix())
                break
    out["findings"] = layout_findings(root, raw, files)
    deployment_hints(root, files, out["services"])
    for entry in out["services"]:
        entry["description"], entry["description_source"] = describe(root, entry)
        entry["owner"] = owner_of(root, entry["path"])
        saved = kept.get(entry["path"]) or kept.get(entry["name"]) or {}
        if saved.get("path") and saved["path"] != entry["path"]:
            saved = {}
        entry["registered"] = saved
        parts = Path(entry["path"]).parts
        depth = 2 if parts and parts[0] in ("apps", "packages", "services", "modules", "libs") else 1
        entry["module_group"] = saved.get("module_group") or Path(*parts[:depth]).as_posix()
        if saved.get("deployment"):
            entry["deployment"] = saved["deployment"]
    out["inventory"] = inventory(out["services"])
    return out


# --------------------------------------------------------------------------- writing


def _quoted(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def _q(value) -> str:
    if value is None:
        return "null"
    text = str(value)
    if re.match(r"^[a-zA-Z_./][\w./+-]*$", text) and not re.match(r"^(true|false|null|yes|no|on|off|~|\d+)$", text, re.I):
        return text
    return "'" + text.replace("'", "''") + "'"


def services_yaml(p: dict) -> str:
    def suite(s, indent):
        if s.get("test_command"):
            lines.append(f"{indent}test_command: {_q(s['test_command'])}")
        if s.get("test_cwd"):
            lines.append(f"{indent}test_cwd: {_q(s['test_cwd'])}")
        if s.get("coverage"):
            lines.append(f"{indent}coverage: {{format: {s['coverage']['format']}, path: {_q(s['coverage']['path'])}}}")
        if s.get("test_command") and not s.get("junit"):
            lines.append(f"{indent}junit: null  # blocked until the command produces fresh JUnit XML at this glob")
        if s.get("junit"):
            lines.append(f"{indent}junit: {_q(s['junit'])}")
    lines = [f"# Service registry drafted by tools/context/discover.py on {date.today().isoformat()} from the folder",
             "# layout and build files. Each `description` (it feeds the semantic search) is taken from the repository,",
             "# each `owner` from CODEOWNERS. Analysis permits gaps. Strict release checks require a named owner.",
             "services:"]
    for s in p["services"]:
        lines.append(f"  {s['name']}:")
        lines.append(f"    path: {_q(s['path'])}")
        if s.get("package"):
            lines.append(f"    package: {_q(s['package'])}")
        prior = s.get("registered") or {}
        origin = "kept from registry" if prior.get("owner") else (
            "from CODEOWNERS" if s.get("owner") else "none declared in a CODEOWNERS file")
        lines.append(f"    owner: {_quoted(prior.get('owner') or s.get('owner') or '')}   # {origin}")
        kind = s["kind"]
        lines.append(f"    kind: {kind}")
        if s.get("boundary_review_required"):
            lines.append("    boundary_review_required: true  # remove after verifying this inferred source boundary")
        lines.append(f"    module_group: {_q(s['module_group'])}")
        if s.get("deployment"):
            lines.append(f"    deployment: {_quoted(s['deployment'])}")
        lines.append(f"    description: {_quoted(prior.get('description') or s['description'])}")
        lines.append(f"    # description from {s['description_source']}; {kind}, {s['language'] or 'unknown language'}, "
                     f"{s['files']} source files, {s['tests']} test files")
        suite(s, "    ")
        if s.get("openapi"):
            lines.append(f"    openapi: {_q(s['openapi'])}")
        if s.get("gap"):
            lines.append(f"    # gap: {s['gap']}")
    if p.get("common"):
        lines.extend(["shared_suite:", f"  owner: {_quoted(p['common'].get('owner') or '')}"])
        suite(p["common"], "  ")
    return "\n".join(lines) + "\n"


def fill_placeholders(text: str, p: dict) -> str:
    """Fill `description: TBD` and `owner: TBD` (or empty) of an existing registry from the plan. A value a person
    wrote is never replaced; an owner is only written when a CODEOWNERS file declares one."""
    by_path = {s["path"]: s for s in p["services"]}
    by_name = {s["name"]: s for s in p["services"]}
    lines = text.split("\n")
    blocks, current = [], None
    for i, line in enumerate(lines):
        m = re.match(r"^  ([A-Za-z0-9_.-]+):\s*(#.*)?$", line)
        if m:
            current = {"name": m.group(1), "lines": []}
            blocks.append(current)
        elif current is not None and (line.startswith("    ") or not line.strip()):
            current["lines"].append(i)
        elif line.strip() and not line.startswith(" "):
            current = None
    empty = r"(?:TBD|''|\"\")?"
    for block in blocks:
        path = next((m.group(1).strip("'\"") for i in block["lines"]
                     for m in [re.match(r"^    path:\s*([^#\n]+?)\s*(#.*)?$", lines[i])] if m), None)
        service = by_path.get(path) if path else by_name.get(block["name"])
        if not service:
            continue
        for i in block["lines"]:
            if re.match(rf"^    description:\s*{empty}\s*(#.*)?$", lines[i], re.I):
                lines[i] = f"    description: {_quoted(service['description'])}   # from {service['description_source']}"
            elif service.get("owner") and re.match(rf"^    owner:\s*{empty}\s*(#.*)?$", lines[i], re.I):
                lines[i] = f"    owner: {_quoted(service['owner'])}   # from CODEOWNERS"
    return "\n".join(lines)


def patch_config(text: str, p: dict) -> str:
    """Set the discovered layout in .claude/config.yaml's brownfield block, keeping comments and other settings."""
    def setkey(text: str, key: str, value: str) -> str:
        return re.sub(rf"(?m)^(    {key}:)[^#\n]*?(\s*(#.*)?)$", lambda m: f"{m.group(1)} {value}{m.group(2)}", text, count=1)
    text = setkey(text, "services_root", '"."')
    common = p.get("common")
    text = setkey(text, "common_root", _q(common["path"]) if common else "null")
    text = setkey(text, "common_package", _q(common["package"]) if common and common.get("package") else "null")
    if p["business_rules"]:
        text = re.sub(r"(?m)^(    files:)\s*\[[^\]]*\]", lambda m: f"{m.group(1)} [{', '.join(_q(f) for f in p['business_rules'])}]",
                      text, count=1)
        if p.get("business_rule_id_pattern"):
            text = re.sub(r"(?m)^(    id_pattern:)\s*'[^']*'", lambda m: f"{m.group(1)} '{p['business_rule_id_pattern']}'", text, count=1)
    if p["test_cases"]:
        block = "".join(f"\n    - {{path: {_q(t['path'])}, format: {t['format']}}}" for t in p["test_cases"])
        text = re.sub(r"(?m)^  test_cases:\s*\[\][^\n]*", lambda m: "  test_cases:                          # discovered QA test cases" + block,
                      text, count=1)
    return text


def report(p: dict) -> str:
    out = [f"Layout of {p['root']}" + ("" if p["git"] else "   (no git: fine; history is unavailable)")]
    info = p["inventory"]
    out.append(f"{info['targets']} analysis targets in {len(info['groups'])} module groups. "
               f"Roles {info['kinds']}. Shared root counted separately.")
    out.append(f"Deployment evidence for {len(info['deployment_hints'])} targets. "
               f"Explicit deployment IDs: {info['declared_deployments'] or 'none recorded'}.")
    for s in p["services"]:
        if s.get("deployment_hints") or s.get("entry_file"):
            evidence = [s["entry_file"]] if s.get("entry_file") else []
            out.append(f"  {s['name']} — {', '.join(evidence + s.get('deployment_hints', []))}")
    for finding in p["findings"]:
        level = "BLOCK" if finding.get("blocking") else "review"
        out.append("  " + " ".join(filter(None, [level, finding["issue"], finding.get("target"),
                                                 finding["path"], ", ".join(finding.get("extensions", []))])))
    compact = len(p["services"]) > 20
    if compact:
        out.append("Module groups (use discover.py --json for every target, path, owner and test command)")
        grouped = defaultdict(list)
        for s in p["services"]:
            grouped[s["module_group"]].append(s)
        for group, members in grouped.items():
            roles = Counter(s["kind"] for s in members)
            owners = {s["registered"].get("owner") or s.get("owner") or "unassigned" for s in members}
            out.append(f"  {group} ({len(members)}) {dict(roles)} — {', '.join(sorted(owners))}")
        out += [f"  {s['name']} gap: {s['gap']}" for s in p["services"] if s.get("gap")]
    else:
        out.append(f"{'target':<22} {'path':<34} {'language':<11} {'build':<8} {'source':<20} tests")
        for s in p["services"]:
            out.append(f"{s['name']:<22} {s['path']:<34} {str(s['language']):<11} {str(s['build']):<8} "
                       f"{str(s.get('package') or '.'):<20} {s.get('test_command', '(pytest default)' if s['language'] == 'python' and not s.get('gap') else '-')}"
                       + f"   [{s['kind']}, group {s['module_group']}]")
            if s.get("gap"):
                out.append(f"{'':<22} gap: {s['gap']}")
    if p["common"]:
        users = p["common"]["used_by"]
        detail = f"{len(users)} targets" if compact else ", ".join(users) or "-"
        out.append(f"shared library: {p['common']['path']} (source {p['common']['package'] or '.'}, used by {detail})")
    for t in p["test_cases"]:
        out.append(f"QA test cases: {t['path']} ({t['format']}, {t['files']} files)")
    if p["business_rules"]:
        out.append(f"business rules: {', '.join(p['business_rules'])} (ids {p['business_rule_id_pattern']})")
    if p["unassigned_source"]:
        out.append(f"source outside any build unit (not graphed): {p['unassigned_source']}")
        if p.get("unassigned_folders"):
            out.append("review source folders: " + ", ".join(list(p["unassigned_folders"])[:10]))
    if compact:
        return "\n".join(out)
    owned, unowned = [], []
    for s in p["services"]:
        kept = s.get("registered") or {}
        if kept.get("description"):
            out.append(f"description of {s['name']} (config/services.yaml, kept): {kept['description']}")
        else:
            out.append(f"description of {s['name']} (from {s['description_source']}): {s['description']}")
        if kept.get("owner"):
            owned.append(f"{s['name']} = {kept['owner']} (config/services.yaml, kept)")
        elif s.get("owner"):
            owned.append(f"{s['name']} = {s['owner']} (CODEOWNERS)")
        else:
            unowned.append(s["name"])
    if owned:
        out.append(f"owner: {', '.join(owned)}")
    if unowned:
        out.append(f"no owner found for: {', '.join(unowned)} (strict release checks require a named owner)")
    if not p["services"]:
        out.append("no services found: describe the layout by hand in config/services.yaml (docs: LAYOUT-RECIPES.md)")
    return "\n".join(out)


def write(root: Path, p: dict, force: bool = False) -> list[str]:
    written = []
    reg = root / "config" / "services.yaml"
    existing = reg.read_text(encoding="utf-8") if reg.exists() else ""
    # A populated inline, anchored or custom YAML mapping is never an empty scaffold.
    content = [line for line in existing.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    empty = not content or (any(re.fullmatch(r"services:\s*(?:\{\})?\s*(?:#.*)?", line) for line in content)
                            and all(line.startswith(("services:", "host:")) for line in content))
    if p["services"] and (force or empty):
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text(services_yaml(p), encoding="utf-8")
        written.append("config/services.yaml")
    elif existing:
        filled = fill_placeholders(existing, p)
        if filled != existing:
            reg.write_text(filled, encoding="utf-8")
            written.append("config/services.yaml (descriptions and owners that were TBD or empty)")
    cfg = root / ".claude" / "config.yaml"
    if (empty or force) and cfg.exists() and "brownfield:" in _read(cfg):
        text = cfg.read_text(encoding="utf-8")
        new = patch_config(text, p)
        if new != text:
            cfg.write_text(new, encoding="utf-8")
            written.append(".claude/config.yaml (brownfield layout, business rules, test cases)")
    return written


def resolve_registry(document):
    """Defaults provide context only. Authorization, layout and suites remain layer-specific."""
    rows = document.get("services") or {}
    groups = document.get("module_defaults", {})
    if not isinstance(groups, dict) or not isinstance(rows, dict):
        raise ValueError("expected service and module mappings")
    for group, default in groups.items():
        if (not isinstance(group, str) or not isinstance(default, dict) or set(default) - {"description","conventions"}
                or not isinstance(default.get("description", ""), str)):
            raise ValueError("module defaults may only describe a module or its conventions")
    resolved = {}
    for name, row in rows.items():
        if not isinstance(row, dict):
            resolved[name] = row
            continue
        defaults = groups.get(row.get("module_group"), {})
        merged = {**defaults, **row}
        if defaults.get("description"):
            if not isinstance(row.get("description", ""), str):
                raise ValueError("expected a layer description")
            merged["description"] = (defaults["description"] + " " + row.get("description", "")).strip()
        resolved[name] = merged
    return resolved


def check_registry(root: Path, p: dict) -> None:
    """Resolve the installed YAML, including anchors, without writing or running project commands."""
    import yaml

    def issue(kind, path, target=""):
        p["findings"].append({"issue": kind, "path": str(path), "target": target, "blocking": True})

    class RegistryLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            # Check literal duplicate keys before YAML merge keys are flattened.
            keys = [key.value for key, _ in node.value if key.tag != "tag:yaml.org,2002:merge"]
            for key, count in Counter(keys).items():
                if count > 1:
                    issue("duplicate-key", key)
            return super().construct_mapping(node, deep)

    def load(path):
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=RegistryLoader) or {}
        if not isinstance(data, dict):
            raise ValueError("expected a mapping")
        return data

    config = root / ".claude/config.yaml"
    try:
        document = load(root / "config/services.yaml")
        rows = resolve_registry(document)
        exclusions = document.get("reviewed_exclusions", {})
        if not isinstance(exclusions, dict):
            raise ValueError("reviewed_exclusions must be a mapping")
        settings = load(config) if config.exists() else {}
        layout = ((settings.get("brownfield") or {}).get("layout") or {})
        if not isinstance(rows, dict) or not isinstance(layout, dict):
            raise ValueError("invalid services or layout")
    except (ValueError, OSError, yaml.YAMLError, AttributeError, TypeError):
        issue("missing-or-invalid-registry", "config/services.yaml or .claude/config.yaml")
        return
    if not rows:
        issue("empty-registry", "config/services.yaml")
    paths = {}
    known = {s["path"]: s for s in p["services"]}
    p["id_review"] = []
    p["module_review"] = {}
    if p["common"]:
        known[p["common"]["path"]] = p["common"]
    targets = list(rows.items())
    if layout.get("common_root"):
        targets.append(("common", {"path": layout["common_root"], "package": layout.get("common_package")}))
    for name, row in targets:
        if (name in ("common", "overall") and name in rows) or not isinstance(name, str) or not isinstance(row, dict) or not all(
                isinstance(row.get(k), (str, type(None))) for k in ("path", "package", "deployment", "module_group")):
            issue("invalid-target", name)
            continue
        path = row.get("path") or f"{layout.get('services_root', 'services')}/{name}"
        base = (root / path).resolve()
        source = (base / (row.get("package") or ".")).resolve()
        if not base.is_relative_to(root) or not source.is_relative_to(base):
            issue("outside-root", path, name)
            continue
        rel = base.relative_to(root).as_posix()
        if rel in paths:
            issue("duplicate-path", rel, name)
        paths[rel] = name
        if row.get("boundary_review_required", False) is not False:
            issue("unreviewed-boundary", rel, name)
        if not base.is_dir() or not source.is_dir():
            issue("missing-path", source.relative_to(root).as_posix(), name)
            continue
        # Discovered targets already have product code. Validate custom roots and package overrides too.
        if rel not in known or row.get("package") != known[rel].get("package"):
            if not any(_source(f) and not _is_test_path(f.relative_to(base).as_posix()) for f in walk(source)):
                issue("no-supported-source", rel, name)
        if rel in known and "name" in known[rel]:
            entry = known[rel]
            proposed = entry["name"]
            if proposed != name:
                p["id_review"].append({"path":rel, "installed":name, "proposed":proposed,
                                       "collision":proposed in rows, "action":"preserve installed ID"})
            group = row.get("module_group") or entry.get("module_group") or name
            p["module_review"].setdefault(group, []).append({"target":name,"path":rel,
                "description":row.get("description"), "owner":row.get("owner"), "suite":bool(row.get("test_command"))})
            entry["name"] = name
            entry["registered"] = {k: row[k] for k in ("description", "owner") if row.get(k)}
            for key in ("deployment", "module_group"):
                if row.get(key):
                    entry[key] = row[key]
    # Resolve custom roots (including inline YAML) before reporting unowned source.
    unowned = {path for path in p.get("unassigned_folders", {})
               if not any(Path(path).is_relative_to(r) for r in paths)}
    # Only an unregistered, discovered boundary can be excluded. Never waive a
    # required target, common root, duplicate key or missing module.
    accepted = {}
    for path, review in exclusions.items():
        if (not isinstance(path, str) or path in ("", ".") or (path not in known and path not in unowned) or path in paths
                or (p["common"] and path == p["common"]["path"])
                or not isinstance(review, dict) or not all(
                    isinstance(review.get(k), str) and review[k].strip().lower() not in ("", "tbd", "unknown")
                    for k in ("owner", "reason"))):
            issue("invalid-exclusion", path)
            continue
        try:
            expiry = date.fromisoformat(str(review.get("expires")))
        except ValueError:
            issue("invalid-exclusion", path)
            continue
        if expiry < date.today():
            issue("expired-exclusion", path)
            continue
        accepted[path] = {"owner": review["owner"], "reason": review["reason"], "expires": expiry.isoformat()}
    for path in sorted((known.keys() - paths.keys()) | unowned):
        if path == "." and known.get(path, {}).get("build") is None and paths and path not in unowned:
            continue  # a fallback root may be partitioned into custom targets
        if path in accepted:
            p["findings"].append({"issue": "reviewed-exclusion", "path": path, "blocking": False,
                                  **accepted[path]})
        else:
            issue("unassigned-source" if path in unowned else "unregistered", path)
    p["inventory"] = inventory(p["services"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", nargs="?", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--write", action="store_true", help="write config/services.yaml + the brownfield layout")
    parser.add_argument("--force", action="store_true", help="replace a service registry that already has services")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--check", action="store_true", help="check the installed registry read-only; exit 2 on drift")
    parser.add_argument("--git-inventory", action="store_true", help="read-only Git roots and generated file inventory as JSON")
    args = parser.parse_args(argv)
    if args.git_inventory:
        if args.write or args.force or args.check:
            parser.error("--git-inventory is a separate read-only preview")
        import git_inventory
        try:
            print(json.dumps(git_inventory.roots(Path(args.path).resolve()), indent=2))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    if args.check and (args.write or args.force):
        parser.error("--check is read-only")
    root = Path(args.path).resolve()
    p = plan(root)
    if args.check:
        try:
            check_registry(root, p)
        except ImportError:
            parser.error("--check needs the installed kit's PyYAML dependency")
    if args.json:
        print(json.dumps(p, indent=2, default=str))
    else:
        print(report(p))
    if args.write:
        done = write(root, p, args.force)
        print("\nwritten: " + (", ".join(done) or "nothing (registry already has services: --force replaces it)"))
    return 2 if args.check and any(f.get("blocking") for f in p["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
