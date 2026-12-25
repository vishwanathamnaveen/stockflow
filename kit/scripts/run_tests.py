"""Run each service's tests in its own process and write quality evidence.

    python scripts/run_tests.py                  # all suites
    python scripts/run_tests.py orders billing

Per service (config/services.yaml):

    orders:
      test_command: "mvn -q -B test jacoco:report"     # any shell command, run from the service folder, or from
      test_cwd: ".."                                   # `test_cwd` (relative to it: e.g. a multi-module root)
      coverage: {format: jacoco, path: target/site/jacoco/jacoco.xml}   # report path relative to the service folder
      junit: "target/surefire-reports/*.xml"           # required for external commands

Without `test_command`, a Python service runs `pytest tests --cov=<package> --cov-context=test` (per-test coverage);
any other service is skipped with a suggested command, never a guessed one.

Outputs (inputs for the quality/test graph):
  var/quality/<suite>-junit.xml     test results (when the runner writes JUnit XML)
  var/quality/<suite>-coverage.json line coverage, per test where the format records it
"""
from __future__ import annotations

import glob
import json
import os
import xml.etree.ElementTree as ET
import subprocess
import sys
from pathlib import Path

from _paths import COMMON, ROOT, common_package, has_common, registry, service_dir

sys.path.insert(0, str(ROOT / "tools" / "context"))
import coverage_formats  # noqa: E402
from common import LOCAL_STATE, language_of, service_excludes, source_files, test_revision, write_atomic, file_digest  # noqa: E402

QUALITY = ROOT / "var" / "quality"

SUGGESTIONS = [   # (marker file, suggested test_command, coverage format, report path)
    ("pom.xml", "mvn -q -B test jacoco:report", "jacoco", "target/site/jacoco/jacoco.xml"),
    ("build.gradle", "./gradlew test jacocoTestReport", "jacoco", "build/reports/jacoco/test/jacocoTestReport.xml"),
    ("build.gradle.kts", "./gradlew test jacocoTestReport", "jacoco", "build/reports/jacoco/test/jacocoTestReport.xml"),
    ("package.json", "npx jest --coverage --coverageReporters=lcov", "lcov", "coverage/lcov.info"),
    ("go.mod", "go test ./... -coverprofile=cover.out", "go", "cover.out"),
    ("*.csproj", 'dotnet test --collect:"XPlat Code Coverage" --results-directory TestResults', "cobertura",
     "TestResults/*/coverage.cobertura.xml"),
    ("*.sln", 'dotnet test --collect:"XPlat Code Coverage" --results-directory TestResults', "cobertura",
     "TestResults/*/coverage.cobertura.xml"),
    ("Gemfile", "bundle exec rspec  # with simplecov-lcov", "lcov", "coverage/lcov/*.lcov"),
    ("composer.json", "vendor/bin/phpunit --coverage-cobertura=coverage.xml", "cobertura", "coverage.xml"),
    ("Cargo.toml", "cargo llvm-cov --lcov --output-path lcov.info", "lcov", "lcov.info"),
]


def suites() -> dict[str, dict]:
    found = {"common": {"dir": COMMON, "package": common_package(), "cfg": {}}} if has_common() else {}
    for name, cfg in registry().items():
        found[name] = {"dir": service_dir(name), "package": cfg.get("package"), "cfg": cfg}
    return found


def is_python(name: str, directory: Path) -> bool:
    files = source_files(directory, exclude=service_excludes(name))
    return bool(files) and all(language_of(p) == "python" for p in files)


def suggestion(directory: Path) -> str:
    for marker, cmd, fmt, path in SUGGESTIONS:
        if list(directory.glob(marker)):
            return f'test_command: "{cmd}"  coverage: {{format: {fmt}, path: {path}}}'
    return "test_command: <your test command>  coverage: {format: <jacoco|cobertura|lcov|go|istanbul>, path: <report>}"


