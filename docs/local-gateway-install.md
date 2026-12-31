# Local Gateway — instalacja i obsługa (`govai-lgw`)

Instrukcja dla administratora po stronie klienta: od zera do pierwszego wywołania w ~15 minut.
Architektura i decyzje: `local-gateway-design.md`; plan prac: `local-gateway-plan.md`.
Gotowe paczki wdrożeniowe (compose z systemd, Helm) — etap E3.6; poniżej minimalny, ręczny wariant.

## Co dostaje klient

- Publiczny, podpisany obraz bramki (ten sam co bramka hostowana) uruchomiony z `GOVAI_MODE=lgw`.
- Bramka **nie łączy się z bazą ani Redisem GovAI**. Potrzebuje: wolumenu danych (`/var/lib/govai`),
  wychodzącego HTTPS do platformy (`app.govai.pl`) i do dostawców modeli klienta.
- Do platformy trafiają wyłącznie metadane audytu (lista pól: `gateway/lgw/outbox.py`). Treść zapytań
  i odpowiedzi nie opuszcza sieci klienta.

## 1. Bramka w panelu (administrator organizacji, 2 min)

Panel → **Bramki** → *Dodaj bramkę* (nazwa, środowisko). Panel pokazuje **jednorazowy token rejestracji**
(ważny krótko, widoczny raz). Przekaż go administratorowi infrastruktury kanałem zaufanym.

## 2. Uruchomienie kontenera (5 min)

Gotowe paczki (E3.6): `deploy/lgw/compose/` (VM: `install.sh` → `/opt/govai-lgw`, systemd, kopia zapasowa,
osobny dysk na stan) i `deploy/lgw/helm/govai-lgw/` (Kubernetes: StatefulSet, NetworkPolicy „zabroń domyślnie”,
Pod Security *restricted*, workload identity) — opis w `deploy/lgw/README.md`. Wydanie = tag `lgw-vX.Y.Z` → obraz
w GHCR podpisany cosign + wykres i paczka compose w wydaniu GitHub. Poniżej minimalny, ręczny wariant:

```yaml
services:
  lgw:
    image: ghcr.io/adapakse/govai-gateway:<wersja>
    restart: always
    environment:
      GOVAI_MODE: lgw
      GOVAI_LGW_PLATFORM_URL: https://app.govai.pl/api
      # poświadczenia dostawców — WYŁĄCZNIE lokalnie (nigdy w platformie), nazwy: govai-lgw status
      GOVAI_LGW_PROVIDER_KEY_AZURE: ${AZURE_OPENAI_KEY}
      # albo tożsamość zarządzana Azure (E3.5): GOVAI_LGW_AZURE_MANAGED_IDENTITY: "1"
    volumes:
      - govai-lgw-data:/var/lib/govai
      - ./allowed-providers.txt:/etc/govai/allowed-providers.txt:ro   # opcjonalnie, patrz §5
    ports:
      - "127.0.0.1:8001:8001"   # aplikacje klienta → bramka; wystaw dalej przez własny reverse proxy/TLS
volumes:
  govai-lgw-data:
```

```sh
docker compose up -d
docker compose logs lgw | tail -3      # „Local Gateway niezarejestrowana — … govai-lgw enroll <token>”
```

Kontener działa jako użytkownik `appuser` (uid 10001), nie root. Wolumen nazwany (jak wyżej) dostaje
właściwe uprawnienia automatycznie; przy bind-mouncie katalogu z hosta: `chown 10001:10001 <katalog> && chmod 700 <katalog>`.

## 3. Rejestracja (1 min)

```sh
docker compose exec lgw govai-lgw enroll <token> --deployment vm-compose
```

CLI generuje parę kluczy bramki (zostaje na wolumenie, uprawnienia 0600), rejestruje klucze publiczne
w platformie, **przypina klucz publiczny platformy** (od tej chwili tylko nim weryfikuje pakiety) i pobiera
pierwszy pakiet konfiguracji. Działający serwer podchwytuje rejestrację w kilka sekund — bez restartu.

```sh
docker compose exec lgw govai-lgw status
```

Oczekiwane: tożsamość zarejestrowana, klucz platformy przypięty, pakiet obecny, każdy dostawca
z poświadczeniem (`env:GOVAI_LGW_PROVIDER_KEY_…` lub `managed-identity`). Dostawca **bez** poświadczenia
jest pomijany przy wyborze modelu — `status` pokazuje oczekiwaną nazwę zmiennej.

