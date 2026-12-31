"""Install and verify the context-engine toolchain (Python packages + the embedding model) in one step.

    python scripts/setup_toolchain.py                       # create .venv-context, install, fetch the model, verify
    python scripts/setup_toolchain.py --check               # verify only: versions, imports, model offline, smoke
    python scripts/setup_toolchain.py --venv /path/to/kit-env  # separate tooling environment
    python scripts/setup_toolchain.py --model-cache bge.zip # no Hugging Face access: import a teammate's export
    python scripts/setup_toolchain.py --export-model bge.zip  # share this machine's model with the team
    python scripts/setup_toolchain.py --torch-index default # torch from pip's configured index (internal mirror)
    python scripts/setup_toolchain.py --installer pip       # force pip even when uv is on PATH

Why a script and not `pip install -r`: requirements.txt pins only the top-level packages, so every install resolved
a fresh set of transitive ones (transformers, huggingface_hub, tokenizers, numpy, ...) and teams ended up with
combinations nobody had tested. This script installs

  1. torch alone, from the CPU-only index (no multi-GB CUDA wheels), pinned by the lock;
  2. tools/context/requirements.txt with tools/context/constraints.txt, the exact versions verified together;
  3. the embedding model once, trusting the OS certificate store (TLS-inspecting proxies), retrying without the
     Xet transfer protocol, or from an exported cache (--model-cache) when huggingface.co is unreachable;

then proves the result offline (HF_HUB_OFFLINE=1): imports, `pip check`, drift against the lock, an embedding + FAISS
smoke and `graphify --help`. Proxy, mirror and cache settings come from the environment as usual (HTTPS_PROXY,
PIP_INDEX_URL, HF_ENDPOINT, HF_HOME). Standard library only: it runs before anything is installed.

Installer: uv (--installer auto); when it is not on PATH the script pip-installs it once (--user outside a venv),
and uses pip if that fails. uv installs the same lock through pip's interface
(`uv pip install -r ... -c ...`), so the packages are identical; it downloads in parallel, shares one cache across
environments and fails in seconds on a conflict where pip backtracks. uv does not read pip's settings, so the script
carries PIP_INDEX_URL / PIP_EXTRA_INDEX_URL / PIP_CERT and pip.ini's index-url, extra-index-url, cert and proxy over
to uv, and has uv trust the OS certificate store as pip >= 24.2 does. When it creates the environment, uv picks an
installed Python 3.12 even if this script runs under another Python (it never downloads one).

Windows without long paths: Python cannot open files whose full path exceeds 260 characters, and torch puts files 143
characters below the venv. A default .venv-context under a deep repo path is therefore created at
%LOCALAPPDATA%\\bf-venvs\\<repo>-<hash> instead (the final message names it); an explicit --venv that is too long fails
before anything installs; a repo path over 130 characters gets a warning (graphify's cache files).

Exit codes: 0 ready, 1 a step failed (the message says which and how to fix it), 2 bad arguments.
"""
from __future__ import annotations

import argparse
import ast
import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "tools" / "context" / "requirements.txt"
LOCK = ROOT / "tools" / "context" / "constraints.txt"
CONFIG = ROOT / ".claude" / "config.yaml"
VERIFIED_PYTHON = (3, 12)
LOCK_MIN_PYTHON = (3, 12)                                # lowest Requires-Python among the locked packages (numpy, scipy)
DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
TORCH_CPU_INDEX = "https://download.pytorch.org/whl/cpu"
UV_MIN = (0, 5)                                          # --default-index, `uv python find`
MAX_PATH = 259                                           # Windows without long paths: 260 including the NUL
VENV_DEPTH = 150                                         # deepest locked file below the venv: 143 (torch licences)
REPO_PATH_LIMIT = 130                                    # graphify's cache adds ~120 (TROUBLESHOOTING.md)
ENABLE_LONG_PATHS = ("New-ItemProperty -Path HKLM:\\SYSTEM\\CurrentControlSet\\Control\\FileSystem "
                     "-Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force")
IMPORTS = ["yaml", "pytest", "graphify", "tree_sitter_java", "tree_sitter_sql", "torch", "sentence_transformers", "faiss", "pypdf",
           "openpyxl", "truststore", "jinja2", "markdown_it"]

# run inside the toolchain environment; argv: model name, "offline" | "download"
LOAD_MODEL = r"""
import sys
name, mode = sys.argv[1], sys.argv[2]
from sentence_transformers import SentenceTransformer
try:
    SentenceTransformer(name, device="cpu", local_files_only=True)
    print("cached")
except Exception as exc:
    if mode == "offline":
        raise SystemExit(f"not in the local cache: {exc}")
    try:  # TLS-inspecting proxy: trust the OS certificate store, as pip >= 24.2 does
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    SentenceTransformer(name, device="cpu")
    print("downloaded")
"""

