# Odkrywanie systemów AI (etap 3c, migracja 052)

Odpowiedź na pytanie CTO „jakie zasoby AI mamy w chmurze i które z nich są pod kontrolą GOVai” (ekran CTO-01 z
propozycji Ricardo: *Discover systems → identify unmanaged deployments → map dependencies*). Decyzja Adama z
28.12.2026 — **opcja 2**: skan wykonuje **Local Gateway w sieci klienta, tożsamością klienta**. GOVai nie przechowuje
żadnych poświadczeń Azure klienta.

## Architektura

```
subskrypcje Azure klienta ──(Resource Graph, rola Reader)──▶ Local Gateway (≥ 0.5.0, tożsamość klienta)
                                                                  │  tylko metadane zasobów, podpisane żądanie
                                                                  ▼
                                                     POST /edge/v1/discovery (GOVai SaaS)
```

- **Tożsamość**: `DefaultAzureCredential` w bramce — Workload Identity AKS, tożsamość zarządzana VM albo `az login`.
  Klient nadaje tej tożsamości rolę **Reader** na subskrypcjach albo grupie zarządzania.
- **Źródło**: Azure Resource Graph (`POST https://management.azure.com/providers/Microsoft.ResourceGraph/resources`),
  jedno zapytanie KQL na zakres, stronicowanie `$skipToken`. Model źródeł jest rozszerzalny (`source`), na razie
  tylko `azure` — Copilot/M365 i inne chmury to kolejne kroki.
- **Tylko metadane, nigdy klucze**: bramka nie woła `listKeys`; projekcja KQL wybiera pola z listy poniżej, a
  platforma przyjmuje wyłącznie te pola (lista dozwolonych w `api/routers/edge.py`, model `DiscoveredResource`).
- **Wysyłka**: wynik dzielony na części po 200 zasobów; zapisywany w pliku oczekującym (`discovery-pending.json` w
  katalogu danych bramki) i dosyłany, gdy platforma jest niedostępna. `govai-lgw discover --dry-run` pokazuje
  lokalnie dokładnie to, co wyszłoby do platformy, niczego nie wysyłając.

### Typy zasobów i pola

| Typ ARM | Co to jest |
|---|---|
| `microsoft.cognitiveservices/accounts` (+ `…/deployments`) | konto Azure OpenAI / AI Services (+ wdrożenia modeli) |
| `microsoft.machinelearningservices/workspaces` | obszar Azure ML, hub i projekt AI Foundry |
| `microsoft.search/searchservices` | Azure AI Search (RAG) |
| `microsoft.botservice/botservices` | Azure Bot Service |

Pola: identyfikator ARM, nazwa, typ, `kind`, region, subskrypcja, grupa zasobów, tagi (do 30, przycięte), endpoint,
`publicNetworkAccess`, liczba prywatnych endpointów, uwierzytelnianie kluczem (`disableLocalAuth`), data utworzenia,
wdrożenia modeli (nazwa, model, wersja, format, SKU, pojemność).

## Platforma

- `discovery_runs` — przebiegi (bramka, zakresy, przeskanowane zakresy, błędy per zakres: `forbidden`,
  `credential_unavailable`, `http_…` — bez szczegółów tokenów), status `completed | partial | failed`.
- `discovered_resources` — zasoby (RLS organizacji), status `new | linked | ignored | gone`. Zasób niewidziany w
  pełnym przebiegu subskrypcji przeskanowanej **bez błędu** → `gone` (subskrypcja z błędem uprawnień niczego nie kasuje);
  gdy wróci — odzyskuje poprzedni status.
- Organizacja wynika z bramki (podpis), więc bramka jednej organizacji nie może zapisać zasobów innej; przebieg
  należy do bramki, która go założyła (inna bramka z tym samym `run_id` → 409).

### Pokrycie

Ricardo: *„Discovery coverage is relative to known systems, not proof of completeness”*. Panel i PDF pakietu
zawsze to zaznaczają.

| Pokrycie | Warunek |
|---|---|
| niezarządzane | brak powiązania z systemem AI i dostawcą organizacji, nie zignorowany |
| znane | powiązany z systemem AI albo dostawcą, albo świadomie zignorowany z uzasadnieniem |
| monitorowane | dostawca organizacji wskazuje host endpointu zasobu i był ruch przez bramkę w ostatnich 30 dniach |
| kontrolowane | monitorowane + agent systemu w trybie `enforce` polityki narzędzi (050) albo organizacja egzekwuje cykl życia |

Mianownik pokrycia w widoku obejmuje też **systemy AI bez odkrytego zasobu** (np. SaaS spoza Azure).

### Decyzje w panelu (`/discovery`)

| Akcja | Uprawnienie | Skutek |
|---|---|---|
| Powiąż z systemem AI | `agents.registry_edit` | `linked`, `ai_system_id` |
| Utwórz system AI | `agents.register` | nowy system w etapie `proposed` (zgłoszenie do cyklu życia) |
| Utwórz dostawcę | `providers.manage` | dostawca organizacji typu `azure` z endpointem, **bez klucza** — poświadczenie zostaje u klienta w bramce lokalnej (`GOVAI_LGW_PROVIDER_KEY_…` albo tożsamość zarządzana) |
| Zignoruj | `gateways.manage` | `ignored` z obowiązkowym uzasadnieniem |
| Skanuj teraz | `gateways.manage` | polecenie `discovery_scan` do bramek ≥ 0.5.0 z włączonym odkrywaniem |

### Powiadomienia i wskaźnik ryzyka

- Nowy niezarządzany zasób → `discovery.unmanaged` do `gateways.manage` i `compliance.validate` (skrzynka + e-mail).
- Zasób z publicznym dostępem i uwierzytelnianiem kluczem → `discovery.security` do `gateways.manage`.
- KRI `unmanaged_ai_resources` (katalog domyślny; migracja uzupełnia istniejące organizacje).
- Widok CTO i pakiety: blok `discovery` (liczby pokrycia, ustalenia bezpieczeństwa) — bez list zasobów.

## Włączenie u klienta (AKS)

Instrukcja krok po kroku: `docs/local-gateway-install.md` §15. W skrócie: tożsamość zarządzana + federacja z kontem
usługi bramki (Workload Identity), rola Reader na zakresach, `discovery.enabled` i `discovery.scopes` w Helm,
`govai-lgw discover --dry-run`, potem `helm upgrade`.

## Ograniczenia

- Tylko Azure (Resource Graph). Copilot/M365, AWS Bedrock, GCP Vertex i usługi SaaS — poza zakresem; dopisuje się je
  ręcznie jako systemy bez agenta.
- Pokrycie „monitorowane” rozpoznaje dostawcę po hoście endpointu; prywatny DNS z innym hostem niż endpoint zasobu
  nie zostanie dopasowany — powiąż ręcznie.
- Wdrożenia modeli są pobierane z Resource Graph; zasoby bez ARG (np. starsze typy) nie są widoczne.
- Harmonogram w bramce (domyślnie co 24 h) — ręcznie: panel „Skanuj teraz” albo `govai-lgw discover`.
