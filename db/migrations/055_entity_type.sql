-- 055: Profil prawny organizacji — typ podmiotu, instytucja finansowa, wielkość (zgłoszenie i memorandum kancelarii,
-- 31.12.2026, sekcje 3.2 i 6).
--
-- To NIE jest tenants.profile (profil produktu: szablony ról i bramek). Te pola opisują organizację w rozumieniu
-- prawa i sterują regułami zastosowania wymagań katalogu (catalog_releases → ai_act_requirements.applies_when):
--   entity_type            art. 26 ust. 8 AI Act (organy publiczne, instytucje/organy/jednostki UE — rejestracja w bazie
--                          UE; art. 49 ust. 3 dodaje osoby działające w ich imieniu) i art. 27 (FRIA: podmioty prawa
--                          publicznego oraz podmioty prywatne świadczące usługi publiczne). Rozporządzenie nie definiuje
--                          „organu publicznego”; przypadki graniczne wymagają oceny indywidualnej.
--                          public_authority | body_governed_by_public_law | union_body | private_public_service | private;
--                          NULL = nieustalony (wymagania zależne od typu pokazujemy jako „może dotyczyć”).
--   financial_institution  instytucja finansowa objęta unijnym prawem usług finansowych (art. 26 ust. 5 i 6 AI Act).
--   org_size               sme | small_mid_cap | large; NULL = nieustalona — złagodzenia art. 11 i 63 (Omnibus 2026/1744).
--
-- Istniejące organizacje: NULL / false / NULL (nie zgadujemy). Zapis z kontekstu organizacji przez funkcję SECURITY
-- DEFINER (tenants ma RLS tylko do odczytu dla roli aplikacji), z wpisem w historii ustawień organizacji.
-- Idempotentna.

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS entity_type TEXT;
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS financial_institution BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS org_size TEXT;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tenants_entity_type_check') THEN
        ALTER TABLE tenants ADD CONSTRAINT tenants_entity_type_check CHECK (entity_type IS NULL OR entity_type IN
            ('public_authority', 'body_governed_by_public_law', 'union_body', 'private_public_service', 'private'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tenants_org_size_check') THEN
        ALTER TABLE tenants ADD CONSTRAINT tenants_org_size_check CHECK (org_size IS NULL OR org_size IN
            ('sme', 'small_mid_cap', 'large'));
    END IF;
END $$;

COMMENT ON COLUMN tenants.entity_type IS 'Typ podmiotu wg AI Act (art. 26 ust. 8, art. 27); NULL = nieustalony (055)';
COMMENT ON COLUMN tenants.financial_institution IS 'Instytucja finansowa objęta unijnym prawem usług finansowych (art. 26 ust. 5–6), 055';
COMMENT ON COLUMN tenants.org_size IS 'Wielkość: sme | small_mid_cap | large; NULL = nieustalona (art. 11, 63 po Omnibusie), 055';

-- Zapis profilu prawnego bieżącej organizacji (kontekst organizacji, uprawnienie sprawdza API). Każde pole zmienia
-- się tylko, gdy p_set_* = true — pozwala wyczyścić wartość do NULL. Zmiany do app_settings_audit (historia ustawień).
CREATE OR REPLACE FUNCTION set_tenant_legal_profile(
    p_set_entity BOOLEAN, p_entity_type TEXT,
    p_set_financial BOOLEAN, p_financial BOOLEAN,
    p_set_size BOOLEAN, p_org_size TEXT,
    p_actor UUID
) RETURNS TABLE (entity_type TEXT, financial_institution BOOLEAN, org_size TEXT)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tid UUID := current_tenant_id();
    v_old RECORD;
BEGIN
    IF v_tid IS NULL THEN
        RAISE EXCEPTION 'set_tenant_legal_profile: brak kontekstu organizacji';
    END IF;
    SELECT t.entity_type, t.financial_institution, t.org_size INTO v_old FROM tenants t WHERE t.id = v_tid FOR UPDATE;
    UPDATE tenants t SET
        entity_type = CASE WHEN p_set_entity THEN p_entity_type ELSE t.entity_type END,
        financial_institution = CASE WHEN p_set_financial THEN p_financial ELSE t.financial_institution END,
        org_size = CASE WHEN p_set_size THEN p_org_size ELSE t.org_size END,
        updated_at = NOW()
    WHERE t.id = v_tid;
    IF p_set_entity AND v_old.entity_type IS DISTINCT FROM p_entity_type THEN
        INSERT INTO app_settings_audit (key, old_value, new_value, updated_by, tenant_id)
        VALUES ('organization.entity_type', to_jsonb(v_old.entity_type), COALESCE(to_jsonb(p_entity_type), 'null'::jsonb), p_actor, v_tid);
    END IF;
    IF p_set_financial AND v_old.financial_institution IS DISTINCT FROM p_financial THEN
        INSERT INTO app_settings_audit (key, old_value, new_value, updated_by, tenant_id)
        VALUES ('organization.financial_institution', to_jsonb(v_old.financial_institution), to_jsonb(p_financial), p_actor, v_tid);
    END IF;
    IF p_set_size AND v_old.org_size IS DISTINCT FROM p_org_size THEN
        INSERT INTO app_settings_audit (key, old_value, new_value, updated_by, tenant_id)
        VALUES ('organization.org_size', to_jsonb(v_old.org_size), COALESCE(to_jsonb(p_org_size), 'null'::jsonb), p_actor, v_tid);
    END IF;
    RETURN QUERY SELECT t.entity_type, t.financial_institution, t.org_size FROM tenants t WHERE t.id = v_tid;
END $$;
GRANT EXECUTE ON FUNCTION set_tenant_legal_profile(BOOLEAN, TEXT, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, UUID) TO govai_app;
