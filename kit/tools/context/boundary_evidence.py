"""Advisory, source-located links. Unresolved bindings never confer edit authority."""
from collections import defaultdict
from pathlib import PurePosixPath as Path
import posixpath
import re

from common import _adapters, is_test_path, language_of, SymbolIndex


def _bound_calls(index):
    """Build once per immutable service index, retaining only unique module matches."""
    if isinstance(index, SymbolIndex) and hasattr(index, "_bound_calls"):
        return index._bound_calls
    modules, paths = defaultdict(set), defaultdict(set)
    py, tree = _adapters()
    def adapter_for(path):
        return tree if tree.language_of(path) else py

    for path in index.texts:
        if not language_of(path):
            continue
        name = Path(path).with_suffix("")
        keys = [name]
        if name.name in adapter_for(path).PACKAGE_ENTRIES:
            keys.append(name.parent)
        for key in keys:
            paths[str(key)].add(path)
            for n in range(len(key.parts)):
                modules["/".join(key.parts[n:])].add(path)
    links = defaultdict(set)
    for path, text in sorted(index.texts.items()):
        language = language_of(path)
        if not language or is_test_path(path) or "import" not in text:
            continue
        adapter = adapter_for(path)
        for module, member, line in adapter.imported_calls(text, language):
            if language_of(module):
                module = str(Path(module).with_suffix(""))
            if module.startswith(("./", "../")):
                local = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
                matches = paths.get(local)
            else:
                matches = modules.get(module)
            if matches and len(matches) == 1 and path not in matches:
                links[next(iter(matches)), member].add((path, line))
    if isinstance(index, SymbolIndex):
        index._bound_calls = links
    return links


def consumers(index, file, line):
    """Review a bound use and at most one containing wrapper. Keep provenance."""
    lines = index.texts.get(file, "").splitlines()
    if not 0 < line <= len(lines):
        return
    prop = re.match(r"\s*(\w+)\s*:", lines[line-1])
    enclosing = getattr(index, "enclosing", lambda *args: None)
    symbol = enclosing(file, line)
    member = prop[1] if prop else symbol.name if symbol else ""
    if not member:
        return
    links = _bound_calls(index)
    visited = {file}
    frontier = [(file, member)]
    for depth in (1, 2):
        todo = []
        for source, operation in frontier:
            for path, n in sorted(links.get((source, operation), [])):
                if path in visited:
                    continue
                visited.add(path)
                yield dict(file=path, line=n, source=source, operation=operation, depth=depth)
                if len(visited) >= 17:
                    return
                wrapper = enclosing(path, n)
                if wrapper and wrapper.kind == "function":
                    todo.append((path, wrapper.name))
        frontier = todo


def storage_paths(route, methods, statements, bindings, sql):
    """Join adapter facts to a bounded call chain, never join on a basename alone."""
    methods = [m for m in methods if not m.is_test]
    qualified = defaultdict(list)
    for statement in statements:
        qualified[statement.get("service"), statement.get("statement"),
                  statement.get("location")].append(statement)
    output = []
    for use in sql:
        path, _, line = use["location"].rpartition(":")
        if not line.isdigit():
            continue
        matches = [m for m in methods if m.file == path and m.label() == use["symbol"]
                   and m.start <= int(line) <= m.end]
        if len(matches) == 1:
            output.append(dict(route=route, caller=use["symbol"], source=use["location"],
                               relation=use["relation"], object=use["object"],
                               evidence="source literal", issues=[]))
    for binding in bindings:
        key = binding["service"], binding["statement"], binding["location"]
        declarations = qualified.get(key, [])
        if len(declarations) != 1 or not binding.get("method_file"):
            continue
        stmt = declarations[0]
        if stmt.get("method_file") != binding["method_file"]:
            continue
        origins = [m for m in methods if m.label() == binding["caller"]]
        if len(origins) != 1:
            continue
        origin = origins[0]
        for category in ("reads", "writes"):
            for obj in stmt.get(category, []):
                output.append(dict(route=route, caller=origin.label(), source=f"{origin.file}:{origin.start}",
                                   adapter=binding.get("adapter"), statement=stmt["location"],
                                   relation=category, object=obj, evidence="bound statement",
                                   conditional=obj in stmt.get("conditional_tables", []),
                                   issues=list(stmt.get("issues", []))))
    return output
