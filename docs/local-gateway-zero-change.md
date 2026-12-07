# Local Gateway bez zmian w kodzie klienta — analiza i rozwiązanie

Stan: 2026-12-06, analiza po pilotażu E6 (pierwszy klient: CRM przełączony konfiguracją; usługi backendowe i asystenci
wymagałyby dziś zmian w kodzie). Decyzja właściciela (Adam): **zasada „0 zmian w kodzie po stronie klienta”** — klient
z rynku podłącza GovAI wyłącznie konfiguracją: adres końcówki AI i klucz. Uzupełnia `local-gateway-design.md`
(§5–§8) i plan `local-gateway-plan.md` (etap E8).

## 1. Problem

Aplikacje klienta rozmawiają już z jakimś dostawcą modeli własnym SDK i własnym kluczem. Dziś bramka GovAI przyjmuje
tylko jeden dialekt — OpenAI Chat Completions (`POST /v1/chat/completions`, `Authorization: Bearer gai_…`) — i oczekuje
nagłówków atrybucji `X-GovAI-*`. W pilotażu:

| Aplikacja klienta | Jak woła AI dziś | Co trzeba było zmienić |
|---|---|---|
| CRM (klient OpenAI, adres z konfiguracji) | OpenAI-compatible | tylko konfiguracja — poszło bez kodu |
| usługa ekstrakcji dokumentów (klient OpenAI, jeden klucz na dwie funkcje) | OpenAI-compatible | konfiguracja; podział na dwie funkcje wymaga kodu (jeden klucz w konfiguracji) |
| asystenci w BFF (SDK **Azure OpenAI**) | `POST {endpoint}/openai/deployments/{deployment}/chat/completions?api-version=…`, nagłówek `api-key` | **kod**: podmiana klienta na OpenAI, nagłówki `X-GovAI-*` |

Każda zmiana w kodzie klienta to: cykl wydawniczy klienta, testy, ryzyko, a przy kliencie z rynku — często „nie”.
Zmiana **konfiguracji** (zmienna środowiskowa, sekret w Key Vault, wpis w values) jest akceptowalna i tak robi się
rotację kluczy.

## 2. Zasada

**Bramka udaje dostawcę, którego klient już używa.** Klient zamienia dwie wartości w konfiguracji:

| Było | Jest |
|---|---|
| adres dostawcy (`https://firma.openai.azure.com`, `https://api.openai.com/v1`, `https://api.anthropic.com`) | adres bramki w sieci klienta (`https://govai-lgw.prod.firma.internal`) |
| klucz dostawcy | **klucz GovAI** (`gai_…`) wystawiony dla tego procesu biznesowego |

Klucz dostawcy zostaje **w bramce** (Secret/KV klienta, D14) — aplikacje go już nie znają. Jedna para
(klucz dostawcy ↔ klucz GovAI) albo wiele do jednego: kilka procesów biznesowych, które dotąd współdzieliły jeden klucz
dostawcy, dostaje osobne klucze GovAI → osobnych agentów w rejestrze, osobny audyt, koszty, budżety i limity.
To jest dokładnie model „agent = klucz”, który już mamy — brakuje tylko **zgodności protokołu** i **atrybucji bez nagłówków**.

## 3. Co bramka musi umieć (macierz zgodności)

| Dialekt / funkcja | Kto tak woła | Stan bramki | Potrzebne |
|---|---|---|---|
| OpenAI Chat Completions, `Authorization: Bearer` | SDK OpenAI, LangChain, LiteLLM, większość frameworków | ✅ | — |
| **Azure OpenAI**: `/openai/deployments/{dep}/chat/completions?api-version=`, nagłówek `api-key`, deployment zamiast modelu | SDK Azure OpenAI (`AzureOpenAI`, `@azure/openai`), Semantic Kernel, LangChain `AzureChatOpenAI` | ✅ (E8.1) | — (`docs/gateway-api.md` §3a) |
| **Anthropic Messages**: `/v1/messages`, `x-api-key`, `anthropic-version` | SDK Anthropic, LangChain `ChatAnthropic` | ✅ (E8.4) | — (§3b; bez `document`, narzędzi wbudowanych, `stream`) |
| OpenAI **Responses API** (`/v1/responses`) | nowe SDK OpenAI | ✅ (E8.4) | — (§3c; bez `previous_response_id` — bramka bezstanowa, bez narzędzi wbudowanych) |
| **Gemini natywny** (`/v1beta/models/{m}:generateContent`, `x-goog-api-key`) | SDK google-genai, Vertex-style aplikacje | ✅ (E8.4) | — (§3d; bez Files API, `cachedContent`, narzędzi wbudowanych) |
| Gemini / DeepSeek / Perplexity / Mistral / Groq / Bielik przez **endpoint zgodny z OpenAI** | SDK OpenAI z innym `base_url` | ✅ | — (dialekt OpenAI) |
| Amazon Bedrock (`InvokeModel`/`Converse`, podpis SigV4) | SDK AWS | ❌ | po popycie: podpis SigV4 kluczem GovAI (klucz jako access key) — osobny etap |
| `stream=true` (SSE) — OpenAI, Anthropic, Responses, Gemini `streamGenerateContent?alt=sse` | asystenci konwersacyjni „piszące na żywo” | ✅ (E8.3) | — (`docs/gateway-api.md` §4a: PII wyjścia i audyt po ostatnim fragmencie, polityki/nadzór przed startem, pseudonimy przywracane w locie) |
| `response_format` json_object/json_schema, `tools`, `max_tokens`, `temperature` | ekstrakcja, asystenci | ✅ | — |
| embeddings (`/v1/embeddings`) | wyszukiwanie semantyczne, RAG | ❌ | E8.5: passthrough z audytem (bez PII w wyjściu — wektory), skan PII wejścia |
| obrazy w wiadomościach (vision) | OCR przez LLM | ✅ (przekazywane; audyt `has_images`) | — |
| legacy `/v1/completions`, audio, obrazy generatywne | rzadko | ❌ | poza zakresem (decyzja per klient) |
| **usługi AI nie-LLM** (Azure Document Intelligence, Speech, Translator) | OCR dokumentów, mowa→tekst | ❌ | nie są wywołaniem modelu językowego; patrz §6 |

