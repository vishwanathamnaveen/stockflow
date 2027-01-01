"""First-run file creation for the harness-updater role. Existing records are never touched."""
import argparse
import hashlib
import json

from common import ROOT, brownfield_config, load_json, write_atomic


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
    receipt = root / "var/context/installer-inventory.json"
    if receipt.resolve() != receipt:
        raise ValueError("linked installer inventory")
    created = {}
    audit.mkdir(parents=True, exist_ok=True)
    for path, header in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(header)
            created[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        except FileExistsError:
            continue


    if created and receipt.is_file():
        inventory = load_json(receipt)
        inventory["files"].update(created)
        write_atomic(receipt, json.dumps(inventory, sort_keys=True, indent=2) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", action="store_true", help="create missing audit and harness headers")
    args = parser.parse_args(argv)
    if args.init:
        initialize(enabled=brownfield_config().get("harness") is not False)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
