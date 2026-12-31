# GovAI — integracja aplikacji z bramką (API zgodne z OpenAI)

Bramka GovAI udostępnia endpoint zgodny z **OpenAI Chat Completions**. Aplikacja, która
dziś woła OpenAI / Azure OpenAI / DeepSeek / Anthropic (przez SDK OpenAI albo LiteLLM),
przełącza się na GovAI zmianą `baseURL` i klucza — reszta kodu zostaje bez zmian.
Każde wywołanie przechodzi przez: rejestr agenta → wybór modelu → skan PII → polityki →
klasyfikację wrażliwości → wybór providera → model → skan PII odpowiedzi → dziennik audytowy.

| | |
|---|---|
| Base URL (PROD) | `https://app.govai.pl/gateway/v1` |
| Endpoint | `POST /chat/completions` |
| Lokalnie | `https://localhost:8443/gateway/v1` (certyfikat Caddy niezaufany) |

## 1. Przygotowanie w panelu

1. **Agent** (Rejestr agentów) — jeden agent na aplikację / funkcję o wspólnym profilu ryzyka.
   W zakładce *Rejestr → Bramka* (partner / administrator IT):
   - **Dozwolone modele** — lista modeli, które aplikacja może wybrać polem `model`.
     `model_id` agenta jest zawsze dozwolony.
   - **Obsługa PII** — `mask` / `audit` / `block` (sekcja 5).
2. **Provider** (Providerzy) z tymi modelami na liście `model_ids` i odpowiednim poziomem
   wrażliwości danych. Dla Azure OpenAI — patrz sekcja 7.
3. **Klucz API** (Klucze API) przypisany do agenta. Klucz (`gai_…`) jest pokazywany raz.
   Klucz przypisany do agenta działa wyłącznie za tego agenta — nagłówek `X-Agent-ID`
   jest wtedy zbędny.

## 2. Uwierzytelnienie

Dowolny z wariantów:

- `Authorization: Bearer gai_…` — tak klucz wysyłają SDK OpenAI (`apiKey`),
- `X-API-Key: gai_…` — dotychczasowy nagłówek (bez zmian),
- `Authorization: Bearer <JWT panelu>` — wywołania w imieniu zalogowanego użytkownika
  (wtedy `X-Agent-ID` jest wymagany).

Bearer, który nie jest JWT ani kluczem `gai_…` (np. `api_key="govai"` w starszych
przykładach LangChain), jest pomijany, jeśli w żądaniu jest `X-API-Key`.

## 3. Przykład — Node.js (oficjalny SDK `openai`)

```js
import OpenAI from 'openai';

const govai = new OpenAI({
  baseURL: 'https://app.govai.pl/gateway/v1',
  apiKey: process.env.GOVAI_API_KEY,              // gai_… → Authorization: Bearer
  timeout: 130_000,                                // > LLM_TIMEOUT_SECONDS bramki (120 s)
  maxRetries: 1,
  defaultHeaders: {
    'X-GovAI-Client': 'crm-backend/2.3',           // atrybucja w audycie (opcjonalnie)
  },
});

const res = await govai.chat.completions.create(
  {
    model: 'gpt-4o-mini',                          // z listy dozwolonych modeli agenta
    messages: [{ role: 'user', content: 'Oceń lead: …' }],
    response_format: {
      type: 'json_schema',
      json_schema: {
        name: 'lead_score', strict: true,
        schema: {
          type: 'object',
          properties: { score: { type: 'integer' }, reason: { type: 'string' } },
          required: ['score', 'reason'], additionalProperties: false,
        },
      },
    },
    user: 'crm-user-1842',                         // nieprzejrzysty identyfikator, nie e-mail
  },
  { headers: { 'X-GovAI-Feature': 'lead-scoring', 'X-GovAI-End-User': 'user-1842' } },
);

if (res.choices[0].finish_reason === 'oversight_pending') {
  // HTTP 202 — sekcja 8
} else {
  const lead = JSON.parse(res.choices[0].message.content);
}
```

NestJS (BFF): ten sam klient jako provider modułu (`useFactory: () => new OpenAI({...})`),
klucz z konfiguracji/Key Vault — nigdy w repozytorium.

LiteLLM (Python/proxy): `model="openai/gpt-4o-mini"`, `api_base="https://app.govai.pl/gateway/v1"`,
`api_key="gai_…"`.

## 3a. Dialekt Azure OpenAI — bez zmian w kodzie klienta

Aplikacje używające **SDK Azure OpenAI** (`AzureOpenAI` w Pythonie, `@azure/openai` / `openai` z `AzureOpenAI`
w Node, `AzureChatOpenAI` w LangChain, Semantic Kernel) nie wymagają zmian w kodzie — wystarczy podmienić dwie
wartości konfiguracji:

