# GovAI — przekazanie projektu (stan na 2026-11-04)

Dla: **Kacper** (developer) i jego agenta Claude Code. Od: Adam (właściciel projektu).
Ten dokument + `CLAUDE.md` (zasady pracy w repo) wystarczą agentowi do kontynuacji.
Kolejność lektury: `CLAUDE.md` → ten plik → `docs/multitenancy-plan.md` → `docs/azure-environments-plan.md`
→ `ENVIRONMENTS.md` → `docs/i18n.md`.

## 1. Produkt w skrócie
GovAI = platforma nadzoru i zgodności agentów AI z **EU AI Act** dla kancelarii, działów compliance i IT:
- **rejestr agentów AI** + automatyczna klasyfikacja ryzyka (Claude jako klasyfikator) + ocena luk wobec katalogu wymagań AI Act;
- **bramka bezpieczeństwa** (OpenAI-compatible `/gateway/v1/chat/completions`): skan PII (Presidio + spaCy),
  silnik polityk (słowa kluczowe → blokada / nadzór), routing do dostawcy wg wrażliwości danych, budżety;
- **nadzór człowieka** (kolejka do akceptacji, art. 14), **niezmienny dziennik audytowy**, raporty PDF;
- panel i landing `govai.pl` (+ blog, polityka prywatności) w 11 językach (z pt).

Pierwszy klient SaaS: **Gessel** (kancelaria) → organizacja `gessel`, adres docelowy `gessel.govai.pl` na PROD.

## 2. Co jest zrobione

