"""Install the brownfield starter kit into an existing repository.

    python install.py <application-folder>          # dry run: the discovered layout + what would be copied
    python install.py <target-repo> --apply         # do it
    python install.py <target-repo> --apply --upgrade   # also overwrite kit-owned files (tools, scripts, kit .claude
                                                        # files) that differ from this kit version

Never overwrites a file the target already has, except kit-owned files with --upgrade. Files that need a human merge
(an existing .claude/config.yaml, a different CLAUDE.md) are reported, not touched. Standard library only: runs before
any `pip install`. Writes outside <target-repo> only for an explicit private backup. Does not run git.

Any language: the tools run on Python, the code they read can be Java, Kotlin, C#, TypeScript, JavaScript, Go, Ruby,
PHP, Rust, Scala, Swift, Groovy, C/C++ or Python. The installer reports the languages it finds; The kit keeps its Python test configuration and dependencies under tools/context/.

The target is just the application folder: a repository or not (git is optional), one service or a folder of
many (services, shared library, QA test cases side by side). The layout is discovered from build files and folders
(tools/context/discover.py) and used to draft new configuration files only, with each service's
description (build file, OpenAPI file, README) and owner (CODEOWNERS). After installing: scripts/setup_toolchain.py, then tools/context/refresh.py (docs/01-SETUP.md).
"""
from __future__ import annotations

import argparse
import filecmp
import hashlib
import json
import os
import tempfile
import re
import shutil
import sys
from datetime import date
from pathlib import Path

KIT_VERSION = "2.16.0-rc.4"
HERE = Path(__file__).resolve().parent
KIT = HERE / "kit"
SKIP = {"__pycache__", ".pytest_cache"}

# kit-owned: identical in every repo; --upgrade may overwrite them
OWNED = [
    (KIT / ".claude", ".claude"),
    (KIT / "tools", "tools"),                       # tools/context + tools/token-report.mjs
    (KIT / "scripts", "scripts"),
    (KIT / "reference-tests", "tools/context/reference-tests"),
    (HERE / "docs", "docs/context-engine/starter-kit"),
]
NEVER_OVERWRITE = {".claude/config.yaml", "config/services.yaml"}  # merge by hand after review
# kit-owned files earlier kit versions installed and this one no longer ships: --upgrade removes them, so an
# application never keeps a template or prompt the current commands do not use
RETIRED = [".claude/templates/change-plan-template.md"]
SCAFFOLD = KIT / "scaffold"
sys.path.insert(0, str(KIT / "tools" / "context"))
import conventions  # noqa: E402  (standard library only, like this installer)
import discover  # noqa: E402
SCAFFOLD_SPECIAL = {"gitignore-snippet.txt", "requirements-context.txt", "constraints-context.txt",
                    "CLAUDE-brownfield-snippet.md", "claude-settings.json"}