| Zmienna aplikacji | Było | Jest |
|---|---|---|
| endpoint (`AZURE_OPENAI_ENDPOINT`) | `https://firma.openai.azure.com` | adres bramki, np. `https://app.govai.pl/gateway` albo Local Gateway `https://govai-lgw.prod.firma.internal` |
| klucz (`AZURE_OPENAI_API_KEY`, nagłówek `api-key`) | klucz zasobu Azure | klucz GovAI `gai_…` agenta |
| deployment (`AZURE_OPENAI_DEPLOYMENT`) | nazwa deploymentu | bez zmian |
| `api-version` | dowolna | bez zmian (przyjmowana, ignorowana) |

Bramka przyjmuje `POST {endpoint}/openai/deployments/{deployment}/chat/completions?api-version=…` z nagłówkiem
`api-key`. **Nazwa deploymentu = model** z listy dozwolonych agenta; jeśli agent ma **jeden** dozwolony model,
dowolna nazwa deploymentu mapuje się na niego (klient nie musi zmieniać nazw). Przy kilku modelach nazwa spoza
listy → `400 model_not_found` z listą dozwolonych. Odpowiedź ma kształt `chat.completion` (bez pól filtrów treści
Azure — SDK ich nie wymagają). W audycie: `api_dialect: azure-openai`, `deployment`. Nadzór człowieka (202) i błędy
jak w dialekcie OpenAI (§8–§9). Klucz zasobu Azure zostaje w bramce (dostawca organizacji / Secret Local Gateway).

```python
from openai import AzureOpenAI
client = AzureOpenAI(azure_endpoint="https://govai-lgw.prod.firma.internal", api_key=os.environ["GOVAI_API_KEY"],
                     api_version="2024-10-21")
client.chat.completions.create(model="gpt-4.1-mini", messages=[{"role": "user", "content": "…"}])
```

## 3b. Dialekt Anthropic Messages — bez zmian w kodzie klienta

Aplikacje używające **SDK Anthropic** (`anthropic` w Pythonie, `@anthropic-ai/sdk` w Node, LangChain `ChatAnthropic`)
podmieniają dwie wartości: `base_url` → adres bramki, `api_key` → klucz GovAI `gai_…` (SDK wysyła go w nagłówku
`x-api-key`; nagłówek `anthropic-version` jest przyjmowany i ignorowany).

Bramka przyjmuje `POST {base_url}/v1/messages` i tłumaczy żądanie na kształt wewnętrzny (Chat Completions), a odpowiedź
z powrotem na kształt Messages API. Model = pole `model` (albo jedyny dozwolony model agenta — jak w §3a nie dotyczy:
w tym dialekcie nazwa musi być z listy dozwolonych lub pominięta). Odwzorowanie:

| Anthropic | Wewnętrznie (OpenAI) |
|---|---|
| `system` (tekst lub bloki `text`) | wiadomość `system` |
| `messages[].content` bloki `text`, `image` (base64/url) | części `text`, `image_url` |
| bloki `tool_use` / `tool_result` | `tool_calls` / wiadomość `tool` |
| `tools[]` (`name`, `description`, `input_schema`), `tool_choice` `auto`/`any`/`tool`/`none` | `tools[]` function, `tool_choice` `auto`/`required`/function/`none` |
| `max_tokens`, `temperature`, `top_p`, `stop_sequences`, `metadata.user_id` | `max_tokens`, `temperature`, `top_p`, `stop`, `user` |
| odpowiedź: `content[]` (`text`, `tool_use`), `stop_reason` `end_turn`/`max_tokens`/`tool_use`, `usage.input_tokens`/`output_tokens` | `choices[0].message`, `finish_reason`, `usage` |

Nieobsługiwane (400 `invalid_request_error`): `stream` (E8.3), bloki `document` (PDF), narzędzia wbudowane Anthropic
(`web_search`, `computer`, `bash`, `text_editor`), `thinking` w żądaniu (bloki `thinking` w historii są pomijane).
Błędy mają kształt Anthropic `{"type": "error", "error": {"type": "authentication_error", "message": "…", "code": "…"}}`;
nadzór człowieka (202) to pusta wiadomość (`content: []`) z polami `status`, `oversight_id` (§8). W audycie:
`api_dialect: anthropic-messages`. Odpowiedź może pochodzić z dowolnego dostawcy wybranego przez bramkę (np. Azure OpenAI).

