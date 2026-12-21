"""
Incydenty (044; CRO-05, CTO-06/07): reguły przejść statusów, zamknięcie z dowodem, maker–checker dla krytycznych,
eskalacja i containment (zawieszenie agenta istniejącym mechanizmem statusu). Zapis przez incidents_repository,
historia w incident_events, powiadomienia przez tabelę notifications (routing po uprawnieniach, nie po rolach).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from repositories import agents_repository as agents_repo
from repositories import ai_systems_repository as systems_repo
from repositories import incidents_repository as repo
from repositories import regulatory_repository as notif_repo

logger = logging.getLogger(__name__)

KIND_INCIDENT = "incident.opened"
KIND_ESCALATED = "incident.escalated"

OPEN_STATUSES = ("open", "investigating", "contained")
TRANSITIONS: dict[str, set[str]] = {
    "open": {"investigating", "contained", "closed", "rejected"},
    "investigating": {"contained", "closed", "rejected"},
    "contained": {"investigating", "closed"},
    "closed": set(),
    "rejected": set(),
}
# kto czyta incydenty: zarządzający + role, które otwierają widoki CRO / CTO / Compliance / Zarządu
READ_PERMISSIONS = frozenset({"incidents.manage", "incidents.close", "risk.assess", "risk.accept", "compliance.validate",
                              "gateways.manage", "decisions.record", "internal_audit.read", "lifecycle.approve_technical"})
TECHNICAL_KINDS = ("security", "availability", "cost", "model_behaviour")
COMPLIANCE_KINDS = ("compliance", "pii")


class IncidentError(Exception):
    def __init__(self, code: str, status: int = 400, **params: Any):
        super().__init__(code)
        self.code, self.status, self.params = code, status, params


def can_read(permissions: frozenset[str] | set[str]) -> bool:
    return bool(READ_PERMISSIONS & set(permissions))


def check_transition(current: str, target: str) -> None:
    if target not in TRANSITIONS.get(current, set()):
        raise IncidentError("transition_not_allowed", 409, current=current, target=target)


async def closure_allowed(incident: Any, user_id: str, tenant_id: str, closure_evidence_id: Optional[str]) -> None:
    """Zamknięcie: critical/major wymaga dowodu z biblioteki (systemu incydentu, jeśli przypisany);
    critical zamyka ktoś inny niż właściciel i zgłaszający (maker–checker), chyba że organizacja demo dopuszcza samoakceptację."""
    if incident["severity"] in ("critical", "major"):
        if not closure_evidence_id:
            raise IncidentError("closure_evidence_required", 422)
        if not await repo.evidence_exists(closure_evidence_id, str(incident["system_id"]) if incident["system_id"] else None):
            raise IncidentError("closure_evidence_not_found", 404)
    if incident["severity"] == "critical":
        settings = await systems_repo.lifecycle_settings(tenant_id)
        allow_self = bool(settings and settings["allow_self_approval"])
        if not allow_self and user_id in {str(incident["owner_user_id"] or ""), str(incident["created_by"] or "")}:
            raise IncidentError("self_closure_forbidden", 403)


async def notify_opened(incident_id: str, incident: Any) -> int:
    """Nowy incydent: Compliance zawsze, ryzyko (risk.assess) przy major/critical, zarząd (decisions.record) przy critical,
    IT (gateways.manage) dla rodzajów technicznych. Jedno powiadomienie na użytkownika."""
    payload = {"audience": "incident", "incident_id": incident_id, "seq": incident["seq"], "title": incident["title"],
               "severity": incident["severity"], "kind": incident["kind"], "system_name": incident["system_name"], "total": 1}
    users: dict[str, Any] = {}
    for u in await notif_repo.users_with_permission("compliance.validate"):
        users[str(u["id"])] = u
    if incident["severity"] in ("critical", "major"):
        for u in await notif_repo.users_with_permission("risk.assess"):
            users[str(u["id"])] = u
    if incident["severity"] == "critical":
        for u in await notif_repo.users_with_permission("decisions.record"):
            users[str(u["id"])] = u
    if incident["kind"] in TECHNICAL_KINDS:
        for u in await notif_repo.users_with_permission("gateways.manage"):
            users[str(u["id"])] = u
    created = 0
    for uid in users:
        if await notif_repo.insert_notification(uid, KIND_INCIDENT, "incident", incident_id, payload):
            created += 1
    return created


async def notify_escalated(incident_id: str, incident: Any, target: str) -> int:
    perm = "decisions.record" if target == "ceo" else "risk.assess"
    payload = {"audience": "incident", "incident_id": incident_id, "seq": incident["seq"], "title": incident["title"],
               "severity": incident["severity"], "kind": incident["kind"], "system_name": incident["system_name"],
               "escalated_to": target, "total": 1}
    created = 0
    for u in await notif_repo.users_with_permission(perm):
        if await notif_repo.insert_notification(str(u["id"]), KIND_ESCALATED, "incident", incident_id, payload):
            created += 1
    return created


async def create(values: dict[str, Any], user_id: Optional[str], user_name: Optional[str], note: Optional[str] = None) -> str:
    """Tworzy incydent (ponawia przy kolizji numeru), zapisuje zdarzenie i powiadomienia."""
    last_exc: Optional[Exception] = None
    incident_id = ""
    for _ in range(3):
        try:
            incident_id = await repo.insert_incident(values, user_id)
            break
        except Exception as exc:                       # UNIQUE (tenant_id, seq) przy równoległym zapisie
            last_exc = exc
            if "incidents_tenant_id_seq_key" not in str(exc):
                raise
    if not incident_id:
        raise last_exc  # type: ignore[misc]
    await repo.insert_event(incident_id, "created", to_status="open", note=note, user_id=user_id, user_name=user_name,
                            payload={"severity": values["severity"], "source": values.get("source", "manual")})
    incident = await repo.get_incident(incident_id)
    try:
        await notify_opened(incident_id, incident)
    except Exception:
        logger.exception("Powiadomienia o incydencie %s nie zapisane", incident_id)
    return incident_id


async def transition(incident: Any, target: str, *, user_id: str, user_name: str, tenant_id: str, note: Optional[str],
                     closure_evidence_id: Optional[str]) -> None:
    current = incident["status"]
    check_transition(current, target)
    if target == "closed":
        await closure_allowed(incident, user_id, tenant_id, closure_evidence_id)
    await repo.set_status(str(incident["id"]), target, closure_note=note if target in ("closed", "rejected") else None,
                          closure_evidence_id=closure_evidence_id if target == "closed" else None,
                          closed_by=user_id if target in ("closed", "rejected") else None)
    await repo.insert_event(str(incident["id"]), "status", from_status=current, to_status=target, note=note,
                            user_id=user_id, user_name=user_name,
                            payload={"closure_evidence_id": closure_evidence_id} if closure_evidence_id else {})


async def escalate(incident: Any, target: str, *, user_id: str, user_name: str, note: Optional[str]) -> None:
    if incident["status"] not in OPEN_STATUSES:
        raise IncidentError("incident_closed", 409)
    await repo.set_escalation(str(incident["id"]), target, user_id)
    await repo.insert_event(str(incident["id"]), "escalated", note=note, user_id=user_id, user_name=user_name,
                            payload={"escalated_to": target})
    try:
        await notify_escalated(str(incident["id"]), incident, target)
    except Exception:
        logger.exception("Powiadomienia o eskalacji %s nie zapisane", incident["id"])


async def contain(incident: Any, agent_id: str, *, user_id: str, user_name: str, note: Optional[str]) -> dict[str, Any]:
    """Zawiesza agenta tym samym mechanizmem co PATCH /agents/{id}/status; status incydentu → contained."""
    if incident["status"] not in OPEN_STATUSES:
        raise IncidentError("incident_closed", 409)
    agent = await agents_repo.get_agent_status(agent_id)
    if not agent:
        raise IncidentError("agent_not_found", 404)
    old = agent["status"]
    if old == "retired":
        raise IncidentError("agent_retired", 409)
    if old != "suspended":
        await agents_repo.update_status(agent_id, "suspended")
    await repo.set_contained_agent(str(incident["id"]), agent_id)
    if incident["status"] != "contained":
        await repo.set_status(str(incident["id"]), "contained")
    await repo.insert_event(str(incident["id"]), "contained", from_status=incident["status"], to_status="contained", note=note,
                            user_id=user_id, user_name=user_name,
                            payload={"agent_id": agent_id, "agent_name": agent["name"], "old_status": old})
    logger.info("Incydent INC-%04d: agent %s zawieszony (%s → suspended) przez %s", incident["seq"], agent["name"], old, user_name)
    return {"agent_id": agent_id, "agent_name": agent["name"], "old_status": old, "new_status": "suspended"}


async def release(incident: Any, *, user_id: str, user_name: str, note: Optional[str]) -> dict[str, Any]:
    agent_id = str(incident["contained_agent_id"] or "")
    if not agent_id:
        raise IncidentError("nothing_to_release", 409)
    agent = await agents_repo.get_agent_status(agent_id)
    if agent and agent["status"] == "suspended":
        await agents_repo.update_status(agent_id, "active")
    await repo.set_contained_agent(str(incident["id"]), None)
    await repo.insert_event(str(incident["id"]), "released", note=note, user_id=user_id, user_name=user_name,
                            payload={"agent_id": agent_id, "agent_name": agent["name"] if agent else None})
    return {"agent_id": agent_id, "agent_name": agent["name"] if agent else None, "new_status": "active"}
