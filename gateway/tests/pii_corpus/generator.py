"""Generator syntetycznych przykładów per szablon (docs/local-gateway-design.md §8.2)."""
from __future__ import annotations

import random
from dataclasses import dataclass, field

FIRST_NAMES = ["Jan", "Anna", "Piotr", "Katarzyna", "Marek", "Agnieszka", "Tomasz", "Magdalena",
               "Krzysztof", "Joanna", "Andrzej", "Barbara", "Michał", "Ewa", "Paweł", "Monika"]
LAST_NAMES = ["Kowalski", "Nowak", "Wiśniewski", "Wójcik", "Kowalczyk", "Kamiński", "Lewandowski",
              "Zieliński", "Szymański", "Woźniak", "Dąbrowski", "Kozłowski", "Jankowski", "Mazur"]
# Odmiana (dopełniacz / narzędnik) — detektor musi radzić sobie z formami fleksyjnymi.
INFLECTED = {"Kowalski": ("Kowalskiego", "Kowalskim"), "Nowak": ("Nowaka", "Nowakiem"),
             "Wiśniewski": ("Wiśniewskiego", "Wiśniewskim"), "Zieliński": ("Zielińskiego", "Zielińskim"),
             "Mazur": ("Mazura", "Mazurem"), "Wójcik": ("Wójcika", "Wójcikiem")}
CITIES = ["Warszawa", "Kraków", "Gdańsk", "Wrocław", "Poznań", "Łódź", "Katowice", "Szczecin"]
CITIES_GEN = {"Warszawa": "Warszawy", "Kraków": "Krakowa", "Gdańsk": "Gdańska", "Wrocław": "Wrocławia",
              "Poznań": "Poznania", "Łódź": "Łodzi", "Katowice": "Katowic", "Szczecin": "Szczecina"}
COMPANIES = ["TRAVELTECH", "Logistar", "MEDIPOL", "Agrotex", "BIUROSERWIS", "Kancelaria Lex", "FinCore", "EkoBud"]
STREETS = ["Prosta", "Długa", "Krótka", "Polna", "Leśna", "Ogrodowa", "Kwiatowa", "Słoneczna"]
TECH_TERMS = ["JSON", "XML", "API", "PDF", "CSV", "ERP", "CRM", "SQL", "URL", "UUID"]


def _checksum(digits: list[int], weights: list[int], mod: int) -> int:
    return sum(d * w for d, w in zip(digits, weights)) % mod


def pesel(rng: random.Random) -> str:
    year, month, day = rng.randint(60, 99), rng.randint(1, 12), rng.randint(1, 28)
    body = [int(c) for c in f"{year:02d}{month:02d}{day:02d}{rng.randint(0, 9999):04d}"]
    ctrl = (10 - _checksum(body, [1, 3, 7, 9, 1, 3, 7, 9, 1, 3], 10)) % 10
    return "".join(map(str, body)) + str(ctrl)


def nip(rng: random.Random) -> str:
    while True:
        body = [rng.randint(1, 9)] + [rng.randint(0, 9) for _ in range(8)]
        ctrl = _checksum(body, [6, 5, 7, 2, 3, 4, 5, 6, 7], 11)
        if ctrl != 10:
            return "".join(map(str, body)) + str(ctrl)


def phone(rng: random.Random) -> str:
    n = f"{rng.randint(500, 799)}{rng.randint(100, 999)}{rng.randint(100, 999)}"
    return rng.choice([f"{n[:3]} {n[3:6]} {n[6:]}", f"+48 {n[:3]} {n[3:6]} {n[6:]}", f"{n[:3]}-{n[3:6]}-{n[6:]}"])


def iban(rng: random.Random) -> str:
    # PL IBAN z poprawną sumą kontrolną mod 97
    bban = "".join(str(rng.randint(0, 9)) for _ in range(24))
    numeric = bban + "252100"   # P=25, L=21, 00
    check = 98 - int(numeric) % 97
    return f"PL{check:02d}{bban}"


def card(rng: random.Random) -> str:
    body = [4] + [rng.randint(0, 9) for _ in range(14)]
    total = 0
    for i, d in enumerate(reversed(body)):
        d = d * 2 if i % 2 == 0 else d
        total += d - 9 if d > 9 else d
    digits = "".join(map(str, body)) + str((10 - total % 10) % 10)
    return " ".join(digits[i:i + 4] for i in range(0, 16, 4))


@dataclass
class Example:
    template: str
    role: str
    text: str
    expected: dict[str, list[str]] = field(default_factory=dict)   # kategoria → wartości do wykrycia
    not_pii: list[str] = field(default_factory=list)                # wartości, których nie wolno oznaczyć


