"""
Odkrywanie systemów AI w subskrypcjach Azure klienta (etap 3c; decyzja Adama 28.12.2026 — opcja 2).

Skan uruchamia Local Gateway W SIECI KLIENTA, tożsamością KLIENTA (DefaultAzureCredential: Workload Identity AKS,
tożsamość zarządzana VM, az login) z rolą Reader nadaną przez klienta na subskrypcji / grupie zarządzania. GOVai
nie przechowuje żadnych poświadczeń Azure klienta. Do platformy wychodzą WYŁĄCZNIE metadane zasobów (lista pól
poniżej) — nigdy klucze (żadnych listKeys), treści ani pełne `properties`.

Źródło: Azure Resource Graph (REST, jedno zapytanie KQL na zakres, stronicowanie $skipToken). Model źródeł jest
rozszerzalny (`source`), na razie tylko `azure`.

  GOVAI_LGW_DISCOVERY=1                    włączenie (domyślnie wyłączone)
  GOVAI_LGW_DISCOVERY_SCOPES               lista po przecinku: <id-subskrypcji> | subscriptions/<id> | managementGroups/<id>
  GOVAI_LGW_DISCOVERY_INTERVAL_HOURS       harmonogram (domyślnie 24; 0 = tylko ręcznie)
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

import httpx

logger = logging.getLogger(__name__)

ARG_URL = "https://management.azure.com/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01"
ARM_BASE = "https://management.azure.com"
# Wdrożenia modeli kont Cognitive Services: Resource Graph ich nie indeksuje (INT 29.12.2026: deployments == []),
# więc lista przez ARM — tylko odczyt (rola Reader: Microsoft.CognitiveServices/accounts/deployments/read).
DEPLOYMENTS_API = "2023-05-01"
MAX_DEPLOYMENT_CALLS = 500  # bezpiecznik na przebieg
ARM_SCOPE = "https://management.azure.com/.default"
SOURCE = "azure"
PAGE_SIZE = 1000
PART_SIZE = 200            # zasobów na jedną wysyłkę do platformy (limit rozmiaru żądania)
MAX_PAGES = 50             # bezpiecznik: 50 000 zasobów na zakres

AI_TYPES = (
    "microsoft.cognitiveservices/accounts",
    "microsoft.cognitiveservices/accounts/deployments",
    "microsoft.machinelearningservices/workspaces",
    "microsoft.search/searchservices",
    "microsoft.botservice/botservices",
)

# Zapytanie KQL — projekcja tylko potrzebnych pól (pełne `properties` nie wychodzą nawet z ARG do pamięci bramki
# w całości: bierzemy wybrane pola).
KQL = (
    "resources"
    f" | where type in~ ({', '.join(repr(t) for t in AI_TYPES)})"
    " | project id, name, type, kind, location, subscriptionId, resourceGroup, tags, sku,"
    " endpoint = tostring(properties.endpoint),"
    " publicNetworkAccess = tostring(properties.publicNetworkAccess),"
    " privateEndpoints = array_length(properties.privateEndpointConnections),"
    " disableLocalAuth = tobool(properties.disableLocalAuth),"
    " dateCreated = tostring(properties.dateCreated),"
    " modelName = tostring(properties.model.name), modelVersion = tostring(properties.model.version),"
    " modelFormat = tostring(properties.model.format)"
)

_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")

TokenProvider = Callable[[], Awaitable[str]]


def parse_scopes(raw: str) -> list[dict[str, str]]:
    """'sub-guid, subscriptions/x, managementGroups/y' → [{'kind': 'subscription'|'managementGroup', 'id': ...}]."""
    out: list[dict[str, str]] = []
    for part in (raw or "").split(","):
        p = part.strip().strip("/")
        if not p:
            continue
        low = p.lower()
        if low.startswith("subscriptions/"):
            out.append({"kind": "subscription", "id": p.split("/", 1)[1]})
        elif low.startswith("managementgroups/") or low.startswith("providers/microsoft.management/managementgroups/"):
            out.append({"kind": "managementGroup", "id": p.rsplit("/", 1)[1]})
        elif low.startswith("mg:"):
            out.append({"kind": "managementGroup", "id": p[3:]})
        elif _GUID.match(p):
            out.append({"kind": "subscription", "id": p})
        else:
            raise ValueError(f"nieznany zakres odkrywania: {p!r}")
    return out


def scope_label(scope: dict[str, str]) -> str:
    return f"subscriptions/{scope['id']}" if scope["kind"] == "subscription" else f"managementGroups/{scope['id']}"


def default_token_provider() -> TokenProvider:
    """Token ARM z DefaultAzureCredential (synchroniczny klient w wątku — bez zależności od aiohttp)."""
    from azure.identity import DefaultAzureCredential
    cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)

    async def get() -> str:
        tok = await asyncio.to_thread(cred.get_token, ARM_SCOPE)
        return tok.token
    return get


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


# Typy, w których brak properties.disableLocalAuth oznacza domyślne Azure: uwierzytelnianie kluczem WŁĄCZONE.
_LOCAL_AUTH_TYPES = ("microsoft.cognitiveservices/accounts", "microsoft.search/searchservices")


def _local_auth(rtype: str, disable_local_auth: Any) -> Optional[bool]:
    if disable_local_auth is None:
        return True if rtype in _LOCAL_AUTH_TYPES else None
    return not bool(disable_local_auth)


def map_deployment(item: dict[str, Any]) -> dict[str, Any]:
    """Wdrożenie z ARM (…/accounts/{a}/deployments) → te same pola co z Resource Graph."""
    props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    model = props.get("model") if isinstance(props.get("model"), dict) else {}
    sku = item.get("sku") if isinstance(item.get("sku"), dict) else {}
    return {"name": item.get("name") or "", "model": model.get("name") or None, "version": model.get("version") or None,
            "format": model.get("format") or None, "sku": sku.get("name") or None, "capacity": sku.get("capacity")}


def map_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wiersze ARG → zasoby (konta/obszary/usługi) z wdrożeniami modeli dołączonymi do konta-rodzica.
    Tylko pola z listy — nic więcej nie wychodzi do platformy."""
    resources: dict[str, dict[str, Any]] = {}
    deployments: list[dict[str, Any]] = []
    for r in rows:
        rtype = str(r.get("type") or "").lower()
        rid = str(r.get("id") or "")
        if not rid or rtype not in AI_TYPES:
            continue
        if rtype.endswith("/deployments"):
            sku = r.get("sku") or {}
            deployments.append({
                "parent_id": rid.lower().split("/deployments/")[0],
                "name": r.get("name") or "",
                "model": r.get("modelName") or None,
                "version": r.get("modelVersion") or None,
                "format": r.get("modelFormat") or None,
                "sku": sku.get("name") if isinstance(sku, dict) else None,
                "capacity": sku.get("capacity") if isinstance(sku, dict) else None,
            })
            continue
        tags = r.get("tags") if isinstance(r.get("tags"), dict) else {}
        pna = (r.get("publicNetworkAccess") or "").strip() or None
        resources[rid.lower()] = {
            "resource_id": rid,
            "type": rtype,
            "kind": r.get("kind") or None,
            "name": r.get("name") or "",
            "location": r.get("location") or None,
            "subscription_id": r.get("subscriptionId") or None,
            "resource_group": r.get("resourceGroup") or None,
            "endpoint": (r.get("endpoint") or "").strip() or None,
            "public_network_access": pna,
            "private_endpoints": int(r.get("privateEndpoints") or 0),
            "local_auth_enabled": _local_auth(rtype, r.get("disableLocalAuth")),
            "created_at": (r.get("dateCreated") or "").strip() or None,
            # tagi: tylko klucz=wartość tekstowa, przycięte (metadane, nie treść)
            "tags": {str(k)[:64]: str(v)[:256] for k, v in list(tags.items())[:30]},
            "deployments": [],
        }
    for d in deployments:
        parent = resources.get(d.pop("parent_id"))
        if parent is not None:
            parent["deployments"].append(d)
    return list(resources.values())


