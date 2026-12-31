# Model uprawnień (migracja 031)

Fundament przebudowy pod klientów bankowych (plan z 18.12.2026, krok 1a). Kontrole w API sprawdzają
**uprawnienia**, a nie role: role są konfigurowalne per organizacja, kontrola w kodzie zostaje stała.

## Pojęcia

| Obiekt | Tabela | Zakres |
|---|---|---|
| Uprawnienie | `permissions` (kod `area.action`, np. `agents.register`) | platforma — katalog wspólny |
| Rola | `roles` (`code`, `name`, `is_system`, `template`) | organizacja (RLS) |
| Uprawnienia roli | `role_permissions` | organizacja |
| Jednostka organizacyjna | `org_units` (drzewo) | organizacja |
| Przypisanie roli | `user_roles` (`user_id`, `role_id`, `org_unit_id` NULL = cała organizacja, `valid_from`/`valid_to`) | organizacja |
| Profil organizacji | `tenants.profile`: `law_firm` (domyślny), `bank`, `enterprise` | — |

Użytkownik może mieć **wiele ról**; jego uprawnienia to suma uprawnień ról aktywnych w danej chwili
(`user_permissions(uuid)` pomija przypisania poza zakresem dat — delegacje i zastępstwa wygasają same).

## Szablony ról

`role_template_permissions(profile)` zwraca role systemowe profilu; `seed_tenant_roles(tenant, profile)` tworzy
je w organizacji (trigger przy `INSERT`/zmianie profilu w `tenants`, idempotentnie). **Każda** organizacja dostaje
role `law_firm` — kody równe wartościom enum `user_role` (`partner`, `it_admin`, `compliance_officer`,
`associate`, `reviewer`) z uprawnieniami równymi kontrolom `require_role` sprzed migracji. Profil `bank` dokłada:
`business_owner`, `cto`, `compliance`, `cro`, `ceo`, `risk_committee`, `board`, `internal_audit`, `org_admin`,
`reviewer_bank`. Uprawnienia oznaczone w katalogu `reserved = true` (cykl życia, ocena, rada) są już przypisane
rolom bankowym, ale żaden endpoint ich jeszcze nie sprawdza — wejdą z kolejnymi krokami planu.

## Zgodność wsteczna

Kolumna `users.role` zostaje. Trigger `users_sync_legacy_role` utrzymuje w `user_roles` przypisanie roli
systemowej o kodzie równym `users.role` (przy zmianie roli stare przypisanie `law_firm` bez zakresu jest zastępowane,
role dodatkowe zostają). Konta tworzone przez API, seedy i testy dostają więc te same uprawnienia co przed migracją
bez zmian w kodzie wywołującym. Panel nadal podejmuje decyzje po `user.role`; `/auth/me` zwraca dodatkowo
`permissions` (lista kodów), na którą panel przejdzie w kolejnym kroku.

## Użycie w API

```python
from dependencies.auth import require_permission
from services import permissions

@router.post("/users")
async def create_user(user: CurrentUser = Depends(require_permission(permissions.USERS_MANAGE))): ...

# kontrola warunkowa w treści endpointu
if not user.has_permission(permissions.USERS_MANAGE_ADMINS): raise HTTPException(403, ...)
```

`require_permission(a, b)` przepuszcza, gdy użytkownik ma **którekolwiek** z podanych uprawnień. Komunikat 403:
`auth.errors.permission_forbidden` (11 języków). `require_role` zostało w `dependencies/auth.py` dla zgodności,
routery już z niego nie korzystają.

## Mapa kontroli

