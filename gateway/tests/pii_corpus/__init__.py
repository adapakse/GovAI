"""
Syntetyczny korpus PII (plan local-gateway, E1.5) — pomiar precyzji i czułości detektora
per kategoria, uruchamiany w CI (test_pii_corpus.py); regresja = błąd builda.

Dane wyłącznie syntetyczne (D17): imiona/nazwiska z list, numery generowane z poprawnymi
sumami kontrolnymi, firmy i adresy fikcyjne. Każdy przykład niesie dwie listy:
  expected  — wartości, które detektor MUSI wykryć (dane osobowe do ochrony),
  not_pii   — wartości, które detektor NIE MOŻE oznaczyć (terminy techniczne, dane firm,
              nazwy miast w treści biznesowej) — ich oznaczenie psuje działanie aplikacji.
Generator jest deterministyczny (ziarno), więc wyniki są powtarzalne między buildami.
"""
