"""
Symulator polityk i plan przełączenia (etap 2b, CTO-08 / CORE-10 / CORE-12).

`simulate` przechodzi tę samą ścieżkę co handle_chat_completion — agent, model, PII wg profilu, polityki,
wrażliwość, wybór dostawcy, szacunek kosztu — ale NIE wywołuje dostawcy, nie zapisuje audytu ani dziennika
treści i nie zmienia stanu (budżet, nadzór). Opcjonalne nadpisania (reguły polityk / profil PII / tryb PII
w wersji roboczej) pozwalają sprawdzić zmianę przed zapisaniem. Wynik to lista kroków, każdy z decyzją
i uzasadnieniem — panel pokazuje je po kolei.

`failover_plan` liczy dla listy agentów, co się stanie, gdy wskazany dostawca będzie niedostępny: który
dostawca i model przejmie ruch albo że agent zostanie bez dostawcy (dry-run routingu, bez ruchu).
"""
from __future__ import annotations

from typing import Any, Optional

import runtime
from models import PII_MODES, AgentRecord, PIIScanResult, PolicyDecision, ProviderRecord
from pii_profile import from_agent_config
from policy_engine import PolicyEngine
from resilience import attempt_plan, breaker
from tool_policy import ToolPolicy, evaluate_request

_SENSITIVITY_ORDER = {"public": 0, "internal": 1, "confidential": 2, "privileged": 3}


def _provider_view(p: ProviderRecord) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "provider_type": p.provider_type, "priority": p.priority,
            "max_data_sensitivity": p.max_data_sensitivity, "circuit": breaker.status(p.id)}


def _rules_from_override(rules: Any) -> list[dict]:
    out = []
    for r in rules if isinstance(rules, list) else []:
        if not isinstance(r, dict):
            continue
        out.append({
            "policy_code": str(r.get("policy_code") or r.get("name") or "DRAFT"),
            "rule_type": str(r.get("rule_type") or "deny"),
            "condition_json": r.get("condition_json") if isinstance(r.get("condition_json"), dict) else {},
            "action_json": r.get("action_json") if isinstance(r.get("action_json"), dict) else {},
            "priority": int(r.get("priority") or 100),
            "name": str(r.get("name") or r.get("policy_code") or "DRAFT"),
        })
    return out


def _tool_names(body_tools: Any) -> list[str]:
    names = []
    for tool in body_tools if isinstance(body_tools, list) else []:
        fn = tool.get("function") if isinstance(tool, dict) else None
        name = (fn or {}).get("name") if isinstance(fn, dict) else (tool.get("name") if isinstance(tool, dict) else None)
        if isinstance(name, str) and name and name not in names:
            names.append(name[:100])
    return names


