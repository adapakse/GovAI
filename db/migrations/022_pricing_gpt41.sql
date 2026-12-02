-- 022 — Stawki gpt-4.1-mini / gpt-4.1-nano (Azure OpenAI platformy, migracja 020). Bez nich koszt liczony był
-- stawką domyślną (~7× za wysoko) — zawyżone koszty i budżety agentów. USD za 1000 tokenów [wejście, wyjście].
-- Dopisuje tylko brakujące klucze — nie nadpisuje stawek zmienionych w panelu. Idempotentna.
UPDATE app_settings
   SET value = '{"gpt-4.1-mini":[0.0004,0.0016],"gpt-4.1-nano":[0.0001,0.0004]}'::jsonb || value
 WHERE key = 'pricing.model_rates'
   AND NOT (value ? 'gpt-4.1-mini' AND value ? 'gpt-4.1-nano');