SMOKE = r"""
import sys
sys.path.insert(0, sys.argv[2])
from common import load_faiss, flat_search
import torch
faiss = load_faiss()
from sentence_transformers import SentenceTransformer
vectors = SentenceTransformer(sys.argv[1], device="cpu", local_files_only=True).encode(
    ["cancel an order", "reject a price below cost"], normalize_embeddings=True)
index = faiss.IndexFlatIP(vectors.shape[1])
index.add(vectors)
scores, ids = flat_search(index, vectors[0])
if ids.tolist() != [[0, 1]] or abs(float(scores[0, 0]) - 1) > 0.001:
    raise RuntimeError("FAISS search failed the embedding round trip")
print(f"embedding dim {vectors.shape[1]}, faiss ntotal {index.ntotal}")
"""


class Failed(Exception):
    """A step failed; the message says what to do."""


def say(step: str, text: str) -> None:
    print(f"[{step}] {text}", flush=True)


def env_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(cmd: list, env: dict | None = None, capture: bool = False,
        cwd: Path | None = None) -> subprocess.CompletedProcess:
    full = {**os.environ, **(env or {})}
    full.setdefault("PYTHONUTF8", "1")
    if capture:
        # Match the pipe decoder even when the parent shell pins a legacy code page.
        full["PYTHONIOENCODING"] = "utf-8"
    full.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    # utf-8 + replace: without them Windows decodes captured output with the ANSI code page (cp1252) and a UTF-8 byte
    # from pip / uv / huggingface crashes the reader thread, silently dropping that output
    return subprocess.run([str(c) for c in cmd], env=full, text=True, encoding="utf-8", errors="replace",
                          capture_output=capture, cwd=cwd)


def model_name(override: str | None) -> str:
    """brownfield.semantic.model from .claude/config.yaml (read without PyYAML, which may not be installed yet)."""
    if override:
        return override
    if CONFIG.exists():
        match = re.search(r"^([ \t]+)semantic:.*\n(?:[ \t]*\n|\1[ \t]+\S.*\n)*?\1[ \t]+model:[ \t]*(.*)",
                          CONFIG.read_text(encoding="utf-8-sig"), re.MULTILINE)
        if match:
            # One-line model IDs and local paths can contain spaces, quotes and '#' characters.
            value = match.group(2).strip()
            if value.startswith('"'):
                return json.JSONDecoder().raw_decode(value)[0]
            if value.startswith("'"):
                quoted = re.match(r"'((?:''|[^'])*)'", value)
                if not quoted:
                    raise Failed("Invalid quoted semantic.model path in .claude/config.yaml")
                return quoted.group(1).replace("''", "'")
            return re.split(r"\s+#", value, maxsplit=1)[0].strip() or DEFAULT_MODEL
    return DEFAULT_MODEL


def lock_pins() -> dict[str, str]:
    pins = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if "==" in line:
            name, version = line.split("==", 1)
            pins[normalise(name)] = version.strip()
    return pins


def normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pip_cmd(python: Path, uv: str | None, sub: str) -> list:
    """`pip <sub>` for the environment of `python`: uv's pip interface when uv is in use, else that python's pip."""
    return [uv, "pip", sub, "--python", python] if uv else [python, "-m", "pip", sub]


# --------------------------------------------------------------------------- installer


def uv_version(uv: str | None) -> str:
    """"uv 0.12.6" when `uv` runs and is at least UV_MIN, else "" (missing, broken or too old)."""
    version = run([uv, "--version"], capture=True).stdout.split(" (")[0].strip() if uv else ""
    match = re.match(r"uv (\d+)\.(\d+)", version)
    return version if match and (int(match.group(1)), int(match.group(2))) >= UV_MIN else ""


def pip_installed_uv() -> str | None:
    """The uv binary of this python's `uv` package (a --user install is often not on PATH), if usable."""
    out = run([sys.executable, "-c", "from uv import find_uv_bin; print(find_uv_bin())"], capture=True)
    return out.stdout.strip() if out.returncode == 0 and uv_version(out.stdout.strip()) else None


def bootstrap_uv() -> str | None:
    """pip-install uv for this python (--user outside a venv) and return its binary, or None if that fails."""
    say("installer", "uv not found: installing it with pip (once, about 20 MB)")
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "--quiet", "uv>=%d.%d" % UV_MIN]
    if sys.prefix == sys.base_prefix:
        cmd.append("--user")                            # never into the system Python's own site-packages
    return pip_installed_uv() if run(cmd).returncode == 0 else None


