"""
Repozytorium wartości biznesowej (054; CEO-02/03) — JEDYNE miejsce z SQL dla value_cases, value_benefit_lines,
value_cost_lines, value_actuals oraz zapytań portfela (ryzyko, incydenty, KRI, koszt modeli z audytu).
Kontekst organizacji (RLS).
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_CASE_COLS = """c.id, c.system_id, c.version, c.status, c.summary, c.assumptions, c.horizon_years, c.created_by,
                c.created_at, c.updated_at, c.submitted_by, c.submitted_at, c.validated_by, c.validated_by_name,
                c.validated_at, c.validation_note,
                (SELECT u.full_name FROM users u WHERE u.id = c.submitted_by) AS submitted_by_name"""


# ── Przypadki ──────────────────────────────────────────────────────────────────────────────────────────────────

async def list_cases(system_id: str):
    return await get_pool().fetch(f"SELECT {_CASE_COLS} FROM value_cases c WHERE c.system_id = $1 ORDER BY c.version DESC",
                                  system_id)


async def get_case(case_id: str):
    return await get_pool().fetchrow(
        f"""SELECT {_CASE_COLS}, s.name AS system_name FROM value_cases c JOIN ai_systems s ON s.id = c.system_id
             WHERE c.id = $1""", case_id)


async def case_lines(case_ids: list[str]) -> tuple[list, list]:
    if not case_ids:
        return [], []
    pool = get_pool()
    benefits = await pool.fetch(
        """SELECT case_id, kind, description, annual_amount, hours_per_year FROM value_benefit_lines
            WHERE case_id = ANY($1::uuid[]) ORDER BY sort_order, id""", case_ids)
    costs = await pool.fetch(
        """SELECT case_id, kind, description, amount, recurrence FROM value_cost_lines
            WHERE case_id = ANY($1::uuid[]) ORDER BY sort_order, id""", case_ids)
    return list(benefits), list(costs)


async def save_case(system_id: str, case_id: Optional[str], data: dict[str, Any], benefits: list[dict[str, Any]],
                    costs: list[dict[str, Any]], user_id: str) -> str:
    """Zapis wersji roboczej: case_id = istniejący draft/rejected (nadpisanie linii) albo None (nowa wersja)."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            if case_id:
                await conn.execute(
                    """UPDATE value_cases SET summary = $2, assumptions = $3, horizon_years = $4, status = 'draft',
                              validated_by = NULL, validated_by_name = NULL, validated_at = NULL, validation_note = NULL,
                              submitted_by = NULL, submitted_at = NULL, updated_at = NOW()
                        WHERE id = $1""", case_id, data["summary"], data["assumptions"], data["horizon_years"])
                await conn.execute("DELETE FROM value_benefit_lines WHERE case_id = $1", case_id)
                await conn.execute("DELETE FROM value_cost_lines WHERE case_id = $1", case_id)
            else:
                # blokada per system: dwa równoległe zapisy nie dostaną tego samego numeru wersji
                await conn.execute("SELECT 1 FROM ai_systems WHERE id = $1 FOR UPDATE", system_id)
                case_id = str(await conn.fetchval(
                    """INSERT INTO value_cases (system_id, version, summary, assumptions, horizon_years, created_by)
                       VALUES ($1, COALESCE((SELECT MAX(version) FROM value_cases WHERE system_id = $1), 0) + 1, $2, $3, $4, $5)
                       RETURNING id""", system_id, data["summary"], data["assumptions"], data["horizon_years"], user_id))
            for i, b in enumerate(benefits):
                await conn.execute(
                    """INSERT INTO value_benefit_lines (case_id, kind, description, annual_amount, hours_per_year, sort_order)
                       VALUES ($1, $2, $3, $4, $5, $6)""",
                    case_id, b["kind"], b["description"], b["annual_amount"], b.get("hours_per_year"), i)
            for i, c in enumerate(costs):
                await conn.execute(
                    """INSERT INTO value_cost_lines (case_id, kind, description, amount, recurrence, sort_order)
                       VALUES ($1, $2, $3, $4, $5, $6)""", case_id, c["kind"], c["description"], c["amount"], c["recurrence"], i)
            if data.get("org_unit_set"):
                await conn.execute("UPDATE ai_systems SET org_unit_id = $2 WHERE id = $1", system_id, data.get("org_unit_id"))
    return case_id