def run_pytest(name: str, directory: Path, package: str | None) -> bool:
    env = os.environ.copy()
    # the package's parent: the service folder, or e.g. <service>/src for `package: src/<pkg>`
    package = package or "."
    import_root = str((directory / package).parent)
    paths = [str(COMMON)] if has_common() else []
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths + [import_root, str(directory)]))
    env["COVERAGE_FILE"] = str(QUALITY / f".coverage-{name}")
    cmd = [
        sys.executable, "-m", "pytest", "tests", "-q",
        f"--rootdir={ROOT}", f"-c={ROOT / 'tools/context/pytest.ini'}",
        f"--cov={package}", f"--cov-config={ROOT / 'tools/context/.coveragerc'}", "--cov-context=test",
        f"--cov-report=json:{QUALITY / f'{name}-coverage.json'}", "--cov-report=term:skip-covered",
        f"--junitxml={QUALITY / f'{name}-junit.xml'}",
    ]
    return subprocess.call(cmd, cwd=directory, env=env) == 0


def report_files(directory: Path, pattern: str | None) -> dict:
    """Snapshot before launch so even a very recent unchanged report is excluded."""
    if not pattern:
        return {}
    reports = {}
    for name in sorted(glob.glob(str(directory / pattern), recursive=True)):
        path = Path(name)
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(ROOT):
            st = path.stat()
            reports[path] = (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
    return reports


def junit_result(paths: list[Path], destination: Path | None = None) -> bool:
    merged = ET.Element("testsuites")
    executed = 0
    for path in paths:
        root = ET.parse(path).getroot()
        if root.tag not in ("testsuite", "testsuites"):
            return False
        for suite in root.iter():
            if suite.tag in ("testsuite", "testsuites") and any(int(suite.get(k, 0)) for k in ("errors", "failures")):
                return False
            if suite.tag in ("failure", "error"):
                return False
            if suite.tag == "testcase" and suite.find("skipped") is None and suite.get("status") not in ("notrun", "disabled", "skipped"):
                executed += 1
        merged.extend(list(root) if root.tag == "testsuites" else [root])
    if executed and destination:
        ET.ElementTree(merged).write(destination, encoding="utf-8", xml_declaration=True)
    return executed > 0


def shell_command(command: str, windows: bool | None = None) -> str:
    """config/services.yaml holds one portable command (`./gradlew test`, `vendor/bin/phpunit ...`). cmd.exe does
    not run a program written as `./name` or `dir/name`: on Windows the leading program path is rewritten
    (`./gradlew` -> `.\\gradlew`, which finds gradlew.bat in the working folder even when
    NoDefaultCurrentDirectoryInExePath stops cmd.exe searching it for a bare name; `vendor/bin/phpunit` ->
    `vendor\\bin\\phpunit`). The arguments are left alone."""
    windows = os.name == "nt" if windows is None else windows
    if not windows:
        return command
    program, sep, rest = command.strip().partition(" ")
    if program.startswith("./"):
        return ".\\" + program[2:].replace("/", "\\") + sep + rest
    if "/" in program and not program.startswith(("/", '"')) and "://" not in program:
        program = program.replace("/", "\\")
    return program + sep + rest


def run_command(name: str, directory: Path, cfg: dict) -> bool:
    cwd = directory / cfg["test_cwd"] if cfg.get("test_cwd") else directory
    cov = cfg.get("coverage") or {}
    junit = cfg.get("junit")
    if not junit:
        print("  missing junit pattern. Configure an XML reporter for this command.")
        return False
    old_tests = report_files(directory, junit)
    old_cov = report_files(directory, cov.get("path"))
    if not cwd.resolve().is_relative_to(ROOT):
        raise ValueError("test working directory outside checkout")
    if subprocess.call(shell_command(cfg["test_command"]), cwd=cwd, shell=True):
        return False
    fresh_tests = [p for p, stamp in report_files(directory, junit).items() if old_tests.get(p) != stamp]
    if not junit_result(fresh_tests, QUALITY / f"{name}-junit.xml"):
        print("  need fresh JUnit evidence with an executed test and no failures. Check test_command and junit.")
        return False
    if cov:
        if not cov.get("format") or not cov.get("path"):
            raise ValueError("coverage requires both format and path")
        reports = report_files(directory, cov["path"])
        fresh = sorted((p for p in reports if reports[p] != old_cov.get(p)), key=lambda p: reports[p])
        if not fresh:
            # a report left by an earlier run is not evidence for this code: the old file is kept out
            print(f"  no coverage report written by this run at {cov['path']} (format {cov['format']})"
                  + (" - an older one exists and was ignored" if reports else "") + "; coverage not updated")
            (QUALITY / f"{name}-coverage.json").unlink(missing_ok=True)
            return False
        reports = fresh
        data = coverage_formats.convert(cov["format"], Path(reports[-1]), directory,
                                        source_files(directory, exclude=service_excludes(name)))
        if not data["files"]:
            print("  no source files matched the coverage report")
            return False
        (QUALITY / f"{name}-coverage.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
        print(f"  coverage: {data['meta']['files']} files ({cov['format']}, per-test={data['meta']['per_test']})"
              + (f"; unmatched report paths: {data['meta']['unmatched'][:3]}" if data["meta"].get("unmatched") else ""))
    return True


def main(argv: list[str]) -> int:
    selected = suites()
    if argv:
        unknown = [a for a in argv if a not in selected]
        if unknown:
            print(f"unknown suite(s): {', '.join(unknown)}. Known: {', '.join(selected) or 'none'} "
                  "(config/services.yaml)", file=sys.stderr)
            return 2
        selected = {k: v for k, v in selected.items() if k in argv}
    if not selected:
        print("no suites: config/services.yaml lists no services", file=sys.stderr)
        return 2
    if QUALITY.resolve() != QUALITY or LOCAL_STATE.resolve() != LOCAL_STATE:
        print("Refusing linked test evidence directories", file=sys.stderr)
        return 2
    QUALITY.mkdir(parents=True, exist_ok=True)
    revision = test_revision()
    results = {}
    summary = LOCAL_STATE / "test-results.json"
    summary.unlink(missing_ok=True)
    failed, skipped = [], []
    for name, suite in selected.items():
        directory, cfg = Path(suite["dir"]), suite["cfg"]
        print(f"\n=== {name} ===", flush=True)
        if not name or "/" in name or chr(92) in name or not directory.resolve().is_relative_to(ROOT):
            print("  invalid suite name or directory")
            results[name] = {"status": "invalid"}
            failed.append(name)
            continue
        junit = QUALITY / f"{name}-junit.xml"
        cov = QUALITY / f"{name}-coverage.json"
        junit.unlink(missing_ok=True)
        cov.unlink(missing_ok=True)
        try:
            if cfg.get("test_command"):
                ok = run_command(name, directory, cfg)
            elif is_python(name, directory) or any((directory / "tests").rglob("*.py")):
                ok = run_pytest(name, directory, suite["package"]) and junit_result([junit]) and cov.is_file()
            else:
                print(f"  skipped: no test_command for {name}. Suggested: {suggestion(directory)}")
                skipped.append(name)
                results[name] = {"status": "skipped"}
                continue
        except (OSError, ValueError, ET.ParseError, KeyError) as exc:
            print(f"  invalid test run or report: {exc}")
            ok = False
        if not ok:
            failed.append(name)
            cov.unlink(missing_ok=True)
        results[name] = {"status": "passed" if ok else "failed",
                         "junit": file_digest(junit) if junit.is_file() else None,
                         "coverage": file_digest(cov) if cov.is_file() else None}
    unchanged = revision == test_revision()
    write_atomic(summary, json.dumps({"revision": revision, "unchanged": unchanged, "suites": results}, indent=2))
    if not unchanged:
        print("FAILED: test inputs changed during the run")
        return 1
    if skipped:
        print("\nSKIPPED (no test_command): " + ", ".join(skipped))
    ran = len(selected) - len(skipped)
    if failed:
        print("\nFAILED: " + ", ".join(failed))
        return 1
    if not ran:
        # nothing ran is not a pass: this output is quality evidence for a change
        print("\nNO TESTS RAN: every selected suite was skipped. Add test_command for them in config/services.yaml.")
        return 1
    if skipped:
        return 1
    print(f"\n{ran} suite(s) passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
