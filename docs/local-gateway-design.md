# GovAI Local Gateway — projekt architektury (SaaS z bramką w sieci klienta)

Stan: **projekt do decyzji**, 2026-12-02 (aktualizacja 2026-12-03: nazwa local-gateway, §8 PII, odpowiedzi na pytania — D9–D17, §16 narzędzia AI pracowników). Nic z tego nie jest jeszcze zaimplementowane.
Powiązane: `docs/multitenancy-plan.md`, `docs/gateway-api.md`, `docs/azure-environments-plan.md`.

## 1. Problem

Dziś cała bramka działa w platformie GovAI (Azure Container Apps). Pierwsze wdrożenie u klienta pokazało koszty
tego modelu:

- ruch AI klienta wychodzi z jego sieci do GovAI i dopiero stamtąd do **jego** zasobu AI — potrzebny był prywatny
  endpoint między tenantami Entra, zatwierdzanie po stronie klienta, klucz klienta zaszyfrowany w GovAI;
- **treść** zapytań przechodzi przez infrastrukturę GovAI, a fragmenty trafiają do bazy platformy
  (kolejka nadzoru, komunikaty błędów) — trudny argument przy RODO i tajemnicy zawodowej;
- każdy nowy klient = nowa łączność sieciowa projektowana ręcznie.

## 2. Decyzje (Adam, 2026-12-02)

| # | Decyzja |
|---|---|
| D1 | **Do platformy trafiają tylko metadane** — treść zapytań i odpowiedzi nie opuszcza sieci klienta. |
| D2 | Wdrożenie u klienta: **Docker na VM albo środowisko kontenerowe klienta** (Kubernetes — np. AKS, Helm). Oba warianty od pierwszej wersji (D12). |
| D3 | Sterowanie: bramka łączy się **wyłącznie wychodząco** z platformą (pull konfiguracji i poleceń, push metadanych); gdy klient nie pozwala na połączenie — **podpisane pakiety** przekazywane np. mailem. |
| D4 | Utrata łączności z platformą: bramka **działa dalej na ostatniej konfiguracji**, metadane buforuje lokalnie. |
| D5 | Rejestr agentów, klasyfikacja i ocena zgodności z AI Act, raporty, panel, użytkownicy — **zostają w SaaS**. U klienta działa tylko część wykonawcza. |
| D6 | Nadzór człowieka: rozważyć **dodatek do przeglądarki** instalowany u klienta (warianty w §9). |
| D7 | Nazwa komponentu: **local-gateway** (Local Gateway, LGW) — 2026-12-03. |
| D8 | Ochrona PII w LGW **według celu przetwarzania** — nie może blokować danych technicznych ani danych, których pozyskanie jest celem biznesowym (§8). Łatanie obecnego modelu jednego przełącznika — tylko minimalnie. |
| D9 | **Jedna architektura.** SaaS: Core (rejestr, AI Act, panel, API) u GovAI, **LGW zawsze u klienta** — bramki hostowanej dla klientów nie ma. On-premise: Core i LGW u klienta. Architektura aplikacji ta sama. Dotyczy też **demo GovAI** — demo to po prostu organizacja z własnym LGW (§17). |
| D10 | `max_stale` (dni pracy bez łączności) — parametr organizacji, **domyślnie 7**, zmienia administrator. |
| D11 | Lokalny dziennik treści — **domyślnie włączony**. |
| D12 | **Bez zdalnych aktualizacji obrazu.** Zdalnie tylko konfiguracja; nowa wersja = paczka (obraz + compose/Helm) instalowana przez klienta. |
| D13 | Obraz w **publicznym** rejestrze (podpisany, §5.1). |
| D14 | Uwierzytelnianie aplikacji w LGW: klucze `gai_…`; dostęp LGW do modeli — **klucze dostawców klienta** (lub tożsamość zarządzana w Azure). Narzędzia AI pracowników (aplikacje Claude/ChatGPT, przeglądarka) — osobny obszar, §16. |
| D15 | Nadzór: **wariant A** (strona podglądu treści w LGW) jako docelowy. |
| D16 | Profil PII agenta ustala **administrator organizacji**. |
| D17 | Korpus testowy PII — **tylko dane syntetyczne**; nacisk na łatwy start: szablony profili + tryb cienia domyślnie przy pierwszym uruchomieniu. |
| D18 | On-premise: **ta sama paczka** (Core + LGW, compose/Helm) — profil wdrożenia z celem `onprem` (§18.6). |
| D19 | Narzędzia AI pracowników — **moduł po pilotażu LGW**; koncepcja teraz (§16). |
| D20 | Standard wdrożenia narzucany (przestrzeń nazw, NetworkPolicy, Pod Security), odstępstwa jawnie w **profilu wdrożenia klienta** przechowywanym w Core — podstawa przygotowania aktualizacji (§18). |
| D21 | Klucz podpisu pakietów konfiguracji: **klucz programowy w Key Vault Standard** (bez HSM) — 2026-12-03. |

## 3. Architektura docelowa

```
            SIEĆ KLIENTA                                         PLATFORMA GovAI (SaaS)
 ┌───────────────────────────────────────────┐        ┌────────────────────────────────────────┐
 │ Aplikacje klienta (CRM, backend, BFF…)    │        │ Panel (Next.js)  ── rejestr, AI Act,    │
 │        │ OpenAI API + klucz gai_…          │        │                    raporty, nadzór      │
 │        ▼                                   │        │ API (FastAPI)                           │
 │ ┌───────────────────────────────┐          │ HTTPS  │  ├─ /edge/v1: rejestracja bramki,       │
 │ │ GovAI Local Gateway (Docker) │──────────┼───────▶│  │   pakiet konfiguracji, polecenia,     │
 │ │  • PII, polityki, wybór modelu│ wyłącznie│ 443    │  │   import metadanych (audyt, nadzór)  │
 │ │  • audyt lokalny (treść)      │ wychodząco        │  └─ klasyfikator AI Act (modele         │
 │ │  • bufor metadanych (outbox)  │          │        │     platformy — tylko klasyfikator/demo)│
 │ │  • podgląd treści dla nadzoru │          │        │ Postgres (RLS) — metadane, bez treści   │
 │ └──────┬────────────────────────┘          │        │ (bramka hostowana — tylko do migracji)  │
 │        │ prywatnie (VNet / PE)             │        └────────────────────────────────────────┘
 │        ▼                                   │
 │ Zasób AI klienta (Azure OpenAI, Anthropic…)│
 └───────────────────────────────────────────┘
```

