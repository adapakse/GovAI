"""Granica runtime (plan local-gateway, E1.2): logika bramki sięga do stanu platformy wyłącznie przez
runtime.config / runtime.events — dzięki temu ten sam kod działa jako Local Gateway (pakiet konfiguracji
z dysku, lokalny bufor zdarzeń). Bezpośredni dostęp do bazy i Redisa mają tylko implementacje
bazodanowe: database.py, audit_logger.py, oversight.py, redis_client.py (wywoływane z runtime.py)."""
import ast
import pathlib

GATEWAY = pathlib.Path(__file__).resolve().parent.parent
DB_IMPLEMENTATION = {"database.py", "audit_logger.py", "oversight.py", "runtime.py", "redis_client.py"}
# Pomocnicze funkcje kontekstu żądania (contextvar), bez dostępu do bazy.
ALLOWED_FROM_DATABASE = {"is_uuid", "set_request_tenant", "request_tenant_id"}
FORBIDDEN_MODULES = {"asyncpg", "redis", "audit_logger", "oversight"}


def _logic_modules():
    for path in sorted(GATEWAY.rglob("*.py")):
        rel = path.relative_to(GATEWAY)
        if rel.parts[0] == "tests" or rel.name in DB_IMPLEMENTATION:
            continue
        yield rel, ast.parse(path.read_text(encoding="utf-8"))


def test_logic_modules_use_runtime_not_database():
    violations = []
    for rel, tree in _logic_modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if root == "database":
                    names = {a.name for a in node.names} - ALLOWED_FROM_DATABASE
                    if names:
                        violations.append(f"{rel}: from database import {', '.join(sorted(names))}")
                elif root in FORBIDDEN_MODULES:
                    violations.append(f"{rel}: from {node.module} import …")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in FORBIDDEN_MODULES | {"database"}:
                        violations.append(f"{rel}: import {alias.name}")
    assert not violations, "Dostęp do stanu platformy poza runtime:\n" + "\n".join(violations)
