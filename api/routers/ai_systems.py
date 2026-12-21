"""
Systemy AI i paszport (migracja 032, krok 1b przebudowy).

  GET    /ai-systems                       lista z komponentami, ryzykiem, pokryciem i jurysdykcjami
  POST   /ai-systems                       nowy system bez agenta (np. usługa AI spoza bramki)       agents.register
  GET    /ai-systems/{id}                  paszport + komponenty + wersje
  PATCH  /ai-systems/{id}                  zmiana paszportu; każda zmiana = nowa wersja               agents.registry_edit
  POST   /ai-systems/{id}/agents           przeniesienie agenta do tego systemu                       agents.registry_edit
  DELETE /ai-systems/{id}                  usunięcie systemu bez komponentów                          agents.registry_edit

Jurysdykcje: pusta lista = jurysdykcje organizacji (tenants.jurisdictions); odpowiedź zawiera effective_jurisdictions.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import ai_systems_repository as repo
from services import permissions

router = APIRouter(prefix="/ai-systems", tags=["ai-systems"])

_JURISDICTION = re.compile(r"^(EU|[A-Z]{2})$")
_MAX_JURISDICTIONS = 20
COVERAGE = ("unmanaged", "known", "monitored", "controlled")


def _coverage(row) -> str:
    if row["agents_total"] == 0:
        return "unmanaged"
    if row["agents_active"] == 0:
        return "known"
    return "controlled" if row["controlled"] else "monitored"


def _validate_jurisdictions(codes: Optional[list[str]]) -> Optional[list[str]]:
    if codes is None:
        return None
    out: list[str] = []
    for c in codes[:_MAX_JURISDICTIONS]:
        code = (c or "").strip().upper()
        if not _JURISDICTION.match(code):
            raise ValueError(t("aiSystems.errors.invalid_jurisdiction", code=c))
        if code not in out:
            out.append(code)
    return out


class SystemBase(BaseModel):
    description: Optional[str] = None
    business_process: Optional[str] = None
    owner_name: Optional[str] = None
    owner_email: Optional[str] = None
    owner_user_id: Optional[str] = None
    org_unit_id: Optional[str] = None
    jurisdictions: Optional[list[str]] = None
    ai_act_role: Optional[str] = None
    high_risk_basis: Optional[str] = None
    interacts_with_persons: Optional[bool] = None
    generates_content: Optional[bool] = None
    autonomy: Optional[str] = None
    placed_on_market_at: Optional[date] = None

    @field_validator("jurisdictions")
    @classmethod
    def jurisdictions_ok(cls, v):
        return _validate_jurisdictions(v)

    @field_validator("ai_act_role")
    @classmethod
    def role_ok(cls, v):
        if v is not None and v not in ("provider", "deployer", "both"):
            raise ValueError("ai_act_role: provider | deployer | both")
        return v

    @field_validator("high_risk_basis")
    @classmethod
    def basis_ok(cls, v):
        if v is not None and v not in ("annex_i", "annex_iii", "none"):
            raise ValueError("high_risk_basis: annex_i | annex_iii | none")
        return v

    @field_validator("autonomy")
    @classmethod
    def autonomy_ok(cls, v):
        if v is not None and v not in ("assist", "recommend", "act"):
            raise ValueError("autonomy: assist | recommend | act")
        return v


class SystemCreate(SystemBase):
    name: str

    @field_validator("name")
    @classmethod
    def name_ok(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError(t("aiSystems.errors.name_required"))
        return v[:200]


class SystemUpdate(SystemBase):
    name: Optional[str] = None
    status: Optional[str] = None

    @field_validator("status")
    @classmethod
    def status_ok(cls, v):
        if v is not None and v not in ("active", "retired"):
            raise ValueError("status: active | retired")
        return v


class MoveAgent(BaseModel):
    agent_id: str


def _row(row) -> dict:
    d = dict(row)
    for k, v in list(d.items()):
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif isinstance(v, (list, tuple)) or (hasattr(v, "__iter__") and not isinstance(v, (str, bytes, dict))):
            d[k] = list(v)
    for k in ("id", "owner_user_id", "org_unit_id", "created_by"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    d["coverage"] = _coverage(row)
    d["effective_jurisdictions"] = d["jurisdictions"] or list(row["tenant_jurisdictions"])
    d.pop("controlled", None)
    return d


def _changed(old, values: dict[str, Any]) -> list[str]:
    changed = []
    for k, v in values.items():
        before = old[k]
        if isinstance(before, (list, tuple)) or (hasattr(before, "__iter__") and not isinstance(before, (str, bytes, dict))):
            before = list(before)
        if before != v:
            changed.append(k)
    return changed


@router.get("")
async def list_systems(status: Optional[str] = None, coverage: Optional[str] = None,
                       user: CurrentUser = Depends(get_current_user, scope="function")):
    rows = await repo.list_systems(status if status in ("active", "retired") else None)
    out = [_row(r) for r in rows]
    if coverage in COVERAGE:
        out = [s for s in out if s["coverage"] == coverage]
    return out


@router.post("", status_code=201)
async def create_system(body: SystemCreate,
                        user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTER))):
    values = body.model_dump(exclude_none=True)
    system_id = await repo.insert_system(values, user.id)
    # nowy system zaczyna cykl życia od zgłoszenia (034); agenci dostaje dopiero po akceptacji albo przeniesieniu
    await repo.set_stage(str(system_id), "proposed", None)
    await repo.insert_version(str(system_id), 1, [], user.id, None)
    return await get_system(str(system_id), user)


@router.get("/{system_id}")
async def get_system(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await repo.get_system(system_id)
    if not row:
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    d = _row(row)
    d["agents"] = [dict(a, id=str(a["id"])) for a in await repo.list_components(system_id)]
    d["versions"] = [
        {**dict(v), "changed_by": str(v["changed_by"]) if v["changed_by"] else None,
         "changed_fields": list(v["changed_fields"]), "created_at": v["created_at"].isoformat()}
        for v in await repo.list_versions(system_id)
    ]
    return d


@router.patch("/{system_id}")
async def update_system(system_id: str, body: SystemUpdate,
                        user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTRY_EDIT))):
    old = await repo.get_system(system_id)
    if not old:
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    values = body.model_dump(exclude_unset=True)
    if "name" in values:
        values["name"] = (values["name"] or "").strip()[:200]
        if not values["name"]:
            raise HTTPException(422, t("aiSystems.errors.name_required"))
    changed = _changed(old, values)
    if not changed:
        return await get_system(system_id, user)
    row = await repo.update_system(system_id, values, bump_version=True)
    material = any(f in repo.MATERIAL_FIELDS for f in changed)
    await repo.insert_version(system_id, int(row["passport_version"]), changed, user.id, "material" if material else None)
    # Istotna zmiana paszportu w organizacji z egzekwowaniem cofa pilot/produkcję do ponownej oceny (034);
    # oczekujący wniosek dotyczył poprzedniej wersji, więc jest wycofywany.
    if material and old["lifecycle_stage"] in ("pilot", "production"):
        settings = await repo.lifecycle_settings(user.tenant_id)
        if settings and settings["lifecycle_enforced"]:
            await repo.cancel_pending(system_id, "material_change")
            await repo.set_stage(system_id, "assessment", f"material_change:v{int(row['passport_version'])}")
    elif material:
        await repo.cancel_pending(system_id, "material_change")
    return await get_system(system_id, user)


@router.post("/{system_id}/agents")
async def move_agent(system_id: str, body: MoveAgent,
                     user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTRY_EDIT))):
    """Przenosi agenta do tego systemu (z jego dotychczasowego). Oba systemy dostają nową wersję paszportu."""
    target = await repo.get_system(system_id)
    if not target:
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    found = await repo.agent_system_id(body.agent_id)
    if not found:
        raise HTTPException(404, t("aiSystems.errors.agent_not_found"))
    source_id, agent_name = found
    if source_id == system_id:
        return await get_system(system_id, user)
    await repo.move_agent(body.agent_id, system_id)
    note = t("aiSystems.versions.moved_agent", agent=agent_name)
    row = await repo.update_system(system_id, {}, bump_version=True)
    await repo.insert_version(system_id, int(row["passport_version"]), ["agents"], user.id, note)
    if source_id:
        src = await repo.update_system(source_id, {}, bump_version=True)
        if src:
            await repo.insert_version(source_id, int(src["passport_version"]), ["agents"], user.id, note)
    return await get_system(system_id, user)


@router.delete("/{system_id}")
async def delete_system(system_id: str,
                        user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTRY_EDIT))):
    row = await repo.get_system(system_id)
    if not row:
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    if row["agents_total"] > 0:
        raise HTTPException(409, t("aiSystems.errors.system_has_agents"))
    deleted = await repo.delete_empty_system(system_id)
    return {"deleted": deleted, "id": system_id}
