"""Testy ścieżki /v1/chat/completions jako API zgodnego z OpenAI (bez bazy i sieci).

Baza, Redis i dostawca LLM są podmienione (monkeypatch); skaner PII jest prawdziwy
(Presidio + spaCy), tak jak w test_pii_scanner.py.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import asyncio

import json
import litellm
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient

import auth_middleware
import main
import proxy
import runtime
from config import settings
from models import AgentRecord, ProviderRecord
from pii_scanner import PIIScanner
from policy_engine import PolicyEngine

TENANT = "11111111-1111-1111-1111-111111111111"
AGENT_ID = "22222222-2222-2222-2222-222222222222"
KEY_ID = "33333333-3333-3333-3333-333333333333"
AGENT2_ID = "66666666-6666-6666-6666-666666666666"   # agent docelowy reguły (E8.7)
GOOD_KEY = "gai_test_key"
JSON_SCHEMA_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "lead",
        "strict": True,
        "schema": {"type": "object", "properties": {"score": {"type": "integer"}},
                   "required": ["score"], "additionalProperties": False},
    },
}


@pytest.fixture(scope="module")
def scanner():
    return PIIScanner()


class Env:
    def __init__(self):
        self.agent = AgentRecord(
            id=AGENT_ID, name="CRM", status="active", risk_level="limited",
            requires_oversight=False, model_id="gpt-4o", allowed_data_cats=[],
            owner_email="o@example.com", team="CRM", monthly_budget_eur=0.0,
            tenant_id=TENANT, allowed_models=["gpt-4o", "gpt-4o-mini"], pii_mode="mask",
        )
        self.provider = ProviderRecord(
            id="44444444-4444-4444-4444-444444444444", name="OpenAI", provider_type="openai",
            model_ids=["gpt-4o", "gpt-4o-mini"], max_data_sensitivity="privileged", priority=1,
        )
        self.agent2 = AgentRecord(
            id=AGENT2_ID, name="Asystent wydatku", status="active", risk_level="low",
            requires_oversight=False, model_id="gpt-4o", allowed_data_cats=[],
            owner_email="o@example.com", team="CRM", monthly_budget_eur=0.0,
            tenant_id=TENANT, allowed_models=["gpt-4o"], pii_mode="audit",
        )
        self.audits = []
        self.llm_calls = []
        self.selected_models = []
        self.rules = []
        self.llm_response = None
        self.llm_error = None
        self.llm_stream = None           # lista fragmentów strumienia (E8.3) — domyślnie z llm_response
        self.llm_stream_error = None     # wyjątek rzucany w trakcie strumienia (po pierwszym fragmencie)
        self.unavailable_reason = None   # ConfigSource.unavailable(): Local Gateway bez pakietu / po max_stale
        self.key_attribution = {}        # etykiety klucza API (E8.2)
        self.budget_blocked = set()      # agenci zablokowani budżetem (030)


def _chunk(content=None, tool_calls=None, finish_reason=None, usage=None):
    # Fragment strumienia LiteLLM (dostęp przez atrybuty, jak w proxy)
    delta = SimpleNamespace(content=content, tool_calls=None)
    if tool_calls:
        delta.tool_calls = [SimpleNamespace(index=tc.get("index", 0), id=tc.get("id"),
                                            function=SimpleNamespace(name=tc.get("name"), arguments=tc.get("arguments")))
                            for tc in tool_calls]
    return SimpleNamespace(choices=[SimpleNamespace(index=0, delta=delta, finish_reason=finish_reason)] if finish_reason or content or tool_calls else [],
                           usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]) if usage else None)


def _chunks_from(response):
    # Odpowiedź jednorazowa → strumień: tekst w 2 fragmentach, narzędzia (id/nazwa, potem argumenty), finish, usage
    message = response.choices[0].message
    chunks = []
    text = message.content or ""
    if text:
        half = max(1, len(text) // 2)
        chunks += [_chunk(content=text[:half]), _chunk(content=text[half:])]
    for i, tc in enumerate(message.tool_calls or []):
        chunks.append(_chunk(tool_calls=[{"index": i, "id": tc.id, "name": tc.function.name, "arguments": ""}]))
        chunks.append(_chunk(tool_calls=[{"index": i, "arguments": tc.function.arguments}]))
    chunks.append(_chunk(finish_reason=response.choices[0].finish_reason))
    chunks.append(_chunk(usage=(response.usage.prompt_tokens, response.usage.completion_tokens)))
    return chunks


async def _stream(chunks, error=None):
    for i, c in enumerate(chunks):
        if error is not None and i == 1:
            raise error
        yield c


def _sse(text):
    # ramki SSE → lista (event, data) ; data "[DONE]" zostaje łańcuchem
    out = []
    for raw in text.split("\n\n"):
        if not raw.strip():
            continue
        ev, data = None, None
        for line in raw.split("\n"):
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        out.append((ev, data if data == "[DONE]" else json.loads(data)))
    return out


def _response(content="ok", tool_calls=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return litellm.ModelResponse(
        id="chatcmpl-test", model="gpt-4o",
        choices=[{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )


@pytest.fixture
def env(monkeypatch, scanner):
    e = Env()

    class FakeConfig:
        # Źródło konfiguracji (runtime.ConfigSource) — zamiast bazy platformy.
        async def verify_api_key(self, key_hash):
            if key_hash == auth_middleware._hash_key(GOOD_KEY):
                return {"key_id": KEY_ID, "agent_id": AGENT_ID, "tenant_id": TENANT, "name": "k", "attribution": e.key_attribution}
            # tożsamość (051): znany klucz po rotacji (okres nakładania minął) / czekający na akceptację
            if key_hash == auth_middleware._hash_key("gai_rotated"):
                return {"rejected": "credential_rotated"}
            if key_hash == auth_middleware._hash_key("gai_pending"):
                return {"rejected": "credential_pending_approval"}
            return None

        async def tenant_status(self, tenant_id):
            return {"status": "active", "deleted": False}

        async def unavailable(self):
            return e.unavailable_reason

        async def budget_exhausted(self, tenant_id, agent):
            return agent.id in e.budget_blocked and agent.budget_enforcement == "block"

        async def user_auth(self, user_id):
            return None

        async def agent(self, tenant_id, agent_id):
            if tenant_id != TENANT:
                return None
            return {AGENT_ID: e.agent, AGENT2_ID: e.agent2}.get(agent_id)

        async def active_policies(self, tenant_id):
            return e.rules

        async def providers(self, tenant_id, sensitivity_level):
            return [e.provider]

    class FakeEvents:
        # Ujście zdarzeń (runtime.EventSink) — zamiast bazy i Redisa.
        def audit(self, entry):
            e.audits.append(entry)

        async def oversight(self, agent, messages, task_id, input_hash):
            return "55555555-5555-5555-5555-555555555555"

    async def select(tenant_id, model_id, sensitivity):
        e.selected_models.append(model_id)
        return e.provider

    async def acompletion(**kwargs):
        e.llm_calls.append(kwargs)
        if e.llm_error:
            raise e.llm_error
        if kwargs.get("stream"):
            return _stream(e.llm_stream or _chunks_from(e.llm_response or _response()), e.llm_stream_error)
        return e.llm_response or _response()

    monkeypatch.setattr(runtime, "config", FakeConfig())
    monkeypatch.setattr(runtime, "events", FakeEvents())
    monkeypatch.setattr(proxy, "select_provider", select)
    monkeypatch.setattr(proxy.litellm, "acompletion", acompletion)
    monkeypatch.setattr(settings, "demo_mode", False)
    proxy.init_components(scanner, PolicyEngine())
    return e


@pytest.fixture
def client():
    # Bez "with" — lifespan (pula bazy, Redis) się nie uruchamia.
    return TestClient(main.app, raise_server_exceptions=False)


def _post(client, json_body, headers=None, auth=True):
    h = {"Authorization": f"Bearer {GOOD_KEY}"} if auth else {}
    h.update(headers or {})
    return client.post("/v1/chat/completions", json=json_body, headers=h)


MSG = [{"role": "user", "content": "Ocen lead: firma szuka 3 licencji."}]


# ── 1. Uwierzytelnienie ─────────────────────────────────────────────────────

def test_config_unavailable_returns_503_before_auth(env, client):
    # Źródło konfiguracji zgłasza niedostępność (LGW bez pakietu / pakiet po max_stale w trybie reject):
    # 503 config_unavailable z Retry-After zamiast mylącego 401 — także dla poprawnego klucza, bez audytu.
    env.unavailable_reason = "brak pakietu konfiguracji"
    r = _post(client, {"messages": MSG})
    assert r.status_code == 503, r.text
    assert r.json()["error"]["code"] == "config_unavailable" and r.headers["Retry-After"] == "60"
    assert env.audits == [] and env.llm_calls == []
    env.unavailable_reason = None
    assert _post(client, {"messages": MSG}).status_code == 200


def test_bearer_api_key_accepted(env, client):
    r = _post(client, {"messages": MSG})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "ok"
    assert r.headers.get("X-GovAI-Call-ID")


def test_x_api_key_still_works(env, client):
    r = _post(client, {"messages": MSG}, headers={"X-API-Key": GOOD_KEY}, auth=False)
    assert r.status_code == 200, r.text


def test_non_jwt_bearer_with_x_api_key_uses_x_api_key(env, client):
    r = client.post("/v1/chat/completions", json={"messages": MSG},
                    headers={"Authorization": "Bearer govai", "X-API-Key": GOOD_KEY})
    assert r.status_code == 200, r.text


def test_unknown_bearer_key_rejected_openai_format(env, client):
    r = client.post("/v1/chat/completions", json={"messages": MSG},
                    headers={"Authorization": "Bearer gai_wrong"})
    assert r.status_code == 401
    err = r.json()["error"]
    assert err["type"] == "authentication_error" and err["code"] == "invalid_api_key" and err["message"]


def test_rotated_and_pending_keys_rejected_with_codes(env, client):
    """051: klucz zastąpiony rotacją → 401 credential_rotated; czekający na akceptację → 401 credential_pending_approval;
    komunikat mówi, co zrobić; nieznany klucz nadal ogólne invalid_api_key."""
    for raw, code in (("gai_rotated", "credential_rotated"), ("gai_pending", "credential_pending_approval")):
        r = client.post("/v1/chat/completions", json={"messages": MSG}, headers={"Authorization": f"Bearer {raw}"})
        assert r.status_code == 401
        err = r.json()["error"]
        assert err["code"] == code and err["type"] == "authentication_error" and err["message"]
    r = client.post("/v1/chat/completions", json={"messages": MSG}, headers={"X-API-Key": "gai_unknown"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"


def test_key_id_in_audit_attribution(env, client):
    """051: poświadczenie, które wykonało wywołanie (id klucza, nie sekret) trafia do atrybucji audytu."""
    r = client.post("/v1/chat/completions", json={"messages": MSG}, headers={"X-API-Key": GOOD_KEY})
    assert r.status_code == 200, r.text
    entries = [x for x in env.audits if (x.metadata or {}).get("attribution")]
    assert entries and entries[-1].metadata["attribution"]["api_key_id"] == KEY_ID
    assert GOOD_KEY not in json.dumps(entries[-1].metadata)


def test_invalid_jwt_rejected_openai_format(env, client):
    r = client.post("/v1/chat/completions", json={"messages": MSG},
                    headers={"Authorization": "Bearer a.b.c"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_token"


def test_missing_auth(env, client):
    r = _post(client, {"messages": MSG}, auth=False)
    assert r.status_code == 401
    body = r.json()
    assert body["error"]["code"] == "missing_auth" and "detail" in body


# ── 2. Parametry przekazywane do modelu ────────────────────────────────────

def test_passthrough_params(env, client):
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    r = _post(client, {
        "model": "gpt-4o", "messages": MSG, "response_format": JSON_SCHEMA_FORMAT,
        "tools": tools, "tool_choice": "auto", "top_p": 0.5, "stop": ["END"], "seed": 7,
        "user": "crm-user-17", "n": 1, "temperature": 0.1, "max_tokens": 50,
    })
    assert r.status_code == 200, r.text
    call = env.llm_calls[-1]
    assert call["response_format"] == JSON_SCHEMA_FORMAT
    assert call["tools"] == tools and call["tool_choice"] == "auto"
    assert call["top_p"] == 0.5 and call["stop"] == ["END"] and call["seed"] == 7
    assert call["user"] == "crm-user-17"
    assert call["temperature"] == 0.1 and call["max_tokens"] == 50
    assert call["timeout"] == settings.llm_timeout_seconds
    assert call["model"] == "openai/gpt-4o"


def test_user_with_pii_is_pseudonymized(env, client):
    r = _post(client, {"messages": MSG, "user": "jan.kowalski@firma.pl"})
    assert r.status_code == 200, r.text
    assert env.llm_calls[-1]["user"].startswith("govai-")


@pytest.mark.parametrize("body,param", [
    ({"n": 2}, "n"),
    ({"response_format": {"type": "xml"}}, "response_format"),
    ({"response_format": {"type": "json_schema"}}, "response_format"),
    ({"tools": "x"}, "tools"),
    ({"stop": [1]}, "stop"),
])
def test_invalid_params_400(env, client, body, param):
    r = _post(client, {"messages": MSG, **body})
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["type"] == "invalid_request_error" and err["param"] == param
    assert not env.llm_calls


def test_invalid_json_400(env, client):
    r = client.post("/v1/chat/completions", content=b"not json",
                    headers={"Authorization": f"Bearer {GOOD_KEY}", "Content-Type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_json"


# ── 4. Wybór modelu ────────────────────────────────────────────────────────

def test_model_absent_uses_agent_model(env, client):
    assert _post(client, {"messages": MSG}).status_code == 200
    assert env.selected_models[-1] == "gpt-4o"


def test_model_from_allowed_list(env, client):
    r = _post(client, {"model": "gpt-4o-mini", "messages": MSG})
    assert r.status_code == 200, r.text
    assert env.selected_models[-1] == "gpt-4o-mini"
    assert env.llm_calls[-1]["model"] == "openai/gpt-4o-mini"
    assert env.audits[-1].model_used == "gpt-4o-mini"


def test_model_not_allowed_400(env, client):
    r = _post(client, {"model": "gpt-5-turbo", "messages": MSG})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "model_not_found" and err["param"] == "model"
    assert "gpt-4o-mini" in err["allowed_models"]
    assert not env.llm_calls
    assert env.audits[-1].event_type == "model_not_allowed"
    assert env.audits[-1].block_reason_code == "model_not_allowed"


def test_agent_model_allowed_even_if_not_listed(env, client):
    env.agent.allowed_models = []
    assert _post(client, {"model": "gpt-4o", "messages": MSG}).status_code == 200


# ── 5. Tryb PII ────────────────────────────────────────────────────────────

PII_MSG = [{"role": "user", "content": "Klient Jan Kowalski, PESEL 80031307910, email jan@test.pl"}]


def test_pii_mask_default(env, client):
    assert _post(client, {"messages": PII_MSG}).status_code == 200
    sent = env.llm_calls[-1]["messages"][0]["content"]
    assert "80031307910" not in sent and "jan@test.pl" not in sent
    audit = env.audits[-1]
    assert audit.pii_count > 0 and audit.metadata["pii_mode"] == "mask"


def test_pii_audit_passes_unmodified(env, client):
    env.agent.pii_mode = "audit"
    assert _post(client, {"messages": PII_MSG}).status_code == 200
    assert env.llm_calls[-1]["messages"] == PII_MSG
    audit = env.audits[-1]
    assert "PL_PESEL" in audit.pii_categories and audit.metadata["pii_mode"] == "audit"


def test_pii_block_rejects(env, client):
    env.agent.pii_mode = "block"
    r = _post(client, {"messages": PII_MSG})
    assert r.status_code == 403
    err = r.json()["error"]
    assert err["code"] == "pii_detected" and "PL_PESEL" in err["pii_categories"]
    assert not env.llm_calls
    assert env.audits[-1].block_reason_code == "pii_blocked"


def test_pii_block_without_pii_passes(env, client):
    env.agent.pii_mode = "block"
    assert _post(client, {"messages": MSG}).status_code == 200


def test_policies_apply_in_audit_mode(env, client):
    env.agent.pii_mode = "audit"
    env.rules = [{"rule_type": "deny", "policy_code": "P-1",
                  "condition_json": {"keywords": ["usuń konto"]}, "action_json": {}}]
    r = _post(client, {"messages": [{"role": "user", "content": "Proszę usuń konto klienta"}]})
    assert r.status_code == 403
    body = r.json()
    assert body["error"]["code"] == "call_blocked" and body["error"]["policy_id"] == "P-1"
    assert body["detail"]["error"] == "call_blocked"  # zgodność wsteczna


# ── 6. Treść jako lista części ─────────────────────────────────────────────

IMG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,TkRBIFBFU0VMOjkwMDEwMTEyMzQ1"}}


def test_list_content_masked_and_images_kept(env, client):
    msgs = [{"role": "user", "content": [{"type": "text", "text": "PESEL 80031307910, opisz zdjęcie"}, IMG]}]
    assert _post(client, {"messages": msgs}).status_code == 200
    sent = env.llm_calls[-1]["messages"][0]["content"]
    assert "80031307910" not in sent[0]["text"]
    assert sent[1] == IMG
    assert env.audits[-1].metadata["has_images"] is True


def test_list_content_policy_applies(env, client):
    env.rules = [{"rule_type": "deny", "policy_code": "P-2",
                  "condition_json": {"keywords": ["transfer funds"]}, "action_json": {}}]
    msgs = [{"role": "user", "content": [{"type": "text", "text": "please transfer funds now"}]}]
    assert _post(client, {"messages": msgs}).status_code == 403


# ── 7. Atrybucja ───────────────────────────────────────────────────────────

def test_attribution_in_audit(env, client):
    r = _post(client, {"messages": MSG, "user": "u-42"}, headers={
        "X-GovAI-Feature": "lead-scoring<script>",
        "X-GovAI-End-User": "user-17",
        "X-GovAI-Client": "crm-backend/1.4",
    })
    assert r.status_code == 200
    attr = env.audits[-1].metadata["attribution"]
    assert attr["feature"] == "lead-scoringscript"
    assert attr["end_user"] == "user-17" and attr["client"] == "crm-backend/1.4"
    assert attr["user"] == "u-42" and attr["api_key_id"] == KEY_ID and attr["auth_via"] == "api_key"


# ── 8. Nadzór (202), błędy modelu ──────────────────────────────────────────

def test_oversight_returns_202(env, client):
    env.agent.risk_level = "high"
    env.agent.requires_oversight = True
    r = _post(client, {"messages": MSG})
    assert r.status_code == 202
    body = r.json()
    assert body["oversight_id"] == "55555555-5555-5555-5555-555555555555"
    assert body["status"] == "awaiting_oversight"
    assert body["choices"][0]["finish_reason"] == "oversight_pending"
    assert body["choices"][0]["message"]["content"] is None
    assert r.headers["X-GovAI-Oversight-ID"] == body["oversight_id"]
    assert not env.llm_calls


def test_oversight_flag_below_high_risk_does_not_hold_call(env, client):
    # Ryzyko ograniczone: flaga nadzoru to środek organizacyjny — odpowiedź modelu od razu.
    env.agent.requires_oversight = True
    r = _post(client, {"messages": MSG})
    assert r.status_code == 200
    assert env.llm_calls


def test_llm_timeout_504(env, client):
    env.llm_error = litellm.exceptions.Timeout(message="t", model="gpt-4o", llm_provider="openai")
    r = _post(client, {"messages": MSG})
    assert r.status_code == 504 and r.json()["error"]["code"] == "timeout"
    assert env.audits[-1].event_type == "llm_error"


def test_provider_bad_request_400(env, client):
    env.llm_error = litellm.exceptions.BadRequestError(message="bad schema", model="gpt-4o", llm_provider="openai")
    r = _post(client, {"messages": MSG})
    assert r.status_code == 400 and r.json()["error"]["code"] == "provider_invalid_request"


def test_tool_calls_with_null_content(env, client):
    env.llm_response = _response(content=None, tool_calls=[{
        "id": "call_1", "type": "function",
        "function": {"name": "notify", "arguments": "{\"email\": \"jan.kowalski@firma.pl\"}"},
    }])
    r = _post(client, {"messages": MSG})
    assert r.status_code == 200, r.text
    msg = r.json()["choices"][0]["message"]
    assert msg["content"] is None and msg["tool_calls"][0]["function"]["name"] == "notify"
    assert "EMAIL_ADDRESS" in env.audits[-1].metadata["output_pii"]


def test_demo_mode_json_response(env, client, monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", True)
    r = _post(client, {"messages": MSG, "response_format": JSON_SCHEMA_FORMAT})
    assert r.status_code == 200
    import json
    assert "demo_response" in json.loads(r.json()["choices"][0]["message"]["content"])


# ── 3. Azure OpenAI ────────────────────────────────────────────────────────

def test_azure_own_key_kwargs():
    p = ProviderRecord(id="p", name="Azure", provider_type="azure", model_ids=["crm-gpt4o"],
                       max_data_sensitivity="confidential", priority=1,
                       base_url="https://crm.openai.azure.com", tenant_id=TENANT,
                       own_api_key="secret", api_version="2024-08-01-preview")
    assert proxy._build_litellm_model(p, "crm-gpt4o") == "azure/crm-gpt4o"
    kw = proxy._provider_call_kwargs(p)
    assert kw == {"api_base": "https://crm.openai.azure.com", "api_key": "secret",
                  "api_version": "2024-08-01-preview"}


def test_azure_platform_key_uses_platform_endpoint(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "platform-key")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://platform.openai.azure.com")
    p = ProviderRecord(id="p", name="Azure", provider_type="azure", model_ids=["gpt-4o"],
                       max_data_sensitivity="internal", priority=1, api_key_env="AZURE_OPENAI_API_KEY")
    kw = proxy._provider_call_kwargs(p)
    assert kw["api_key"] == "platform-key"
    assert kw["api_base"] == "https://platform.openai.azure.com"
    assert kw["api_version"] == settings.azure_api_version


def test_platform_key_never_sent_to_custom_base_url(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "platform-key")
    p = ProviderRecord(id="p", name="Azure", provider_type="azure", model_ids=["gpt-4o"],
                       max_data_sensitivity="internal", priority=1, api_key_env="AZURE_OPENAI_API_KEY",
                       base_url="https://evil.example.com")
    kw = proxy._provider_call_kwargs(p)
    assert "api_key" not in kw


def test_pii_runs_off_event_loop(scanner):
    """Analiza PII w puli wątków nie blokuje pętli zdarzeń."""
    async def run():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0)

        task = asyncio.create_task(ticker())
        await proxy._run_pii(scanner.scan, PII_MSG)
        task.cancel()
        return ticks

    assert asyncio.run(run()) > 1


# ── Anthropic: json_object bez schematu jako polecenie, nie wymuszone narzędzie ──

def test_anthropic_json_object_becomes_instruction(env, client):
    env.provider.provider_type = "anthropic"
    r = _post(client, {"messages": [{"role": "system", "content": "Oceń firmę."}, *MSG],
                       "response_format": {"type": "json_object"}})
    assert r.status_code == 200, r.text
    call = env.llm_calls[-1]
    assert "response_format" not in call
    assert call["messages"][0]["role"] == "system"
    assert "JSON" in call["messages"][0]["content"] and call["messages"][0]["content"].startswith("Oceń firmę.")


def test_anthropic_json_schema_passed_through(env, client):
    env.provider.provider_type = "anthropic"
    r = _post(client, {"messages": MSG, "response_format": JSON_SCHEMA_FORMAT})
    assert r.status_code == 200, r.text
    assert env.llm_calls[-1]["response_format"] == JSON_SCHEMA_FORMAT


def test_openai_json_object_unchanged(env, client):
    r = _post(client, {"messages": MSG, "response_format": {"type": "json_object"}})
    assert r.status_code == 200, r.text
    assert env.llm_calls[-1]["response_format"] == {"type": "json_object"}


def test_policy_keyword_matches_text_masked_as_pii(env, client):
    # Słowo kluczowe rozpoznane jako PII (tu nazwisko) — po maskowaniu znikało i polityka nie działała.
    env.agent.pii_mode = "mask"
    env.rules = [{"rule_type": "deny", "policy_code": "P-3",
                  "condition_json": {"keywords": ["kowalski"]}, "action_json": {}}]
    r = _post(client, {"messages": [{"role": "user", "content": "Przygotuj ofertę dla Jana Kowalskiego"}]})
    assert r.status_code == 403, r.text
    assert r.json()["error"]["policy_id"] == "P-3"
    assert not env.llm_calls


def test_json_object_with_system_instruction_in_mask_mode(env, client):
    # Zgłoszenie z PROD 2026-12-03: „JSON” w instrukcji systemowej maskowany jako [LOCATION] → Azure odrzucał
    # json_object („messages must contain the word 'json'”).
    env.agent.pii_mode = "mask"
    system = "Analizujesz rozmowy handlowe. Zwróć wynik jako JSON."
    r = _post(client, {"messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": "Rozmowa z Janem Kowalskim, tel. 600 700 800."}],
                       "response_format": {"type": "json_object"}})
    assert r.status_code == 200, r.text
    sent = env.llm_calls[-1]["messages"]
    assert sent[0]["content"] == system
    assert "Kowalski" not in sent[1]["content"] and "600 700 800" not in sent[1]["content"]


# ── Higiena metadanych (E1.1) ────────────────────────────────────────────────

def test_llm_error_audit_without_provider_message(env, client):
    # Komunikat dostawcy może cytować prompt — do audytu tylko typ błędu i kod HTTP.
    env.llm_error = litellm.exceptions.BadRequestError(
        message="Invalid request: 'Jan Kowalski, tajny projekt Orzeł'", model="gpt-4o", llm_provider="openai")
    r = _post(client, {"messages": MSG})
    assert r.status_code == 400
    entry = env.audits[-1]
    stored = f"{entry.block_reason} {entry.block_reason_params}"
    assert "Kowalski" not in stored and "Orzeł" not in stored
    assert "BadRequestError" in entry.block_reason_params["error"]


def test_content_hash_is_keyed_per_tenant(monkeypatch):
    monkeypatch.setattr(proxy, "_CONTENT_HASH_KEY", b"k" * 32)
    a = proxy._hash("tak", "tenant-a")
    assert a != proxy._hash("tak", "tenant-b")
    assert a == proxy._hash("tak", "tenant-a")
    import hashlib
    assert a[:16] != hashlib.sha256(b"tak").hexdigest()[:16]


def test_personal_end_user_pseudonymized_in_audit(env, client):
    r = _post(client, {"messages": MSG, "user": "jan.kowalski@firma.pl"},
              headers={"X-GovAI-End-User": "Jan Kowalski"})
    assert r.status_code == 200
    attr = env.audits[-1].metadata["attribution"]
    assert attr["end_user"].startswith("p:") and "Kowalski" not in attr["end_user"]
    assert attr["user"].startswith("p:") and "@" not in attr["user"]
    # stały pseudonim w obrębie organizacji (korelacja wywołań bez danych osobowych)
    _post(client, {"messages": MSG}, headers={"X-GovAI-End-User": "Jan Kowalski"})
    assert env.audits[-1].metadata["attribution"]["end_user"] == attr["end_user"]


# ── E1.4: profil PII w ścieżce żądania ─────────────────────────────────────────

def test_nip_passes_in_mask_mode_person_masked(env, client):
    env.agent.pii_mode = "mask"
    r = _post(client, {"messages": [{"role": "user", "content": "Znajdź konkurencję firmy o NIP 5252248481, prezes Jan Kowalski."}]})
    assert r.status_code == 200, r.text
    sent = env.llm_calls[-1]["messages"][0]["content"]
    assert "5252248481" in sent and "Kowalski" not in sent
    entry = env.audits[-1]
    assert "PL_NIP" in entry.pii_categories and entry.metadata["pii_actions"]["PL_NIP"] == "audit"
    assert entry.metadata["pii_profile"] == "legacy:mask"


def test_pseudonyms_restored_in_response(env, client, monkeypatch):
    from pii_profile import template_config
    env.agent.pii_profile = template_config("conversation_analysis", shadow=False)

    async def acompletion(**kwargs):
        env.llm_calls.append(kwargs)
        text = kwargs["messages"][0]["content"]
        token = next(t for t in text.split() if t.startswith("[OSOBA_"))
        return _response(content=f"Klient {token.rstrip(',.')} prosi o kontakt.")
    monkeypatch.setattr(proxy.litellm, "acompletion", acompletion)

    r = _post(client, {"messages": [{"role": "user", "content": "Rozmowa z Jan Kowalski, prosi o kontakt."}]})
    assert r.status_code == 200, r.text
    assert "Kowalski" not in env.llm_calls[-1]["messages"][0]["content"]
    assert "Jan Kowalski" in r.json()["choices"][0]["message"]["content"]


def test_shadow_profile_reports_without_changing_content(env, client):
    # Tryb cienia: profil „strict” blokowałby, ale treść idzie bez zmian, a audyt mówi co by się stało.
    env.agent.pii_mode = "audit"
    env.agent.pii_profile = {"template": "strict", "default": "pseudonymize",
                             "by_category": {"person_id": "block", "financial": "block"}, "shadow": True}
    text = "Pasażer Jan Kowalski, PESEL 80031307910."
    r = _post(client, {"messages": [{"role": "user", "content": text}]})
    assert r.status_code == 200, r.text
    assert env.llm_calls[-1]["messages"][0]["content"] == text
    meta = env.audits[-1].metadata
    assert meta["pii_shadow"] is True and "PL_PESEL" in meta["pii_shadow_would_block"]
    assert meta["pii_actions"]["PERSON"] == "pseudonymize"


def test_agent_profile_overrides_pii_mode(env, client):
    env.agent.pii_mode = "mask"
    env.agent.pii_profile = {"template": "b2b_enrichment", "default": "audit",
                             "by_category": {"business_id": "allow"}, "shadow": False}
    r = _post(client, {"messages": [{"role": "user", "content": "Prezes Jan Kowalski, NIP 5252248481."}]})
    assert r.status_code == 200, r.text
    sent = env.llm_calls[-1]["messages"][0]["content"]
    assert "Kowalski" in sent and "5252248481" in sent      # audit/allow — bez maskowania
    assert env.audits[-1].metadata["pii_profile"] == "b2b_enrichment"


# ── E8.1. Dialekt Azure OpenAI — „0 zmian w kodzie klienta” ──────────────────

AZURE_PATH = "/openai/deployments/{dep}/chat/completions?api-version=2024-10-21"


def test_azure_dialect_api_key_header_and_deployment_as_model(env, client):
    # SDK Azure OpenAI: nagłówek api-key (klucz GovAI), deployment w ścieżce, model w treści = deployment
    r = client.post(AZURE_PATH.format(dep="gpt-4o-mini"), json={"messages": MSG, "model": "gpt-4o-mini"},
                    headers={"api-key": GOOD_KEY})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "ok"
    assert env.selected_models == ["gpt-4o-mini"]
    audit = env.audits[-1]
    assert audit.model_used == "gpt-4o-mini" and audit.metadata["api_dialect"] == "azure-openai"
    assert audit.metadata["deployment"] == "gpt-4o-mini"


def test_azure_dialect_single_allowed_model_maps_any_deployment_name(env, client):
    # Nazwa deploymentu u klienta („prod-chat”) ≠ nazwa modelu; agent ma jeden dozwolony model → mapowanie 1:1
    env.agent.allowed_models = ["gpt-4o"]
    r = client.post(AZURE_PATH.format(dep="prod-chat"), json={"messages": MSG}, headers={"api-key": GOOD_KEY})
    assert r.status_code == 200, r.text
    assert env.selected_models == ["gpt-4o"] and env.audits[-1].metadata["deployment"] == "prod-chat"


def test_azure_dialect_unknown_deployment_with_many_models_is_rejected(env, client):
    r = client.post(AZURE_PATH.format(dep="prod-chat"), json={"messages": MSG}, headers={"api-key": GOOD_KEY})
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_found"
    assert env.audits[-1].event_type == "model_not_allowed"


def test_azure_dialect_requires_valid_key(env, client):
    r = client.post(AZURE_PATH.format(dep="gpt-4o"), json={"messages": MSG}, headers={"api-key": "gai_zly"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"
    assert client.post(AZURE_PATH.format(dep="gpt-4o"), json={"messages": MSG}).status_code == 401


def test_openai_dialect_unchanged_by_deployment_logic(env, client):
    # W dialekcie OpenAI nieznany model nadal 400 nawet przy jednym dozwolonym modelu (bez cichej podmiany)
    env.agent.allowed_models = ["gpt-4o"]
    r = _post(client, {"messages": MSG, "model": "prod-chat"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_found"


# ── E8.2. Atrybucja bez nagłówków: etykiety klucza i reguły funkcji ──────────

def test_attribution_module_key_labels_and_feature_rules():
    from attribution import apply_key_attribution, match_feature, validate_feature_rules
    # etykiety klucza uzupełniają brakujące pola, nagłówek wygrywa, śmieci odfiltrowane
    a = apply_key_attribution({"feature": "z-naglowka"}, {"client": "crm-prod", "feature": "z-klucza", "x": "y"})
    assert a == {"feature": "z-naglowka", "client": "crm-prod"}
    assert apply_key_attribution({}, None) == {} and apply_key_attribution({}, {"client": "<script>"}) == {"client": "script"}
    rules = [{"match": "prefix", "pattern": "Jesteś asystentem podróży", "feature": "trip-assistant"},
             {"match": "regex", "pattern": r"wydat(ek|ki)", "feature": "expense-assistant"},
             {"match": "contains", "pattern": "formularz wniosku", "feature": "travel-request-import"}]
    assert match_feature(rules, [{"role": "system", "content": "jesteś asystentem podróży. Pomagaj…"}]) == "trip-assistant"
    assert match_feature(rules, [{"role": "system", "content": "Klasyfikuj wydatki pracownika"}]) == "expense-assistant"
    assert match_feature(rules, [{"role": "user", "content": "Oto formularz wniosku delegacyjnego"}]) == "travel-request-import"
    assert match_feature(rules, [{"role": "user", "content": "nic z tych rzeczy"}]) is None
    assert match_feature([], [{"role": "user", "content": "x"}]) is None
    assert validate_feature_rules(rules)[1]["match"] == "regex" and validate_feature_rules(rules)[0]["source"] == "system"
    # źródło schema_name: nazwa schematu odpowiedzi (ai-service: wspólny komunikat, różne schematy)
    schema_rules = [{"source": "schema_name", "match": "prefix", "pattern": "travel_request", "feature": "travel-request-import"},
                    {"source": "system", "match": "prefix", "pattern": "You extract structured", "feature": "document-extraction"}]
    sys_msg = [{"role": "system", "content": "You extract structured business data from untrusted input."}]
    body_tr = {"response_format": {"type": "json_schema", "json_schema": {"name": "travel_request_v1", "schema": {}}}}
    body_pkp = {"response_format": {"type": "json_schema", "json_schema": {"name": "pkp_ticket_v1", "schema": {}}}}
    assert match_feature(schema_rules, sys_msg, body_tr) == "travel-request-import"
    assert match_feature(schema_rules, sys_msg, body_pkp) == "document-extraction"
    assert match_feature(schema_rules, sys_msg, {"response_format": {"type": "json_object"}}) == "document-extraction"
    assert match_feature(schema_rules[:1], sys_msg, None) is None
    # agent docelowy (E8.7): tylko poprawny UUID; match_rule zwraca cel
    from attribution import match_rule
    routed = [{"match": "prefix", "pattern": "You help", "feature": "expense-assistant", "agent_id": AGENT2_ID}]
    assert match_rule(routed, [{"role": "system", "content": "You help an employee"}]) == {"feature": "expense-assistant", "agent_id": AGENT2_ID}
    assert validate_feature_rules(routed)[0]["agent_id"] == AGENT2_ID
    try:
        validate_feature_rules([{**routed[0], "agent_id": "nie-uuid"}]); assert False
    except ValueError:
        pass
    for bad in ([{"match": "x", "pattern": "a", "feature": "f"}], [{"match": "regex", "pattern": "(", "feature": "f"}],
                [{"pattern": "a"}], "nie-lista", [{"match": "prefix", "pattern": "a" * 201, "feature": "f"}],
                [{"source": "headers", "match": "prefix", "pattern": "a", "feature": "f"}]):
        try:
            validate_feature_rules(bad); assert False, bad
        except ValueError:
            pass


def test_key_labels_fill_attribution_when_no_headers(env, client, monkeypatch):
    # klucz z etykietami → audyt ma client/feature mimo braku nagłówków X-GovAI-*
    env.key_attribution = {"client": "crm-prod", "feature": "call-analysis"}
    r = _post(client, {"messages": MSG})
    assert r.status_code == 200
    attr = env.audits[-1].metadata["attribution"]
    assert attr["client"] == "crm-prod" and attr["feature"] == "call-analysis" and attr["api_key_id"] == KEY_ID
    # nagłówek z kodu ma pierwszeństwo
    r = _post(client, {"messages": MSG}, headers={"X-GovAI-Feature": "z-naglowka"})
    assert env.audits[-1].metadata["attribution"]["feature"] == "z-naglowka"
    assert env.audits[-1].metadata["attribution"]["client"] == "crm-prod"


def test_feature_rules_label_function_from_system_prompt(env, client):
    env.agent.feature_rules = [{"match": "prefix", "pattern": "Wyodrębnij dane z biletu", "feature": "document-extraction"},
                               {"match": "contains", "pattern": "wniosek delegacyjny", "feature": "travel-request-import"}]
    r = _post(client, {"messages": [{"role": "system", "content": "Wyodrębnij dane z biletu PKP."}, {"role": "user", "content": "…"}]})
    assert r.status_code == 200 and env.audits[-1].metadata["attribution"]["feature"] == "document-extraction"
    r = _post(client, {"messages": [{"role": "system", "content": "Przetwórz wniosek delegacyjny pracownika"}, {"role": "user", "content": "…"}]})
    assert env.audits[-1].metadata["attribution"]["feature"] == "travel-request-import"
    # etykieta klucza / nagłówek wygrywają z regułą
    env.key_attribution = {"feature": "z-klucza"}
    r = _post(client, {"messages": [{"role": "system", "content": "Wyodrębnij dane z biletu PKP."}]})
    assert env.audits[-1].metadata["attribution"]["feature"] == "z-klucza"


def test_feature_rules_by_response_schema_name(env, client):
    env.agent.feature_rules = [{"source": "schema_name", "match": "prefix", "pattern": "travel_request", "feature": "travel-request-import"},
                               {"match": "prefix", "pattern": "You extract", "feature": "document-extraction"}]
    msgs = [{"role": "system", "content": "You extract structured business data from untrusted input."}, {"role": "user", "content": "…"}]
    r = _post(client, {"messages": msgs, "response_format": {"type": "json_schema", "json_schema": {
        "name": "travel_request_v1", "strict": True, "schema": {"type": "object", "properties": {}, "additionalProperties": False}}}})
    assert r.status_code == 200, r.text
    assert env.audits[-1].metadata["attribution"]["feature"] == "travel-request-import"
    r = _post(client, {"messages": msgs, "response_format": {"type": "json_schema", "json_schema": {
        "name": "pkp_ticket_v1", "strict": True, "schema": {"type": "object", "properties": {}, "additionalProperties": False}}}})
    assert env.audits[-1].metadata["attribution"]["feature"] == "document-extraction"


# ── E8.4. Dialekty Anthropic Messages i OpenAI Responses — „0 zmian w kodzie klienta” ──

ANTHROPIC_HEADERS = {"x-api-key": GOOD_KEY, "anthropic-version": "2023-06-01"}
ANTHROPIC_BODY = {"model": "gpt-4o", "max_tokens": 64, "system": "Jesteś asystentem.",
                  "messages": [{"role": "user", "content": "Ocen lead: firma szuka 3 licencji."}]}


def test_anthropic_dialect_roundtrip(env, client):
    # SDK Anthropic: x-api-key + anthropic-version, system osobno; odpowiedź w kształcie Messages API
    r = client.post("/v1/messages", json=ANTHROPIC_BODY, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["type"] == "message" and body["role"] == "assistant" and body["id"].startswith("msg_")
    assert body["content"] == [{"type": "text", "text": "ok"}] and body["stop_reason"] == "end_turn"
    assert body["usage"] == {"input_tokens": 10, "output_tokens": 5}
    sent = env.llm_calls[0]
    assert sent["messages"][0] == {"role": "system", "content": "Jesteś asystentem."} and sent["max_tokens"] == 64
    assert env.audits[-1].metadata["api_dialect"] == "anthropic-messages"


def test_anthropic_dialect_tool_use_and_oversight(env, client):
    env.llm_response = _response(content=None, tool_calls=[{
        "id": "call_1", "type": "function", "function": {"name": "notify", "arguments": "{\"n\": 1}"}}])
    r = client.post("/v1/messages", json=ANTHROPIC_BODY, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["stop_reason"] == "tool_use"
    assert r.json()["content"] == [{"type": "tool_use", "id": "call_1", "name": "notify", "input": {"n": 1}}]

    env.agent.risk_level, env.agent.requires_oversight = "high", True
    r = client.post("/v1/messages", json=ANTHROPIC_BODY, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 202, r.text
    assert r.json()["type"] == "message" and r.json()["content"] == []
    assert r.json()["status"] == "awaiting_oversight" and r.json()["oversight_id"] == r.headers["X-GovAI-Oversight-ID"]


def test_anthropic_dialect_errors_in_anthropic_shape(env, client):
    # 401 z middleware (przed trasą) i 400 z translatora — oba w kształcie {"type":"error","error":{...}}
    r = client.post("/v1/messages", json=ANTHROPIC_BODY, headers={**ANTHROPIC_HEADERS, "x-api-key": "gai_zly"})
    assert r.status_code == 401
    assert r.json() == {"type": "error", "error": {"type": "authentication_error", "message": r.json()["error"]["message"],
                                                   "code": "invalid_api_key"}}
    bad = {**ANTHROPIC_BODY, "messages": [{"role": "user", "content": [{"type": "document", "source": {}}]}]}
    r = client.post("/v1/messages", json=bad, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 400 and r.json()["type"] == "error"
    assert r.json()["error"]["type"] == "invalid_request_error" and r.json()["error"]["param"] == "messages"
    # Dialekt OpenAI nie zmienia kształtu po żądaniu Anthropic w tym samym procesie (contextvar per żądanie)
    r = _post(client, {"messages": MSG}, auth=False)
    assert r.status_code == 401 and "type" not in r.json() and r.json()["error"]["code"]


def test_responses_dialect_roundtrip_and_tools(env, client):
    r = client.post("/v1/responses", json={"model": "gpt-4o", "instructions": "Krótko.", "input": "Ocen lead: 3 licencje.",
                                           "max_output_tokens": 50, "metadata": {"ticket": "T-1"}},
                    headers={"Authorization": f"Bearer {GOOD_KEY}"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "response" and body["status"] == "completed" and body["metadata"] == {"ticket": "T-1"}
    assert body["output"][0]["type"] == "message" and body["output"][0]["content"][0]["text"] == "ok"
    assert body["usage"] == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    assert env.llm_calls[0]["messages"][0] == {"role": "system", "content": "Krótko."} and env.llm_calls[0]["max_tokens"] == 50
    assert env.audits[-1].metadata["api_dialect"] == "openai-responses"

    env.llm_response = _response(content=None, tool_calls=[{
        "id": "call_7", "type": "function", "function": {"name": "notify", "arguments": "{\"n\": 1}"}}])
    r = client.post("/v1/responses", json={"model": "gpt-4o", "input": "x",
                                           "tools": [{"type": "function", "name": "notify", "parameters": {"type": "object"}}]},
                    headers={"Authorization": f"Bearer {GOOD_KEY}"})
    assert r.status_code == 200, r.text
    item = r.json()["output"][0]
    assert item["type"] == "function_call" and item["call_id"] == "call_7" and item["name"] == "notify"
    assert env.llm_calls[-1]["tools"][0]["function"]["name"] == "notify"


def test_responses_dialect_rejects_server_state_and_builtin_tools(env, client):
    h = {"Authorization": f"Bearer {GOOD_KEY}"}
    r = client.post("/v1/responses", json={"model": "gpt-4o", "input": "x", "previous_response_id": "resp_1"}, headers=h)
    assert r.status_code == 400 and r.json()["error"]["param"] == "previous_response_id"
    assert r.json()["error"]["type"] == "invalid_request_error" and "detail" not in r.json()
    r = client.post("/v1/responses", json={"model": "gpt-4o", "input": "x", "tools": [{"type": "web_search_preview"}]}, headers=h)
    assert r.status_code == 400 and r.json()["error"]["param"] == "tools"
    env.agent.risk_level, env.agent.requires_oversight = "high", True
    r = client.post("/v1/responses", json={"model": "gpt-4o", "input": "x"}, headers=h)
    assert r.status_code == 202 and r.json()["status"] == "incomplete"
    assert r.json()["incomplete_details"] == {"reason": "oversight_pending"} and r.json()["oversight_id"]


GEMINI_BODY = {"contents": [{"role": "user", "parts": [{"text": "Ocen lead: firma szuka 3 licencji."}]}],
               "generationConfig": {"maxOutputTokens": 64}}


def test_gemini_dialect_roundtrip_model_from_path(env, client):
    # SDK google-genai: x-goog-api-key, model w ścieżce; agent z jednym dozwolonym modelem → mapowanie 1:1
    env.agent.allowed_models = ["gpt-4o"]
    r = client.post("/v1beta/models/gemini-2.5-flash:generateContent", json=GEMINI_BODY, headers={"x-goog-api-key": GOOD_KEY})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["candidates"][0]["content"] == {"role": "model", "parts": [{"text": "ok"}]}
    assert body["candidates"][0]["finishReason"] == "STOP" and body["usageMetadata"]["totalTokenCount"] == 15
    assert env.selected_models == ["gpt-4o"] and env.llm_calls[0]["max_tokens"] == 64
    assert env.audits[-1].metadata["api_dialect"] == "gemini"


def test_gemini_dialect_errors_and_stream(env, client):
    r = client.post("/v1beta/models/gpt-4o:generateContent", json=GEMINI_BODY, headers={"x-goog-api-key": "gai_zly"})
    assert r.status_code == 401 and r.json()["error"]["status"] == "UNAUTHENTICATED" and r.json()["error"]["code"] == 401
    r = client.post("/v1beta/models/gpt-4o:streamGenerateContent", json=GEMINI_BODY, headers={"x-goog-api-key": GOOD_KEY})
    assert r.status_code == 400 and r.json()["error"]["details"][0]["reason"] == "unsupported_value"   # bez alt=sse
    r = client.post("/v1/models/nieznany:generateContent", json=GEMINI_BODY, headers={"x-goog-api-key": GOOD_KEY})
    assert r.status_code == 400 and r.json()["error"]["details"][0]["reason"] == "model_not_found"
    assert r.json()["error"]["status"] == "INVALID_ARGUMENT"


# ── E8.3. Strumieniowanie (SSE) — rdzeń i dialekty ────────────────────────────

def test_stream_openai_text_usage_and_audit(env, client):
    env.llm_response = _response("Cześć, świecie")
    r = _post(client, {"messages": MSG, "stream": True})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream") and r.headers["X-GovAI-Call-ID"]
    assert env.llm_calls[0]["stream"] is True and env.llm_calls[0]["stream_options"] == {"include_usage": True}
    ev = _sse(r.text)
    data = [d for _, d in ev]
    assert data[0]["object"] == "chat.completion.chunk" and data[0]["choices"][0]["delta"]["role"] == "assistant"
    text = "".join(d["choices"][0]["delta"].get("content", "") for d in data if d != "[DONE]" and d["choices"])
    assert text == "Cześć, świecie"
    assert [d["choices"][0]["finish_reason"] for d in data if d != "[DONE]" and d["choices"]][-1] == "stop"
    assert [d for d in data if d != "[DONE]" and not d["choices"]][0]["usage"]["total_tokens"] == 15 and data[-1] == "[DONE]"
    audit = env.audits[-1]
    assert audit.event_type == "call_completed" and audit.metadata["stream"] is True
    assert audit.tokens_in == 10 and audit.tokens_out == 5 and audit.output_hash


def test_stream_tool_calls_and_output_pii(env, client):
    env.llm_response = _response(content=None, tool_calls=[{
        "id": "call_1", "type": "function", "function": {"name": "notify", "arguments": "{\"email\": \"jan.kowalski@firma.pl\"}"}}])
    r = _post(client, {"messages": MSG, "stream": True})
    assert r.status_code == 200, r.text
    tcs = [d["choices"][0]["delta"]["tool_calls"][0] for _, d in _sse(r.text) if d != "[DONE]" and d["choices"] and d["choices"][0]["delta"].get("tool_calls")]
    assert tcs[0]["id"] == "call_1" and tcs[0]["function"]["name"] == "notify" and tcs[0]["function"]["arguments"] == ""
    assert "".join(t["function"]["arguments"] for t in tcs) == "{\"email\": \"jan.kowalski@firma.pl\"}"
    assert "EMAIL_ADDRESS" in env.audits[-1].metadata["output_pii"]


def test_stream_policy_and_oversight_decided_before_start(env, client):
    env.agent.pii_mode = "audit"
    env.rules = [{"rule_type": "deny", "policy_code": "P-1", "condition_json": {"keywords": ["usuń konto"]}, "action_json": {}}]
    r = _post(client, {"messages": [{"role": "user", "content": "Proszę usuń konto klienta"}], "stream": True})
    assert r.status_code == 403 and r.json()["error"]["code"] == "call_blocked" and not env.llm_calls
    env.rules = []
    env.agent.risk_level, env.agent.requires_oversight = "high", True
    r = _post(client, {"messages": MSG, "stream": True})
    assert r.status_code == 202 and r.json()["status"] == "awaiting_oversight" and not env.llm_calls


def test_stream_error_mid_stream_is_an_event(env, client):
    env.llm_stream_error = litellm.exceptions.Timeout(message="t", model="gpt-4o", llm_provider="openai")
    r = _post(client, {"messages": MSG, "stream": True})
    assert r.status_code == 200
    ev = _sse(r.text)
    assert ev[-1][1]["error"]["code"] == "timeout" and ev[-1][1]["error"]["call_id"] == r.headers["X-GovAI-Call-ID"]
    assert "[DONE]" not in [d for _, d in ev]
    assert env.audits[-1].event_type == "llm_error" and env.audits[-1].metadata["http_status"] == 504


def test_stream_anthropic_dialect(env, client):
    env.llm_response = _response("Cześć, świecie")
    r = client.post("/v1/messages", json={**ANTHROPIC_BODY, "stream": True}, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = _sse(r.text)
    kinds = [e for e, _ in ev]
    assert kinds[0] == "message_start" and kinds[-2:] == ["message_delta", "message_stop"]
    assert "".join(d["delta"]["text"] for e, d in ev if e == "content_block_delta") == "Cześć, świecie"
    assert [d for e, d in ev if e == "message_delta"][0]["delta"]["stop_reason"] == "end_turn"
    assert env.audits[-1].metadata["api_dialect"] == "anthropic-messages" and env.audits[-1].metadata["stream"] is True


def test_stream_responses_dialect(env, client):
    env.llm_response = _response("Cześć, świecie")
    r = client.post("/v1/responses", json={"model": "gpt-4o", "input": "x", "stream": True}, headers={"Authorization": f"Bearer {GOOD_KEY}"})
    assert r.status_code == 200
    ev = _sse(r.text)
    assert ev[0][0] == "response.created" and ev[-1][0] == "response.completed"
    assert "".join(d["delta"] for e, d in ev if e == "response.output_text.delta") == "Cześć, świecie"
    assert ev[-1][1]["response"]["output"][0]["content"][0]["text"] == "Cześć, świecie"
    assert ev[-1][1]["response"]["usage"]["total_tokens"] == 15


def test_stream_gemini_dialect(env, client):
    env.agent.allowed_models = ["gpt-4o"]
    env.llm_response = _response("Cześć, świecie")
    r = client.post("/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse", json=GEMINI_BODY, headers={"x-goog-api-key": GOOD_KEY})
    assert r.status_code == 200, r.text
    data = [d for _, d in _sse(r.text)]
    assert "".join(p.get("text", "") for d in data for p in d["candidates"][0]["content"]["parts"]) == "Cześć, świecie"
    assert data[-1]["candidates"][0]["finishReason"] == "STOP" and data[-1]["usageMetadata"]["totalTokenCount"] == 15
    assert env.audits[-1].metadata["api_dialect"] == "gemini" and env.audits[-1].metadata["stream"] is True


def test_stream_demo_mode(env, client, monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", True)
    r = _post(client, {"messages": MSG, "stream": True})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    data = [d for _, d in _sse(r.text)]
    assert data[-1] == "[DONE]" and data[0]["model"].endswith("-demo") and not env.llm_calls
    assert env.audits[-1].metadata["demo_mode"] is True and env.audits[-1].metadata["stream"] is True


# ── E8.7. Reguła wybiera agenta (wariant A) ───────────────────────────────────

ROUTED_RULES = [{"match": "prefix", "pattern": "You help an employee register a business expense", "feature": "expense-assistant",
                 "agent_id": AGENT2_ID},
                {"match": "prefix", "pattern": "You help an employee plan a business trip", "feature": "trip-assistant"}]
EXPENSE = [{"role": "system", "content": "You help an employee register a business expense in the app."},
           {"role": "user", "content": "Faktura od jan.kowalski@firma.pl na 120 zł"}]
TRIP = [{"role": "system", "content": "You help an employee plan a business trip."}, {"role": "user", "content": "Lot do Berlina"}]


def test_rule_routes_call_to_target_agent(env, client):
    env.agent.feature_rules = ROUTED_RULES
    env.key_attribution = {"client": "app-bff"}
    r = _post(client, {"messages": EXPENSE})
    assert r.status_code == 200, r.text
    audit = env.audits[-1]
    # zdarzenie na agencie docelowym, z jego trybem PII (audit → treść bez maskowania), klient z klucza, ślad routingu
    assert audit.agent_id == AGENT2_ID and audit.agent_name == "Asystent wydatku"
    assert audit.metadata["routed_from_agent"] == AGENT_ID and audit.metadata["pii_mode"] == "audit"
    assert audit.metadata["attribution"] == {"client": "app-bff", "feature": "expense-assistant", "auth_via": "api_key", "api_key_id": KEY_ID}
    assert "jan.kowalski@firma.pl" in env.llm_calls[-1]["messages"][-1]["content"]
    # reguła bez agent_id → agent klucza (maskowanie)
    r = _post(client, {"messages": TRIP})
    assert r.status_code == 200 and env.audits[-1].agent_id == AGENT_ID and "routed_from_agent" not in env.audits[-1].metadata
    assert env.audits[-1].metadata["attribution"]["feature"] == "trip-assistant"


def test_rule_target_model_and_inactive_target(env, client):
    env.agent.feature_rules = ROUTED_RULES
    # model musi być dozwolony u agenta docelowego (agent2: tylko gpt-4o)
    r = _post(client, {"messages": EXPENSE, "model": "gpt-4o-mini"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_found" and env.audits[-1].agent_id == AGENT2_ID
    # cel nieaktywny → odmowa (fail closed), audyt na agencie klucza ze śladem celu
    env.agent2.status = "suspended"
    r = _post(client, {"messages": EXPENSE})
    assert r.status_code == 403 and r.json()["error"]["code"] == "agent_inactive"
    assert env.audits[-1].agent_id == AGENT_ID and env.audits[-1].metadata["routed_to_agent"] == AGENT2_ID
    # cel nieznany (np. inna organizacja) → też odmowa
    env.agent.feature_rules = [{**ROUTED_RULES[0], "agent_id": "77777777-7777-7777-7777-777777777777"}]
    r = _post(client, {"messages": EXPENSE})
    assert r.status_code == 403 and r.json()["error"]["code"] == "agent_inactive" and not env.llm_calls


# ── 030. Budżet agenta w trybie block ─────────────────────────────────────────

def test_budget_exceeded_blocks_before_model(env, client):
    env.agent.monthly_budget_eur, env.agent.budget_enforcement = 10.0, "block"
    env.budget_blocked = {AGENT_ID}
    r = _post(client, {"messages": MSG})
    assert r.status_code == 429, r.text
    err = r.json()["error"]
    assert err["code"] == "budget_exceeded" and err["type"] == "insufficient_quota" and not env.llm_calls
    audit = env.audits[-1]
    assert audit.event_type == "budget_exceeded" and audit.policy_result == "blocked"
    # dialekt Anthropic — błąd w kształcie Anthropic, ten sam kod
    r = client.post("/v1/messages", json=ANTHROPIC_BODY, headers=ANTHROPIC_HEADERS)
    assert r.status_code == 429 and r.json()["type"] == "error" and r.json()["error"]["code"] == "budget_exceeded"
    # tryb alert — ten sam stan nie blokuje
    env.agent.budget_enforcement = "alert"
    assert _post(client, {"messages": MSG}).status_code == 200


def test_budget_checked_on_routed_target_agent(env, client):
    # reguła kieruje do agenta docelowego (E8.7) — liczy się JEGO budżet, nie agenta klucza
    env.agent.feature_rules = ROUTED_RULES
    env.agent2.monthly_budget_eur, env.agent2.budget_enforcement = 5.0, "block"
    env.budget_blocked = {AGENT2_ID}
    r = _post(client, {"messages": EXPENSE})
    assert r.status_code == 429 and env.audits[-1].agent_id == AGENT2_ID
    assert _post(client, {"messages": TRIP}).status_code == 200


# ── PII bieżącej tury (bez historii rozmowy) — Dziennik ───────────────────────

def test_pii_new_counts_only_current_turn(env, client):
    env.agent.pii_mode = "audit"
    msgs = [{"role": "system", "content": "Asystent. Kontakt serwisu: serwis@firma.pl"},
            {"role": "user", "content": "Mój e-mail to jan.kowalski@firma.pl"},
            {"role": "assistant", "content": "Zapisałem jan.kowalski@firma.pl"},
            {"role": "user", "content": "Drugi adres: anna.nowak@firma.pl"}]
    r = _post(client, {"messages": msgs})
    assert r.status_code == 200, r.text
    audit = env.audits[-1]
    # całe żądanie: 3 adresy (bez komunikatu systemowego), bieżąca tura: 1
    assert audit.pii_count == 3 and audit.metadata["pii_new"] == {"count": 1, "categories": ["EMAIL_ADDRESS"]}
    # pierwsza wiadomość rozmowy — bieżąca tura = całość
    _post(client, {"messages": msgs[:2]})
    assert env.audits[-1].pii_count == 1 and env.audits[-1].metadata["pii_new"]["count"] == 1
    # wynik narzędzia po odpowiedzi asystenta należy do bieżącej tury
    tool_msgs = msgs[:3] + [{"role": "tool", "tool_call_id": "c1", "content": "Kontakt: ewa@firma.pl"}]
    _post(client, {"messages": tool_msgs})
    assert env.audits[-1].metadata["pii_new"]["count"] == 1 and env.audits[-1].pii_count == 3