async def submit_case(case_id: str, user_id: str) -> bool:
    r = await get_pool().fetchval(
        """UPDATE value_cases SET status = 'submitted', submitted_by = $2, submitted_at = NOW(), updated_at = NOW()
            WHERE id = $1 AND status IN ('draft', 'rejected') RETURNING id""", case_id, user_id)
    return r is not None


async def decide_case(case_id: str, outcome: str, user_id: str, user_name: str, note: Optional[str]) -> bool:
    r = await get_pool().fetchval(
        """UPDATE value_cases SET status = $2, validated_by = $3, validated_by_name = $4, validated_at = NOW(),
                  validation_note = $5, updated_at = NOW()
            WHERE id = $1 AND status = 'submitted' RETURNING id""", case_id, outcome, user_id, user_name, note)
    return r is not None


async def delete_draft(case_id: str) -> bool:
    r = await get_pool().fetchval("DELETE FROM value_cases WHERE id = $1 AND status IN ('draft', 'rejected') RETURNING id", case_id)
    return r is not None


# ── Wyniki rzeczywiste ─────────────────────────────────────────────────────────────────────────────────────────

_ACT_COLS = """a.id, a.system_id, a.period, a.benefit_amount, a.cost_amount, a.note, a.status, a.recorded_by, a.recorded_at,
               a.validated_by, a.validated_by_name, a.validated_at, a.validation_note,
               (SELECT u.full_name FROM users u WHERE u.id = a.recorded_by) AS recorded_by_name"""


async def list_actuals(system_id: str):
    return await get_pool().fetch(f"SELECT {_ACT_COLS} FROM value_actuals a WHERE a.system_id = $1 ORDER BY a.period DESC",
                                  system_id)


async def get_actual(actual_id: str):
    return await get_pool().fetchrow(
        f"""SELECT {_ACT_COLS}, s.name AS system_name FROM value_actuals a JOIN ai_systems s ON s.id = a.system_id
             WHERE a.id = $1""", actual_id)


async def upsert_actual(system_id: str, period: str, benefit: float, cost: float, note: Optional[str], user_id: str) -> Optional[str]:
    """Nowy kwartał albo poprawka niezwalidowanego (pending/rejected → pending). Zwalidowany kwartał jest zamknięty."""
    r = await get_pool().fetchval(
        """INSERT INTO value_actuals (system_id, period, benefit_amount, cost_amount, note, recorded_by)
           VALUES ($1, $2, $3, $4, $5, $6)
           ON CONFLICT (tenant_id, system_id, period) DO UPDATE
              SET benefit_amount = EXCLUDED.benefit_amount, cost_amount = EXCLUDED.cost_amount, note = EXCLUDED.note,
                  recorded_by = EXCLUDED.recorded_by, recorded_at = NOW(), status = 'pending',
                  validated_by = NULL, validated_by_name = NULL, validated_at = NULL, validation_note = NULL
            WHERE value_actuals.status <> 'validated'
           RETURNING id""", system_id, period, benefit, cost, note, user_id)
    return str(r) if r else None


async def decide_actual(actual_id: str, outcome: str, user_id: str, user_name: str, note: Optional[str]) -> bool:
    r = await get_pool().fetchval(
        """UPDATE value_actuals SET status = $2, validated_by = $3, validated_by_name = $4, validated_at = NOW(),
                  validation_note = $5
            WHERE id = $1 AND status = 'pending' RETURNING id""", actual_id, outcome, user_id, user_name, note)
    return r is not None


# ── Walidacje i portfel ────────────────────────────────────────────────────────────────────────────────────────

async def pending_validations():
    pool = get_pool()
    cases = await pool.fetch(
        f"""SELECT {_CASE_COLS}, s.name AS system_name FROM value_cases c JOIN ai_systems s ON s.id = c.system_id
             WHERE c.status = 'submitted' ORDER BY c.submitted_at""")
    actuals = await pool.fetch(
        f"""SELECT {_ACT_COLS}, s.name AS system_name FROM value_actuals a JOIN ai_systems s ON s.id = a.system_id
             WHERE a.status = 'pending' ORDER BY a.recorded_at""")
    return list(cases), list(actuals)