PYTHON_ONLY = {"pytest.ini", ".coveragerc"}
CLAUDE_MARKER = "## Brownfield change path (starter kit)"
LANGUAGES = {".py": "python", ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".cs": "csharp", ".ts": "typescript",
             ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".go": "go",
             ".rb": "ruby", ".php": "php", ".rs": "rust", ".scala": "scala", ".swift": "swift", ".groovy": "groovy",
             ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp"}
NOT_SOURCE = {".git", ".venv", "venv", ".venv-context", "site-packages", "node_modules", "target", "build", "dist", "out", "bin", "obj", ".gradle",
              "vendor", "__pycache__", "graphify-out", ".idea", ".vs", "coverage", ".next"}
BUILD_MARKERS = {"pom.xml": "Maven", "build.gradle": "Gradle", "build.gradle.kts": "Gradle", "package.json": "npm",
                 "go.mod": "Go modules", "Cargo.toml": "Cargo", "composer.json": "Composer", "Gemfile": "Bundler",
                 "pyproject.toml": "Python project", "requirements.txt": "pip", "setup.py": "setuptools"}


def detect(target: Path) -> tuple[dict[str, int], list[str]]:
    """Source files per language (the kit's own files excluded) and build tools found at the top two levels."""
    counts: dict[str, int] = {}
    kit = {"tools/context", "tools/token-report.mjs", ".claude","scripts/_paths.py", "scripts/graphify_all.py", "scripts/run_tests.py",
           "scripts/intake-safety-scan.py", "scripts/setup_toolchain.py", "artifacts", "graphs", "var"}   # + what the engine writes (wiki JS)
    for path in target.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in LANGUAGES:
            continue
        r = path.relative_to(target)
        if NOT_SOURCE & set(r.parts) or any(r.as_posix() == k or r.as_posix().startswith(k + "/") for k in kit):
            continue
        lang = LANGUAGES[path.suffix.lower()]
        counts[lang] = counts.get(lang, 0) + 1
    builds = sorted({f"{tool} ({p.relative_to(target).as_posix()})" for marker, tool in BUILD_MARKERS.items()
                     for p in list(target.glob(marker)) + list(target.glob(f"*/{marker}"))})
    return dict(sorted(counts.items(), key=lambda kv: -kv[1])), builds


def coverage(languages: dict[str, int]) -> list[str]:
    """What the engine reads for each language found: symbols for all of them, framework facts (routes, events,
    tables, REST clients) only where a built-in convention preset exists."""
    lines = []
    for lang in languages:
        presets = [name for name, preset in conventions.PRESETS.items() if lang in (preset.get("languages") or [])]
        lines.append(f"  {lang:<11} " + (f"symbols + framework facts where a preset matches ({', '.join(presets)})" if presets else
                                      "symbols only: routes, events and tables need a preset in config/conventions.yaml"))
    return lines


def files_under(root: Path):
    # The install stamp must not depend on Windows' case-insensitive Path ordering.
    for path in sorted(root.rglob("*"), key=lambda p: p.parts):
        if path.is_file() and not SKIP & set(path.parts):
            yield path


def append_section(dst: Path, existing: str, section: str) -> None:
    """Append using the file's newline style, leaving the client's original bytes intact."""
    eol = "\r\n" if "\r\n" in existing else "\n"
    gap = "" if not existing or existing.endswith(eol * 2) else eol if existing.endswith(eol) else eol * 2
    with dst.open("ab") as out:
        out.write((gap + section.replace("\n", eol)).encode("utf-8"))


class Plan:
    def __init__(self, target: Path, apply: bool, upgrade: bool):
        self.target, self.apply, self.upgrade = target, apply, upgrade
        self.rows: list[tuple[str, str]] = []           # (action, path)

    def note(self, action: str, path: str) -> None:
        self.rows.append((action, path))

    def copy(self, src: Path, rel: str, owned: bool, *, draft: str | None = None) -> None:
        dst = self.target / rel
        if not dst.exists():
            self.note("draft" if draft is not None else "copy", rel)
        elif rel in NEVER_OVERWRITE:
            self.note("keep (yours)", rel)
            return
        elif filecmp.cmp(src, dst, shallow=False):
            return
        elif owned and self.upgrade:
            self.note("upgrade", rel)
            if self.apply:
                print(f"Replacing kit-owned file {rel}", flush=True)
        else:
            self.note("keep (differs)" if owned else "keep (exists)", rel)
            return
        if self.apply:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if rel in NEVER_OVERWRITE:
                # Exclusive creation also protects a config added during a direct install.
                with dst.open("xb") as out:
                    out.write(draft.encode("utf-8") if draft is not None else src.read_bytes())
            else:
                shutil.copy2(src, dst)

    def append_lines(self, rel: str, lines: list[str], header: str) -> None:
        """Append the lines the file does not already contain (exact match, ignoring surrounding spaces)."""
        dst = self.target / rel
        existing = dst.read_bytes().decode("utf-8") if dst.exists() else ""
        have = {l.strip() for l in existing.splitlines()}
        missing = [l for l in lines if l.strip() and not l.lstrip().startswith("#") and l.strip() not in have]
        if not missing:
            return
        self.note(f"append {len(missing)} line(s)" if dst.exists() else "create", rel)
        if self.apply:
            append_section(dst, existing, header + "\n" + "\n".join(missing) + "\n")


def install_requirements(plan: Plan) -> None:
    """Keep the application dependency resolver and native test defaults untouched."""
    plan.copy(SCAFFOLD / "requirements-context.txt", "tools/context/requirements.txt", owned=True)
    plan.copy(SCAFFOLD / "constraints-context.txt", "tools/context/constraints.txt", owned=True)
    for name in sorted(PYTHON_ONLY):
        plan.copy(SCAFFOLD / name, f"tools/context/{name}", owned=True)
    old = plan.target / "requirements.txt"
    if old.exists() and "# --- brownfield context engine (starter kit)" in old.read_text(encoding="utf-8", errors="replace"):
        plan.note("review legacy pins", "requirements.txt (preserved, compare with the pre-install version)")


def install_claude_md(plan: Plan) -> None:
    snippet = (SCAFFOLD / "CLAUDE-brownfield-snippet.md").read_text(encoding="utf-8")
    dst = plan.target / "CLAUDE.md"
    text = dst.read_bytes().decode("utf-8") if dst.exists() else ""
    # Only replace a standalone kit heading. A client may mention it in prose.
    marker = re.search(r"^\ufeff?(" + re.escape(CLAUDE_MARKER) + r")[ \t]*\r?$", text, re.MULTILINE)
    if marker:
        start = marker.start(1)
        following = re.search(r"^ {0,3}#{1,2}[ \t]", text[marker.end():], re.MULTILINE)
        end = marker.end() + following.start() if following else len(text)
        if text[start:end].replace("\r\n", "\n").strip() == snippet.strip():
            return
        if not plan.upgrade:
            plan.note("keep (differs)", "CLAUDE.md (brownfield section)")
            return
        plan.note("upgrade", "CLAUDE.md (brownfield section)")
        if plan.apply:
            eol = "\r\n" if "\r\n" in text else "\n"
            section = snippet.rstrip("\n").replace("\n", eol) + eol
            dst.write_bytes((text[:start] + section + (eol + text[end:] if end < len(text) else "")).encode("utf-8"))
        return
    plan.note("append section" if dst.exists() else "create", "CLAUDE.md")
    if plan.apply:
        append_section(dst, text, snippet if dst.exists() else "# CLAUDE.md\n\n" + snippet)


def valid_hook_groups(groups) -> bool:
    """Only merge into lists of hook objects. Preserve unfamiliar client formats for manual review."""
    return isinstance(groups, list) and all(
        isinstance(group, dict) and isinstance(group.get("hooks"), list)
        and all(isinstance(h, dict) and isinstance(h.get("command", ""), str) for h in group["hooks"])
        for group in groups)


def install_settings(plan: Plan) -> None:
    """Token dashboard + status line: merge the kit's Claude Code hooks into .claude/settings.json. Repo-specific
    (permissions, env, other hooks), so it is never replaced: only missing hook entries are added, and an existing
    statusLine is kept."""
    kit = json.loads((SCAFFOLD / "claude-settings.json").read_text(encoding="utf-8"))
    rel = ".claude/settings.json"
    dst = plan.target / rel
    if not shutil.which("node"):
        # both features run `node`: without it Claude Code would report a failing hook after every reply
        plan.note("skip (node not found)", rel + " status line + token dashboard: install Node.js, rerun install.py")
        return
    if not dst.exists():
        plan.copy(SCAFFOLD / "claude-settings.json", rel, owned=False)
        return
    try:
        current = json.loads(dst.read_text(encoding="utf-8"))
    except ValueError:
        plan.note("keep (not valid JSON: add the hooks by hand)", rel)
        return
    hooks = current.setdefault("hooks", {}) if isinstance(current, dict) else None
    if not isinstance(hooks, dict) or not all(valid_hook_groups(hooks.get(k, [])) for k in kit["hooks"]):
        plan.note("keep (unexpected settings: add the hooks by hand)", rel)
        return
    added = []
    for event, groups in kit["hooks"].items():
        have = {h.get("command") for g in hooks.get(event, []) for h in g.get("hooks", [])}
        for group in groups:
            if not {h["command"] for h in group["hooks"]} <= have:
                hooks.setdefault(event, []).append(group)
                added.append(event)
    if "statusLine" not in current:
        current["statusLine"] = kit["statusLine"]
        added.append("statusLine")
    elif current["statusLine"] != kit["statusLine"]:
        plan.note("keep (yours)", rel + " statusLine (kit: node .claude/statusline.mjs)")
    if not added:
        return
    plan.note("merge " + ", ".join(added), rel)
    if plan.apply:
        dst.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")


def stamp(plan: Plan) -> None:
    if any(action == "keep (differs)" for action, _ in plan.rows):
        plan.note("incomplete upgrade", "review differing kit files before recording this version")
        return
    digest = hashlib.sha1()
    for src_root, _ in OWNED:
        for path in files_under(src_root):
            digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    rel = ".claude/brownfield-kit.json"
    stamp_file = plan.target / rel
    try:
        current = json.loads(stamp_file.read_text(encoding="utf-8")) if stamp_file.exists() else {}
    except ValueError:
        current = {}
    if current.get("version") == KIT_VERSION and current.get("kit_digest") == digest.hexdigest()[:16]:
        return                                            # same kit: the install date stays the first one
    plan.note("write", rel)
    if plan.apply:
        stamp_file.write_text(json.dumps(
            {"kit": "brownfield-starter-kit", "version": KIT_VERSION, "installed": date.today().isoformat(),
             "kit_digest": digest.hexdigest()[:16], "schemas":{"manifest":2, "policy":2, "adapter":1, "embedding":2}}, indent=2) + "\n", encoding="utf-8")


INVENTORY = "var/context/installer-inventory.json"


def inventory(plan: Plan, before: dict):
    """Keep an exact receipt for new files. Never adopt existing project files on reinstall."""
    path = plan.target / INVENTORY
    old = json.loads(path.read_text(encoding="utf-8")) if before[INVENTORY] else {}
    if not isinstance(old, dict) or (old and old.get("format") != 1) or not isinstance(old.get("files", {}), dict):
        raise SystemExit(f"invalid installer inventory: {path}")
    files = dict(old.get("files", {}))
    candidates = {name for action, name in plan.rows if name in before and name != INVENTORY
                  and (before[name] is None or name in files) and not action.startswith("keep")}
    if not candidates:
        return
    plan.note("record hashes", INVENTORY)
    if not plan.apply:
        return
    for name in candidates:
        state = identity(plan.target / name)
        if state:
            files[name] = state[0]
        else:
            files.pop(name, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"format": 1, "files": files}, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
        temp = Path(fh.name)
    try:
        temp.write_text(data, encoding="utf-8")
        publish_file(temp, path, before[INVENTORY])
    finally:
        temp.unlink(missing_ok=True)


def managed_names():
    names = {f"{dst}/{path.relative_to(src).as_posix()}" for src, dst in OWNED for path in files_under(src)}
    names.update(p.relative_to(SCAFFOLD).as_posix() for p in files_under(SCAFFOLD)
                 if p.name not in SCAFFOLD_SPECIAL and p.name not in PYTHON_ONLY)
    return names | set(RETIRED) | {INVENTORY, ".gitignore", "CLAUDE.md", ".claude/settings.json",
            ".claude/brownfield-kit.json", "tools/context/requirements.txt", "tools/context/constraints.txt",
            *("tools/context/"+name for name in PYTHON_ONLY)}


def identity(path):
    if path.resolve() != path or path.is_symlink() or (path.exists() and
            (not path.is_file() or path.stat().st_nlink != 1)):
        raise SystemExit(f"unsafe install destination: {path}")
    if not path.exists():
        return None
    return [hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mode & 0o777]


def publish_file(src, dst, expected):
    """Publish atomically, refusing changes made since the preview."""
    if identity(dst) != expected:
        raise SystemExit(f"destination changed during install: {dst}")
    if src is None:
        dst.unlink(missing_ok=True)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copy2(src, tmp)
        if identity(dst) != expected:
            raise SystemExit(f"destination changed during install: {dst}")
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def publish_backup(target, backup, staging, before):
    changes = {name: [old, new] for name, old in before.items()
               if (new := identity(staging / name)) != old}
    # Complete the recovery record before the first write to the checkout.
    record = backup / "restore.json"
    record.write_text(json.dumps({"root": str(target), "changes": changes}, indent=2), encoding="utf-8")
    # Publish version last. An interrupted copy must never claim the new version.
    for name in sorted(changes, key=lambda n: n == ".claude/brownfield-kit.json"):
        old, new = changes[name]
        publish_file(staging / name if new else None, target / name, old)
    shutil.rmtree(staging)


def restore(target, backup, apply):
    record = json.loads((backup/"restore.json").read_text(encoding="utf-8"))
    if record.get("root") != str(target) or not set(record["changes"]) <= managed_names():
        raise SystemExit("backup does not match this checkout or installer")
    for name, (old, new) in record["changes"].items():
        if identity(target/name) not in (old, new) or identity(backup/"files"/name) != old:
            raise SystemExit(f"changed since installation or damaged backup: {name}")
    for name, (old, new) in record["changes"].items():
        if identity(target / name) == old:
            continue  # Interrupted publication or a previously restored file.
        print("restore", name)
        if apply:
            publish_file(backup / "files" / name if old else None, target / name, new)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", type=Path)
    parser.add_argument("--apply", action="store_true", help="write files (default: dry run)")
    parser.add_argument("--upgrade", action="store_true", help="overwrite kit-owned files that differ")
    parser.add_argument("--no-discover", action="store_true", help="do not write the discovered layout")
    parser.add_argument("--no-dashboard", action="store_true", help="leave optional Node dashboard settings untouched")
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--backup", type=Path, help="new private directory outside the checkout for recovery")
    recovery.add_argument("--restore", type=Path, help="preview recovery or restore with --apply")
    args = parser.parse_args()
    target = args.target.resolve()
    if not target.is_dir():
        raise SystemExit(f"not a directory: {target}")
    if target == HERE or HERE in target.parents:
        raise SystemExit("target is inside the starter kit; point it at the repository to onboard")
    if args.restore:
        if args.upgrade:
            parser.error("restore and upgrade are separate operations")
        restore(target, args.restore.resolve(), args.apply)
        return 0
    before = {name:identity(target/name) for name in sorted(managed_names())}
    if args.backup:
        args.backup = args.backup.resolve()
        if args.backup.is_relative_to(target) or args.backup.exists():
            parser.error("use a new private backup directory outside the application")
        if args.apply:
            args.backup.mkdir(mode=0o700, parents=True)
            for name, previous in before.items():
                if previous:
                    dest = args.backup/"files"/name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target/name, dest)
    if not (target / ".git").exists():
        print(f"note: {target} has no git repository. That is fine: freshness is content-based. Without git, "
              "manifests carry no change history and the files a change touched are found from content snapshots.")

    languages, builds = detect(target)
    layout = discover.plan(target)            # services, shared library, tests, QA, rules: from the folder alone
    staging = target
    if args.backup and args.apply:
        staging = args.backup / "staging"
        files = args.backup / "files"
        files.mkdir(exist_ok=True)
        if any(identity(files / name) != old for name, old in before.items()):
            raise SystemExit("backup verification failed")
        shutil.copytree(files, staging)
    plan = Plan(staging, args.apply, args.upgrade)
    # Render only fresh templates. The explicit discover.py --write workflow can
    # update an existing registry, so never invoke it after planning an install.
    drafts = {}
    if not args.no_discover and before["config/services.yaml"] is None:
        if layout["services"]:
            drafts["config/services.yaml"] = discover.services_yaml(layout)
        if before[".claude/config.yaml"] is None:
            template = (KIT / ".claude/config.yaml").read_text(encoding="utf-8")
            drafts[".claude/config.yaml"] = discover.patch_config(template, layout)
    for src_root, dst_root in OWNED:
        for path in files_under(src_root):
            rel_path = f"{dst_root}/{path.relative_to(src_root).as_posix()}"
            plan.copy(path, rel_path, owned=True, draft=drafts.get(rel_path))
    for rel_path in RETIRED:
        if (staging / rel_path).is_file():
            if not args.upgrade:
                plan.note("keep (retired)", rel_path)
                continue
            plan.note("remove (retired)", rel_path)
            if args.apply:
                (staging / rel_path).unlink()
    for path in files_under(SCAFFOLD):
        rel_path = path.relative_to(SCAFFOLD).as_posix()
        if path.name in SCAFFOLD_SPECIAL or rel_path in PYTHON_ONLY:
            continue
        plan.copy(path, rel_path, owned=False, draft=drafts.get(rel_path))
    ignore = (SCAFFOLD / "gitignore-snippet.txt").read_text(encoding="utf-8").splitlines()
    # Never hide a pre-existing hand-edited label file on migration.
    if any(target.rglob("graphify-out/.graphify_labels.json")):
        ignore = [line for line in ignore if not line.endswith(("/.graphify_labels.json", "/.graphify_labels.json.sig"))]
        plan.note("review labels", "keep curated names in config/communities.yaml before ignoring generated labels")
    plan.append_lines(".gitignore", ignore,
                      "# --- brownfield context engine (starter kit)")
    install_requirements(plan)
    install_claude_md(plan)
    if not args.no_dashboard:
        install_settings(plan)
    stamp(plan)
    inventory(plan, before)

    width = max((len(a) for a, _ in plan.rows), default=0)
    for action, rel in plan.rows:
        print(f"  {action:<{width}}  {rel}")
    counts: dict[str, int] = {}
    for action, _ in plan.rows:
        counts[action.split(" ")[0]] = counts.get(action.split(" ")[0], 0) + 1
    print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    if any(a == "keep (retired)" for a, _ in plan.rows):
        print("\nFile(s) this kit version no longer ships are still installed (keep (retired)): rerun with "
              "--upgrade to remove them.")
    differs = [r for a, r in plan.rows if a == "keep (differs)"]
    if differs:
        print(f"\n{len(differs)} kit file(s) already exist with other content and were kept. Review them, or rerun "
              "with --upgrade to take this kit's version.")
    if any(before[path] is not None for path in NEVER_OVERWRITE):
        print("\nExisting layout files are preserved. Review the proposed layout and merge changes by hand.")
    if before[".claude/config.yaml"] is not None and "brownfield:" not in (
            target / ".claude" / "config.yaml").read_text(encoding="utf-8", errors="replace"):
        print("\n.claude/config.yaml exists without a `brownfield:` block: copy the block from "
              f"{(KIT / '.claude' / 'config.yaml').as_posix()} (or let /setup-context do it).")
    print("\nlanguages: " + (", ".join(f"{k} ({v} files)" for k, v in languages.items()) or "none found")
          + ("\nbuild tools: " + ", ".join(builds) if builds else ""))
    if languages:
        print("what the engine reads:\n" + "\n".join(coverage(languages))
              + "\n  SQL (.sql)  tables, procedures, triggers and their links (graphify [sql]), joined to entities and to SQL in code"
              + "\n  not indexed as code: shell, HTML and other templates, infrastructure files, other languages")
    print("toolchain: python scripts/setup_toolchain.py (creates .venv-context, installs the locked versions, "
              "fetches the model; the tools need Python 3.12, the code can stay in any language)")
    print("\n" + discover.report(layout))
    if not args.apply:
        print("\nDry run. Review the file actions above. Rerun with --apply to install.")
    else:
        if args.backup:
            publish_backup(target, args.backup, staging, before)
        print(f"\nInstaller-owned paths and original hashes are listed in {INVENTORY}. Review project configuration in Git.")
        print("Installed. Run `python scripts/setup_toolchain.py` in the application folder and activate the "
              "environment it names. Review the layout and test commands. Run `python scripts/run_tests.py --preflight`. "
              "For analysis only, run `python tools/context/refresh.py --stale` then "
              "`python tools/context/refresh.py --check --analysis`. Report any gaps. "
              "See docs/context-engine/starter-kit/01-SETUP.md for the full test baseline and strict release check.")
    return 0


if __name__ == "__main__":
    # Redirected Windows consoles may use a code page that cannot represent a checkout path.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
