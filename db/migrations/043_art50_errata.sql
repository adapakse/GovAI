-- 043: Errata katalogu — oznaczanie treści generowanych przez AI to art. 50 ust. 2 (obowiązek dostawcy:
-- oznakowanie w formacie nadającym się do odczytu maszynowego; motyw 133), nie ust. 4 (obowiązki podmiotu
-- stosującego przy deepfake'ach i tekstach publikowanych w interesie publicznym). Błąd od wydania 001,
-- odnotowany w HANDOFF p. 17, zgłoszony przez Adama 21.12.2026.
--
-- To poprawka naszej pomyłki redakcyjnej, nie zmiana prawa — dlatego migracja danych, a nie pozycja wydania:
-- poprawiamy wiersz EU/1.0 (opublikowany, niezmienny dla panelu) i pozycję EU/2.0 (w przeglądzie) o tym samym
-- kluczu. decl_key (art50_4_ai_labeling) zostaje — jest kluczem deklaracji w agents.compliance_decl i jego zmiana
-- odcięłaby istniejące deklaracje. Idempotentna.

UPDATE ai_act_requirements
   SET article_ref = 'Art. 50 ust. 2',
       requirement_key = 'eu.art_50_ust_2'
 WHERE tenant_id IS NULL
   AND article_ref = 'Art. 50 ust. 4'
   AND requirement_title = 'Oznaczanie treści generowanych przez AI';

-- Komentarz w wydaniu EU/2.0 (jeśli notatka pozycji odwołuje się do ust. 4)
UPDATE ai_act_requirements
   SET quote = NULL
 WHERE tenant_id IS NULL AND requirement_key = 'eu.art_50_ust_2' AND quote = '';
