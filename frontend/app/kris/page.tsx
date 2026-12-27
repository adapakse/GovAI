'use client';

// Wskaźniki ryzyka KRI (044): „Apetyt na ryzyko” (CRO-04) i „Security centre” (CTO-06) to ta sama strona z filtrem
// kategorii: tabela wskaźników z wartością, progami, statusem i miniaturą trendu; naruszenia do triażu
// (potwierdź / rozwiąż / incydent); formularz własnego KRI. Uprawnienia egzekwuje API (kri.manage, incidents.manage).

import Link from 'next/link';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useAuth } from '@/components/AuthProvider';
import ThreadPanel from '@/components/ThreadPanel';
import { api, AiSystem, Kri, KriBreach, KriCode, KriStatus } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-onaccent font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';
const STATUS_STYLE: Record<string, string> = { ok: 'bg-green-900/60 text-green-300', warn: 'bg-orange-900/40 text-orange-300', critical: 'bg-red-900/60 text-red-300', none: 'bg-gray-500/20 text-mgray' };
const CODES: KriCode[] = ['blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio', 'oversight_pending_age_h', 'actions_overdue', 'evidence_expired', 'high_risk_without_validation'];
const WINDOWS = ['1h', '24h', '7d', '30d'] as const;

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }

function Sparkline({ points }: { points: { value: number; status: KriStatus }[] }) {
  if (points.length < 2) return <span className="text-xs text-mgray">—</span>;
  const max = Math.max(...points.map(p => p.value), 1);
  const w = 72, h = 22;
  const xs = points.map((p, i) => `${(i / (points.length - 1)) * w},${h - (p.value / max) * (h - 2) - 1}`);
  const last = points[points.length - 1];
  return (
    <svg width={w} height={h} aria-hidden="true" className={last.status === 'critical' ? 'text-red-300' : last.status === 'warn' ? 'text-orange-300' : 'text-teal'}>
      <polyline points={xs.join(' ')} fill="none" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export default function KrisPage() {
  const t = useTranslations('kris');
  const fmt = useFormat();
  const { user } = useAuth();
  const can = (p: string) => (user?.permissions ?? []).includes(p);
  const [items, setItems] = useState<Kri[]>([]);
  const [breaches, setBreaches] = useState<KriBreach[]>([]);
  const [canManage, setCanManage] = useState(false);
  const [category, setCategory] = useState('');
  const [breachStatus, setBreachStatus] = useState('open');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<Kri | null>(null);
  const [showNew, setShowNew] = useState(false);
  const [systems, setSystems] = useState<AiSystem[]>([]);
  const [form, setForm] = useState({ code: 'cost_eur' as KriCode, name: '', scope: 'tenant', scope_id: '', time_window: '24h', direction: 'above', warn_threshold: '', critical_threshold: '', anomaly_enabled: true, auto_incident: false });

  const load = useCallback(() => {
    Promise.all([api.kris.overview(category || undefined), api.kris.breaches(breachStatus === 'all' ? undefined : breachStatus, 90), api.kris.list()])
      .then(([ov, br, ls]) => { setItems(ov.items); setBreaches(br.items); setCanManage(ls.can_manage); setError(''); })
      .catch(e => setError(errMsg(e)));
  }, [category, breachStatus]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { api.aiSystems.list().then(setSystems).catch(() => setSystems([])); }, []);

  const run = async (fn: () => Promise<unknown>) => { setBusy(true); setError(''); try { await fn(); load(); } catch (e) { setError(errMsg(e)); } finally { setBusy(false); } };
  const counts = useMemo(() => ({ critical: items.filter(k => k.last_status === 'critical').length, warn: items.filter(k => k.last_status === 'warn').length, open: breaches.filter(b => b.status !== 'resolved').length }), [items, breaches]);

  const saveEdit = () => editing && run(async () => {
    await api.kris.update(editing.id, { name: editing.name, warn_threshold: editing.warn_threshold, critical_threshold: editing.critical_threshold, time_window: editing.time_window,
      direction: editing.direction, anomaly_enabled: editing.anomaly_enabled, anomaly_factor: editing.anomaly_factor, auto_incident: editing.auto_incident, enabled: editing.enabled });
    setEditing(null);
  });
  const createKri = (e: React.FormEvent) => { e.preventDefault(); void run(async () => {
    await api.kris.create({ code: form.code, name: form.name.trim(), scope: form.scope as Kri['scope'], scope_id: form.scope_id || null, time_window: form.time_window as Kri['time_window'],
      direction: form.direction as Kri['direction'], warn_threshold: form.warn_threshold ? Number(form.warn_threshold) : null,
      critical_threshold: form.critical_threshold ? Number(form.critical_threshold) : null, anomaly_enabled: form.anomaly_enabled, auto_incident: form.auto_incident });
    setShowNew(false); setForm({ ...form, name: '', warn_threshold: '', critical_threshold: '' });
  }); };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('subtitle', { critical: counts.critical, warn: counts.warn, open: counts.open })}</p>
        </div>
        <div className="flex items-center gap-2">
          <select value={category} onChange={e => setCategory(e.target.value)} className={INPUT}>
            <option value="">{t('filters.all')}</option>
            {['technical', 'compliance', 'risk'].map(c => <option key={c} value={c}>{t(`category.${c}`)}</option>)}
          </select>
          {canManage && <button type="button" onClick={() => setShowNew(v => !v)} className={BTN_PRIMARY}>{t('newKri')}</button>}
        </div>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      {showNew && canManage && (
        <form onSubmit={createKri} className={`${PANEL} p-4 grid grid-cols-2 md:grid-cols-4 gap-3`}>
          <select value={form.code} onChange={e => setForm({ ...form, code: e.target.value as KriCode })} className={`${INPUT} col-span-2`}>
            {CODES.map(c => <option key={c} value={c}>{t(`codes.${c}`)}</option>)}
          </select>
          <input required minLength={2} value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} placeholder={t('form.name')} className={`${INPUT} col-span-2`} />
          <select value={form.scope} onChange={e => setForm({ ...form, scope: e.target.value, scope_id: '' })} className={INPUT}>
            <option value="tenant">{t('scope.tenant')}</option><option value="system">{t('scope.system')}</option>
          </select>
          {form.scope === 'system' ? (
            <select required value={form.scope_id} onChange={e => setForm({ ...form, scope_id: e.target.value })} className={INPUT}>
              <option value="">{t('form.pickSystem')}</option>
              {systems.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          ) : <div />}
          <select value={form.time_window} onChange={e => setForm({ ...form, time_window: e.target.value })} className={INPUT}>
            {WINDOWS.map(w => <option key={w} value={w}>{t(`window.${w}`)}</option>)}
          </select>
          <select value={form.direction} onChange={e => setForm({ ...form, direction: e.target.value })} className={INPUT}>
            <option value="above">{t('direction.above')}</option><option value="below">{t('direction.below')}</option>
          </select>
          <input type="number" step="any" value={form.warn_threshold} onChange={e => setForm({ ...form, warn_threshold: e.target.value })} placeholder={t('form.warn')} className={INPUT} />
          <input type="number" step="any" value={form.critical_threshold} onChange={e => setForm({ ...form, critical_threshold: e.target.value })} placeholder={t('form.critical')} className={INPUT} />
          <label className="text-xs text-mgray flex items-center gap-2"><input type="checkbox" checked={form.anomaly_enabled} onChange={e => setForm({ ...form, anomaly_enabled: e.target.checked })} />{t('form.anomaly')}</label>
          <label className="text-xs text-mgray flex items-center gap-2"><input type="checkbox" checked={form.auto_incident} onChange={e => setForm({ ...form, auto_incident: e.target.checked })} />{t('form.autoIncident')}</label>
          <div className="col-span-2 md:col-span-4 flex justify-end gap-2">
            <button type="button" onClick={() => setShowNew(false)} className={BTN}>{t('form.cancel')}</button>
            <button type="submit" disabled={busy} className={BTN_PRIMARY}>{t('form.create')}</button>
          </div>
        </form>
      )}

      {/* Wskaźniki */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('indicators')}</h2></div>
        <table className="w-full text-sm">
          <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
            <th className="text-left px-4 py-2">{t('cols.name')}</th><th className="text-left px-4 py-2">{t('cols.scope')}</th>
            <th className="text-right px-4 py-2">{t('cols.value')}</th><th className="text-right px-4 py-2">{t('cols.thresholds')}</th>
            <th className="text-left px-4 py-2">{t('cols.trend')}</th><th className="text-left px-4 py-2">{t('cols.status')}</th>
            <th className="text-right px-4 py-2">{t('cols.breaches30')}</th><th /></tr></thead>
          <tbody className="divide-y divide-blue/10">
            {items.map(k => (
              <tr key={k.id} className={`hover:bg-dark/40 ${k.enabled ? '' : 'opacity-50'}`}>
                <td className="px-4 py-2"><div className="text-white">{k.is_default ? t(`codes.${k.code}`) : k.name}</div><div className="text-xs text-mgray">{t(`category.${k.category}`)} · {t(`window.${k.time_window}`)}{k.is_default ? ` · ${t('default')}` : ''}{k.auto_incident ? ` · ${t('autoIncidentShort')}` : ''}</div></td>
                <td className="px-4 py-2 text-mgray text-xs">{k.scope === 'tenant' ? t('scope.tenant') : k.scope_name ?? k.scope}</td>
                <td className="px-4 py-2 text-right text-white">{k.last_value ?? '—'}{k.unit}</td>
                <td className="px-4 py-2 text-right text-xs text-mgray">{k.warn_threshold ?? '—'} / {k.critical_threshold ?? '—'}{k.unit} {k.direction === 'below' ? '↓' : '↑'}</td>
                <td className="px-4 py-2"><Sparkline points={k.trend ?? []} /></td>
                <td className="px-4 py-2"><span className={`px-2 py-0.5 rounded text-xs font-semibold ${STATUS_STYLE[k.last_status ?? 'none']}`}>{k.last_status ? t(`status.${k.last_status}`) : t('status.none')}</span></td>
                <td className="px-4 py-2 text-right text-mgray">{k.breaches_30d ?? 0}</td>
                <td className="px-4 py-2 text-right">{canManage && <button type="button" onClick={() => setEditing(k)} className={BTN}>{t('edit')}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {items.length === 0 && <div className="p-4 text-sm text-mgray">{t('noneYet')}</div>}
      </div>

      {editing && canManage && (
        <div className={`${PANEL} p-4 grid grid-cols-2 md:grid-cols-4 gap-3`}>
          <div className="col-span-2 md:col-span-4 text-sm font-semibold text-white">{t('editing', { name: editing.is_default ? t(`codes.${editing.code}`) : editing.name })}</div>
          <input value={editing.name} onChange={e => setEditing({ ...editing, name: e.target.value })} className={`${INPUT} col-span-2`} />
          <select value={editing.time_window} onChange={e => setEditing({ ...editing, time_window: e.target.value as Kri['time_window'] })} className={INPUT}>
            {WINDOWS.map(w => <option key={w} value={w}>{t(`window.${w}`)}</option>)}
          </select>
          <select value={editing.direction} onChange={e => setEditing({ ...editing, direction: e.target.value as Kri['direction'] })} className={INPUT}>
            <option value="above">{t('direction.above')}</option><option value="below">{t('direction.below')}</option>
          </select>
          <input type="number" step="any" value={editing.warn_threshold ?? ''} onChange={e => setEditing({ ...editing, warn_threshold: e.target.value === '' ? null : Number(e.target.value) })} placeholder={t('form.warn')} className={INPUT} />
          <input type="number" step="any" value={editing.critical_threshold ?? ''} onChange={e => setEditing({ ...editing, critical_threshold: e.target.value === '' ? null : Number(e.target.value) })} placeholder={t('form.critical')} className={INPUT} />
          <label className="text-xs text-mgray flex items-center gap-2"><input type="checkbox" checked={editing.anomaly_enabled} onChange={e => setEditing({ ...editing, anomaly_enabled: e.target.checked })} />{t('form.anomaly')} (×{editing.anomaly_factor})</label>
          <label className="text-xs text-mgray flex items-center gap-2"><input type="checkbox" checked={editing.auto_incident} onChange={e => setEditing({ ...editing, auto_incident: e.target.checked })} />{t('form.autoIncident')}</label>
          <label className="text-xs text-mgray flex items-center gap-2"><input type="checkbox" checked={editing.enabled} onChange={e => setEditing({ ...editing, enabled: e.target.checked })} />{t('form.enabled')}</label>
          <div className="col-span-2 md:col-span-4 flex justify-end gap-2">
            {!editing.is_default && <button type="button" disabled={busy} onClick={() => run(async () => { await api.kris.delete(editing.id); setEditing(null); })} className={BTN}>{t('delete')}</button>}
            <button type="button" onClick={() => setEditing(null)} className={BTN}>{t('form.cancel')}</button>
            <button type="button" disabled={busy} onClick={saveEdit} className={BTN_PRIMARY}>{t('form.save')}</button>
          </div>
        </div>
      )}

      {/* Naruszenia */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-white">{t('breaches')}</h2>
          <select value={breachStatus} onChange={e => setBreachStatus(e.target.value)} className={INPUT}>
            <option value="open">{t('breachStatus.openAll')}</option><option value="acknowledged">{t('breachStatus.acknowledged')}</option>
            <option value="resolved">{t('breachStatus.resolved')}</option><option value="all">{t('filters.all')}</option>
          </select>
        </div>
        {breaches.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noBreaches')}</div> : (
          <ul className="divide-y divide-blue/10">
            {breaches.map(b => (
              <li key={b.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className={`px-2 py-0.5 rounded text-xs font-semibold ${STATUS_STYLE[b.level]}`}>{b.peak_value}{b.unit}</span>
                <span className="text-white">{t(`codes.${b.code}`)}</span>
                <span className="text-xs text-mgray">{b.kind === 'anomaly' ? t('anomaly', { baseline: b.baseline ?? 0 }) : t('threshold', { threshold: b.threshold ?? 0 })} · {t(`breachStatus.${b.status}`)} · {fmt.dateTime(b.started_at)}{b.ended_at ? ` → ${fmt.dateTime(b.ended_at)}` : ''}</span>
                {b.incident_id && <Link href={`/incidents/${b.incident_id}`} className="text-xs text-teal hover:underline">INC-{String(b.incident_seq ?? 0).padStart(4, '0')}</Link>}
                {b.note && <span className="text-xs text-mgray/70">„{b.note}”</span>}
                {(can('incidents.manage') || can('kri.manage')) && b.status !== 'resolved' && (
                  <span className="ml-auto flex gap-2">
                    {b.status === 'open' && <button type="button" disabled={busy} onClick={() => run(() => api.kris.acknowledge(b.id))} className={BTN}>{t('ack')}</button>}
                    {!b.incident_id && can('incidents.manage') && <button type="button" disabled={busy} onClick={() => run(() => api.kris.toIncident(b.id))} className={BTN}>{t('toIncident')}</button>}
                    <button type="button" disabled={busy} onClick={() => run(() => api.kris.resolve(b.id))} className={BTN}>{t('resolve')}</button>
                  </span>
                )}
                <div className="basis-full"><ThreadPanel objectType="kri_breach" objectId={b.id} compact /></div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
