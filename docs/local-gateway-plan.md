# GovAI Local Gateway — plan prac

Stan: **zaakceptowany** 2026-12-03 (Adam) — realizacja od E0. Projekt: `docs/local-gateway-design.md` (decyzje D1–D20).
Szacunki w dniach roboczych (osobodni) przy pracy z asystentem AI i przeglądzie przez właściciela; bez czasu
po stronie klientów. Kolejność wynika ze ścieżki krytycznej, nie z ważności.

## Kamienie milowe

| # | Kamień | Co oznacza | Etapy |
|---|---|---|---|
| M0 | Analizator rozmów pierwszego klienta działa | doraźna poprawka PII w bramce hostowanej | E0 |
| M1 | Fundament w obecnej bramce | metadane bez treści, adaptery konfiguracji/zdarzeń, PII v2 w trybie cienia, podpisany obraz | E1 |
| M2 | Core gotowy na LGW | rejestracja bramek, pakiety konfiguracji, import metadanych, panel „Bramki” (INT) | E2 |
| M3 | LGW działa end-to-end | VM (compose) i Kubernetes (Helm) połączone z Core INT, testy zerwania łączności | E3, E4 |
| M4 | Demo GovAI na własnym LGW | demo jak u klienta — instalacja paczką, PII według profilu, nadzór wariantu A | E5, E6.1 |
| M5 | Pilotaż pierwszego klienta | środowisko testowe klienta na LGW (Kubernetes), porównanie z bramką hostowaną | E6.2 |
| M6 | Jedna architektura | produkcja klienta na LGW, bramka hostowana wycofana | E6.3 |
| M7 | Moduł narzędzi AI pracowników | po pilotażu (D19) | E7 |

```
E0 ─► E1.1–E1.3 ─► E2 ─► E3 ─► E4 ─► E6.1 ─► E6.2 ─► E6.3
        └► E1.4–E1.6 (PII v2, równolegle) ──┘        ▲
                            E5 (równolegle z E3/E4) ─┘
```

## E0 — Doraźnie (przed resztą)

| Zadanie | Opis | Odbiór | Szac. |
|---|---|---|---|
| E0.1 Minimalna poprawka PII | rola `system` bez transformacji (tylko licznik), lista terminów technicznych i odrzucanie skrótowców/ciągów z cyframi jako osób/miejsc (§8.6) | zapytania z `response_format: json_object` i instrukcją zawierającą „JSON” przechodzą w trybie `mask`; testy bramki i izolacji zielone | 1 |
| E0.2 Konfiguracja agentów klienta | wyszukiwanie konkurencji → `audit` (NIP firm) | `sync-gateway` OK | 0,1 |
| E0.3 Wydanie | develop → master, test na PROD (jak test PII z 2026-12-03) | 0 odrzuconych wywołań analizatora | 0,2 |

## E1 — Fundament w obecnej bramce (wspólny kod bramki hostowanej i LGW)

