"""Trace direct F5TTS calls in a Python source file. No imports or execution of analyzed code."""

import ast
import re


def names_bound(node):
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            yield child.id
        elif isinstance(child, ast.arg):
            yield child.arg
        elif isinstance(child, ast.alias):
            yield child.asname or child.name.split(".")[0]
        elif isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child.name
        elif isinstance(child, ast.ExceptHandler) and child.name:
            yield child.name


def inspect_code(code):
    try:
        root = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return {"status": "parse_error"}
    imported = False
    evidence = []

    def visit(body, bindings, global_scope=False):
        nonlocal imported
        funcs = []

        def resolve(expr):
            if isinstance(expr, ast.Name):
                return bindings.get(expr.id)
            if isinstance(expr, ast.Attribute):
                obj = resolve(expr.value)
                if obj and (obj[0], expr.attr) in {("package", "api"), ("api", "F5TTS")}:
                    return ("api" if expr.attr == "api" else "class", obj[1])
            if isinstance(expr, ast.Call):
                f = resolve(expr.func)
                if f and f[0] == "class":
                    return ("object", f[1], expr.lineno)
            return None

        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.append(stmt)
                bindings.pop(stmt.name, None)
                continue
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for a in stmt.names:
                    key = a.asname or a.name.split(".")[0]
                    bindings.pop(key, None)
                    if isinstance(stmt, ast.Import):
                        kind = ("api" if a.asname else "package") if a.name == "f5_tts.api" else None
                    elif not stmt.level:
                        kind = {("f5_tts.api", "F5TTS"): "class", ("f5_tts", "api"): "api"}.get(
                            (stmt.module, a.name)
                        )
                    else:
                        kind = None
                    if kind:
                        imported = True
                        bindings[key] = (kind, stmt.lineno)
                continue
            if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Return)):
                value = stmt.value
                if value is None:
                    continue
                if isinstance(value, ast.Await):
                    value = value.value
                if (
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Attribute)
                    and value.func.attr == "infer"
                ):
                    obj = resolve(value.func.value)
                    if obj and obj[0] == "object":
                        evidence.append([obj[1], obj[2], value.lineno])
                binding = resolve(value)
                for name in names_bound(stmt):
                    bindings.pop(name, None)
                if binding and isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                    for t in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                        if isinstance(t, ast.Name):
                            bindings[t.id] = binding
            else:
                for name in names_bound(stmt):
                    bindings.pop(name, None)
        if global_scope:
            for func in funcs:
                # Arguments and local writes shadow global instances even before the first assignment.
                shadow = set(names_bound(func))
                visit(func.body, {k: v for k, v in bindings.items() if k not in shadow})

    try:
        visit(root.body, {}, True)
    except RecursionError:
        return {"status": "parse_error"}
    if evidence:
        return {"status": "inference", "lines": evidence[0]}
    return {"status": "import_only" if imported else "no_match"}


def python_paths(info):
    """Select a declared entry and a small number of relevant modules, using safe relative paths."""
    paths = {
        e["rfilename"]
        for e in info.get("siblings") or []
        if isinstance(e, dict) and isinstance(e.get("rfilename"), str)
    }
    card = info.get("cardData")
    declared = card.get("app_file") if isinstance(card, dict) else None
    order = [declared, "app.py"]
    if "Dockerfile" in paths:
        order += ["tts/gradio_api.py", "gradio_api.py", "gradio_app.py", "main.py"]
    order += sorted(
        path
        for path in paths
        if re.search(r"(?:^|/)(?:main|demo|inference|infer_cli|[a-z0-9_-]*f5[a-z0-9_-]*)\.py$", path, re.I)
    )
    chosen = []
    for path in order:
        if (
            isinstance(path, str)
            and path not in chosen
            and (not paths or path in paths)
            and re.fullmatch(r"(?:[\w-]+/){0,6}[\w-]+\.py", path, re.ASCII)
        ):
            chosen.append(path)
    return chosen[:3]
