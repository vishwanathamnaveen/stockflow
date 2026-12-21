"""Read-only Git diagnostics for discover.py. Never stage files or invoke a repository build."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

OUTPUTS = {"graph.json", "graph.html", "GRAPH_REPORT.md", "GRAPH_TREE.html", "manifest.json",
           ".graphify_root", ".graphify_analysis.json", ".graphify_partition_cache.json", ".graphify_build.json"}


def category(path):
    if path in ("graphs/service-graph.json", "graphs/SERVICE_GRAPH.md"):
        return "generated"
    if path.startswith(("graphs/semantic/", "graphs/kb/", "var/context/", "var/quality/", "artifacts/metrics/")):
        return "local"
    parts = path.split("/")
    if "graphify-out" in parts:
        tail = parts[parts.index("graphify-out") + 1:]
        if tail and (tail[0] in ("cache", "wiki") or len(tail) == 1 and
                     (tail[0] in OUTPUTS or tail[0].endswith("-callflow.html"))):
            return "generated"
        return "review"   # labels, custom files and overrides are never cleanup candidates
    return None


def inventory(root):
    def git(*args, optional=False):
        env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
        proc = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
                              cwd=root, env=env, capture_output=True)
        if proc.returncode:
            if optional:
                return ""
            raise ValueError(proc.stderr.decode(errors="replace").strip())
        return os.fsdecode(proc.stdout).rstrip("\n")

    top = git("rev-parse", "--show-toplevel", optional=True)
    if not top:
        return {"root": str(root), "git": False}
    root = Path(top).resolve()
    tracked = set()
    modules = set()
    for record in git("ls-files", "--stage", "-z").split("\0"):
        if record:
            spec, path = record.split("\t", 1)
            tracked.add(path)
            if spec.startswith("160000 "):
                modules.add(path)
    status = {s[3:]: s[:2] for s in git("status", "--porcelain=v1", "--no-renames", "-z", "--ignored",
                                         "--untracked-files=all").split("\0") if s}
    rows = []
    for path in sorted(tracked | status.keys()):
        kind = category(path)
        if not kind:
            continue
        f = root / path
        exists = f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(root)
        rows.append({"path": path, "kind": kind if exists else "review", "tracked": path in tracked,
                     "status": status.get(path, "  "), "bytes": f.stat().st_size if exists else 0})
    shared = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    private = Path(git("rev-parse", "--absolute-git-dir"))
    history = git("rev-list", "--objects", "--all", "--disk-usage", "--", ":(glob)**/graphify-out/**",
                  "graphs/semantic", "graphs/kb", "graphs/service-graph.json", optional=True)
    return {"root": str(root), "git": True, "common_dir": shared, "git_dir": str(private),
            "branch": git("symbolic-ref", "--short", "-q", "HEAD", optional=True) or "(detached)",
            "head": git("rev-parse", "--verify", "HEAD", optional=True),
            "operations": [n for n in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge",
                                        "rebase-apply", "index.lock") if (private / n).exists()],
            "worktrees": git("worktree", "list", "--porcelain").splitlines(), "submodules": sorted(modules),
            "conflicts": sorted(p for p, xy in status.items() if "U" in xy or xy in ("AA", "DD")),
            "refresh_lock": (root / "var/context/refresh.lock").exists(),
            "history_disk_bytes_estimate": int(history) if history.isdigit() else None,
            "count": len(rows), "bytes": sum(row["bytes"] for row in rows), "files": rows}


def roots(base):
    """Report the containing checkout once, then each nested Git root separately."""
    reports = [inventory(base)]
    for here, dirs, files in os.walk(base, followlinks=False):
        if Path(here) != base and (".git" in dirs or ".git" in files):
            reports.append(inventory(Path(here)))
        dirs[:] = sorted(set(dirs) - {".git", "node_modules", ".venv", ".venv-context", "graphify-out"})
    return reports
