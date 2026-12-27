"""Uprawnienia narzędzi agenta (050): wyciąganie narzędzi we wszystkich dialektach, monitor nie zmienia żądania,
enforce usuwa narzędzia deny przed modelem (nagłówek X-GovAI-Tools-Removed), tool_choice na usunięte → 403,
wywołania niedozwolone w odpowiedzi (enforce → 502 / 403 approval, monitor → oznaczenie), strumień tylko oznacza."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tool_policy import ToolPolicy, called_tools, declared_tools, evaluate_request, evaluate_response, forced_tool
from test_openai_api import (AGENT_ID, ANTHROPIC_HEADERS, GOOD_KEY, _response, _sse, client, env,  # noqa: F401
                             scanner)

H = {"X-API-Key": GOOD_KEY, "X-Agent-ID": AGENT_ID}
MSG = [{"role": "user", "content": "Przygotuj odpowiedź dla klienta"}]


def _tools(*names):
    return [{"type": "function", "function": {"name": n, "parameters": {}}} for n in names]


def _set(agent, mode, rules=None, default="allow"):
    agent.tool_policy_mode, agent.tool_default, agent.tool_rules = mode, default, rules or {}


RULES = {"read_crm": {"access": "read", "decision": "allow"},
         "send_email": {"access": "write", "decision": "deny"},
         "initiate_payment": {"access": "execute", "decision": "approval_required"}}


# ── jednostkowo ───────────────────────────────────────────────────────────────

def test_extraction_shapes():
    assert declared_tools(_tools("a", "b", "a")) == ["a", "b"]
    assert declared_tools([{"name": "x"}, "zly", {"function": {}}]) == ["x"]
    assert forced_tool({"type": "function", "function": {"name": "a"}}) == "a"
    assert forced_tool({"type": "function", "name": "b"}) == "b" and forced_tool("auto") is None
    assert called_tools([{"function": {"name": "a", "arguments": "{}"}}]) == ["a"]


def test_policy_decisions_and_modes():
    p = ToolPolicy("enforce", "allow", RULES)
    assert p.decision("send_email") == "deny" and p.decision("other") == "allow"
    assert ToolPolicy("enforce", "deny", RULES).decision("other") == "deny"
    out = evaluate_request(p, _tools("read_crm", "send_email", "initiate_payment"), "auto")
    assert out.removed == ["send_email"] and declared_tools(out.tools) == ["read_crm", "initiate_payment"]
    assert out.approval_required == ["initiate_payment"] and out.error_code is None
    forced = evaluate_request(p, _tools("send_email"), {"type": "function", "function": {"name": "send_email"}})
    assert forced.error_code == "tool_not_allowed"
    mon = evaluate_request(ToolPolicy("monitor", "allow", RULES), _tools("read_crm", "send_email"), None)
    assert mon.tools is None and mon.removed == [] and mon.would_block == ["send_email"]
    assert evaluate_request(ToolPolicy("off", "deny", RULES), _tools("send_email"), None).removed == []
    resp = evaluate_response(p, [{"function": {"name": "send_email"}}])
    assert resp.error_code == "tool_call_not_allowed" and resp.not_allowed == ["send_email"]
    assert evaluate_response(p, [{"function": {"name": "send_email"}}], enforce_blocking=False).error_code is None
    assert evaluate_response(p, [{"function": {"name": "initiate_payment"}}]).error_code == "tool_call_requires_approval"


# ── ścieżka HTTP ──────────────────────────────────────────────────────────────

def test_default_monitor_passes_everything_and_marks(env, client):
    # agent bez konfiguracji = monitor: żądanie do modelu bez zmian, decyzje w metadanych
    env.agent.tool_rules = RULES
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("read_crm", "send_email")}, headers=H)
    assert r.status_code == 200, r.text
    assert declared_tools(env.llm_calls[-1]["tools"]) == ["read_crm", "send_email"]
    assert "x-govai-tools-removed" not in r.headers
    meta = next(a for a in env.audits if a.event_type == "call_completed").metadata
    assert meta["tool_policy"]["mode"] == "monitor" and meta["tool_policy"]["would_block"] == ["send_email"]
    assert meta["tool_policy"]["observed"] is True


def test_enforce_removes_denied_tools_and_sets_header(env, client):
    _set(env.agent, "enforce", RULES)
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("read_crm", "send_email")}, headers=H)
    assert r.status_code == 200, r.text
    assert declared_tools(env.llm_calls[-1]["tools"]) == ["read_crm"]
    assert r.headers["x-govai-tools-removed"] == "send_email"
    meta = next(a for a in env.audits if a.event_type == "call_completed").metadata
    assert meta["tool_policy"]["removed"] == ["send_email"]


def test_enforce_all_tools_removed_drops_tool_choice(env, client):
    _set(env.agent, "enforce", RULES)
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("send_email"), "tool_choice": "required"},
                    headers=H)
    assert r.status_code == 200, r.text
    sent = env.llm_calls[-1]
    assert "tools" not in sent and "tool_choice" not in sent


def test_enforce_default_deny_removes_unknown(env, client):
    _set(env.agent, "enforce", RULES, default="deny")
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("read_crm", "delete_customer")}, headers=H)
    assert r.status_code == 200 and declared_tools(env.llm_calls[-1]["tools"]) == ["read_crm"]
    assert r.headers["x-govai-tools-removed"] == "delete_customer"


def test_enforce_forced_removed_tool_is_403(env, client):
    _set(env.agent, "enforce", RULES)
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("send_email"),
                                                  "tool_choice": {"type": "function", "function": {"name": "send_email"}}},
                    headers=H)
    assert r.status_code == 403 and r.json()["error"]["code"] == "tool_not_allowed"
    assert not env.llm_calls
    ev = next(a for a in env.audits if a.event_type == "tool_not_allowed")
    assert ev.policy_result == "blocked" and ev.block_reason_code == "tool_not_allowed"


def test_hallucinated_tool_call_enforce_502_monitor_marked(env, client):
    _set(env.agent, "enforce", RULES)
    env.llm_response = _response(None, [{"id": "c1", "type": "function", "function": {"name": "send_email", "arguments": "{}"}}])
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("read_crm")}, headers=H)
    assert r.status_code == 502 and r.json()["error"]["code"] == "tool_call_not_allowed"
    ev = next(a for a in env.audits if a.event_type == "tool_call_not_allowed")
    assert ev.metadata["calls_not_allowed"] == ["send_email"] and "arguments" not in str(ev.metadata)

    env.audits.clear()
    _set(env.agent, "monitor", RULES)
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("read_crm")}, headers=H)
    assert r.status_code == 200
    meta = next(a for a in env.audits if a.event_type == "call_completed").metadata
    assert meta["calls_not_allowed"] == ["send_email"]


def test_approval_required_call_blocked_in_enforce(env, client):
    _set(env.agent, "enforce", RULES)
    env.llm_response = _response(None, [{"id": "c1", "type": "function", "function": {"name": "initiate_payment", "arguments": "{}"}}])
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("initiate_payment")}, headers=H)
    assert r.status_code == 403 and r.json()["error"]["code"] == "tool_call_requires_approval"


def test_stream_only_marks(env, client):
    _set(env.agent, "enforce", RULES)
    env.llm_response = _response(None, [{"id": "c1", "type": "function", "function": {"name": "send_email", "arguments": "{}"}}])
    r = client.post("/v1/chat/completions", json={"messages": MSG, "tools": _tools("read_crm"), "stream": True}, headers=H)
    assert r.status_code == 200
    _sse(r.text)
    meta = next(a for a in env.audits if a.event_type == "call_completed").metadata
    assert meta["calls_not_allowed"] == ["send_email"] and meta["tool_calls_unenforced_stream"] is True


def test_dialects_enforced(env, client):
    _set(env.agent, "enforce", RULES)
    anth = {"model": "gpt-4o", "max_tokens": 32, "messages": [{"role": "user", "content": "x"}],
            "tools": [{"name": "read_crm", "input_schema": {"type": "object"}}, {"name": "send_email", "input_schema": {"type": "object"}}]}
    r = client.post("/v1/messages", json=anth, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 200, r.text
    assert declared_tools(env.llm_calls[-1]["tools"]) == ["read_crm"] and r.headers["x-govai-tools-removed"] == "send_email"

    resp = {"model": "gpt-4o", "input": "x", "tools": [{"type": "function", "name": "send_email", "parameters": {}},
                                                        {"type": "function", "name": "read_crm", "parameters": {}}]}
    r = client.post("/v1/responses", json=resp, headers={"Authorization": f"Bearer {GOOD_KEY}"})
    assert r.status_code == 200, r.text
    assert declared_tools(env.llm_calls[-1]["tools"]) == ["read_crm"]

    gem = {"contents": [{"role": "user", "parts": [{"text": "x"}]}],
           "tools": [{"functionDeclarations": [{"name": "send_email"}, {"name": "read_crm"}]}]}
    r = client.post("/v1beta/models/gpt-4o:generateContent", json=gem, headers={"x-goog-api-key": GOOD_KEY})
    assert r.status_code == 200, r.text
    assert declared_tools(env.llm_calls[-1]["tools"]) == ["read_crm"]