def find_uv(choice: str, install: bool) -> str | None:
    if choice == "pip":
        say("installer", "pip (--installer pip)")
        return None
    uv = (shutil.which("uv") if uv_version(shutil.which("uv")) else None) or pip_installed_uv() \
        or (bootstrap_uv() if install else None)
    if uv:
        say("installer", f"{uv_version(uv)} (same lock through pip's interface; parallel downloads, shared cache)")
        return uv
    if choice == "uv":
        raise Failed(f"--installer uv: uv {UV_MIN[0]}.{UV_MIN[1]}+ is not available and pip could not install it "
                     "(see pip's message above): check HTTPS_PROXY / PIP_INDEX_URL, or rerun with --installer pip")
    say("installer", "pip (uv is not available" + ("; pip could not install it" if install else "") + ")")
    return None


# --------------------------------------------------------------------------- Windows path length


def long_paths_enabled() -> bool:
    """True off Windows, or when Windows long paths are on (Python 3.6+ honours them without a manifest change)."""
    if os.name != "nt":
        return True
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


def windows_length(path: Path) -> int:
    """Windows counts UTF-16 code units, including two for each supplementary character."""
    return len(str(path).encode("utf-16-le", "surrogatepass")) // 2


def too_long(venv: Path) -> bool:
    return not long_paths_enabled() and windows_length(venv) > MAX_PATH - VENV_DEPTH


def short_venv() -> Path:
    """A fixed short location per repo, so --check finds the environment the install created."""
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "bf-venvs"
    return base / f"{ROOT.name[:20]}-{hashlib.sha1(str(ROOT).lower().encode()).hexdigest()[:8]}"


def choose_venv(requested: Path | None) -> Path:
    """The environment to use. Windows without long paths cannot import from files whose full path exceeds 260
    characters, and torch puts files VENV_DEPTH characters below the venv: a default .venv-context under a deep
    repo path therefore moves to short_venv(); an explicit --venv that is too long fails before anything installs."""
    local = ROOT / ".venv-context"
    if requested is None and (env_python(local).exists() or not too_long(local)):
        return local
    venv = short_venv() if requested is None else requested.absolute()
    if too_long(venv) and not env_python(venv).exists():
        raise Failed(f"--venv {venv} is {windows_length(venv)} UTF-16 units; with Windows long paths off it must be at "
                     f"most {MAX_PATH - VENV_DEPTH} (packages sit up to {VENV_DEPTH} characters below it). Pass a "
                     "shorter --venv, or enable long paths (admin PowerShell, then sign in again): "
                     + ENABLE_LONG_PATHS)
    if requested is None:
        say("venv", f"{local} is {windows_length(local)} UTF-16 units and Windows long paths are off: using {venv} "
                    f"instead (or enable long paths, admin PowerShell: {ENABLE_LONG_PATHS})")
    return venv


def check_repo_path() -> None:
    if os.name == "nt" and not long_paths_enabled() and windows_length(ROOT) > REPO_PATH_LIMIT:
        say("paths", f"WARNING: the repo path is {windows_length(ROOT)} UTF-16 units and Windows long paths are off: graphify "
                     f"cache files will fail later (keep it under {REPO_PATH_LIMIT}, e.g. C:\\src\\<repo>, or enable "
                     f"long paths: {ENABLE_LONG_PATHS})")


def pip_settings() -> dict[str, str]:
    """pip.ini / pip.conf values for pip install. Command-specific settings override global ones."""
    out = run([sys.executable, "-m", "pip", "config", "list"], capture=True)
    found: dict[str, dict[str, str]] = {"install": {}, "global": {}}
    for line in out.stdout.splitlines() if out.returncode == 0 else []:
        key, _, value = line.partition("=")
        section, _, name = key.partition(".")
        if section in found and value:
            try:
                setting = str(ast.literal_eval(value)).strip()
                found[section][name] = " ".join(setting.split()) if name == "extra-index-url" else setting
            except (ValueError, SyntaxError):
                pass
    return {**found["global"], **found["install"]}


