"""
Cykl życia systemu AI (034) — czysta logika bez SQL: przejścia etapów, migawka bramek z szablonu,
zaliczanie decyzji, maker–checker. Router (routers/ai_systems.py) składa to z repozytorium.

Etapy: proposed → assessment → pilot → production; z assessment/pilot/production możliwe rejected
(odmowa przy bramce) i retired (status operacyjny). Wniosek o pilota składa się z proposed/assessment
(i z rejected — ponowne podejście), wniosek o produkcję z pilot (albo z assessment, gdy szablon pilota
jest pusty — lekka ścieżka kancelarii). Zmiana pól istotnych paszportu cofa pilot/production do assessment.
"""
from __future__ import annotations

from typing import Any, Optional

STAGES = ("proposed", "assessment", "pilot", "production", "rejected", "retired")
TARGETS = ("pilot", "production")
DECISIONS = ("approve", "reject", "return", "reservation")

# etap bieżący → dozwolone etapy docelowe wniosku
ALLOWED_TARGETS: dict[str, tuple[str, ...]] = {
    "proposed": ("pilot", "production"),
    "assessment": ("pilot", "production"),
    "rejected": ("pilot", "production"),
    "pilot": ("production",),
    "production": (),
    "retired": (),
}


def can_request(current_stage: str, target: str, pilot_gates_empty: bool) -> bool:
    """Czy z etapu current_stage wolno wnioskować o target. Produkcja wprost z proposed/assessment/rejected
    tylko, gdy szablon pilota jest pusty (organizacja nie wymaga pilota)."""
    if target not in ALLOWED_TARGETS.get(current_stage, ()):
        return False
    if target == "production" and current_stage in ("proposed", "assessment", "rejected") and not pilot_gates_empty:
        return False
    return True


def snapshot_gates(template_gates: list[dict]) -> list[dict]:
    """Migawka bramek szablonu do wniosku: stan i licznik zatwierdzeń."""
    out = []
    for g in template_gates or []:
        out.append({
            "gate": str(g.get("gate")), "permission": str(g.get("permission")),
            "min_approvals": max(1, int(g.get("min_approvals") or 1)),
            "approvals": 0, "status": "pending", "approved_by": [],
        })
    return out


def find_gate(gates: list[dict], name: str) -> Optional[dict]:
    return next((g for g in gates if g.get("gate") == name), None)


def self_approval_conflict(user_id: str, requested_by: Optional[str], owner_user_id: Optional[str],
                           allow_self_approval: bool) -> bool:
    """Maker–checker: wnioskodawca i właściciel biznesowy systemu nie zatwierdzają własnego wniosku
    (chyba że organizacja demo dopuściła samoakceptację)."""
    if allow_self_approval:
        return False
    return user_id in {str(requested_by or ""), str(owner_user_id or "")}


def apply_decision(gates: list[dict], gate_name: str, decision: str, user_id: str) -> tuple[list[dict], str]:
    """Nanosi decyzję na migawkę bramek. Zwraca (bramki, status wniosku): pending | approved | rejected | returned.
    Ta sama osoba liczy się przy bramce raz; zastrzeżenie (reservation) nie zmienia liczników."""
    gates = [dict(g) for g in gates]
    gate = find_gate(gates, gate_name)
    if gate is None:
        raise ValueError("gate_not_found")
    if decision == "reject":
        gate["status"] = "rejected"
        return gates, "rejected"
    if decision == "return":
        gate["status"] = "returned"
        return gates, "returned"
    if decision == "approve":
        approved_by = list(gate.get("approved_by") or [])
        if user_id not in approved_by:
            approved_by.append(user_id)
        gate["approved_by"] = approved_by
        gate["approvals"] = len(approved_by)
        if gate["approvals"] >= int(gate.get("min_approvals") or 1):
            gate["status"] = "approved"
    # reservation: tylko wpis w decyzjach
    all_done = all(g.get("status") == "approved" for g in gates)
    return gates, ("approved" if all_done else "pending")


def stage_after(request_status: str, target: str, current_stage: str) -> Optional[str]:
    """Etap systemu po zmianie statusu wniosku; None = bez zmiany."""
    if request_status == "approved":
        return target
    if request_status == "rejected":
        return "rejected" if target == "pilot" or current_stage in ("proposed", "assessment") else "pilot"
    if request_status == "returned":
        return "assessment"
    return None


def user_can_decide(gate: dict, permissions: Any) -> bool:
    return str(gate.get("permission")) in set(permissions or ())
