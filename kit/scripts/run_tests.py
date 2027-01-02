"""Run each service's tests in its own process and write quality evidence.

    python scripts/run_tests.py                  # all suites
    python scripts/run_tests.py orders billing
    python scripts/run_tests.py --task CR-1          # affected suites for development
    python scripts/run_tests.py --task CR-1 --verification  # read-only verification and review status
    python scripts/run_tests.py --preflight          # inspect commands and report settings, run nothing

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

import argparse
import glob
import json
import os
import re
import xml.etree.ElementTree as ET
import subprocess
import threading
import uuid
import sys
from pathlib import Path

from _paths import COMMON, ROOT, common_package, has_common, registry, service_dir

sys.path.insert(0, str(ROOT / "tools" / "context"))
import coverage_formats  # noqa: E402
from common import (LOCAL_STATE, file_digest, inspection, is_test_path, language_of, load_json, rel,  # noqa: E402
                    service_excludes, shared_suite, source_files, test_revision, write_atomic)
from suite_policy import comparison, task_suites  # noqa: E402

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
    found = {"common": {"dir": COMMON, "package": common_package(), "cfg": shared_suite()}} if has_common() else {}
    for name, cfg in registry().items():
        found[name] = {"dir": service_dir(name), "package": cfg.get("package"), "cfg": cfg}
    return found


def valid_pattern(directory, pattern):
    """Resolve before globbing. A report may live in a sibling module under the same checkout."""
    return (isinstance(pattern, str) and bool(pattern.strip()) and not Path(pattern).is_absolute()
            and (directory / pattern).resolve().is_relative_to(ROOT))


@inspection()
def preflight(selected):
    """Return configuration gaps without executing any commands or accepting old reports."""
    report = {}
    for name, suite in selected.items():
        directory, cfg = suite["dir"], suite["cfg"]
        gaps = []
        if str(cfg.get("owner") or "").strip().upper() in ("", "TBD", "UNKNOWN"):
            gaps.append("missing owner")
        if not directory.is_dir() or not directory.resolve().is_relative_to(ROOT):
            report[name] = {"gaps": gaps + ["invalid suite directory"]}
            continue
        tests = [p for p in source_files(directory, exclude=service_excludes(name)) if is_test_path(rel(p))]
        if not tests:
            gaps.append("no local test source detected, verify aggregate or external suite")
        if cfg.get("test_command"):
            cwd = directory / (cfg.get("test_cwd") or ".")
            if not cwd.is_dir() or not cwd.resolve().is_relative_to(ROOT):
                gaps.append("invalid test working directory")
            if not valid_pattern(directory, cfg.get("junit")):
                gaps.append("missing or invalid junit")
            cov = cfg.get("coverage") or {}
            if (not isinstance(cov, dict) or cov.get("format") not in coverage_formats.FORMATS
                    or not valid_pattern(directory, cov.get("path"))):
                gaps.append("missing or invalid coverage")
        elif not (is_python(name, directory) or any((directory / "tests").rglob("*.py"))):
            gaps.append("missing test_command")
        report[name] = {"local_test_sources": len(tests), "gaps": gaps}
    return report


def is_python(name: str, directory: Path) -> bool:
    files = source_files(directory, exclude=service_excludes(name))
    return bool(files) and all(language_of(p) == "python" for p in files)


def suggestion(directory: Path) -> str:
    for marker, cmd, fmt, path in SUGGESTIONS:
        if list(directory.glob(marker)):
            return f'test_command: "{cmd}"  coverage: {{format: {fmt}, path: {path}}}'
    return "test_command: <your test command>  coverage: {format: <jacoco|cobertura|lcov|go|istanbul>, path: <report>}"


def _execute(command, detail, **kwargs):
    """Stream diagnostics without persisting command output, secrets or arguments in the receipt."""
    read, write = os.pipe()
    tail = bytearray()

    def stream():
        with os.fdopen(read, "rb", buffering=0) as incoming:
            while block := incoming.read(8192):
                tail.extend(block)
                del tail[:-65536]
                print(block.decode("utf-8", errors="replace"), end="", flush=True)

    worker = threading.Thread(target=stream, daemon=True)
    worker.start()
    try:
        code = subprocess.call(command, stdout=write, stderr=subprocess.STDOUT, **kwargs)
    finally:
        os.close(write)
        worker.join(timeout=2)
    detail["exit_code"] = code
    if code:
        text = tail.decode("utf-8", errors="replace").lower()
        if code in (126, 127, 9009) or re.search(
                r"(?:command not found|is not recognized as an internal|: not found|no such file or directory)", text):
            detail.update(verification="environment_blocked", reason="check command, executable permissions and test_cwd")
        elif re.search(r"certificate (?:verify|verification|validation)|certificate_verify_failed|"
                       r"unable to find valid certification path|self.signed certificate|"
                       r"proxy (?:authentication|error)|unknown host|could not resolve host|"
                       r"network is unreachable|connection refused|tls handshake|unable to get local issuer", text):
            detail.update(verification="environment_blocked", reason="check connectivity, proxy and trusted certificates")
        elif re.search(r"no tests (?:ran|found|collected)|collected 0 items", text):
            detail.update(verification="no_tests", reason="check test selection and discovery")
        else:
            detail.update(verification="build_failure", reason="command failed before a passing report, inspect build output")
    return code


def run_pytest(name: str, directory: Path, package: str | None, detail=None) -> bool:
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
    detail = {} if detail is None else detail
    code = _execute(cmd, detail, cwd=directory, env=env)
    path = QUALITY / f"{name}-junit.xml"
    ok = junit_result([path] if path.is_file() else [], detail=detail)
    return not code and ok


def report_files(directory: Path, pattern: str | None) -> dict:
    """Snapshot before launch so even a very recent unchanged report is excluded."""
    if not pattern:
        return {}
    if not valid_pattern(directory, pattern):
        raise ValueError("report glob must be relative and within the checkout")
    reports = {}
    # Only the configured report pattern is a glob. A folder such as "service [A]" is literal.
    for name in sorted(glob.glob(pattern, root_dir=directory, recursive=True)):
        path = directory / name
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(ROOT):
            st = path.stat()
            reports[path] = (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
    return reports


def junit_result(paths: list[Path], destination: Path | None = None, detail=None) -> bool:
    detail = {} if detail is None else detail
    detail["fresh_reports"] = len(paths)
    errors = failures = False
    merged = ET.Element("testsuites")
    executed = 0
    for path in paths:
        root = ET.parse(path).getroot()
        if root.tag not in ("testsuite", "testsuites"):
            detail.update(verification="invalid", reason="unexpected JUnit root element")
            return False
        for suite in root.iter():
            if suite.tag in ("testsuite", "testsuites"):
                errors |= bool(int(suite.get("errors", 0)))
                failures |= bool(int(suite.get("failures", 0)))
            errors |= suite.tag == "error"
            failures |= suite.tag == "failure"
            if suite.tag == "testcase" and suite.find("skipped") is None and suite.get("status") not in ("notrun", "disabled", "skipped"):
                executed += 1
        merged.extend(list(root) if root.tag == "testsuites" else [root])
    detail["tests_executed"] = executed
    # Retain failed test evidence for managed repair, never as a passing run.
    if executed and destination:
        ET.ElementTree(merged).write(destination, encoding="utf-8", xml_declaration=True)
    if errors or failures:
        if detail.get("verification") not in ("environment_blocked", "no_tests"):
            if errors:
                detail.update(verification="failed", reason="JUnit errors require investigation")
            else:
                detail.update(verification="assertion_failure", reason="fresh JUnit contains test failures")
        return False
    if not executed and not detail.get("exit_code"):
        detail.update(verification="no_tests", reason="no executed tests in fresh JUnit evidence")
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
    match = re.match(r'\s*(?:"([^"]+)"|([^\s"&|<>]+))', command)
    if not match:
        return command
    start, end = match.span(1 if match[1] else 2)
    program = command[start:end]
    if program.startswith("/") or "://" in program:
        return command
    return command[:start] + program.replace("/", "\\") + command[end:]


def run_command(name: str, directory: Path, cfg: dict, detail=None) -> bool:
    detail = {} if detail is None else detail
    cwd = directory / cfg["test_cwd"] if cfg.get("test_cwd") else directory
    cov = cfg.get("coverage") or {}
    junit = cfg.get("junit")
    if not junit:
        print("  missing junit pattern. Configure an XML reporter for this command.")
        return False
    if not isinstance(cov, dict):
        raise ValueError("coverage must be a mapping")
    old_tests = report_files(directory, junit)
    old_cov = report_files(directory, cov.get("path"))
    if not cwd.resolve().is_relative_to(ROOT):
        raise ValueError("test working directory outside checkout")
    if not cwd.is_dir():
        detail.update(verification="environment_blocked", reason="test_cwd does not exist")
        return False
    code = _execute(shell_command(cfg["test_command"]), detail, cwd=cwd, shell=True)
    fresh_tests = [p for p, stamp in report_files(directory, junit).items() if old_tests.get(p) != stamp]
    passed = junit_result(fresh_tests, QUALITY / f"{name}-junit.xml", detail)
    if not fresh_tests and old_tests and not code:
        detail.update(verification="stale", reason="JUnit report predates this run")
    if code or not passed:
        print("  need fresh JUnit evidence with an executed test and no failures. Check test_command and junit.")
        return False
    if not cov:
        print("  the test command produced JUnit, but coverage is unconfigured. Suite evidence is incomplete.")
        return False
    if not cov.get("format") or not cov.get("path"):
        raise ValueError("coverage requires both format and path")
    reports = report_files(directory, cov["path"])
    fresh = sorted((p for p in reports if reports[p] != old_cov.get(p)), key=lambda p: reports[p])
    if not fresh:
        detail.update(verification="stale" if reports else "missing", reason="need fresh coverage from this run")
        # a report left by an earlier run is not evidence for this code: the old file is kept out
        print(f"  no coverage report written by this run at {cov['path']} (format {cov['format']})"
              + (" - an older one exists and was ignored" if reports else "") + "; coverage not updated")
        (QUALITY / f"{name}-coverage.json").unlink(missing_ok=True)
        return False
    data = coverage_formats.convert(cov["format"], fresh[-1], directory,
                                    source_files(directory, exclude=service_excludes(name)))
    if not data["files"]:
        print("  no source files matched the coverage report")
        return False
    (QUALITY / f"{name}-coverage.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"  coverage: {data['meta']['files']} files ({cov['format']}, per-test={data['meta']['per_test']})"
          + (f"; unmatched report paths: {data['meta']['unmatched'][:3]}" if data["meta"].get("unmatched") else ""))
    return True


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--task")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verification", action="store_true", help="check current task evidence, never run tests")
    mode.add_argument("--request-deferral", action="store_true", help="prepare unsigned review request for a blocked task")
    for field in ("owner", "reason", "expires", "rerun"):
        parser.add_argument("--" + field, help="required for --request-deferral")
    parser.add_argument("names", nargs="*")
    args = parser.parse_args(argv)
    fields = {k: getattr(args, k) for k in ("owner", "reason", "expires", "rerun")}
    if any(fields.values()) and not args.request_deferral:
        parser.error("deferral fields require --request-deferral")
    if args.verification or args.request_deferral:
        if not args.task or args.preflight or args.names:
            parser.error("verification requires --task only")
        if args.request_deferral and not all(fields.values()):
            parser.error("provide --owner, --reason, --expires with time zone, and --rerun")
        from verification import task_verification
        result = task_verification(args.task, fields if args.request_deferral else None)
        print(json.dumps(result, indent=2))
        return 0 if not args.request_deferral and result["verification"] == "passed" else 2
    selected = suites()
    argv = args.names
    if args.task is not None:
        if args.names:
            parser.error("a task selects its own suites")
        try:
            argv = task_suites(args.task)
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            parser.error(str(exc))
        if not argv:
            parser.error("task has no required suites")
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
    if args.preflight:
        report = preflight(selected)
        print(json.dumps(report, indent=2))
        return 2 if any(row["gaps"] for row in report.values()) else 0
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
            results[name] = {"status": "invalid", "verification": "invalid", "exit_code": None}
            failed.append(name)
            continue
        junit = QUALITY / f"{name}-junit.xml"
        cov = QUALITY / f"{name}-coverage.json"
        junit.unlink(missing_ok=True)
        cov.unlink(missing_ok=True)
        detail = {"exit_code": None}
        try:
            if cfg.get("test_command"):
                ok = run_command(name, directory, cfg, detail)
            elif is_python(name, directory) or any((directory / "tests").rglob("*.py")):
                ok = (run_pytest(name, directory, suite["package"], detail)
                      and cov.is_file() and bool(load_json(cov).get("files")))
            else:
                print(f"  skipped: no test_command for {name}. Suggested: {suggestion(directory)}")
                skipped.append(name)
                results[name] = {"status": "skipped", "verification": "no_tests", "exit_code": None,
                                 "reason": "configure a test command for this suite"}
                continue
        except (OSError, ValueError, ET.ParseError, KeyError) as exc:
            if isinstance(exc, (FileNotFoundError, PermissionError)):
                detail.update(verification="environment_blocked", reason="check test command, path and permissions")
            print(f"  invalid test run or report: {exc}")
            ok = False
        if not ok:
            detail.setdefault("verification", "invalid")
            detail.setdefault("reason", "check command, JUnit and coverage settings")
            print(f"  {detail['verification']}: {detail['reason']}")
            failed.append(name)
            cov.unlink(missing_ok=True)
        else:
            detail["verification"] = "passed"
        results[name] = {**detail, "status": "passed" if ok else "failed",
                         "junit": file_digest(junit) if junit.is_file() else None,
                         "coverage": file_digest(cov) if cov.is_file() else None}
    unchanged = revision == test_revision()
    record = {"revision": revision, "unchanged": unchanged, "suites": results,
              "attempt": uuid.uuid4().hex, "task": args.task}
    full_run = LOCAL_STATE / "last-full-suite.json"
    try:
        previous = load_json(full_run) if full_run.resolve() == full_run and full_run.is_file() else {}
        record["comparison"] = comparison(previous, record)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        record["comparison"] = {"baseline": "unavailable"}
    if unchanged and args.task is None and set(selected) == set(suites()):
        write_atomic(full_run, json.dumps(record, indent=2))
    write_atomic(summary, json.dumps(record, indent=2))
    if record["comparison"]["baseline"] != "unavailable":
        print("Compared with previous full run", json.dumps(record["comparison"]))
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
