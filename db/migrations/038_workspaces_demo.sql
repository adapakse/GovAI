-- 038: Widoki ról i dane demo banku (krok 1g przebudowy).
--
-- 1. Zmiana profilu organizacji (law_firm → bank) przez super-admina: role dopisuje trigger z 031, ale szablony
--    bramek akceptacji (034) były seedowane tylko przy INSERT — teraz zmiana profilu przebudowuje szablony
--    (wnioski niosą migawkę bramek, więc stare wnioski nie tracą kontekstu).
-- 2. tenants.demo_dataset — który zestaw danych demonstracyjnych jest w organizacji (NULL | law_firm | bank),
--    żeby reset demo banku usuwał tylko to, co sam posiał.
--
-- Idempotentna.

CREATE OR REPLACE FUNCTION tenants_reseed_approval_templates_trg() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF NEW.profile IS DISTINCT FROM OLD.profile THEN
        DELETE FROM approval_templates WHERE tenant_id = NEW.id;
        PERFORM seed_approval_templates(NEW.id, NEW.profile);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS tenants_reseed_approval_templates ON tenants;
CREATE TRIGGER tenants_reseed_approval_templates AFTER UPDATE OF profile ON tenants
    FOR EACH ROW EXECUTE FUNCTION tenants_reseed_approval_templates_trg();

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS demo_dataset TEXT;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tenants_demo_dataset_check') THEN
        ALTER TABLE tenants ADD CONSTRAINT tenants_demo_dataset_check CHECK (demo_dataset IS NULL OR demo_dataset IN ('law_firm', 'bank'));
    END IF;
END $$;
COMMENT ON COLUMN tenants.demo_dataset IS 'Zestaw danych demonstracyjnych posiany w organizacji (NULL = brak): law_firm | bank (038)';

-- ── Poprawka złożonych FK z ON DELETE SET NULL (032, 037) ────────────────────────────────────────────────────────
-- SET NULL na kluczu złożonym zeruje WSZYSTKIE jego kolumny, więc usunięcie użytkownika/jednostki/systemu/ryzyka
-- próbowało wyzerować tenant_id (NOT NULL) → błąd. PostgreSQL ≥ 15 pozwala wskazać kolumny do wyzerowania.

DO $$ BEGIN
    ALTER TABLE ai_systems DROP CONSTRAINT IF EXISTS ai_systems_tenant_id_owner_user_id_fkey;
    ALTER TABLE ai_systems ADD CONSTRAINT ai_systems_tenant_id_owner_user_id_fkey
        FOREIGN KEY (tenant_id, owner_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (owner_user_id);
    ALTER TABLE ai_systems DROP CONSTRAINT IF EXISTS ai_systems_tenant_id_org_unit_id_fkey;
    ALTER TABLE ai_systems ADD CONSTRAINT ai_systems_tenant_id_org_unit_id_fkey
        FOREIGN KEY (tenant_id, org_unit_id) REFERENCES org_units(tenant_id, id) ON DELETE SET NULL (org_unit_id);
    ALTER TABLE agents DROP CONSTRAINT IF EXISTS agents_ai_system_fkey;
    ALTER TABLE agents ADD CONSTRAINT agents_ai_system_fkey
        FOREIGN KEY (tenant_id, ai_system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE SET NULL (ai_system_id);
    ALTER TABLE remediation_actions DROP CONSTRAINT IF EXISTS remediation_actions_risk_fkey;
    ALTER TABLE remediation_actions ADD CONSTRAINT remediation_actions_risk_fkey
        FOREIGN KEY (tenant_id, risk_id) REFERENCES risks(tenant_id, id) ON DELETE SET NULL (risk_id);
END $$;