## 4. Pierwsze wywołanie (2 min)

Klucz API agenta tworzy się w panelu jak dla bramki hostowanej; trafia do bramki w pakiecie (jako skrót).

```sh
curl -s http://127.0.0.1:8001/v1/chat/completions \
  -H "Authorization: Bearer gai_…" -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Test"}],"max_tokens":20}'
```

Zdarzenie audytu pojawia się w panelu (Dziennik audytu, z oznaczeniem bramki) w ciągu kilkunastu sekund.
`GET /health` bramki: `bundle`, `outbox`, `pii_scanner`, `policy_engine`.

## 4a. Jedna bramka na środowisko — aplikacje z wielu klastrów i VM

Bramka obsługuje **cały ruch AI organizacji w danym środowisku** (CRM, usługi backendowe, asystenci…), niezależnie od
tego, gdzie te aplikacje działają. Warunkiem jest tylko osiągalność bramki w sieci klienta:

- **Kubernetes**: Service typu wewnętrzny LoadBalancer (`service.type: LoadBalancer`,
  `service.annotations.service.beta.kubernetes.io/azure-load-balancer-internal: "true"`,
  `service.loadBalancerSourceRanges` = sieci aplikacji) albo wewnętrzny ingress z certyfikatem klienta
  (`ingress.*`) + **prywatny DNS**, np. `govai-lgw.prod.firma.internal`. Aplikacje w tym samym klastrze mogą używać
  adresu Service (`http://<release>.<namespace>.svc:8001/v1`), pozostałe — adresu wewnętrznego.
- **VM (compose)**: `GOVAI_LGW_BIND=0.0.0.0` + zapora wpuszczająca 8001 tylko z sieci aplikacji, przed bramką reverse
  proxy z TLS klienta.
- Ten sam adres służy recenzentom nadzoru (strona treści, §10) — ustaw go w panelu jako adres podglądu treści.

Granice: **jedna bramka = jedna organizacja w jednej platformie** (środowisko testowe → INT, produkcja → PROD), więc
osobne bramki są potrzebne per środowisko, nie per klaster. `replicaCount > 1` = kilka tożsamości bramki za jednym
adresem (każda replika rejestruje się osobno, wspólny profil).

## 5. Zmienne i pliki

| Zmienna (`GOVAI_LGW_…`) | Domyślnie | Znaczenie |
|---|---|---|
| `PLATFORM_URL` | `https://app.govai.pl/api` | adres platformy (tylko wychodzące) |
| `DATA_DIR` | `/var/lib/govai` | tożsamość, pakiet (+ poprzedni), outbox, kwarantanna, sprawy nadzoru |
| `PROVIDER_KEY_<ID>` / `PROVIDER_KEY_<TYP>` | — | klucz dostawcy z pakietu (`<ID>` = pierwsze 8 znaków id bez myślników, wielkimi — `govai-lgw status` podaje dokładną nazwę; `<TYP>` np. `AZURE`, `OPENAI`, `ANTHROPIC`) |
| `AZURE_ENDPOINT` | — | endpoint Azure OpenAI dla dostawców typu azure **bez** `base_url` w panelu (np. dostawca platformy w organizacji demo); dostawca azure bez endpointu jest pomijany |
| `AZURE_MANAGED_IDENTITY` | — | `1` = dostawcy Azure OpenAI **bez klucza**, tokenem Entra ID (`DefaultAzureCredential`: tożsamość zarządzana VM, workload identity AKS, zmienne `AZURE_CLIENT_ID`/`AZURE_TENANT_ID`/`AZURE_FEDERATED_TOKEN_FILE`). Tożsamość potrzebuje roli **Cognitive Services OpenAI User** na zasobie Azure OpenAI; dostawca w panelu musi mieć endpoint (`base_url`). Podany klucz `PROVIDER_KEY_…` ma pierwszeństwo |
| `STALE_BEHAVIOUR` | `continue` | po przekroczeniu `max_stale_days` z pakietu: `continue` (dalej na ostatnim pakiecie) albo `reject` |
| `ALLOWED_PROVIDERS_FILE` | `/etc/govai/allowed-providers.txt` | **przypięta lista** hostów dostawców (jeden na wiersz, `#` komentarz; dla dostawców bez `base_url` — typ, np. `anthropic`). Jeśli plik istnieje, dostawca spoza listy jest pomijany nawet gdy pakiet go zawiera — ochrona przed błędną konfiguracją w panelu. Brak pliku = bez ograniczeń; **pusty plik = żaden dostawca**. Zmiany pliku są podchwytywane bez restartu |
| `BUNDLE_POLL_SECONDS` / `EVENTS_FLUSH_SECONDS` / `HEARTBEAT_SECONDS` | 60 / 10 / 60 | interwały łącznika |
| `OUTBOX_MAX_BYTES` | 2 GiB | alarm w logu i `health` powyżej 80 % |