def combined_bundle(cert: str) -> str | None:
    """SSL_CERT_FILE replaces every root uv trusts, the OS store included: the company CA alone (pip's `cert`) breaks
    the hosts a TLS-inspecting proxy does not intercept (pypi.org, signed by a public CA). Write the public roots pip
    ships plus that CA to a temporary bundle instead, removed when the script exits."""
    out = run([sys.executable, "-c", "from pip._vendor import certifi; print(certifi.where())"], capture=True)
    if out.returncode or not Path(cert).is_file():
        say("installer", f"WARNING: pip's cert {cert} not carried over to uv (unreadable); uv uses the OS store")
        return None
    folder = Path(tempfile.mkdtemp())
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    bundle = folder / "ca-bundle.pem"
    bundle.write_text(Path(out.stdout.strip()).read_text(encoding="utf-8") + "\n" +
                      Path(cert).read_text(encoding="utf-8"), encoding="utf-8")
    return str(bundle)


def configure_uv() -> None:
    """uv reads neither pip's environment variables nor pip.ini: carry the mirror, CA bundle and proxy over, unless
    the matching uv / standard variable is already set, and trust the OS certificate store as pip >= 24.2 does."""
    pip_ini = pip_settings()
    cert = os.environ.get("PIP_CERT") or pip_ini.get("cert")
    carried = [
        (("UV_DEFAULT_INDEX", "UV_INDEX_URL"), os.environ.get("PIP_INDEX_URL") or pip_ini.get("index-url")),
        (("UV_INDEX", "UV_EXTRA_INDEX_URL"), os.environ.get("PIP_EXTRA_INDEX_URL") or pip_ini.get("extra-index-url")),
        (("SSL_CERT_FILE",), cert and not os.environ.get("SSL_CERT_FILE") and combined_bundle(cert)),
        (("HTTPS_PROXY", "https_proxy"), pip_ini.get("proxy")),
    ]
    for names, value in carried:
        if value and not any(os.environ.get(n) for n in names):
            os.environ[names[0]] = value
            say("installer", f"{names[0]} taken from pip's settings")
    os.environ.setdefault("UV_SYSTEM_CERTS", "1")
    os.environ.setdefault("UV_NATIVE_TLS", "1")                 # the same setting's name before uv 0.9


# --------------------------------------------------------------------------- steps


def check_interpreter(python: Path, label: str) -> None:
    out = run([python, "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"], capture=True)
    if out.returncode:
        raise Failed(f"{label} does not run: {out.stderr.strip()}")
    version = tuple(int(p) for p in out.stdout.strip().split("."))
    if version < (3, 10):
        raise Failed(f"{label} is Python {out.stdout.strip()}; the tools need "
                     f"{LOCK_MIN_PYTHON[0]}.{LOCK_MIN_PYTHON[1]}+ and this script cannot run on it. Install Python "
                     f"{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]} and rerun with it "
                     f"(Windows: py -{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]} scripts/setup_toolchain.py)")
    if version[:2] < LOCK_MIN_PYTHON and label.startswith("environment"):
        # numpy / scipy / networkx in the lock have no release for older Pythons: the install would fail later with
        # a resolver conflict that never names the Python version
        raise Failed(f"{label} is Python {out.stdout.strip()}; the locked versions (tools/context/constraints.txt) "
                     f"need {LOCK_MIN_PYTHON[0]}.{LOCK_MIN_PYTHON[1]}+. Install Python "
                     f"{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]}, delete this environment folder and rerun "
                     f"(Windows: py -{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]} scripts/setup_toolchain.py)")
    say("python", f"{label}: Python {out.stdout.strip()}")
    if version[:2] < LOCK_MIN_PYTHON:
        say("python", f"WARNING: the locked versions need Python {LOCK_MIN_PYTHON[0]}.{LOCK_MIN_PYTHON[1]}+. The "
                      "environment is created from an installed "
                      f"{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]} when uv finds one; otherwise this run stops at "
                      "the environment check.")
    elif version[:2] != VERIFIED_PYTHON:
        say("python", f"WARNING: the lock was verified on Python {VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]}. Newer "
                      "Pythons often have no torch / faiss-cpu wheels yet (pip then reports 'No matching "
                      "distribution'). If a step fails, recreate the environment with "
                      f"{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]}.")


def ensure_venv(venv: Path, create: bool, uv: str | None) -> Path:
    python = env_python(venv)
    if python.exists():
        say("venv", f"using {venv}")
    elif not create:
        raise Failed(f"no environment at {venv}: run `python scripts/setup_toolchain.py` first (or pass --venv)")
    elif uv:
        # an installed 3.12 when there is one, even if this script runs under another Python; uv never downloads it
        # here. --seed puts pip in the environment too, for --installer pip and hand diagnosis
        found = run([uv, "python", "find", "%d.%d" % VERIFIED_PYTHON], capture=True)
        base = found.stdout.strip() if found.returncode == 0 and found.stdout.strip() else sys.executable
        say("venv", f"creating {venv} with uv from {base}")
        if run([uv, "venv", "--seed", "--no-python-downloads", "--python", base, venv]).returncode:
            raise Failed(f"`uv venv {venv}` failed (see uv's message above); rerun with --installer pip to use "
                         "python -m venv instead")
    else:
        say("venv", f"creating {venv}")
        if run([sys.executable, "-m", "venv", venv]).returncode:
            raise Failed(f"`python -m venv {venv}` failed; on Debian/Ubuntu install the python3-venv package")
    check_interpreter(python, f"environment {venv.name}")
    return python


