import logging
import uuid
import re
from datetime import date, datetime
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import agents_repository as agents_repo
from repositories import compliance_repository as compliance_repo
from services import pii_profile as pii_profile_service
from services import mailer, settings_service
from services.ai_act_classifier import classify_risk
from services.compliance import assess_compliance

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agents", tags=["agents"])


# ── Schematy ──────────────────────────────────────────────────────────────────

PII_MODES = ("mask", "audit", "block")
# Ustawienia bramki (tryb PII, dozwolone modele) zmieniają poziom ochrony danych —
# tylko role administracyjne.
_MAX_ALLOWED_MODELS = 50


def _validate_pii_mode(v: Optional[str]) -> Optional[str]:
    if v is not None and v not in PII_MODES:
        raise ValueError(t("agents.errors.invalid_pii_mode", allowed=", ".join(PII_MODES)))
    return v


def _normalize_models(v: Optional[list[str]]) -> Optional[list[str]]:
    """Lista modeli: bez pustych i duplikatów, nazwy do 100 znaków (jak agents.model_id)."""
    if v is None:
        return None
    result: list[str] = []
    for m in v:
        m = (m or "").strip()
        if not m:
            continue
        if len(m) > 100:
            raise ValueError(t("agents.errors.invalid_allowed_models", max=_MAX_ALLOWED_MODELS))
        if m not in result:
            result.append(m)
    if len(result) > _MAX_ALLOWED_MODELS:
        raise ValueError(t("agents.errors.invalid_allowed_models", max=_MAX_ALLOWED_MODELS))
    return result


def _require_gateway_settings_role(user: CurrentUser) -> None:
    if not user.has_permission(permissions.AGENTS_GATEWAY_SETTINGS):
        raise HTTPException(403, t("agents.errors.gateway_settings_forbidden"))