```python
import anthropic
client = anthropic.Anthropic(base_url="https://govai-lgw.prod.firma.internal", api_key=os.environ["GOVAI_API_KEY"])
client.messages.create(model="gpt-4.1-mini", max_tokens=256, messages=[{"role": "user", "content": "…"}])
```

## 3c. Dialekt OpenAI Responses API

`client.responses.create(...)` z SDK OpenAI trafia na `POST {base_url}/v1/responses` z tym samym kluczem
(`Authorization: Bearer gai_…`). Odwzorowanie: `instructions` → `system`; `input` (tekst albo lista elementów
`message` z częściami `input_text`/`input_image`, `function_call`, `function_call_output`) → `messages`;
`max_output_tokens` → `max_tokens`; `text.format` `json_schema`/`json_object` → `response_format`; `tools[]` typu
`function` → `tools[]`; `tool_choice`; `user`, `metadata` przekazywane. Odpowiedź: `object: response`, `output[]`
(`message` z `output_text`, `function_call`), `status` `completed`/`incomplete` (`incomplete_details.reason`),
`usage.input_tokens`/`output_tokens`/`total_tokens`.

Bramka jest **bezstanowa** i nie przechowuje treści rozmów, dlatego `previous_response_id`, `item_reference` oraz
`store: true` jako stan serwera nie działają — aplikacja przesyła pełną historię w `input` (400 `unsupported_value`,
`param: previous_response_id`). Narzędzia wbudowane OpenAI (`web_search`, `file_search`, `code_interpreter`,
`computer_use`) → 400. `stream` → E8.3. Nadzór (202): `status: incomplete`, `incomplete_details.reason: oversight_pending`,
`oversight_id`. Błędy w kształcie OpenAI (§9). W audycie: `api_dialect: openai-responses`.

## 3d. Dialekt Google Gemini (`generateContent`)

SDK **google-genai** (Python/Node) z `http_options={"base_url": "<adres bramki>"}` i `api_key` = klucz GovAI (nagłówek
`x-goog-api-key`) woła `POST {base_url}/v1beta/models/{model}:generateContent` (również `/v1/models/…`). Model ze
ścieżki musi być z listy dozwolonych agenta; przy **jednym** dozwolonym modelu dowolna nazwa (np. `gemini-2.5-flash`)
mapuje się na niego — jak deployment w §3a. Klucz w parametrze `?key=` **nie** jest obsługiwany (trafia do logów
serwerów pośrednich) — używaj nagłówka, tak robi SDK.

Odwzorowanie: `systemInstruction` → `system`; `contents[]` (role `user`/`model`, części `text`, `inlineData`,
`functionCall`, `functionResponse`) → `messages`; `generationConfig` (`temperature`, `topP`, `maxOutputTokens`,
`stopSequences`, `seed`, `responseMimeType: application/json`, `responseSchema`/`responseJsonSchema`) → parametry
i `response_format`; `tools[].functionDeclarations` → `tools[]`; `toolConfig.functionCallingConfig.mode`
`AUTO`/`ANY`/`NONE` (+ `allowedFunctionNames` z jedną nazwą) → `tool_choice`. Odpowiedź: `candidates[0].content.parts`
(`text`, `functionCall`), `finishReason` `STOP`/`MAX_TOKENS`/`SAFETY`, `usageMetadata`.

Nieobsługiwane (400): `fileData` (Files API), `cachedContent`, narzędzia wbudowane (`googleSearch`, `codeExecution`,
`urlContext`), `streamGenerateContent` (E8.3). Błędy w kształcie Google
`{"error": {"code": 401, "message": "…", "status": "UNAUTHENTICATED", "details": [{"reason": "invalid_api_key"}]}}`.
Nadzór (202): kandydat z pustymi `parts` i `finishReason: OTHER` + `status`, `oversight_id`. W audycie: `api_dialect: gemini`.

Wszystkie dialekty korzystają z tego samego rdzenia (agent, PII, polityki, nadzór, wybór dostawcy, audyt); dialekt to
tylko translacja na brzegach (`gateway/dialects/`). Analiza i macierz zgodności: `docs/local-gateway-zero-change.md`.

## 4. Pola żądania

| Pole | Obsługa |
|---|---|
| `messages` | wymagane; `content` jako tekst, `null` (asystent z `tool_calls`) albo lista części `[{type:"text"}, {type:"image_url"}]` |
| `model` | z listy dozwolonych modeli agenta; brak (lub `"default"`) = `model_id` agenta; inny → **400** `model_not_found` |
| `response_format` | `text`, `json_object`, `json_schema` (także `strict`) — przekazywane do modelu |
| `tools`, `tool_choice`, `parallel_tool_calls` | przekazywane; `tool_calls` w odpowiedzi bez zmian |
| `temperature`, `max_tokens` / `max_completion_tokens`, `top_p`, `stop`, `seed` | przekazywane |
| `user` | zapisywany w audycie; do dostawcy trafia tylko bez danych osobowych (inaczej pseudonim `govai-…`) i tylko gdy dostawca go obsługuje |
| `n` | tylko `1` (inna wartość → 400) |
| `stream` | `true` → odpowiedź SSE (§4a); `stream_options` klienta ignorowane (bramka zawsze dołącza `usage`) |