def ensure_pip(python: Path) -> None:
    out = run([python, "-m", "pip", "--version"], capture=True)
    match = re.match(r"pip (\d+)\.(\d+)", out.stdout)
    if match and (int(match.group(1)), int(match.group(2))) >= (24, 2):
        say("pip", out.stdout.split(" from ")[0] + " (uses the OS certificate store)")
        return
    say("pip", f"{out.stdout.split(' from ')[0] or 'pip'} is older than 24.2: upgrading")
    if run([python, "-m", "pip", "install", "--upgrade", "pip>=24.2"]).returncode:
        say("pip", "WARNING: upgrade failed; continuing. Behind a TLS-inspecting proxy, older pip needs the company "
                   "root CA (PIP_CERT=<bundle.pem>); never use --trusted-host")


def install_torch(python: Path, uv: str | None, torch_index: str, use_lock: bool) -> None:
    pin = lock_pins().get("torch")
    spec = "torch" + (f"=={pin}" if pin and use_lock else "")
    # --no-deps: torch's own dependencies come in the next step, from the normal index and pinned by the lock
    cmd = pip_cmd(python, uv, "install") + ["--no-deps", spec]
    if torch_index != "default":
        cmd += ["--default-index" if uv else "--index-url", torch_index]
    say("torch", "installing " + spec + (f" from {torch_index}" if torch_index != "default" else
                                         " from pip's configured index"))
    if run(cmd).returncode:
        raise Failed("torch did not install. Typical causes: no wheel for this Python (use "
                     f"{VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]}); download.pytorch.org blocked (use the internal "
                     "mirror: --torch-index default, or --torch-index <mirror>/whl/cpu); proxy (set HTTPS_PROXY)")


def install_requirements(python: Path, uv: str | None, use_lock: bool) -> None:
    # torch is already in place, so the CPU index line is dropped here: pip would otherwise query
    # download.pytorch.org for every package (slow, and a frequent timeout behind corporate proxies)
    kit_requirements = Path(tempfile.mkdtemp()) / "requirements.txt"
    kit_requirements.write_text("\n".join(l for l in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                                          if not l.lstrip().startswith(("--extra-index-url", "--index-url"))),
                                encoding="utf-8")
    args = ["-r", kit_requirements]
    if use_lock:
        # passed by bare name, run from the lock's folder: uv 0.12 splits a `-c` path at spaces (`-r` is fine), so an
        # absolute lock path under a repo folder with spaces, like "orders service + QA tests", fails with "File not found"
        args += ["-c", Path(LOCK.name)]
    shown = [REQUIREMENTS if a == kit_requirements
             else LOCK if a == Path(LOCK.name) else a for a in args]
    say("packages", "installing " + " ".join(str(a.relative_to(ROOT)) if isinstance(a, Path) else a for a in shown))
    try:
        result = run(pip_cmd(python, uv, "install") + args, cwd=LOCK.parent)
    finally:
        shutil.rmtree(kit_requirements.parent, ignore_errors=True)
    if result.returncode:
        raise Failed(f"package install failed (see {'uv' if uv else 'pip'}'s message above). " +
                     f"A 'requires a different Python' / 'No matching distribution' message means the environment's "
                     f"Python is not {VERIFIED_PYTHON[0]}.{VERIFIED_PYTHON[1]}: delete the environment and rerun with "
                     f"that version. An SSL / certificate error means the company root certificate is not trusted "
                     "by this Python (docs: TROUBLESHOOTING.md). "
                     "Never loosen the lock to get past a conflict; report it to the kit owner. A proxy needs "
                     "HTTPS_PROXY; an internal mirror needs PIP_INDEX_URL.")


