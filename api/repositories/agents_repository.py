"""
Repozytorium agentów — JEDYNE miejsce z SQL dla tabeli agents (oraz audit_log w zakresie statystyk agenta).

Routery i serwisy nigdy nie składają zapytań samodzielnie; wołają te funkcje.
Wszystkie wartości przekazywane jako parametry pozycyjne ($n) — brak interpolacji wartości.

Funkcje zwracają surowy wynik asyncpg (Record / list[Record] / scalar / str) —
formatowanie odpowiedzi pozostaje po stronie routera.
"""
from __future__ import annotations

from typing import Any, Optional


from database import get_pool


async def list_agents(
    risk_level: Optional[str],
    status: Optional[str],
    team: Optional[str],
) -> list:
    """Lista agentów z opcjonalnym filtrowaniem po risk_level / status / team."""
    pool = get_pool()

    conditions = ["1=1"]
    params: list = []
    idx = 1

    if risk_level:
        conditions.append(f"risk_level = ${idx}::risk_level")
        params.append(risk_level); idx += 1
    if status:
        conditions.append(f"status = ${idx}::agent_status")
        params.append(status); idx += 1
    if team:
        conditions.append(f"team ILIKE ${idx}")
        params.append(f"%{team}%"); idx += 1

    where = " AND ".join(conditions)
    return await pool.fetch(
        f"""SELECT id, name, description, owner_name, owner_email, team, failover_allowed,
                   risk_level, annex_iii_cat, legal_basis, status,
                   requires_oversight, model_id, monthly_budget_eur,
                   allowed_data_cats, allowed_models, pii_mode, created_at, updated_at
            FROM agents
            WHERE {where}
            ORDER BY name""",
        *params,
    )


async def insert_agent(
    agent_id: str,
    name: str,
    description: str,
    owner_name: str,
    owner_email: str,
    team: Optional[str],
    risk_level: str,
    annex_iii_cat: Any,
    legal_basis: Any,
    requires_oversight: Any,
    model_id: str,
    monthly_budget: Any,
    allowed_data_cats: list,
    allowed_tools: list,
    allowed_models: Optional[list] = None,
    pii_mode: str = "mask",
    classification_confidence: Optional[str] = None,
    classification_note: Optional[str] = None,
) -> str:
    """Wstawia nowego agenta (status 'active'). Zwraca status z asyncpg.execute.
    allowed_models domyślnie [model_id] (migracja 019); pewność klasyfikacji — migracja 035."""
    pool = get_pool()
    return await pool.execute(
        """INSERT INTO agents (
               id, name, description, owner_name, owner_email, team,
               risk_level, annex_iii_cat, legal_basis, status,
               requires_oversight, model_id, monthly_budget_eur,
               allowed_data_cats, allowed_tools, allowed_models, pii_mode,
               classification_confidence, classification_note
           ) VALUES (
               $1, $2, $3, $4, $5, $6,
               $7::risk_level, $8, $9, 'active'::agent_status,
               $10, $11, $12,
               $13, $14, $15, $16,
               $17, $18
           )""",
        agent_id, name, description, owner_name, owner_email, team,
        risk_level, annex_iii_cat, legal_basis,
        requires_oversight, model_id, monthly_budget,
        allowed_data_cats, allowed_tools,
        allowed_models if allowed_models else [model_id], pii_mode,
        classification_confidence, classification_note,
    )


async def get_agent_by_id(agent_id: str):
    """Pełny wiersz agenta po id (SELECT *). Record|None."""
    pool = get_pool()
    return await pool.fetchrow("SELECT * FROM agents WHERE id = $1", agent_id)


async def get_agent_status(agent_id: str):
    """Zwraca id, name, status agenta. Record|None."""
    pool = get_pool()
    return await pool.fetchrow("SELECT id, name, status FROM agents WHERE id = $1", agent_id)


async def update_status(agent_id: str, status: str) -> str:
    """Zmienia status agenta (cast ::agent_status). Zwraca status z asyncpg.execute."""
    pool = get_pool()
    return await pool.execute(
        "UPDATE agents SET status = $1::agent_status, updated_at = NOW() WHERE id = $2",
        status, agent_id,
    )


async def agent_has_history(agent_id: str) -> bool:
    """Czy agent ma wpisy w dzienniku audytu lub kolejce nadzoru (wtedy nie wolno go usunąć)."""
    pool = get_pool()
    return await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM audit_log WHERE agent_id = $1)"
        " OR EXISTS (SELECT 1 FROM oversight_queue WHERE agent_id = $1)",
        agent_id,
    )


