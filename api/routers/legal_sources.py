"""
Źródła prawa (migracja 033): katalog platformy ze wskazaniem, skąd i jak pobierać kolejne wersje aktów.
Odczyt dla każdego zalogowanego (kontekst organizacji — tabela bez tenant_id, GRANT SELECT dla govai_app).
Zapis przyjdzie z panelem wydań katalogu (krok 1h); do tego czasu zmiany przez migracje.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends

from database import get_pool
from dependencies.auth import CurrentUser, get_current_user

router = APIRouter(prefix="/legal-sources", tags=["legal-sources"])


@router.get("")
async def list_legal_sources(jurisdiction: Optional[str] = None,
                             user: CurrentUser = Depends(get_current_user, scope="function")):
    where = "WHERE jurisdiction = $1" if jurisdiction else ""
    args = [jurisdiction.upper()] if jurisdiction else []
    rows = await get_pool().fetch(
        f"""SELECT id, key, jurisdiction, kind, identifier, title, publisher, url, fetch_method, fetch_notes,
                   version_date, in_force_from, authoritative, notes, updated_at
              FROM legal_sources {where}
             ORDER BY jurisdiction, authoritative DESC, version_date DESC NULLS LAST, title""", *args)
    out = []
    for r in rows:
        d = dict(r)
        d["id"] = str(d["id"])
        for k in ("version_date", "in_force_from", "updated_at"):
            if d.get(k) is not None:
                d[k] = d[k].isoformat()
        out.append(d)
    return out