## 6. Polecenia `govai-lgw`

| Polecenie | Działanie |
|---|---|
| `enroll <token> [--deployment vm-compose\|k8s-helm\|other] [--force]` | rejestracja; `--force` = nowa tożsamość (stara → `identity.prev.json`), wymaga nowej bramki/tokenu w panelu |
| `status [--json]` | tożsamość, klucz platformy, pakiet (skrót, wiek, limit), liczby agentów/kluczy/polityk, poświadczenia dostawców (obecność), outbox, kwarantanna |
| `apply <plik>` | **pakiet awaryjny** otrzymany od GovAI poza siecią (np. platforma niedostępna, a trzeba unieważnić klucz): plik podpisany kluczem platformy; pakiet innej organizacji/bramki, ze złym podpisem lub starszy niż bieżący jest odrzucany. Serwer widzi zmianę bez restartu. Kontener ma system plików tylko do odczytu (`docker cp` nie działa) — plik przez stdin: `docker compose exec -T lgw sh -c 'cat > /tmp/pakiet.json' < pakiet.json && docker compose exec lgw govai-lgw apply /tmp/pakiet.json` |
| `export-outbox <plik>` | kopia oczekujących zdarzeń (tylko metadane) — do diagnostyki / ręcznego przekazania; outbox bez zmian |
| `rotate-identity` | nowa para kluczy; żądanie podpisane starym kluczem + dowód nowym; stary klucz przestaje działać natychmiast, serwer przeładowuje tożsamość sam |
| `discover [--dry-run] [--scopes …]` | odkrywanie zasobów AI w Azure klienta (≥ 0.5.0, §15); `--dry-run` wypisuje wynik lokalnie i niczego nie wysyła do platformy |
| `diagnostics [--out plik]` | zrzut do zgłoszenia: wersje, ustawienia (bez sekretów), `status`, miejsce na dysku, osiągalność platformy, `health` serwera. **Nie zawiera treści** |

## 7. Praca bez łączności

Utrata połączenia z platformą nie zatrzymuje ruchu: bramka działa na ostatnim pakiecie, zdarzenia
gromadzą się w outboxie (SQLite, numerowane; platforma wykrywa luki) i są dosyłane po powrocie łączności.
Po `max_stale_days` (domyślnie 7, ustawiane przez administratora w panelu) — zachowanie wg `STALE_BEHAVIOUR`:
`continue` obsługuje ruch dalej (log ERROR co godzinę, `health` → `bundle: error … działam na ostatnim pakiecie`),
`reject` odrzuca każde wywołanie odpowiedzią **503 `config_unavailable`** (z `Retry-After`) — ten sam kod zwraca
bramka bez pakietu (przed pierwszym pobraniem). Od 80 % limitu `health` pokazuje `bundle: warning …`.
Odrzucone przez platformę partie (np. zdarzenia agenta usuniętego z rejestru) lądują w `DATA_DIR/quarantine/`
zamiast blokować kolejkę — `status` je zlicza.

Co bramka **odrzuca** (stan bez zmian, powód w logu): pakiet ze złym podpisem lub podmienioną treścią, pakiet
innej organizacji lub innej bramki, pakiet **starszy** niż bieżący (czas wydania jest podpisany przez platformę,
więc podstawienie poprawnie podpisanego, ale starego pakietu nie działa — także przez `apply`), nieobsługiwany schemat.
Wiek pakietu liczy się od chwili zapisu na dysku bramki, nie od zegara platformy.

## 9. Lokalny dziennik treści

