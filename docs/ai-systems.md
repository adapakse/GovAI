# Systemy AI i paszport (migracja 032)

Krok 1b przebudowy (plan z 18.12.2026). **System AI** to jedno zastosowanie AI w jednym procesie biznesowym,
z jednym właścicielem, jedną klasyfikacją i (w kroku 1d) jednym cyklem życia — to, co organizacja zgłasza
regulatorowi i co rada widzi w pakiecie. **Agent** pozostaje tożsamością techniczną w bramce (klucze API,
reguły funkcji, modele, profil PII, budżet). Relacja: system 1 : N agentów; agent należy do dokładnie
jednego systemu; system może nie mieć agenta (np. Copilot kupiony jako usługa).

## Model

| Tabela / kolumna | Znaczenie |
|---|---|
| `ai_systems` | paszport: nazwa, opis, proces biznesowy, właściciel (`owner_user_id`, dane kontaktowe), jednostka (`org_unit_id`), `jurisdictions` (pusta = `tenants.jurisdictions`), `ai_act_role` (provider / deployer / both), `high_risk_basis` (annex_i / annex_iii / none), `interacts_with_persons`, `generates_content`, `autonomy` (assist / recommend / act), `placed_on_market_at`, `status`, `passport_version` |
| `agents.ai_system_id` | komponent systemu (złożony FK `(tenant_id, ai_system_id)`) |
| `ai_system_versions` | migawka paszportu po każdej zmianie (`snapshot` JSONB z `ai_system_snapshot()`, `changed_fields`, `note` = `material` dla pól istotnych) |
| `tenants.jurisdictions` | domyślne jurysdykcje organizacji (`{EU}`) |

Pola istotne (`MATERIAL_FIELDS` w `api/repositories/ai_systems_repository.py`): jurysdykcje, rola AI Act,
podstawa wysokiego ryzyka, interakcja z osobami, generowanie treści, autonomia, data wprowadzenia. Ich zmiana
w kroku 1d uruchamia ponowną ocenę w cyklu życia, a w kroku 1h wchodzi do przemapowania po zmianie prawa.

## Zgodność wsteczna

Trigger `agents_ensure_system` tworzy system 1:1 dla każdego agenta wstawionego bez `ai_system_id` (API, seedy
demo, testy); backfill w migracji zrobił to dla istniejących agentów. Ekran „Agenci” i wszystkie API agentów
działają bez zmian. Pokrycie monitoringiem liczy API z komponentów:

| Pokrycie | Warunek |
|---|---|
| `unmanaged` | brak agenta |
| `known` | agenci są, żaden nie jest aktywny |
| `monitored` | aktywny agent przechodzi przez bramkę |
| `controlled` | aktywny agent z `pii_mode` mask/block albo profilem PII |

## API

| Metoda | Ścieżka | Uprawnienie |
|---|---|---|
| GET | `/ai-systems?status=&coverage=` | zalogowany |
| POST | `/ai-systems` | `agents.register` |
| GET | `/ai-systems/{id}` (paszport + `agents` + `versions`) | zalogowany |
| PATCH | `/ai-systems/{id}` (każda zmiana = nowa wersja) | `agents.registry_edit` |
| POST | `/ai-systems/{id}/agents` `{agent_id}` (przeniesienie agenta; oba systemy dostają wersję) | `agents.registry_edit` |
| DELETE | `/ai-systems/{id}` (tylko bez komponentów) | `agents.registry_edit` |

Panel: `/systems` (inwentarz) i `/systems/{id}` (paszport, komponenty z przenoszeniem, historia wersji).

## Źródła prawa (migracja 033)

`legal_sources` to katalog platformy ze wskazaniem, skąd pobierać kolejne wersje aktów (EUR-Lex CELEX, LEX,
komunikaty MC, Omnibus 2026/1744) i jak (`fetch_method`: dziś `manual`). Wydania katalogu wymagań (krok 1h) będą
wskazywać te źródła; `authoritative = false` oznacza opracowanie zewnętrzne do potwierdzenia w źródle urzędowym.

## Cykl życia z akceptacjami (migracja 034, krok 1d)

Etapy systemu (`ai_systems.lifecycle_stage`): `proposed` → `assessment` → `pilot` → `production`, plus `rejected` i `retired`.
Nowy system z panelu startuje jako `proposed`; system tworzony triggerem z agenta dostaje `production` (organizacja bez
egzekwowania) albo `proposed` (z egzekwowaniem). Systemy istniejące w chwili migracji są w `production` z notatką
`legacy_unapproved` — panel pokazuje je do przeglądu.

**Ustawienia organizacji** (`tenants.lifecycle_enforced`, `tenants.allow_self_approval`; API `GET/PATCH /ai-systems/lifecycle/settings`,
uprawnienie `settings.edit`): domyślnie etapy są tylko śledzone. Po włączeniu egzekwowania bramka hostowana i LGW odrzucają
ruch agentów systemu, który nie jest w `pilot`/`production` (403 `agent_not_approved`, powód `not_approved`), a w etapie
`pilot` przyjmują wyłącznie klucze API oznaczone `pilot = true` (powód `pilot_key_required`). `allow_self_approval` wyłącza
regułę maker–checker (tylko demo/testy).

**Szablony bramek** (`approval_templates`, para ryzyko × etap docelowy, seed z profilu organizacji przy tworzeniu tenanta):
- profil `law_firm`: każdy etap — jedna bramka `technical` (`lifecycle.approve_technical`); ryzyko niedopuszczalne zablokowane;
- profil `bank`: pilot — `classification` (+ `technical`, przy wysokim ryzyku także `risk`), produkcja — dodatkowo
  `production` (`lifecycle.approve_production`: Komitet Ryzyka / CEO).