| Zadanie | Opis | Zależy od | Odbiór | Szac. |
|---|---|---|---|---|
| E1.1 Higiena metadanych | lista dozwolonych pól zdarzeń; kolejka nadzoru bez treści promptu; błędy dostawców jako kody (bez `str(exc)`); `end_user`/`user` pseudonimizowane HMAC kluczem organizacji; skróty treści HMAC | — | test: żadne pole audytu/nadzoru/live feed nie zawiera fragmentu wejścia (test z unikalnym znacznikiem w treści) | 3 |
| E1.2 Adaptery | `ConfigSource` (implementacja: baza) i `EventSink` (implementacja: baza + Redis) — bramka nie zna już bezpośrednio bazy | — | wszystkie testy bez zmian; testy kontraktowe adapterów | 4 |
| E1.3 Obraz i łańcuch dostaw | budowa wieloetapowa (< 1 GB), podpis cosign z CI (OIDC), SBOM, skan podatności, publikacja w GHCR po skrócie | — | `cosign verify` przechodzi; obraz < 1 GB | 2 |
| E1.4 Silnik PII v2 (**PR: profil, kategorie, akcje, pseudonimizacja odwracalna, sumy kontrolne PESEL/NIP, słownik ról; szum korpusu 31,7% → 17,7%**; dalej: słowniki imion, e-mail imienny vs. ogólny, większy NER po pomiarze) | kategorie (firmowe/osobowe/identyfikatory/finansowe/art. 9/adres), źródła (system/user/tool/assistant), akcje `allow/audit/pseudonymize/mask/block`, **odwracalna pseudonimizacja**, detektory z walidacją (PESEL, NIP, REGON, IBAN, Luhn, telefony), słowniki ról, struktura JSON (wartości, nie klucze) | E0.1 | korpus E1.5 — progi precyzji/czułości per kategoria spełnione | 8 |
| E1.5 Korpus syntetyczny + CI | generator przykładów per szablon (rozmowy, maile, dane firm z WWW, dokumenty podróżne, polecenia techniczne), oznaczone encje, metryki w CI | — | raport precyzji/czułości w każdym buildzie; regresja = błąd. **Pomiar bazowy 2026-12-03:** czułość 100% we wszystkich kategoriach, szum 31,7% (rola „Handlowiec”, miasta, NIP i nazwy firm) — progi: czułość ≥ 95%, szum ≤ 40% | 3 |
| E1.6 Profil PII agenta (**PR: agents.pii_profile JSONB, szablony i edytor w panelu, tryb cienia, 11 języków**) | model danych (wersjonowany), szablony, edycja przez administratora (D16), **tryb cienia domyślnie** dla nowego profilu, migracja dzisiejszych `pii_mode` → profile | E1.4 | panel: wybór szablonu, podgląd „co by zrobił” z trybu cienia; 11 języków | 5 |

Razem E1: ~25 dni (E1.4–E1.6 równolegle z E2).

## E2 — Core: API brzegowe i obsługa bramek

| Zadanie | Opis | Zależy od | Odbiór | Szac. |
|---|---|---|---|---|
| E2.1 Rejestr bramek (**PR**) | tabele `gateways`, tokeny rejestracyjne (24 h, jednorazowe), klucze publiczne Ed25519/X25519, RLS | E1.2 | test izolacji: bramka organizacji A nie widzi niczego z B | 2 |
| E2.2 Pakiet konfiguracji (**PR**; klucz Ed25519 programowy w KV Standard — D21) | generator z istniejących tabel (agenci, profile PII, polityki, skróty kluczy API, parametry, cennik, status organizacji, `max_stale`), numer schematu, podpis kluczem platformy (Key Vault Standard, klucz programowy — D21) | E2.1, E1.6 | deterministyczny (ten sam stan → ten sam skrót); podpis weryfikowalny kluczem publicznym | 4 |
| E2.3 `/edge/v1` (**PR**) | `bundle` (ETag), `commands`, `events` (idempotentne, sekwencje), `heartbeat`; uwierzytelnianie podpisem żądania (znacznik czasu, nonce) | E2.1 | testy: powtórzone żądanie odrzucone, luka w sekwencji wykryta | 4 |
| E2.4 Import zdarzeń (**PR**: pętla TTL nadzoru przeniesiona do API; import i live feed zrobione w E2.3) | zdarzenia → `audit_log` / `oversight_queue` (źródło `gateway_id`, `seq`); API publikuje live feed; pętla TTL nadzoru przeniesiona z bramki do API | E2.3 | dashboard, raporty i zgodność działają na danych z importu | 3 |
| E2.5 Panel „Bramki” (**PR**) | rejestracja, stan (heartbeat, wersja, outbox, ostatnia synchronizacja), polecenia, pakiet awaryjny `.govai` (eksport), import outboxu z pliku | E2.3 | 11 języków; operacje w `platform_audit_log` | 4 |

Razem E2: ~17 dni.

## E3 — Local Gateway

