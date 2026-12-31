"""Exercise an upgrade and restore in a disposable checkout. Pass a trusted old kit directory."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

new = Path(__file__).resolve().parents[1] / "install.py"
old = Path(sys.argv[1]).resolve() / "install.py"


def files(repo):
    return {p.relative_to(repo):hashlib.sha256(p.read_bytes()).hexdigest() for p in repo.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


with tempfile.TemporaryDirectory() as folder:
    repo = Path(folder)/"app with spaces"
    repo.mkdir()
    def run(installer, *args, success=True):
        proc = subprocess.run([sys.executable, str(installer), str(repo), *args], capture_output=True)
        if (proc.returncode == 0) != success or (not success and b"changed since installation" not in proc.stderr):
            raise RuntimeError(proc.stderr.decode(errors="replace")[-400:])
    (repo/"orders.py").write_text("def run(): pass\n")
    run(old, "--apply")
    config = repo/".claude/config.yaml"
    with config.open("ab") as stream:
        stream.write(b"\n# client customization\n")
    for name in ("requirements.txt","pyproject.toml","pytest.ini"):
        (repo/name).write_text("# client dependency policy\n")
    before = files(repo)
    backup = Path(folder)/"backup"
    run(new, "--upgrade","--no-dashboard","--backup",backup)
    assert before == files(repo) and not backup.exists()
    run(new, "--upgrade","--apply","--no-dashboard","--backup",backup)
    after = files(repo)
    for name in ("requirements.txt","pyproject.toml","pytest.ini",".claude/config.yaml"):
        assert before[Path(name)] == after[Path(name)]
    changes = json.loads((backup/"restore.json").read_text(encoding="utf-8"))["changes"]
    tool = repo/next(name for name, (_, installed) in changes.items() if installed is not None)
    saved = tool.read_bytes()
    tool.write_bytes(saved+b"# later edit")
    run(new,"--restore",backup,"--apply",success=False)
    assert tool.read_bytes() == saved+b"# later edit"
    tool.write_bytes(saved)
    run(new,"--restore",backup,"--apply")
    assert files(repo) == before
    print("Dry run unchanged. Upgrade preserved client inputs. Conflicting restore refused. All original file hashes restored.")