| Uprawnienie | Endpointy |
|---|---|
| `agents.register` / `agents.registry_edit` | `POST /agents`, `PATCH /agents/{id}/registry` |
| `agents.gateway_settings` | pola bramki w `PATCH /agents/{id}/registry` (modele, PII, reguły funkcji, tryb budżetu) |
| `agents.status` / `agents.transfer` / `agents.delete` | `PATCH /agents/{id}/status`, `POST /agents/{id}/transfer`, `DELETE /agents/{id}` |
| `oversight.decide` | decyzje w `/oversight` |
| `audit.read` | `/audit/*` |
| `users.read` / `users.manage` / `users.manage_admins` | `GET /auth/users`; tworzenie, edycja, reset hasła; konta `partner` |
| `api_keys.manage`, `gateways.manage`, `providers.manage`, `policies.manage` | odpowiednie routery |
| `requirements.manage` / `requirements.delete` | własne wymagania AI Act |
| `settings.edit` | `PUT /settings/*` |
| `demo.manage` | seedy i reset danych demo |

## Co dalej (plan)

- Przełącznik aktywnej roli w sesji (wiele ról na użytkownika, testowanie maker–checker jedną osobą) — token
  z `active_role_id`, API sprawdza uprawnienia aktywnej roli; zakaz samoakceptacji po tożsamości użytkownika.
- Ekran „Role i rozdział obowiązków” (CORE-08): role własne, konflikty par ról, przegląd przypisań.
- Mapowanie grup IdP → role przy SSO (faza 2).
- Usunięcie kolumny `users.role` po przejściu panelu na `permissions`.

## Logowanie jednokrotne (048)

`sso.manage` — konfiguracja dostawcy SSO organizacji, domen e-mail, kont awaryjnych i odczyt dziennika logowań
(`/sso/*`). W szablonach: `partner`, `it_admin` (kancelaria), `cto`, `org_admin` (bank). MFA własnego konta
(`/auth/mfa/*`) nie wymaga uprawnień; wymuszenie MFA dla organizacji to ustawienie `security.require_mfa`
(zmiana: `settings.edit`). Szczegóły: `docs/sso-mfa.md`.

## Uprawnienia narzędzi (050)

`tools.manage` — składanie wniosków o zmianę polityki narzędzi agenta i trybu (off / monitor / enforce);
`tools.approve` — akceptacja i odrzucanie wniosków (zawsze przez osobę inną niż autor, poza organizacją demo
z dopuszczoną samoakceptacją). Szablony: partner kancelarii i administrator IT — oba; compliance officer — `tools.approve`;
bank: CTO — oba, CRO — `tools.approve`. Szczegóły: `docs/tool-permissions.md`.

Tożsamości agentów (051) nie dodają uprawnień: poświadczenia (rotacja, zawieszenie, unieważnienie, certyfikaty,
tożsamości obciążeń) — `api_keys.manage`; wnioski o rozszerzenie dostępu (aktywacja klucza agenta produkcyjnego,
nowe modele, łagodniejszy tryb PII) zatwierdza `tools.approve` (osoba inna niż autor). Szczegóły: `docs/agent-identities.md`.

## Wartość biznesowa (054)

`value.manage` — przypadek wartości systemu AI (korzyści, koszty, wersje), wyniki kwartałów, jednostki
organizacyjne; `value.validate` — walidacja przypadków i kwartałów przez Finanse (zawsze osoba inna niż składający,
poza organizacją demo z dopuszczoną samoakceptacją). Szablony: partner kancelarii — oba; bank: właściciel biznesowy —
`value.manage`, nowa rola **Finanse / kontroling** (`finance`) — `value.validate`, `audit.read`, `threads.post`.
Odczyt portfela mają też `decisions.record`, `risk.accept`, `risk.assess`, `internal_audit.read`.
Szczegóły: `docs/business-value.md`.

## Integracje (053)

`integrations.manage` — webhooki zdarzeń (odbiorcy, sekrety podpisu, historia dostarczeń, ponowienia) i konektor
Microsoft Sentinel (`/integrations/*`); dostaje też powiadomienie o automatycznym wyłączeniu odbiorcy. Szablony:
partner i administrator IT (kancelaria), CTO / IT / CISO (bank). Ustawienie `integrations.allow_private_targets`
(adresy prywatne i HTTP — tylko instancje dedykowane) zmienia wyłącznie super-admin. Szczegóły: `docs/integrations.md`.
