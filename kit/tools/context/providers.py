"""Read-only, revision-bound graph queries. Imported references are never calls."""

from collections import defaultdict
from hashlib import sha256
import json
import re


def _scip(data, descriptor):
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    pool = descriptor_pool.DescriptorPool()
    for file in descriptor_pb2.FileDescriptorSet.FromString(descriptor).file:
        pool.Add(file)
    index = message_factory.GetMessageClass(
        pool.FindMessageTypeByName("scip.Index")
    ).FromString(data)
    for doc in index.documents:
        for occ in doc.occurrences:
            if not occ.symbol:
                continue
            if occ.HasField("single_line_range"):
                line = occ.single_line_range.line
            elif occ.HasField("multi_line_range"):
                line = occ.multi_line_range.start_line
            elif len(occ.range) in (3, 4):
                line = occ.range[0]
            else:
                continue
            yield doc.relative_path, line + 1, occ.symbol, bool(occ.symbol_roles & 1)


def _read(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("invalid provider path")
    return path.read_bytes()


def _load(root, cfg, snap):
    raw = _read(root, cfg["path"])
    meta = json.loads(_read(root, cfg["metadata"]))
    if (
        meta["version"] != 1
        or not cfg["toolchain"]
        or meta["toolchain"] != cfg["toolchain"]
        or meta["sha256"] != sha256(raw).hexdigest()
        or not isinstance(meta["files"], dict)
    ):
        raise ValueError("invalid provenance")
    if cfg["kind"] == "scip":
        descriptor = _read(root, cfg["descriptor"])
        if sha256(descriptor).hexdigest() != meta["descriptor_sha256"]:
            raise ValueError("descriptor changed")
        from google.protobuf.message import DecodeError

        try:
            rows = list(_scip(raw, descriptor))
        except DecodeError as error:
            raise ValueError("invalid SCIP binary") from error
    else:
        rows = json.loads(raw)["occurrences"]
    definitions, references = defaultdict(list), defaultdict(list)
    skipped = 0
    sources = {}
    for path, line, identity, definition in rows:
        if (
            not isinstance(identity, str)
            or not identity
            or type(line) is not int
            or type(definition) is not bool
            or not isinstance(path, str)
        ):
            raise ValueError("invalid occurrence")
        if path not in snap.hashes or snap.hashes[path] != meta["files"].get(path):
            skipped += 1
            continue
        if path not in sources:
            sources[path] = snap.docs[path].splitlines()
        if not 1 <= line <= len(sources[path]):
            raise ValueError("invalid location")
        key = (path if identity.startswith("local ") else "", identity)
        (definitions if definition else references)[key].append((path, line))
    return definitions, references, skipped, meta, sources


class Graph:
    """Composite provider. The local graph remains available for partial coverage."""

    def __init__(self, snap):
        self.snap = snap
        self.local = snap.edges
        self.links = defaultdict(list)
        self.coverage = []
        self.identities = {}
        self.revision = snap.epoch

    def resolve(self, symbol):
        if isinstance(symbol, tuple):
            return list(self.identities.get(symbol, ([], []))[0])
        return list(self.snap.definitions[symbol].items())

    def refs(self, symbol):
        if isinstance(symbol, tuple):
            return list(self.identities.get(symbol, ([], []))[1])
        return [(p, n) for p, ns in self.snap.references[symbol].items() for n in ns]

    def source_spans(self, path, line, symbol):
        from retrieval import _span

        return _span(path, self.snap.docs[path].splitlines(), line, symbol)

    def neighbors(self, path, direction=None, kinds=None, budget=64):
        from itertools import islice, chain

        edges = chain(self.links.get(path, ()), self.local[path])
        return list(
            islice(
                (
                    e
                    for e in edges
                    if (not direction or e[-1].startswith(direction + ":"))
                    and (kinds is None or e[-1].split(":", 1)[-1] in kinds)
                ),
                max(0, budget),
            )
        )

    def __getitem__(self, path):
        return self.links.get(path, []) + self.local[path]

    def __contains__(self, path):
        return path in self.links or path in self.local

    def supplement(self, kind, definitions, references, skipped, sources):
        for key in definitions.keys() | references.keys():
            self.identities[(kind, *key)] = (
                definitions.get(key, []),
                references.get(key, []),
            )
        unresolved = 0
        for key, uses in references.items():
            targets = definitions.get(key, [])
            if len(targets) != 1 or len(uses) > 64:
                unresolved += len(uses)
                continue
            path, line = targets[0]
            words = re.findall(r"[^\W\d]\w*", key[1])
            source = sources[path][line - 1]
            names = set(re.findall(r"[^\W\d]\w*", source))
            label = next((w for w in reversed(words) if w in names), None)
            if not label:
                unresolved += len(uses)
                continue
            for peer, n in uses:
                if label not in re.findall(r"[^\W\d]\w*", sources[peer][n - 1]):
                    unresolved += 1
                    continue
                self.links[path].append(
                    [line, label, peer, n, label, "in:" + kind + "_reference"]
                )
                self.links[peer].append(
                    [n, label, path, line, label, "out:" + kind + "_reference"]
                )
        self.coverage.append(
            dict(
                kind=kind,
                skipped=skipped,
                unresolved=unresolved,
                definitions=sum(map(len, definitions.values())),
                references=sum(map(len, references.values())),
                capabilities=["definitions", "references"],
            )
        )


def attach(snap, root, configs):
    graph = Graph(snap)
    fingerprints = []
    loaded = set()
    for cfg in configs if isinstance(configs, list) else [None]:
        kind = cfg.get("kind") if isinstance(cfg, dict) else None
        if kind not in ("scip", "codegraph", "spannercg") or kind in loaded:
            graph.coverage.append(dict(kind="unknown", unavailable=True))
            continue
        try:
            defs, refs, skipped, meta, sources = _load(root, cfg, snap)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            ImportError,
            OverflowError,
        ):
            graph.coverage.append(dict(kind=kind, unavailable=True))
            continue
        graph.supplement(kind, defs, refs, skipped, sources)
        loaded.add(kind)
        fingerprints.append(meta)
    if graph.coverage:
        snap.epoch = graph.revision = sha256(
            json.dumps(
                [snap.epoch, graph.coverage, fingerprints], sort_keys=True
            ).encode()
        ).hexdigest()
    snap.provider = snap.edges = graph