## 4. Atrybucja bez nagłówków `X-GovAI-*`

Dziś panel rozróżnia funkcję/klienta/użytkownika końcowego z nagłówków dodawanych w kodzie. Bez kodu:

1. **Klucz = proces biznesowy** (już jest): agent z rejestru, model, tryb PII, budżet, limity — wszystko spięte kluczem.
   Osobny klucz GovAI na każdy proces, który klient potrafi skonfigurować osobno.
2. **Etykiety na kluczu** (E8.2): przy wystawianiu klucza administrator ustawia domyślną atrybucję —
   `client` (np. `crm-prod`), `feature`, środowisko. Bramka wpisuje je do audytu, gdy nagłówków brak; nagłówek z kodu
   (jeśli kiedyś jest) ma pierwszeństwo. W LGW środowisko wynika też z bramki (`gateway_id`).
3. **Rozpoznawanie funkcji po treści** (E8.2, opcjonalne): gdy jedna aplikacja woła kilka funkcji jednym kluczem
   (jedna zmienna konfiguracyjna — przypadek usługi ekstrakcji), administrator definiuje w profilu agenta **reguły
   funkcji**: dopasowanie początku komunikatu systemowego (wzorzec/skrót) → etykieta `feature`. Bramka i tak czyta
   treść (PII, polityki), więc nie dodaje to ryzyka; treść nie jest zapisywana. Granica: osobny **budżet** per
   funkcja wymaga osobnego klucza — budżety są per agent.
4. **Użytkownik końcowy**: bez kodu niedostępny (aplikacja musi go przekazać). Jeśli klient używa pola `user`
   z API OpenAI (wiele już to robi), bramka traktuje je jak `X-GovAI-End-User` (pseudonimizacja jak dotąd).

## 5. Granice modelu „0 zmian w kodzie”

- **Konfiguracja jest konieczna** (adres + klucz). Alternatywa „0 zmian w konfiguracji” — przechwycenie DNS
  `*.openai.azure.com` i podstawienie bramki z własnym certyfikatem — to przechwytywanie TLS: łamie przypinanie
  certyfikatów w SDK, wymaga CA klienta na każdym hoście i jest nieakceptowalne dla audytora. Odrzucone.
- **Granulacja = granulacja konfiguracji klienta.** Aplikacja z jedną zmienną na klucz = jeden agent (chyba że reguły
  funkcji z §4.3 wystarczą do rozróżnienia w audycie).
- **Kształt odpowiedzi** musi być wierny dialektowi (Azure zwraca dodatkowe pola filtrów treści; SDK ich nie wymagają,
  ale je tolerują — bramka może je pominąć albo przepisać z odpowiedzi dostawcy).
- **Nagłówki własne bramki w odpowiedzi** (`X-GovAI-Call-ID`, 202 nadzoru z `finish_reason: oversight_pending`) są
  rozszerzeniem: SDK je ignorują, ale **nadzór 202 zmienia zachowanie aplikacji** (odpowiedź bez treści). Dla agentów
  bez nadzoru (większość) nic się nie zmienia; nadzór wymaga świadomego podłączenia po stronie klienta — to nie jest
  „przełączenie adresu”, tylko funkcja produktu, i tak ją komunikujemy.
- **Modele**: klient dostaje tylko modele dozwolone agentowi; w dialekcie Azure nazwa deploymentu u klienta może
  różnić się od nazwy modelu — mapa deployment→model w profilu agenta (domyślnie 1:1).

## 6. Usługi AI, które nie są modelem językowym