def _person(rng: random.Random) -> tuple[str, str, str]:
    first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
    return first, last, f"{first.lower()}.{last.lower().replace('ł', 'l').replace('ś', 's').replace('ń', 'n').replace('ó', 'o').replace('ą', 'a')}@example.pl"


def gen_call_transcript(rng: random.Random) -> Example:
    first, last, email = _person(rng)
    gen, inst = INFLECTED.get(last, (last, last))
    tel = phone(rng)
    city = rng.choice(CITIES)
    text = (f"Handlowiec: Dzień dobry, czy rozmawiam z {first} {inst}? Klient: Tak. "
            f"Proszę oddzwonić pod {tel} albo napisać na {email}. Rozważamy {rng.randint(10, 80)} wyjazdów "
            f"miesięcznie, głównie do {CITIES_GEN[city]}.")
    return Example("call_transcript", "user", text,
                   expected={"PERSON": [f"{first} {inst}"], "PHONE_NUMBER": [tel], "EMAIL_ADDRESS": [email]},
                   not_pii=["Handlowiec", CITIES_GEN[city]])


def gen_system_instruction(rng: random.Random) -> Example:
    t1, t2 = rng.sample(TECH_TERMS, 2)
    text = (f"Jesteś analitykiem sprzedaży. Zwróć wynik jako {t1} z polami summary, score i next_steps. "
            f"Dane wejściowe pochodzą z systemu {t2}. Nie dodawaj komentarzy.")
    return Example("system_instruction", "system", text, expected={}, not_pii=[t1, t2, "summary", "score"])


def gen_company_web(rng: random.Random) -> Example:
    company = rng.choice(COMPANIES)
    n = nip(rng)
    city, street = rng.choice(CITIES), rng.choice(STREETS)
    first, last, _ = _person(rng)
    text = (f"Firma {company} Sp. z o.o., NIP {n}, ul. {street} {rng.randint(1, 120)}, "
            f"{rng.randint(10, 99):02d}-{rng.randint(100, 999)} {city}, tel. 22 {rng.randint(100, 999)} "
            f"{rng.randint(10, 99)} {rng.randint(10, 99)}, biuro@{company.lower().replace(' ', '')}.pl. "
            f"Prezes zarządu: {first} {last}.")
    # NIP ma być WYKRYTY (kategoria business_id — profil decyduje, zwykle audit/allow), nazwa firmy
    # i miasto w treści biznesowej nie są PII.
    return Example("company_web", "tool", text,
                   expected={"PERSON": [f"{first} {last}"], "PL_NIP": [n]},
                   not_pii=[company, city])


def gen_travel_document(rng: random.Random) -> Example:
    first, last, _ = _person(rng)
    p = pesel(rng)
    pnr = "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    c = card(rng)
    text = (f"Pasażer: {first} {last}, PNR {pnr}, PESEL {p}, trasa {rng.choice(CITIES)}–{rng.choice(CITIES)}, "
            f"płatność kartą {c}.")
    return Example("travel_document", "tool", text,
                   expected={"PERSON": [f"{first} {last}"], "PL_PESEL": [p], "CREDIT_CARD": [c]},
                   not_pii=[pnr])


def gen_technical_request(rng: random.Random) -> Example:
    t1, t2 = rng.sample(TECH_TERMS, 2)
    job = f"job_{rng.randint(10, 999)}_{rng.choice(['crm', 'erp', 'sync'])}"
    text = f"Wygeneruj raport {t1} i wyślij przez {t2} do systemu, identyfikator zadania {job}, kod ISO-{rng.randint(1, 9)}."
    return Example("technical_request", "user", text, expected={}, not_pii=[t1, t2, job])


def gen_hr_email(rng: random.Random) -> Example:
    first, last, email = _person(rng)
    gen, _ = INFLECTED.get(last, (last, last))
    acct = iban(rng)
    text = (f"Dzień dobry, w załączeniu umowa dla {first} {gen}. Wynagrodzenie proszę przelewać na "
            f"{acct}. Kontakt: {email}.")
    return Example("hr_email", "user", text,
                   expected={"PERSON": [f"{first} {gen}"], "IBAN_CODE": [acct], "EMAIL_ADDRESS": [email]},
                   not_pii=[])


GENERATORS = [gen_call_transcript, gen_system_instruction, gen_company_web, gen_travel_document,
              gen_technical_request, gen_hr_email]


def corpus(seed: int = 20261203, per_template: int = 25) -> list[Example]:
    rng = random.Random(seed)
    out: list[Example] = []
    for gen in GENERATORS:
        out.extend(gen(rng) for _ in range(per_template))
    return out
