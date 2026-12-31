"""
Uprawnienia użytkownika (migracja 031): suma uprawnień aktywnych ról z user_roles → role_permissions.

Kody uprawnień to stałe poniżej (area.action) — katalog w tabeli permissions. Routery sprawdzają
require_permission(...) z dependencies.auth; stara kolumna users.role nadal istnieje i trigger w bazie
utrzymuje z niej przypisanie roli systemowej, więc konta tworzone po staremu mają te same uprawnienia
co przed migracją (szablon law_firm = dotychczasowe kontrole require_role).
"""
from __future__ import annotations

from database import get_pool

# ── Katalog (musi odpowiadać db/migrations/031_permissions.sql) ────────────────
AGENTS_REGISTER = "agents.register"
AGENTS_REGISTRY_EDIT = "agents.registry_edit"
AGENTS_GATEWAY_SETTINGS = "agents.gateway_settings"
AGENTS_STATUS = "agents.status"
AGENTS_DELETE = "agents.delete"
AGENTS_TRANSFER = "agents.transfer"
BUDGETS_EDIT = "budgets.edit"
OVERSIGHT_DECIDE = "oversight.decide"
AUDIT_READ = "audit.read"
USERS_READ = "users.read"
USERS_MANAGE = "users.manage"
USERS_MANAGE_ADMINS = "users.manage_admins"
API_KEYS_MANAGE = "api_keys.manage"
GATEWAYS_MANAGE = "gateways.manage"
PROVIDERS_MANAGE = "providers.manage"
POLICIES_MANAGE = "policies.manage"
REQUIREMENTS_MANAGE = "requirements.manage"
REQUIREMENTS_DELETE = "requirements.delete"
SETTINGS_EDIT = "settings.edit"
DEMO_MANAGE = "demo.manage"
# zarezerwowane dla kolejnych kroków (cykl życia, ocena, rada) — zdefiniowane w katalogu, jeszcze nieegzekwowane
LIFECYCLE_SUBMIT = "lifecycle.submit"
LIFECYCLE_APPROVE_CLASSIFICATION = "lifecycle.approve_classification"
LIFECYCLE_APPROVE_TECHNICAL = "lifecycle.approve_technical"
LIFECYCLE_APPROVE_RISK = "lifecycle.approve_risk"
LIFECYCLE_APPROVE_PRODUCTION = "lifecycle.approve_production"
COMPLIANCE_VALIDATE = "compliance.validate"
# ocena i dowody (037)
EVIDENCE_MANAGE = "evidence.manage"
REMEDIATION_MANAGE = "remediation.manage"
RISK_ASSESS = "risk.assess"
RISK_ACCEPT = "risk.accept"
BOARD_READ = "board.read"
# incydenty i KRI (044)
INCIDENTS_MANAGE = "incidents.manage"
INCIDENTS_CLOSE = "incidents.close"
KRI_MANAGE = "kri.manage"
DECISIONS_RECORD = "decisions.record"
# ład: wątki, rada, komitety (047)
BOARD_QUESTION = "board.question"
INTERNAL_AUDIT_READ = "internal_audit.read"
THREADS_POST = "threads.post"
THREADS_INDEPENDENT_OPINION = "threads.independent_opinion"
COMMITTEES_MANAGE = "committees.manage"
SSO_MANAGE = "sso.manage"
# uprawnienia narzędzi agenta (050): wnioski o zmianę polityki / ich akceptacja (maker–checker)
TOOLS_MANAGE = "tools.manage"
TOOLS_APPROVE = "tools.approve"
# integracje (053): webhooki zdarzeń i konektory SIEM
INTEGRATIONS_MANAGE = "integrations.manage"

# wartość biznesowa (054): przypadki wartości i wyniki rzeczywiste; walidacja Finansów (druga osoba)
VALUE_MANAGE = "value.manage"
VALUE_VALIDATE = "value.validate"


async def load_user_permissions(user_id: str) -> frozenset[str]:
    """Uprawnienia użytkownika — wołane w platform_db() przy weryfikacji tokenu (przed kontekstem organizacji).
    Funkcja SQL user_permissions pomija przypisania z datą ważności poza zakresem (delegacje)."""
    rows = await get_pool().fetch("SELECT permission_code FROM user_permissions($1)", user_id)
    return frozenset(r["permission_code"] for r in rows)


async def load_user_roles(user_id: str) -> list[str]:
    """Kody aktywnych ról użytkownika (user_roles w terminie ważności) — panel wybiera z nich widok roli (1g)."""
    rows = await get_pool().fetch(
        """SELECT DISTINCT r.code FROM user_roles ur JOIN roles r ON r.id = ur.role_id
           WHERE ur.user_id = $1 AND ur.valid_from <= NOW() AND (ur.valid_to IS NULL OR ur.valid_to > NOW())
           ORDER BY r.code""",
        user_id,
    )
    return [r["code"] for r in rows]