def verify_packages(python: Path, uv: str | None, use_lock: bool) -> None:
    out = run([python, "-c", "import " + ", ".join(IMPORTS)], capture=True)
    if out.returncode:
        missing = re.search(r"No module named '([^']+)'", out.stderr)
        raise Failed(f"import check failed ({missing.group(1) if missing else out.stderr.strip()[-300:]}): this "
                     "environment is not the one the packages went into, or the install was interrupted; rerun "
                     "the script without --check")
    say("imports", "ok: " + ", ".join(IMPORTS))
    out = run(pip_cmd(python, uv, "check"), capture=True)
    if out.returncode:
        raise Failed("pip check found incompatible packages:\n" + (out.stdout + out.stderr).strip() +
                     "\nRerun the script without --check (it reinstalls from the lock)")
    say("pip check", "no broken requirements")
    if not use_lock:
        return
    out = run(pip_cmd(python, uv, "list") + ["--format=freeze"], capture=True)
    installed = {normalise(n): v.split("+")[0] for n, v in
                 (l.split("==", 1) for l in out.stdout.splitlines() if "==" in l)}
    if out.returncode or not installed:
        raise Failed("could not list the installed packages, so the lock was not compared:\n"
                     + (out.stderr or out.stdout).strip()[-400:])
    drift = [f"{name} {installed[name]} (lock {want})" for name, want in lock_pins().items()
             if name in installed and installed[name] != want]
    if drift:
        # exit 0 means "toolchain ready" to /setup-context: an environment that differs from the lock is not that
        raise Failed("installed packages differ from tools/context/constraints.txt: " + ", ".join(drift) +
                     ". Rerun the script without --check to align (or pass --no-lock for an untested diagnosis)")
    say("lock", "every installed toolchain package matches the lock")


def hub_cache(python: Path) -> Path:
    out = run([python, "-c", "from huggingface_hub.constants import HF_HUB_CACHE; print(HF_HUB_CACHE)"],
              capture=True)
    if out.returncode:
        raise Failed("huggingface_hub is not importable; install the packages first")
    return Path(out.stdout.strip())


def repo_folder(name: str) -> str:
    return "models--" + name.replace("/", "--")


def import_model(python: Path, name: str, source: Path) -> None:
    """Copy an exported Hugging Face cache entry (zip from --export-model, or a models--org--name folder)."""
    cache, folder = hub_cache(python), repo_folder(name)
    if source.is_dir():
        src = source if source.name == folder else source / folder
        if not (src / "snapshots").is_dir():
            raise Failed(f"{source} is not a Hugging Face cache entry for {name} (expected {folder}/snapshots/)")
        shutil.copytree(src, cache / folder, dirs_exist_ok=True)
    elif zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            members = archive.namelist()
            bad = [m for m in members if not m.startswith(folder + "/") or ".." in Path(m).parts]
            if bad or not any(m.startswith(f"{folder}/snapshots/") for m in members):
                raise Failed(f"{source} is not an export of {name}: entries must sit under {folder}/ "
                             "(create it with --export-model)")
            archive.extractall(cache)
    else:
        raise Failed(f"--model-cache {source}: neither a folder nor a zip file")
    say("model", f"imported {name} into {cache}")


def export_model(python: Path, name: str, target: Path) -> None:
    """Zip refs/ and snapshots/ (symlinks resolved), enough for local_files_only loading on any OS."""
    src = hub_cache(python) / repo_folder(name)
    if not (src / "snapshots").is_dir():
        raise Failed(f"{name} is not in this machine's cache ({src}); fetch it first")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(src.rglob("*")):
            rel = path.relative_to(src)
            if rel.parts[0] in ("refs", "snapshots") and path.is_file():
                archive.write(path.resolve(), f"{repo_folder(name)}/{rel.as_posix()}")
    say("model", f"exported {name} to {target} ({target.stat().st_size // (1024 * 1024)} MB). Share it; teammates "
                 "run: python scripts/setup_toolchain.py --model-cache <zip>")


def ensure_model(python: Path, name: str, offline: bool) -> None:
    out = run([python, "-c", LOAD_MODEL, name, "offline"], env={"HF_HUB_OFFLINE": "1"}, capture=True)
    if out.returncode == 0:
        say("model", f"{name}: in the local cache")
        return
    if offline:
        raise Failed(f"{name} is not in the local cache: rerun without --check, or import a teammate's export "
                     "with --model-cache <zip>")
    say("model", f"downloading {name} (once, about 130 MB)")
    for attempt, env in (("", {}), (" without Xet", {"HF_HUB_DISABLE_XET": "1"})):
        out = run([python, "-c", LOAD_MODEL, name, "download"], env=env, capture=True)
        if out.returncode == 0:
            say("model", f"{name}: downloaded{attempt}")
            return
        say("model", f"download{attempt} failed: " + (out.stderr.strip().splitlines() or ["?"])[-1][:300])
    raise Failed("the embedding model could not be downloaded. Options, in order: set HTTPS_PROXY to the company "
                 "proxy; set HF_ENDPOINT to an internal Hugging Face mirror; or ask a teammate who has it for "
                 "`python scripts/setup_toolchain.py --export-model bge.zip` and run this script with "
                 "--model-cache bge.zip. Never switch semantic search off instead (manifests require it)")


