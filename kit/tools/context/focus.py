"""Advisory source search. Never adds paths to an approved change."""
import math
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

_STOP = set("the and for with from this that when into its all are should can let keep make their through any other same only they then have has show use unchanged".split())


def words(text):
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    for word in re.findall(r"[^\W_]+", split.casefold()):
        if len(word) < 3 or word in _STOP:
            continue
        if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        yield word


def corpus(root, paths):
    root = Path(root).resolve()
    for name in sorted(set(paths)):
        path = root / name
        if (not path.is_file() or not path.resolve().is_relative_to(root)
                or path.stat().st_size > 512000):
            continue
        try:
            text = path.read_text(encoding="utf8")
        except UnicodeError:
            continue
        if "\0" not in text:
            yield name, text


class Focus:
    def __init__(self, docs):
        self.docs = {}
        self.df = Counter()
        self.postings = defaultdict(dict)
        # Tokenize repeated fragments once per snapshot, without retaining old source.
        @lru_cache(maxsize=65536)
        def terms(fragment):
            return tuple(words(fragment))
        fragments = re.compile(r"[^\W_]+")
        for name, text in docs:
            lines = text.splitlines()
            found = defaultdict(list)
            for i, line in enumerate(lines):
                for w in {v for f in fragments.findall(line) for v in terms(f)}:
                    found[w].append(i)
            for w, offsets in found.items():
                self.postings[w][name] = offsets
            self.df.update(found.keys())
            self.docs[name] = (set(words(Path(name).stem)), len(lines))
        terms.cache_clear()

    def rank(self, query, limit=5):
        tokens = list(words(query))
        phrases = set(zip(tokens, tokens[1:]))
        q = Counter(tokens)
        weights = {w: math.log1p(len(self.docs)/(1+self.df[w])) * (1+math.log(n))
                   for w,n in q.items() if self.df[w]}
        def value(matches):
            return math.fsum(weights[w] for w in matches)
        rows = []
        candidates = defaultdict(set)
        active = {w: self.postings[w] for w in weights}
        for w in weights:
            for path in active[w]:
                candidates[path].add(w)
        for name, hits in candidates.items():
            stem, length = self.docs[name]
            line_hits = defaultdict(set)
            for w in hits:
                for i in active[w][name]:
                    line_hits[i].add(w)
            matches = sorted(line_hits.items())
            # Prefer concepts used together, not a single frequent mention in a large file.
            local, start = max(((value(set().union(*(x for j,x in matches[k:k+9] if j-i < 9))), -i)
                                for k,(i,_) in enumerate(matches)))
            # Distinct adjacent query concepts in a filename corroborate body hits.
            names = list(words(Path(name).stem))
            pairs = set(zip(names, names[1:])) & phrases
            bonus = value({w for pair in pairs if pair[0] != pair[1] for w in pair if w in hits})
            score = (bonus + local + .5*value(hits) + value(stem & hits)) / (1+.12*math.log1p(length/100))
            rows.append(dict(file=name, line=1-start, score=round(score,4), terms=sorted(hits)))
        rows.sort(key=lambda r: (-r["score"], r["file"]))
        return rows[:limit]


def packet(manifest, ranked, limit=5):
    """Retain corroborated evidence first. Unverified suggestions never expand authority."""
    evidence = manifest.get("edit_evidence") or []
    review = {}
    for row in [*evidence, *ranked]:
        path = row["file"]
        if path not in review:
            if len(review) >= limit:
                continue
            review[path] = {k: row[k] for k in ("file", "line", "via", "cosine") if k in row}
        for item in locations([row]):
            add_location(review[path], item["line"], item.get("via", ""))
    return {"advisory": True, "prior_candidates": manifest.get("edit_candidates", []),
            "review": list(review.values())}


def add_location(row, line, name):
    """Keep up to two additional source locations under the same file budget."""
    other = row.get("alternates", [])
    if (type(line) is int and line > 0 and line != row["line"] and len(other) < 2
            and all(loc["line"] != line for loc in other)):
        row.setdefault("alternates", []).append(dict(line=line, via=name))