class AgentCreate(BaseModel):
    name: str
    description: str
    owner_name: str
    owner_email: str
    team: Optional[str] = None
    model_id: Optional[str] = None          # domyślny z parametrów (models.default_agent_model)
    monthly_budget_eur: Optional[float] = None  # domyślny z parametrów (budget.default_monthly_eur)
    allowed_data_cats: list[str] = []
    allowed_tools: list[str] = []
    # Bramka: modele do wyboru polem "model" (domyślnie [model_id]) i tryb PII
    allowed_models: Optional[list[str]] = None
    pii_mode: str = "mask"

    @field_validator("pii_mode")
    @classmethod
    def valid_pii_mode(cls, v: Optional[str]) -> Optional[str]:
        return _validate_pii_mode(v)

    @field_validator("allowed_models")
    @classmethod
    def valid_models(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        return _normalize_models(v)

    @field_validator("name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError(t("agents.errors.name_empty"))
        return v.strip()


class AgentRegistryUpdate(BaseModel):
    """Pola rejestru — wszystkie opcjonalne, zapisujemy tylko to co podano."""
    # Wersjonowanie
    version:                  Optional[str]   = None
    last_reviewed_at:         Optional[str]   = None   # ISO datetime
    next_review_date:         Optional[str]   = None   # ISO date

    # Deklaracje AI Act
    compliance_decl:          Optional[dict]  = None

    # Dane i prywatność
    processes_personal_data:  Optional[bool]  = None
    gdpr_legal_basis:         Optional[str]   = Field(None, max_length=2000)
    data_retention_days:      Optional[int]   = None

    # Przeznaczenie
    intended_purpose:         Optional[str]   = Field(None, max_length=5000)
    intended_users:           Optional[str]   = Field(None, max_length=2000)
    geographic_scope:         Optional[str]   = Field(None, max_length=500)

    # Techniczne
    input_modalities:         Optional[list[str]] = None
    output_modalities:        Optional[list[str]] = None
    integration_points:       Optional[list[str]] = None
    model_version:            Optional[str]   = Field(None, max_length=500)

    # Kontakty
    technical_contact_email:  Optional[str]   = None
    compliance_officer_email: Optional[str]   = None

    # Budżet
    monthly_budget_eur:       Optional[float] = Field(None, ge=0, le=10_000_000)
    cost_alert_threshold_eur: Optional[float] = Field(None, ge=0, le=10_000_000)
    # Budżet (030): off | alert (tylko powiadomienia) | block (bramka odrzuca wywołania po przekroczeniu)
    budget_enforcement:       Optional[str]   = None
    # odporność (045): przełączenie na kolejnego dostawcę przy awarii
    failover_allowed:         Optional[bool]  = None
    # Dodatkowi odbiorcy powiadomień o budżecie (obok administratorów, właściciela i kontaktu technicznego)
    budget_notify_emails:     Optional[list[str]] = None

    # Bramka (tylko partner / it_admin); model_id — domyślny model agenta, zawsze dozwolony w bramce
    model_id:                 Optional[str]   = Field(None, min_length=1, max_length=100)
    allowed_models:           Optional[list[str]] = None
    pii_mode:                 Optional[str]   = None
    # Profil PII (E1.6): kategoria × źródło → akcja; {} = usuń profil (powrót do pii_mode)
    pii_profile:              Optional[dict]  = None
    # Reguły funkcji (E8.2): [{match: prefix|contains|regex, pattern, feature}]; [] = usuń
    feature_rules:            Optional[list]  = None

    @field_validator("budget_enforcement")
    @classmethod
    def valid_budget_enforcement(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ("off", "alert", "block"):
            raise ValueError(t("agents.errors.invalid_budget_enforcement"))
        return v

    @field_validator("budget_notify_emails")
    @classmethod
    def valid_budget_notify_emails(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if v is None:
            return None
        out: list[str] = []
        for e in v:
            e = str(e or "").strip()
            if not e:
                continue
            if not mailer.valid_email(e):
                raise ValueError(t("agents.errors.invalid_notify_email", email=e[:100]))
            if e.lower() not in {x.lower() for x in out}:
                out.append(e)
        if len(out) > 20:
            raise ValueError(t("agents.errors.invalid_notify_email", email="(max 20)"))
        return out

    @field_validator("feature_rules")
    @classmethod
    def valid_feature_rules(cls, v: Optional[list]) -> Optional[list]:
        if v is None:
            return None
        if not isinstance(v, list) or len(v) > 20:
            raise ValueError(t("agents.errors.invalid_feature_rules"))
        out = []
        for rule in v:
            if not isinstance(rule, dict):
                raise ValueError(t("agents.errors.invalid_feature_rules"))
            match = str(rule.get("match") or "contains")
            source = str(rule.get("source") or "system")   # system (komunikat) | schema_name (response_format.json_schema.name)
            pattern = str(rule.get("pattern") or "").strip()
            feature = re.sub(r"[^\w .:/@+-]", "", str(rule.get("feature") or "").strip())[:64]
            if (match not in ("prefix", "contains", "regex") or source not in ("system", "schema_name") or not pattern
                    or len(pattern) > 200 or not feature):
                raise ValueError(t("agents.errors.invalid_feature_rules"))
            if match == "regex":
                try:
                    re.compile(pattern)
                except re.error:
                    raise ValueError(t("agents.errors.invalid_feature_rules"))
            normalized = {"source": source, "match": match, "pattern": pattern, "feature": feature}
            target = rule.get("agent_id")   # agent docelowy tej samej organizacji (E8.7) — istnienie sprawdza handler
            if target:
                if not isinstance(target, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", target):
                    raise ValueError(t("agents.errors.invalid_feature_rules"))
                normalized["agent_id"] = target.lower()
            out.append(normalized)
        return out

    @field_validator("pii_profile")
    @classmethod
    def valid_pii_profile(cls, v: Optional[dict]) -> Optional[dict]:
        if v is None or v == {}:
            return v
        errors = pii_profile_service.validate_config(v)
        if errors:
            raise ValueError(t("agents.errors.invalid_pii_profile", fields=", ".join(errors)))
        return v

    @field_validator("pii_mode")
    @classmethod
    def valid_pii_mode(cls, v: Optional[str]) -> Optional[str]:
        return _validate_pii_mode(v)

    @field_validator("allowed_models")
    @classmethod
    def valid_models(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        return _normalize_models(v)


class AgentStatusUpdate(BaseModel):
    status: str

    @field_validator("status")
    @classmethod
    def valid_status(cls, v: str) -> str:
        allowed = {"active", "suspended", "quarantined", "retired"}
        if v not in allowed:
            raise ValueError(t("agents.errors.invalid_status", allowed=allowed))
        return v


# ── Endpointy ─────────────────────────────────────────────────────────────────

@router.get("/pii-profile-templates")
async def pii_profile_templates(user: CurrentUser = Depends(get_current_user)):
    """Szablony profili PII (§8.2) do wyboru w panelu + słowniki kategorii/źródeł/akcji."""
    return {
        "templates": {name: pii_profile_service.template_config(name) for name in pii_profile_service.TEMPLATES},
        "categories": list(pii_profile_service.CATEGORIES),
        "sources": [s for s in pii_profile_service.SOURCES if s != "system"],
        "actions": list(pii_profile_service.ACTIONS),
    }


@router.get("")
async def list_agents(
    risk_level: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    team: Optional[str] = Query(None),
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    """Lista wszystkich agentów z opcjonalnym filtrowaniem."""
    rows = await agents_repo.list_agents(risk_level, status, team)
    return [_row_to_dict(r) for r in rows]


@router.post("", status_code=201)
async def register_agent(
    data: AgentCreate,
    user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTER)),
):
    """
    Rejestracja nowego agenta z automatyczną klasyfikacją AI Act.
    Claude analizuje opis i przypisuje poziom ryzyka, kategorię i podstawę prawną.
    """
    model_id = data.model_id or settings_service.get_str(
        "models.default_agent_model", "claude-haiku-4-5-20251001")
    if data.pii_mode != "mask" or data.allowed_models:
        _require_gateway_settings_role(user)
    allowed_models = data.allowed_models or [model_id]
    if model_id not in allowed_models:
        allowed_models = [model_id, *allowed_models]
    monthly_budget = (
        data.monthly_budget_eur if data.monthly_budget_eur is not None
        else settings_service.get_number("budget.default_monthly_eur", 0.0)
    )

    logger.info("Klasyfikuję agenta: %s", data.name)
    classification = await classify_risk(data.description)
    logger.info(
        "Klasyfikacja: risk=%s cat=%s oversight=%s confidence=%s",
        classification.risk_level, classification.annex_iii_cat, classification.requires_oversight,
        classification.confidence,
    )

    agent_id = str(uuid4())
    await agents_repo.insert_agent(
        agent_id, data.name, data.description, data.owner_name, data.owner_email, data.team,
        classification.risk_level, classification.annex_iii_cat, classification.legal_basis,
        classification.requires_oversight, model_id, monthly_budget,
        data.allowed_data_cats, data.allowed_tools,
        allowed_models, data.pii_mode,
        classification_confidence=classification.confidence,
        classification_note=classification.review_note,
    )

    row = await agents_repo.get_agent_by_id(agent_id)
    result = _row_to_dict(row)
    result["classification_details"] = {
        "key_obligations": classification.key_obligations,
        "auto_classified": True,
        "confidence": classification.confidence,
        "review_note": classification.review_note,
    }
    return result


@router.get("/{agent_id}")
async def get_agent(agent_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Szczegóły agenta."""
    row = await agents_repo.get_agent_by_id(agent_id)
    if not row:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))
    return _row_to_dict(row)


@router.patch("/{agent_id}/status")
async def update_status(
    agent_id: str,
    body: AgentStatusUpdate,
    user: CurrentUser = Depends(require_permission(permissions.AGENTS_STATUS)),
):
    """
    Zmiana statusu agenta (active / suspended / quarantined / retired).
    Natychmiastowy efekt — bramka weryfikuje status przy każdym wywołaniu.
    """
    row = await agents_repo.get_agent_status(agent_id)
    if not row:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))

    # Wycofanie agenta, którego używają aktywne klucze API albo reguły funkcji innych agentów, zatrzymałoby
    # ruch aplikacji (403 agent_not_registered / agent_inactive) — incydent Worktrips 2026-12-07/08.
    # Najpierw przenieś powiązania (POST /agents/{id}/transfer) albo wyłącz klucze.
    if body.status == "retired" and row["status"] != "retired":
        deps = await agents_repo.retire_dependencies(agent_id)
        if deps["api_keys"] or deps["rule_owners"]:
            raise HTTPException(409, t("agents.errors.retire_has_dependencies",
                                       keys=", ".join(deps["api_keys"]) or "—",
                                       agents=", ".join(deps["rule_owners"]) or "—"))

    await agents_repo.update_status(agent_id, body.status)
    logger.info("Status agenta %s zmieniony: %s → %s", row["name"], row["status"], body.status)
    return {"agent_id": agent_id, "name": row["name"], "old_status": row["status"], "new_status": body.status}


class AgentTransfer(BaseModel):
    target_agent_id: str


@router.post("/{agent_id}/transfer")
async def transfer_bindings(
    agent_id: str,
    body: AgentTransfer,
    user: CurrentUser = Depends(require_permission(permissions.AGENTS_TRANSFER)),
):
    """
    Przenosi powiązania agenta na innego agenta tej samej organizacji: aktywne klucze API, odwołania
    w regułach funkcji innych agentów i własne reguły funkcji (gdy agent docelowy ich nie ma). Używane przy
    ponownej rejestracji agenta (nowa klasyfikacja) — po przeniesieniu stary agent może zostać wycofany
    bez przerwy w działaniu aplikacji. Bramki lokalne pobiorą zmianę z pakietem w ciągu minuty.
    """
    _require_gateway_settings_role(user)
    source = await agents_repo.get_agent_status(agent_id)
    if not source:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))
    try:
        target_id = str(uuid.UUID(body.target_agent_id))
    except ValueError:
        raise HTTPException(422, t("agents.errors.transfer_invalid_target"))
    target = await agents_repo.get_agent_status(target_id)   # RLS — agent innej organizacji = brak
    if not target or str(target["id"]) == str(source["id"]) or target["status"] != "active":
        raise HTTPException(422, t("agents.errors.transfer_invalid_target"))
    result = await agents_repo.transfer_bindings(str(source["id"]), target_id)
    logger.info("Powiązania agenta %s → %s przeniesione przez %s: %s", source["name"], target["name"], user.email, result)
    return {"source_agent_id": str(source["id"]), "target_agent_id": target_id, **result}


@router.delete("/{agent_id}")
async def delete_agent(
    agent_id: str,
    user: CurrentUser = Depends(require_permission(permissions.AGENTS_DELETE)),
):
    """
    Usunięcie agenta z rejestru — tylko wycofanego (retired) i bez historii (wywołania w dzienniku
    audytu, kolejka nadzoru), np. duplikat albo pomyłkowa rejestracja. Agent z historią zostaje
    wycofany: AI Act wymaga przechowywania dokumentacji i logów (art. 12, 19, 26 ust. 6).
    """
    row = await agents_repo.get_agent_status(agent_id)
    if not row:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))
    if row["status"] != "retired":
        raise HTTPException(409, t("agents.errors.delete_not_retired"))
    if await agents_repo.agent_has_history(agent_id):
        raise HTTPException(409, t("agents.errors.delete_has_history"))

    deleted = await agents_repo.delete_retired_agent(agent_id)
    if not deleted:
        raise HTTPException(409, t("agents.errors.delete_has_history"))
    logger.info("Agent %s (%s) usunięty z rejestru przez %s", deleted["name"], agent_id, user.email)
    return {"deleted": str(deleted["id"]), "name": deleted["name"]}


@router.patch("/{agent_id}/registry")
async def update_registry(
    agent_id: str,
    data: AgentRegistryUpdate,
    user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTRY_EDIT)),
):
    """
    Aktualizacja danych rejestru agenta — deklaracje compliance, wersja,
    dane osobowe, kontakty, budżet. Partial update — tylko podane pola.
    """
    import json as _json
    row = await agents_repo.get_agent_id_only(agent_id)
    if not row:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))

    simple_fields = [
        "version", "last_reviewed_at", "next_review_date",
        "processes_personal_data", "gdpr_legal_basis", "data_retention_days",
        "intended_purpose", "intended_users", "geographic_scope",
        "model_version", "technical_contact_email", "compliance_officer_email",
        "monthly_budget_eur", "cost_alert_threshold_eur", "pii_mode", "model_id", "budget_enforcement",
        "failover_allowed",
    ]
    array_fields = ["input_modalities", "output_modalities", "integration_points", "allowed_models",
                    "budget_notify_emails"]

    if (data.pii_mode is not None or data.allowed_models is not None or data.model_id is not None
            or data.pii_profile is not None or data.feature_rules is not None
            or data.budget_enforcement is not None or data.failover_allowed is not None):
        # tryb budżetu `block` zatrzymuje ruch agenta — ta sama rola co ustawienia bramki
        _require_gateway_settings_role(user)

    # Agent docelowy reguły (E8.7): tylko aktywny agent tej samej organizacji (RLS — agent innej organizacji
    # jest tu niewidoczny) i nie ten sam agent.
    for rule in data.feature_rules or []:
        target = rule.get("agent_id")
        if not target:
            continue
        target_row = await agents_repo.get_agent_status(target)
        if target_row is None or target_row["status"] != "active" or str(target_row["id"]) == str(agent_id):
            raise HTTPException(422, t("agents.errors.invalid_feature_rules"))

    # Tożsamość (051): rozszerzenie dostępu agenta (nowe modele, łagodniejszy tryb PII) — wniosek z akceptacją,
    # gdy access.require_approval obejmuje agenta (domyślnie: system w produkcji). Zawężenie działa od razu.
    from repositories import access_repository as access_repo
    from services import access as access_service
    pending_requests: list[str] = []
    if data.allowed_models is not None or data.model_id is not None or data.pii_mode is not None:
        current = await access_repo.agent(agent_id)
        if current is not None and await access_service.requires_approval(current["lifecycle_stage"]):
            exp = access_service.model_expansion(list(current["allowed_models"] or []), current["model_id"],
                                                 data.allowed_models, data.model_id)
            if exp["added"]:
                rid = await access_repo.create_request(
                    agent_id, "models", {"allowed_models": data.allowed_models, "model_id": data.model_id, "added": exp["added"]},
                    {"allowed_models": list(current["allowed_models"] or []), "model_id": current["model_id"]}, None, user.id)
                await access_repo.log_event("request_submitted", user.id, agent_id=agent_id,
                                            detail={"request_id": rid, "kind": "models", "added": exp["added"]})
                pending_requests.append(rid)
                data.allowed_models = None
                data.model_id = None
            if access_service.pii_loosened(current["pii_mode"], data.pii_mode):
                rid = await access_repo.create_request(agent_id, "pii_mode", {"pii_mode": data.pii_mode},
                                                       {"pii_mode": current["pii_mode"]}, None, user.id)
                await access_repo.log_event("request_submitted", user.id, agent_id=agent_id,
                                            detail={"request_id": rid, "kind": "pii_mode", "pii_mode": data.pii_mode})
                pending_requests.append(rid)
                data.pii_mode = None
        if current is not None:
            if data.allowed_models is not None or data.model_id is not None:
                await access_repo.log_event("models_changed", user.id, agent_id=agent_id,
                                            detail={"allowed_models": data.allowed_models, "model_id": data.model_id})
            if data.pii_mode is not None and data.pii_mode != current["pii_mode"]:
                await access_repo.log_event("pii_changed", user.id, agent_id=agent_id,
                                            detail={"from": current["pii_mode"], "to": data.pii_mode})

    simple_values = {}
    for field in simple_fields:
        val = getattr(data, field)
        if val is None:
            continue
        # asyncpg wymaga natywnego date/datetime dla kolumn date/timestamptz —
        # sam cast ::date/::timestamptz w SQL tego nie zastępuje (kodek binarny
        # wciąż oczekuje obiektu, nie stringa).
        if field == "next_review_date":
            val = date.fromisoformat(val)
        elif field == "last_reviewed_at":
            val = datetime.fromisoformat(val)
        simple_values[field] = val

    array_values = {}
    for field in array_fields:
        val = getattr(data, field)
        if val is not None:
            array_values[field] = val

    # Natywny dict — pula asyncpg API ma kodek jsonb (nie serializować przez
    # json.dumps, bo podwójnie zakoduje wartość jako string JSON).
    compliance_decl_native = data.compliance_decl

    if (not simple_values and not array_values and compliance_decl_native is None
            and data.pii_profile is None and data.feature_rules is None):
        if pending_requests:
            out = _row_to_dict(await agents_repo.get_agent_by_id(agent_id))
            out["pending_access_requests"] = pending_requests
            return out
        raise HTTPException(400, t("common.errors.no_fields_to_update"))

    await agents_repo.update_registry(
        agent_id, simple_values, array_values, compliance_decl_native,
        pii_profile=data.pii_profile,
        feature_rules=data.feature_rules,
    )
    row = await agents_repo.get_agent_by_id(agent_id)
    out = _row_to_dict(row)
    if data.pii_profile is not None or data.pii_mode is not None or data.allowed_models is not None or data.model_id is not None:
        # symulator (045): zmiana profilu PII / modeli → automatyczny przebieg przypadków testowych agenta
        from services import policy_tests
        out["test_run"] = await policy_tests.after_change(user, agent_id)
    if pending_requests:
        out["pending_access_requests"] = pending_requests
    return out


@router.get("/{agent_id}/compliance")
async def get_compliance(agent_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    """
    Ocena zgodności agenta z EU AI Act — w pełni dynamiczna.

    Katalog wymagań pochodzi z ai_act_requirements (filtrowany wg risk_level
    agenta), a status każdego wymagania z rejestru agenta (automatyczny check
    pola lub samo-deklaracja z compliance_decl). Zero zaszytej w kodzie treści.
    """
    row = await agents_repo.get_agent_id_only(agent_id)
    if not row:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))

    full_row = await agents_repo.get_agent_by_id(agent_id)
    agent = _row_to_dict(full_row)

    requirement_rows = await compliance_repo.list_requirements(
        risk_level=agent["risk_level"], active_only=True,
    )
    requirements = [dict(r) for r in requirement_rows]

    report = assess_compliance(agent, requirements)

    return {
        "agent_id": agent_id,
        "agent_name": report.agent_name,
        "risk_level": report.risk_level,
        "status": report.status,
        "requirements": [
            {
                "article": r.article,
                "title": r.title,
                "description": r.description,
                "status": r.status,
                "severity": r.severity,
                "deadline_days": r.deadline_days,
                "source": r.source,
                "notes": r.notes,
            }
            for r in report.requirements
        ],
        "gaps_count": len(report.gaps),
        "summary": _compliance_summary(report),
    }


@router.get("/{agent_id}/stats")
async def get_stats(
    agent_id: str,
    days: Optional[int] = Query(None, ge=1),
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    """Statystyki wywołań agenta z dziennika audytowego (ostatnie N dni)."""
    max_days = settings_service.get_int("pagination.stats_max_days", 90)
    days = min(days or settings_service.get_int("pagination.stats_default_days", 30), max_days)

    agent = await agents_repo.get_agent_name(agent_id)
    if not agent:
        raise HTTPException(404, t("agents.errors.not_found", agent_id=agent_id))

    stats = await agents_repo.fetch_stats_totals(agent_id, str(days))

    daily = await agents_repo.fetch_stats_daily(agent_id, str(days))

    return {
        "agent_id": agent_id,
        "agent_name": agent["name"],
        "period_days": days,
        "totals": dict(stats),
        "daily": [dict(r) for r in daily],
    }


# ── Helpers ───────────────────────────────────────────────────────────────────

def _row_to_dict(row) -> dict:
    import json as _json
    d = dict(row)
    for k, v in d.items():
        if hasattr(v, 'isoformat'):
            d[k] = v.isoformat()
        elif hasattr(v, '__iter__') and not isinstance(v, (str, bytes, dict)):
            d[k] = list(v)
    d["id"] = str(d["id"])
    # asyncpg zwraca JSONB jako string — odkoduj
    for key, fallback in (("compliance_decl", {}), ("pii_profile", None)):
        if isinstance(d.get(key), str):
            try:
                d[key] = _json.loads(d[key])
            except Exception:
                d[key] = fallback
    return d


def _compliance_summary(report) -> str:
    if report.status == "compliant":
        return t("agents.compliance.summary_compliant", name=report.agent_name)
    critical = [g for g in report.gaps if g.severity == "critical"]
    major = [g for g in report.gaps if g.severity == "major"]
    parts = []
    if critical:
        parts.append(t("agents.compliance.summary_critical_gaps", count=len(critical)))
    if major:
        parts.append(t("agents.compliance.summary_major_gaps", count=len(major)))
    return t("agents.compliance.summary_action_required", name=report.agent_name, parts=", ".join(parts))