def smoke(python: Path, name: str) -> None:
    out = run([python, "-c", SMOKE, name, ROOT / "tools/context"], env={"HF_HUB_OFFLINE": "1"}, capture=True)
    if out.returncode:
        status = f"signal {-out.returncode}" if out.returncode < 0 else f"exit {out.returncode}"
        raise Failed(f"offline embedding smoke failed ({status}):\n" + out.stderr.strip()[-600:])
    say("smoke", "offline " + out.stdout.strip())
    graphify = shutil.which("graphify", path=str(python.parent))
    if not graphify or run([graphify, "--help"], capture=True).returncode:
        raise Failed(f"`graphify --help` failed in {python.parent}; rerun without --check")
    say("smoke", "graphify --help ok")


def bundle_inventory(folder: Path, model: str):
    """Fingerprint a platform-specific wheelhouse without executing packages or loading the model."""
    def sha(path):
        if path.resolve() != path.absolute() or not path.is_file():
            raise Failed("bundle inputs must be regular local files")
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    if not re.fullmatch(r"[\w.-]+/[\w.-]+", model):
        raise Failed("bundle needs an organization/model identifier")
    pins = lock_pins()
    files = {"model.zip":sha(folder/"model.zip"), "licenses.json":sha(folder/"licenses.json")}
    licenses = json.loads((folder/"licenses.json").read_text(encoding="utf-8-sig"))
    with zipfile.ZipFile(folder / "model.zip") as archive:
        prefix = repo_folder(model) + "/"
        members = archive.namelist()
        if any(not n.startswith(prefix) or ".." in Path(n).parts or "\\" in n or ":" in n for n in members):
            raise Failed("unexpected model archive member")
        revision = archive.read(prefix + "refs/main").decode().strip()
        if not re.fullmatch(r"[a-f0-9]{40}", revision) or not any(
                n.startswith(prefix + "snapshots/" + revision + "/") for n in members):
            raise Failed("missing pinned model revision")
    seen = {}
    for path in sorted(folder.glob("*.whl")):
        parts = path.name.split("-")
        name = normalise(parts[0])
        if len(parts) < 5 or name in seen or name not in pins or pins[name] != parts[1].split("+")[0]:
            raise Failed(f"unexpected, duplicate or unpinned wheel {path.name}")
        seen[name] = parts[1]
        files[path.name] = sha(path)
    required = {normalise(l.split("==")[0].split("[")[0]) for l in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                if "==" in l and not l.lstrip().startswith("#")}
    if not required.issubset(seen):
        raise Failed("missing required wheels: " + ", ".join(sorted(required - seen.keys())))
    if not isinstance(licenses, dict) or any(not isinstance(licenses.get(n), str) or
            licenses[n].strip().lower() in ("", "unknown", "tbd") for n in [model, *seen]):
        raise Failed("a license entry is required per package and model")
    inventory = {"model":model, "revision":revision, "versions":seen, "files":files, "licenses":licenses,
                 "lock":sha(LOCK), "requirements":sha(REQUIREMENTS)}
    return {**inventory, "digest":hashlib.sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest()}