class AzureResourceGraphScanner:
    def __init__(self, scopes: list[dict[str, str]], token_provider: Optional[TokenProvider] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None):
        self.scopes = scopes
        self._token_provider = token_provider
        self._transport = transport

    async def _token(self) -> str:
        if self._token_provider is None:
            self._token_provider = default_token_provider()
        return await self._token_provider()

    async def _query_scope(self, client: httpx.AsyncClient, scope: dict[str, str], token: str) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"query": KQL, "options": {"resultFormat": "objectArray", "$top": PAGE_SIZE}}
        body["subscriptions" if scope["kind"] == "subscription" else "managementGroups"] = [scope["id"]]
        rows: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            r = await client.post(ARG_URL, json=body, headers={"Authorization": f"Bearer {token}"})
            if r.status_code != 200:
                raise ScopeError(r.status_code)
            data = r.json()
            rows.extend(data.get("data") or [])
            skip = data.get("$skipToken")
            if not skip:
                break
            body["options"]["$skipToken"] = skip
        return rows

    async def _fill_deployments(self, client: httpx.AsyncClient, resources: list[dict[str, Any]], token: str) -> None:
        """Wdrożenia modeli kont Cognitive Services z ARM (GET, tylko odczyt; nigdy listKeys). Błąd odczytu wdrożeń
        jednego konta nie psuje przebiegu — konto zostaje bez listy."""
        calls = 0
        for res in resources:
            if res["type"] != "microsoft.cognitiveservices/accounts" or res["deployments"]:
                continue
            if calls >= MAX_DEPLOYMENT_CALLS:
                break
            calls += 1
            url = f"{ARM_BASE}{res['resource_id']}/deployments?api-version={DEPLOYMENTS_API}"
            try:
                for _ in range(10):   # stronicowanie nextLink
                    r = await client.get(url, headers={"Authorization": f"Bearer {token}"})
                    if r.status_code != 200:
                        break
                    data = r.json()
                    res["deployments"].extend(map_deployment(d) for d in (data.get("value") or []))
                    url = data.get("nextLink")
                    if not url or not str(url).startswith(ARM_BASE):
                        break
            except httpx.HTTPError:
                continue

    async def scan(self) -> dict[str, Any]:
        """Pełny przebieg: zasoby ze wszystkich zakresów + błędy per zakres (bez szczegółów tokenów)."""
        started = time.time()
        errors: list[dict[str, Any]] = []
        scanned: list[str] = []
        all_rows: list[dict[str, Any]] = []
        try:
            token = await self._token()
        except Exception as exc:   # brak tożsamości / uprawnień do tokenu — jeden błąd na przebieg
            logger.warning("Odkrywanie: brak tokenu Azure (%s)", type(exc).__name__)
            return {"started_at": _iso(started), "finished_at": _iso(time.time()), "resources": [],
                    "scopes": [scope_label(s) for s in self.scopes], "scanned_scopes": [],
                    "errors": [{"scope": "*", "code": "credential_unavailable"}]}
        async with httpx.AsyncClient(timeout=60.0, transport=self._transport) as client:
            for scope in self.scopes:
                label = scope_label(scope)
                try:
                    all_rows.extend(await self._query_scope(client, scope, token))
                    scanned.append(label)
                except ScopeError as exc:
                    errors.append({"scope": label, "code": "forbidden" if exc.status in (401, 403) else f"http_{exc.status}"})
                except httpx.HTTPError as exc:
                    errors.append({"scope": label, "code": f"network_{type(exc).__name__}"})
            resources = map_rows(all_rows)
            await self._fill_deployments(client, resources, token)
        logger.info("Odkrywanie: %d zasobów AI w %d/%d zakresach", len(resources), len(scanned), len(self.scopes))
        return {"started_at": _iso(started), "finished_at": _iso(time.time()), "resources": resources,
                "scopes": [scope_label(s) for s in self.scopes], "scanned_scopes": scanned, "errors": errors}


class ScopeError(Exception):
    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def to_parts(result: dict[str, Any], run_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Porcjowanie wyniku do wysyłki: każda część niesie metadane przebiegu; ostatnia ma complete=True."""
    run_id = run_id or str(uuid.uuid4())
    res = result.get("resources") or []
    chunks = [res[i:i + PART_SIZE] for i in range(0, len(res), PART_SIZE)] or [[]]
    head = {k: result.get(k) for k in ("started_at", "finished_at", "scopes", "scanned_scopes", "errors")}
    return [dict(head, run_id=run_id, source=SOURCE, part=i + 1, parts=len(chunks), resources=chunk,
                 resources_total=len(res))
            for i, chunk in enumerate(chunks)]