**Płaszczyzna sterowania (SaaS):** definicje agentów i ich ustawienia bramki, polityki, klucze API (tylko skróty),
parametry, cenniki, flaga wyłączenia organizacji, decyzje nadzoru, odbiór i analiza metadanych.

**Płaszczyzna danych (Local Gateway, u klienta):** wszystko, co dotyka treści — skanowanie PII, polityki
słów kluczowych, wybór dostawcy, wywołanie modelu, lokalny dziennik z treścią (opcjonalnie), podgląd treści
dla osoby nadzorującej.

**Jedna architektura (D9).** Dzisiejsza bramka hostowana w platformie jest **stanem przejściowym** — po LGW zostaje wycofana; demo GovAI dostaje własny LGW jak każdy klient. Kod bramki ewoluuje w LGW (nie powstaje drugi produkt).
Różnica to *źródło konfiguracji* (baza platformy vs. lokalny pakiet) i *ujście zdarzeń* (baza vs. outbox).
Analiza zależności: bramka nie woła API — jej jedynymi zależnościami są Postgres i Redis (pub/sub), więc
abstrakcja jest wykonalna bez przepisywania logiki.

## 4. Local Gateway — komponenty

| Komponent | Rola |
|---|---|
| `lgw` (kontener) | dzisiejsza bramka z dwoma adapterami: `ConfigSource` (pakiet lokalny) i `EventSink` (outbox) |
| Wolumen `/var/lib/govai` | jedyny stan: ostatni pakiet konfiguracji (+ poprzedni), outbox, klucze tożsamości bramki, opcjonalny dziennik treści |
| Pętla łącznika (w tym samym procesie) | co N s: pobierz pakiet (ETag), pobierz polecenia, wyślij partię metadanych; wykładnicze ponawianie |
| CLI `govai-lgw` (w obrazie) | `enroll`, `status`, `apply <pakiet>`, `export-outbox`, `rotate-identity`, `diagnostics` |
| Paczka instalacyjna | VM: `docker-compose.yml` + `.env`; Kubernetes: wykres Helm (`values.yaml`) — ta sama treść konfiguracji, generowana w panelu. Aktualizacja wersji = nowa paczka instalowana przez klienta (D12) |

**„Bezstanowość”:** proces nie trzyma nic poza wolumenem. Restart = `docker restart` (albo polecenie zdalne,
§6): bramka wczytuje ostatni podpisany pakiet z dysku i od razu obsługuje ruch, nawet bez platformy.
Kontener można usunąć i postawić od nowa — tożsamość i bufor są na wolumenie.

**Zasoby (pomiar na dzisiejszej bramce, 2026-12-02):** obraz 1,43 GB (w tym ~280 MB narzędzi kompilacji —
do usunięcia budową wieloetapową; cel < 1 GB), RAM w spoczynku ~330 MB, start ~5 s (modele spaCy).
Skan PII na 1 vCPU: ~7 ms krótka wiadomość, ~220 ms dla ~8,7 tys. znaków. **VM: 2 vCPU, 4 GB RAM, 20 GB dysku**
wystarcza na typowy ruch; długie dokumenty (transkrypcje, ekstrakcja) skalują się liniowo z długością tekstu.

## 5. Tożsamość, rejestracja, zaufanie

1. W panelu SaaS administrator organizacji tworzy bramkę → **jednorazowy token rejestracyjny** (ważny 24 h).
2. Na VM: `docker compose up` + `govai-lgw enroll <token>` — bramka generuje parę kluczy (Ed25519 do podpisu
   żądań, X25519 do odbioru zaszyfrowanych sekretów) i rejestruje **klucz publiczny**. Klucz prywatny nie opuszcza
   wolumenu.
3. Każde żądanie bramki do `/edge/v1` jest podpisane jej kluczem (nagłówek z sygnaturą, znacznik czasu, nonce)
   — bez współdzielonych sekretów. Rotacja: `rotate-identity` (nowy klucz podpisany starym).
4. **Pakiety konfiguracji są podpisane kluczem platformy** (klucz programowy w Key Vault Standard — D21; klucz publiczny platformy wbudowany w obraz
   i przypięty przy rejestracji). Bramka odrzuca pakiet bez ważnego podpisu, starszy niż bieżący (numer wersji)
   albo dla innej bramki/organizacji.
5. **Ochrona przed przejęciem platformy:** lokalna *polityka przypięta* (plik edytowany tylko przez klienta) —
   lista dozwolonych adresów dostawców AI. Pakiet kierujący ruch poza tę listę jest odrzucany. To odpowiedź na
   pytanie „co jeśli ktoś przejmie GovAI i przekieruje nasz ruch do siebie”.

### 5.1 Publiczny obraz (D13) — zagrożenia i zabezpieczenia

Publiczny rejestr niczego nie ujawnia ponad publiczne repozytorium kodu, a ułatwia instalację (bez poświadczeń).
Realne zagrożenia dotyczą **łańcucha dostaw**, nie poufności:

| Zagrożenie | Zabezpieczenie |
|---|---|
| Podmieniony obraz (przejęte konto rejestru, literówka w nazwie, tag nadpisany nową treścią) | obraz **podpisany** (Sigstore cosign, podpis z CI przez OIDC), paczka instalacyjna wskazuje obraz **po skrócie** (`@sha256:…`), nie po tagu; LGW przy starcie sprawdza swoją wersję z pakietem konfiguracji |
| Podatności w zależnościach | SBOM i skan obrazu w CI przy każdym wydaniu; biuletyn wersji z poprawkami bezpieczeństwa |
| Analiza kodu przez atakującego | nie zmienia sytuacji (kod jest publiczny); bezpieczeństwo nie opiera się na tajności kodu |
| Limity pobrań anonimowych | dla GHCR nieistotne przy tej skali; klient może przenieść obraz do własnego rejestru (zalecane w Kubernetes) |

Komunikacja LGW ↔ platforma i tak jest uwierzytelniana kluczami (§5) — publiczny obraz nie daje dostępu do niczego.

**Czego nie wysyłamy klientowi:** `JWT_SECRET` platformy (dziś bramka go wymaga — w LGW uwierzytelnianie
JWT panelu znika albo przechodzi na RS256 z kluczem publicznym), `PROVIDER_KEYS_SECRET`, klucze dostawców platformy.

## 6. Kanał sterowania (D3)

**Tryb online (domyślny) — tylko wychodząco, HTTPS 443 do `edge.govai.pl`:**