Domyślnie **włączony** (D11): treść każdego wywołania (wiadomości oryginalne, wiadomości przekazane modelowi po
akcjach profilu PII, odpowiedź) oraz treść spraw nadzoru trafia do `DATA_DIR/journal.sqlite`, każdy wpis zaszyfrowany
AES-256-GCM. Do platformy nie trafia nic z tej treści.

- **Klucz szyfrowania**: `GOVAI_LGW_JOURNAL_KEY` (64 znaki hex, np. z sejfu klienta) albo plik `DATA_DIR/journal.key`
  generowany przy pierwszym użyciu (0600). **Zabezpiecz kopię klucza** — bez niego treść jest nieodczytywalna
  (`status` pokazuje źródło klucza).
- **Retencja**: `GOVAI_LGW_JOURNAL_RETENTION_DAYS` (zmienna klienta) → inaczej parametr organizacji w panelu
  (*Retencja lokalnego dziennika treści*, domyślnie 90 dni). Starsze wpisy są usuwane automatycznie.
- **Integralność**: wpisy tworzą łańcuch skrótów (po szyfrogramach — weryfikacja nie wymaga klucza). Bramka wysyła
  w heartbeacie tylko **kotwicę** (numer i skrót głowy łańcucha); platforma zapamiętuje kotwice i zgłasza, gdy
  kolejna kotwica jest niezgodna z wcześniejszą (`conflict` — dziennik przepisany) lub wsteczna (`regressed` — skrócony).
  `govai-lgw verify-journal` przelicza łańcuch lokalnie i porównuje z kotwicami platformy (`--offline` — bez platformy);
  wynik `INTEGRALNOŚĆ POTWIERDZONA` albo lista niezgodności (kod wyjścia 1). Kotwice starsze niż retencja są
  raportowane jako „poza retencją”.
- Wyłączenie: `GOVAI_LGW_JOURNAL=0` (ostrzeżenie w logu i `health: journal: disabled`). Limit rozmiaru
  `GOVAI_LGW_JOURNAL_MAX_BYTES` (domyślnie 10 GiB) — ostrzeżenie od 80 %.

## 10. Nadzór człowieka (wariant A)

Agent wysokiego ryzyka z flagą nadzoru dostaje z bramki **202** `oversight_pending` (jak w bramce hostowanej,
`docs/gateway-api.md` §8). Metadane sprawy trafiają do panelu GovAI, **treść zostaje w dzienniku treści bramki**:

1. Administrator ustawia w panelu (Bramki → szczegóły) **adres podglądu treści** — adres tej bramki widoczny
   z przeglądarek recenzentów w sieci organizacji (np. `https://lgw.firma.local:8001`; TLS po stronie klienta,
   np. reverse proxy). Platforma nigdy nie woła tego adresu.
2. Recenzent w panelu klika „Pokaż treść” → platforma wystawia token (5 min, podpisany kluczem platformy,
   ważny tylko dla tej bramki i tej sprawy) i otwiera `…/oversight/<id>#token=…` w bramce. Strona bramki
   czyta token z fragmentu adresu (nie trafia do logów) i pokazuje zapytanie oryginalne, zapytanie przekazane
   modelowi i stan decyzji. Każde wyświetlenie bramka raportuje do platformy jako zdarzenie `content_viewed`
   (kto, kiedy — bez treści).
3. Decyzja zapada **w panelu** (rozliczalność w Core). Bramka dostaje ją kanałem poleceń (`oversight_decision`)
   i zapisuje w dzienniku treści; aplikacja klienta sprawdza status: `GET /v1/oversight/<id>` na bramce
   (klucz API organizacji) → `pending | approved | rejected | escalated`.
4. **Bez łączności z platformą** nikt nie może rozpatrzyć sprawy — agent wymagający nadzoru dostaje
   **503 `oversight_unavailable`** (po ~30 s bez udanego kontaktu z platformą), pozostali agenci działają normalnie.

## 11. Rotacja klucza platformy

Bramka weryfikuje pakiety wyłącznie kluczem przypiętym przy rejestracji. Gdy GovAI rotuje klucz podpisu, przez okres
przejściowy pakiety (podpisane dotychczasowym kluczem) niosą klucz następny — bramka zapamiętuje go
(`govai-lgw status`: „rotacja w toku, następny: …”). Pierwszy pakiet podpisany nowym kluczem awansuje go na bieżący;
stary przestaje działać. Bramka, która przez cały okres przejściowy nie pobrała żadnego pakietu, odrzuci nowe pakiety
(`zły podpis platformy` w logu) — wtedy: nowa bramka w panelu i `govai-lgw enroll <token> --force`.