`seed`, `user` i `parallel_tool_calls` są pomijane, gdy dostawca ich nie obsługuje.
Pozostałe parametry odrzucone przez dostawcę (np. schemat nieobsługiwany przez model) → **400**
`provider_invalid_request` z komunikatem dostawcy.

Obrazy (`image_url`) trafiają do modelu bez zmian — nie są skanowane (PII w obrazach nie
jest wykrywane); wpis audytu ma wtedy `metadata.has_images = true`.

### 4a. Strumieniowanie (`stream: true`)

Odpowiedź to `text/event-stream` w kształcie danego dialektu: OpenAI — `chat.completion.chunk` (pierwszy fragment
z `role`, ostatni z `finish_reason`, potem fragment z `usage` i `data: [DONE]`); Anthropic — `message_start` →
`content_block_start/delta/stop` (`text_delta`, `input_json_delta`) → `message_delta` (`stop_reason`, `usage`) →
`message_stop`; Responses — `response.created` → `response.output_item.added` → `response.output_text.delta` /
`response.function_call_arguments.delta` → `…done` → `response.completed` (z pełnym obiektem odpowiedzi);
Gemini — `POST …/models/{model}:streamGenerateContent?alt=sse` (bez `alt=sse` → 400), ramki `GenerateContentResponse`,
ostatnia z `finishReason`, `usageMetadata` i ewentualnymi `functionCall` (Gemini nie dzieli wywołań funkcji).
SDK dostawców obsługują te zdarzenia bez zmian w kodzie.

Co się dzieje po drodze:

- **Przed pierwszym bajtem** (zwykłe odpowiedzi HTTP, nie SSE): PII wejścia, polityki (403 `call_blocked`), nadzór
  człowieka (202), wybór dostawcy (503), błąd nawiązania połączenia z dostawcą (4xx/5xx). Strumień zaczyna się dopiero,
  gdy dostawca odpowiedział nagłówkami.
- **W trakcie:** fragmenty idą do klienta bez opóźnienia. Przy pseudonimizacji odwracalnej bramka wstrzymuje tekst od
  ostatniego niezamkniętego `[` do czasu `]` (znacznik `[ETYKIETA_n]` może być przecięty między fragmentami), a argumenty
  wywołań narzędzi wysyła w całości na końcu — opóźnienie rzędu jednego znacznika, treść bez strat.
- **Po ostatnim fragmencie:** skan PII wyjścia (`metadata.output_pii`), hash treści, wpis audytu `call_completed`
  (`metadata.stream: true`, tokeny z `usage` dostawcy) i dziennik treści — na pełnej treści, tak samo jak bez strumienia.
- **Błąd w trakcie** (nagłówki 200 już wysłane): jedno zdarzenie z treścią błędu w kształcie dialektu (OpenAI:
  `data: {"error": {...}}` z `call_id`; Anthropic/Responses: `event: error`; Gemini: `data: {"error": {...}}`) i koniec
  strumienia bez `[DONE]`; audyt `llm_error`. Limit `LLM_TIMEOUT_SECONDS` liczy się dla każdego kolejnego fragmentu.
- `n` nadal tylko `1`; tryb demo też strumieniuje.

Pośredniki muszą przepuszczać SSE bez buforowania: Caddy i ingress Azure Container Apps robią to dla `text/event-stream`
automatycznie; dla nginx ustaw `proxy_buffering off` (bramka wysyła `X-Accel-Buffering: no`, `Cache-Control: no-cache`).

## 5. Dane osobowe — `pii_mode` agenta

Skanowane są: tekst wiadomości, części tekstowe listy `content` i argumenty `tool_calls` — w **całym**
żądaniu, łącznie z historią rozmowy (bez komunikatu systemowego), bo cała historia trafia do modelu.

