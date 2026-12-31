"""Portable regression checks for setup_toolchain. No installs, network, or model downloads."""
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = next(p / "scripts" for p in Path(__file__).resolve().parents if (p / "scripts/setup_toolchain.py").exists())
sys.path.insert(0, str(SCRIPTS))
import setup_toolchain as setup  # noqa: E402


@pytest.mark.parametrize("scalar,expected", [
    (r"'C:\Team Models\O''Brien #1'", r"C:\Team Models\O'Brien #1"),
    ('"/Users/QA Team/資料"', "/Users/QA Team/資料"),
    ("models/Shared encoders/base", "models/Shared encoders/base"),
])
def test_local_model_paths_survive_setup_config(tmp_path, monkeypatch, scalar, expected):
    config = tmp_path / "config.yaml"
    config.write_text(f"brownfield:\n  semantic:\n    model: {scalar}   # local snapshot\n", encoding="utf-8")
    monkeypatch.setattr(setup, "CONFIG", config)
    assert setup.model_name(None) == expected
    assert setup.model_name("team/other") == "team/other"


def test_pip_installer_settings_preserve_paths_and_section_precedence(monkeypatch):
    cert = r"C:\Team  QA\certs\root.pem"
    settings = (f"global.cert={cert!r}\nglobal.index-url='https://general.invalid'\n"
                "install.index-url='https://installer.invalid'\n")
    monkeypatch.setattr(setup, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, settings))
    assert setup.pip_settings() == {"cert": cert, "index-url": "https://installer.invalid"}


def test_redirected_interpreter_reports_unicode_paths(monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    path = "Team Tools/資料"
    result = setup.run([sys.executable, "-c", "import sys; print(sys.argv[1])", path], capture=True)
    assert result.returncode == 0 and result.stdout.strip() == path


def test_deep_windows_profile_requires_explicit_short_venv(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "long_paths_enabled", lambda: False)
    monkeypatch.setattr(setup, "ROOT", tmp_path / ("x" * 100) / "work")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / ("y" * 100)))
    with pytest.raises(setup.Failed, match="shorter --venv"):
        setup.choose_venv(None)
    assert not list(tmp_path.iterdir())


def test_windows_path_limit_counts_surrogate_pairs(monkeypatch):
    monkeypatch.setattr(setup, "long_paths_enabled", lambda: False)
    limit = setup.MAX_PATH - setup.VENV_DEPTH
    assert not setup.too_long(Path("x" * limit))
    assert setup.too_long(Path("x" * (limit - 1) + "📁"))
