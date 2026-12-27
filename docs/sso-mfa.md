# Logowanie jednokrotne (SSO) i MFA — etap 2d (migracja 048)

Decyzje Adama z 22.12.2026: ogólne OIDC z gotowym ustawieniem dla Microsoft Entra ID; konfiguracja per organizacja,
domeny e-mail organizacji kierują logowanie do jej dostawcy; TOTP (aplikacja uwierzytelniająca) dla kont logujących
się hasłem — obowiązkowy dla super-admina, organizacja może go wymusić dla swoich kont.

## Model

| Obiekt | Gdzie | Uwagi |
|---|---|---|
| Dostawca SSO organizacji | `tenant_sso` (RLS) | jeden na organizację; `provider_kind` = `entra` \| `oidc`; sekret klienta zaszyfrowany (`secret_box`, AES-GCM kluczem `PROVIDER_KEYS_SECRET`), API go nigdy nie zwraca (`has_client_secret`) |
| Domeny e-mail | `tenant_sso_domains` (RLS) | domena globalnie unikalna (indeks unikalny ponad RLS; `sso_domain_taken()` mówi organizacji tylko „zajęta”); weryfikacja rekordem TXT albo ręcznie przez super-admina |
| MFA konta | `users.mfa_enabled`, `mfa_totp_secret_encrypted`, `mfa_last_step`, `mfa_enrolled_at` | sekret zaszyfrowany jak klucze dostawców; `mfa_last_step` blokuje ponowne użycie kodu |
| Kody zapasowe | `user_recovery_codes` (RLS) | 10 jednorazowych kodów, w bazie tylko bcrypt |
| Konto awaryjne | `users.sso_exempt` | loguje się hasłem także przy wymuszonym SSO |
| Sposób logowania sesji | `refresh_tokens.amr`, claim `amr` w access tokenie | `pwd` \| `mfa` \| `sso`; tokeny sprzed 048 = `pwd` |
| Dziennik logowań | `auth_events` (RLS) | hasło, MFA, kod zapasowy, SSO, włączenie/wyłączenie/reset MFA — wynik i powód, bez tokenów |

Uprawnienie `sso.manage` (konfiguracja SSO organizacji): w szablonach `partner`, `it_admin`, `cto`, `org_admin`.

## Przepływ SSO (OIDC, authorization code + PKCE)

1. Panel: e-mail → `POST /auth/sso/discover` — czy domena (zweryfikowana, SSO włączone, organizacja aktywna) ma
   dostawcę. Odpowiedź nie mówi, czy konto istnieje. Na subdomenie organizacji brane są pod uwagę tylko jej domeny.
2. Panel losuje `bind_secret` (sessionStorage karty) i przechodzi na
   `GET /api/auth/sso/{slug}/start?bind=sha256(bind_secret)&return=<origin panelu>`. API zapisuje w Redis (10 min)
   `state`, `nonce`, `code_verifier` i przekierowuje do `authorization_endpoint` dostawcy (S256).
3. Dostawca → `GET /api/auth/sso/callback`: wymiana kodu (z `code_verifier` i sekretem klienta), weryfikacja
   `id_token`: podpis kluczem z JWKS (bufor 10 min, odświeżenie przy nieznanym `kid`), `iss`, `aud`, `exp`
   (tolerancja 60 s), `nonce`, dla Entra `tid` = skonfigurowany katalog. E-mail (Entra: `email` →
   `preferred_username` → `upn`) musi należeć do domeny organizacji; konto musi istnieć i być aktywne albo — przy
   włączonym zakładaniu kont (JIT) i **zweryfikowanej** domenie — powstaje z rolą domyślną (albo z ról zmapowanych
   z grup dostawcy: `groups_claim` + `group_role_map`; mapa działa przy zakładaniu konta). Wynik: przekierowanie na
   `<origin>/login?sso_code=…` (kod jednorazowy, 2 min) albo `?sso_error=<kod>`.
4. Panel: `POST /auth/sso/exchange {code, bind_secret}` → ta sama sesja co po haśle, `amr = sso`.

Wiązanie z kartą przez `bind` zamiast ciasteczka: adres powrotu od dostawcy jest jeden (zarejestrowany w Entra), a
panel organizacji działa na swojej subdomenie. Adres powrotu do panelu (`return`) musi być w `ALLOWED_ORIGINS`,
`PANEL_BASE_URL` albo `https://<subdomena>.<TENANT_BASE_DOMAINS>` — bez otwartego przekierowania.

**Wymuszenie SSO** (`enforce`): logowanie hasłem kont z domen organizacji kończy się 403 `X-GovAI-Error: sso_required`
(wyjątek: konta `sso_exempt`). Włączenie wymaga zweryfikowanej domeny i co najmniej jednego aktywnego konta awaryjnego;
ostatniego konta awaryjnego nie da się zdjąć, póki wymuszenie jest włączone. Konta spoza domen organizacji (np. konsultanci
z innym adresem) logują się jak dotąd.

**Odporność:** dostawca niedostępny → `sso_error=provider_unreachable`, konta awaryjne logują się hasłem.

## Konfiguracja Microsoft Entra ID (krok po kroku)

1. Entra admin center → *App registrations* → *New registration*: nazwa „GOVai”, *Accounts in this organizational
   directory only*.
2. *Redirect URI* (platforma **Web**): adres z panelu GOVai → *Logowanie SSO* → „Adres przekierowania”, czyli
   `{SSO_REDIRECT_BASE albo PANEL_BASE_URL}/api/auth/sso/callback`, np. `https://app.govai.pl/api/auth/sso/callback`.