Audyt liczy encje dwojako: `pii_count` / `pii_categories` — całe żądanie (z historią), oraz
`metadata.pii_new` (`count`, `categories`) — tylko **bieżąca tura**, czyli wiadomości po ostatniej odpowiedzi
asystenta (nowa wiadomość użytkownika i wyniki narzędzi). Dziennik w panelu pokazuje bieżącą turę, a całość
w szczegółach wpisu i w podpowiedzi; dzięki temu w rozmowie wieloturowej te same dane z historii nie są
liczone przy każdym kolejnym wywołaniu. Wpisy sprzed 2026-12-08 mają tylko liczbę z całego żądania.
Filtry Dziennika (`GET /api/audit`): `from`/`to` (ISO z godziną) albo `days`, `agent_id`, `feature`,
`pii_category`, `has_pii` = `true` | `false` | `new` (PII w bieżącej turze); wartości filtrów: `GET /api/audit/filters`.

| Tryb | Zachowanie |
|---|---|
| `mask` (domyślny) | PII zastępowane znacznikami (`[PL_PESEL]`, `[EMAIL_ADDRESS]` …) przed wysłaniem do modelu |
| `audit` | treść idzie do modelu bez zmian; wykryte kategorie zapisywane w audycie |
| `block` | żądanie z PII odrzucane: **403** `pii_detected` (`error.pii_categories`), nic nie trafia do modelu |

Polityki organizacji (słowa kluczowe, nadzór człowieka) działają w każdym trybie.

**Kategorie danych (od E1.4):** identyfikatory firm (NIP, REGON, KRS) nie są danymi osobowymi — w trybie
`mask` i `block` są tylko odnotowywane w audycie, nie maskowane ani blokowane (wyszukiwanie firm po NIP działa).
Instrukcje roli `system` nie są transformowane. Numery PESEL/NIP bez poprawnej sumy kontrolnej nie są
traktowane jako dane osobowe. Docelowo: profil PII agenta (kategoria × źródło → akcja, odwracalna
pseudonimizacja) — `docs/local-gateway-design.md` §8.
Odpowiedź modelu (treść i argumenty `tool_calls`) jest skanowana — kategorie trafiają do
`metadata.output_pii` audytu (odpowiedź nie jest modyfikowana).

## 6. Atrybucja wywołań

Nagłówki opcjonalne, zapisywane w `audit_log.metadata.attribution` (razem z `api_key_id`
klucza i polem `user`) i widoczne w szczegółach wpisu dziennika audytowego:

| Nagłówek | Przykład |
|---|---|
| `X-GovAI-Feature` | `lead-scoring`, `email-draft` |
| `X-GovAI-End-User` | identyfikator użytkownika aplikacji (najlepiej nieprzejrzysty) |
| `X-GovAI-Client` | `crm-backend/2.3` |
| `X-Task-ID` | korelacja wielu wywołań jednego zadania |

Wartości są przycinane do 128 znaków; zostają litery, cyfry i `_ . - : @ / + = #` oraz spacja.
`X-GovAI-End-User` i pole `user`, które wyglądają na dane osobowe (e-mail, imię i nazwisko, numer
telefonu), są zapisywane w audycie jako **pseudonim** `p:…` (HMAC kluczem bramki, stały w obrębie organizacji).
Nieprzejrzyste identyfikatory (np. UUID, `user-17`) zostają bez zmian — tych zalecamy używać.
Odpowiedź ma nagłówek `X-GovAI-Call-ID` (identyfikator wpisu audytu).

### 6a. Atrybucja bez nagłówków — etykiety klucza i reguły funkcji

Gdy aplikacji nie da się zmienić (zasada „0 zmian w kodzie klienta”, `docs/local-gateway-zero-change.md`):

- **Etykiety klucza API** — przy tworzeniu klucza w panelu (Klucze API → Klient / Funkcja) albo w API
  (`POST /api/auth/api-keys` z `attribution: {"client": "crm-prod", "feature": "call-analysis"}`). Bramka wpisuje je
  do audytu, gdy żądanie nie ma nagłówków `X-GovAI-Client` / `X-GovAI-Feature`; nagłówki z kodu mają pierwszeństwo.
- **Reguły funkcji agenta** — gdy jedna aplikacja woła kilka funkcji jednym kluczem: w panelu (Agenci → agent →
  Rejestr → Bramka → Reguły funkcji, z podglądem dopasowania wklejonego komunikatu) albo w API
  `PATCH /api/agents/{id}/registry` z `feature_rules: [{"source": "system|schema_name", "match": "prefix|contains|regex",
  "pattern": "…", "feature": "…"}]` (do 20 reguł; `[]` usuwa). `source: system` (domyślnie) dopasowuje komunikat
  systemowy (gdy go nie ma — pierwszą wiadomość użytkownika); `source: schema_name` dopasowuje nazwę schematu odpowiedzi
  `response_format.json_schema.name` — dla aplikacji, których funkcje mają wspólny komunikat systemowy, a różnią się
  schematem (np. `travel_request_v1` → import formularza). Pierwsza pasująca reguła wpisuje `feature` do audytu, o ile
  nagłówek ani etykieta klucza jej nie podały — klucz wspólny dla kilku funkcji dostaje więc tylko etykietę `client`.
  Treść jest tylko czytana (jak przy skanie PII), nie zapisywana.