## 8. Unieważnienie

Panel → Bramki → *Unieważnij*: platforma odrzuca podpis bramki (401), bramka loguje błąd i działa na ostatnim
pakiecie do `max_stale_days`. Żeby zatrzymać ruch natychmiast — zatrzymaj kontener albo usuń pakiet z wolumenu.

## 12. Aktualizacja bramki (wydanie 0.2.0)

Bramki nie aktualizują się same (D12): klient instaluje nową paczkę z wydania GitHub `lgw-v0.2.0` (obraz po skrócie,
wykres Helm albo paczka compose) i restartuje kontener. Tożsamość, przypięty klucz platformy, pakiet i kolejka zdarzeń
leżą w wolumenie danych — po podmianie obrazu bramka startuje na dotychczasowym stanie, bez ponownej rejestracji.

Co zmienia 0.2.0 (cykl życia systemów AI, `docs/ai-systems.md`):

- Pakiet niesie etap systemu AI każdego agenta (`lifecycle_stage`) i flagę organizacji `lifecycle_enforced`. Gdy
  organizacja egzekwuje etapy, bramka odrzuca wywołania agentów systemów poza etapem *pilot*/*produkcja* z kodem
  **403 `agent_not_approved`** (`error.reason`: `not_approved`), a w etapie *pilot* przyjmuje wyłącznie klucze API
  oznaczone w panelu jako pilotażowe (`pilot_key_required`). Zdarzenia odmowy trafiają do platformy jak każde inne
  (tylko metadane).
- Bramki 0.1.x widzą agenta niezatwierdzonego jako zawieszonego (`agent_inactive`), ale etap *pilot* przepuszczają
  każdym kluczem — panel „Bramki” oznacza je jako *wymaga aktualizacji (≥ 0.2.0)*. Do czasu aktualizacji nie włączaj
  egzekwowania etapów dla organizacji, która liczy na klucze pilotażowe.
- `govai-lgw status` pokazuje sekcję `lifecycle`: czy etapy są egzekwowane, ilu agentów bramka odrzuci jako
  niezatwierdzonych i ilu jest w pilocie.

Kolejność: najpierw aktualizacja bramek, potem włączenie egzekwowania w organizacji (`PATCH /api/ai-systems/lifecycle/settings`).
Schemat pakietu pozostaje `1` — bramka 0.2.0 przyjmuje pakiety z platformy sprzed cyklu życia (agent bez pól etapu = produkcja).

## 13. Wydanie lgw-v0.3.0 — odporność (etap 2b)

Bramka lokalna 0.3.0 dostaje ten sam kod odporności co hostowana: ponowienia u dostawcy, wyłącznik obwodu per
dostawca i przełączenie na kolejnego dozwolonego dostawcę / model agenta (pakiet niesie `failover_allowed` agenta
i parametry `gateway.retry_*` / `gateway.breaker_*` w migawce parametrów). Nowe zdarzenie `provider_failover`
idzie do platformy przez `/edge/v1` jak pozostałe; platforma przyjmuje je od każdej wersji bramki. Panel Bramki
oznacza wersje < 0.3.0 jako nieaktualne. Symulator polityk działa wyłącznie przez bramkę hostowaną (token panelu) —
na tej samej konfiguracji organizacji, więc wynik dotyczy także bramki lokalnej. Aktualizacja: jak w §12
(`docker compose pull && docker compose up -d`), bez zmian w konfiguracji klienta.

## 14. Wydanie lgw-v0.4.0 — uprawnienia narzędzi (etap 3a)

Bramka 0.4.0 egzekwuje politykę narzędzi agenta z pakietu (`tool_policy_mode`, `tool_default`, `tool_rules`) tym
samym kodem co bramka hostowana: w trybie `enforce` usuwa narzędzia zabronione z żądania, blokuje wywołania
niedozwolone w odpowiedzi i wysyła zdarzenia `tool_not_allowed` / `tool_call_not_allowed`. Starsze bramki
ignorują politykę (jak tryb `off`) — dopóki żaden agent organizacji nie jest w `enforce`, aktualizacja nie jest
pilna. Panel „Bramki” oznacza wersje < 0.4.0 jako nieaktualne, gdy organizacja ma agenta w `enforce`, a zakładka
„Narzędzia” agenta ostrzega przy wniosku o włączenie `enforce`. Aktualizacja jak w §12: nowy obraz
`ghcr.io/adapakse/govai-gateway:lgw-v0.4.0` (skrót z wydania), `helm upgrade` z wykresem 0.4.0.

## 15. Wydanie lgw-v0.5.0 — odkrywanie systemów AI w Azure (etap 3c)

Bramka 0.5.0 może skanować subskrypcje Azure klienta (Azure Resource Graph) i wysyłać do GOVai **wyłącznie metadane**
zasobów AI (konta Azure OpenAI / AI Services z wdrożeniami modeli, obszary Azure ML / AI Foundry, AI Search, Bot
Service) — nigdy klucze. Skan działa **tożsamością klienta**; GOVai nie dostaje żadnych poświadczeń Azure.
Opis: `docs/ai-discovery.md`. Domyślnie wyłączone — bez tych kroków 0.5.0 działa jak 0.4.0.

1. **Tożsamość zarządzana i federacja z kontem usługi bramki (AKS Workload Identity)** — klaster musi mieć włączone
   OIDC issuer i Workload Identity:
   ```sh
   az identity create -g <rg> -n govai-lgw-discovery
   CLIENT_ID=$(az identity show -g <rg> -n govai-lgw-discovery --query clientId -o tsv)
   ISSUER=$(az aks show -g <rg-aks> -n <aks> --query oidcIssuerProfile.issuerUrl -o tsv)
   az identity federated-credential create -g <rg> --identity-name govai-lgw-discovery -n govai-lgw \
     --issuer "$ISSUER" --subject system:serviceaccount:<namespace>:govai-lgw --audience api://AzureADTokenExchange
   ```
   Jeśli bramka już używa Workload Identity do Azure OpenAI (`azure.workloadIdentity`), wystarczy ta sama tożsamość.
   Na VM: tożsamość zarządzana VM; lokalnie: `az login` (DefaultAzureCredential).
2. **Rola Reader** na subskrypcjach (albo grupie zarządzania) z zasobami AI:
   ```sh
   PRINCIPAL=$(az identity show -g <rg> -n govai-lgw-discovery --query principalId -o tsv)
   az role assignment create --assignee-object-id "$PRINCIPAL" --assignee-principal-type ServicePrincipal \
     --role Reader --scope /subscriptions/<id-subskrypcji>
   ```
   Reader nie daje dostępu do kluczy (`listKeys` wymaga innej roli) — bramka i tak ich nie pobiera.
3. **Helm** (wartości profilu wdrożenia):
   ```yaml
   azure:
     workloadIdentity:
       enabled: true
       clientId: "<CLIENT_ID>"
   discovery:
     enabled: true
     scopes: ["<id-subskrypcji>", "managementGroups/<id>"]
     intervalHours: 24
   ```
   Obraz `ghcr.io/adapakse/govai-gateway:lgw-v0.5.0` (skrót z wydania), `helm upgrade` z wykresem 0.5.0.
4. **Sprawdzenie przed wysyłką** — co dokładnie wyjdzie do platformy:
   ```sh
   kubectl -n <namespace> exec govai-lgw-0 -- govai-lgw discover --dry-run
   ```
   Błąd `forbidden` przy zakresie = brak roli Reader; `credential_unavailable` = brak tożsamości w podzie.
   **Wariant VM / Docker Compose** (paczka `govai-lgw-compose`): w `.env` odkomentuj `GOVAI_LGW_DISCOVERY=1` i
   `GOVAI_LGW_DISCOVERY_SCOPES`; tożsamość — tożsamość zarządzana VM z rolą Reader (nic więcej nie ustawiasz) albo
   aplikacja Entra (`AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, rola Reader); potem
   `docker compose up -d` i `docker compose exec lgw govai-lgw discover --dry-run`.
   Od 0.5.1 bramka pobiera też **wdrożenia modeli** kont Azure OpenAI / AI Services osobnym odczytem ARM
   (`…/deployments`, ta sama rola Reader) — Resource Graph ich nie indeksuje.
5. W panelu GOVai: **Odkrywanie AI** → „Skanuj teraz” (albo poczekaj na harmonogram). NetworkPolicy: wyjście do
   `management.azure.com` i `login.microsoftonline.com` musi być dozwolone.