def locations(rows):
    """Present a primary location for every file before the alternative sites."""
    yield from rows
    for row in rows:
        for extra in row.get("alternates", []):
            yield dict(file=row["file"], line=extra["line"], via=extra["via"],
                       evidence=row.get("evidence", []))


class SourceSnapshot:
    """One immutable corpus per revision. Rebuild after any source change."""
    def __init__(self, sources):
        self.docs = dict(sources)
        self.index = Focus(self.docs.items())
        self.references = defaultdict(dict)
        for path, text in self.docs.items():
            for n, line in enumerate(text.splitlines(), 1):
                for symbol in _IDENTIFIER.findall(line):
                    refs = self.references[symbol]
                    if len(refs) <= 16:
                        refs[path] = (n,)
        self.references = {s: r for s,r in self.references.items() if 2 <= len(r) <= 16}


_IDENTIFIER = re.compile(r"[^\W\d]\w{5,}")


def architecture_scope(sources, functional, encoder=None, limit=12, *, rankings=None):
    """Reuse a SourceSnapshot across stories on the same revision."""
    snapshot = sources if isinstance(sources, SourceSnapshot) else SourceSnapshot(sources)
    docs, index = snapshot.docs, snapshot.index
    intent = functional["intent"] + " " + functional["surface"]
    target = set(words(intent))
    seeds, broad = rankings or (index.rank(intent, 12), index.rank(functional["query"], 12))
    identifier = _IDENTIFIER

    @lru_cache(maxsize=4096)
    def references(symbol):
        if symbol in snapshot.references and target.intersection(words(symbol)):
            return snapshot.references[symbol]
        return {}

    scores = Counter()
    evidence = {}
    best = {}
    def add(path, line, score, reason):
        scores[path] += score
        if score > best.get(path, -1):
            evidence[path] = dict(file=path, line=line, via=reason)
            best[path] = score
    for group, scale in ((seeds, 1), (broad, .65)):
        for i, row in enumerate(group):
            add(row["file"], row["line"], scale/(1+i*.25), "story")
    votes = {}
    calls = defaultdict(set)
    for row in seeds + broad:
        path, n = row["file"], row["line"]
        block = "\n".join(docs[path].splitlines()[max(0,n-5):n+20])
        for symbol in re.findall(r"([^\W\d]\w{5,})\s*\(", block):
            if 2 <= len(references(symbol)) <= 16:
                calls[symbol].add(path)
    # Follow calls corroborated in independent sources, then adjacent contract types.
    for symbol, origins in calls.items():
        if len(origins) < 2:
            continue
        peers = references(symbol)
        related = defaultdict(set)
        for path, locations in peers.items():
            n = locations[-1]
            lines = docs[path].splitlines()
            window = "\n".join(lines[max(0,n-5):n+8])
            for name in identifier.findall(window):
                if name != symbol and 2 <= len(references(name)) <= 16:
                    related[name].add(path)
        for path, locations in peers.items():
            support = sum(1 for paths in related.values() if path in paths and len(paths)>1)
            add(path, locations[-1], min(3,len(origins))*(.4+.14*min(5,support)),symbol)
        for name, paths in related.items():
            if len(paths) >= 2:
                for path, locations in references(name).items():
                    if Path(path).stem == name:
                        add(path, locations[-1], .65*min(4,len(paths)),name)
    for row in seeds[:6]:
        path, n = row["file"], row["line"]
        lines = docs[path].splitlines()
        for j in range(max(0, n-4), min(len(lines), n+16)):
            for symbol in identifier.findall(lines[j]):
                refs = references(symbol)
                if not 2 <= len(refs) <= 16:
                    continue
                concepts = set(words(symbol))
                if len(concepts) < 2:
                    continue
                weight = len(target & concepts)/(math.sqrt(len(refs))*(1+abs(j+1-n)/20))
                for other, locations in refs.items():
                    if other != path:
                        key = (other, symbol)
                        votes[key] = max(votes.get(key, (0, 0)), (weight, locations[-1]))
    for (path, symbol), (score, line) in sorted(votes.items()):
        add(path, line, score*.25, symbol)
    def order():
        return sorted(scores, key=lambda p: (-scores[p], p))
    pool = list(dict.fromkeys([r["file"] for r in broad[:limit//2]] + order()))[:2*limit]
    if encoder is not None and pool:
        import semantic_index as si
        q, _ = si.encode_texts(encoder, [functional["query"]], si.settings()["query_prefix"])
        def excerpt(path):
            n = evidence[path]["line"]
            return Path(path).stem + "\n" + "\n".join(docs[path].splitlines()[max(0,n-3):n+6])[:900]
        vectors, _ = si.encode_texts(encoder, [excerpt(p) for p in pool], batch_size=4)
        for path, similarity in zip(pool, vectors @ q[0]):
            evidence[path]["cosine"] = round(float(similarity), 4)
            scores[path] += 2*float(similarity)
    protected = [r["file"] for r in broad[:limit//2]]
    chosen = set((protected + [p for p in order() if p not in protected])[:limit])
    return [evidence[p] for p in order() if p in chosen]


def nearby(snapshot, path, line, radius=12, budget=64):
    """Select located, diverse neighbors before reading any destination source."""
    edges = getattr(snapshot, "edges", {})
    if hasattr(edges, "neighbors"):
        return edges.neighbors(path, line=line, radius=radius, budget=budget)
    # Standalone snapshots can expose just a mapping or the local postings.
    from itertools import islice
    return list(islice((e for e in edges[path] if abs(e[0] - line) <= radius), budget)) if path in edges else []


def trace(snapshot, seeds, terms, depth=2, *, max_files=32, max_edges=512):
    """Bound both work and results. An immediate return is not new evidence."""
    from collections import deque
    queue = deque((row["file"], row["line"], 0, "", None, ()) for row in seeds[:64])
    seen, delivered, visited_files = set(), set(), set()
    while queue and len(seen) < 64 and max_edges > 0 and max_files > 0:
        path, n, step, origin, identity, ancestors = queue.popleft()
        state = path, n, origin, identity
        if step >= depth or state in seen:
            continue
        seen.add(state)
        for edge in nearby(snapshot, path, n, budget=min(64, max_edges)):
            max_edges -= 1
            line, symbol, peer, target, name, kind = edge
            if peer == path or peer in ancestors or peer not in snapshot.docs:
                continue
            other = getattr(edge, "identity", None)
            if origin and (origin != symbol or (other and identity and identity != other)):
                continue
            # Crossing from an exact reference to a typed edge (or back)
            # requires the same source location, not just a nearby namesake.
            if origin and not (identity and other) and line != n:
                continue
            hits = terms.intersection(words(symbol))
            # A resolved call can change vocabulary. Allow a continuation
            # only at its actual target, never via an unrelated reference.
            if not hits and not (origin and line == n and not kind.endswith("_reference")):
                continue
            key = (path, symbol, peer, name, kind, other)
            if key in delivered or (peer not in visited_files and len(visited_files) >= max_files):
                continue
            lines = snapshot.docs[peer].splitlines()
            if not 1 <= target <= len(lines) or name not in lines[target-1]:
                continue
            delivered.add(key)
            visited_files.add(peer)
            yield peer, target, name, max(1, min(3, len(hits)))/(step+1), kind
            if step + 1 < depth and len(queue) + len(seen) < 64:
                queue.append((peer, target, step+1, name, other, (*ancestors, path)))


def extend_references(snapshot, functional, rows, extra=3):
    """Corroborate located leads without displacing local evidence or repeating search."""
    terms = set(words(functional["intent"] + " " + functional["surface"]))
    known = {r["file"]: {**r, "evidence": list(r.get("evidence", [])),
                         **({"alternates": list(r["alternates"])} if r.get("alternates") else {})}
             for r in rows}
    found = {}
    kinds = [k + "_reference" for k in snapshot.provider.indexes]
    for row in locations(rows):
        origin = row["file"]
        for edge in snapshot.provider.neighbors(origin, kinds=kinds, line=row["line"], radius=6, budget=24):
            line, label, peer, n, symbol, relation = edge
            overlap = terms.intersection(words(label))
            exact = label == row.get("via")
            if peer == origin or not (exact or (overlap and abs(line - row["line"]) <= 2)):
                continue
            key = (peer, edge.identity)
            score = (1 + len(overlap) + int(exact)) / (1 + abs(line - row["line"]))
            item = found.setdefault(key, dict(file=peer, line=n, via=symbol, score=0, links=set()))
            item["links"].add((origin, relation))
            if score > item["score"]:
                item.update(score=score, line=n)
    # Independent origins matter more than repeated mentions in the same file.
    ranked = sorted(found.values(), key=lambda r: (-len({p for p, _ in r["links"]}),
                    -r["score"], r["file"], r["line"], r["via"]))
    for r in ranked:
        if r["file"] not in known:
            if len(known) >= len(rows) + extra:
                continue
            known[r["file"]] = dict(file=r["file"], line=r["line"], via=r["via"],
                                    score=round(r["score"], 3), evidence=[])
        dest = known[r["file"]]
        add_location(dest, r["line"], r["via"])
        dest["evidence"] = sorted(set(dest["evidence"]) |
                                  {"reference:" + r["via"] + ":" + k for _, k in r["links"]})
    return list(known.values())


def _crossings(snapshot, functional, roots, proof, support):
    """Find omitted declarations and exchange types near bounded source anchors.

    Exact names and independent source occurrences are required. A matching
    filename alone cannot add a sibling. No call or edit is inferred here.
    """
    from common import is_test_path
    if not hasattr(snapshot, "definitions"):
        return
    action = set(words(functional["intent"]))
    terms = action | set(words(functional["surface"]))
    details = terms | set(words(" ".join(functional.get("acceptance", []))))
    # Match inflections and compounds only at token boundaries.
    def stems(term):
        return {term} | {term[:-len(s)] for s in ("ed", "ing", "y", "ure")
                         if term.endswith(s) and len(term) - len(s) >= 4}

    query = set().union(*(stems(t) for t in details))

    intent = set().union(*(stems(t) for t in action))

    def alignment(name, vocabulary=query):
        parts = list(words(name))
        hits, pos = 0, 0
        while pos < len(parts):
            if pos+1 < len(parts) and parts[pos]+parts[pos+1] in vocabulary:
                pos += 2
                hits += 2
            else:
                hits += bool(stems(parts[pos]) & vocabulary)
                pos += 1
        return hits, len(parts)

    @lru_cache(maxsize=128)
    def lines(path):
        return snapshot.docs[path].splitlines()

    def locate(path, n, name, operation=False):
        src = lines(path)
        pattern = re.compile(r"\b" + re.escape(name) + (r"\s*\(" if operation else r"\b"))
        return next((i+1 for i in range(max(0, n-1), min(len(src), n+9))
                     if pattern.search(src[i])), None)

    seen = set()
    for path in roots:
        if is_test_path(path) or not (support[path] & {"query", "intent", "semantic", "anchor"}):
            continue
        n = proof[path][1]
        vicinity = "\n".join(lines(path)[max(0, n-15):n+15])
        names = set(_IDENTIFIER.findall(vicinity))
        names.update(tag.split(":")[1] for tag in support[path] if tag.startswith("definition:"))
        for name in sorted(names):
            if (path, name) in seen:
                continue
            hits, width = alignment(name)
            if hits < 2 or hits * 3 < width * 2 or alignment(name, intent)[0] < 2:
                continue
            seen.add((path, name))
            if len(seen) > 48:
                return
            if name not in snapshot.definitions:
                continue
            peers = snapshot.references[name] if name in snapshot.references else {}
            found = {p: line for p, line in snapshot.definitions[name].items() if not is_test_path(p)}
            # An operation can have declarations and implementations
            # in separate files. Require a call-shaped source location.
            if path in found and len(found) <= 6:
                declarations = (snapshot.definitions.locations(name, 12)
                                if hasattr(snapshot.definitions, "locations") else sorted(found.items()))
                for p, line in declarations:
                    if p not in found:
                        continue
                    if p != path and p not in peers:
                        continue
                    at = locate(p, line, name, operation=True)
                    if at:
                        yield p, at, name, "operation"
            # A unique contract must occur on both sides of a boundary.
            if hits < 3 or len(found) != 1 or path not in peers:
                continue
            owner, start = next(iter(found.items()))
            site = locate(owner, start, name)
            others = [p for p in peers if p != owner and not is_test_path(p)]
            if not site or len(others) < 2 or owner not in peers or path == owner:
                continue
            yield owner, site, name, "exchange"
            for peer in sorted(others):
                # A relevant peer must independently name the same concepts
                # and contain a located reference to the exchanged type.
                score, _ = alignment(Path(peer).stem)
                loc = peers[peer][-1]
                if score >= 3 and locate(peer, loc, name) == loc:
                    yield peer, loc, name, "exchange"


def shortlist(snapshot, functional, semantic="auto", encoder_factory=None, limit=8):
    """Select by evidence strength. A weak shortlist cannot bypass mandatory manifest checks."""
    query = functional["query"]
    terms = set(words(query))
    primary = snapshot.index.rank(query, 12)
    intent = snapshot.index.rank(functional["intent"]+" "+functional["surface"], 12)
    # Incidental matches in acceptance or preservation prose must not crowd
    # out stronger intent matches. Retain sparse results for semantic fallback.
    if any(len(row["terms"]) >= 2 for row in intent):
        intent_terms = set(words(functional["intent"] + " " + functional["surface"]))
        primary = [row for row in primary if intent_terms.intersection(row["terms"])]
    seeds = primary[:6]+intent[:6]
    if not seeds:
        if semantic == "off":
            return [], "no lexical anchors"
        import semantic_index as si

        try:
            if hasattr(snapshot, "encoder_key") and si.available():
                import focus_runtime

                q = focus_runtime.vectors(
                    snapshot, [(si.settings()["query_prefix"], query, "query")], encoder_factory
                )
                hits, _ = si.seed_search(query, k=limit, query_vector=q[0])
            else:
                hits, _ = si.seed_search(query, k=limit)
        except (ImportError, OSError, RuntimeError, ValueError):
            if semantic == "on":
                raise
            return [], "semantic unavailable"
        return [r for r in hits if r.get("file") in snapshot.docs and r.get("line")][:limit], "semantic index"
    scores, proof, support = Counter(), {}, defaultdict(set)
    def vote(path, line, symbol, value, reason):
        if path not in snapshot.docs or reason in support[path]:
            return
        support[path].add(reason)
        scores[path] += value
        if path not in proof or value > proof[path][0]:
            proof[path] = (value, line, symbol)
    anchors = architecture_scope(snapshot, functional, limit=12, rankings=(intent, primary))
    for i, row in enumerate(anchors):
        symbol = row["via"] if row["via"] != "story" else ""
        vote(row["file"], row["line"], symbol, 3/(1+i*.24), "anchor")
    for label, group in (("query",primary), ("intent",intent)):
        for row in group:
            vote(row["file"], row["line"], "", row["score"]/max(group[0]["score"], .001), label)
    # Bridge disjoint service graphs via bounded, exact call and contract references.
    calls = defaultdict(set)
    for anchor in anchors:
        symbol = anchor["via"]
        if symbol != "story" and symbol in snapshot.references and terms.intersection(words(symbol)) and symbol in getattr(snapshot,"definitions", {}):
            calls[symbol].add(anchor["file"])
    for row in seeds:
        path, n = row["file"], row["line"]
        block = "\n".join(snapshot.docs[path].splitlines()[max(0,n-4):n+16])
        for symbol in re.findall(r"([^\W\d]\w{5,})\s*\(", block):
            hits = terms.intersection(words(symbol))
            if len(hits) >= 2 or (hits and symbol in query):
                calls[symbol].add(path)
    definitions = getattr(snapshot, "definitions", {})
    # Match compound identifiers independent of case and word separators.
    compact_query = "".join(words(query))
    for path in snapshot.docs:
        stem = Path(path).stem
        parts = list(words(stem))
        if len(parts) < 2 or "".join(parts) not in compact_query or stem not in snapshot.references:
            continue
        for peer, positions in snapshot.references[stem].items():
            n = positions[-1]
            value = 5 if peer == path else 1.5
            if peer != path and len(terms & set(words(Path(peer).stem))) >= 2:
                value += 4
            vote(peer,n,stem,value, "type:"+stem)
    for symbol, origins in sorted(calls.items()):
        if symbol not in snapshot.references:
            continue
        peers = snapshot.references[symbol]
        count = len(terms.intersection(words(symbol)))
        weight = (min(3,count)+min(2,len(origins)))/math.sqrt(len(peers))
        contracts = defaultdict(set)
        declared = definitions[symbol] if symbol in definitions else {}
        # Multiple origins for a shared call, or a two-word operation matching
        # the request, justify looking up implementations outside the seed service.
        concepts = set(words(symbol))
        linked = (len(origins) >= 2 or (len(concepts) >= 2 and concepts <= terms)
                  or any(r["via"] == symbol for r in anchors))
        if linked:
            for path, line in declared.items():
                if path not in peers:
                    continue
                lines = snapshot.docs[path].splitlines()
                start = next((j for j in range(max(0,line-1), min(len(lines),line+6))
                              if symbol in lines[j]), None)
                if start is None:
                    continue
                vicinity = "\n".join(lines[start:start+4])
                shared = sum(1 for t in set(_IDENTIFIER.findall(vicinity))
                             if t != symbol and t in snapshot.references and
                             len(peers.keys() & snapshot.references[t].keys()) >= 2)
                vote(path,start+1,symbol,1+min(3,shared)+int(concepts <= terms)+min(2,len(origins)-1),
                     "definition:"+symbol)
        for path, locs in peers.items():
            n = locs[-1]
            if path in declared or len(terms.intersection(words(symbol))) >= 2 or len(origins) >= 2:
                vote(path, n, symbol, weight, "call:"+symbol)
            lines = snapshot.docs[path].splitlines()
            for token in _IDENTIFIER.findall("\n".join(lines[max(n-6,0):n+4])):
                if (token != symbol and len(terms.intersection(words(token))) >= 2
                        and len(set(words(token)) & concepts) >= 1):
                    contracts[token].add(path)
        for token, used in contracts.items():
            if len(used) < 2 or token not in snapshot.references:
                continue
            for path, locs in snapshot.references[token].items():
                if Path(path).stem == token:
                    vote(path, locs[-1], token, weight + min(3,len(used)), "contract:"+token)
                    # A call that also shares a named contract across files is
                    # more informative than one matched by operation name alone.
                    for peer in used:
                        vote(peer,peers[peer][-1],symbol,1.5 if len(concepts & terms)>1 else 4,"uses:"+token)
    for path,n,symbol,value,kind in trace(snapshot, seeds, terms):
        prefix = "reference:" if kind.endswith("_reference") else "graph:"
        vote(path,n,symbol,.5*value,prefix+symbol+":"+kind)
    # Discover shared operation and contract references away from the winning line.
    # Keep references separate from calls. Bound both symbol and file fanout.
    from common import is_test_path

    def order():
        return sorted(scores, key=lambda p: (-scores[p], p))

    intent_words = set(words(functional["intent"] + " " + functional["surface"]))
    awarded = set()

    def bridge(paths):
        # An operation mentioned in a story may have multiple sibling entry points.
        # Include strong compound names before following type and operation links.
        @lru_cache(maxsize=128)
        def specificity(parts):
            return sum(
                math.log1p(len(snapshot.docs) / (1 + snapshot.index.df[w]))
                for w in sorted(parts & intent_words)
            )

        ranked = []
        for p, (parts, _) in snapshot.index.docs.items():
            if len(parts & intent_words) >= 2 and not is_test_path(p):
                ranked.append((-specificity(frozenset(parts)), p))
        owners = {}
        for p in snapshot.docs:
            name = Path(p).stem
            owners[name] = None if name in owners else p
        sources = list(dict.fromkeys(paths + [p for _, p in sorted(ranked)[:8]]))
        # Give each path at most one bonus of each kind. Common identifiers
        # must not overpower rarer evidence by accumulating many votes.
        best = {}

        def propose(path, n, name, weight, kind):
            k = (path, kind)
            if k not in best or weight > best[k][0]:
                best[k] = (weight, n, name)

        for path in sources:
            if is_test_path(path):
                continue
            stem = Path(path).stem
            parts = set(words(stem))
            if len(parts & intent_words) >= 3 and stem in snapshot.references:
                loc = snapshot.references[stem].get(path)
                if loc:
                    propose(path, loc[-1], stem, specificity(frozenset(parts)) * 0.55, "compound")
            text = snapshot.docs[path][:64000]
            names = set(_IDENTIFIER.findall(text))
            lines = text.splitlines()
            contracts = []
            for name in names & owners.keys():
                concepts = set(words(name))
                matches = concepts & intent_words
                if (
                    name == stem
                    or not matches
                    or (len(matches) < 2 and not matches.intersection(words(functional["intent"])))
                ):
                    continue
                contracts.append((-specificity(frozenset(concepts)), name))
            for neg, name in sorted(contracts)[:6]:
                if not owners[name] or name not in snapshot.references:
                    continue
                peers = snapshot.references[name]
                owner = owners[name]
                if not 2 <= len(peers) <= 16 or owner not in peers or path not in peers:
                    continue
                loc = peers[path][-1]
                owner_lines = snapshot.docs[owner].splitlines()
                owner_n = peers[owner][-1]
                if not 1 <= owner_n <= len(owner_lines) or name not in owner_lines[owner_n - 1]:
                    continue
                if not 1 <= loc <= len(lines) or name not in lines[loc - 1]:
                    continue
                nearby = set(_IDENTIFIER.findall("\n".join(lines[max(0, loc - 12) : loc + 11])))
                for peer, ns in peers.items():
                    if peer in (path, owner) or is_test_path(peer):
                        continue
                    n = ns[-1]
                    target = snapshot.docs[peer].splitlines()
                    block = "\n".join(target[max(0, n - 5) : n + 4])
                    if not 1 <= n <= len(target) or name not in target[n - 1]:
                        continue
                    shared = nearby.intersection(_IDENTIFIER.findall(block)) - {name}
                    # Confirm a distinct operation at a declared endpoint before
                    # recommending both sides and the exchanged type.
                    for symbol in sorted(shared):
                        if not intent_words.intersection(words(symbol)) or symbol not in definitions:
                            continue
                        decl = definitions[symbol]
                        if (
                            peer not in decl
                            or not 1 <= decl[peer] <= len(target)
                            or abs(decl[peer] - n) > 6
                        ):
                            continue
                        # A shared operation at a located definition is stronger
                        # evidence than naming similarity alone.
                        weight = min(10, -neg * 0.7)
                        propose(owner, peers[owner][-1], name, weight, "shared")
                        propose(peer, n, symbol, weight + 5, "endpoint")
                        propose(
                            path,
                            loc,
                            symbol,
                            weight if len(parts & intent_words) >= 3 else weight * 0.45,
                            "origin",
                        )
                        break
        for (p, kind), (weight, n, name) in best.items():
            if (p, kind) not in awarded:
                vote(p, n, name, weight, kind + ":" + name)
                awarded.add((p, kind))

    bridge(order()[:6])
    strong = [
        p
        for p in order()
        if len(support[p]) >= 2 and any(k.startswith(("call:", "graph:", "contract:")) for k in support[p])
    ]
    reason = "lexical+links" if len(strong) >= 2 else "weak links"
    pool = order()[: 2 * limit]
    covered = set()
    for path in strong[:limit]:
        covered.update(words(Path(path).stem))
        for evidence in support[path]:
            covered.update(words(evidence.partition(":")[2]))
    intent_terms = set(words(functional["intent"]))
    weak = len(strong) < 2 or (
        len(intent_terms) >= 3 and len(covered & intent_terms) * 2 < len(intent_terms)
    )
    if semantic == "on" or (semantic == "auto" and weak):
        import focus_runtime

        try:
            similarities, hits = focus_runtime.rerank(snapshot, query, pool, proof, encoder_factory, limit)
            for path, sim in zip(pool, similarities):
                scores[path] += float(sim)
            added = []
            for i, hit in enumerate(hits):
                path, n = hit.get("file"), hit.get("line")
                if (
                    path not in snapshot.docs
                    or not isinstance(n, int)
                    or not 1 <= n <= len(snapshot.docs[path].splitlines())
                ):
                    continue
                vote(path, n, hit.get("symbol", ""), 3 / (1 + i * 0.25), "semantic")
                added.append(dict(file=path, line=n))
            if added:
                bridge([r["file"] for r in added[:4]])
                for path, n, symbol, value, kind in trace(snapshot, added[:4], terms):
                    vote(path, n, symbol, 0.5 * value, "linked:" + symbol + ":" + kind)
            reason = "semantic" if focus_runtime.si.available() else "semantic rerank"
        except (ImportError, OSError, RuntimeError, ValueError):
            if semantic == "on":
                raise
            reason = "semantic unavailable"
    elif semantic == "off":
        reason = "semantic off"
    # Run after reranking to reuse all existing semantic vectors. Only one
    # bonus per path, regardless of repeated mentions.
    ranked = order()
    boost = scores[ranked[min(3, len(ranked)-1)]]
    sites = defaultdict(list)
    for p, n, name, role in _crossings(snapshot, functional, ranked[:6], proof, support):
        if not sites[p] and p in proof:
            _, original, symbol = proof[p]
            if symbol:
                sites[p].append((original, symbol, "original"))
        value = 0 if any(s[2] != "original" for s in sites[p]) else boost
        sites[p].append((n, name, role))
        vote(p, n, name, value, role + ":" + name)
    ranked = order()
    cutoff = min(scores[ranked[0]] * .28, scores[ranked[len(ranked)//2]] if len(ranked)<5 else scores[ranked[3]])
    result = []
    for path in ranked[:limit]:
        if scores[path] < cutoff and len(result) >= 2:
            break
        _,n,symbol = proof[path]
        # Prefer the actual operation over an incidental type reference.
        for line, name, role in sites[path]:
            if role == "operation":
                n, symbol = line, name
                break
        row = dict(file=path, line=n, via=symbol, score=round(scores[path],3),
                   evidence=sorted(support[path]))
        for line, name, role in sorted(sites[path], key=lambda item: item[2] != "operation"):
            add_location(row, line, name)
        result.append(row)
    return result, reason


def compact(rows, docs, reason, ledger=None):
    """Use shortest unambiguous suffixes and exact, bounded ranges."""
    paths = list(docs)
    review = []
    for row in locations(rows):
        path, n = row["file"], row["line"]
        if path not in docs or not isinstance(n, int):
            continue
        lines = docs[path].splitlines()
        if not 1 <= n <= len(lines):
            continue
        start, end = max(n-3,1), min(n+6,len(lines))
        if ledger and ledger.read(path,start,end).get("unchanged"):
            continue
        parts = Path(path).parts
        for size in range(1,len(parts)+1):
            suffix = "/".join(parts[-size:])
            if sum(p == suffix or p.endswith("/"+suffix) for p in paths) == 1:
                break
        symbol = row.get("via","")
        review.append([suffix,start,end,symbol] if symbol else [suffix,start,end])
    return {"advisory":True,"search":reason,"review":review}
