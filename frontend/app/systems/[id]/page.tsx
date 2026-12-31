'use client';

// Paszport systemu AI: pola zastosowania (rola AI Act, podstawa wysokiego ryzyka, interakcja z osobami,
// generowanie treści, autonomia, data wprowadzenia, jurysdykcje), komponenty (agenci w bramce) z przenoszeniem
// między systemami i historia wersji paszportu. Każda zmiana paszportu = nowa wersja.

import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, AiSystem, AiSystemDetail, AiSystemPassport, Agent } from '@/lib/api';
import { useAuth } from '@/components/AuthProvider';
import { useFormat } from '@/lib/format';
import RiskBadge from '@/components/RiskBadge';
import CoverageBadge from '@/components/CoverageBadge';
import LifecyclePanel, { StageBadge } from '@/components/LifecyclePanel';
import AssessmentPanels from '@/components/AssessmentPanels';
import DiscoveredResourcesPanel from '@/components/DiscoveredResourcesPanel';
import ThreadPanel from '@/components/ThreadPanel';
import ValuePanel from '@/components/ValuePanel';

const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const PANEL = 'bg-navy rounded-lg border border-blue/30';
type Tri = '' | 'yes' | 'no';

type Form = {
  name: string; description: string; business_process: string; owner_name: string; owner_email: string;
  jurisdictions: string; ai_act_role: string; high_risk_basis: string; interacts_with_persons: Tri;
  generates_content: Tri; autonomy: string; placed_on_market_at: string; status: 'active' | 'retired';
};

function toForm(s: AiSystemPassport): Form {
  const tri = (v: boolean | null): Tri => v === null ? '' : v ? 'yes' : 'no';
  return {
    name: s.name, description: s.description ?? '', business_process: s.business_process ?? '',
    owner_name: s.owner_name ?? '', owner_email: s.owner_email ?? '', jurisdictions: s.jurisdictions.join(', '),
    ai_act_role: s.ai_act_role ?? '', high_risk_basis: s.high_risk_basis ?? '',
    interacts_with_persons: tri(s.interacts_with_persons), generates_content: tri(s.generates_content),
    autonomy: s.autonomy ?? '', placed_on_market_at: s.placed_on_market_at ?? '', status: s.status,
  };
}

function toBody(f: Form): Partial<AiSystemPassport> {
  const tri = (v: Tri) => v === '' ? null : v === 'yes';
  const nul = (v: string) => v.trim() === '' ? null : v.trim();
  return {
    name: f.name.trim(), description: nul(f.description), business_process: nul(f.business_process),
    owner_name: nul(f.owner_name), owner_email: nul(f.owner_email),
    jurisdictions: f.jurisdictions.split(/[\s,;]+/).map(x => x.trim().toUpperCase()).filter(Boolean),
    ai_act_role: (nul(f.ai_act_role) as AiSystemPassport['ai_act_role']) ?? null,
    high_risk_basis: (nul(f.high_risk_basis) as AiSystemPassport['high_risk_basis']) ?? null,
    interacts_with_persons: tri(f.interacts_with_persons), generates_content: tri(f.generates_content),
    autonomy: (nul(f.autonomy) as AiSystemPassport['autonomy']) ?? null,
    placed_on_market_at: nul(f.placed_on_market_at), status: f.status,
  };
}