| Obszar | Stan | Gdzie |
|---|---|---|
| Wielojęzyczność (pl, en, de, it, es, fr, ro, ru, sl, hr, pt) | **na INT** (pt w aplikacji: gałąź `feature/pt-locale-change-password`) | `docs/i18n.md` |
| Multitenancy etap 0 — bezpieczeństwo (WS z tokenem, klucz API ↔ agent, biała lista kluczy providerów, rejestr migracji) | **na INT** (PR #7) | |
| Multitenancy etapy 1–3 — organizacje, **RLS**, rola `govai_app`, API i gateway per organizacja, 194 testy izolacji w CI | **na INT** (PR #8) | `docs/multitenancy-plan.md` |
| Multitenancy etap 4 — panel super-admina (`/platform/*`: organizacje, wejście w organizację, dziennik platformy), hasła tymczasowe + wymuszona zmiana, UI użytkowników i kluczy API, szyfrowane własne klucze LLM organizacji, gateway sprawdza użytkownika | **gotowe, NIESCALONE — PR #9** (CI zielone, 224 testy) | PR #9 |
| Multitenancy etap 5 — subdomeny (Caddy wildcard DNS-01 z Cloudflare, adresy względne we frontendzie, CORS) | **gotowe w PR #9**, wymaga DNS w Cloudflare | `docs/multitenancy-plan.md` |
| **Local Gateway** — E0–E3: PII v2 (profile, pseudonimizacja), adaptery runtime, podpisany obraz; rejestr bramek, pakiety konfiguracji (Ed25519), `/edge/v1`, panel „Bramki”; tryb `GOVAI_MODE=lgw` (pakiet z dysku, outbox, łącznik), CLI `govai-lgw`, offline/zaufanie, zaszyfrowany dziennik treści z kotwicami, Azure Entra ID, paczki compose/Helm, wydanie do GHCR (`release-lgw.yml`, tag `lgw-vX.Y.Z`), E2E w CI | **na INT i PROD** (PR #59, 2026-12-05); E4 nadzór wariant A (PR #61, INT); E6.1 demo na własnym LGW — bramka `demo-vm` na VM danych, `lgw-demo.int.govai.pl` (PR #63/#64, INT 2026-12-06, `infra/lgw-demo/deploy.sh`); E6.2 pilotaż klienta w toku; **E5 (profile wdrożeń) odłożone** decyzją Adama na po pilotażu | , , ,  |
| **Budżety agentów i ekran „Wykorzystanie”** (migracja 030): tryb `off/alert/block`, blokada w bramce hostowanej i Local Gateway (429 `budget_exceeded`, lista z heartbeatu), powiadomienia e-mail (SMTP, raz na agent/miesiąc/próg), ekran z okresami, filtrami agent/funkcja/klient, prognozą, podziałami i historią powiadomień | **PR** (gałąź `feature/agent-budgets`); poczta na INT/PROD po `infra/aca/enable-smtp.sh` | `docs/budgets.md` |
| **Local Gateway E8 — „0 zmian w kodzie klienta”**: E8.1 dialekt Azure OpenAI, E8.2 atrybucja z klucza i reguł funkcji (PR #70); E8.4 warstwa dialektów `gateway/dialects/` — Anthropic Messages (`/v1/messages`), OpenAI Responses (`/v1/responses`), Gemini natywny (`/v1beta/models/{m}:generateContent`), błędy i 202 w kształcie dialektu (PR #71); E8.3 strumieniowanie SSE we wszystkich dialektach (`gateway/streaming.py`, renderery w dialektach) | **na INT i PROD** (#70, #71, #73 → `develop`; `develop` → `master` #72/#74 2026-12-07; wydanie `lgw-v0.1.3`, HTCD na 0.1.3); E8.7 reguła wybiera agenta (wariant A, decyzja Adama 2026-12-07) **PR** (gałąź `feature/e8-agent-routing`) → wydanie `lgw-v0.1.4`; dalej E8.5 embeddings / E8.6 przekaźnik nie-LLM według popytu | `docs/local-gateway-zero-change.md`, `docs/gateway-api.md` §3a–§3d, §4a |
| **Wartość biznesowa (CEO-02/03, CEO-01, CEO-06 minimalnie)** (migracja 054: `value_cases` wersjonowane z walidacją Finansów — zasada dwóch osób, `value_benefit_lines` / `value_cost_lines` (jednorazowe rozkładane na horyzont), `value_actuals` per kwartał osobno od szacunków; koszt modeli z audytu informacyjnie; portfel z macierzą wartość × ryzyko — **limity ryzyka wygrywają z wartością** (ryzyko ≥ `value.risk_score_limit`, incydent krytyczny, krytyczne KRI → nigdy „przyspiesz”), odstępstwo = decyzja w rejestrze 047; uprawnienia `value.manage` / `value.validate`, rola bankowa `finance`; ustawienia `value.*`; panel: sekcja na karcie systemu, strona `/value`, karta w widoku Zarządu, sumy w widoku Rady, wskaźniki i sekcja PDF w pakietach; demo banku z Finansami i jednostkami) | **gałąź `feature/business-value`** | `docs/business-value.md` |
| **Profil prawny organizacji (zgłoszenie i memorandum kancelarii, 31.12.2026)** (migracja 055: `tenants.entity_type` — organ publiczny / podmiot prawa publicznego / instytucja UE / podmiot prywatny świadczący usługi publiczne / prywatny, `financial_institution`, `org_size` — MŚP / small mid-cap / duża; NULL = nieustalone; `applies_when`: `entity_types`, `financial_institution`, `org_sizes` oceniane w `catalog.applies_to_org` z „może dotyczyć” przy braku danych; edycja: super-admin w `/platform/tenants`, organizacja w ustawieniach (`/organization/profile`, `settings.edit`); historia w `app_settings_audit`; treść EU/1.0 i EU/2.0 bez zmian) | **gałąź `feature/entity-type`** (na `develop`) | `docs/regulatory-catalog.md` → „Profil prawny organizacji” |
| **Przebudowa pod banki (propozycja Ricardo, decyzje Adama 2026-12-18)**: marka **GOVai** z nowym znakiem (tarcza, `branding/`), nazwa w panelu/landing/i18n; **model uprawnień** (migracja 031: katalog `permissions`, role per organizacja z szablonów `law_firm`/`bank`, `user_roles` z zakresem i datą ważności, `org_units`, `tenants.profile`; `require_permission` w routerach, `users.role` zsynchronizowane triggerem) | **PR #88** (gałąź `feature/brand-govai`) | `docs/permissions.md`; plan przebudowy (dokument prywatny Adama) |
| **Krok 1b — systemy AI i paszport** (migracja 032: `ai_systems`, `agents.ai_system_id`, `ai_system_versions`, `tenants.jurisdictions`; system 1:1 z triggera dla każdego agenta; API `/ai-systems`; panel `/systems`), **źródła prawa** (migracja 033: `legal_sources` — EUR-Lex, LEX, Omnibus 2026/1744, komunikat MC; API `/legal-sources`) | **gałąź `feature/ai-systems-passport`** (na #88) | `docs/ai-systems.md` |
| **Krok 1d — cykl życia z akceptacjami** (migracja 034: etapy `proposed→assessment→pilot→production`, `approval_templates` z profilu, `approval_requests`/`approval_decisions`, `tenants.lifecycle_enforced`, klucze pilotażowe; bramka hostowana i LGW: 403 `agent_not_approved`; API `/ai-systems/{id}/lifecycle`, panel `/approvals` i sekcja w paszporcie) | **gałąź `feature/ai-systems-passport`** (PR #89) | `docs/ai-systems.md` → „Cykl życia” |
| **Krok 1c — motyw jasny/ciemny i tokeny kolorów** (migracja 036: `users.theme`; `PUT /auth/me/theme`; kolory Tailwind jako zmienne CSS w `frontend/app/globals.css` — jasny domyślnie, ciemny po `<html data-theme="dark">` z ciasteczka `govai_theme`; przełącznik w stopce paska bocznego; wykresy przez `chartTheme()` z `lib/theme.ts`) | **gałąź `feature/ui-theme`** (na #89) | `frontend/lib/theme.ts`, `CLAUDE.md` → „Motyw i kolory” |
| **Krok 1e — Local Gateway 0.2.0** (etap cyklu życia w pakiecie, 403 `agent_not_approved`, klucze pilotażowe; platforma przyjmuje zdarzenie `agent_not_approved` z bramek, `govai-lgw status` → `lifecycle`, panel „Bramki” oznacza bramki < 0.2.0; demo LGW domyślnie z wydania `lgw-v0.2.0`) | **gałąź `feature/lgw-v0.2`** (na #91); wydanie = tag `lgw-v0.2.0` (ręcznie Adam → `release-lgw.yml`) | `docs/local-gateway-install.md` §12, `docs/gateway-api.md` §9 |
| **Krok 1f — ocena i dowody** (migracja 037: `system_obligations` — deklaracja właściciela + walidacja compliance per wymaganie, `evidence` + `evidence_requirements` — biblioteka dowodów z wersjami, recenzją i datą ważności (pliki w bazie, limit `evidence.max_file_mb`), `remediation_actions`, `risks`; API `/ai-systems/{id}/obligations|evidence|actions|risks`, `/assessment/actions|risks`; cztery sekcje w paszporcie; uprawnienia `compliance.validate`, `evidence.manage`, `remediation.manage`, `risk.assess`, `risk.accept` w szablonach kancelarii) | **gałąź `feature/assessment-evidence`** (na `develop`) | `docs/ai-systems.md` → „Ocena i dowody” |
| **Krok 1g — widoki ról i demo banku** (migracja 038: widoki CRO / Compliance / CTO / CEO / Rada z uprawnień — `GET /workspace/{kind}`, menu „Widoki ról”, `roles` i `workspaces` w `GET /auth/me`; profil i `is_demo` organizacji w panelu super-admina, zmiana profilu przebudowuje szablony bramek; posiew/reset demo „Meridian Bank” `POST/DELETE /platform/tenants/{id}/demo/bank`; poprawka złożonych FK na `ON DELETE SET NULL (kolumna)`) | **gałąź `feature/role-workspaces`** (na `develop`) | `docs/workspaces.md` |
| **Krok 1g — Azure Blob dla dowodów** (`EVIDENCE_STORAGE=blob`, `infra/aca/evidence-storage.sh <int|prod>`: konto `stgovaievid<env>` PL-Central, kontener `evidence`, rola dla tożsamości API, zmienne w `govai-api<sfx>`; nazwa blobu `{tenant}/{evidence}/{sha256}`; walidacja konfiguracji przy starcie API) | **gałąź `feature/evidence-blob`** (na `develop`) | `docs/ai-systems.md` → „Biblioteka dowodów” |
| **Krok 1g — migawki pakietów** (migracja 039: tabela `snapshots` tylko dopisywana, `GET/POST /workspace/{kind}/snapshots`, różnica wskaźników do poprzedniej, PDF z payloadu `services/snapshot_pdf.py`, i18n `snapshots` w API i `workspace.snapshots` w panelu; pakiet rady sporządza zarząd/compliance/CRO) | **gałąź `feature/board-packs`** (na `develop`) | `docs/workspaces.md` → „Migawki pakietów” |
| **Krok 1h — wersjonowany katalog wymagań (część 1)** (migracja 040: `catalog_releases`, rozszerzenie `ai_act_requirements` o wydanie/jurysdykcję/klucz/daty/rodzaj zmiany, `legal_documents`, `publish_catalog_release` z przeniesieniem deklaracji; EU/1.0 published, EU/2.0 po Omnibusie in_review; reguła widoczności w `compliance_repository.list_requirements`; panel `/platform/catalog`; jurysdykcje organizacji w panelu super-admina) | **gałąź `feature/regulatory-catalog`** (na `develop`) | `docs/regulatory-catalog.md` |
| **Krok 1h — różnice i powiadomienia** (migracja 041: `catalog_release_rollouts`, `compliance_snapshots`, `compliance_deltas`, `notifications`, ustawienie `catalog.announce_days`; zadanie tła `services/regulatory.py` — migawka bazowa, okno zapowiedzi, różnice per system z zadaniami naprawczymi, powiadomienia po uprawnieniach + e-mail; `GET /compliance/changes`, `/notifications`, panel „Zmiany przepisów”, dzwonek, stan wdrożeń w `/platform/catalog`) | **gałąź `feature/regulatory-deltas`** (na `feature/regulatory-catalog` → `develop`) | `docs/regulatory-catalog.md` → „Wdrożenie wydania w organizacjach” |
| **Krok 1h — raport wpływu i prompty A/B (część 3)** (migracja 042: `catalog_extractions` + pozycje z przeglądem prawnym, `compliance_remap_suggestions` (RLS), kolejka `remap_status` w rollouts, ustawienia `catalog.llm_remap` (domyślnie wył.) i `catalog.llm_max_systems`; `GET /compliance/changes/releases/{id}/report.pdf` z zamrożonych danych wdrożenia; Prompt A `POST /platform/catalog/sources/{sid}/documents/{did}/extract` + `…/extractions/{id}/items/{iid}/review`; Prompt B w zadaniu tła po wdrożeniu + `POST /compliance/remap/{id}/apply|dismiss`; blok `regulatory` w widoku Compliance/Rady i w pakietach; tryb `LLM_FAKE=1` dla testów/CI; `pypdf`) | **gałąź `feature/regulatory-llm`** (na `develop`) | `docs/regulatory-catalog.md` → „Raport wpływu”, „Prompty A i B” |
| **Etap 2a — incydenty i KRI** (migracja 044: `incidents` + `incident_events` — waga, rodzaj, status z historią, eskalacja do CRO/zarządu, zamknięcie z dowodem, maker–checker dla krytycznych, containment = zawieszenie agenta; `kris` + `kri_values` + `kri_breaches` — 8 domyślnych wskaźników z progami, detektor anomalii k × mediana, zadanie tła `KRI_INTERVAL_SECONDS`, powiadomienia po uprawnieniach, auto-incydent; uprawnienia `incidents.manage` / `incidents.close` / `kri.manage` w szablonach ról; bloki w widokach ról i pakietach; strony `/incidents`, `/kris`; demo banku +2 incydenty i naruszenie) | **gałąź `feature/incidents-kri`** (na `develop`) | `docs/incidents-kri.md`; instrukcja użytkownika do uzupełnienia po etapie 2 |
| **Etap 2b — symulator polityk, zdrowie dostawców, odporność bramki, oś czasu** (migracja 045: `policy_test_cases`, `policy_simulations`, `provider_health_checks`, `provider_failover_tests`, `providers.health_probe_*`, `agents.failover_allowed`, `app_settings gateway.retry_*/breaker_*`; bramka `resilience.py` + `simulate.py` + `/internal/simulate`, `/internal/failover-plan`, nagłówek `X-GovAI-Provider`, zdarzenie `provider_failover`; API `POST /policies/simulate`, `/policies/test-cases`, `/providers/{id}/probe|health-history|failover-test`, `/audit/trace`; pętla `PROVIDER_HEALTH_INTERVAL_SECONDS`; LGW 0.3.0) | **gałąź `feature/policy-simulator-resilience`** (na `develop`) | `docs/policy-simulator-resilience.md` |
| **Etap 2c — wątki opinii i pytań, rejestr decyzji, zobowiązania, komitety** (migracja 047: `threads` + `thread_posts` tylko dopisywane, opinia niezależna ze stanowiskiem bez zmiany oceny, pytanie rady zamyka tylko rada; `decisions` bez edycji — korekta przez `supersedes_id`, dopisek „nie zastępuje uchwał organów”; `commitments` + KRI `commitments_overdue`; `committees` posiewane przy profilu (bank: Komitet Ryzyka, Komitet Audytu, Rada Nadzorcza; kancelaria: Zarząd), widok mandatu `/committees/{id}/view`, pakiety komitetu = migawki `kind=committee` z różnicą do poprzedniego pakietu tego komitetu; blok `governance` w widokach rady i zarządu; uprawnienia `threads.post`, `threads.independent_opinion`, `committees.manage`; przypomnienia w pętli KRI; instrukcja użytkownika — do aktualizacji) | **gałąź `feature/committees-opinions`** (na `develop`) | `docs/committees-threads.md` |
| **Etap 2d — SSO (OIDC, preset Entra ID) i MFA TOTP** (migracja 048: `tenant_sso` z sekretem klienta zaszyfrowanym `secret_box`, `tenant_sso_domains` globalnie unikalne z weryfikacją TXT albo ręczną super-admina, przepływ authorization code + PKCE ze stanem w Redis i wiązaniem z kartą, JIT tylko dla zweryfikowanych domen, wymuszenie SSO z kontami awaryjnymi `sso_exempt`; TOTP na stdlib, kody zapasowe, logowanie dwuetapowe z limitem prób, `security.require_mfa`, super-admin zawsze z MFA — sesja ograniczona do konfiguracji MFA; `amr` sesji w tokenach; dziennik `auth_events`; uprawnienie `sso.manage`; strony `/security`, `/sso`; instrukcja użytkownika — do aktualizacji) | **gałąź `feature/sso-mfa`** (na `develop`) | `docs/sso-mfa.md` |
| **Etap 3a — uprawnienia narzędzi agenta** (migracja 050: `agent_tool_policies` read/write/execute × allow/deny/approval_required, `tool_policy_changes` z akceptacją drugiej osoby, `agents.tool_policy_mode` off/**monitor (domyślnie)**/enforce, migawka `tool_rules` dla bramki; bramka (hostowana i LGW 0.4.0) usuwa narzędzia zabronione przed modelem, blokuje niedozwolone `tool_calls` (502/403), nagłówek `X-GovAI-Tools-Removed`, narzędzia „obserwowane”; `/agents/{id}/tools`, `/tools/overview`, zakładka „Narzędzia”, `/tools`, krok w symulatorze, KRI `tools_unreviewed_write_execute`; instrukcja użytkownika — później) | **gałąź `feature/tool-permissions`** (na `develop`) | `docs/tool-permissions.md` |
| **Etap 3b — tożsamości agentów** (migracja 051: metadane poświadczeń w `api_keys` — właściciel techniczny, środowisko, rotacja z okresem nakładania, unieważnienie/zawieszenie, `approval_status`; `agent_credentials` (certyfikat, workload identity — rejestr do 3d); `access_change_requests` (maker–checker: aktywacja klucza agenta produkcyjnego, nowe modele, łagodniejszy PII — domyślnie tylko w organizacjach egzekwujących cykl życia; zawężenie natychmiast); `access_events` (tylko dopisywany); ustawienia `access.*`; KRI `keys_overdue_rotation`; `GET /agents/{id}/access` z ustaleniami najmniejszych uprawnień, `/access/overview`, rotacja `POST /auth/api-keys/{id}/rotate`; bramka 401 `credential_rotated` / `credential_pending_approval`; filtr audytu po poświadczeniu; panel: zakładka „Dostęp”, strona `/access`) | **gałąź `feature/agent-identities`** (na `develop`) | `docs/agent-identities.md`; instrukcja użytkownika — później |
| **Etap 3c — odkrywanie systemów AI** (migracja 052: skan Azure Resource Graph przez Local Gateway 0.5.0 tożsamością klienta z rolą Reader — tylko metadane, bez kluczy; `POST /edge/v1/discovery`, polecenie `discovery_scan`, `govai-lgw discover [--dry-run]`; `discovery_runs`, `discovered_resources` (new/linked/ignored/gone), pokrycie niezarządzane/znane/monitorowane/kontrolowane z zastrzeżeniem kompletności; akcje: powiąż, utwórz system w `proposed`, utwórz dostawcę bez klucza, ignoruj; powiadomienia, KRI `unmanaged_ai_resources`, blok w widoku CTO i pakietach; Helm `discovery.*`) | **gałąź `feature/ai-discovery`** | `docs/ai-discovery.md`, `docs/local-gateway-install.md` §15 |
| **Etap 3d — integracje: webhooki i Microsoft Sentinel** (migracja 053: `integration_events` — strumień zdarzeń organizacji `govai.event.v1` z tabel źródłowych od kursora, tylko metadane, tylko przy aktywnej integracji; `webhook_endpoints` + `webhook_deliveries` — podpis HMAC `X-GovAI-Signature`, idempotencja po `X-GovAI-Event-Id`, ponowienia do 24 h, 410 i N porażek wyłączają z powiadomieniem, rotacja sekretu z nakładaniem 24 h, ochrona SSRF; `siem_connectors` — Sentinel przez Logs Ingestion API (DCE/DCR, aplikacja Entra klienta), kursor bez dziur; `integration_audit`; uprawnienie `integrations.manage`; panel `/integrations`, karta CTO; pętla `INTEGRATIONS_INTERVAL_SECONDS`) | **gałąź `feature/integrations`** (na `develop`; migracja 052 = etap 3c) | `docs/integrations.md`, `docs/integrations-sentinel.md` |
| **Przebudowa pod banki (propozycja Ricardo, decyzje Adama 2026-12-18)**: marka **GOVai** z nowym znakiem (tarcza, `branding/`), nazwa w panelu/landing/i18n; **model uprawnień** (migracja 031: katalog `permissions`, role per organizacja z szablonów `law_firm`/`bank`, `user_roles` z zakresem i datą ważności, `org_units`, `tenants.profile`; `require_permission` w routerach, `users.role` zsynchronizowane triggerem) | **w drzewie roboczym** (gałąź `feature/brand-govai`, commit/PR po akceptacji Adama) | `docs/permissions.md`; plan przebudowy (dokument prywatny Adama) |
| **Klasyfikacja i raport PII (2026-12-21)**: klasyfikator AI Act z regułami Aneksu III (ocena firm B2B ≠ profilowanie osób; pkt 5 = usługi niezbędne dla osób fizycznych) i pewnością klasyfikacji `high/medium/low` + uwagą dla przeglądającego (migracja 035: `agents.classification_confidence`, `classification_note`; panel pokazuje ostrzeżenie dla medium/low — flaga, nie ręczna akceptacja); nadzór człowieka (`requires_oversight`) z kryterium w promptcie i strażnikiem w kodzie — tylko dla high/unacceptable (art. 14), nigdy dla czystego przekształcania danych jak STT/OCR; migracja 035 czyści też flagę nadzoru u agentów minimal/limited i usuwa wycofanych agentów bez historii (warunki jak DELETE /agents/{id}); raport organizacji i licznik wysokiego ryzyka na pulpicie pomijają wycofanych agentów (bez wzmianki w raporcie — to zwykle poprzednie wersje wpisów po ponownej rejestracji); wpisy audytu bez istniejącego agenta nie liczą się do incydentu „bez deklaracji”; porządki po wdrożeniu Worktrips: `DocumentsGOVAIintegrationsworktrips-registrycleanup-deployment-artifacts.sh`; raport organizacji rozdziela „wywołania z danymi osobowymi” (normalna praca agentów przetwarzających PII z założenia) od **incydentów PII** = blokady polityki PII + tryb cienia + dane osobowe u agenta bez deklaracji (`PII_INCIDENT_COMPONENTS` w `enterprise_report.py`, KPI/PDF/streszczenie/podgląd `/reports`); powód: agent Worktrips „CRM – Wzbogacanie danych prospektów” oceniony jako high, a streszczenie pisało o 2 485 „incydentach” | **gałąź `feature/ai-systems-passport`** | |

**Deploy:** INT automatycznie po merge do `develop` (`deploy-aca-int.yml`), PROD po merge do `master`
(`deploy-aca-prod.yml`) — szczegóły w `ENVIRONMENTS.md`.

## 3. Środowiska

**Obecnie (Container Apps od 2026-11-23, migracja zakończona 2026-11-29):**
- **Lokalnie**: docker compose (`ENVIRONMENTS.md`, `CLAUDE.md` → „Lokalnie”).
- **INT** (`develop`): Container Apps `govai-*-int` w `rg-govai` (subskrypcja GovAI `5e23c5f2-…`),
  `https://app.int.govai.pl`, działa pon–pt 9–18 (timery systemd na `vm-govai-data`; aplikacje INT skalują się do zera).
- **PROD** (`master`): Container Apps `govai-*`, `https://app.govai.pl`, organizacja Gessel: `gessel.govai.pl`.
- Bazy i Redis obu środowisk: VM `vm-govai-data` w VNet, backup dobowy do Blob (`infra/db-vm/README.md`).
- Landing `govai.pl` / `www`: Cloudflare Pages (`deploy-landing.yml`); DNS `govai.pl` w Cloudflare (DNS-only),
  certyfikaty Let's Encrypt odnawiane przez `renew-certs.yml`.
- Stary INT na VM (`rg-govai-int`, stara subskrypcja CRMtree) — **usunięty 2026-11-29**.

**Założenia (decyzja Adama):** 3 środowiska — lokalne, **INT na `develop`**, **PROD na `master`** — na
**Azure Container Apps wzorem CRMtree** (ta sama subskrypcja; CRMtree: `rg-crmtree-prod`, `crmtree-env`,
`crmtreeregistry`, `crmtree-vault`, `crmtree-db`, aplikacje PROD i `-int` obok siebie, deploy GitHub Actions
`deploy-int.yml`/`deploy.yml` → ACR; w GovAI: `deploy-aca-int.yml`/`deploy-aca-prod.yml` → `az containerapp update`). Pełny plan, nazwy zasobów, różnice i poprawki
względem CRMtree: **`docs/azure-environments-plan.md`**. Model VM zostaje jako szablon instancji dedykowanej (klient on-prem / własny Azure).

## 4. Plan prac (kolejność)

### P0 — natychmiast
1. **Hasło `admin@kancelaria.local`** — repozytorium jest **publiczne**, hasło startowe jest w
   `db/migrations/002_auth.sql`. PROD: zmienione 2026-11-27. INT (dane przeniesione ze starego INT) — zmienić,
   jeśli jeszcze obowiązuje hasło startowe (menu → „Zmień hasło”).
2. ✅ PR #9 → `develop` → deploy INT.
3. ✅ Strefa DNS `govai.pl` w Cloudflare (2026-11-23) — rekordy Zoho (MX/SPF/DKIM) bez zmian.

### P1 — infrastruktura INT/PROD na Container Apps (`docs/azure-environments-plan.md` §7)
4. ~~Gałąź PROD: `main` → `master`~~ — zrobione 2026-11-07 (lokalnie: `git branch -m main master && git fetch origin && git branch -u origin/master master`).
5. Zasoby wspólne (`rg-govai-prod`, `govai-env`, `govairegistry`, `kv-govai`, Log Analytics) — jako skrypt/Bicep w `infra/aca/`.
6. Zmiany w kodzie pod Container Apps:
   - `caddy/Caddyfile.edge` + obraz `govai-edge` (routing hostów/ścieżek, landing, `X-Forwarded-Host`);
   - rozpoznawanie organizacji z `X-Forwarded-Host` (API: `services/tenant_host.py`, `dependencies/auth.py`,
     `routers/auth.py`, `routers/public.py`; gateway) + test;
   - `infra/scripts/migrate.sh` — tryb zdalny (psql na Azure Postgres zamiast `docker compose exec`);
   - `DATABASE_URL`/Redis z sekretów KV (`config.py`), mniejsze pule połączeń (B1ms ma 50 połączeń);
   - probe HTTP `/health` (api, gateway).
   > **Zmiana 2026-11-17:** Azure PG Flexible / Azure Cache for Redis niedostępne dla subskrypcji — bazy i Redis
   > (PROD + INT) w kontenerach na VM `vm-govai-data` w prywatnym VNet, migracje przez Container Apps Job,
   > backup do Storage + test odtworzenia: `infra/db-vm/README.md`, `docs/azure-environments-plan.md` §4.
7. INT na Container Apps: baza i Redis INT na `vm-govai-data` (Postgres 16 + TimescaleDB, `init.sql` + migracje przez job `govai-migrate-int`), aplikacje `-int`,
   domeny `app.int.govai.pl`, `*.int.govai.pl` (Cloudflare DNS-only + Let's Encrypt odnawiany przez `renew-certs.yml`), workflow `deploy-aca-int.yml` (push `develop`). ✅ 2026-11-23.
8. ✅ PROD: baza i Redis PROD na `vm-govai-data`, aplikacje, domeny `app.govai.pl`, `*.govai.pl` (landing `govai.pl` na Cloudflare Pages), workflow `deploy-aca-prod.yml`
   (push `master`, GitHub Environment `prod` z zatwierdzeniem Adama), backup bazy (dobowy, 7 dni, RPO 24 h — `infra/db-vm/README.md`).
9. ✅ Przełączenie `govai.pl` z VM na PROD (2026-11-27), organizacja **Gessel**, zmiana hasła admina platformy PROD;
   stary INT (`rg-govai-int`, `kv-govai-int`, `oidc-msi-govai`) i workflow `deploy.yml` usunięte 2026-11-29.
10. Wygaszenie VM INT po migracji.

### P2 — dokończenie multitenancy i produktu
11. Nadpisywanie/wyłączanie wymagań platformy (katalog AI Act) przez organizację (dziś tylko własne wymagania).
12. Seed demo z agentami per organizacja (dziś stałe UUID A1–A3 tylko w `govai-demo`).
13. Etap 8: `ENVIRONMENTS.md`, README, artykuł na blogu „dedykowana instancja vs multi-tenant” (dziś krytykuje
    multi-tenant — przepisać na „jak robimy to bezpiecznie: RLS”).
14. Eksport organizacji do instancji dedykowanej (obiecany na landingu) — później.
15. Limity planów / rozliczenia — świadomie poza zakresem (decyzja Adama), wrócić przy kolejnych klientach.
15a. **Klasyfikator wrażliwości zależny od organizacji** (zgłoszone 2026-12-09, O25 pilotażu Worktrips). Dziś
    `gateway/services/data_sensitivity.py` ma jeden globalny zestaw reguł „dla kontekstu kancelarii prawnej”, bez
    ustawień per organizacja/agent. U klienta biznesowego daje fałszywe `privileged`: „NDA” (l. 77), „nasz/naszego
    klienta” (l. 75), „klauzula poufności”, „tajemnica przedsiębiorstwa” — a dostawca z progiem `confidential` kończy
    wywołanie `503 no_eligible_provider` (analiza rozmów CRM Worktrips PROD 08.12). Obejście na teraz: próg dostawcy
    `worktrips-ai-prod` = `privileged` (`Documents\GOVAI\integrations\worktrips-registry\provider-sensitivity.ps1`).
    Do zrobienia: pakiety reguł per branża (kancelaria / biznes ogólny) wybierane w organizacji, z możliwością
    nadpisania listy słów i wzorców; reguły w pakiecie konfiguracji LGW (podpisany), wpływ na audyt i testy
    `gateway/tests`. Do decyzji Adama: czy „NDA” i „nasz klient” zostają `privileged` w pakiecie kancelarii.

### P3 — jakość treści
16. Tłumaczenia poza pl/en są maszynowe — przegląd native speakerów; polityka prywatności (wszystkie języki) — przegląd prawnika.
17. Katalog wymagań AI Act: ~~art. 50 ust. 4 przy oznaczaniu treści AI~~ (poprawione erratą 043, 21.12.2026); art. 26 ust. 8 („podmiot publiczny”) — pole profilu jest (055); reguły `entity_types` dla art. 26 ust. 8 i art. 27 wpisać w nowym wydaniu katalogu po odpowiedzi kancelarii.
17a. **Następny krok z memorandum kancelarii (COMP-07, formularze FRIA/DPIA):** rola „opiniujący” dla IOD (opinia bez prawa akceptacji) i status oceny „zalecana” (obok „wymagana” / „nie dotyczy”) — świadomie poza PR profilu prawnego.
17b. Uzupełnić profil prawny istniejących organizacji na PROD (Worktrips, Gessel) — dziś pusty, wymagania zależne od typu/wielkości pokażą się jako „może dotyczyć”, gdy katalog dostanie takie reguły.

## 5. Decyzje podjęte z Adamem (nie zmieniać bez konsultacji)
- Izolacja: wspólna baza + **Row Level Security** (nie schema/baza per klient).
- Subdomeny `{slug}.govai.pl`; `app.govai.pl` = logowanie uniwersalne i panel super-admina.
- Klucze LLM: platformy (domyślnie) + opcjonalnie własne organizacji (szyfrowane).
- Organizacje zakłada super-admin ręcznie (bez samodzielnej rejestracji); jedno konto = jedna organizacja.
- Bez limitów planów i rozliczeń w tej wersji.
- Dane z INT = organizacja demonstracyjna `govai-demo` (jedyna z symulatorem).
- Środowiska: lokalne / INT (`develop`) / PROD (`master`); infrastruktura Azure wzorem CRMtree.
- DNS `govai.pl` → Cloudflare (jak `crmtree.pl`).

## 6. Dostępy do nadania (Adam)
- GitHub `adapakse/GovAI`: Kacper jako collaborator (write). Repo jest publiczne.
- Azure („Azure subscription 1”, tenant `8fc0088b-…`): konto Kacpra (gość) z rolą Contributor na `rg-govai-prod`
  (po utworzeniu) i `rg-govai-int`, Key Vault Secrets Officer na `kv-govai`. Dla agenta Claude — osobny
  service principal z ograniczonymi uprawnieniami (jak `sp-claude-agent-crmtree` w CRMtree).
- Cloudflare: dostęp do strefy `govai.pl`.
- Sekrety przekazywać przez Key Vault, nigdy w czacie / repo.

## 7. Pułapki (już raz kosztowały czas)
- **Superużytkownik omija RLS** — aplikacja musi łączyć się jako `govai_app`. Migracje i backup działają jako superużytkownik
  `govai` (lokalnie i na VM danych); `app.platform=on` w `migrate.sh` zostaje dla serwerów bez superużytkownika.
- Klucze obce nie podlegają RLS → złożone FK `(tenant_id, …)` / kontrola w API.
- JSONB: bez `json.dumps()`; migracje idempotentne; zero ręcznych zmian schematu.
- Obrazy bez bind mountów — po zmianie kodu `--build`.
- Gateway buduje się z pobieraniem modeli spaCy z GitHub (wymaga sieci).
- Git Bash na Windows: `MSYS_NO_PATHCONV=1` przy ścieżkach `/…` (`az --scope`, `docker cp`).
- Lokalny Caddy ma niezaufany certyfikat — przeglądarka wymaga akceptacji; testy przez `curl -k`.
- `docker restart` nie przeładowuje `.env` — `docker compose up -d <serwis>`.
- Agent Claude w trybie auto nie zapisze sekretów, nie nada ról Azure i nie scali PR bez wyraźnego polecenia — przygotować komendę dla człowieka.
- Nowa rola Azure dla tożsamości CI działa po kilku minutach (pierwszy deploy: „No subscriptions found”).
- Pierwsze logowanie po deployu z nową wersją auth — stare tokeny bez `tenant_id` są odrzucane (to zamierzone).

## 8. Przydatne komendy
```sh
# lokalny stos (bez Ollamy)
docker compose up -d postgres redis && MSYS_NO_PATHCONV=1 sh infra/scripts/migrate.sh
docker compose up -d --build --no-deps api gateway frontend caddy
# testy
node scripts/i18n-check.mjs
(cd frontend && npx tsc --noEmit -p tsconfig.json)
sh tests/isolation/run.sh
# deploy INT/PROD — automatycznie po push do develop/master; ręcznie np. same obrazy:
gh workflow run deploy-aca-int.yml -R adapakse/GovAI --ref develop -f build_only=true
# Azure — zawsze z jawną subskrypcją
az containerapp list --subscription 5e23c5f2-d269-41d3-b558-7d65dad68f1e -g rg-govai -o table   # GovAI (AZURE_CONFIG_DIR=C:/Users/apt/.azure-govai)
```