- **Reguła wybiera agenta** (`agent_id` w regule): gdy funkcje jednej aplikacji to w rejestrze osobne systemy AI
  (inny tryb PII, nadzór, modele, budżet), reguła kieruje wywołanie do **agenta docelowego** tej samej organizacji —
  od tego miejsca obowiązują jego ustawienia, a zdarzenia audytu i dziennik treści lądują na nim
  (`metadata.routed_from_agent` = agent klucza). Klucz zostaje kluczem aplikacji (`client` z etykiety). Model z żądania
  musi być dozwolony u agenta docelowego. Bezpieczeństwo: cel ustawia administrator w konfiguracji agenta klucza
  (nigdy treść żądania); API przyjmuje tylko aktywnego agenta tej organizacji; bramka przy każdym wywołaniu sprawdza
  go ponownie — agent nieznany lub nieaktywny → `403 agent_inactive` (bez cichego przejścia na agenta klucza).
- **Ochrona przed zerwaniem ruchu:** API odmawia wycofania agenta (`409`), do którego przypięty jest aktywny klucz
  API albo który jest celem reguły funkcji innego aktywnego agenta. Przy ponownej rejestracji agenta (nowa klasyfikacja)
  najpierw `POST /api/agents/{stary}/transfer` z `{"target_agent_id": "<nowy>"}` (w panelu: Agenci → Wycofaj → „Przenieś
  powiązania na agenta”) — przenosi aktywne klucze, odwołania
  w regułach innych agentów i własne reguły (gdy nowy ich nie ma) — potem wycofanie starego. Zawieszenie
  (`suspended`) pozostaje dozwolone jako świadome zatrzymanie ruchu.
- Użytkownik końcowy bez kodu: pole `user` z API OpenAI jest traktowane jak `X-GovAI-End-User` (pseudonimizacja).

**Ile kluczy — decyzja administratora organizacji.** Klucz przypięty do agenta woła wyłącznie tego agenta (bez
przypięcia aplikacja musiałaby wysyłać `X-Agent-ID`, czyli zmieniać kod), więc w modelu „0 zmian” **jeden klucz = jeden
agent w rejestrze**. Jeden klucz dla kilku systemów oznacza wspólne dla nich: budżet i raport kosztów (`monthly_budget_eur`
agenta), nadzór człowieka (flaga i poziom ryzyka agenta — wszystkie funkcje albo żadna), profil PII (maskowanie,
pseudonimizacja, blokada), listę dozwolonych modeli, ślad audytowy i statystyki (rozróżnia je tylko etykieta `feature`
z reguł — do raportów, nie do kontroli) oraz odwołanie i rotację klucza (zatrzymuje wszystko naraz). Bez wpływu podziału:
polityki blokujące (per organizacja), klasyfikacja wrażliwości i wybór dostawcy (per wywołanie), skan PII (zawsze).
Granica podziału: tam, gdzie potrzebny jest inny nadzór, inny profil PII, inny model albo osobny budżet.

## 7. Azure OpenAI jako provider

Typ providera `azure`:
- **Modele** (`model_ids`) = nazwy wdrożeń (deployment) w zasobie Azure — tych nazw
  używają agenci i pole `model`.
- **Wersja API** (`api_version`, np. `2024-10-21`) — puste = domyślna bramki
  (`AZURE_API_VERSION`, domyślnie `2024-10-21`).
- **Klucz**: własny klucz organizacji (szyfrowany, nigdy nie wraca z API) + **URL zasobu**
  (`https://<zasób>.openai.azure.com`), albo klucz platformy `AZURE_OPENAI_API_KEY`
  **bez** URL — wtedy bramka używa endpointu platformy `AZURE_OPENAI_ENDPOINT`.
  Klucz platformy nigdy nie jest wysyłany na URL wpisany w providerze.

**Modele platformy GovAI** (Anthropic, Azure OpenAI platformy itd.) służą klasyfikatorowi AI Act i trybowi
demo — bramka udostępnia providerów platformy **wyłącznie organizacjom demo** (`tenants.is_demo`); dla
pozostałych model bez własnego providera kończy się 503 `no_eligible_provider`. Organizacja podłącza **własny** zasób AI jako provider organizacji (własny klucz + URL). Gdy zasób
ma wyłączony dostęp publiczny, GovAI łączy się prywatnym endpointem z sieci bramki:
`bash infra/aca/bootstrap.sh privatelink <nazwa> <id-zasobu>` → organizacja zatwierdza połączenie na swoim
zasobie (Sieć → Połączenia prywatnych punktów końcowych) → ponowne uruchomienie kroku dodaje rekord DNS.
Priorytet providera organizacji niższy (= ważniejszy) niż providera platformy z tym samym modelem.

