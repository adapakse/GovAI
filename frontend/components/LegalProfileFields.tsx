'use client';

// Profil prawny organizacji (055): typ podmiotu (art. 26 ust. 8, art. 27 AI Act), instytucja finansowa, wielkość
// (art. 11, 63 po Omnibusie). Używany w ustawieniach organizacji (pełny opis) i w panelu platformy (wersja zwarta).
import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, EntityType, OrgLegalProfile, OrgSize } from '@/lib/api';

export const ENTITY_TYPES: EntityType[] = ['public_authority', 'body_governed_by_public_law', 'union_body', 'private_public_service', 'private'];
export const ORG_SIZES: OrgSize[] = ['sme', 'small_mid_cap', 'large'];

type LegalValues = Pick<OrgLegalProfile, 'entity_type' | 'financial_institution' | 'org_size'>;
type Patch = Partial<LegalValues>;

export default function LegalProfileFields({ value, onChange, disabled, compact }: {
  value: LegalValues;
  onChange: (patch: Patch) => void;
  disabled?: boolean;
  compact?: boolean;
}) {
  const t = useTranslations('legalProfile');
  const sel = compact
    ? 'bg-navy border border-blue/30 rounded px-1 py-0.5 text-[11px] text-white'
    : 'bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white w-full';
  const missing = value.entity_type == null || value.org_size == null;

  const entitySelect = (
    <select value={value.entity_type ?? ''} disabled={disabled} className={sel}
      onChange={e => onChange({ entity_type: (e.target.value || null) as EntityType | null })}>
      <option value="">{t('unset')}</option>
      {ENTITY_TYPES.map(x => <option key={x} value={x}>{t(`entityTypes.${x}.label`)}</option>)}
    </select>
  );
  const sizeSelect = (
    <select value={value.org_size ?? ''} disabled={disabled} className={sel}
      onChange={e => onChange({ org_size: (e.target.value || null) as OrgSize | null })}>
      <option value="">{t('unset')}</option>
      {ORG_SIZES.map(x => <option key={x} value={x}>{t(`sizes.${x}.label`)}</option>)}
    </select>
  );
  const finCheckbox = (
    <input type="checkbox" checked={value.financial_institution} disabled={disabled} className="accent-teal"
      onChange={e => onChange({ financial_institution: e.target.checked })} />
  );

  if (compact) {
    return (
      <span className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1" title={t('entityTypeHint')}>
          <span>{t('entityType')}:</span>{entitySelect}
        </label>
        <label className="flex items-center gap-1" title={t('financialInstitutionHint')}>
          {finCheckbox}<span>{t('financialInstitutionShort')}</span>
        </label>
        <label className="flex items-center gap-1" title={t('orgSizeHint')}>
          <span>{t('orgSize')}:</span>{sizeSelect}
        </label>
        {missing && <span className="px-1.5 py-0.5 rounded border border-orange-700 text-orange-300 bg-orange-900/20">{t('missingShort')}</span>}
      </span>
    );
  }

  return (
    <div className="space-y-4">
      {missing && (
        <div className="bg-orange-900/10 border border-orange-700/40 rounded-lg px-4 py-3 text-sm text-orange-300/90">{t('missing')}</div>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        <label className="block space-y-1">
          <span className="text-sm font-semibold text-white">{t('entityType')}</span>
          {entitySelect}
          <span className="block text-xs text-mgray">
            {value.entity_type ? t(`entityTypes.${value.entity_type}.desc`) : t('entityTypeHint')}
          </span>
        </label>
        <label className="block space-y-1">
          <span className="text-sm font-semibold text-white">{t('orgSize')}</span>
          {sizeSelect}
          <span className="block text-xs text-mgray">
            {value.org_size ? t(`sizes.${value.org_size}.desc`) : t('orgSizeHint')}
          </span>
        </label>
      </div>
      <label className="flex items-start gap-2">
        <span className="mt-0.5">{finCheckbox}</span>
        <span>
          <span className="text-sm font-semibold text-white">{t('financialInstitution')}</span>
          <span className="block text-xs text-mgray">{t('financialInstitutionHint')}</span>
        </span>
      </label>
      <p className="text-xs text-mgray/70 italic">{t('borderlineNote')}</p>
    </div>
  );
}

// Sekcja ustawień organizacji: odczyt i zapis /organization/profile (uprawnienie settings.edit).
export function OrganizationLegalProfileSection({ canEdit }: { canEdit: boolean }) {
  const t = useTranslations('legalProfile');
  const [profile, setProfile] = useState<OrgLegalProfile | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { api.organization.profile().then(setProfile).catch(e => setError(String(e))); }, []);

  async function save(patch: Patch) {
    setBusy(true); setError(null);
    try { setProfile(await api.organization.updateProfile(patch)); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  return (
    <section className="bg-navy border border-blue/20 rounded-xl p-5 space-y-3">
      <div>
        <h2 className="text-lg font-semibold text-white">{t('title')}</h2>
        <p className="text-sm text-mgray">{t('subtitle')}</p>
      </div>
      {error && <p className="text-xs text-red-400">{error}</p>}
      {profile && <LegalProfileFields value={profile} onChange={save} disabled={!canEdit || busy} />}
    </section>
  );
}