async def delete_retired_agent(agent_id: str):
    """
    Usuwa wycofanego agenta bez historii; klucze API agenta są unieważniane (FK ustawia agent_id
    na NULL — nieaktywny klucz bez agenta nie przejdzie przez bramkę). Warunki powtórzone w DELETE,
    żeby wywołanie zapisane między sprawdzeniem a usunięciem nie zostało osierocone. Record|None.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("UPDATE api_keys SET active = false WHERE agent_id = $1", agent_id)
            return await conn.fetchrow(
                """DELETE FROM agents a
                    WHERE a.id = $1 AND a.status = 'retired'
                      AND NOT EXISTS (SELECT 1 FROM audit_log WHERE agent_id = a.id)
                      AND NOT EXISTS (SELECT 1 FROM oversight_queue WHERE agent_id = a.id)
                RETURNING a.id, a.name""",
                agent_id,
            )


async def get_agent_id_only(agent_id: str):
    """Zwraca wyłącznie id agenta (sprawdzenie istnienia). Record|None."""
    pool = get_pool()
    return await pool.fetchrow("SELECT id FROM agents WHERE id = $1", agent_id)


# Pola tekstowe (ISO string z frontendu), które muszą trafić do kolumn
# date/timestamptz — bez jawnego castu asyncpg odmawia zakodowania str jako
# datetime (TypeError: expected a datetime.date or datetime.datetime instance).
_SIMPLE_CASTS = {
    "last_reviewed_at": "::timestamptz",
    "next_review_date": "::date",
}


async def update_registry(
    agent_id: str,
    simple_values: dict,
    array_values: dict,
    compliance_decl: Optional[dict],
    pii_profile: Optional[dict] = None,
    feature_rules: Optional[list] = None,
) -> str:
    """
    Partial update danych rejestru agenta.

    simple_values   — {kolumna: wartość} dla pól skalarnych (przypisanie bez castu,
                      poza polami dat — zob. _SIMPLE_CASTS),
    array_values    — {kolumna: wartość} dla pól tablicowych (cast ::text[]),
    compliance_decl — natywny dict deklaracji lub None (kodek jsonb puli, cast ::jsonb).

    Buduje dynamiczny SET w tej samej kolejności co dotychczas:
    pola skalarne -> pola tablicowe -> compliance_decl -> updated_at.
    Zwraca status z asyncpg.execute.
    """
    pool = get_pool()

    updates: list = []
    params: list = []
    idx = 1

    for field, val in simple_values.items():
        cast = _SIMPLE_CASTS.get(field, "")
        updates.append(f"{field} = ${idx}{cast}")
        params.append(val); idx += 1

    for field, val in array_values.items():
        updates.append(f"{field} = ${idx}::text[]")
        params.append(val); idx += 1

    if compliance_decl is not None:
        updates.append(f"compliance_decl = ${idx}::jsonb")
        params.append(compliance_decl); idx += 1

    # Profil PII (E1.6): natywny dict (kodek jsonb); {} = NULL — powrót do profilu z pii_mode.
    if pii_profile is not None:
        if pii_profile == {}:
            updates.append("pii_profile = NULL")
        else:
            updates.append(f"pii_profile = ${idx}::jsonb")
            params.append(pii_profile); idx += 1

    # Reguły funkcji (E8.2): lista (kodek jsonb); [] = NULL — bez reguł.
    if feature_rules is not None:
        if feature_rules == []:
            updates.append("feature_rules = NULL")
        else:
            updates.append(f"feature_rules = ${idx}::jsonb")
            params.append(feature_rules); idx += 1

    updates.append("updated_at = NOW()")
    params.append(agent_id)
    return await pool.execute(
        f"UPDATE agents SET {', '.join(updates)} WHERE id = ${idx}",
        *params,
    )


async def get_agent_name(agent_id: str):
    """Zwraca id, name agenta. Record|None."""
    pool = get_pool()
    return await pool.fetchrow("SELECT id, name FROM agents WHERE id = $1", agent_id)


async def fetch_stats_totals(agent_id: str, days: str):
    """Agregaty wywołań agenta z audit_log za ostatnie N dni. Record."""
    pool = get_pool()
    return await pool.fetchrow(
        """SELECT
               COUNT(*)                                              AS total_calls,
               COUNT(*) FILTER (WHERE policy_result = 'blocked')    AS blocked_calls,
               COUNT(*) FILTER (WHERE policy_result = 'oversight_required') AS oversight_calls,
               COUNT(*) FILTER (WHERE pii_count > 0)                AS pii_calls,
               ROUND(AVG(latency_ms))                               AS avg_latency_ms,
               MAX(latency_ms)                                       AS max_latency_ms,
               COALESCE(SUM(cost_eur), 0)                           AS total_cost_eur,
               COALESCE(SUM(tokens_in), 0)                          AS total_tokens_in,
               COALESCE(SUM(tokens_out), 0)                         AS total_tokens_out,
               COALESCE(SUM(pii_count), 0)                          AS total_pii_detected
           FROM audit_log
           WHERE agent_id = $1
             AND time > NOW() - ($2 || ' days')::INTERVAL""",
        agent_id, days,
    )


async def fetch_stats_daily(agent_id: str, days: str) -> list:
    """Dzienny rozkład wywołań agenta z audit_log za ostatnie N dni. list[Record]."""
    pool = get_pool()
    return await pool.fetch(
        """SELECT
               DATE_TRUNC('day', time) AS day,
               COUNT(*)                AS calls,
               COUNT(*) FILTER (WHERE policy_result = 'blocked') AS blocked,
               COALESCE(SUM(cost_eur), 0) AS cost_eur
           FROM audit_log
           WHERE agent_id = $1
             AND time > NOW() - ($2 || ' days')::INTERVAL
           GROUP BY 1
           ORDER BY 1""",
        agent_id, days,
    )


# ── Powiązania agenta: klucze API i reguły funkcji (ochrona przed wycofaniem używanego agenta) ──

async def retire_dependencies(agent_id: str) -> dict[str, list[str]]:
    """Co przestanie działać po wycofaniu agenta: aktywne klucze API przypięte do agenta oraz aktywni
    agenci, których reguły funkcji kierują do niego wywołania (E8.7). Nazwy do komunikatu."""
    pool = get_pool()
    keys = await pool.fetch(
        "SELECT name FROM api_keys WHERE agent_id = $1 AND active ORDER BY name", agent_id)
    owners = await pool.fetch(
        """SELECT DISTINCT a.name FROM agents a, jsonb_array_elements(COALESCE(a.feature_rules, '[]'::jsonb)) r
            WHERE a.status <> 'retired' AND a.id <> $1 AND r->>'agent_id' = $1::text
            ORDER BY a.name""", agent_id)
    return {"api_keys": [r["name"] for r in keys], "rule_owners": [r["name"] for r in owners]}


async def transfer_bindings(source_id: str, target_id: str) -> dict:
    """Przenosi powiązania agenta source na target (ta sama organizacja — RLS): aktywne klucze API,
    odwołania w regułach funkcji innych agentów oraz własne reguły funkcji source (gdy target ich nie ma).
    Jedna transakcja (kontekst żądania)."""
    pool = get_pool()
    status = await pool.execute(
        "UPDATE api_keys SET agent_id = $2 WHERE agent_id = $1 AND active", source_id, target_id)
    keys_moved = int(status.split()[-1]) if status else 0

    rules_rewritten = 0
    rows = await pool.fetch(
        """SELECT a.id, a.feature_rules FROM agents a
            WHERE a.id <> $1 AND EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(a.feature_rules, '[]'::jsonb)) r
                                         WHERE r->>'agent_id' = $1::text)""", source_id)
    for row in rows:
        rules = row["feature_rules"] if isinstance(row["feature_rules"], list) else []
        new_rules = []
        for r in rules:
            if isinstance(r, dict) and r.get("agent_id") == str(source_id):
                r = {**r}
                if str(row["id"]) == str(target_id):
                    r.pop("agent_id")          # reguła celu wskazywałaby samego siebie — zostaje sama etykieta
                else:
                    r["agent_id"] = str(target_id)
                rules_rewritten += 1
            new_rules.append(r)
        # Natywna lista — pula API ma kodek jsonb (bez json.dumps).
        await pool.execute("UPDATE agents SET feature_rules = $2::jsonb, updated_at = NOW() WHERE id = $1",
                           row["id"], new_rules)

    copied = await pool.fetchval(
        """UPDATE agents t SET feature_rules = s.feature_rules, updated_at = NOW()
             FROM agents s
            WHERE t.id = $2 AND s.id = $1
              AND COALESCE(jsonb_array_length(s.feature_rules), 0) > 0
              AND COALESCE(jsonb_array_length(t.feature_rules), 0) = 0
           RETURNING jsonb_array_length(t.feature_rules)""", source_id, target_id)
    return {"api_keys_moved": keys_moved, "rule_references_rewritten": rules_rewritten,
            "feature_rules_copied": int(copied or 0)}