## 8. Nadzór człowieka — HTTP 202

Dotyczy agentów **wysokiego ryzyka** (art. 14 AI Act) z flagą nadzoru w rejestrze. Przy ryzyku
ograniczonym i minimalnym flaga nadzoru oznacza środki organizacyjne (monitoring, wyłącznik, przegląd
skutków) i **nie wstrzymuje** pojedynczych wywołań.

Taki agent nie dostaje odpowiedzi modelu od razu:

```http
HTTP/1.1 202 Accepted
X-GovAI-Oversight-ID: 5f0c…
```
```json
{
  "id": "govai-oversight-5f0c…",
  "object": "chat.completion",
  "model": "gpt-4o-mini",
  "choices": [{"index": 0, "message": {"role": "assistant", "content": null},
               "finish_reason": "oversight_pending"}],
  "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
  "status": "awaiting_oversight",
  "oversight_id": "5f0c…",
  "message": "…",
  "call_id": "…",
  "task_id": "…"
}
```

SDK OpenAI traktują 202 jako sukces — **sprawdzaj `finish_reason === "oversight_pending"`**
(albo `status`) przed użyciem treści. Status decyzji: `GET /api/oversight/{oversight_id}`
(JWT panelu; `govai_sdk.GovAIClient.wait_for_oversight`).

**Local Gateway** (bramka w sieci klienta): status decyzji także bez JWT panelu —
`GET /v1/oversight/{oversight_id}` na bramce z kluczem API organizacji →
`{"status": "pending" | "approved" | "rejected" | "escalated", "decided_at": …}`. Treść sprawy recenzent ogląda
na stronie bramki (`docs/local-gateway-install.md` §10); bez łączności bramki z platformą agent wymagający nadzoru
dostaje **503 `oversight_unavailable`**.

## 9. Błędy

Format OpenAI (SDK zamieniają go na wyjątki z `status`, `code`, `type`):

```json
{"error": {"message": "…", "type": "invalid_request_error", "param": "model", "code": "model_not_found"},
 "detail": "…"}
```

Pole `detail` to dotychczasowa treść błędu (zgodność wsteczna). Na trasach dialektów (§3b–§3d) błąd ma kształt
danego dostawcy (te same `code` w polu `code` / `details[0].reason`). Komunikaty w języku
z `Accept-Language` (11 języków), inaczej w domyślnym języku organizacji.

| HTTP | `code` | Kiedy |
|---|---|---|
| 400 | `invalid_json`, `missing_messages`, `invalid_value`, `unsupported_value` | nieprawidłowe żądanie |
| 400 | `model_not_found` | model spoza listy agenta (`error.allowed_models`) |
| 400 | `provider_invalid_request` | dostawca odrzucił parametry |
| 401 | `missing_auth`, `invalid_api_key`, `invalid_token` | uwierzytelnienie |
| 401 | `credential_rotated` | klucz zastąpiony rotacją, okres nakładania minął — użyj nowego klucza (bramka hostowana; LGW: `invalid_api_key`), `docs/agent-identities.md` |
| 401 | `credential_pending_approval` | klucz agenta produkcyjnego czeka na akceptację drugiej osoby |
| 403 | `api_key_agent_mismatch`, `agent_not_registered`, `agent_inactive`, `tenant_inactive` | dostęp |
| 403 | `agent_not_approved` | system AI agenta nie jest zatwierdzony do ruchu (organizacja egzekwuje cykl życia, `docs/ai-systems.md`): `error.stage` = etap systemu, `error.reason` = `not_approved` (etap inny niż pilot/produkcja) albo `pilot_key_required` (etap pilot, a klucz API nie jest pilotażowy); wymaga akceptacji w panelu lub klucza pilotażowego — **nie ponawiać** |
| 403 | `tool_not_allowed` | agent w trybie `enforce` polityki narzędzi (`docs/tool-permissions.md`), a `tool_choice` wymusza narzędzie, które polityka zabrania — usuń `tool_choice` albo złóż wniosek o zmianę polityki; **nie ponawiać** |
| 403 | `tool_call_requires_approval` | model wywołał narzędzie z decyzją „wymaga akceptacji” (tryb `enforce`) — odpowiedź nie została przekazana; `error.call_id` |
| 502 | `tool_call_not_allowed` | model wywołał narzędzie niedozwolone w polityce agenta (tryb `enforce`) — odpowiedź zablokowana; ponowienie może dać inną odpowiedź modelu |
| 403 | `call_blocked` | polityka organizacji (`error.policy_id`, `error.call_id`) |
| 403 | `pii_detected` | `pii_mode = block` |
| 429 | `provider_rate_limited` | limit dostawcy |
| 429 | `budget_exceeded` (`type: insufficient_quota`) | agent przekroczył miesięczny budżet w trybie `block` — do końca miesiąca albo zwiększenia budżetu (`docs/budgets.md`); **nie ponawiać** |
| 502 | `provider_error` | błąd dostawcy |
| 503 | `no_eligible_provider`, `policies_unavailable` | brak providera dla modelu / wrażliwości danych |
| 504 | `timeout` | model nie odpowiedział w `LLM_TIMEOUT_SECONDS` (domyślnie 120 s) |

