"""
Widoki ról (krok 1g; plan Ricardo: Risk Intelligence CRO-01, Regulatory Assurance COMP-01, AI Control Centre CTO-01,
Executive Intelligence CEO-01, Governance Oversight BOARD-01).

Workspace to strona startowa roli: zestaw wskaźników i list liczonych z rejestru, akceptacji, oceny, dowodów,
działań, ryzyk i audytu. Dostęp wynika z uprawnień (nie z nazwy roli), więc partner kancelarii z kompletem
uprawnień widzi wszystkie widoki — i może się między nimi przełączać do testów (decyzja Adama 18.12).
"""
from __future__ import annotations

WORKSPACES = ("cro", "compliance", "cto", "ceo", "board")

# Którekolwiek z uprawnień otwiera widok
WORKSPACE_ACCESS: dict[str, frozenset[str]] = {
    "cro": frozenset({"risk.assess", "risk.accept", "lifecycle.approve_risk"}),
    "compliance": frozenset({"compliance.validate", "lifecycle.approve_classification"}),
    "cto": frozenset({"gateways.manage", "lifecycle.approve_technical", "providers.manage", "agents.gateway_settings"}),
    "ceo": frozenset({"risk.accept", "decisions.record"}),
    "board": frozenset({"board.read", "internal_audit.read"}),
}


def available(permissions: frozenset[str] | set[str]) -> list[str]:
    return [w for w in WORKSPACES if WORKSPACE_ACCESS[w] & set(permissions)]


def can_open(workspace: str, permissions: frozenset[str] | set[str]) -> bool:
    return workspace in WORKSPACE_ACCESS and bool(WORKSPACE_ACCESS[workspace] & set(permissions))