Edycja: `PUT /ai-systems/lifecycle/templates/{risk}/{stage}` (`settings.edit`).

**Wniosek** (`approval_requests`, `POST /ai-systems/{id}/lifecycle/requests`, `lifecycle.submit`) zamraża wersję paszportu,
poziom ryzyka i migawkę bramek. Pusty szablon = zatwierdzenie natychmiastowe. Decyzje (`approval_decisions`, tylko INSERT/SELECT):
`approve` / `reject` / `return` / `reservation`; odrzucenie i zwrot wymagają komentarza; wnioskodawca i właściciel systemu nie
zatwierdzają własnego wniosku. Wszystkie bramki zatwierdzone → zmiana etapu i wersja paszportu z notatką `lifecycle:<etap>`.
Istotna zmiana paszportu (`MATERIAL_FIELDS`) w organizacji z egzekwowaniem cofa system z pilota/produkcji do `assessment`
i wycofuje oczekujący wniosek. Panel: `/approvals` (wnioski do decyzji) i sekcja „Cykl życia” w paszporcie.

Znana luka do czasu aktualizacji LGW: starszy Local Gateway dostaje w pakiecie systemy niezatwierdzone jako `suspended`
(`status_source: lifecycle`), ale etap `pilot` przepuszcza każdym kluczem — nowa wersja LGW egzekwuje klucz pilotażowy sama.

## Ocena i dowody (migracja 037, krok 1f)

Jednostką oceny jest system AI; wymagania wynikają z jego poziomu ryzyka (max z komponentów) i katalogu
`ai_act_requirements` (platforma + własne organizacji). Paszport pokazuje cztery sekcje:

**Obowiązki w trzech kolumnach** (`system_obligations`): deklaracja właściciela (`yes` / `partial` / `no` / `na`,
`agents.registry_edit`), walidacja compliance (`pending` / `validated` / `rejected`, `compliance.validate`; odrzucenie
wymaga uzasadnienia; walidujący ≠ autor deklaracji, chyba że organizacja ma `allow_self_approval`) i dowody
(liczba aktualnych / zaakceptowanych). Zmiana deklaracji cofa walidację do `pending`. Gdy system nie ma własnej
deklaracji, API pokazuje tylko do odczytu samo-deklarację komponentów sprzed 037 (`agents.compliance_decl`, źródło `agent`).
Luką jest wymaganie bez deklaracji albo zadeklarowane `no` / `partial`.

**Biblioteka dowodów** (`evidence`, `evidence_requirements`): plik (multipart, `evidence.manage`) z tytułem, rodzajem
(dokument, wynik testu, polityka, certyfikat, ocena DPIA/FRIA, inne), opisem, datą ważności i mapowaniem na wiele wymagań.
Nowa wersja (`supersedes_id`) przejmuje mapowania i oznacza poprzednią jako `superseded`; dowody nie są kasowane
(`withdraw` → `withdrawn`), rola aplikacji nie ma `DELETE` na tabeli. Recenzja (`compliance.validate`, recenzent ≠ autor):
`accepted` / `rejected`. Limit `evidence.max_file_mb` (domyślnie 20 MB) i biała lista typów (dokumenty, arkusze, obrazy,
tekst, archiwa). Magazyn plików (`services/evidence_storage.py`, `EVIDENCE_STORAGE`): `db` — treść w kolumnie
`evidence.content` (lokalny dev); `blob` — Azure Blob Storage w Polsce Środkowej (`infra/aca/evidence-storage.sh`:
konto Standard_ZRS tylko HTTPS/TLS 1.2, bez klucza współdzielonego, soft delete 30 dni, wersjonowanie; API uwierzytelnia
się tożsamością zarządzaną z rolą Storage Blob Data Contributor). Nazwa blobu `{tenant_id}/{evidence_id}/{sha256}`,
bez nadpisywania; wiersz trzyma `storage` + `storage_ref`, więc stare dowody z bazy i nowe z Bloba współistnieją. Pobranie: `GET /ai-systems/{id}/evidence/{eid}/download`.

**Działania naprawcze** (`remediation_actions`, `remediation.manage`): tytuł, ważność, źródło (`manual` / `gap` /
`validation` / `risk` / `incident`), wymaganie albo ryzyko, właściciel, termin; stany `open → in_progress → done | cancelled`,
zamknięcie wymaga uzasadnienia; `overdue` liczone z terminu. Lista organizacji: `GET /assessment/actions?open=true`.

**Rejestr ryzyk** (`risks`, `risk.assess`): kategoria, prawdopodobieństwo × wpływ (1–5, `score` liczony w bazie),
postępowanie (`mitigate` / `accept` / `transfer` / `avoid`), właściciel, data przeglądu; stany `open → mitigating →
accepted | closed`. Akceptacja ryzyka (status `accepted` albo postępowanie `accept`) wymaga `risk.accept`
(zarząd / Komitet Ryzyka) i uzasadnienia. Lista organizacji: `GET /assessment/risks?open=true`.

Uprawnienia z katalogu 031 dopisane do szablonów kancelarii (partner: wszystkie; compliance_officer: walidacja,
dowody, działania, ryzyka; it_admin i associate: dowody i działania). Wszystkie tabele z RLS i złożonym FK do
`ai_systems(tenant_id, id)`; test `tests/isolation/test_assessment.py`.

## Co dalej

- Rejestracja agenta: formularz zgłoszenia systemu (CORE-02) zamiast tworzenia systemu 1:1 z agenta.
- Scalanie agentów pod jednym systemem w UI ekranu „Agenci” (dziś przez paszport systemu docelowego).
- Widoki ról i pakiety (krok 1g), zakładka Value; powiadomienia e-mail o wnioskach i terminach działań (etap 2); magazyn dowodów w Azure Blob (storage = blob).
