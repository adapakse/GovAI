"""
Tożsamości agentów (051): efektywne uprawnienia agenta (mapowanie dostępu), ocena najmniejszych uprawnień,
reguły rozszerzenia dostępu z akceptacją (maker–checker) i przypomnienia o rotacji kluczy.

Rozszerzenie dostępu (wymaga akceptacji drugiej osoby, gdy access.require_approval obejmuje agenta):
  * aktywacja klucza API agenta (nowy klucz albo reaktywacja zawieszonego),
  * nowe modele / nowy model domyślny spoza dozwolonych,
  * łagodniejszy tryb PII (block → mask → audit).
Zawężenie (unieważnienie i zawieszenie klucza, usunięcie modeli, ostrzejszy tryb PII) działa natychmiast.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from repositories import access_repository as repo
from repositories import regulatory_repository as notif_repo
from services import settings_service

SENSITIVITY_ORDER = {"public": 0, "internal": 1, "confidential": 2, "privileged": 3}
PII_STRICTNESS = {"block": 2, "mask": 1, "audit": 0}          # większa liczba = ostrzej
NOTIFY_KIND_ROTATION = "access.key_rotation"


async def requires_approval(stage: Optional[str]) -> bool:
    """production (domyślnie): agent systemu w etapie produkcja w organizacji, która EGZEKWUJE cykl życia — systemy
    sprzed cyklu życia dostały etap production z migracji (034), więc bez egzekwowania etap nie jest decyzją i wymóg
    objąłby każdego agenta (zgodność wsteczna: Worktrips, organizacje bez cyklu życia). always / never — jak w nazwie."""
    mode = settings_service.get_str("access.require_approval", "production")
    if mode == "never":
        return False
    if mode == "always":
        return True
    return stage == "production" and await repo.lifecycle_enforced()


def model_expansion(current_allowed: list[str], current_default: Optional[str], new_allowed: Optional[list[str]],
                    new_default: Optional[str]) -> dict[str, Any]:
    """Które modele zmiana DODAJE (rozszerzenie). Model domyślny jest zawsze dozwolony w bramce."""
    have = set(current_allowed or []) | ({current_default} if current_default else set())
    want = set(new_allowed if new_allowed is not None else current_allowed or [])
    if new_default:
        want.add(new_default)
    return {"added": sorted(want - have)}


def pii_loosened(current: Optional[str], new: Optional[str]) -> bool:
    if not new or new == current:
        return False
    return PII_STRICTNESS.get(new, 0) < PII_STRICTNESS.get(current or "mask", 1)


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def key_status(k: Any) -> str:
    if k["revoked_at"] is not None:
        return "revoked"
    if k["approval_status"] == "pending":
        return "pending"
    if k["approval_status"] == "rejected":
        return "rejected"
    if k["suspended_at"] is not None:
        return "suspended"
    now = datetime.now(timezone.utc)
    if k["expires_at"] is not None and k["expires_at"] <= now:
        return "rotated" if k["rotated_at"] is not None else "expired"
    if not k["active"]:
        return "revoked"
    return "rotating" if k["rotated_at"] is not None else "active"


def key_dict(k: Any) -> dict[str, Any]:
    return {"id": str(k["id"]), "type": "api_key", "name": k["name"], "prefix": k["key_prefix"],
            "agent_id": str(k["agent_id"]) if k["agent_id"] else None, "agent_name": k["agent_name"],
            "status": key_status(k), "pilot": bool(k["pilot"]), "attribution": k["attribution"] or {},
            "environment": k["environment"], "owner_user_id": str(k["owner_user_id"]) if k["owner_user_id"] else None,
            "owner_name": k["owner_name"], "expires_at": _iso(k["expires_at"]), "last_used_at": _iso(k["last_used_at"]),
            "created_at": _iso(k["created_at"]), "rotated_at": _iso(k["rotated_at"]),
            "rotated_from_id": str(k["rotated_from_id"]) if k["rotated_from_id"] else None,
            "direct": bool(k["direct"]) if "direct" in k.keys() else True}


def credential_dict(c: Any) -> dict[str, Any]:
    return {"id": str(c["id"]), "type": c["kind"], "name": c["name"], "status": c["status"],
            "cert_thumbprint": c["cert_thumbprint"], "issuer": c["issuer"], "subject": c["subject"], "audience": c["audience"],
            "environment": c["environment"], "owner_user_id": str(c["owner_user_id"]) if c["owner_user_id"] else None,
            "owner_name": c["owner_name"], "expires_at": _iso(c["expires_at"]), "created_at": _iso(c["created_at"]),
            "verified_by_gateway": False}


def findings(agent: Any, keys: list[dict[str, Any]], shared: list[dict[str, Any]], models: dict[str, Any],
             max_sensitivity: Optional[str], tools: Any) -> list[dict[str, Any]]:
    """Ocena najmniejszych uprawnień: ustalenie = {code, severity, params, action}."""
    out: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    max_age = settings_service.get_int("access.key_max_age_days", 180)

    def add(code: str, severity: str, action: str, **params):
        out.append({"code": code, "severity": severity, "action": action, "params": params})

    live = [k for k in keys if k["status"] in ("active", "rotating")]
    for k in live:
        if k["direct"] and not k["expires_at"]:
            add("key_no_expiry", "minor", "rotate", key=k["prefix"], key_id=k["id"])
        last = k["last_used_at"]
        if last is None or (now - datetime.fromisoformat(last)).days > 30:
            add("key_unused", "major", "revoke", key=k["prefix"], key_id=k["id"])
        created = datetime.fromisoformat(k["created_at"]) if k["created_at"] else None
        if created and (now - created).days > max_age and not k["rotated_at"]:
            add("key_overdue_rotation", "major", "rotate", key=k["prefix"], key_id=k["id"], days=max_age)
        if not k["owner_user_id"]:
            add("key_no_owner", "minor", "assign_owner", key=k["prefix"], key_id=k["id"])
    for k in shared:
        add("key_shared_all_agents", "major", "bind_agent", key=k["prefix"], key_id=k["id"])
    if tools and agent["tool_policy_mode"] != "enforce" and int(tools["write_execute"] or 0) > 0:
        add("tools_write_execute_monitor", "major", "enforce_tools", count=int(tools["write_execute"]))
    if (agent["lifecycle_stage"] == "production" and max_sensitivity == "privileged" and not agent["requires_oversight"]):
        add("privileged_without_oversight", "critical", "require_oversight")
    for m in models["unused"]:
        add("model_unused", "minor", "remove_model", model=m)
    if not agent["owner_user_id"] and not agent["technical_contact_email"]:
        add("agent_no_owner", "major", "assign_owner")
    order = {"critical": 0, "major": 1, "minor": 2}
    return sorted(out, key=lambda f: order[f["severity"]])


async def effective_access(agent_id: str) -> Optional[dict[str, Any]]:
    a = await repo.agent(agent_id)
    if a is None:
        return None
    allowed = list(a["allowed_models"] or [])
    default = a["model_id"]
    models_all = sorted(set(allowed) | ({default} if default else set()))
    used = {r["model_used"]: r for r in await repo.models_used(agent_id)}
    providers = []
    max_sens = None
    for p in await repo.eligible_providers():
        serves = sorted(set(p["model_ids"] or []) & set(models_all))
        if not serves:
            continue
        providers.append({"id": str(p["id"]), "name": p["name"], "type": p["provider_type"], "models": serves,
                          "max_data_sensitivity": p["max_data_sensitivity"], "healthy": bool(p["is_healthy"]),
                          "platform": bool(p["is_platform"])})
        if max_sens is None or SENSITIVITY_ORDER.get(p["max_data_sensitivity"], -1) > SENSITIVITY_ORDER.get(max_sens, -1):
            max_sens = p["max_data_sensitivity"]
    keys = [key_dict(k) for k in await repo.keys_for_agent(agent_id)]
    shared = [key_dict(k) for k in await repo.shared_keys()]
    creds = [credential_dict(c) for c in await repo.credentials(agent_id)]
    tools = await repo.tool_policy_counts(agent_id)
    models = {"default": default, "allowed": models_all,
              "used": [{"model": m, "calls": int(r["calls"]), "last_at": _iso(r["last_at"])} for m, r in used.items()],
              "unused": [m for m in models_all if m not in used and m != default]}
    return {
        "agent": {"id": str(a["id"]), "name": a["name"], "status": a["status"], "risk_level": a["risk_level"],
                  "lifecycle_stage": a["lifecycle_stage"], "system_name": a["system_name"],
                  "owner_user_id": str(a["owner_user_id"]) if a["owner_user_id"] else None, "owner_name": a["owner_name"],
                  "technical_contact_email": a["technical_contact_email"]},
        "models": models,
        "providers": providers,
        "data": {"max_sensitivity": max_sens, "pii_mode": a["pii_mode"], "pii_profile": bool(a["pii_profile"]),
                 "requires_oversight": bool(a["requires_oversight"])},
        "tools": {"mode": a["tool_policy_mode"], "default": a["tool_default"], "total": int(tools["total"] or 0),
                  "write_execute": int(tools["write_execute"] or 0), "denied": int(tools["denied"] or 0)},
        "budget": {"monthly_eur": float(a["monthly_budget_eur"]) if a["monthly_budget_eur"] is not None else None,
                   "enforcement": a["budget_enforcement"]},
        "credentials": keys + creds,
        "shared_keys": shared,
        "feature_rules": len(a["feature_rules"] or []),
        "requires_approval": await requires_approval(a["lifecycle_stage"]),
        "findings": findings(a, keys, shared, models, max_sens, tools),
    }


async def remind_rotation() -> int:
    """Przypomnienie właścicielowi technicznemu (raz na klucz) — wołane w pętli KRI w kontekście organizacji."""
    max_age = settings_service.get_int("access.key_max_age_days", 180)
    created = 0
    for k in await repo.keys_overdue_rotation(max_age):
        if not k["owner_user_id"]:
            continue
        payload = {"key_id": str(k["id"]), "prefix": k["key_prefix"], "name": k["name"], "agent_id": str(k["agent_id"]) if k["agent_id"] else None,
                   "agent_name": k["agent_name"], "days": max_age, "created_at": _iso(k["created_at"]),
                   "audience": "key_rotation"}   # szablon e-maila notifications.email.*_key_rotation
        if await notif_repo.insert_notification(str(k["owner_user_id"]), NOTIFY_KIND_ROTATION, "api_key", str(k["id"]), payload):
            created += 1
    return created