async def simulate(tenant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    import proxy   # komponenty (skaner PII, silnik polityk, klasyfikator) są inicjowane w proxy

    agent_id = str(payload.get("agent_id") or "")
    messages = payload.get("messages")
    overrides = payload.get("overrides") if isinstance(payload.get("overrides"), dict) else {}
    steps: list[dict[str, Any]] = []
    result: dict[str, Any] = {"outcome": "allowed", "http_status": 200}

    def finish(outcome: str, status: int, code: Optional[str] = None, **extra: Any) -> dict[str, Any]:
        result.update(outcome=outcome, http_status=status, code=code, **extra)
        return {"steps": steps, "result": result, "tools_declared": _tool_names(payload.get("tools"))}

    if not messages or not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        steps.append({"step": "request", "status": "blocked", "reason": "missing_messages"})
        return finish("invalid", 400, "missing_messages")

    # 1. agent
    agent: Optional[AgentRecord] = await runtime.config.agent(tenant_id, agent_id) if agent_id else None
    if agent is None:
        steps.append({"step": "agent", "status": "blocked", "reason": "unknown_agent", "agent_id": agent_id})
        return finish("blocked", 403, "agent_not_registered")
    agent_step: dict[str, Any] = {"step": "agent", "status": "ok", "agent_id": agent.id, "name": agent.name,
                                  "agent_status": agent.status, "risk_level": agent.risk_level,
                                  "lifecycle_stage": agent.lifecycle_stage, "lifecycle_enforced": agent.lifecycle_enforced}
    if agent.status != "active":
        agent_step.update(status="blocked", reason="agent_inactive")
        steps.append(agent_step)
        return finish("blocked", 403, "agent_inactive")
    lifecycle_reason = agent.lifecycle_blocks(bool(payload.get("pilot_key")))
    if lifecycle_reason:
        agent_step.update(status="blocked", reason="agent_not_approved", detail=lifecycle_reason)
        steps.append(agent_step)
        return finish("blocked", 403, "agent_not_approved")
    steps.append(agent_step)

    # 1.5 model
    requested = str(payload.get("model") or "").strip()
    allowed = agent.effective_allowed_models()
    if not requested or requested == "default":
        model_id = agent.model_id
    elif requested in allowed:
        model_id = requested
    else:
        steps.append({"step": "model", "status": "blocked", "reason": "model_not_allowed", "requested": requested[:100],
                      "allowed_models": allowed})
        return finish("blocked", 400, "model_not_found")
    steps.append({"step": "model", "status": "ok", "model": model_id, "allowed_models": allowed})

    # 1.6 narzędzia (050): polityka agenta albo robocza (overrides.tool_policy = {mode, default, rules})
    draft_tools = overrides.get("tool_policy") if isinstance(overrides.get("tool_policy"), dict) else None
    if draft_tools is not None:
        tp = ToolPolicy(mode=str(draft_tools.get("mode") or agent.tool_policy_mode or "monitor"),
                        default=str(draft_tools.get("default") or agent.tool_default or "allow"),
                        rules={str(k): v for k, v in (draft_tools.get("rules") or {}).items() if isinstance(v, dict)})
    else:
        tp = ToolPolicy.from_agent(agent)
    declared = _tool_names(payload.get("tools"))
    if declared:
        # „jak w trybie enforce”: co zostałoby usunięte, niezależnie od bieżącego trybu agenta
        as_enforce = evaluate_request(ToolPolicy("enforce", tp.default, tp.rules), payload.get("tools"), payload.get("tool_choice"))
        tool_step: dict[str, Any] = {
            "step": "tools", "status": "ok", "mode": tp.mode, "draft": draft_tools is not None, "declared": declared,
            "decisions": [{"tool": n, "decision": tp.decision(n), "access": tp.access(n), "in_policy": n in tp.rules}
                          for n in declared],
            "removed_if_enforced": as_enforce.removed, "approval_required": as_enforce.approval_required,
            "observed": True,
        }
        if tp.mode == "enforce" and as_enforce.error_code:
            tool_step.update(status="blocked", reason="tool_not_allowed", tool=as_enforce.forced)
            steps.append(tool_step)
            return finish("blocked", 403, "tool_not_allowed")
        if as_enforce.removed or as_enforce.approval_required:
            tool_step["status"] = "warn"
        steps.append(tool_step)

    # 2. PII wg profilu (z nadpisaniem w wersji roboczej)
    pii_mode = overrides.get("pii_mode") if overrides.get("pii_mode") in PII_MODES else agent.pii_mode
    pii_mode = pii_mode if pii_mode in PII_MODES else "mask"
    profile_cfg = overrides.get("pii_profile") if isinstance(overrides.get("pii_profile"), dict) else agent.pii_profile
    profile, shadow = from_agent_config(profile_cfg, pii_mode)
    scan = await proxy._run_pii(proxy._pii_scanner.scan_with_profile, messages, profile)
    pii_result: PIIScanResult = scan.as_scan_result()
    pii_step = {
        "step": "pii", "status": "ok", "profile": profile.name, "mode": pii_mode, "shadow": shadow,
        "count": scan.count, "new_count": scan.new_count,
        "entities": [{"entity": e, "action": scan.actions.get(e)} for e in scan.categories],
        "blocking": list(scan.blocking),
        "overridden": "pii_profile" in overrides or "pii_mode" in overrides,
    }
    if scan.blocking and not shadow:
        pii_step["status"] = "blocked"
        steps.append(pii_step)
        return finish("blocked", 403, "pii_detected")
    if scan.blocking and shadow:
        pii_step["status"] = "warn"
        pii_step["would_block"] = True
    steps.append(pii_step)

    # 3. polityki (reguły organizacji albo zestaw roboczy)
    if "policies" in overrides:
        engine = PolicyEngine()
        rules = _rules_from_override(overrides.get("policies"))
        engine.load_rules(rules, agent.tenant_id)
        rules_source = "draft"
        rules_count = len(rules)
    else:
        engine = proxy._policy_engine
        await engine.ensure_loaded(tenant_id, runtime.config.active_policies)
        rules_source = "active"
        rules_count = len(await runtime.config.active_policies(tenant_id))
    decision: PolicyDecision = engine.evaluate(agent, messages, pii_result)
    policy_step = {"step": "policies", "status": "ok", "source": rules_source, "rules": rules_count,
                   "decision": decision.result, "policy_id": decision.policy_id, "reason": decision.reason}
    if decision.result == "blocked":
        policy_step["status"] = "blocked"
        steps.append(policy_step)
        return finish("blocked", 403, "call_blocked", policy_id=decision.policy_id)
    if decision.result == "oversight_required":
        policy_step["status"] = "warn"
        steps.append(policy_step)
        # nadzór: dalsze kroki informacyjnie (dostawca wybierany dopiero po decyzji człowieka)
        result["policy_id"] = decision.policy_id
    else:
        steps.append(policy_step)

    # 3.5 wrażliwość
    sensitivity = proxy._sensitivity_classifier.classify(scan.messages)
    steps.append({"step": "sensitivity", "status": "ok", "level": sensitivity.level, "reasons": list(sensitivity.reasons[:5])})

    # 3.6 routing (dry-run) + plan przełączenia
    candidates = await runtime.config.providers(tenant_id, sensitivity.level)
    primary = next((p for p in candidates if model_id in p.model_ids), None)
    routing: dict[str, Any] = {"step": "routing", "candidates": [_provider_view(p) for p in candidates]}
    if primary is None:
        routing.update(status="blocked", reason="no_eligible_provider", model=model_id)
        steps.append(routing)
        if decision.result == "oversight_required":
            return finish("oversight_required", 202, policy_id=decision.policy_id)
        return finish("no_provider", 503, "no_eligible_provider")
    plan = attempt_plan(agent, primary, model_id, candidates)
    routing.update(status="ok", provider=_provider_view(primary), model=model_id,
                   failover_allowed=bool(getattr(agent, "failover_allowed", True)),
                   failover=[{"provider": _provider_view(p), "model": m} for p, m in plan[1:]])
    if breaker.status(primary.id) == "open":
        routing["status"] = "warn"
        routing["warning"] = "circuit_open"
    steps.append(routing)

    # koszt (szacunek: ~4 znaki na token wejścia, max_tokens jako górna granica wyjścia)
    tokens_in = sum(len(proxy.message_text(m)) // 4 for m in scan.messages)
    max_tokens = int(payload.get("max_tokens") or 0) or 512
    steps.append({"step": "cost", "status": "ok", "tokens_in_estimate": tokens_in, "tokens_out_max": max_tokens,
                  "cost_eur_estimate": proxy._estimate_cost(model_id, tokens_in, max_tokens)})

    if decision.result == "oversight_required":
        return finish("oversight_required", 202, policy_id=decision.policy_id)
    return finish("allowed", 200)


async def failover_plan(tenant_id: str, provider_id: str, agents: list[dict[str, Any]],
                        sensitivity: str = "internal") -> dict[str, Any]:
    """Dla każdego agenta: dostawca pierwotny przy danym poziomie wrażliwości i co przejmie ruch bez `provider_id`."""
    candidates = await runtime.config.providers(tenant_id, sensitivity)
    without = [p for p in candidates if p.id != provider_id]
    out = []
    for a in agents:
        model_id = str(a.get("model_id") or "")
        allowed = [m for m in [model_id, *(a.get("allowed_models") or [])] if m]
        rec = AgentRecord(id=str(a.get("id")), name=str(a.get("name") or ""), status="active", risk_level="limited",
                          requires_oversight=False, model_id=model_id, allowed_data_cats=[], owner_email="", team="",
                          monthly_budget_eur=0.0, tenant_id=tenant_id, allowed_models=allowed[1:],
                          failover_allowed=bool(a.get("failover_allowed", True)))
        primary = next((p for p in candidates if model_id in p.model_ids), None)
        entry: dict[str, Any] = {"agent_id": rec.id, "name": rec.name, "model": model_id,
                                 "primary": _provider_view(primary) if primary else None}
        if primary is None:
            entry.update(status="no_provider", fallback=None)
        elif primary.id != provider_id:
            entry.update(status="unaffected", fallback=None)
        else:
            alt_primary = next((p for p in without if model_id in p.model_ids), None)
            plan = attempt_plan(rec, alt_primary, model_id, without) if alt_primary else []
            if not plan and rec.failover_allowed:
                # ten sam model nigdzie indziej — inne dozwolone modele agenta
                for alt in rec.effective_allowed_models():
                    p = next((p for p in without if alt in p.model_ids), None)
                    if p:
                        plan = [(p, alt)]
                        break
            if plan:
                p, m = plan[0]
                entry.update(status="covered", fallback={"provider": _provider_view(p), "model": m})
            else:
                entry.update(status="uncovered", fallback=None,
                             reason="failover_disabled" if not rec.failover_allowed else "no_alternative")
        out.append(entry)
    summary = {k: sum(1 for e in out if e["status"] == k) for k in ("covered", "uncovered", "unaffected", "no_provider")}
    return {"provider_id": provider_id, "sensitivity": sensitivity, "agents": out, "summary": summary}
