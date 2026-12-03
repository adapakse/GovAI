"""Metryki detektora PII na syntetycznym korpusie (E1.5). Progi = stan zmierzony na obecnym
detektorze z marginesem; każda zmiana detektora musi je utrzymać (regresja = błąd builda),
a E1.4 (profile PII, detektory z walidacją) ma je podnieść — wtedy podnosimy progi."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from pii_scanner import PIIScanner
from pii_corpus.generator import corpus
from pii_corpus.metrics import evaluate

# Minimalna czułość per kategoria (udział wykrytych wartości).
# Pomiar 2026-12-03 (detektor po E0): wszystkie kategorie 100% — próg 95% zostawia margines na
# wariancję korpusu, nie na regresję.
RECALL_FLOOR = {cat: 0.95 for cat in ("PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "PL_PESEL", "CREDIT_CARD", "IBAN_CODE", "PL_NIP")}
# Maksymalny udział wartości not_pii (terminy techniczne, NIP, firmy, miasta w treści biznesowej)
# oznaczonych jako PII. Pomiar 2026-12-03: 31,7% — cztery źródła: rola „Handlowiec:” jako osoba,
# miasta w transkrypcjach, NIP firm, nazwy firm/miast w danych z WWW. Obecny detektor nie zna
# kategorii danych firm (docelowo §8.2) — próg odzwierciedla stan i będzie obniżany w E1.4.
# E1.4 (2026-12-03): słownik ról + NIP jako kategoria business_id → 17,7%; reszta to miasta w treści
# biznesowej (LOCATION) — rozstrzyga profil (location: allow w szablonach B2B), nie detektor.
NOISE_CEILING = 0.25


@pytest.fixture(scope="module")
def report():
    rep = evaluate(PIIScanner(), corpus())
    print("\n" + rep.summary())
    if rep.misses:
        print("pominięte (do 15):", *rep.misses[:15], sep="\n  ")
    if rep.noise:
        print("szum (do 15):", *rep.noise[:15], sep="\n  ")
    return rep


@pytest.mark.parametrize("category,floor", sorted(RECALL_FLOOR.items()))
def test_recall_floor(report, category, floor):
    assert report.expected[category] > 0, f"korpus nie zawiera kategorii {category}"
    assert report.recall(category) >= floor, (
        f"{category}: czułość {report.recall(category):.1%} < {floor:.0%}\n" + "\n".join(report.misses[:10]))


def test_noise_ceiling(report):
    assert report.noise_rate() <= NOISE_CEILING, (
        f"szum {report.noise_rate():.1%} > {NOISE_CEILING:.0%}\n" + "\n".join(report.noise[:15]))


def test_system_messages_untouched(report):
    assert report.system_changed == 0