Ponawiaj tylko 429/502/503/504 (z backoffem; 429 `budget_exceeded` — nie ponawiaj); 4xx wymagają zmiany żądania lub konfiguracji.

## 10. Konfiguracja bramki (zmienne środowiskowe)

| Zmienna | Domyślnie | Opis |
|---|---|---|
| `LLM_TIMEOUT_SECONDS` | `120` | limit czasu wywołania modelu |
| `AZURE_API_VERSION` | `2024-10-21` | api-version dla providerów `azure` bez własnej |
| `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT` | — | klucz i endpoint Azure OpenAI platformy |
| `PII_SCAN_THREADS` | `1` | wątki analizy PII poza pętlą zdarzeń |

Analiza PII (Presidio/spaCy, CPU) działa w osobnej puli wątków — długi skan nie blokuje
innych żądań ani `/health`. Bramka działa w jednym procesie uvicorn (więcej workerów
powielałoby modele spaCy w pamięci i zadania tła); skalowanie — repliki kontenera.

## Odporność i symulator (bramka ≥ 0.3.0, etap 2b)

- **Ponowienia i przełączenie**: przy błędzie przejściowym dostawcy (429, 5xx, przekroczenie czasu) bramka ponawia
  wywołanie (`gateway.retry_max`, domyślnie 2) i — gdy agent ma `failover_allowed` — przełącza je na kolejnego
  dozwolonego dostawcę / model agenta. Odpowiedź niesie nagłówek **`X-GovAI-Provider`** z nazwą dostawcy, który
  faktycznie odpowiedział; w audycie `metadata.resilience` i osobne zdarzenie `provider_failover`. Błędy trwałe
  (400/401/403/404/422) nie są ponawiane ani przełączane. Szczegóły: `docs/policy-simulator-resilience.md`.
- **`X-Task-ID`**: identyfikator zadania od klienta jest zapisywany w audycie i pozwala obejrzeć oś czasu wszystkich
  wywołań zadania (`GET /audit/trace?task_id=` w API panelu). Narzędzia (`tools` w żądaniu, `tool_calls` w odpowiedzi)
  są logowane wyłącznie z nazwy.
- **`POST /internal/simulate`**, **`POST /internal/failover-plan`** — endpointy wewnętrzne dla API panelu (token
  użytkownika; klucz API agenta → 403 `simulate_requires_panel`). Symulacja nie wywołuje dostawcy i nie zapisuje audytu.

## Uprawnienia narzędzi (050)

W trybie `enforce` polityki narzędzi agenta bramka usuwa z żądania narzędzia, których polityka zabrania, zanim trafi
ono do modelu. Odpowiedź niesie nagłówek **`X-GovAI-Tools-Removed`** z listą usuniętych nazw (po przecinku). Tryb
`monitor` (domyślny) niczego nie zmienia — decyzje są tylko w audycie. Szczegóły: `docs/tool-permissions.md`.

## Odkrywanie zasobów AI (Local Gateway ≥ 0.5.0, etap 3c)

Kanał bramki lokalnej `POST /edge/v1/discovery` (podpisany kluczem bramki, jak pozostałe `/edge/v1`) przyjmuje część
wyniku skanu Azure Resource Graph: `run_id`, `part`/`parts`, zakresy, błędy per zakres i do 500 zasobów z listą
dozwolonych pól (bez kluczy). Polecenie platformy `discovery_scan` (`GET /edge/v1/commands`) uruchamia skan na żądanie;
heartbeat niesie stan odkrywania (`discovery: {enabled, scopes, last_run}` — liczba zakresów, bez identyfikatorów).
Szczegóły: `docs/ai-discovery.md`.