| Wywołanie | Co |
|---|---|
| `GET /edge/v1/bundle` (ETag) | podpisany pakiet konfiguracji: status organizacji (wyłącznik), agenci (model, dozwolone modele, tryb PII, ryzyko, nadzór), skróty kluczy API, polityki, parametry, cennik, opis dostawców (bez sekretów) |
| `GET /edge/v1/commands` | podpisane polecenia: `reload`, `restart`, `flush`, `rotate-identity`, `diagnostics` (zbiorcze, bez treści), `set-log-level` |
| `POST /edge/v1/events` | partie metadanych z outboxu (§7), idempotentne po `event_id`, numerowane sekwencyjnie |
| `POST /edge/v1/heartbeat` | wersja obrazu i pakietu, stan outboxu, czas ostatniej synchronizacji, zdrowie dostawców |

Częstotliwość: pakiet i polecenia co 30–60 s (long-polling możliwy później), zdarzenia co 5–10 s lub po 500 wpisach.

**Tryb pakietów (gdy klient nie pozwala na połączenie lub w awarii):**
- panel generuje plik `*.govai` = ten sam podpisany pakiet + opcjonalnie polecenia; wysyłka mailem/SFTP;
- u klienta: `docker compose exec rgw govai-lgw apply plik.govai` — weryfikacja podpisu, zastosowanie;
- metadane w drugą stronę: `govai-lgw export-outbox` → plik podpisany kluczem bramki → wgranie w panelu.

**Celowo bez „zdalnych skryptów powłoki”.** Skrypt przysłany mailem, który klient uruchamia, to gotowy wektor
phishingu i omija kontrolę zmian. Zamiast tego: **deklaratywne, podpisane pakiety** + stały zestaw poleceń CLI,
których działanie jest znane i audytowane. Instalacja u klienta to jeden wygenerowany w panelu
`docker-compose.yml` + `.env` (bez sekretów platformy) i jedno polecenie `enroll`.

**Infrastruktura po stronie klienta** (sieć, dostęp do zasobu AI, Key Vault) — panel generuje parametryzowany
pakiet wdrożeniowy (compose + opcjonalnie Bicep/Terraform dla VM i reguł sieci). Klient wdraża go swoimi
procesami; GovAI nie dostaje dostępu do subskrypcji klienta.

## 7. Dane: co wychodzi, co zostaje (D1)

**Wychodzi (lista dozwolonych pól — wszystko inne odrzucane przy wysyłce):**
czas, `call_id`, agent, typ zdarzenia, wynik i kod polityki, kategorie i liczba PII (bez wartości), model,
dostawca (id), opóźnienie, tokeny, koszt, wrażliwość danych, tryb PII, kod błędu (bez treści komunikatu),
atrybucja: `feature`, `client` oraz `end_user` **pseudonimizowany** (HMAC kluczem organizacji), skróty treści
jako **HMAC kluczem organizacji** (nie gołe SHA-256 — krótkie prompty dało się odgadnąć), dla nadzoru:
id sprawy, ryzyko, TTL, typ decyzji.

**Zostaje u klienta:** treść zapytań i odpowiedzi, komunikaty błędów dostawców (mogą cytować prompt),
nieprzetworzone identyfikatory użytkowników, klucze dostawców AI.

Zmiany konieczne również w bramce hostowanej (wynik analizy kodu, warto zrobić niezależnie od LGW):
- `oversight_queue.agent_decision` zawiera dziś do 200 znaków promptu (w trybie `audit` bez maskowania);
- `block_reason` przy błędzie modelu zawiera `str(exc)` dostawcy;
- `attribution.user` / `end_user` bez pseudonimizacji;
- `input_hash` = 16 znaków SHA-256 bez soli.

**Dziennik art. 12 AI Act (zapis zdarzeń):** metadane w SaaS spełniają wymóg rejestrowania zdarzeń; treść —
jeśli organizacja jej potrzebuje (np. dla systemów wysokiego ryzyka) — w **lokalnym dzienniku treści** LGW,
szyfrowanym, z retencją ustawianą przez klienta. Integralność bez ujawniania treści: bramka tworzy łańcuch
skrótów wpisów i wysyła do SaaS tylko kolejne „kotwice” (skrót głowy łańcucha) — SaaS może potwierdzić, że lokalny
dziennik nie był zmieniany, nie widząc treści.

**Outbox:** plik append-only (lub SQLite WAL) na wolumenie, numer sekwencyjny, limit rozmiaru (np. 2 GB, alarm
przy 80%), wpisy usuwane dopiero po potwierdzeniu przez SaaS. Dzisiejszy zapis audytu „w tle bez ponowień”
gubi wpisy przy restarcie — outbox to naprawia.

## 8. Dane osobowe (PII) — ochrona według celu, nie jednym przełącznikiem

### 8.1 Czego nauczyło pierwsze wdrożenie (2026-12-02/03)

Dzisiejszy model to jeden tryb na agenta: `mask` / `audit` / `block`, stosowany do całej treści. W praktyce:

| Obserwacja | Skutek |
|---|---|
| „JSON” w instrukcji systemowej rozpoznany jako miejsce i zamaskowany | Azure odrzuca `response_format: json_object` — **wszystkie** wywołania analizatora rozmów odrzucone |
| Losowe identyfikatory, rzeczowniki na początku zdania („Handlowiec”) jako osoby/miejsca | maskowanie zbędnych słów; polityki słów kluczowych przestawały działać (naprawione w #36) |
| NIP maskowany jako dana osobowa | wyszukiwanie konkurencji po NIP niemożliwe — a NIP firmy to dana rejestrowa, nie osobowa |
| Wzbogacanie leadów ma **pozyskać** dane kontaktowe z internetu | maskowanie niszczy cel biznesowy; jedyna opcja to wyłączyć ochronę (`audit`) |
| Analiza rozmów: model ma pracować na treści, aplikacja potrzebuje nazwisk w wyniku | maskowanie bez odwracania gubi informację, której aplikacja potrzebuje |
| Instrukcje systemowe (tekst dewelopera) maskowane jak treść od użytkownika | psuje polecenia, nie chroni nikogo |

Wniosek: ochrona PII musi być **deklarowana per cel przetwarzania** (zasada ograniczenia celu RODO, opis
przeznaczenia systemu w rejestrze AI Act), **precyzyjna w wykrywaniu** i **mierzona**.

### 8.2 Model docelowy: profil PII agenta

Profil PII to część definicji agenta w SaaS (wersjonowana, w pakiecie konfiguracji), egzekwowana w Local Gateway.
Macierz: **kategoria danych × źródło treści → akcja**.

**Kategorie** (zamiast „PII tak/nie”):

| Grupa | Kategorie | Uwagi |
|---|---|---|
| Identyfikatory firm | NIP, REGON, KRS, nazwa firmy, adres siedziby, firmowy e-mail/telefon ogólny | domyślnie **nie** dane osobowe (wyjątek: JDG — rozpoznawana z kontekstu) |
| Dane kontaktowe osób | imię i nazwisko, e-mail imienny, telefon, stanowisko | typowe w B2B; cel decyduje |
| Identyfikatory osób | PESEL, nr dowodu/paszportu, data urodzenia | domyślnie maskowane |
| Finansowe | nr karty, IBAN prywatny | domyślnie blokowane / maskowane |
| Szczególne kategorie (art. 9 RODO) | zdrowie, poglądy, wyznanie, orientacja | domyślnie blokowane — wymaga świadomej decyzji |
| Lokalizacja | adres zamieszkania osoby | odróżniany od adresu firmy i nazw miast w treści biznesowej |

**Źródła treści** (rola wiadomości i pochodzenie): `system` (instrukcje dewelopera — zaufane, domyślnie bez
transformacji, tylko licznik), `user` (wejście od człowieka), `tool` / dane pozyskane (wyniki wyszukiwania,
strony WWW, dokumenty), `assistant` (historia rozmowy). Aplikacja może oznaczyć fragmenty jako dane pozyskane,
żeby profil traktował je inaczej niż wejście od użytkownika.

**Akcje:**

| Akcja | Działanie |
|---|---|
| `allow` | bez zmian, bez wpisu |
| `audit` | bez zmian, kategoria i liczba w metadanych |
| `pseudonymize` | **odwracalna** zamiana na spójne znaczniki (`[OSOBA_1]`, `[TEL_1]`) — model ich nie widzi, a Local Gateway **przywraca wartości w odpowiedzi** dla aplikacji (mapa tylko w pamięci, w obrębie jednego żądania) |
| `mask` | nieodwracalna zamiana na znacznik kategorii |
| `block` | odrzucenie wywołania (kod kategorii, bez wartości) |

Odwracalna pseudonimizacja rozwiązuje przypadek analizy rozmów: model streszcza „[OSOBA_1] prosi o kontakt pod
[TEL_1]”, aplikacja dostaje „Jan Kowalski prosi o kontakt pod 600 700 800”, a dane nie trafiają do dostawcy modelu.

**Szablony profili** (wybierane przy rejestracji agenta, dostrajane):

| Szablon | Przykład | Kontakty osób | Identyfikatory osób | Firmy | Art. 9 |
|---|---|---|---|---|---|
| Pozyskiwanie danych B2B z internetu | wzbogacanie leadów, wyszukiwanie konkurencji | `audit` | `mask` | `allow` | `block` |
| Analiza treści rozmów/maili | analizator rozmów | `pseudonymize` | `mask` | `allow` | `mask` |
| Ekstrakcja z dokumentów podróżnych | bilety, PNR, rezerwacje | `audit` (dane pasażera są celem) | paszport: `pseudonymize`; karta: `block` | `allow` | `block` |
| Asystent dla pracownika | czat, formularze | `pseudonymize` | `mask` | `allow` | `block` |
| Ścisła poufność | kancelaria, dane klientów | `pseudonymize` | `block` | `audit` | `block` |

Wybrany profil i jego uzasadnienie (podstawa RODO) trafiają do rejestru agenta — to też materiał do oceny
zgodności z AI Act.

### 8.3 Wykrywanie: warstwy i precyzja

Dziś detektor opiera się głównie na NER (spaCy `sm`) — szybki, ale mało precyzyjny dla polskiego tekstu
technicznego. Docelowo warstwy, od najpewniejszej:

1. **Deterministyczne z walidacją:** PESEL (suma kontrolna, data), NIP (suma kontrolna), REGON, IBAN (mod 97),
   karta (Luhn), telefon (biblioteka numerów, prefiksy PL), e-mail, paszport/dowód (wzór + kontekst).
   Sumy kontrolne eliminują większość fałszywych trafień „ciągów cyfr”.
2. **Kontekst i słowniki:** imiona polskie (słownik + odmiana), słowa kontekstowe („Pan/Pani”, „tel.”,
   „zamieszkały”), rozróżnienie e-maila imiennego i ogólnego (`biuro@`, `kontakt@`).
3. **NER** tylko jako uzupełnienie dla osób i adresów, z wyższym progiem; trafienia odrzucane, gdy to termin
   techniczny (JSON, XML, API, PDF, NIP…), skrótowiec pisany wielkimi literami, ciąg z cyframi lub podkreśleniem.
4. **Świadomość struktury:** w JSON/XML skanowane są **wartości**, nie klucze; bloki kodu, adresy URL, schematy
   `response_format`/`tools` pomijane; instrukcje systemowe — tylko licznik.

Większy model NER (`pl_core_news_lg` lub transformerowy) tylko jeśli pomiar (§8.4) pokaże zysk wart kosztu
RAM/CPU w Local Gateway.

### 8.4 Pomiar zamiast zgadywania

- **Korpus testowy** per szablon (syntetyczny + zanonimizowane przykłady od klientów za zgodą), z oznaczonymi
  encjami; metryki **precyzja / czułość per kategoria**; próg w CI (regresja = błąd builda).
- **Tryb cienia:** nowy profil lub nowa wersja detektora najpierw tylko raportuje, co by zrobiła; egzekwowanie
  po przeglądzie wyników. Tego zabrakło przy #31.
- **Zgłaszanie fałszywych alarmów:** aplikacja lub osoba nadzorująca oznacza wywołanie (`call_id`); do SaaS idzie
  tylko kategoria i identyfikator, nie treść — zasila wyjątki organizacji.
- **Wyjątki organizacji:** lista terminów/wzorców „nie-PII” w profilu (nazwy produktów, kody wewnętrzne).

**Eksperyment 2026-12-03** (8 realistycznych przykładów: instrukcje systemowe, rozmowa, e-mail, dane firmy
z WWW, wyszukiwanie po NIP, polecenie techniczne, rezerwacja; obecny detektor vs prototyp warstw 1–3 + rola
`system` bez transformacji):

| | Wykryte dane osobowe | Zbędne trafienia zmieniające treść |
|---|---|---|
| Obecny detektor | 8/8 | 11 |
| Prototyp (filtry NER, NIP z sumą kontrolną → identyfikator firmy, `system` bez zmian) | 8/8 | 8 |

Wnioski:
- same filtry wykrywania usuwają tylko część szumu; **pozostałe trafienia to problem kategorii, nie
  precyzji** — nazwy miast/krajów w treści biznesowej („Kraków”, „Polska”), firmowy telefon i skrzynka ogólna
  (`biuro@…`), fragmenty adresu siedziby. Rozwiązuje je dopiero rozdział kategorii z §8.2 (miasto ≠ adres
  zamieszkania, kontakt firmowy ≠ kontakt osoby) i profil według celu;
- słowa-role na początku zdania („Handlowiec:”) jako osoba — potrzebny słownik ról/nagłówków transkrypcji;
- **odwracalna pseudonimizacja działa** (spójne znaczniki, przywrócenie wartości po odpowiedzi), z jedną
  pułapką: przywracana jest forma z oryginału (np. dopełniacz „Jana Kowalskiego”), więc w odpowiedzi modelu
  przypadek gramatyczny może się nie zgadzać. Opcje: przywracanie formy podstawowej (lematyzacja nazwiska),
  albo zwracanie aplikacji mapy znaczników obok tekstu, gdy liczy się dokładność.

### 8.5 Kolejność przetwarzania w Local Gateway

1. Wykrycie na **oryginalnej** treści, z podziałem na źródła.
2. Polityki słów kluczowych na oryginalnej treści (jak po #36).
3. Decyzje profilu (kategoria × źródło) → `block` kończy wywołanie.
4. Transformacja (`pseudonymize`/`mask`) → wywołanie modelu.
5. Odpowiedź: przywrócenie pseudonimów, skan wyjścia (`audit`), zwrot do aplikacji.
6. Do SaaS: kategorie, liczby, akcje, wersja profilu i detektora — bez wartości.

### 8.6 Doraźnie, do czasu Local Gateway

Zgłoszenia z pierwszego wdrożenia (CRM-3 na `audit`, bez maskowania roli `system`, odrzucanie terminów
technicznych) to łatki na model jednego przełącznika. Rekomendacja: tylko minimalna poprawka przywracająca
działanie analizatora rozmów (rola `system` bez transformacji + lista terminów technicznych); całość według
§8.2–8.5 w etapie 1 planu — wspólny kod bramki hostowanej i Local Gateway.

## 9. Nadzór człowieka bez wysyłania treści (D6)

Problem: osoba nadzorująca musi zobaczyć treść, której SaaS nie ma. Dziś API niczego nie wykonuje po
zatwierdzeniu (aplikacja odpytuje o decyzję), więc wystarczy **pokazać treść** — nie trzeba jej przenosić.

| Wariant | Jak | Plusy | Minusy |
|---|---|---|---|
| **A. Strona podglądu w LGW** | panel SaaS pokazuje metadane i link „Pokaż treść” → strona serwowana przez LGW w sieci klienta; dostęp krótkim tokenem podpisanym przez platformę (RS256, odbiorca = ta bramka, 5 min) | działa wszędzie, zero instalacji, treść nie dotyka SaaS | przełączanie kart; certyfikat TLS dla adresu wewnętrznego |
| **B. Dodatek do przeglądarki** | instalowany przez IT klienta (Intune/GPO); na stronie panelu doczytuje treść z LGW i wstawia w widok sprawy | najlepsze doświadczenie; omija ograniczenia przeglądarek dla stron publicznych sięgających do sieci prywatnej | trzy przeglądarki, publikacja w sklepach / dystrybucja firmowa, utrzymanie |
| **C. Panel SaaS pobiera treść bezpośrednio z LGW** (JS w przeglądarce, CORS) | jak B bez dodatku | brak instalacji | Chrome blokuje stopniowo dostęp stron publicznych do adresów prywatnych (Private Network Access) — kruche |

**Rekomendacja:** etap 1 — **A** (prosty, niezależny od przeglądarki); etap 2 — **B** dla klientów z dużym
wolumenem nadzoru. C odrzucony ze względu na PNA. Decyzja (zatwierdź/odrzuć) zawsze zapisywana w SaaS
(rozliczalność), LGW pobiera ją kanałem poleceń.

**Offline:** agent wysokiego ryzyka (wymaga nadzoru) bez łączności → 503 (sprawy nie da się rozpatrzyć);
pozostali agenci działają na ostatniej konfiguracji (D4).

## 10. Zachowanie offline (D4) — parametry

| Sytuacja | Zachowanie |
|---|---|
| Brak łączności < `max_stale` (D10: parametr organizacji, domyślnie 7 dni, zmienia administrator) | pełna obsługa na ostatnim pakiecie, outbox rośnie, alarm w SaaS po 15 min braku heartbeat |
| Brak łączności > `max_stale` | konfigurowalne: działaj dalej (domyślnie) albo odrzucaj (dla klientów wymagających fail-closed) |
| Klucz API unieważniony w SaaS, bramka offline | działa do odświeżenia pakietu — znane ograniczenie; skraca je krótki interwał pobierania |
| Wyłącznik organizacji (kill switch) | stosowany przy najbliższym pobraniu pakietu lub przez pakiet awaryjny |
| Pakiet uszkodzony / zły podpis | odrzucony, bramka zostaje na poprzednim |

## 11. Zmiany w platformie (SaaS)

- Tabele: `gateways` (organizacja, klucz publiczny, wersje, ostatni kontakt, stan outboxu),
  `gateway_commands`, źródło zdarzeń w `audit_log` (`gateway_id`, `seq`). RLS jak dla pozostałych tabel organizacji.
- `/edge/v1/*` w API (lub osobna mała usługa `edge`) — uwierzytelnianie podpisem bramki, nie JWT.
- Generator pakietu konfiguracji z istniejących tabel + podpis kluczem platformy (klucz prywatny w Key Vault,
  klucz programowy w Key Vault Standard — D21; podpis operacją Key Vault, bez wyjmowania klucza).
- Import zdarzeń → `audit_log` / `oversight_queue`; API publikuje zdarzenia live feed po imporcie (dziś robi to
  bramka przez wspólny Redis). Pętla TTL nadzoru przechodzi z bramki do API.
- Panel: zakładka „Bramki” (rejestracja, stan, wersje, polecenia, pakiety awaryjne, pakiet wdrożeniowy),
  „Pokaż treść” w nadzorze (wariant A).
- Zasada „modele platformy tylko dla demo” bez zmian; klucze dostawców klienta w LGW **nigdy** nie trafiają do SaaS
  — klient wpisuje je lokalnie (plik `.env`, Docker secret albo odwołanie do swojego Key Vault przez tożsamość VM).
- **Bez kluczy w ogóle (Azure):** LGW na VM w Azure może wołać Azure OpenAI klienta tożsamością zarządzaną VM
  (rola „Cognitive Services OpenAI User”). Sprawdzone 2026-12-02: LiteLLM 1.55 w obrazie bramki przyjmuje
  `azure_ad_token_provider`; potrzebny dodatkowo pakiet `azure-identity` (`ManagedIdentityCredential` +
  `get_bearer_token_provider`). Provider w pakiecie konfiguracji ma wtedy tryb uwierzytelniania `managed_identity`.

## 12. Bezpieczeństwo — model zagrożeń (skrót)

| Zagrożenie | Ochrona |
|---|---|
| Przejęcie platformy GovAI → przekierowanie ruchu klienta | podpisy pakietów + lokalnie przypięta lista dozwolonych dostawców; brak połączeń przychodzących |
| Wyciek bazy SaaS | brak treści i kluczy dostawców; skróty HMAC kluczem organizacji |
| Podszycie się pod bramkę (fałszywe metadane) | podpis każdego żądania kluczem bramki, rejestracja tokenem jednorazowym |
| Phishing „pakietem” | pakiety tylko deklaratywne i podpisane; brak wykonywania skryptów |
| Utrata metadanych przy awarii | outbox z sekwencją i potwierdzeniami; alarm o lukach w sekwencji |
| Manipulacja lokalnym dziennikiem treści | łańcuch skrótów z kotwicami w SaaS |

## 13. Plan etapów (szacunek orientacyjny)

| Etap | Zakres | Wynik |
|---|---|---|
| 0 | Decyzje z §15, nazwa produktu, model licencyjny | — |
| 1 | **Profile PII według celu (§8)**: kategorie, źródła, akcje z odwracalną pseudonimizacją, detektory z walidacją, korpus testowy i tryb cienia; **higiena metadanych w obecnej bramce** (lista dozwolonych pól, bez treści w kolejce nadzoru i błędach, HMAC, pseudonimizacja) + abstrakcje `ConfigSource`/`EventSink` + obraz wieloetapowy | korzyść od razu dla wersji hostowanej |
| 2 | Platforma: `gateways`, `/edge/v1` (rejestracja, pakiet, polecenia, import), podpis pakietów, panel „Bramki” | SaaS gotowy na LGW |
| 3 | LGW: tryb pakietowy, outbox, CLI, paczki **compose (VM) i Helm (Kubernetes)**, podpis obrazu, przypięta lista dostawców | instalowalna bramka na VM i w Kubernetes |
| 4 | Nadzór wariant A, lokalny dziennik treści z kotwicami | pełny nadzór bez treści w SaaS |
| 5 | **Pilotaż u pierwszego klienta** (jego Kubernetes, Helm; dostęp do jego zasobu AI prywatnie) — porównanie z bramką hostowaną, przełączenie, wycofanie bramki hostowanej; demo GovAI na własnym LGW | pierwsze wdrożenie produkcyjne |
| 6 | Metryki (Prometheus), narzędzia AI pracowników (§16), on-premise Core | skala |

## 14. Ryzyka projektu

- Okres przejściowy (bramka hostowana + LGW) — krótki, z jednym kodem i testami kontraktowymi adapterów; po pilotażu bramka hostowana wycofana (D9).
- Wersjonowanie: SaaS musi obsługiwać kilka wersji LGW naraz (pakiet z numerem schematu, zgodność wstecz N-2).
- Wsparcie u klienta bez dostępu do jego sieci — stąd `diagnostics` (zbiorcze, bez treści) i jasny heartbeat.
- Opóźnienie dashboardu i live feedu o interwał wysyłki metadanych (sekundy).

## 15. Pytania — odpowiedzi (Adam, 2026-12-03)

| # | Pytanie | Odpowiedź |
|---|---|---|
| 1 | Bramka hostowana dla klientów? | Nie — jedna architektura, LGW zawsze u klienta, także demo (D9) |
| 2 | `max_stale` | parametr organizacji, domyślnie 7 dni, zmienia administrator (D10) |
| 3 | Lokalny dziennik treści | domyślnie włączony (D11) |
| 4 | Zdalne aktualizacje obrazu | nie; zdalnie tylko konfiguracja, wersje jako paczki (D12); hosting VM **lub** Kubernetes klienta |
| 5 | Rejestr obrazu | publiczny, z podpisem i przypięciem skrótu (D13, §5.1) |
| 6 | Uwierzytelnianie | klucze dostawców; narzędzia AI pracowników — §16 (D14) |
| 7 | Nadzór | wariant A docelowo (D15) |
| 8 | Kto ustala profil PII | administrator organizacji (D16) |
| 9 | Korpus PII | tylko dane syntetyczne; łatwy start (D17) |

Nowe pytania z §16 i §17 — na końcu dokumentu.

## 16. Narzędzia AI pracowników — koncepcja modułu (D19: realizacja po pilotażu LGW)

### 16.1 Cel i wartość

LGW obejmuje ruch API aplikacji. Pracownicy używają też narzędzi „z półki” (Claude, ChatGPT, Microsoft 365
Copilot, Gemini, GitHub Copilot, Cursor…), które łączą się bezpośrednio z dostawcą. Moduł daje organizacji:

- **inwentarz faktycznie używanych narzędzi AI** (także niedopuszczonych — „shadow AI”) → propozycje wpisów do
  rejestru systemów AI (obowiązki podmiotu stosującego, art. 26 AI Act);
- **kto używa** → podstawa programu kompetencji w zakresie AI (art. 4 AI Act: kto korzysta, a nie przeszedł szkolenia);
- **ile i jakimi modelami** (koszt, licencje nieużywane, model/region dostawcy) → decyzje zakupowe i RODO (transfery);
- **sygnały ryzyka bez treści** (np. flagi jailbreak/wstrzyknięcia, trafienia DLP z narzędzi klienta) → raport zgodności.

Zasada nadrzędna (D1): **do GovAI trafiają wyłącznie metadane** — moduł nie korzysta z API zwracających treść rozmów.

### 16.2 Architektura: konektory w LGW

```
 SIEĆ / TENANT KLIENTA                                         GovAI Core (SaaS)
 ┌────────────────────────────────────────────────┐          ┌────────────────────────────┐
 │ LGW ── konektory (pull, okresowo):              │ metadane │ Inwentarz narzędzi AI      │
 │   Microsoft Graph / Purview / Defender / Entra  │─────────▶│  → propozycje do rejestru  │
 │   Anthropic (Analytics, Activity Feed, Usage)   │ (pseudon.│ Użytkownicy × narzędzia    │
 │   OpenAI (Compliance: audit/auth, Cost API)     │  e-mail) │  → kompetencje AI (art. 4) │
 │   Google Reports, GitHub Metrics, Cursor        │          │ Koszty, licencje, modele   │
 │ poświadczenia tylko do odczytu — w sekretach    │          │ Sygnały ryzyka (liczniki)  │
 │ klienta; lista dozwolonych endpointów i pól     │          └────────────────────────────┘
 └────────────────────────────────────────────────┘
```

- Konektor = moduł LGW z **listą dozwolonych endpointów i pól** (nie da się go skonfigurować na endpoint z treścią)
  i walidacją zakresu klucza przy konfiguracji, gdy dostawca to umożliwia.
- Poświadczenia administracyjne **tylko u klienta** (sekrety LGW / Key Vault klienta), wyłącznie odczyt, rotacja;
  dostawcy logują użycie tych API — klient widzi, co LGW pobierał.
- Adresy e-mail i IP to dane osobowe: LGW pseudonimizuje je (HMAC kluczem organizacji) przed wysłaniem; mapowanie
  na osoby — w panelu klienta przez katalog organizacji (opcjonalnie), nie w SaaS.
- Pobieranie ciągłe tam, gdzie dostawca krótko trzyma dane (OpenAI Compliance Logs — 30 dni, Entra — 30 dni).

### 16.3 Źródła (rozpoznanie 2026-12-03 — szczegóły i odnośniki w dokumentacji dostawców)

| Dostawca | Mechanizm (bez treści) | Daje | Wymaga |
|---|---|---|---|
| **Microsoft** | Entra sign-in logs | logowania SSO do aplikacji AI (ChatGPT, Claude…) | Entra P1/P2, `AuditLog.Read.All` |
| | Defender for Cloud Apps — wykrywanie (kategoria Generative AI, >1000 aplikacji) | jakie aplikacje AI, ilu użytkowników, ruch | Defender for Cloud Apps + zasilanie danymi; API Graph w wersji beta |
| | Graph — raporty użycia Copilota | liczba promptów i dni aktywności per użytkownik (licencjonowani) | `Reports.Read.All` |
| | Purview Audit (`CopilotInteraction`, `AIAppInteraction`) | kto, aplikacja, model, flagi jailbreak/XPIA — **bez tekstu promptu** | Audit Standard; aplikacje spoza Microsoftu — opłata za rekord |
| **Anthropic** | Enterprise Analytics API | dzienne metryki per użytkownik (rozmowy, Claude Code, aktywni, licencje) | plan Enterprise, klucz `read:analytics` |
| | Compliance API — **tylko Activity Feed** | zdarzenia (kto, typ, czas) | Enterprise, zakres `read:compliance_activities` (bez endpointów treści) |
| | Usage & Cost / Claude Code Analytics (Admin API) | tokeny, koszt, model per klucz/użytkownik | organizacja API (nie Team) |
| **OpenAI** | Compliance Logs — **tylko kategorie audit/auth** | logowania, zmiany administracyjne | ChatGPT Enterprise/Edu, klucz bez zakresu treści |
| | Cost API / analityka kredytów; Admin API platformy | koszt per użytkownik/model; koszty i audyt API | Enterprise / organizacja API |
| **Google** | Reports API (`gemini_in_workspace_apps`) | kto, aplikacja, akcja Gemini | edycje Workspace z Gemini, delegacja domenowa |
| **GitHub** | Copilot Usage Metrics + zarządzanie licencjami | aktywność per użytkownik, funkcja, model, IDE | Copilot Business/Enterprise |
| **Cursor** | Admin API (usage-events) | użytkownik, model, tokeny, koszt | plan Teams/Enterprise |
| SWG/CASB klienta | eksport zdarzeń aplikacji GenAI (Netskope, Zscaler) | wykrywanie | narzędzie klienta |

**Wyłączone z zasady:** endpointy treści Anthropic Compliance API, OpenAI conversation/app/Codex logs, Google
Vault, Purview eDiscovery / DSPM z przechwytywaniem treści, **Perplexity Audit Logs** (zawsze zawierają fragment
treści — dla Perplexity tylko Analytics API).

### 16.4 Ochrona w przeglądarce (później)

Dodatek przeglądarkowy (ten sam kanał co rozważany wcześniej dla nadzoru) z lokalnym skanem PII silnikiem LGW:
ostrzeżenie/blokada wklejenia danych osobowych do czatu AI; do SaaS tylko zdarzenie (narzędzie, kategoria, akcja).
Alternatywa dla klientów Microsoft: Purview DSPM for AI (rozszerzenie Purview) — wtedy GovAI pobiera z Purview
same zdarzenia/flagi, bez treści.

### 16.5 Kolejność i zakres pierwszej wersji modułu

1. **Microsoft** (najczęstszy u klientów): Entra sign-ins + Defender for Cloud Apps + raporty Copilota + Purview Audit.
2. **Anthropic** i **OpenAI** (plany Enterprise): analityka + zdarzenia bez treści + koszty.
3. GitHub, Google, Cursor.
4. Narzędzia z konfigurowalnym adresem API (asystenci deweloperscy) — przez LGW jak aplikacje.
5. Dodatek przeglądarkowy.

Ograniczenia do komunikacji z klientem: pełne API zwykle tylko w planach Enterprise (Team/Business — głównie
panele i CSV; LGW może przyjąć import CSV), część funkcji Microsoft płatna dodatkowo, dane z opóźnieniem
(godziny–doba), konta prywatne pracowników widoczne tylko przez wykrywanie sieciowe.

## 17. Demo GovAI na własnym LGW (D9)

- Organizacja demo ma własny LGW wdrożony w infrastrukturze GovAI (np. Container Apps — „środowisko kontenerowe
  klienta”), zarejestrowany i sterowany jak u każdego klienta.
- Modele demo (dzisiejsze klucze platformy) są **kluczami dostawców tego LGW**, nie platformy — zasada „modele
  platformy tylko dla klasyfikatora i demo” staje się naturalna: klasyfikator AI Act zostaje w Core, a demo to
  zwykła organizacja z własnymi kluczami.
- Demo pokazuje dokładnie to, co klient dostanie: instalacja paczką, rejestracja, metadane w panelu, nadzór
  wariantu A, PII według profilu.

## 18. Wdrożenia LGW per klient — magazyn konfiguracji i proces aktualizacji

### 18.1 Problem

Każde wdrożenie LGW (i Core on-premise) jest uzgadniane z klientem osobno: VM czy Kubernetes, przestrzeń nazw,
reguły sieci, wejście (Ingress/Service), certyfikat TLS, tożsamość do zasobów AI (klucz, tożsamość zarządzana,
workload identity), lustro rejestru obrazów, proxy wychodzące, zasoby, liczba środowisk. Żeby przygotować
aktualizację, GovAI musi wiedzieć **co, gdzie i w jakiej konfiguracji jest zainstalowane** — bez dostępu do
infrastruktury klienta (D3, D12).

### 18.2 Trzy warstwy

| Warstwa | Co | Gdzie | Kto zmienia |
|---|---|---|---|
| **Szablon wydania** | wykres Helm i compose dla danej wersji LGW/Core + **schemat wartości** (JSON Schema) + migracje wartości między wersjami + notatki wydania | repozytorium GovAI (publiczne — bez danych klientów), wydanie podpisane | GovAI |
| **Profil wdrożenia klienta** | uzgodnione wartości per organizacja × środowisko (bez sekretów — tylko odwołania), odstępstwa od standardu z uzasadnieniem i akceptacją, okno zmian, kontakty techniczne | **Core** (baza SaaS, RLS per organizacja), historia niezmienna | GovAI (inżynier wdrożeń) + akceptacja administratora klienta |
| **Stan rzeczywisty** | zainstalowana wersja, skrót obrazu, wersja szablonu, skrót profilu, wersja pakietu konfiguracji, platforma (K8s/VM) | raportowany przez LGW w heartbeat | LGW (automatycznie) |

Paczka instalacyjna = **szablon wydania + profil klienta**, renderowana deterministycznie (ten sam profil + ta sama
wersja → ten sam skrót). Dzięki temu Core wykrywa **dryf**: skrót profilu zgłaszany przez LGW ≠ skrót ostatniej
dostarczonej paczki → ktoś zmienił wdrożenie ręcznie (alarm w panelu, nie blokada).

### 18.3 Model danych w Core (szkic)

| Tabela | Najważniejsze pola |
|---|---|
| `lgw_deployment_profiles` | organizacja, środowisko (`prod`, `test`…), cel (`k8s-helm` / `vm-compose` / `aca`), `values` (JSONB, walidowane schematem wersji), `deviations` (lista: pole, wartość standardowa, uzgodniona, uzasadnienie, kto zaakceptował), wersja profilu, okno zmian |
| `lgw_profile_history` | niezmienna historia zmian profilu (kto, kiedy, różnica) |
| `lgw_releases` | wersja, skrót obrazu, podpis, wersja schematu wartości, minimalna wersja Core, migracje wartości, notatki |
| `lgw_rollouts` | profil × wydanie → skrót paczki, status (`prepared` → `delivered` → `installed` / `failed` / `rolled_back`), czas dostarczenia, potwierdzenie z heartbeat |

Sekrety nigdy w profilu: tylko odwołania (`keyvault://…`, nazwa Kubernetes Secret, zmienna środowiskowa).

### 18.4 Standard narzucany (ad3) — odstępstwa tylko jawnie w profilu

**Kubernetes (Helm):**
- osobna przestrzeń nazw (domyślnie `govai`), Pod Security „restricted”, użytkownik nie-root, system plików tylko
  do odczytu poza wolumenem stanu, limity zasobów, PodDisruptionBudget;
- **NetworkPolicy domyślnie „zabroń”**: wejście tylko z wskazanych przestrzeni nazw aplikacji klienta; wyjście tylko
  do DNS, punktów końcowych dostawców AI z przypiętej listy (§5) i `edge.govai.pl`. Uwaga: standardowa
  NetworkPolicy działa na adresach IP, nie nazwach — dla wyjścia po nazwach domen profil wskazuje mechanizm klienta
  (Azure Firewall / zapora w hubie, Cilium z politykami FQDN, proxy wychodzące);
- stan (outbox, dziennik treści, tożsamość bramki) na **trwałym wolumenie**: StatefulSet, każda replika z własnym
  wolumenem i własną tożsamością bramki (każda replika = osobna bramka w Core, wspólny profil);
- obraz po skrócie, opcjonalnie z lustra rejestru klienta; tożsamość do Azure OpenAI przez workload identity.

**VM (compose):** systemd, zapora (wyjście jak wyżej), rotacja logów, osobny dysk na wolumen stanu, kopia zapasowa
wolumenu (outbox + tożsamość) — opis w paczce.

### 18.5 Proces aktualizacji

1. Wydanie nowej wersji (CI GovAI): obraz + podpis + schemat wartości + migracje + notatki → `lgw_releases`.
2. Dla każdego profilu: migracja wartości do nowego schematu, walidacja, render paczki, **różnica względem
   zainstalowanej** (manifesty/compose + istotne zmiany zachowania), ocena ryzyka (np. zmiana NetworkPolicy).
3. Akceptacja (inżynier GovAI; dla odstępstw — administrator klienta) → paczka podpisana → `delivered`.
4. Dostarczenie — wariant uzgodniony w profilu:
   - **GitOps** (klient ma ArgoCD/Flux — np. repozytorium wartości per środowisko): pull request do repozytorium
     klienta z nową wersją wykresu i wartościami — klient scala swoim procesem;
   - **pobranie z panelu** (paczka `.tgz`/`.zip` + instrukcja);
   - **mail/SFTP** dla klientów bez dostępu z zewnątrz.
5. Klient instaluje → LGW zgłasza wersję i skrót profilu → `installed`; brak zgłoszenia w oknie zmian → alarm.
6. Wycofanie: poprzednia paczka zawsze dostępna w panelu (`rolled_back` po zgłoszeniu starszej wersji).

Zgodność wersji: Core obsługuje N-2 wersje LGW (pakiet konfiguracji z numerem schematu) — klient nie musi
aktualizować LGW przy każdym wydaniu Core.

### 18.6 On-premise (ad1)

Ta sama paczka: wykres/compose obejmuje Core (API, panel, baza lub wskazanie bazy klienta) i LGW; profil wdrożenia
ma wtedy cel `onprem` i dodatkowe wartości Core. Proces aktualizacji jak wyżej; heartbeat Core on-premise →
(opcjonalnie) do GovAI wyłącznie dane wersji i licencji, jeśli klient się zgodzi.

## 19. Pytania otwarte

1. ~~On-premise Core~~ — **ta sama paczka** (D18).
2. ~~Narzędzia AI pracowników~~ — **moduł po pilotażu**, koncepcja teraz (D19).
3. ~~Kubernetes klienta~~ — **standard narzucany**, odstępstwa w profilu wdrożenia (D20, §18).