def diagnostics(python):
    # Keep failed imports and native faults out of the parent process.
    for threads in (None, "1"):
        env = {} if threads is None else {k:threads for k in ("OMP_NUM_THREADS","MKL_NUM_THREADS","OPENBLAS_NUM_THREADS")}
        for label, imports in (("torch-first", "import torch, faiss"),
                               ("semantic", "import semantic_index as module; module.load_faiss()"),
                               ("knowledge", "import knowledge_base as module; module.load_faiss()")):
            result = run([python, "-I", "-c", "import sys; sys.path.insert(0,sys.argv[1]); " + imports,
                          ROOT/"tools/context"], env=env, capture=True)
            say("diagnostic", f"{label} threads={threads or 'default'} " +
                (f"signal={-result.returncode}" if result.returncode < 0 else f"exit={result.returncode}"))
            if result.returncode:
                raise Failed("native import diagnostic failed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--venv", type=Path,
                        help="environment to create / use (default: .venv-context at the repo root; on Windows "
                             "without long paths and a deep repo path, %%LOCALAPPDATA%%\\bf-venvs\\<repo>-<hash>)")
    parser.add_argument("--check", action="store_true", help="verify only; install nothing")
    parser.add_argument("--model", help=f"embedding model (default: brownfield.semantic.model, else {DEFAULT_MODEL})")
    parser.add_argument("--model-cache", type=Path, help="import the model from an --export-model zip or folder")
    parser.add_argument("--export-model", type=Path, help="zip this machine's cached model for teammates, then stop")
    parser.add_argument("--torch-index", default=TORCH_CPU_INDEX,
                        help="index for torch: a URL, or 'default' for pip's configured index / mirror")
    parser.add_argument("--installer", choices=["auto", "uv", "pip"], default="auto",
                        help="auto: uv (pip-installed once when missing), else pip (default); uv / pip: that one only")
    parser.add_argument("--no-lock", action="store_true",
                        help="skip tools/context/constraints.txt (diagnosis only: the result is untested)")
    parser.add_argument("--bundle", type=Path, help="offline platform wheelhouse with model.zip and licenses.json")
    parser.add_argument("--inventory", action="store_true", help="print bundle inventory and exit before installation")
    parser.add_argument("--bundle-digest", help="expected inventory SHA256 from the trusted release channel")
    parser.add_argument("--diagnostics", action="store_true", help="run isolated native smoke checks")
    args = parser.parse_args()
    if (args.inventory or args.bundle_digest) and not args.bundle:
        parser.error("--inventory and --bundle-digest require --bundle")
    if args.bundle and (args.model_cache or args.no_lock or args.export_model or args.check):
        parser.error("offline installation requires a locked, self-contained bundle")
    if not REQUIREMENTS.exists() or (not args.no_lock and not LOCK.exists()):
        print(f"missing {REQUIREMENTS.relative_to(ROOT)} or {LOCK.relative_to(ROOT)}: rerun the starter kit's "
              "install.py <repo> --apply", file=sys.stderr)
        return 2
    try:
        name = model_name(args.model)
        if args.bundle:
            # Canonicalize parent aliases (e.g. macOS /tmp) before verifying each bundle file.
            if args.bundle.is_symlink():
                raise Failed("bundle directory must not be a symlink")
            args.bundle = args.bundle.resolve(strict=True)
            inventory = bundle_inventory(args.bundle, name)
            if args.inventory:
                print(json.dumps(inventory, indent=2))
                return 0
            if inventory["digest"] != args.bundle_digest:
                raise Failed("offline inventory does not match the externally approved digest")
            if sys.version_info[:2] != VERIFIED_PYTHON:
                raise Failed("offline installation requires Python 3.12")
            os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1",
                              PIP_CONFIG_FILE=os.devnull)
        venv = choose_venv(args.venv)
        if args.bundle and venv.exists():
            raise Failed("install a verified bundle into a new isolated environment")
        if not args.check:
            check_interpreter(Path(sys.executable), "this python")
            check_repo_path()
        uv = None if args.bundle else find_uv(args.installer, install=not (args.check or args.export_model))
        if uv and not args.check:
            configure_uv()
        python = ensure_venv(venv, create=not (args.check or args.export_model), uv=uv)
        if args.export_model:
            export_model(python, name, args.export_model.resolve())
            return 0
        if args.bundle:
            wheels = [args.bundle / f for f in inventory["files"] if f.endswith(".whl")]
            if run([python, "-I", "-m", "pip", "--isolated", "install", "--no-index", "--no-deps",
                    "--no-cache-dir", "--only-binary=:all:", *wheels]).returncode:
                raise Failed("offline wheel installation failed")
            args.model_cache = args.bundle / "model.zip"
            if (hub_cache(python) / repo_folder(name)).exists():
                raise Failed("set HF_HOME to a fresh private model cache before offline installation")
        elif not args.check:
            if not uv:
                ensure_pip(python)
            install_torch(python, uv, args.torch_index, use_lock=not args.no_lock)
            install_requirements(python, uv, use_lock=not args.no_lock)
        verify_packages(python, uv, use_lock=not args.no_lock)
        if args.model_cache and not args.check:
            import_model(python, name, args.model_cache.resolve())
        if args.diagnostics:
            diagnostics(python)
        ensure_model(python, name, offline=bool(args.check or args.bundle))
        smoke(python, name)
    except (Failed, OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        return 1
    # quoted: repo folders with spaces ("orders service + QA tests") are common
    activate = (f'& "{venv / "Scripts" / "Activate.ps1"}"   (cmd.exe: "{venv / "Scripts" / "activate.bat"}")'
                if os.name == "nt" else f'. "{venv / "bin" / "activate"}"')
    print(f"\nToolchain ready. Activate it in every shell that runs the tools: {activate}\n"
          "Agents and commands must use this same python. Next, run /setup-context "
          "(docs/context-engine/starter-kit/01-SETUP.md).")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
