"""Semantic search over the system graphs: FAISS (dense) + BM25 (lexical), fused with reciprocal rank.

    python tools/context/semantic_index.py build
    python tools/context/semantic_index.py search "prevent overselling during flash sales" -k 8
    python tools/context/semantic_index.py search "email the supplier" --service notification --json

Corpus (one document per item, each linked to the code symbols it resolves to):
  code      enriched graphify nodes (tools/context/enrich_graph.py): summary + signature + body excerpt
  rule      docs/business-rules.md rows          -> the symbols they cite
  api       OpenAPI operations                   -> the route function
  topic     contracts/events.yaml topics         -> publisher + handler symbols
  doc       docs/**/*.md + README sections       -> (knowledge only)
  service   config/services.yaml descriptions    -> (service routing)
  config    each service's config files (application*.yml, *.properties, appsettings*.json, ...), one document per
            key section and profile -> the symbols that read those keys + the file/key itself (secret values redacted)

Model: sentence-transformers, local CPU (default BAAI/bge-small-en-v1.5, 384-d). Nothing leaves the machine
after the one-time model download. Index files: graphs/semantic/{index.faiss, vectors.npy, docs.jsonl, meta.json}.

Consistency: each file is replaced atomically and meta.json is written last with the SHA1 of the other three, so a
reader can tell a complete index from one caught between writes (it retries, then raises IndexInconsistent rather
than map vector i to the wrong document). Freshness is content-based: the index is stale when the corpus it would
build now (ids + text hashes) differs from docs.jsonl, or the configured model differs — not when a file is newer.
Metadata (title, links, file/line) is fingerprinted separately (`meta_hash`): a moved symbol makes the index stale
without re-embedding anything, because vectors are reused by text hash.

Seed admission: a hit becomes a landing point when it is an exact identifier match (a symbol or config key named in
the query), clears min_dense_score, or ranks in the BM25 top `lexical_admit_rank` within `lexical_dense_margin` of
the threshold. Hits that fail are logged and the next ranks backfill, so k admitted hits come from a larger pool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (load_faiss, COMMON, GRAPHS, code_targets, ROOT, brownfield_config, doc_paths, handler_topics, head_commit,  # noqa: E402
                    config_entries, config_files, config_key_norm, config_readers,
                    is_business_rule_file, knowledge_excluded, label_for, load_json, registry, rel, route_of,
                    service_dir, service_prefix, source_state, symbol_index, write_atomic)
from common import inspection, business_rule_files, source_hashes, build_config_hash, flat_search
from semantic_corpus import Corpus, content, fingerprint
from enrich_graph import business_rules, words  # noqa: E402

INDEX_DIR = GRAPHS / "semantic"
DEFAULTS = {"model": "BAAI/bge-small-en-v1.5",
            "query_prefix": "Represent this sentence for searching relevant passages: ",
            "top_k": 8, "min_dense_score": 0.55, "lexical_admit_rank": 3, "lexical_dense_margin": 0.05}
TOKEN = re.compile(r"[a-z0-9]+")
SEED_TYPES = {"code", "rule", "api", "topic", "config"}   # doc/service hits are knowledge, not landing points
# Bump when the text a document is embedded from changes shape (prefixes, chunking): cached vectors are then re-made.
EMBED_VERSION = 2
# identifier-shaped words in a query: snake_case, camelCase, dotted/kebab paths, or anything in backticks
IDENTIFIER = re.compile(r"`([^`]+)`|([A-Za-z_][\w]*(?:[._-][\w]+)+|[a-z0-9]+[A-Z][\w]*|[A-Z][a-z0-9]+[A-Z][\w]*)")
STOP = set("the a an and or of to in on for with by is are be it this that from as at into when then than".split())


def settings() -> dict:
    return {**DEFAULTS, **(brownfield_config().get("semantic") or {})}


# --------------------------------------------------------------------------- corpus


def _code_docs(services) -> list[dict]:
    docs = []
    for service in services:
        path = service_dir(service) / "graphify-out" / "graph.json"
        if not path.exists():
            continue
        for node in load_json(path)["nodes"]:
            if not node.get("embedding_text") or node.get("is_test"):
                continue
            label = label_for(node["source_file"], node["qualname"])
            docs.append({"id": f"code:{service}:{node['id']}", "type": "code", "service": service,
                         "title": f"{service}:{label}", "text": node["embedding_text"],
                         "links": [{"service": service, "symbol": label, "graph_node": node["id"],
                                    "file": f"{service_prefix(service)}{node['source_file']}", "line": node.get("start_line")}]})
    return docs


def _link(service: str, name: str) -> list[dict]:
    if service not in registry():
        return []
    out = []
    for sym in symbol_index(service).find(name):
        if not sym.is_test:
            out.append({"service": service, "symbol": sym.label(), "file": sym.file, "line": sym.start})
    return out


def _rule_docs() -> list[dict]:
    docs = []
    for rule in business_rules():
        links = [l for ref in rule["refs"] for l in _link(rule["service"], ref)] if rule["service"] else []
        docs.append({"id": f"rule:{rule['id']}", "type": "rule", "service": rule["service"],
                     "title": f"{rule['id']} {rule['rule']}",
                     "text": f"Business rule {rule['id']}: {rule['rule']} Implemented in {rule['implemented_in']}.",
                     "links": links})
    return docs


def _api_docs(apis, callers_by_api) -> list[dict]:
    docs = []
    for api in apis:
        links = []
        for sym in symbol_index(api["service"]).product_symbols():
            route = route_of(sym)
            if (route == (api["method"], api["path"]) or
                    (api.get("registration") and api["location"] == f"{sym.file}:{sym.start}"
                     and api["operation_id"] == sym.qualname)):
                links.append({"service": api["service"], "symbol": sym.label(), "file": sym.file, "line": sym.start})
        callers = callers_by_api.get(api["id"], [])
        text = (f"{api['service']} service HTTP API {api['method']} {api['path']}: {api['summary']}. "
                f"Operation {words(api['operation_id'] or '')}. Request {api.get('request_schema') or '-'}, "
                f"response {api.get('response_schema') or '-'}." + (f" Called by {', '.join(callers)}." if callers else ""))
        docs.append({"id": f"api:{api['id']}", "type": "api", "service": api["service"], "title": api["id"],
                     "text": text, "links": links})
    return docs


def _topic_docs(sg) -> list[dict]:
    docs = []
    for topic, info in sg["topics"].items():
        links = []
        for e in sg["edges"]:
            if e["type"] == "publishes" and e["target"] == f"topic:{topic}" and e.get("symbol"):
                links += _link(e["source"], e["symbol"])
        for service in registry():
            handler = handler_topics(service).get(topic)
            if handler:
                links += _link(service, handler)
        text = (f"Event {topic} ({words(topic.replace('.', ' '))}) produced by {info['producer']}, consumed by "
                f"{', '.join(info['consumers']) or 'nobody'}. Payload: {json.dumps(info['payload'])}.")
        docs.append({"id": f"topic:{topic}", "type": "topic", "service": info["producer"], "title": topic,
                     "text": text, "links": links})
    return docs


def _doc_docs(files, lookups) -> list[dict]:
    docs = []
    # tooling docs, samples and presenter material (brownfield.knowledge_exclude) are excluded
    for path in files:
        if not path.exists() or knowledge_excluded(path) or is_business_rule_file(path):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for i, section in enumerate(re.split(r"(?m)^(?=#{1,3} )", text)):
            section = section.strip()
            if len(section) < 60:
                continue
            title = section.splitlines()[0].lstrip("# ").strip()
            mentioned = [s for s in registry() if re.search(rf"\b{re.escape(s)}\b", section)]
            docs.append({"id": f"doc:{rel(path)}#{i}", "type": "doc", "service": mentioned[0] if len(mentioned) == 1 else None,
                         "title": f"{rel(path)} — {title}", "text": section[:1500],
                         "links": _identifier_links(section, mentioned, lookups)})
    return docs


QUOTED_IDENTIFIER = re.compile(r"`([A-Za-z_][A-Za-z0-9_.]*)`")


def _identifier_links(text: str, services: list[str], lookups) -> list[dict]:
    """Code symbols a doc section names in backticks, resolved in the services it mentions (else all)."""
    links, seen = [], set()
    for ident in QUOTED_IDENTIFIER.findall(text):
        for service in services or list(registry()):
            for link in lookups.get(ident, {}).get(service, ()):
                key = (link["service"], link["symbol"])
                if key not in seen:
                    seen.add(key)
                    links.append(link)
    return links[:8]


def _service_docs() -> list[dict]:
    return [{"id": f"service:{name}", "type": "service", "service": name, "title": name,
             "text": (f"{name} {cfg.get('kind', 'service')}: {cfg.get('description', '')} Owner {cfg.get('owner', '')}."
                      + (f" Module {cfg['module_group']}." if cfg.get("module_group") else "")
                      + (f" Deployment {cfg['deployment']}." if cfg.get("deployment") else "")), "links": []}
            for name, cfg in registry().items()]


def _config_docs(service, paths) -> list[dict]:
    """One document per (file, profile, key section): the first two segments of the key path, e.g. `app.projects`,
    `spring.datasource`. Linked to the symbols that read its keys and to the file/key itself, so a configuration-only
    change has a landing point even when no code reads the key by name."""
    docs = []
    for path in paths:
        sections: dict[tuple, list[dict]] = {}
        for entry in config_entries(path):
            prefix = ".".join(entry["key"].split(".")[:2])
            sections.setdefault((entry["profile"], prefix), []).append(entry)
        for (profile, prefix), entries in sections.items():
            lines = [f"{e['key']} = {e['value'] if e['value'] is not None else '...'}"
                     + (f" ({e['comment']})" if e["comment"] else "") for e in entries]
            where = rel(path)
            links, seen = [], set()
            for e in entries:
                for sym in config_readers(service, e["key"]):
                    if sym.key not in seen and len(links) < 8:
                        seen.add(sym.key)
                        links.append({"service": service, "symbol": sym.label(), "file": sym.file, "line": sym.start})
            links.append({"service": service, "file": where, "line": entries[0]["line"], "key": prefix})
            docs.append({"id": f"config:{where}#{profile or 'default'}:{prefix}", "type": "config", "service": service,
                         "title": f"{where} {prefix}" + (f" [{profile}]" if profile else ""),
                         "text": (f"{service} service configuration {where}" + (f" profile {profile}" if profile else "")
                                  + f", section {prefix} ({words(prefix.replace('.', ' '))}): " + "; ".join(lines))[:1500],
                         "keys": [e["key"] for e in entries], "links": links})
    return docs


@inspection()
def corpus() -> list[dict]:
    """Each group has its own content dependencies, including non-local symbol lookups.
    Reuse parsed docs only, never test evidence, authorization, or source freshness.
    """
    modules = Path(__file__).parent
    # Model, execution scope, risk, owners and search thresholds do not change
    # the text of source groups. Service-specific inputs are bound below.
    compiler = [(p.name, content(p)) for p in sorted(modules.glob("*.py"))
                if p.stem not in {"benchmark", "workflow", "retrieval_metrics", "evaluate", "record_episode"}]
    cfg = brownfield_config()
    policy = {key: cfg.get(key) for key in ("business_rules", "layout", "tests", "knowledge_exclude", "config_files")}
    docs = Corpus(INDEX_DIR, [2, policy, content(ROOT / "config/conventions.yaml"), compiler])
    symbols = {}
    for service in code_targets():
        base = service_dir(service)
        # A graph changes separately from source when coverage or enrichment changes.
        path = base / "graphify-out/graph.json"
        docs.add(f"code:{service}", [service_prefix(service), content(path)], lambda: _code_docs([service]))
        cfg = registry().get(service, {})
        symbols[service] = fingerprint([source_hashes(base),
                                        {k: v for k, v in cfg.items() if k not in ("owner", "description")},
                                        service_prefix(service)])
    all_symbols = fingerprint([list(registry()), symbols])
    docs.add("rules", [all_symbols, [(rel(p), content(p)) for p in business_rule_files()]], _rule_docs)
    graph = load_json(GRAPHS / "service-graph.json")
    callers = {}
    for edge in graph["edges"]:
        if edge["type"] == "rest":
            callers.setdefault(edge["api"], set()).add(edge["source"])
    callers = {k: sorted(v) for k, v in callers.items()}
    seen = Counter()
    for api in graph["apis"]:
        seen[api["id"]] += 1
        i = seen[api["id"]]
        # Include caller evidence even when the destination itself has not changed.
        docs.add(f"api:{i}:{api['id']}", [api, callers.get(api["id"]), symbols[api["service"]]],
                 lambda: _api_docs([api], callers))
    docs.add("topics", [all_symbols, graph["topics"], [e for e in graph["edges"] if e["type"] == "publishes"]],
             lambda: _topic_docs(graph))
    markdown = {}
    identifiers = set()
    for path in sorted(set(doc_paths())) + [ROOT / "README.md"]:
        if not path.is_file() or knowledge_excluded(path) or is_business_rule_file(path):
            continue
        raw = path.read_bytes()
        names = sorted(set(QUOTED_IDENTIFIER.findall(raw.decode("utf-8", errors="replace"))))
        identifiers.update(names)
        markdown[path] = (hashlib.sha256(raw).hexdigest(), names)
    # Unqualified references can bind to any service, including a new match after a
    # source edit. Re-resolve only changed targets, including previously empty hits.
    lookups = {}
    if identifiers:
        query = fingerprint(sorted(identifiers))
        for service in registry():
            def resolve():
                return {name: links for name in sorted(identifiers) if (links := _link(service, name))}
            hits = docs.lookup(service, [symbols[service], query], resolve)
            for name, links in hits.items():
                lookups.setdefault(name, {})[service] = links
    for path, (digest, names) in markdown.items():
        refs = {name: lookups.get(name) for name in names}
        docs.add(f"doc:{rel(path)}", [digest, refs, list(registry())], lambda: _doc_docs([path], lookups))
    docs.add("services", registry(), _service_docs)
    for service in registry():
        for path in config_files(service):
            docs.add(f"config:{service}:{rel(path)}", [content(path), symbols[service]],
                     lambda: _config_docs(service, [path]))
    return docs


# --------------------------------------------------------------------------- models


@lru_cache
def encoder_runtime():
    """Identify the actual import target without loading PyTorch or recording local paths."""
    from importlib import metadata, util

    spec = util.find_spec("sentence_transformers")
    origin = Path(spec.origin) if spec and spec.origin else None
    runtime = {"loader": _sha(origin.read_bytes()) if origin and origin.is_file() else "missing"}
    for package in ("sentence-transformers", "transformers", "tokenizers", "torch", "onnxruntime"):
        try:
            runtime[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            pass
    return runtime


def stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=256)
def file_hash(path, identity):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    if identity != stamp(path):
        raise RuntimeError("model changed during retrieval")
    return h.hexdigest()


def encoder_profile(name):
    """Track the cached Hub revision when present. No network or model load on a warm build."""
    profile = dict(encoder_runtime())
    directory = Path(name)
    if directory.is_dir():
        files = [
            (str(p.relative_to(directory)), file_hash(p, stamp(p)))
            for p in sorted(directory.rglob("*"))
            if p.is_file()
        ]
        if files:
            profile["local"] = hashlib.sha256(json.dumps(files).encode()).hexdigest()
    elif re.fullmatch(r"[\w.-]+/[\w.-]+", name):
        try:
            from huggingface_hub.constants import HF_HUB_CACHE
            ref = Path(HF_HUB_CACHE) / ("models--" + name.replace("/", "--")) / "refs/main"
            revision = ref.read_text(encoding="ascii").strip()
            if re.fullmatch("[0-9a-f]{40}", revision):
                profile["revision"] = revision
        except (ImportError, OSError, UnicodeError):
            pass
    return profile


@lru_cache(maxsize=2)
def _load_model(name, device, profile_digest):
    """Load from the local cache first (no network, works air-gapped); download only on first use."""
    from sentence_transformers import SentenceTransformer  # heavy import: only when needed
    try:
        return SentenceTransformer(name, device=device, local_files_only=True)
    except Exception:
        try:  # TLS-inspecting proxy: trust the OS certificate store for the one-time download, as pip >= 24.2 does
            import truststore
            truststore.inject_into_ssl()
        except ImportError:
            pass
        return SentenceTransformer(name, device=device)


def model(name: str, *, device="cpu"):
    # Replacing weights at the same path must not relabel a live encoder.
    return _load_model(name, device, fingerprint(encoder_profile(name)))


model.cache_clear = _load_model.cache_clear


def checked_profile(name, initial, *, reused):
    current = encoder_profile(name)
    if current != initial:
        # A first Hub download may resolve an initially unknown revision.
        if reused or "revision" in initial or "revision" not in current or dict(initial, revision=current["revision"]) != current:
            raise IndexInconsistent("model changed during build")
    return current


def token_windows(text, prefix, tokenizer, limit, *, lengths=None):
    """Split on text boundaries without decoding or dropping source characters."""
    pending = [text]
    result = []
    while pending:
        part = pending.pop()
        size = len(tokenizer.encode(prefix + part, add_special_tokens=True, truncation=False))
        if size <= limit:
            if lengths is not None:
                lengths.append(size)
            result.append(prefix + part)
            continue
        if len(part) <= 1:
            raise ValueError("embedding prefix or token limit leaves no room for content")
        mid = len(part) // 2
        left, right = len(part) // 3, 2 * len(part) // 3
        split = max(part.rfind(sep, left, right) for sep in ("\n", " "))
        cut = split + 1 if split >= 0 else mid
        pending.extend((part[cut:], part[:cut]))
    return result


def encode_texts(encoder, texts, prefix="", *, batch_size=32, batches=None):
    """One normalized vector per input. Retain all tokens in oversized inputs."""
    import numpy as np

    tokenizer = getattr(encoder, "tokenizer", None)
    limit = getattr(encoder, "max_seq_length", None)
    if not tokenizer or not isinstance(limit, int) or limit <= 0:
        raise ValueError("semantic encoder must expose its tokenizer and positive max_seq_length")
    windows, counts, lengths = [], [], []
    for text in texts:
        chunks = token_windows(text, prefix, tokenizer, limit, lengths=lengths)
        counts.append(len(chunks))
        windows.extend(chunks)
    import retrieval_metrics
    with retrieval_metrics.measure("embedding") as stats:
        if batches is None:
            vectors = encoder.encode(windows, normalize_embeddings=True, batch_size=batch_size, show_progress_bar=False)
            stats["windows"] = len(windows)
            stats["embedding_tokens"] = sum(lengths)
        else:
            vectors = batches.encode(encoder, windows, lengths, batch_size)
            stats["windows"] = batches.encoded
            stats["embedding_tokens"] = batches.tokens
    if len(vectors) != len(windows):
        raise ValueError("incomplete embedding batch")
    pooled = []
    start = 0
    for count in counts:
        vector = vectors[start] if count == 1 else np.mean(vectors[start:start + count], axis=0)
        if count > 1:
            norm = np.linalg.norm(vector)
            if not norm:
                raise ValueError("empty pooled embedding")
            vector = vector / norm
        pooled.append(vector)
        start += count
    return pooled, len(windows)


def tokens(text: str) -> list[str]:
    return [t for t in TOKEN.findall(words(text)) if t not in STOP]


class BM25:
    def __init__(self, texts: list[str], k1: float = 1.5, b: float = 0.75) -> None:
        self.docs = [Counter(tokens(t)) for t in texts]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg = sum(self.lengths) / max(1, len(self.lengths))
        df = Counter(t for d in self.docs for t in d)
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query: str) -> list[float]:
        q = tokens(query)
        out = []
        for d, length in zip(self.docs, self.lengths):
            s = 0.0
            for t in q:
                if t in d:
                    tf = d[t]
                    s += self.idf[t] * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * length / self.avg))
            out.append(s)
        return out


# --------------------------------------------------------------------------- build / search


def _text_hash(text: str) -> str:
    import hashlib
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _meta_hash(doc: dict) -> str:
    """Fingerprint of everything but the embedded text: title, service, links (file/line), keys."""
    return _text_hash(json.dumps({k: v for k, v in doc.items() if k not in ("text", "hash", "meta_hash")},
                                 sort_keys=True, default=str))


def _sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha1(data).hexdigest()


class IndexInconsistent(RuntimeError):
    """index.faiss / docs.jsonl / meta.json do not belong to the same build (mid-refresh, or a crashed build)."""


def cache_meta(path):
    """Unreadable build metadata must never authorize vector reuse."""
    try:
        meta = load_json(path)
    except (ValueError, FileNotFoundError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha1").hexdigest()


def cache_damage(meta, directory, records, fingerprint):
    """Verify the three local artifacts in bounded memory without loading the encoder."""
    for name, field in [(records, fingerprint), ("index.faiss", "index_sha"), ("vectors.npy", "vectors_sha")]:
        try:
            if _file_sha(directory / name) != meta.get(field):
                return name
        except FileNotFoundError:
            return name
    return None


def _cache_trusted(meta: dict, docs_bytes: bytes, vec_bytes: bytes) -> bool:
    """Reusing vectors by position is only safe when docs.jsonl and vectors.npy come from the same build; a torn
    write would otherwise attach one document's vector to another's hash and poison every later build."""
    return meta.get("docs_sha") == _sha(docs_bytes) and meta.get("vectors_sha") == _sha(vec_bytes)


def _shape_matches(meta, stream):
    """Read only the header of the two-dimensional float32 array written by build."""
    from numpy.lib import format as npy
    try:
        if npy.read_magic(stream) != (1, 0):
            return False
        shape, _, dtype = npy.read_array_header_1_0(stream)
        expected = meta.get("documents"), meta.get("dim")
        return (shape == expected and all(type(n) is int and n > 0 for n in expected)
                and dtype == "float32")
    except (ValueError, EOFError, OSError):
        return False


def freshness() -> dict:
    """Compare the corpus that would be built now with the indexed one (ids + text hashes, and separately the
    metadata hashes: a symbol that moved keeps its text but not its file/line); no model needed."""
    meta_path, docs_path = INDEX_DIR / "meta.json", INDEX_DIR / "docs.jsonl"
    if not (meta_path.exists() and docs_path.exists() and (INDEX_DIR / "index.faiss").exists()):
        return {"state": "missing"}
    meta = cache_meta(meta_path)
    if not meta:
        return {"state": "stale", "damaged": "meta.json"}
    if damage := cache_damage(meta, INDEX_DIR, "docs.jsonl", "docs_sha"):
        return {"state": "stale", "damaged": damage}
    with (INDEX_DIR / "vectors.npy").open("rb") as stream:
        if not _shape_matches(meta, stream):
            return {"state": "stale", "damaged": "meta.json"}
    docs = corpus()
    prior = docs.records(meta.get("docs_sha")) if isinstance(docs, Corpus) else None
    if prior is None:
        prior = map(json.loads, docs_path.read_text(encoding="utf-8").splitlines())
    indexed = {d["id"]: (d.get("hash"), d.get("meta_hash")) for d in prior}
    now = {d["id"]: (d.get("hash") or _text_hash(d["text"]), d.get("meta_hash") or _meta_hash(d)) for d in docs}
    common_ids = set(now) & set(indexed)
    diff = {"new": sorted(set(now) - set(indexed)), "removed": sorted(set(indexed) - set(now)),
            "changed": sorted(i for i in common_ids if now[i][0] != indexed[i][0]),
            "metadata_changed": sorted(i for i in common_ids if now[i][0] == indexed[i][0] and now[i][1] != indexed[i][1])}
    model_changed = meta.get("model") != settings()["model"]
    embed_changed = meta.get("embed_version", 1) != EMBED_VERSION
    runtime_changed = meta.get("encoder") != encoder_profile(settings()["model"])
    stale = model_changed or embed_changed or runtime_changed or any(diff.values())
    out = {"state": "stale" if stale else "fresh", **{k: len(v) for k, v in diff.items()},
           "examples": (diff["changed"] + diff["new"] + diff["removed"] + diff["metadata_changed"])[:5]}
    if isinstance(docs, Corpus):
        out.update(groups_reused=docs.reused, groups_regenerated=docs.regenerated)
    if runtime_changed:
        out["encoder_changed"] = True
    if embed_changed:
        out["embed_version_changed"] = f"{meta.get('embed_version', 1)} -> {EMBED_VERSION}"
    if model_changed:
        out["model_changed"] = f"{meta.get('model')} -> {settings()['model']}"
    return out


def build(full: bool = False, *, progress=False) -> dict:
    """Incremental: vectors of documents whose text is unchanged are reused (vectors.npy + docs.jsonl hashes);
    only new/changed documents are embedded, and the model is not loaded at all when nothing changed. Documents
    whose source disappeared are dropped by enumerating only live inputs when assembling the corpus."""
    import io

    cfg = settings()
    if progress:
        print("  Checking source state and assembling semantic documents", file=sys.stderr, flush=True)
    # A process hosting multiple builds must not bind freshly changed symbols
    # against an earlier revision's in-process AST cache.
    if hasattr(symbol_index, "cache_clear"):
        symbol_index.cache_clear()
    if full:
        (INDEX_DIR / "sources.json").unlink(missing_ok=True)
    with inspection():
        state = source_state()
        docs = corpus()
    for d in docs:
        d["hash"] = d.get("hash") or _text_hash(d["text"])
        d["meta_hash"] = d.get("meta_hash") or _meta_hash(d)
    profile = encoder_profile(cfg["model"])
    cached = {}
    old_ids: set[str] = set()
    meta_path, vec_path, docs_path = INDEX_DIR / "meta.json", INDEX_DIR / "vectors.npy", INDEX_DIR / "docs.jsonl"
    reuse_index = False
    if vec_path.exists() and docs_path.exists() and meta_path.exists():
        old_meta = cache_meta(meta_path)
        docs_bytes, vec_bytes = docs_path.read_bytes(), vec_path.read_bytes()
        trusted = _cache_trusted(old_meta, docs_bytes, vec_bytes)
        if trusted:
            old_docs = docs.records(old_meta.get("docs_sha")) if isinstance(docs, Corpus) else None
            if old_docs is None:
                old_docs = [json.loads(line) for line in docs_bytes.decode("utf-8").splitlines()]
            old_ids = {d["id"] for d in old_docs}
        if not trusted:
            print("warning: vectors.npy and docs.jsonl are from different builds; re-embedding everything")
        if (not full and trusted and old_meta.get("model") == cfg["model"]
                and old_meta.get("embed_version", 1) == EMBED_VERSION
                and old_meta.get("encoder") == profile):
            # Stable row order and verified bytes permit metadata-only publication.
            # Rebuild on reordered rows, a damaged index, or changed text.
            reuse_index = (len(docs) == len(old_docs) == old_meta.get("documents")
                           and _shape_matches(old_meta, io.BytesIO(vec_bytes))
                           and all(a["hash"] == b.get("hash") for a, b in zip(docs, old_docs))
                           and (INDEX_DIR / "index.faiss").is_file()
                           and _file_sha(INDEX_DIR / "index.faiss") == old_meta.get("index_sha"))
            if not reuse_index:
                import numpy as np
                old_vectors = np.load(io.BytesIO(vec_bytes), allow_pickle=False)
                for i, old in enumerate(old_docs):
                    if old.get("hash") and i < len(old_vectors):
                        cached[old["hash"]] = old_vectors[i]
    if not docs:
        raise SystemExit("semantic index: nothing to index (no services, code graphs or documents found). Check that "
                         "config/services.yaml lists the app's services with their real paths, then rerun refresh.py; "
                         "for an unusual layout run /setup-context (docs/LAYOUT-RECIPES.md)")
    from embedding_batches import Batches, build_threads, cpu_budget
    todo = [] if reuse_index else list({d["hash"]: d for d in docs if d["hash"] not in cached}.values())
    batch_size = cfg.get("batch_size", 32)
    if type(batch_size) != int or not 1 <= batch_size <= 1024:
        raise ValueError("semantic.batch_size must be between 1 and 1024")
    device = cfg.get("build_device", "cpu")
    token_budget = cpu_budget(cfg) if device == "cpu" else 0
    if not reuse_index:
        faiss = load_faiss()
        import numpy as np
    encoder = session = None
    pending = INDEX_DIR / ".pending"
    if (todo and not full and device == "cpu" and os.environ.get("BROWNFIELD_ENCODER_SESSION")
            and pending.resolve() == pending.absolute() and not any(pending.glob("*.batch"))):
        import embedding_session
        session = embedding_session.request(cfg, profile, EMBED_VERSION, todo, batch_size)
    if todo and session is None:
        if progress:
            print(f"  Loading encoder for {len(todo)}/{len(docs)} documents on {device}", file=sys.stderr, flush=True)
        encoder = model(cfg["model"]) if device == "cpu" else model(cfg["model"], device=device)
    profile = checked_profile(cfg["model"], profile, reused=reuse_index or bool(cached))
    batches = Batches(INDEX_DIR, [cfg["model"], profile, EMBED_VERSION, device, batch_size],
                      cfg.get("checkpoint_windows", 128), resume=not full, token_budget=token_budget)
    threads = None
    if todo:
        if session is not None:
            fresh, threads, batches.encoded, batches.tokens, batches.duplicates = session
        else:
            batches.progress = progress
            with build_threads(device, cfg.get("cpu_threads")) as threads:
                if progress:
                    detail = f", {threads} CPU threads" if threads else ""
                    print(f"  Preparing windows (batch {batch_size}{detail})", file=sys.stderr, flush=True)
                fresh, _ = encode_texts(encoder, [d["text"] for d in todo], batch_size=batch_size, batches=batches)
        for d, vec in zip(todo, fresh):
            cached[d["hash"]] = np.asarray(vec, dtype="float32")
    if encoder_profile(cfg["model"]) != profile:
        raise IndexInconsistent("model changed during semantic build")
    docs_bytes = "".join(json.dumps(d) + "\n" for d in docs).encode("utf-8")
    if reuse_index:
        dimension = old_meta["dim"]
        index_sha = old_meta["index_sha"]
        if _sha(docs_bytes) != old_meta["docs_sha"]:
            write_atomic(docs_path, docs_bytes)
    else:
        if progress:
            print(f"  Writing FAISS index for {len(docs)} documents", file=sys.stderr, flush=True)
        vectors = np.asarray([cached[d["hash"]] for d in docs], dtype="float32")
        dimension = int(vectors.shape[1])
        index = faiss.IndexFlatIP(dimension)
        index.add(vectors)
        index_bytes = faiss.serialize_index(index).tobytes()
        index_sha = _sha(index_bytes)
        buf = io.BytesIO()
        np.save(buf, vectors)
        vec_bytes = buf.getvalue()
        write_atomic(docs_path, docs_bytes)
        write_atomic(vec_path, vec_bytes)
        write_atomic(INDEX_DIR / "index.faiss", index_bytes)
    # Publish metadata last. Readers reject any intermediate mismatched checksums.
    meta = {"model": cfg["model"], "encoder": profile,
            "embed_version": EMBED_VERSION, "dim": dimension, "documents": len(docs),
            "embedded_now": len(todo), "windows_encoded": batches.encoded, "windows_resumed": batches.resumed,
            "duplicate_windows": batches.duplicates, "reused": len(docs) - len(todo), "build_device": device,
            "cpu_batch_tokens": token_budget,
            "cpu_threads": threads, "removed": len(old_ids - {d["id"] for d in docs}),
            "by_type": dict(Counter(d["type"] for d in docs)), "commit": head_commit(), **state,
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "docs_sha": _sha(docs_bytes), "vectors_sha": _sha(vec_bytes), "index_sha": index_sha, "index_reused": reuse_index}
    if session is not None:
        meta["encoder_session"] = True
    elif batches.forwards:
        # Estimated padded positions, distinct from actual input token receipts.
        meta["cpu_batches"] = dict(calls=batches.forwards, padded_tokens=batches.padded_tokens,
                                   peak_tokens=batches.peak_tokens)
    if isinstance(docs, Corpus):
        meta.update(groups_reused=docs.reused, groups_regenerated=docs.regenerated)
        docs.save(meta["docs_sha"])
    write_atomic(meta_path, json.dumps(meta, indent=2))
    batches.clear()
    _loaded.cache_clear()
    return meta


def _read_consistent():
    faiss = load_faiss()
    import numpy as np
    meta_path = INDEX_DIR / "meta.json"
    for attempt in range(4):
        meta_text = meta_path.read_text(encoding="utf-8")
        docs_bytes = (INDEX_DIR / "docs.jsonl").read_bytes()
        index_bytes = (INDEX_DIR / "index.faiss").read_bytes()
        try:
            meta = json.loads(meta_text)
        except ValueError as exc:
            raise IndexInconsistent("unreadable semantic metadata, run refresh.py --stale") from exc
        if not isinstance(meta, dict):
            raise IndexInconsistent("invalid semantic metadata, run refresh.py --stale")
        if meta.get("encoder") != encoder_profile(settings()["model"]):
            raise IndexInconsistent("semantic encoder changed or unknown, run refresh.py --stale")
        if meta.get("embed_version") != EMBED_VERSION or meta.get("model") != settings()["model"]:
            raise IndexInconsistent("semantic model or document format changed, run refresh.py --stale")
        consistent = (meta_path.read_text(encoding="utf-8") == meta_text          # no rebuild landed mid-read
                      and meta.get("docs_sha") == _sha(docs_bytes)
                      and meta.get("index_sha") == _sha(index_bytes))
        if consistent:
            docs = [json.loads(line) for line in docs_bytes.decode("utf-8").splitlines()]
            index = faiss.deserialize_index(np.frombuffer(index_bytes, dtype="uint8"))
            if index.ntotal == len(docs) == meta.get("documents") and index.d == meta.get("dim"):
                return index, docs, meta
        time.sleep(0.5 * (attempt + 1))
    raise IndexInconsistent(f"semantic index files in {rel(INDEX_DIR)}/ do not match each other (a refresh is "
                            "running or a build crashed); run `python tools/context/refresh.py --stale`")


@lru_cache
def _loaded():
    index, docs, meta = _read_consistent()
    return index, docs, meta, BM25([d["text"] for d in docs])


def available() -> bool:
    # meta.json is written last, so an interrupted first build leaves index.faiss without it
    return (INDEX_DIR / "index.faiss").exists() and (INDEX_DIR / "meta.json").exists()


def search(query: str, k: int | None = None, service: str | None = None, types: set[str] | None = None,
           expansions: list[str] | None = None, *, query_vector=None) -> list[dict]:
    """Hybrid search. `expansions` are extra phrasings of the task in code/domain terms (from the builder agent);
    each query is scored dense + BM25 and every ranking is fused with reciprocal rank (k=60)."""
    import numpy as np
    cfg = settings()
    k = k or cfg["top_k"]
    index, docs, meta, bm25 = _loaded()
    queries = [query] + [e for e in (expansions or []) if e.strip()]
    if query_vector is None:
        vectors, _ = encode_texts(model(meta["model"]), queries, cfg["query_prefix"])
    else:
        if len(queries) != 1 or np.shape(query_vector) != (index.d,):
            raise ValueError("incompatible query embedding")
        vectors = [query_vector]
    fused: dict[int, float] = {i: 0.0 for i in range(len(docs))}
    dense: dict[int, float] = {i: 0.0 for i in range(len(docs))}
    lexical = [0.0] * len(docs)
    lexical_rank: dict[int, int] = {}
    for q, vec in zip(queries, vectors):
        scores, ids = flat_search(index, vec)
        qdense = {int(i): float(v) for i, v in zip(ids[0], scores[0])}
        qlex = bm25.scores(q)
        for r, i in enumerate(sorted(qdense, key=qdense.get, reverse=True)):
            fused[i] += 1 / (60 + r)
            dense[i] = max(dense[i], qdense[i])
        for r, i in enumerate(sorted(range(len(docs)), key=lambda i: qlex[i], reverse=True)):
            if qlex[i] <= 0:
                break
            fused[i] += 1 / (60 + r)
            lexical[i] = max(lexical[i], qlex[i])
            lexical_rank[i] = min(lexical_rank.get(i, r + 1), r + 1)
    hits = []
    for i in sorted(fused, key=fused.get, reverse=True):
        d = docs[i]
        if service and d["service"] not in (service, None):
            continue
        if types and d["type"] not in types:
            continue
        hits.append({"id": d["id"], "type": d["type"], "service": d["service"], "title": d["title"],
                     "dense": round(dense[i], 3), "bm25": round(lexical[i], 2), "fused": round(fused[i] * 1000 / len(queries), 2),
                     "lexical_rank": lexical_rank.get(i), "links": d["links"], **({"keys": d["keys"]} if "keys" in d else {})})
        if len(hits) >= k:
            break
    return hits


def _query_identifiers(texts: list[str]) -> set[str]:
    out = set()
    for text in texts:
        for quoted, bare in IDENTIFIER.findall(text):
            out.add(config_key_norm((quoted or bare).rstrip("()")))
    return out


def _exact_match(hit: dict, identifiers: set[str]) -> str | None:
    """The symbol or config key of the hit that the query names verbatim (relaxed: case, `-`, `_`), else None."""
    names = [l["symbol"] for l in hit["links"] if l.get("symbol")] + list(hit.get("keys") or [])
    for name in names:
        norm = config_key_norm(name)
        if norm in identifiers or norm.split(".")[-1] in identifiers:
            return name
    return None


def admission(hit: dict, identifiers: set[str], cfg: dict) -> str | None:
    """Why a hit may become a landing point (exact | semantic | lexical), or None. Exact names are kept whatever the
    dense score; a strong lexical hit needs to sit just under the dense threshold, not anywhere."""
    if _exact_match(hit, identifiers):
        return "exact"
    if hit["dense"] >= cfg["min_dense_score"]:
        return "semantic"
    if (hit.get("lexical_rank") and hit["lexical_rank"] <= cfg["lexical_admit_rank"]
            and hit["dense"] >= cfg["min_dense_score"] - cfg["lexical_dense_margin"]):
        return "lexical"
    return None


def call_peers(docs: list[dict], anchor: str, seen: set[str]) -> list[dict]:
    """Inspect uncommon zero-argument calls in Graphify snippets, never infer an edge.
    Only inspect the in-memory index. Snippets can be truncated or contain comments.
    """
    def body(doc):
        text = doc.get("text", "")
        if doc["type"] == "code" and text.startswith(("method ", "function ")):
            return text.partition("\nCode:")[2]
        return ""

    source = next((body(d) for d in docs if d["id"] == anchor), "")
    calls = list(dict.fromkeys(re.findall(r"\.[A-Za-z_]\w{4,}\(\)", source)))[:3]
    if not calls:
        return []
    # Stop tracking frequent calls. Retain at most one example per file and call.
    matches = {call: {} for call in calls}
    for doc in docs:
        if not matches:
            break
        if not doc.get("links") or not any(call in doc.get("text", "") for call in matches):
            continue
        link = doc["links"][0]
        if not link.get("file") or not link.get("symbol"):
            continue
        snippet = body(doc)
        for call in list(matches):
            if call in snippet:
                matches[call].setdefault(link["file"], link)
                if len(matches[call]) > 6:
                    del matches[call]
    result = []
    for call, files in sorted(matches.items(), key=lambda item: len(item[1])):
        for path, link in files.items():
            if path not in seen:
                result.append({**link, "call": call})
                seen.add(path)
                if len(result) == 3:
                    return result
    return result


def review_alternatives(hits: list[dict], admitted: list[dict], identifiers: set[str], cfg: dict,
                        peers: list[dict], limit: int = 5) -> list[dict]:
    """Use the existing pool without promoting suggestions to seeds. Diversity is opt-in."""
    if cfg.get("review_strategy", "ranked") == "ranked":
        seen = {c["file"] for c in admitted if c.get("file")}
        ranked = []
        for hit in hits:
            if not admission(hit, identifiers, cfg):
                continue
            for link in hit["links"]:
                path = link.get("file")
                if not path or not link.get("symbol") or path in seen:
                    continue
                seen.add(path)
                ranked.append({**{k: link.get(k) for k in ("service", "file", "symbol", "line")},
                               "score": hit["dense"]})
                if len(ranked) == limit:
                    return ranked
        return ranked
    if cfg["review_strategy"] != "experimental":
        raise ValueError("semantic.review_strategy must be ranked or experimental")
    files: dict[str, set[str]] = {}
    for c in admitted + peers:
        if c.get("file"):
            files.setdefault(c["service"], set()).add(c["file"])
    seen = {path for paths in files.values() for path in paths}
    # Reserve at most three slots for ranked files sharing two leading name
    # words (e.g. OrderHistoryService and OrderHistoryMapper). Never infer an edge.
    def prefix(path):
        parts = tokens(Path(path).stem)
        return tuple(parts[:2]) if len(parts) >= 2 else ()

    anchors = {prefix(c["file"]) for c in admitted if c.get("file")} - {()}
    siblings = []
    others = []
    for hit in hits:
        if len(others) >= limit and len(siblings) >= 3:
            break
        if hit["type"] != "code" or not admission(hit, identifiers, cfg):
            continue
        for link in hit["links"]:
            service, path = link["service"], link.get("file")
            if not path or path in seen or not link.get("symbol"):
                continue
            row = {"service": service, "symbol": link["symbol"], "file": path,
                   "line": link.get("line"), "score": hit["dense"]}
            if len(siblings) < 3 and prefix(path) in anchors:
                siblings.append({**row, "reason": "shared file name words"})
            elif len(files.get(service, ())) < 2:
                others.append(row)
            else:
                continue
            seen.add(path)
            files.setdefault(service, set()).add(path)
            break
    return (peers + siblings + others)[:limit]


def exact_query_hit(hit, query):
    """Only the original request may pin an exact API or qualified program symbol."""
    name = query.strip().strip("`").removesuffix("()")
    if hit["type"] == "api":
        return bool(re.fullmatch(r"(GET|POST|PUT|PATCH|DELETE) /\S+", name)
                    and hit["title"].partition(":")[2] == name)
    return (hit["type"] == "code" and "." in name
            and any(link.get("symbol") == name for link in hit["links"]))


def seed_search(query: str, k: int = 10, expansions: list[str] | None = None, *, query_vector=None) -> tuple[list[dict], dict]:
    """Code symbols reached by the top hits: direct code hits, or symbols linked from rules/APIs/topics/config.
    Config hits also yield their file/key (trace `config_candidates`): inspection scope until a human or the
    builder agent approves the key with --seed. Hits are drawn from a pool larger than k and admitted one by one
    (see `admission`); a dropped hit is backfilled by the next rank until k hits are admitted or the pool runs out.
    Also returns the retrieval log: the queries sent to FAISS + BM25, the settings, and every inspected hit with its
    scores and what it produced (recorded in the manifest's `retrieval.semantic_index`)."""
    cfg = settings()
    pool = max(3 * k, k + 20)
    identifiers = _query_identifiers([query] + list(expansions or []))
    out = {}
    config_out: dict[str, dict] = {}
    log = []
    admitted = 0
    hits = search(query, k=pool, expansions=expansions, types=SEED_TYPES,
                  **({"query_vector":query_vector} if query_vector is not None else {}))
    # Stable partition. Never promote a fuzzy match or a query expansion over a named target.
    hits = sorted(hits, key=lambda h: not exact_query_hit(h, query))
    for rank, hit in enumerate(hits):
        if admitted >= k:
            break
        entry = {"rank": rank + 1, "id": hit["id"], "type": hit["type"], "service": hit["service"],
                 "title": hit["title"][:100], "dense": hit["dense"], "bm25": hit["bm25"], "fused": hit["fused"]}
        basis = "exact" if exact_query_hit(hit, query) else admission(hit, identifiers, cfg)
        if basis is None:
            log.append({**entry, "outcome": "dropped: below min_dense_score, no exact or strong lexical match"})
            continue
        admitted += 1
        added = []
        for link in hit["links"]:
            if not link.get("symbol"):                       # a config file/key anchor
                key = f"{link['file']}#{link['key']}"
                if key not in config_out:
                    config_out[key] = {"service": link["service"], "file": link["file"], "line": link.get("line"),
                                       "key": link["key"], "keys": hit.get("keys") or [], "score": hit["dense"],
                                       "rank": rank, "admitted_by": basis}
                    added.append(key)
                continue
            key = f"{link['service']}:{link['symbol']}"
            identity = (key, link.get("file"), link.get("line"))
            if identity not in out:
                out[identity] = {"service": link["service"], "symbol": link["symbol"], "file": link.get("file"),
                            "line": link.get("line"), "score": hit["dense"], "rank": rank,
                            "via": f"{hit['type']} {hit['title'][:70]}", "admitted_by": basis}
                added.append(key)
        outcome = "candidate" if added else ("already a candidate" if hit["links"] else "no linked code")
        log.append({**entry, "outcome": outcome, "admitted_by": basis, "candidates": added})
    _, docs, meta, _ = _loaded()
    trace = {"index": rel(INDEX_DIR), "model": meta["model"], "documents": len(docs),
             "query_prefix": cfg["query_prefix"],
             "queries": [{"role": "task", "text": query}]
                        + [{"role": "expansion", "text": e} for e in (expansions or []) if e.strip()],
             "search": {"k": k, "pool": pool, "types": sorted(SEED_TYPES), "min_dense_score": cfg["min_dense_score"],
                        "lexical_admit_rank": cfg["lexical_admit_rank"], "lexical_dense_margin": cfg["lexical_dense_margin"],
                        "fusion": "FAISS cosine + BM25 per query, RRF k=60",
                        "admission": "exact identifier | dense >= min | BM25 top-N within margin; backfilled"},
             "hits": log,
             "config_candidates": sorted(config_out.values(), key=lambda c: c["rank"])}
    candidates = sorted(out.values(), key=lambda c: (c["rank"], -c["score"]))
    if candidates:
        best = hits[candidates[0]["rank"]]
        peers = []
        if cfg.get("review_strategy") == "experimental" and best["type"] == "code" and best["links"][0].get("graph_node"):
            peers = call_peers(docs, best["id"], {c["file"] for c in candidates})
        alternatives = review_alternatives(hits[len(log):], candidates, identifiers, cfg, peers)
        if alternatives:
            trace["review_only"] = alternatives
    return candidates, trace


def seed_candidates(query: str, k: int = 10, expansions: list[str] | None = None) -> list[dict]:
    return seed_search(query, k=k, expansions=expansions)[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    session = sub.add_parser("session", help="reuse one offline encoder across a local command and its children")
    session.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARG ...]")
    b = sub.add_parser("build")
    b.add_argument("--full", action="store_true", help="re-embed every document (e.g. after changing the model)")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=8)
    s.add_argument("--service")
    s.add_argument("--type", action="append", choices=["code", "rule", "api", "topic", "doc", "service", "config"])
    s.add_argument("--json", action="store_true")
    s.add_argument("--seeds", action="store_true", help="show resolved code seed candidates instead of raw hits")
    s.add_argument("--expand", action="append", default=[],
                   help="extra phrasing in code/domain terms (repeatable), e.g. --expand 'supplier email purchase order submitted'")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.cmd == "session":
        import embedding_session
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("session requires -- COMMAND [ARG ...]")
        return embedding_session.launch(sys.modules[__name__], command)
    if args.cmd == "build":
        meta = build(full=args.full, progress=True)
        print(f"semantic index: {meta['documents']} docs ({meta['embedded_now']} embedded, {meta['reused']} reused, "
              f"{meta['removed']} removed) "
              f"{meta['by_type']} model={meta['model']} dim={meta['dim']} -> {rel(INDEX_DIR)}/")
        return 0
    if not available():
        raise SystemExit("no index; run: python tools/context/semantic_index.py build")
    if args.seeds:
        rows = seed_candidates(args.query, k=args.k, expansions=args.expand)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                print(f"{r['score']:.3f}  {r['service']}:{r['symbol']:<40} via {r['via']}")
        return 0
    hits = search(args.query, k=args.k, service=args.service, types=set(args.type) if args.type else None,
                  expansions=args.expand)
    if args.json:
        print(json.dumps(hits, indent=2))
    else:
        for h in hits:
            links = ", ".join(f"{l['service']}:{l['symbol']}" for l in h["links"][:3])
            print(f"{h['dense']:.3f} dense  {h['bm25']:>5} bm25  [{h['type']:<7}] {h['title'][:70]}" + (f"  -> {links}" if links else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