| Zadanie | Opis | Zależy od | Odbiór | Szac. |
|---|---|---|---|---|
| E3.1 Tryb LGW (**PR #59**) | `ConfigSource` = podpisany pakiet z dysku (+ poprzedni), `EventSink` = outbox (SQLite WAL), pętla łącznika (pobranie pakietu/poleceń, wysyłka partii, ponowienia) | E1.2, E2.3 | restart bez platformy → obsługa ruchu na ostatnim pakiecie | 5 |
| E3.2 Tożsamość i CLI (**PR #59**) | `enroll`, `status`, `apply`, `export-outbox`, `rotate-identity`, `diagnostics` (bez treści) | E3.1 | instalacja od zera do pierwszego wywołania < 15 min wg instrukcji | 3 |
| E3.3 Offline i zaufanie (**PR #59**: podpisany czas wydania, rotacja klucza platformy, 503 config_unavailable) | `max_stale` (D10), przypięta lista dostawców (lokalny plik klienta), odrzucanie pakietów niepodpisanych/starszych/cudzych | E3.1 | testy: pakiet z dostawcą spoza listy odrzucony; po `max_stale` zachowanie wg parametru | 2 |
| E3.4 Lokalny dziennik treści (**PR #59**: AES-GCM, łańcuch skrótów, kotwice) | szyfrowany, retencja z profilu, domyślnie włączony (D11); łańcuch skrótów + kotwice do Core | E3.1 | weryfikacja integralności z kotwic w Core | 3 |
| E3.5 Dostęp do modeli (**PR #59**; potwierdzone na INT 2026-12-06: bramka demo na VM wywołała gpt-4.1-mini w Azure OpenAI platformy tokenem ManagedIdentityCredential, bez klucza; AKS/workload identity — w pilotażu) | klucze z lokalnych sekretów; Azure: tożsamość zarządzana / workload identity (`azure-identity` + `azure_ad_token_provider`) | E3.1 | wywołanie Azure OpenAI bez klucza z VM i z AKS | 2 |
| E3.6 Paczki wdrożeniowe (**PR #59**: compose, Helm, release-lgw.yml; kind/k3d i czysta VM w E6) | compose (VM: systemd, zapora, wolumen) i Helm (przestrzeń nazw, NetworkPolicy domyślnie „zabroń”, Pod Security restricted, StatefulSet z wolumenem na replikę) (§18.4) | E3.2 | `helm lint`, instalacja w kind/k3d; compose na czystej VM | 4 |
| E3.7 Testy end-to-end (**PR #59**: tests/lgw-e2e/run.sh w CI na stosie compose) | LGW (compose i k3d) ↔ Core INT: rejestracja, ruch, zerwanie łączności, dosłanie outboxu, pakiet awaryjny, unieważnienie klucza | E3.1–E3.6 | scenariusze w CI (k3d) | 3 |

Razem E3: ~22 dni.

## E4 — Nadzór (wariant A, D15)

| Zadanie | Opis | Zależy od | Odbiór | Szac. |
|---|---|---|---|---|
| E4.1 Strona podglądu w LGW (**PR #61**: token EdDSA kluczem platformy zamiast RS256, `content_url` bramki, `content_viewed` w audycie; INT 2026-12-06 — „Pokaż treść” działa z bramki demo) | treść sprawy z lokalnego dziennika; dostęp krótkim tokenem RS256 z Core (odbiorca = ta bramka, 5 min); TLS w sieci klienta | E3.4 | treść widoczna tylko z sieci klienta; token innej bramki odrzucony | 3 |
| E4.2 Decyzje (**PR #61**: polecenie `oversight_decision`, `GET /v1/oversight/{id}` na bramce, offline → 503 `oversight_unavailable`) | decyzja w Core (rozliczalność), LGW pobiera kanałem poleceń; offline: agent wysokiego ryzyka → 503 | E2.3 | scenariusz zatwierdź/odrzuć end-to-end | 2 |

## E5 — Wdrożenia per klient (§18)

| Zadanie | Opis | Zależy od | Odbiór | Szac. |
|---|---|---|---|---|
| E5.1 Model danych | `lgw_deployment_profiles` (+ historia), `lgw_releases`, `lgw_rollouts`; schematy wartości per wersja, migracje wartości | E2.1 | profil z odstępstwem wymaga akceptacji; historia niezmienna | 3 |
| E5.2 Render i dryf | deterministyczny render paczki (Helm values / compose), różnica względem zainstalowanej, wykrywanie dryfu z heartbeat | E5.1, E3.6 | ten sam profil + wersja → ten sam skrót; ręczna zmiana u klienta → alarm | 3 |
| E5.3 Dostarczanie | pobranie z panelu, pull request do repo GitOps klienta, eksport do maila/SFTP; statusy `prepared → delivered → installed` | E5.2 | PR do testowego repo GitOps; potwierdzenie instalacji z heartbeat | 3 |
| E5.4 On-premise | profil `onprem` (Core + LGW w jednej paczce, D18) | E5.2 | instalacja Core + LGW na czystej VM z paczki | 3 |

Razem E5: ~12 dni (równolegle z E3/E4).

## E6 — Demo, pilotaż, przełączenie

| Zadanie | Opis | Zależy od | Odbiór | Szac. |
|---|---|---|---|---|
| E6.1 Demo GovAI na LGW (**PR #63/#64/#65**; INT 2026-12-06: bramka `demo-vm` na VM danych z wydania lgw-v0.1.1, `lgw-demo.int.govai.pl`; VM zamiast Container Apps — SQLite/0600 na Azure Files) | organizacja demo z własnym LGW w infrastrukturze GovAI (Container Apps jako „środowisko kontenerowe klienta”), klucze demo jako klucze tego LGW (§17) | M3, E5 | demo działa wyłącznie przez LGW | 2 |
| E6.2 Pilotaż (środowisko testowe klienta) (**w toku**: materiały HTCD → INT przekazane, czeka na instalację Helm po stronie klienta) | profil wdrożenia uzgodniony z klientem, instalacja Helm w jego Kubernetes, aplikacje → LGW, porównanie metadanych z bramką hostowaną przez 1–2 tygodnie | E6.1 | wyniki porównania zaakceptowane przez klienta | 4 + czas klienta |
| E6.3 Produkcja i wycofanie | produkcja klienta na LGW; wycofanie bramki hostowanej dla klientów; usunięcie prywatnego endpointu i klucza klienta z GovAI | E6.2 | 0 klientów na bramce hostowanej | 3 + czas klienta |

## E8 — Zgodność z dostawcami: „0 zmian w kodzie klienta” (decyzja Adama 2026-12-06)

Analiza i uzasadnienie: `docs/local-gateway-zero-change.md`. Klient podłącza bramkę wyłącznie konfiguracją (adres + klucz GovAI
per proces biznesowy); bramka udaje dostawcę, którego klient już używa. Kolejność z pilotażu: E8.1–E8.2 odblokowują
asystentów i usługi backendowe pierwszego klienta bez zmian w kodzie; reszta według popytu.

| Zadanie | Opis | Odbiór | Szac. |
|---|---|---|---|
| E8.1 Dialekt Azure OpenAI | `/openai/deployments/{dep}/chat/completions?api-version=`, nagłówek `api-key` = klucz GovAI, mapa deployment→model w profilu agenta (domyślnie 1:1), odpowiedź w kształcie Azure | SDK `AzureOpenAI` z podmienionym endpointem i kluczem działa bez zmian w kodzie; testy + E2E | 3 |
| E8.2 Atrybucja z klucza i reguł funkcji | etykiety `client`/`feature`/środowisko na kluczu API (panel, pakiet LGW; nagłówki mają pierwszeństwo), reguły funkcji po komunikacie systemowym, pole `user` → użytkownik końcowy | audyt bez nagłówków `X-GovAI-*` pokazuje funkcję i klienta; 11 języków | 3 |
| E8.3 Strumieniowanie (**scalone #73**) | SSE w kształcie każdego dialektu (OpenAI chunk, Anthropic events, Responses events, Gemini `alt=sse`); skan PII wyjścia, hash, audyt i dziennik po ostatnim fragmencie; pseudonimy przywracane w locie; błąd w trakcie jako zdarzenie; polityki/nadzór przed startem | asystent ze `stream=true` działa w SDK bez zmian, audyt kompletny; `docs/gateway-api.md` §4a | 4 |
| E8.4 Anthropic Messages, Responses API, Gemini natywny (**scalone #71**) | warstwa wtykowa `gateway/dialects/`: `/v1/messages`, `/v1/responses`, `/v1beta/models/{m}:generateContent`; nagłówki `x-api-key`/`x-goog-api-key`; błędy i 202 w kształcie dialektu; `api_dialect` w audycie | SDK Anthropic, nowe SDK OpenAI i google-genai bez zmian w kodzie; `docs/gateway-api.md` §3b–§3d | 4 |
| E8.7 Reguła wybiera agenta — „wariant A” (**PR**) | pole `agent_id` w regule funkcji: bramka przełącza agenta docelowego tej samej organizacji (jego PII, polityki, nadzór, modele, budżet; audyt i dziennik treści na nim, `metadata.routed_from_agent`); klucz zostaje kluczem aplikacji; API przyjmuje tylko aktywnego agenta organizacji, bramka sprawdza ponownie (nieznany/nieaktywny → 403) | jedna aplikacja, jeden klucz, osobni agenci w rejestrze dla funkcji — bez zmian w kodzie klienta; `docs/gateway-api.md` §6a | 2 |
| E8.5 Embeddings | `/v1/embeddings` (OpenAI i Azure), skan PII wejścia, audyt bez treści | RAG klienta przez bramkę | 2 |
| E8.6 Przekaźnik audytowy nie-LLM | reverse proxy do zadeklarowanych endpointów (OCR, mowa) z kluczem lokalnym, audyt metadanych | OCR klienta w rejestrze i audycie bez zmian w kodzie | 3 |

## E7 — Moduł narzędzi AI pracowników (po pilotażu, D19)

Zakres według §16 projektu. Konektory w LGW, wyłącznie metadane, poświadczenia tylko do odczytu u klienta.

| Zadanie | Opis | Odbiór | Szac. |
|---|---|---|---|
| E7.1 Szkielet konektorów | interfejs konektora w LGW, lista dozwolonych endpointów/pól, walidacja zakresu klucza, harmonogram pobierania, pseudonimizacja e-mail/IP, zdarzenia `ai_tool_usage` do Core | test: konektora nie da się skierować na endpoint z treścią | 4 |
| E7.2 Core: inwentarz narzędzi AI | widok narzędzi × użytkownicy × okres, propozycje wpisów do rejestru, powiązanie z programem kompetencji (art. 4), koszty | 11 języków; RLS + testy izolacji | 5 |
| E7.3 Konektory Microsoft | Entra sign-ins, Defender for Cloud Apps (wykrywanie), raporty Copilota, Purview Audit | dane z tenanta testowego M365 | 4 |
| E7.4 Konektory Anthropic, OpenAI | Enterprise Analytics + Activity Feed + Usage/Cost; Compliance Logs audit/auth + Cost API | tylko zakresy bez treści | 3 |
| E7.5 GitHub, Google, Cursor, import CSV | metryki i zdarzenia bez treści; import CSV dla planów bez API | — | 3 |

Razem E7: ~19 dni (dodatek przeglądarkowy — osobno, po E7).

## Podsumowanie nakładu

| Etap | Dni |
|---|---|
| E0 | ~1,5 |
| E1 | ~25 |
| E2 | ~17 |
| E3 | ~22 |
| E4 | ~5 |
| E5 | ~12 |
| E6 | ~9 + czas klienta |
| E7 (po pilotażu) | ~19 |
| **Razem do M6** | **~90 osobodni** (ścieżka krytyczna ~60 dni przy równoległych E1.4–E1.6 i E5) |

## Zasady realizacji

- Każdy etap: gałąź `feature/*` → PR do `develop` → INT → `master`; bez zmian w zachowaniu bramki hostowanej
  dla klientów do E6.3 poza E0/E1 (które ją ulepszają).
- Nowe tabele Core: RLS + testy izolacji (zasady repo); teksty UI w 11 językach.
- Bezpieczeństwo: przegląd modelu zagrożeń (§12 projektu) po E3; test penetracyjny `/edge/v1` przed M5.
- Repozytorium publiczne: żadnych danych klientów w szablonach, przykładach ani testach.

## Zależności zewnętrzne i ryzyka harmonogramu

| Pozycja | Kto | Wpływ |
|---|---|---|
| Uzgodnienie profilu wdrożenia i dostęp do repo GitOps klienta | klient | E6.2 |
| Reguły wyjścia (zapora/proxy) do `edge.govai.pl` u klienta | klient | E6.2 |
| Klucz podpisu pakietów — Key Vault Standard, klucz programowy (D21) | GovAI | E2.2 |
| Domena `edge.govai.pl` (DNS, certyfikat) | GovAI | E2.3 |
| Stabilność silnika PII v2 (precyzja na korpusie) | GovAI | E1.4 → M1 |

## Pierwsze kroki po akceptacji

1. E0 (doraźna poprawka) — od razu.
2. E1.1–E1.3 i E1.5 równolegle (niezależne).
3. ~~Decyzja o kluczu podpisu~~ — klucz programowy w Key Vault Standard (D21).