3. *Certificates & secrets* → *New client secret* — wartość wklej w GOVai jako „Sekret klienta” (zapisywany
   zaszyfrowany; ustaw przypomnienie o rotacji przed wygaśnięciem).
4. *API permissions*: Microsoft Graph → delegowane `openid`, `email`, `profile` (domyślnie) → *Grant admin consent*.
5. Opcjonalnie grupy: *Token configuration* → *Add groups claim* (Security groups, identyfikatory). W GOVai:
   „Atrybut grup” = `groups` i mapa identyfikator grupy → kod roli (API `group_role_map`).
6. W GOVai: rodzaj „Microsoft Entra ID”, *Directory (tenant) ID*, *Application (client) ID*, sekret → „Testuj
   połączenie” (discovery + JWKS) → dodaj domeny e-mail → rekord TXT → „Sprawdź rekord” → włącz SSO.

**Google Workspace / Okta / inny OIDC:** rodzaj „Inny dostawca OIDC”, adres wystawcy (`https://accounts.google.com`,
`https://<firma>.okta.com`), client ID i sekret aplikacji typu *Web* z tym samym adresem przekierowania.

**Weryfikacja domeny:** rekord TXT `_govai-verification.<domena>` o wartości `govai-verification=<token>` (panel
pokazuje dokładne wartości; sprawdzenie przez DNS z API). Gdy klient nie może dodać rekordu, super-admin potwierdza
domenę ręcznie (`POST /platform/tenants/{id}/sso/domains/{d}/verify`, wpis w `platform_audit_log`).

## MFA (TOTP)

- RFC 6238 (HMAC-SHA1, 6 cyfr, 30 s), implementacja na bibliotece standardowej (`services/totp.py`) — bez nowej
  zależności w ścieżce logowania. Okno ±1 krok; kod z kroku nie późniejszego niż ostatnio użyty jest odrzucany.
- Konfiguracja na stronie *Bezpieczeństwo konta*: `POST /auth/mfa/enroll` (sekret + `otpauth://`, panel rysuje kod QR
  biblioteką `qrcode`) → `POST /auth/mfa/verify` (pierwszy kod włącza MFA, zwraca 10 kodów zapasowych — pokazywane
  raz) → `POST /auth/mfa/recovery-codes` (nowy komplet, wymaga kodu) → `POST /auth/mfa/disable` (hasło + kod;
  niedostępne, gdy MFA jest wymagane).
- Logowanie dwuetapowe: `POST /auth/login` przy włączonym MFA zwraca `{mfa_required, mfa_token}` (token pośredni
  5 min, typ `mfa_pending`, nie działa jako sesja) → `POST /auth/login/mfa {mfa_token, code | recovery_code}`.
  Limit: 5 nieudanych prób na 15 min na konto (Redis) → 429.
- **Wymaganie:** super-admin zawsze; inne konta, gdy organizacja włączy ustawienie `security.require_mfa`. Sesja SSO
  (`amr = sso`) nie podlega wymaganiu — MFA egzekwuje dostawca tożsamości. Konto z wymaganiem i bez MFA po
  zalogowaniu hasłem ma sesję ograniczoną do konfiguracji MFA (403 `X-GovAI-Error: mfa_setup_required` poza
  `/auth/me`, `/auth/mfa/enroll|verify`, wylogowaniem, językiem i motywem); po potwierdzeniu pierwszego kodu
  ograniczenie znika bez ponownego logowania.
- **Reset przez super-admina** (zgubiony telefon i kody): `POST /platform/tenants/{id}/users/{user_id}/mfa/reset` —
  sekret i kody usunięte, sesje unieważnione, wpis w `platform_audit_log` i `auth_events`.
- Klucze API i pakiety Local Gateway — bez zmian (MFA dotyczy logowania do panelu).

## Co zrobić po wdrożeniu

1. **Super-admin przy następnym logowaniu hasłem musi skonfigurować MFA** (telefon z aplikacją uwierzytelniającą pod
   ręką). Do tego czasu panel pokazuje tylko stronę *Bezpieczeństwo konta*. Zapisz kody zapasowe poza GOVai.
2. Nowego sekretu w Key Vault **nie trzeba**: stan logowania SSO jest w Redis, sekret klienta OIDC szyfruje istniejący
   `PROVIDER_KEYS_SECRET`.
3. Ustaw `SSO_REDIRECT_BASE` (albo `PANEL_BASE_URL`) w `govai-api<sfx>` na publiczny adres panelu, np.
   `https://app.govai.pl` (PROD), `https://int.govai.pl` (INT) — bez tego panel SSO pokazuje „nie skonfigurowano”.
   `SSO_ALLOW_HTTP` zostaje `0` (http tylko dla podstawionego dostawcy w testach).

## Testy

`tests/isolation/test_sso_mfa.py` — podstawiony dostawca OIDC (serwer HTTP w kontenerze testów: discovery, JWKS,
endpoint tokenu z weryfikacją PKCE i sekretu klienta; klucz RSA generowany w teście): konfiguracja i izolacja, sekret
nigdy w odpowiedzi, preset Entra, discover, pełny przepływ i jednorazowy kod wymiany, odrzucenie złego `nonce`/`aud`/`iss`/
podpisu/wygasłego tokenu, domena spoza organizacji, brak konta i JIT, wymuszenie z kontem awaryjnym; MFA: konfiguracja,
logowanie dwuetapowe, ponowne użycie kodu, kody zapasowe, limit prób, `security.require_mfa`, super-admin i reset.
Fixture `super_org` przechodzi pełną konfigurację MFA (super-admin bez MFA ma sesję ograniczoną).
