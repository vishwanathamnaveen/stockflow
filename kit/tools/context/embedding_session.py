"""Opt-in, command-scoped encoder reuse. No TCP, pickle, source files or persistent endpoint."""
from __future__ import annotations

import json
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

from embedding_batches import Batches, build_threads, cpu_budget
from semantic_corpus import fingerprint

CAPABILITY = "BROWNFIELD_ENCODER_SESSION"
LIMIT = 2 * 1024 * 1024
MAX_DOCS = 32


def _address(name):
    # Only locally generated endpoint names are permitted, never host names or remote pipes.
    if not re.fullmatch(r"bf-enc-[a-z0-9_]{6,32}", name):
        raise ValueError("invalid session endpoint")
    if os.name == "nt":
        return rf"\\.\pipe\{name}"
    return f"/tmp/{name}/encoder"


def _message(data):
    data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    if len(data) > LIMIT:
        raise ValueError("oversized session message")
    return data


def _key(name, profile, version):
    if not (profile.get("revision") or profile.get("local")):
        raise ValueError("encoder session requires a pinned local model or cached model revision")
    return fingerprint([name, profile, version])


class _SmallBatch(Batches):
    """Leave large jobs and all checkpoint handling to the original client process."""
    def encode(self, encoder, windows, lengths, batch_size):
        if len(windows) > self.size:
            raise ValueError("use regular checkpointed build")
        return super().encode(encoder, windows, lengths, batch_size)


def _encode(si, model, encoder, identity, request, scratch):
    texts, batch_size = request["texts"], request["batch"]
    if (not isinstance(texts, list) or not 1 <= len(texts) <= MAX_DOCS
            or not all(isinstance(t, str) for t in texts)
            or type(batch_size) is not int or not 1 <= batch_size <= 1024):
        raise ValueError("invalid batch")
    if request["identity"] != identity or _key(model, si.encoder_profile(model), si.EMBED_VERSION) != identity:
        raise ValueError("encoder identity changed")
    batches = _SmallBatch(scratch, identity, request["windows"], resume=False, token_budget=cpu_budget(request))
    with build_threads("cpu", request["threads"]) as threads:
        vectors, _ = si.encode_texts(encoder, texts, batch_size=batch_size, batches=batches)
    if _key(model, si.encoder_profile(model), si.EMBED_VERSION) != identity:
        raise ValueError("encoder identity changed")
    return dict(vectors=[v.tolist() for v in vectors], encoded=batches.encoded, tokens=batches.tokens,
                duplicates=batches.duplicates, threads=threads)


def _wake(address, key):
    try:
        with Client(address, authkey=key) as conn:
            conn.send_bytes(b"")
    except (AuthenticationError, OSError, EOFError):
        pass


def _serve(listener, si, model, encoder, identity, scratch, stats, stopping):
    while not stopping.is_set():
        try:
            with listener.accept() as conn:
                if not conn.poll(15):
                    continue
                data = conn.recv_bytes(LIMIT)
                if not data:
                    return
                try:
                    result = _encode(si, model, encoder, identity, json.loads(data), scratch)
                    conn.send_bytes(_message(result))
                    stats["encoded_requests"] += 1
                except (ValueError, TypeError, KeyError, RuntimeError, OSError, AttributeError):
                    # Do not copy model errors, source passages or local paths into logs.
                    conn.send_bytes(b"{}")
                    stats["declined"] += 1
                finally:
                    del data
        except (AuthenticationError, OSError, EOFError):
            continue


def launch(si, command):
    """Keep one verified, offline CPU model alive only for this command and its descendants."""
    started = time.monotonic()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    env = os.environ.copy()
    env.pop(CAPABILITY, None)
    # Only the caller's metrics stream should receive a record for each batch.
    os.environ.pop("BROWNFIELD_TASK_ID", None)
    os.environ.pop("BROWNFIELD_SESSION_ID", None)
    # A short private folder avoids the small Unix-domain path limit on macOS.
    with tempfile.TemporaryDirectory(prefix="bf-enc-", dir=None if os.name == "nt" else "/tmp") as tmp:
        name = "bf-enc-" + os.urandom(16).hex() if os.name == "nt" else Path(tmp).name
        address, key = _address(name), os.urandom(32)
        try:
            listener = Listener(address, authkey=key)
        except OSError:
            print("Local encoder IPC unavailable. Using ordinary builds. To enable reuse, run the session "
                  "where private local sockets or named pipes are allowed.", file=sys.stderr, flush=True)
            return subprocess.run(command, env=env).returncode
        with listener:
            model = si.settings()["model"]
            try:
                identity = _key(model, si.encoder_profile(model), si.EMBED_VERSION)
                encoder = si.model(model)
                if identity != _key(model, si.encoder_profile(model), si.EMBED_VERSION):
                    raise ValueError("encoder changed while starting the session")
            except (ImportError, OSError, ValueError, RuntimeError):
                print("No verified offline encoder. Using ordinary builds. Run scripts/setup_toolchain.py "
                      "--check to verify the cached model.", file=sys.stderr, flush=True)
                return subprocess.run(command, env=env).returncode
            env[CAPABILITY] = name + ":" + key.hex()
            stats = dict(encoded_requests=0, declined=0)
            stopping = threading.Event()
            thread = threading.Thread(target=_serve, daemon=True,
                                      args=(listener, si, model, encoder, identity, Path(tmp).resolve(), stats, stopping))
            thread.start()
            print("ENCODER_SESSION_READY", json.dumps({"load_ms": round((time.monotonic()-started)*1000, 2)}),
                  flush=True)
            try:
                return subprocess.run(command, env=env).returncode
            finally:
                stopping.set()
                if thread.is_alive():
                    # A hung sender must not block the launcher on a final handshake.
                    threading.Thread(target=_wake, args=(address, key), daemon=True).start()
                    thread.join(timeout=2)
                print("ENCODER_SESSION_RESULTS", json.dumps(stats), flush=True)


def request(cfg, profile, version, todo, batch_size):
    """Use a compatible local session only for small CPU builds. Fail back to ordinary encoding."""
    import numpy as np
    import retrieval_metrics

    if not 1 <= len(todo) <= MAX_DOCS:
        return None
    try:
        name, secret = os.environ[CAPABILITY].split(":")
        if not re.fullmatch("[a-f0-9]{64}", secret):
            return None
        data = _message(dict(identity=_key(cfg["model"], profile, version),
                             texts=[row["text"] for row in todo], batch=batch_size,
                             threads=cfg.get("cpu_threads"), windows=cfg.get("checkpoint_windows", 128),
                             cpu_batch_tokens=cpu_budget(cfg)))
        with retrieval_metrics.measure("embedding") as stats:
            with Client(_address(name), authkey=bytes.fromhex(secret)) as conn:
                conn.send_bytes(data)
                if not conn.poll(60):
                    return None
                result = json.loads(conn.recv_bytes(LIMIT))
            vectors = np.asarray(result["vectors"], dtype="float32")
            if (vectors.ndim != 2 or len(vectors) != len(todo) or not vectors.shape[1]
                    or not np.isfinite(vectors).all()):
                return None
            stats.update(windows=result["encoded"], embedding_tokens=result["tokens"])
            return vectors, result["threads"], result["encoded"], result["tokens"], result["duplicates"]
    except (AuthenticationError, OSError, EOFError, ValueError, TypeError, KeyError, OverflowError):
        return None
