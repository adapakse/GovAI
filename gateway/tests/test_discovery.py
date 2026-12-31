"""Odkrywanie systemów AI w Azure klienta (3c): skaner Resource Graph na podstawionym transporcie HTTP —
bez prawdziwych wywołań Azure. Sprawdza zapytanie, mapowanie pól, brak listKeys, porcjowanie, dry-run i błędy 403."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from lgw import discovery

SUB_OK = "11111111-1111-1111-1111-111111111111"
SUB_DENIED = "22222222-2222-2222-2222-222222222222"
ACC = f"/subscriptions/{SUB_OK}/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/acme-openai"

ROWS = [
    {"id": ACC, "name": "acme-openai", "type": "microsoft.cognitiveservices/accounts", "kind": "OpenAI",
     "location": "polandcentral", "subscriptionId": SUB_OK, "resourceGroup": "rg-ai", "tags": {"owner": "crm"},
     "sku": {"name": "S0"}, "endpoint": "https://acme-openai.openai.azure.com/", "publicNetworkAccess": "Enabled",
     "privateEndpoints": 0, "disableLocalAuth": False, "dateCreated": "2026-01-10T10:00:00Z"},
    {"id": ACC + "/deployments/gpt-4o", "name": "gpt-4o", "type": "microsoft.cognitiveservices/accounts/deployments",
     "subscriptionId": SUB_OK, "sku": {"name": "Standard", "capacity": 30}, "modelName": "gpt-4o",
     "modelVersion": "2024-08-06", "modelFormat": "OpenAI"},
    {"id": f"/subscriptions/{SUB_OK}/resourceGroups/rg-ai/providers/Microsoft.Search/searchServices/acme-rag",
     "name": "acme-rag", "type": "microsoft.search/searchservices", "location": "westeurope",
     "subscriptionId": SUB_OK, "resourceGroup": "rg-ai", "publicNetworkAccess": "Disabled", "privateEndpoints": 1},
]


ARM_DEPLOYMENTS = {"value": [{"name": "gpt-41-mini", "sku": {"name": "GlobalStandard", "capacity": 50},
                               "properties": {"model": {"name": "gpt-4.1-mini", "version": "2025-04-14", "format": "OpenAI"}}}]}


def _transport(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert "listkeys" not in str(request.url).lower()
        if request.method == "GET":   # ARM: lista wdrożeń konta (tylko odczyt)
            assert "/deployments" in request.url.path and "api-version=" in str(request.url)
            return httpx.Response(200, json=ARM_DEPLOYMENTS)
        assert request.method == "POST"
        body = json.loads(request.content)
        if body.get("subscriptions") == [SUB_DENIED]:
            return httpx.Response(403, json={"error": {"code": "AuthorizationFailed"}})
        opts = body.get("options") or {}
        if not opts.get("$skipToken"):
            return httpx.Response(200, json={"data": ROWS[:2], "$skipToken": "page2"})
        return httpx.Response(200, json={"data": ROWS[2:]})
    return httpx.MockTransport(handler)


async def _token() -> str:
    return "test-token"


def test_parse_scopes():
    s = discovery.parse_scopes(f"{SUB_OK}, subscriptions/{SUB_DENIED}, managementGroups/corp, mg:lab")
    assert s == [{"kind": "subscription", "id": SUB_OK}, {"kind": "subscription", "id": SUB_DENIED},
                 {"kind": "managementGroup", "id": "corp"}, {"kind": "managementGroup", "id": "lab"}]
    with pytest.raises(ValueError):
        discovery.parse_scopes("not-a-scope")


def test_scan_maps_fields_pages_and_reports_denied_scope():
    calls: list = []
    scanner = discovery.AzureResourceGraphScanner(
        discovery.parse_scopes(f"{SUB_OK},{SUB_DENIED}"), token_provider=_token, transport=_transport(calls))
    result = asyncio.run(scanner.scan())

    # zapytanie: tylko typy AI, projekcja wybranych pól, token w nagłówku, stronicowanie $skipToken
    body = json.loads(calls[0].content)
    assert "microsoft.cognitiveservices/accounts" in body["query"] and "project" in body["query"]
    assert calls[0].headers["Authorization"] == "Bearer test-token"
    assert any(json.loads(c.content)["options"].get("$skipToken") == "page2" for c in calls)
    assert all("listkeys" not in str(c.url).lower() for c in calls)
    # konto z wdrożeniem w Resource Graph nie jest odpytywane przez ARM (bez zbędnych wywołań)
    assert not any(c.method == "GET" for c in calls)

    assert result["scanned_scopes"] == [f"subscriptions/{SUB_OK}"]
    assert result["errors"] == [{"scope": f"subscriptions/{SUB_DENIED}", "code": "forbidden"}]
    by_name = {r["name"]: r for r in result["resources"]}
    acc = by_name["acme-openai"]
    assert acc["endpoint"] == "https://acme-openai.openai.azure.com/" and acc["kind"] == "OpenAI"
    assert acc["public_network_access"] == "Enabled" and acc["local_auth_enabled"] is True
    assert acc["deployments"] == [{"name": "gpt-4o", "model": "gpt-4o", "version": "2024-08-06", "format": "OpenAI",
                                   "sku": "Standard", "capacity": 30}]
    assert by_name["acme-rag"]["private_endpoints"] == 1 and by_name["acme-rag"]["deployments"] == []
    # wdrożenie nie jest osobnym zasobem; żadnych pól spoza listy (np. pełnych properties, kluczy)
    assert set(by_name) == {"acme-openai", "acme-rag"}
    allowed = {"resource_id", "type", "kind", "name", "location", "subscription_id", "resource_group", "endpoint",
               "public_network_access", "private_endpoints", "local_auth_enabled", "created_at", "tags", "deployments"}
    assert all(set(r) == allowed for r in result["resources"])


def test_credential_failure_is_single_error():
    async def bad():
        raise RuntimeError("no identity")
    scanner = discovery.AzureResourceGraphScanner(discovery.parse_scopes(SUB_OK), token_provider=bad,
                                                  transport=_transport([]))
    result = asyncio.run(scanner.scan())
    assert result["resources"] == [] and result["errors"] == [{"scope": "*", "code": "credential_unavailable"}]


def test_parts_split_and_carry_run_metadata():
    res = [{"resource_id": f"r{i}"} for i in range(discovery.PART_SIZE * 2 + 5)]
    parts = discovery.to_parts({"resources": res, "scopes": ["s"], "scanned_scopes": ["s"], "errors": [],
                                "started_at": "a", "finished_at": "b"}, run_id="run-1")
    assert [p["part"] for p in parts] == [1, 2, 3] and all(p["parts"] == 3 for p in parts)
    assert sum(len(p["resources"]) for p in parts) == len(res)
    assert all(p["run_id"] == "run-1" and p["source"] == "azure" and p["resources_total"] == len(res) for p in parts)
    empty = discovery.to_parts({"resources": [], "scopes": [], "scanned_scopes": [], "errors": []})
    assert len(empty) == 1 and empty[0]["resources"] == []


def test_dry_run_sends_nothing(monkeypatch, tmp_path):
    """CLI discover --dry-run: wynik lokalnie, bez żadnego żądania do platformy."""
    from lgw import cli
    from lgw.settings import LgwSettings
    monkeypatch.setenv("GOVAI_LGW_DATA_DIR", str(tmp_path))
    sent = []

    class FakeScanner:
        def __init__(self, scopes):
            self.scopes = scopes

        async def scan(self):
            return {"resources": [{"resource_id": "x", "name": "x"}], "scopes": ["s"], "scanned_scopes": ["s"],
                    "errors": [], "started_at": "a", "finished_at": "b"}

    monkeypatch.setattr(discovery, "AzureResourceGraphScanner", FakeScanner)
    monkeypatch.setattr(cli.Connector, "_request", lambda *a, **k: sent.append(a))
    r = asyncio.run(cli.cmd_discover(LgwSettings(), True, SUB_OK))
    assert r["dry_run"] is True and r["parts"][0]["resources"][0]["resource_id"] == "x"
    assert sent == [] and not (tmp_path / "discovery-pending.json").exists()


def test_deployments_from_arm_when_resource_graph_has_none_and_local_auth_default():
    """INT 29.12.2026: Resource Graph nie zwrócił wdrożeń konta, a brak disableLocalAuth dawał local_auth = null."""
    acc_only = [dict(ROWS[0])]
    acc_only[0].pop("disableLocalAuth")
    calls: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert "listkeys" not in str(request.url).lower()
        if request.method == "GET":
            return httpx.Response(200, json=ARM_DEPLOYMENTS)
        return httpx.Response(200, json={"data": acc_only})

    scanner = discovery.AzureResourceGraphScanner(discovery.parse_scopes(SUB_OK), token_provider=_token,
                                                  transport=httpx.MockTransport(handler))
    result = asyncio.run(scanner.scan())
    acc = result["resources"][0]
    assert acc["local_auth_enabled"] is True
    assert acc["deployments"] == [{"name": "gpt-41-mini", "model": "gpt-4.1-mini", "version": "2025-04-14",
                                   "format": "OpenAI", "sku": "GlobalStandard", "capacity": 50}]
    gets = [c for c in calls if c.method == "GET"]
    assert len(gets) == 1 and gets[0].url.path == ACC + "/deployments"
