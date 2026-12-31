"""
Profil prawny organizacji (055) — widziany i edytowany przez samą organizację.

  GET   /organization/profile    nazwa, profil produktu, jurysdykcje + typ podmiotu, instytucja finansowa, wielkość
  PATCH /organization/profile    zmiana pól prawnych (uprawnienie settings.edit); pole podane jako null czyści wartość

Pola sterują regułami zastosowania katalogu (applies_when: entity_types, financial_institution, org_sizes). Nie mylić
z tenants.profile (profil produktu: szablony ról) — tego organizacja tu nie zmienia.
"""
from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from database import get_pool
from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/organization", tags=["organization"])

EntityType = Literal["public_authority", "body_governed_by_public_law", "union_body", "private_public_service", "private"]
OrgSize = Literal["sme", "small_mid_cap", "large"]


class LegalProfileUpdate(BaseModel):
    entity_type: Optional[EntityType] = None
    financial_institution: Optional[bool] = None
    org_size: Optional[OrgSize] = None


async def _profile() -> dict:
    row = await get_pool().fetchrow(
        """SELECT id, slug, name, profile, jurisdictions, entity_type, financial_institution, org_size
             FROM tenants WHERE id = current_tenant_id()""")
    return {"id": str(row["id"]), "slug": row["slug"], "name": row["name"], "profile": row["profile"],
            "jurisdictions": list(row["jurisdictions"] or ["EU"]), "entity_type": row["entity_type"],
            "financial_institution": bool(row["financial_institution"]), "org_size": row["org_size"]}


@router.get("/profile")
async def get_profile(user: CurrentUser = Depends(get_current_user, scope="function")):
    return await _profile()


@router.patch("/profile")
async def update_profile(body: LegalProfileUpdate,
                         user: CurrentUser = Depends(require_permission(permissions.SETTINGS_EDIT))):
    fields = body.model_fields_set
    await get_pool().fetchrow(
        "SELECT * FROM set_tenant_legal_profile($1, $2, $3, $4, $5, $6, $7)",
        "entity_type" in fields, body.entity_type,
        "financial_institution" in fields and body.financial_institution is not None, bool(body.financial_institution),
        "org_size" in fields, body.org_size,
        user.id)
    logger.info("Profil prawny organizacji %s zmieniony przez %s: %s", user.tenant_slug, user.email, sorted(fields))
    return await _profile()
