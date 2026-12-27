import logging
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator

from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import agents_repository as agents_repo
from repositories import policies_repository as policies_repo
from repositories import policy_tests_repository as tests_repo
from services import policy_tests

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/policies", tags=["policies"])

_WRITE_ROLES = require_permission(permissions.POLICIES_MANAGE)


class PolicyCreate(BaseModel):
    name: str
    policy_code: Optional[str] = None
    level: str
    agent_id: Optional[str] = None
    team: Optional[str] = None
    rule_type: str
    condition_json: dict
    action_json: dict
    priority: int = 100
    created_by: Optional[str] = None

    @field_validator("level")
    @classmethod
    def valid_level(cls, v: str) -> str:
        if v not in {"org", "team", "agent"}:
            raise ValueError(t("policies.errors.invalid_level"))
        return v

    @field_validator("rule_type")
    @classmethod
    def valid_rule_type(cls, v: str) -> str:
        if v not in {"allow", "deny", "require_oversight"}:
            raise ValueError(t("policies.errors.invalid_rule_type"))
        return v


class PolicyUpdate(BaseModel):
    name: Optional[str] = None
    condition_json: Optional[dict] = None
    action_json: Optional[dict] = None
    priority: Optional[int] = None
    active: Optional[bool] = None


@router.get("")
async def list_policies(
    level: Optional[str] = Query(None),
    agent_id: Optional[str] = Query(None),
    active_only: bool = Query(True),
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    """Lista polityk z filtrowaniem."""
    rows = await policies_repo.list_policies(level, agent_id, active_only)
    return [_row_to_dict(r) for r in rows]


@router.post("", status_code=201)
async def create_policy(data: PolicyCreate, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Dodanie nowej polityki."""
    if data.level == "agent" and not data.agent_id:
        raise HTTPException(400, t("policies.errors.agent_policy_requires_agent_id"))
    if data.level == "team" and not data.team:
        raise HTTPException(400, t("policies.errors.team_policy_requires_team"))
    # Klucz obcy nie podlega RLS — bez tej kontroli dałoby się przypiąć politykę
    # do agenta innej organizacji (i sprawdzać istnienie cudzych agentów).
    if data.agent_id and not await agents_repo.get_agent_id_only(data.agent_id):
        raise HTTPException(404, t("agents.errors.not_found", agent_id=data.agent_id))

    policy_id = str(uuid4())
    await policies_repo.insert_policy(
        policy_id, data.name, data.policy_code, data.level, data.agent_id, data.team,
        data.rule_type, data.condition_json, data.action_json,
        data.priority, data.created_by,
    )
    row = await policies_repo.get_policy_by_id(policy_id)
    # symulator (045): zmiana reguł → automatyczny przebieg przypadków testowych (powiadomienie przy regresji)
    await policy_tests.after_change(user)
    return _row_to_dict(row)


@router.put("/{policy_id}")
async def update_policy(policy_id: str, data: PolicyUpdate, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Aktualizacja polityki (wersjonowanie automatyczne)."""
    row = await policies_repo.get_policy_by_id(policy_id)
    if not row:
        raise HTTPException(404, t("policies.errors.not_found", policy_id=policy_id))

    result = await policies_repo.update_policy(
        policy_id,
        name=data.name,
        condition_json=data.condition_json,
        action_json=data.action_json,
        priority=data.priority,
        active=data.active,
    )
    if result is None:
        raise HTTPException(400, t("common.errors.no_fields_to_update"))

    row = await policies_repo.get_policy_by_id(policy_id)
    # symulator (045): zmiana reguł → automatyczny przebieg przypadków testowych (powiadomienie przy regresji)
    await policy_tests.after_change(user)
    return _row_to_dict(row)


@router.patch("/{policy_id}/keywords")
async def update_keywords(policy_id: str, body: dict, user: CurrentUser = Depends(_WRITE_ROLES)):
    """
    Zastępuje listę słów kluczowych w condition_json.keywords.
    Body: {"keywords": ["słowo1", "słowo2", ...]}
    """
    row = await policies_repo.get_policy_condition(policy_id)
    if not row:
        raise HTTPException(404, t("policies.errors.not_found", policy_id=policy_id))

    keywords = body.get("keywords")
    if not isinstance(keywords, list):
        raise HTTPException(400, t("policies.errors.keywords_not_list"))

    existing = dict(row["condition_json"]) if row["condition_json"] else {}
    existing["keywords"] = [str(k).strip() for k in keywords if str(k).strip()]

    await policies_repo.update_keywords(policy_id, existing)
    row = await policies_repo.get_policy_by_id(policy_id)
    # symulator (045): zmiana reguł → automatyczny przebieg przypadków testowych (powiadomienie przy regresji)
    await policy_tests.after_change(user)
    return _row_to_dict(row)


@router.patch("/{policy_id}/toggle")
async def toggle_policy(policy_id: str, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Przełącza active ↔ inactive."""
    row = await policies_repo.get_policy_active(policy_id)
    if not row:
        raise HTTPException(404, t("policies.errors.not_found", policy_id=policy_id))
    new_active = not row["active"]
    await policies_repo.toggle_policy(policy_id, new_active)
    # symulator (045): zmiana reguł → automatyczny przebieg przypadków testowych (powiadomienie przy regresji)
    await policy_tests.after_change(user)
    return {"policy_id": policy_id, "name": row["name"], "active": new_active}


@router.delete("/{policy_id}")
async def deactivate_policy(policy_id: str, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Dezaktywacja polityki (soft delete — nie usuwa z historii)."""
    row = await policies_repo.get_policy_active(policy_id)
    if not row:
        raise HTTPException(404, t("policies.errors.not_found", policy_id=policy_id))
    await policies_repo.deactivate_policy(policy_id)
    # symulator (045): zmiana reguł → automatyczny przebieg przypadków testowych (powiadomienie przy regresji)
    await policy_tests.after_change(user)
    return {"policy_id": policy_id, "name": row["name"], "status": "deactivated"}


def _row_to_dict(row) -> dict:
    d = dict(row)
    for k, v in d.items():
        if hasattr(v, 'isoformat'):
            d[k] = v.isoformat()
    for f in ("id", "agent_id"):
        if d.get(f):
            d[f] = str(d[f])
    return d


# ── Symulator polityk (045, CTO-08 / CORE-10) ────────────────────────────────

class SimulateBody(BaseModel):
    agent_id: str
    messages: list[dict]
    model: Optional[str] = None
    max_tokens: Optional[int] = None
    tools: Optional[list[dict]] = None
    # wersja robocza: {"policies": [...reguły...], "pii_profile": {...}, "pii_mode": "mask"}
    overrides: Optional[dict] = None


class TestCaseCreate(BaseModel):
    agent_id: str
    name: str
    messages: list[dict]
    model: Optional[str] = None
    expected: str
    expected_pii: list[str] = []

    @field_validator("expected")
    @classmethod
    def valid_expected(cls, v: str) -> str:
        if v not in {"allowed", "blocked", "oversight_required"}:
            raise ValueError(t("policies.errors.invalid_expected"))
        return v


class TestCaseUpdate(BaseModel):
    name: Optional[str] = None
    messages: Optional[list[dict]] = None
    model: Optional[str] = None
    expected: Optional[str] = None
    expected_pii: Optional[list[str]] = None


def _case_dict(r) -> dict:
    d = dict(r)
    for k in ("id", "agent_id", "created_by"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("last_run_at", "created_at", "updated_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    d["expected_pii"] = list(d.get("expected_pii") or [])
    return d


@router.post("/simulate")
async def simulate_policies(body: SimulateBody, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Pełna decyzja bramki dla przykładowej rozmowy — bez wywołania dostawcy i bez wpisu w dzienniku ruchu.
    Użycie symulatora jest odnotowywane (kto, kiedy, agent, wynik)."""
    if not body.messages:
        raise HTTPException(422, t("policies.errors.messages_required"))
    payload = body.model_dump(exclude_none=True)
    return await policy_tests.simulate(user, payload, kind="manual")


@router.get("/simulations")
async def list_simulations(limit: int = 50, user: CurrentUser = Depends(_WRITE_ROLES)):
    rows = await tests_repo.list_simulations(max(1, min(limit, 200)))
    return [{**dict(r), "id": str(r["id"]), "agent_id": str(r["agent_id"]) if r["agent_id"] else None,
             "overrides": list(r["overrides"] or []), "created_at": r["created_at"].isoformat()} for r in rows]


@router.get("/test-cases")
async def list_test_cases(agent_id: Optional[str] = None, user: CurrentUser = Depends(get_current_user, scope="function")):
    return [_case_dict(r) for r in await tests_repo.list_cases(agent_id)]


@router.post("/test-cases", status_code=201)
async def create_test_case(body: TestCaseCreate, user: CurrentUser = Depends(_WRITE_ROLES)):
    if not body.messages:
        raise HTTPException(422, t("policies.errors.messages_required"))
    if await agents_repo.get_agent_id_only(body.agent_id) is None:
        raise HTTPException(404, t("policies.errors.agent_not_found"))
    case_id = await tests_repo.insert_case(body.agent_id, body.name.strip() or "test", body.messages, body.model or None,
                                           body.expected, body.expected_pii, user.id)
    return _case_dict(await tests_repo.get_case(case_id))


@router.patch("/test-cases/{case_id}")
async def update_test_case(case_id: str, body: TestCaseUpdate, user: CurrentUser = Depends(_WRITE_ROLES)):
    if body.expected is not None and body.expected not in {"allowed", "blocked", "oversight_required"}:
        raise HTTPException(422, t("policies.errors.invalid_expected"))
    if await tests_repo.get_case(case_id) is None:
        raise HTTPException(404, t("policies.errors.test_case_not_found"))
    await tests_repo.update_case(case_id, name=body.name, messages=body.messages, model=body.model,
                                 expected=body.expected, expected_pii=body.expected_pii)
    return _case_dict(await tests_repo.get_case(case_id))


@router.delete("/test-cases/{case_id}")
async def delete_test_case(case_id: str, user: CurrentUser = Depends(_WRITE_ROLES)):
    if not await tests_repo.delete_case(case_id):
        raise HTTPException(404, t("policies.errors.test_case_not_found"))
    return {"deleted": case_id}


@router.post("/test-cases/run")
async def run_test_cases(agent_id: Optional[str] = None, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Uruchamia przypadki testowe (agenta albo wszystkie) w symulatorze; zwraca pass/fail per przypadek."""
    return await policy_tests.run_cases(user, agent_id, kind="test_case", notify=False)