OCR (Document Intelligence), mowa→tekst, tłumaczenie maszynowe to systemy AI w rozumieniu AI Act, ale nie wywołania
LLM: ich API przenosi obrazy/dźwięk, nie da się ich maskować regułami PII dla tekstu, a formaty są specyficzne dla
dostawcy. Rozwiązanie w dwóch krokach:
1. **Rejestr i polityka** (dziś): system w rejestrze (klasyfikacja, dostawca, dane), bez proxy ruchu — tak jest z OCR
   w pilotażu; decyzja klienta i udokumentowana.
2. **Przekaźnik audytowy** (później, E8.6): bramka jako przezroczysty reverse proxy do zadeklarowanego endpointu
   dostawcy z kluczem lokalnym — audyt metadanych (kto, kiedy, ile, rozmiar), bez analizy treści, polityki czasowe
   i budżetowe. Również „0 zmian w kodzie” (adres + klucz).

## 7. Plan — etap E8 „Zgodność z dostawcami” (szacunki w dniach)

| Zadanie | Opis | Odbiór | Szac. |
|---|---|---|---|
| E8.1 Dialekt Azure OpenAI | trasa `/openai/deployments/{dep}/chat/completions`, `api-version`, nagłówek `api-key` = klucz GovAI, mapa deployment→model (profil agenta; domyślnie 1:1), odpowiedź w kształcie Azure | SDK `AzureOpenAI` (Python/Node) z podmienionym `endpoint` i `api_key` działa bez zmian w kodzie; testy jednostkowe + E2E | 3 |
| E8.2 Atrybucja z klucza i reguł funkcji | etykiety `client`/`feature`/środowisko na kluczu API (panel, pakiet LGW), pierwszeństwo nagłówków; reguły funkcji po komunikacie systemowym w profilu agenta; pole `user` → użytkownik końcowy | audyt bez nagłówków pokazuje funkcję i klienta; 11 języków | 3 |
| E8.3 Strumieniowanie (**zrobione**) | SSE w kształcie każdego dialektu (renderery w `gateway/dialects/`), skan PII wyjścia/hash/audyt/dziennik po ostatnim fragmencie, pseudonimy przywracane w locie (wstrzymanie przeciętego znacznika), błąd w trakcie jako zdarzenie, limit czasu per fragment; polityki/nadzór przed startem | asystent z `stream=true` działa w SDK OpenAI/Anthropic/google-genai bez zmian; audyt kompletny; testy | 4 |
| E8.4 Anthropic Messages, Responses API, Gemini natywny (**zrobione**) | warstwa wtykowa `gateway/dialects/` (translacja na brzegach, rdzeń bez zmian), nagłówki `x-api-key`/`x-goog-api-key`, błędy i 202 w kształcie dialektu | SDK Anthropic, nowe SDK OpenAI i google-genai bez zmian w kodzie; testy jednostkowe + TestClient | 4 |
| E8.7 Reguła wybiera agenta — „wariant A” (**zrobione**) | pole `agent_id` w regule funkcji: bramka przełącza agenta docelowego tej samej organizacji (jego PII, polityki, nadzór, modele, budżet; audyt i dziennik treści na nim, `metadata.routed_from_agent`); klucz zostaje kluczem aplikacji; API przyjmuje tylko aktywnego agenta organizacji, bramka sprawdza ponownie (nieznany/nieaktywny → 403) | jedna aplikacja, jeden klucz, osobni agenci w rejestrze dla funkcji — bez zmian w kodzie klienta; `docs/gateway-api.md` §6a | 2 |
| E8.5 Embeddings | `/v1/embeddings` (OpenAI i Azure), skan PII wejścia, audyt bez treści | RAG klienta przez bramkę | 2 |
| E8.6 Przekaźnik audytowy dla usług nie-LLM | reverse proxy do zadeklarowanych endpointów (OCR, mowa) z kluczem lokalnym; audyt metadanych; bez analizy treści | OCR dokumentów klienta przez bramkę w rejestrze i audycie | 3 |

Kolejność wynika z pilotażu: E8.1 i E8.2 odblokowują asystentów BFF i usługę ekstrakcji bez zmian w kodzie;
E8.3 — gdy pojawi się asystent strumieniujący (zrobione razem dla wszystkich dialektów: SSE OpenAI, zdarzenia
Anthropic, Responses, `streamGenerateContent?alt=sse`); E8.5–E8.6 według popytu klientów.

## 8. Co to oznacza dla sprzedaży

Komunikat do klienta: „Zamieniasz adres i klucz w konfiguracji — reszta zostaje. Każdy proces biznesowy dostaje
własny klucz, więc widzisz jego koszty i ryzyko osobno, a klucze dostawców znikają z aplikacji”. Jedyne, co wymaga
pracy po stronie klienta, to świadome **włączenie nadzoru człowieka** (202) i ewentualne przekazanie użytkownika
końcowego — obie rzeczy są funkcjami zgodności, nie warunkiem podłączenia.
