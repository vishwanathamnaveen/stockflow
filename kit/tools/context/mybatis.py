"""Static MyBatis evidence for the service graph. No database or DTD lookups."""
from __future__ import annotations

from collections import Counter, defaultdict
import re
import xml.etree.ElementTree as ET

# Conservative identifier subset. Preserve schemas so reporting.orders and sales.orders stay distinct.
IDENT = r'(?:[A-Za-z_][\w$]*|[`"][\w$]+[`"]|\[[\w$]+\])'
TABLE = re.compile(rf"\b(insert\s+into|merge\s+into|delete\s+from|update|from|join)\s+"
                   rf"({IDENT}(?:\.{IDENT})*)(?![\w.$(])", re.I)
NEXT_TABLE = re.compile(rf"(?:\s+(?:as\s+)?\w+)?\s*,\s*({IDENT}(?:\.{IDENT})*)(?![\w.$(])", re.I)
PACKAGE = re.compile(r"(?m)^\s*package\s+([\w.]+)")
STATEMENTS = {"select", "update", "delete", "insert"}


def sql_text(node, fragments, active=(), budget=None, *, omit_branches=False):
    """Expand local includes. Unresolved, cyclic or dynamic expressions remain visible."""
    if budget is None:
        budget = [64]  # bound repeated include expansion as well as recursion depth
    pieces = [node.text or ""]
    for child in node:
        if omit_branches and child.tag in {"if", "choose", "foreach"}:
            pieces.append(" ")
        elif child.tag != "include":
            pieces.append(sql_text(child, fragments, active, budget, omit_branches=omit_branches))
        else:
            ref = child.get("refid")
            if ref in fragments and ref not in active and len(active) < 8 and budget[0] > 0:
                budget[0] -= 1
                part = sql_text(fragments[ref], fragments, active + (ref,), budget, omit_branches=omit_branches)
                for prop in child.findall("property"):
                    value = prop.get("value", "")
                    if re.fullmatch(r"\w+", value):
                        part = part.replace("${" + prop.get("name", "") + "}", value)
                pieces.append(part)
            else:
                pieces.append("${unresolved}")
        pieces.append(child.tail or "")
    return " ".join(pieces)


def tables(sql):
    # Drop quoted values and comments before matching SQL keywords. A SELECT ... FOR UPDATE
    # lock is not a table write. Do not reuse identifiers built with runtime substitution.
    sql = re.sub(r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    reads, writes = set(), set()
    for match in TABLE.finditer(sql):
        verb, name = match.groups()
        if name.endswith("$") or sql[match.end():].startswith("${"):
            continue
        if verb.lower() == "update" and re.search(r"\bfor\s*$", sql[:match.start()], re.I):
            continue
        dest = reads if verb.lower() in ("from", "join") else writes
        dest.add(re.sub(r'[`"\[\]]', '', name))
        if verb.lower() == "from":
            # Continue only an immediate list of table names, with optional aliases.
            pos = match.end()
            while item := NEXT_TABLE.match(sql, pos):
                if not item[1].endswith("$"):
                    reads.add(re.sub(r'[`"\[\]]', '', item[1]))
                pos = item.end()
    return sorted(reads), sorted(writes)


def mapper_rows(text: str, path: str, methods: dict, namespaces=None) -> list[dict]:
    """Map XML statements by namespace and id. Keep missing methods and nonliteral SQL as review gaps."""
    if re.search(r"<!ENTITY\b", text, re.I):
        raise ValueError("unsupported XML entity declaration")
    root = ET.fromstring(text)
    namespace = root.get("namespace", "").strip()
    if root.tag != "mapper" or not namespace:
        raise ValueError("missing mapper namespace")
    fragments = {f.get("id"): f for f in root.findall("sql") if f.get("id")}
    rows = []
    for node in root:
        if node.tag not in STATEMENTS:
            continue
        name = node.get("id", "")
        statement = f"{namespace}.{name}"
        files = methods.get(statement, [])
        sql = sql_text(node, fragments)
        reads, writes = tables(sql)
        issues = []
        if not files:
            issues.append("namespace not indexed" if namespaces is not None and namespace not in namespaces
                          else "method not indexed")
        elif len(files) > 1:
            issues.append("ambiguous interface method")
        # Never drop possible tables from the impact set. Compare the union with the
        # unconditional SQL skeleton to identify dependencies requiring runtime checks.
        base_reads, base_writes = tables(sql_text(node, fragments, omit_branches=True))
        conditional = sorted((set(reads) - set(base_reads)) | (set(writes) - set(base_writes)))
        if conditional:
            issues.append("conditional table access: " + ", ".join(conditional))
        if "${" in sql or not (reads or writes):
            issues.append("dynamic or unresolved SQL")
        rows.append({"statement": statement, "location": f"{path}#{name}", "reads": reads, "writes": writes,
                     "conditional_tables": conditional, "method_file": files[0] if len(files) == 1 else None, "issues": issues})
    return rows


def collect(service, paths, index, relative):
    methods = defaultdict(list)
    packages = {}
    namespaces = set()
    for symbol in index.product_symbols():
        if symbol.language not in ("java", "kotlin") or symbol.kind not in {"method", "class"}:
            continue
        if symbol.file not in packages:
            package = PACKAGE.search(index.texts[symbol.file])
            packages[symbol.file] = package[1] + "." if package else ""
        qualified = packages[symbol.file] + symbol.qualname
        if symbol.kind == "class":
            namespaces.add(qualified)
        else:
            namespaces.add(qualified.rpartition(".")[0])
            methods[qualified].append(symbol.file)
    rows, checks = [], []
    for path in paths:
        file = relative(path)
        try:
            records = mapper_rows(path.read_text(encoding="utf-8-sig"), file, methods, namespaces)
        except (ValueError, ET.ParseError, OSError, RecursionError):
            records = []
        if not records:
            checks.append({"kind": "mapper_unresolved", "severity": "warning", "services": [service],
                           "message": "Cannot resolve mapper statements in " + file, "evidence": file})
        for row in records:
            rows.append({"service": service, **row})
    counts = Counter(row["statement"] for row in rows)
    for row in rows:
        if counts[row["statement"]] > 1:
            row["issues"].append("multiple XML definitions")
            row["method_file"] = None
        if row["issues"]:
            checks.append({"kind": "mapper_review", "severity": "info", "services": [service],
                           "message": row["statement"] + " — " + ", ".join(row["issues"]),
                           "evidence": row["location"]})
    return rows, checks


def impact(graph, service, direct, touched, entities):
    """Join within a target or across two targets that explicitly declare the same database."""
    names = {t["table"].lower() for t in touched}
    methods = {(s.file, s.qualname) for s in direct}
    result = []
    services = graph.get("services", {})
    database = services.get(service, {}).get("database")
    for row in graph.get("mapper_statements", []):
        if row["service"] != service and not (database and services.get(row["service"], {}).get("database") == database):
            continue
        refs = {t.lower() for t in row["reads"] + row["writes"]}
        qualname = ".".join(row["statement"].split(".")[-2:])
        via_method = (row["method_file"], qualname) in methods
        if not via_method and not refs.intersection(names):
            continue
        result.append({**row, "via": "method" if via_method else "table",
                       "entities": sorted(name for name, table in entities.items() if table.lower() in refs)})
    return result


# These checks are bounded to already indexed JVM source. They provide review leads, not SQL execution proof.
_JAVA_LITERAL = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)
_RECEIVER = re.compile(r'\b(\w+)\s*\.\s*(\w+)\s*\(')