export default function SystemDetailPage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations('systems');
  const tc = useTranslations('common');
  const fmt = useFormat();
  const { user } = useAuth();
  const canEdit = user?.permissions?.includes('agents.registry_edit')
    ?? (user?.role === 'partner' || user?.role === 'it_admin' || user?.role === 'associate');

  const [system, setSystem] = useState<AiSystemDetail | null>(null);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<Form | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedVersion, setSavedVersion] = useState<number | null>(null);
  const [others, setOthers] = useState<Agent[]>([]);
  const [moveId, setMoveId] = useState('');

  const load = useCallback(() => {
    api.aiSystems.get(id).then(s => { setSystem(s); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, [id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!canEdit) return;
    api.agents.list().then(setOthers).catch(() => setOthers([]));
  }, [canEdit]);

  const movable = useMemo(() => {
    const own = new Set((system?.agents ?? []).map(a => a.id));
    return others.filter(a => !own.has(a.id) && a.status !== 'retired');
  }, [others, system]);

  async function save() {
    if (!system || !form) return;
    setSaving(true);
    try {
      const updated = await api.aiSystems.update(system.id, toBody(form));
      setSystem(updated);
      setEditing(false);
      setSavedVersion(updated.passport_version);
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  async function move() {
    if (!system || !moveId) return;
    try {
      setSystem(await api.aiSystems.moveAgent(system.id, moveId));
      setMoveId('');
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  async function remove() {
    if (!system || !confirm(t('detail.deleteConfirm', { name: system.name }))) return;
    try {
      await api.aiSystems.delete(system.id);
      window.location.href = '/systems';
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  if (error) return <div className="text-red-400 text-sm">{error}</div>;
  if (!system) return <div className="text-mgray animate-pulse">{t('loading')}</div>;

  const label = (ns: 'role' | 'basis' | 'autonomy', v: string | null) => t(`${ns}.${v ?? 'unknown'}`);
  const yesNo = (v: boolean | null) => t(`yesNo.${v === null ? 'unknown' : v ? 'yes' : 'no'}`);
  const F = (k: keyof Form) => form ? form[k] as string : '';
  const set = (k: keyof Form, v: string) => setForm(f => f ? { ...f, [k]: v } : f);

  return (
    <div className="space-y-6">
      <Link href="/systems" className="text-sm text-teal hover:underline">{t('detail.back')}</Link>
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">{system.name}</h1>
          <div className="flex flex-wrap items-center gap-2 mt-1 text-sm text-mgray">
            {system.risk_level && <RiskBadge level={system.risk_level} />}
            <CoverageBadge coverage={system.coverage} />
            <StageBadge stage={system.lifecycle_stage} />
            <span>{t('fields.jurisdictions')}: {system.effective_jurisdictions.join(', ')}{system.jurisdictions.length === 0 && ` ${t('inherited')}`}</span>
            <span>· {t('detail.versionLabel', { version: system.passport_version })}</span>
            <span>· {t(`status.${system.status}`)}</span>
          </div>
        </div>
        {canEdit && !editing && (
          <div className="flex gap-2">
            {system.agents_total === 0 && (
              <button onClick={remove} className="px-3 py-2 text-sm text-red-300 border border-red-400/40 rounded-lg hover:bg-red-500/10">{t('detail.delete')}</button>
            )}
            <button onClick={() => { setForm(toForm(system)); setEditing(true); setSavedVersion(null); }}
              className="px-4 py-2 bg-teal text-dark text-sm font-semibold rounded-lg hover:bg-teal/90">{t('detail.edit')}</button>
          </div>
        )}
      </div>
      {savedVersion && <div className="text-green-400 text-sm">{t('detail.saved', { version: savedVersion })}</div>}

      {/* Paszport */}
      <div className={`${PANEL} p-5`}>
        <h2 className="text-sm font-semibold text-white mb-4">{t('detail.passport')}</h2>
        {!editing ? (
          <dl className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-3 text-sm">
            {([
              ['description', system.description], ['business_process', system.business_process],
              ['owner_name', system.owner_name], ['owner_email', system.owner_email],
              ['ai_act_role', label('role', system.ai_act_role)], ['high_risk_basis', label('basis', system.high_risk_basis)],
              ['interacts_with_persons', yesNo(system.interacts_with_persons)], ['generates_content', yesNo(system.generates_content)],
              ['autonomy', label('autonomy', system.autonomy)],
              ['placed_on_market_at', system.placed_on_market_at ? fmt.date(system.placed_on_market_at) : null],
            ] as [string, string | null][]).map(([k, v]) => (
              <div key={k}>
                <dt className="text-xs uppercase tracking-wider text-mgray">{t(`fields.${k}`)}</dt>
                <dd className="text-white mt-0.5">{v || <span className="text-mgray">—</span>}</dd>
              </div>
            ))}
          </dl>
        ) : form && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm text-mgray">
            <label className="space-y-1 md:col-span-2"><span>{t('fields.name')}</span><input value={F('name')} onChange={e => set('name', e.target.value)} className={INPUT} maxLength={200} /></label>
            <label className="space-y-1 md:col-span-2"><span>{t('fields.description')}</span><textarea value={F('description')} onChange={e => set('description', e.target.value)} rows={3} className={INPUT} /></label>
            <label className="space-y-1"><span>{t('fields.business_process')}</span><input value={F('business_process')} onChange={e => set('business_process', e.target.value)} className={INPUT} /></label>
            <label className="space-y-1"><span>{t('fields.jurisdictions')}</span><input value={F('jurisdictions')} onChange={e => set('jurisdictions', e.target.value)} className={INPUT} placeholder="EU, PL" /><span className="block text-xs text-mgray/70">{t('fields.jurisdictionsHelp')}</span></label>
            <label className="space-y-1"><span>{t('fields.owner_name')}</span><input value={F('owner_name')} onChange={e => set('owner_name', e.target.value)} className={INPUT} /></label>
            <label className="space-y-1"><span>{t('fields.owner_email')}</span><input value={F('owner_email')} onChange={e => set('owner_email', e.target.value)} className={INPUT} /></label>
            <label className="space-y-1"><span>{t('fields.ai_act_role')}</span>
              <select value={F('ai_act_role')} onChange={e => set('ai_act_role', e.target.value)} className={INPUT}>
                <option value="">{t('role.unknown')}</option>{['provider', 'deployer', 'both'].map(v => <option key={v} value={v}>{t(`role.${v}`)}</option>)}
              </select></label>
            <label className="space-y-1"><span>{t('fields.high_risk_basis')}</span>
              <select value={F('high_risk_basis')} onChange={e => set('high_risk_basis', e.target.value)} className={INPUT}>
                <option value="">{t('basis.unknown')}</option>{['annex_i', 'annex_iii', 'none'].map(v => <option key={v} value={v}>{t(`basis.${v}`)}</option>)}
              </select></label>
            <label className="space-y-1"><span>{t('fields.interacts_with_persons')}</span>
              <select value={F('interacts_with_persons')} onChange={e => set('interacts_with_persons', e.target.value)} className={INPUT}>
                <option value="">{t('yesNo.unknown')}</option><option value="yes">{t('yesNo.yes')}</option><option value="no">{t('yesNo.no')}</option>
              </select></label>
            <label className="space-y-1"><span>{t('fields.generates_content')}</span>
              <select value={F('generates_content')} onChange={e => set('generates_content', e.target.value)} className={INPUT}>
                <option value="">{t('yesNo.unknown')}</option><option value="yes">{t('yesNo.yes')}</option><option value="no">{t('yesNo.no')}</option>
              </select></label>
            <label className="space-y-1"><span>{t('fields.autonomy')}</span>
              <select value={F('autonomy')} onChange={e => set('autonomy', e.target.value)} className={INPUT}>
                <option value="">{t('autonomy.unknown')}</option>{['assist', 'recommend', 'act'].map(v => <option key={v} value={v}>{t(`autonomy.${v}`)}</option>)}
              </select></label>
            <label className="space-y-1"><span>{t('fields.placed_on_market_at')}</span><input type="date" value={F('placed_on_market_at')} onChange={e => set('placed_on_market_at', e.target.value)} className={INPUT} /></label>
            <label className="space-y-1"><span>{t('fields.status')}</span>
              <select value={F('status')} onChange={e => set('status', e.target.value)} className={INPUT}>
                <option value="active">{t('status.active')}</option><option value="retired">{t('status.retired')}</option>
              </select></label>
            <div className="md:col-span-2 flex justify-end gap-2 pt-2">
              <button onClick={() => setEditing(false)} className="px-4 py-2 text-sm text-mgray hover:text-white">{t('detail.cancel')}</button>
              <button onClick={save} disabled={saving || !F('name').trim()}
                className="px-4 py-2 text-sm bg-teal text-dark font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50">
                {saving ? t('detail.saving') : t('detail.save')}
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Komponenty */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('detail.components')}</h2></div>
        {system.agents.length === 0 ? (
          <p className="p-4 text-sm text-mgray">{t('detail.noAgents')}</p>
        ) : (
          <table className="w-full text-sm">
            <tbody className="divide-y divide-blue/20">
              {system.agents.map(a => (
                <tr key={a.id}>
                  <td className="px-4 py-2"><Link href={`/agents/${a.id}`} className="text-white hover:text-teal">{a.name}</Link></td>
                  <td className="px-4 py-2"><RiskBadge level={a.risk_level} /></td>
                  <td className="px-4 py-2 text-mgray text-xs">{tc(`agentStatus.${a.status}`)}</td>
                  <td className="px-4 py-2 text-mgray text-xs">{a.model_id}</td>
                  <td className="px-4 py-2 text-mgray text-xs">PII: {a.pii_mode ?? '—'}{a.has_pii_profile ? ' + profil' : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {canEdit && movable.length > 0 && (
          <div className="p-4 border-t border-blue/20 flex flex-wrap items-end gap-2">
            <label className="flex-1 min-w-64 text-xs text-mgray space-y-1">
              <span>{t('detail.moveTitle')}</span>
              <select value={moveId} onChange={e => setMoveId(e.target.value)} className={INPUT}>
                <option value="">{t('detail.moveSelect')}</option>
                {movable.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>
            </label>
            <button onClick={move} disabled={!moveId}
              className="px-4 py-2 text-sm text-teal border border-teal/40 rounded-lg hover:bg-teal/10 disabled:opacity-40">{t('detail.move')}</button>
          </div>
        )}
      </div>

      {/* Wersje */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('detail.versions')}</h2></div>
        <ul className="divide-y divide-blue/20 text-sm">
          {system.versions.map(v => (
            <li key={v.version} className="px-4 py-2 flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <span className="text-white font-medium">{t('detail.versionLabel', { version: v.version })}</span>
              <span className="text-mgray text-xs">{fmt.dateTime(v.created_at)}</span>
              <span className="text-mgray text-xs">{v.changed_by_name ?? t('detail.byUnknown')}</span>
              {v.changed_fields.length > 0 && (
                <span className="text-mgray text-xs">{t('detail.changed', { fields: v.changed_fields.map(f => f === 'agents' ? t('fields.agents') : t(`fields.${f}`)).join(', ') })}</span>
              )}
              {v.note === 'material' && <span className="text-xs px-2 py-0.5 rounded bg-orange-500/15 text-orange-300">{t('detail.material')}</span>}
              {v.note && v.note !== 'material' && v.note !== 'created_from_agent' && <span className="text-mgray text-xs">{v.note}</span>}
              {v.version === 1 && v.changed_fields.length === 0 && <span className="text-mgray text-xs">{t('detail.created')}</span>}
            </li>
          ))}
        </ul>
      </div>
      <AssessmentPanels systemId={id} permissions={user?.permissions ?? []} />
      <DiscoveredResourcesPanel systemId={id} />
      <ValuePanel systemId={id} />
      <ThreadPanel objectType="ai_system" objectId={id} />
      <LifecyclePanel systemId={id} canSubmit={!!user?.permissions?.includes('lifecycle.submit')} onChanged={load} />
    </div>
  );
}