async def portfolio_rows(risk_limit: int):
    """Systemy (bez wycofanych) z ostatnim zwalidowanym przypadkiem, ostatnią wersją, jednostką i sygnałami ryzyka."""
    return await get_pool().fetch(
        """SELECT s.id, s.name, s.lifecycle_stage, s.org_unit_id, ou.name AS org_unit_name,
                  (SELECT max(a.risk_level)::text FROM agents a WHERE a.ai_system_id = s.id) AS risk_level,
                  v.id AS validated_case_id, v.version AS validated_version, v.horizon_years,
                  l.id AS latest_case_id, l.version AS latest_version, l.status AS latest_status,
                  (SELECT COALESCE(MAX(r.score), 0) FROM risks r WHERE r.system_id = s.id AND r.status NOT IN ('closed', 'accepted')) AS max_risk_score,
                  (SELECT COUNT(*) FROM risks r WHERE r.system_id = s.id AND r.status NOT IN ('closed', 'accepted') AND r.score >= $1) AS risks_over_limit,
                  (SELECT COUNT(*) FROM incidents i WHERE i.system_id = s.id AND i.severity = 'critical' AND i.status <> 'closed') AS critical_incidents,
                  (SELECT COUNT(*) FROM kri_breaches b JOIN kris k ON k.id = b.kri_id
                    WHERE b.level = 'critical' AND b.status <> 'resolved'
                      AND ((k.scope = 'system' AND k.scope_id = s.id)
                           OR (k.scope = 'agent' AND k.scope_id IN (SELECT a.id FROM agents a WHERE a.ai_system_id = s.id)))) AS critical_kri_breaches,
                  (SELECT COALESCE(SUM(al.cost_eur), 0) FROM audit_log al
                    WHERE al.time >= NOW() - INTERVAL '90 days'
                      AND al.agent_id IN (SELECT a.id FROM agents a WHERE a.ai_system_id = s.id)) AS model_cost_eur_90d,
                  (SELECT d.id FROM decisions d WHERE d.system_id = s.id ORDER BY d.decided_at DESC, d.created_at DESC LIMIT 1) AS last_decision_id,
                  (SELECT d.seq FROM decisions d WHERE d.system_id = s.id ORDER BY d.decided_at DESC, d.created_at DESC LIMIT 1) AS last_decision_seq,
                  (SELECT d.title FROM decisions d WHERE d.system_id = s.id ORDER BY d.decided_at DESC, d.created_at DESC LIMIT 1) AS last_decision_title
             FROM ai_systems s
             LEFT JOIN org_units ou ON ou.id = s.org_unit_id
             LEFT JOIN LATERAL (SELECT c.id, c.version, c.horizon_years FROM value_cases c
                                 WHERE c.system_id = s.id AND c.status = 'validated' ORDER BY c.version DESC LIMIT 1) v ON true
             LEFT JOIN LATERAL (SELECT c.id, c.version, c.status FROM value_cases c
                                 WHERE c.system_id = s.id ORDER BY c.version DESC LIMIT 1) l ON true
            WHERE s.status <> 'retired'
            ORDER BY s.name""", risk_limit)


async def validated_actuals_totals():
    """Suma zwalidowanych wyników rzeczywistych per system (korzyść, koszt, liczba kwartałów)."""
    return await get_pool().fetch(
        """SELECT system_id, SUM(benefit_amount) AS benefit, SUM(cost_amount) AS cost, COUNT(*) AS quarters
             FROM value_actuals WHERE status = 'validated' GROUP BY system_id""")


async def model_cost_eur_90d(system_id: str) -> float:
    v = await get_pool().fetchval(
        """SELECT COALESCE(SUM(al.cost_eur), 0) FROM audit_log al
            WHERE al.time >= NOW() - INTERVAL '90 days'
              AND al.agent_id IN (SELECT a.id FROM agents a WHERE a.ai_system_id = $1)""", system_id)
    return float(v or 0)


# ── Jednostki organizacyjne (031) ──────────────────────────────────────────────────────────────────────────────

async def list_org_units():
    return await get_pool().fetch("SELECT id, code, name, parent_id FROM org_units ORDER BY name")


async def set_org_unit(system_id: str, unit_id: Optional[str]) -> None:
    await get_pool().execute("UPDATE ai_systems SET org_unit_id = $2 WHERE id = $1", system_id, unit_id)


async def org_unit_exists(unit_id: str) -> bool:
    return await get_pool().fetchval("SELECT EXISTS (SELECT 1 FROM org_units WHERE id = $1)", unit_id)


async def insert_org_unit(code: str, name: str) -> Optional[str]:
    r = await get_pool().fetchval(
        "INSERT INTO org_units (code, name) VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING id", code, name)
    return str(r) if r else None