def _calls(index, sym):
    text = index.texts.get(sym.file, "")
    body = "\n".join(text.splitlines()[sym.start-1:sym.end])
    return set(_RECEIVER.findall(_JAVA_LITERAL.sub(" ", body)))


def trace_calls(graph, methods, get_index):
    """Follow a typed call directly or through one imported interface to a matching mapper statement."""
    by_method = defaultdict(list)
    for row in graph.get("mapper_statements", []):
        by_method[row["statement"].rsplit(".", 1)[-1]].append(row)
    found = {}
    ambiguous = set()
    adapter_services = set()
    for caller in methods:
        if caller.language != "java":
            continue
        source = get_index(caller.service)
        text = _JAVA_LITERAL.sub(" ", source.texts.get(caller.file, ""))
        imports = set(re.findall(r"\bimport\s+([\w.]+)\s*;", text))
        for receiver, name in sorted(_calls(source, caller)):
            if name not in by_method:
                continue
            types = set(re.findall(r"\b(\w+)\s+" + re.escape(receiver) + r"\s*[;=,)]", text))
            owners = {item for item in imports if item.rsplit(".", 1)[-1] in types}
            if len(owners) != 1:
                continue
            owner = owners.pop()
            options = []
            for row in by_method[name]:
                namespace = row["statement"].rsplit(".", 1)[0]
                if namespace == owner:
                    options.append((row, None))
                    continue
                # A DAO may dispatch through a typed implementation in the mapper module.
                if row["service"] not in graph.get("services", {}):
                    continue
                # Avoid opening every service index for common method names.
                if row["service"] not in adapter_services and len(adapter_services) >= 3:
                    ambiguous.add(caller.label() + " -> " + name + " (adapter limit)")
                    continue
                adapter_services.add(row["service"])
                idx = get_index(row["service"])
                interface = owner.rsplit(".", 1)[-1]
                interfaces = [s for s in idx.find(interface) if s.kind == "class" and not s.is_test
                              and (pkg := PACKAGE.search(idx.texts.get(s.file, "")))
                              and pkg[1] + "." + s.qualname == owner]
                if len(interfaces) != 1 or not any(s.file == interfaces[0].file
                                                   for s in idx.find(interface + "." + name)):
                    continue
                for target in idx.find(name):
                    if target.is_test or target.kind != "method":
                        continue
                    parent = target.qualname.rsplit(".", 1)[0]
                    if not any(interface in cls.bases and cls.file == target.file for cls in idx.find(parent)):
                        continue
                    impl = _JAVA_LITERAL.sub(" ", idx.texts.get(target.file, ""))
                    if not re.search(r"\bimport\s+" + re.escape(namespace) + r"\s*;", impl):
                        continue
                    mapper = re.escape(namespace.rsplit(".", 1)[-1])
                    inherited = re.search(r"\bextends\s+[\w.]+\s*<[^>{}]*\b" + mapper + r"\b", impl)
                    for field, operation in _calls(idx, target):
                        if operation != name:
                            continue
                        declared = set(re.findall(r"\b(\w+)\s+" + re.escape(field) + r"\s*[;=,)]", impl))
                        if declared == {mapper} or (not declared and inherited):
                            options.append((row, target))
                            break
            if not options:
                continue
            if len(options) != 1 or not options[0][0].get("method_file"):
                ambiguous.add(caller.label() + " -> " + name)
                continue
            row, adapter = options[0]
            found[row["location"]] = dict(service=row["service"], statement=row["statement"],
                location=row["location"], caller=caller.label(), method_file=row["method_file"],
                adapter=adapter.label() if adapter else None, issues=row.get("issues", []))
    return [found[key] for key in sorted(found)], sorted(ambiguous)
