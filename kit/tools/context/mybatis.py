"""Static MyBatis evidence for the service graph. No database or DTD lookups."""
from __future__ import annotations

from collections import defaultdict
import re
import xml.etree.ElementTree as ET

# Conservative identifier subset. Preserve schemas so reporting.orders and sales.orders stay distinct.
IDENT = r'(?:[A-Za-z_][\w$]*|[`"][\w$]+[`"]|\[[\w$]+\])'
TABLE = re.compile(rf"\b(insert\s+into|merge\s+into|delete\s+from|update|from|join)\s+"
                   rf"({IDENT}(?:\.{IDENT})*)(?![\w.$(])", re.I)
NEXT_TABLE = re.compile(rf"(?:\s+(?:as\s+)?\w+)?\s*,\s*({IDENT}(?:\.{IDENT})*)(?![\w.$(])", re.I)
PACKAGE = re.compile(r"(?m)^\s*package\s+([\w.]+)")
STATEMENTS = {"select", "update", "delete", "insert"}


def sql_text(node, fragments, active=(), budget=None):
    """Expand local includes. Unresolved, cyclic or dynamic expressions remain visible."""
    if budget is None:
        budget = [64]  # bound repeated include expansion as well as recursion depth
    pieces = [node.text or ""]
    for child in node:
        if child.tag != "include":
            pieces.append(sql_text(child, fragments, active, budget))
        else:
            ref = child.get("refid")
            if ref in fragments and ref not in active and len(active) < 8 and budget[0] > 0:
                budget[0] -= 1
                part = sql_text(fragments[ref], fragments, active + (ref,), budget)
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


def mapper_rows(text: str, path: str, methods: dict) -> list[dict]:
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
        if len(files) != 1:
            issues.append("no unique interface method")
        if "${" in sql or not (reads or writes):
            issues.append("dynamic or unresolved SQL")
        rows.append({"statement": statement, "location": f"{path}#{name}", "reads": reads, "writes": writes,
                     "method_file": files[0] if len(files) == 1 else None, "issues": issues})
    return rows


def collect(service, paths, index, relative):
    methods = defaultdict(list)
    packages = {}
    for symbol in index.product_symbols():
        if symbol.language not in ("java", "kotlin") or symbol.kind != "method":
            continue
        if symbol.file not in packages:
            package = PACKAGE.search(index.texts[symbol.file])
            packages[symbol.file] = package[1] + "." if package else ""
        methods[packages[symbol.file] + symbol.qualname].append(symbol.file)
    rows, checks = [], []
    for path in paths:
        file = relative(path)
        try:
            records = mapper_rows(path.read_text(encoding="utf-8-sig"), file, methods)
        except (ValueError, ET.ParseError, OSError, RecursionError):
            records = []
        if not records:
            checks.append({"kind": "mapper_unresolved", "severity": "warning", "services": [service],
                           "message": "Cannot resolve mapper statements in " + file, "evidence": file})
        for row in records:
            rows.append({"service": service, **row})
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
