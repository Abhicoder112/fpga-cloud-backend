"""Static import and dependency checks (pure Python: ast + text). They find broken imports in modules
that cannot be imported without FastAPI/Pydantic/SQLAlchemy, and verify every third-party import is
covered by the pinned requirements. They do not import the application."""

import ast
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
INTERNAL = {"app", "tests", "scripts"}
PY_FILES = sorted(p for d in INTERNAL for p in (BACKEND / d).rglob("*.py"))

# import name -> (distribution that provides it, how)
THIRD_PARTY = {
    "fastapi": "fastapi", "starlette": "fastapi", "pydantic": "pydantic", "pydantic_settings": "pydantic-settings",
    "sqlalchemy": "sqlalchemy", "asyncpg": "asyncpg", "jwt": "pyjwt", "httpx": "httpx", "cryptography": "pyjwt",
    "pytest": "pytest", "pytest_asyncio": "pytest-asyncio",
}


def parse(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def top_level_names(path):
    names = set()

    def collect(body):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    names.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, (ast.If, ast.With)):
                collect(node.body)
                collect(getattr(node, "orelse", []))
            elif isinstance(node, ast.Try):
                collect(node.body)
                collect(node.orelse)
                collect(node.finalbody)
                for handler in node.handlers:
                    collect(handler.body)

    collect(parse(path).body)
    return names


def resolve(module):
    base = BACKEND.joinpath(*module.split("."))
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    return None


def test_every_internal_import_resolves_to_a_real_module_and_name():
    problems = []
    for path in PY_FILES:
        for node in ast.walk(parse(path)):
            where = f"{path.relative_to(BACKEND)}:{node.lineno}" if hasattr(node, "lineno") else str(path)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in INTERNAL and resolve(alias.name) is None:
                        problems.append(f"{where}: import {alias.name} does not resolve")
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    problems.append(f"{where}: relative import (not used in this project)")
                    continue
                if node.module.split(".")[0] not in INTERNAL:
                    continue
                target = resolve(node.module)
                if target is None:
                    problems.append(f"{where}: module {node.module} does not exist")
                    continue
                is_package = target.name == "__init__.py"
                defined = top_level_names(target)
                for alias in node.names:
                    if alias.name == "*":
                        problems.append(f"{where}: star import from {node.module}")
                    elif alias.name in defined:
                        continue
                    elif is_package and resolve(f"{node.module}.{alias.name}") is not None:
                        continue  # a submodule, e.g. "from app.api.v1 import projects"
                    else:
                        problems.append(f"{where}: {node.module} defines no name {alias.name!r}")
    assert not problems, "\n".join(problems)


def requirement_names():
    names = set()
    for filename in ("requirements.txt", "requirements-dev.txt"):
        for line in (BACKEND / filename).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "-r")):
                names.add(re.split(r"[\[=<>~! ]", line)[0].lower().replace("_", "-"))
    return names


def test_every_third_party_import_is_covered_by_the_pinned_requirements():
    pins, problems = requirement_names(), []
    stdlib = sys.stdlib_module_names
    for path in PY_FILES:
        for node in ast.walk(parse(path)):
            modules = []
            if isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules = [node.module]
            for module in modules:
                top = module.split(".")[0]
                if top in stdlib or top in INTERNAL:
                    continue
                dist = THIRD_PARTY.get(top)
                if dist is None:
                    problems.append(f"{path.relative_to(BACKEND)}: unknown third-party import {top!r}")
                elif dist not in pins:
                    problems.append(f"{path.relative_to(BACKEND)}: {top!r} needs {dist!r}, which is not pinned")
    assert not problems, "\n".join(problems)


def test_requirements_are_pinned_to_exact_versions():
    exact = re.compile(r"^[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,\-]+\])?==\d+(\.\d+)*$")
    for filename in ("requirements.txt", "requirements-dev.txt"):
        for line in (BACKEND / filename).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "-r")):
                assert exact.match(line), f"{filename}: {line!r} is not an exact == pin"


def test_no_test_module_defines_a_nose_style_setup_or_teardown_function():
    for path in (BACKEND / "tests").rglob("test_*.py"):
        for node in parse(path).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.name not in {"setup", "teardown"}, f"{path.name}: {node.name} would be run by pytest 7 as a hook"
