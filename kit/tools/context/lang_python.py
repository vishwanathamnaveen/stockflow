"""Symbol extraction for Python with the standard library `ast` (exact, no grammar package needed).

Yields the same facts as tools/context/lang_treesitter.py for every other language: module-level functions,
classes and their methods, with line ranges (decorators included), referenced identifiers, string constants,
decorators, signature, docstring, bases and annotated class attributes. SQLAlchemy-style `__tablename__` is read
here too because it is plain Python, not a framework convention.
"""
from __future__ import annotations

import ast


def _collect(node: ast.AST) -> tuple[set[str], set[str]]:
    refs, strings = set(), set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            refs.add(child.id)
        elif isinstance(child, ast.Attribute):
            refs.add(child.attr)
        elif isinstance(child, ast.keyword) and child.arg:
            refs.add(child.arg)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str) and len(child.value) < 80:
            strings.add(child.value)
    return refs, strings


def _entry(node: ast.AST, qualname: str, kind: str) -> dict:
    refs, strings = _collect(node)
    decorators = [ast.unparse(d) for d in getattr(node, "decorator_list", [])]
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    bases, fields = [], {}
    if isinstance(node, ast.ClassDef):
        bases = [ast.unparse(b) for b in node.bases]
        signature = f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
        for item in node.body:
            if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                fields[item.target.id] = ast.unparse(item.annotation)
    else:
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
        signature = f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"
    return {"qualname": qualname, "kind": kind, "start": start, "end": node.end_lineno or node.lineno,
            "refs": refs - {qualname.rsplit(".", 1)[-1]}, "strings": strings, "decorators": decorators,
            "signature": signature, "docstring": ast.get_docstring(node) or "", "bases": bases, "fields": fields}


def extract(text: str, language: str = "python") -> dict:
    """Returns {"symbols", "module_doc", "class_fields", "tables"}; empty on a syntax error (never a guess)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {"symbols": [], "module_doc": "", "class_fields": {}, "tables": {}, "error": "syntax error"}
    symbols, class_fields, tables = [], {}, {}

    def visit_class(node, name):
        entry = _entry(node, name, "class")
        symbols.append(entry)
        class_fields[name] = list(entry["fields"])
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(_entry(item, f"{name}.{item.name}", "method"))
            elif isinstance(item, ast.ClassDef):
                visit_class(item, f"{name}.{item.name}")
            elif isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant):
                if any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in item.targets):
                    tables[name] = item.value.value

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(_entry(node, node.name, "function"))
        elif isinstance(node, ast.ClassDef):
            visit_class(node, node.name)
    return {"symbols": symbols, "module_doc": ast.get_docstring(tree) or "", "class_fields": class_fields,
            "tables": tables}


def imported_models(text, ranges):
    """Yield statically imported class references within the requested source lines."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return
    bindings = {}
    for item in tree.body:
        if isinstance(item, ast.ImportFrom) and item.module and not item.level:
            for part in item.names:
                bindings[part.asname or part.name] = item.module + "." + part.name
        elif isinstance(item, ast.Import):
            for part in item.names:
                bindings[part.asname or part.name.split(".")[0]] = part.name if part.asname else part.name.split(".")[0]
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Attribute, ast.Name)) or not isinstance(node.ctx, ast.Load):
            continue
        if not any(start <= node.lineno <= end for start, end in ranges):
            continue
        names = []
        expr = node
        while isinstance(expr, ast.Attribute):
            names.append(expr.attr)
            expr = expr.value
        if isinstance(expr, ast.Name) and expr.id in bindings:
            yield ".".join([bindings[expr.id], *reversed(names)]), node.lineno


PACKAGE_ENTRIES = {"__init__"}


def imported_calls(text, language=None):
    """Yield top-level import bindings actually used as calls, excluding shadowed names."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return
    bindings = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module and not stmt.level:
            for part in stmt.names:
                bindings[part.asname or part.name] = stmt.module + "." + part.name
        elif isinstance(stmt, ast.Import):
            for part in stmt.names:
                root = part.name.split(".")[0]
                bindings[part.asname or root] = part.name if part.asname else root
    if not bindings:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.arg):
            bindings.pop(node.arg, None)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bindings.pop(node.id, None)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings.pop(node.name, None)
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = ast.unparse(call.func)
        root, _, tail = name.partition(".")
        if root in bindings:
            resolved = ".".join(filter(None, [bindings[root], tail]))
            module, _, member = resolved.rpartition(".")
            if module and member.isidentifier():
                yield module.replace(".", "/"), member, call.lineno
