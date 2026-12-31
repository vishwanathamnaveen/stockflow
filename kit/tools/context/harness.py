"""First-run file creation for the harness-updater role. Existing records are never touched."""
from common import ROOT, brownfield_config


def initialize(root=ROOT, *, enabled=True):
    paths = {
        root / "docs/harness/progress.md": "# Progress\n\n| Date | Command | Status | Evidence |\n|---|---|---|---|\n",
        root / "docs/harness/decisions.md": "# Decisions\n\n| Date | By | Decision | Reason |\n|---|---|---|---|\n",
    } if enabled else {}
    audit = root / "artifacts/audit"
    for path in [audit, *paths]:
        if (path.resolve() != path or path.is_symlink()
                or path.exists() and (not path.is_dir() if path == audit
                                      else not path.is_file() or path.stat().st_nlink > 1)):
            raise ValueError(f"invalid or linked audit destination {path}")
    audit.mkdir(parents=True, exist_ok=True)
    for path, header in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(header)
        except FileExistsError:
            continue


if __name__ == "__main__":
    initialize(enabled=brownfield_config().get("harness") is not False)
