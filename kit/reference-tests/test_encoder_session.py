"""Verify command-scoped encoder reuse without fetching any model or logging source."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

import embedding_session as session
import semantic_index as si


def test_session_reuses_verified_encoder_in_five_fresh_cli_processes(tmp_path):
    # The double has a real HF-style revision and tokenizer API. The child uses
    # the normal FAISS writer and model identity checks, including on macOS.
    folder = tmp_path.resolve()
    package = folder / "huggingface_hub"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "constants.py").write_text("import os\nHF_HUB_CACHE = os.environ['HF_HOME']\n", encoding="utf-8")
    ref = folder / ("models--" + si.settings()["model"].replace("/", "--")) / "refs/main"
    ref.parent.mkdir(parents=True)
    ref.write_text("a" * 40, encoding="ascii")
    (folder / "sentence_transformers.py").write_text('''
from pathlib import Path
import os
from types import SimpleNamespace
import numpy as np

class SentenceTransformer:
    max_seq_length = 512
    tokenizer = SimpleNamespace(encode=lambda text, **kw: text.split())
    def __init__(self, name, **kw):
        assert kw["local_files_only"] and os.environ["HF_HUB_OFFLINE"] == "1"
        with Path("loads").open("a") as file:
            file.write("x")
    def encode(self, texts, **kw):
        return np.asarray([[0.0, 1.0] if t.endswith("1") else [1.0, 0.0] for t in texts], dtype="float32")
''', encoding="utf-8")
    (folder / "edit.py").write_text('''
import sys,os
from pathlib import Path
import semantic_index as si
si.source_state = lambda: {}
si.head_commit = lambda: ""
si.INDEX_DIR = Path.cwd().resolve() / "index"
si.corpus = lambda: [dict(id="doc", type="code", text="private edit " + sys.argv[1])]
meta = si.build()
assert bool(meta.get("encoder_session")) == ("BROWNFIELD_ENCODER_SESSION" in os.environ)
assert meta["windows_encoded"] == 1
assert meta["encoder"]["revision"] == "a" * 40
index, docs, _ = si._read_consistent()
assert index.ntotal == 1 and index.d == 2
assert index.reconstruct(0).tolist() == ([0.0, 1.0] if sys.argv[1] == "1" else [1.0, 0.0])
''', encoding="utf-8")
    (folder / "runner.py").write_text('''
import subprocess,sys,os
from pathlib import Path
import embedding_session as session
import semantic_index as si
assert session.request(si.settings(), {"revision":"wrong"}, si.EMBED_VERSION, [{"text":"private edit"}], 1) is None
for i in range(5):
    subprocess.run([sys.executable, "edit.py", str(i)], check=True)
raise SystemExit(7)
''', encoding="utf-8")
    (folder / "index/.pending").mkdir(parents=True)
    env = dict(os.environ, HF_HOME=str(folder), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join((str(folder), str(Path(si.__file__).parent))))
    result = subprocess.run([sys.executable, si.__file__, "session", "--", sys.executable, "runner.py"],
                            env=env, cwd=folder, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert "private edit" not in result.stdout + result.stderr
    if "Local encoder IPC unavailable" in result.stderr:
        # Linux containers can deny even AF_UNIX. Validate all five ordinary
        # child processes rather than skipping the integration check.
        assert sys.platform.startswith("linux")
        assert (folder / "loads").read_text() == "xxxxx"
        assert "ENCODER_SESSION_READY" not in result.stdout
        return
    assert (folder / "loads").read_text() == "x"
    line = next(line for line in result.stdout.splitlines() if line.startswith("ENCODER_SESSION_RESULTS "))
    assert json.loads(line.split(" ", 1)[1]) == {"encoded_requests": 5, "declined": 1}


@pytest.mark.parametrize("endpoint", ["server", "//server/share", "127.0.0.1:42", "/tmp/other", "../bad"])
def test_session_rejects_external_endpoints(endpoint):
    with pytest.raises(ValueError):
        session._address(endpoint)


def test_identity_rejects_unversioned_models_and_different_encoders():
    with pytest.raises(ValueError):
        session._key("any/model", {}, 1)
    assert session._key("any/model", {"revision": "a"}, 1) != session._key("any/model", {"revision": "b"}, 1)


@pytest.mark.parametrize("mode", ["pending", "linked", "full", "unavailable"])
def test_checkpoints_and_unavailable_session_keep_regular_encoding(tmp_path, monkeypatch, mode, make_test_link):
    from types import SimpleNamespace

    index = tmp_path.resolve() / "index"
    index.mkdir()
    monkeypatch.setenv(session.CAPABILITY, "not-a-valid-session")
    monkeypatch.setattr(si, "INDEX_DIR", index)
    monkeypatch.setattr(si, "source_state", lambda: {})
    monkeypatch.setattr(si, "head_commit", lambda: "")
    monkeypatch.setattr(si, "corpus", lambda: [dict(id="one", type="code", text="test")])
    encoder = SimpleNamespace(max_seq_length=32, tokenizer=SimpleNamespace(encode=lambda text, **kw: text.split()),
                              encode=lambda rows, **kw: np.ones((len(rows), 3), dtype="float32"))
    monkeypatch.setattr(si, "model", lambda _: encoder)
    if mode != "unavailable":
        monkeypatch.setattr(session, "request", lambda *a: pytest.fail("must not delegate"))
    if mode == "pending":
        (index / ".pending").mkdir()
        (index / ".pending/current.batch").write_bytes(b"checkpoint")
    if mode == "linked":
        other = tmp_path.resolve() / "other"
        other.mkdir()
        make_test_link(index / ".pending", other)
        with pytest.raises(ValueError, match="linked embedding checkpoint"):
            si.build()
        return
    meta = si.build(full=mode == "full")
    assert meta["embedded_now"] == 1 and "encoder_session" not in meta


def test_reuse_on_empty_checkpoint_directory_preserves_outputs_and_counters(monkeypatch, tmp_path):
    """Exercise both ends of the protocol without requiring the OS to open a socket."""
    from types import SimpleNamespace

    index = tmp_path.resolve() / "index"
    (index / ".pending").mkdir(parents=True)
    model = "local/model"
    profile = {"revision": "a" * 40}
    identity = session._key(model, profile, si.EMBED_VERSION)
    encoder = SimpleNamespace(max_seq_length=32, tokenizer=SimpleNamespace(encode=lambda text, **kw: text.split()),
                              encode=lambda rows, **kw: np.tile(np.array([[0, 1]], dtype="float32"), (len(rows), 1)))
    secret = os.urandom(32)
    calls = []

    class LocalChannel:
        def __init__(self, address, authkey):
            assert authkey == secret

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def send_bytes(self, raw):
            assert secret.hex().encode() not in raw
            payload = json.loads(raw)
            calls.append(payload)
            result = session._encode(si, model, encoder, identity, payload, tmp_path.resolve())
            self.data = session._message(result)

        def poll(self, timeout):
            return True

        def recv_bytes(self, size):
            assert len(self.data) <= size
            return self.data

    monkeypatch.setenv(session.CAPABILITY, "bf-enc-abcdefgh:" + secret.hex())
    monkeypatch.setattr(session, "Client", LocalChannel)
    monkeypatch.setattr(si, "settings", lambda: {"model": model})
    monkeypatch.setattr(si, "encoder_profile", lambda name: profile)
    monkeypatch.setattr(si, "model", lambda *args: pytest.fail("loaded second model"))
    monkeypatch.setattr(si, "INDEX_DIR", index)
    monkeypatch.setattr(si, "source_state", lambda: {})
    monkeypatch.setattr(si, "head_commit", lambda: "")
    monkeypatch.setattr(si, "corpus", lambda: [dict(id="doc", type="code", text=f"edit {edit}")])
    for edit in range(5):
        result = si.build()
        assert result["encoder_session"] and result["windows_encoded"] == 1
        assert not si.build().get("encoder_session")
    assert len(calls) == 5
    assert np.array_equal(si._read_consistent()[0].reconstruct(0), [0, 1])
    profile["revision"] = "b" * 40
    with pytest.raises(ValueError, match="identity changed"):
        session._encode(si, model, encoder, identity, calls[-1], tmp_path.resolve())
