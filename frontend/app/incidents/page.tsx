'use client';

// Incydenty (044; CRO-05 Incident centre, CTO-06 Security centre): lista z filtrami i zgłoszenie nowego incydentu.
// Uprawnienia egzekwuje API (incidents.manage / incidents.close); panel chowa akcje bez prawa.

import Link from 'next/link';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, AiSystem, Incident, IncidentKind, IncidentSeverity } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-onaccent font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';
export const SEVERITY_STYLE: Record<IncidentSeverity, string> = { critical: 'bg-red-900/60 text-red-300', major: 'bg-orange-900/40 text-orange-300', minor: 'bg-gray-500/20 text-mgray' };
export const STATUS_STYLE: Record<string, string> = {
  open: 'border-orange-700 text-orange-300', investigating: 'border-blue/40 text-blue-300', contained: 'border-purple-700 text-purple-300',
  closed: 'border-green-700 text-green-300', rejected: 'border-blue/30 text-mgray',
};
const KINDS: IncidentKind[] = ['security', 'pii', 'availability', 'compliance', 'model_behaviour', 'cost', 'other'];
const SEVERITIES: IncidentSeverity[] = ['critical', 'major', 'minor'];

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }

export default function IncidentsPage() {
  const t = useTranslations('incidents');
  const fmt = useFormat();
  const [items, setItems] = useState<Incident[]>([]);
  const [canManage, setCanManage] = useState(false);
  const [systems, setSystems] = useState<AiSystem[]>([]);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('open');
  const [severity, setSeverity] = useState('');
  const [kind, setKind] = useState('');
  const [systemId, setSystemId] = useState('');
  const [showNew, setShowNew] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({ title: '', description: '', severity: 'major' as IncidentSeverity, kind: 'other' as IncidentKind, system_id: '', impact: '', affected_count: '' });

  useEffect(() => {
    try {
      const q = new URLSearchParams(window.location.search);
      if (q.get('system')) { setSystemId(q.get('system') ?? ''); setForm(f => ({ ...f, system_id: q.get('system') ?? '' })); }
      if (q.get('new') === '1') setShowNew(true);
      if (q.get('status')) setStatus(q.get('status') ?? '');
    } catch { /* SSR */ }
    api.aiSystems.list().then(setSystems).catch(() => setSystems([]));
  }, []);

  const load = useCallback(() => {
    api.incidents.list({ open: status === 'open', status: status && status !== 'open' && status !== 'all' ? status : undefined, severity: severity || undefined, kind: kind || undefined, system_id: systemId || undefined })
      .then(r => { setItems(r.items); setCanManage(r.can_manage); setError(''); })
      .catch(e => setError(errMsg(e)));
  }, [status, severity, kind, systemId]);
  useEffect(() => { load(); }, [load]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); setSaving(true); setError('');
    try {
      const created = await api.incidents.create({
        title: form.title.trim(), description: form.description.trim() || null, severity: form.severity, kind: form.kind,
        system_id: form.system_id || null, impact: form.impact.trim() || null,
        affected_count: form.affected_count ? Number(form.affected_count) : null,
      });
      setShowNew(false); setForm({ title: '', description: '', severity: 'major', kind: 'other', system_id: systemId, impact: '', affected_count: '' });
      window.location.href = `/incidents/${created.id}`;
    } catch (err) { setError(errMsg(err)); } finally { setSaving(false); }
  };

  const counts = useMemo(() => ({
    critical: items.filter(i => i.severity === 'critical' && ['open', 'investigating', 'contained'].includes(i.status)).length,
    escalated: items.filter(i => i.escalated_to && ['open', 'investigating', 'contained'].includes(i.status)).length,
  }), [items]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('subtitle', { critical: counts.critical, escalated: counts.escalated })}</p>
        </div>
        {canManage && <button type="button" onClick={() => setShowNew(v => !v)} className={BTN_PRIMARY}>{t('report')}</button>}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      {showNew && canManage && (
        <form onSubmit={submit} className={`${PANEL} p-4 grid grid-cols-1 md:grid-cols-2 gap-3`}>
          <input required minLength={3} maxLength={200} value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} placeholder={t('form.title')} className={`${INPUT} md:col-span-2`} />
          <select value={form.severity} onChange={e => setForm({ ...form, severity: e.target.value as IncidentSeverity })} className={INPUT}>
            {SEVERITIES.map(s => <option key={s} value={s}>{t(`severity.${s}`)}</option>)}
          </select>
          <select value={form.kind} onChange={e => setForm({ ...form, kind: e.target.value as IncidentKind })} className={INPUT}>
            {KINDS.map(k => <option key={k} value={k}>{t(`kind.${k}`)}</option>)}
          </select>
          <select value={form.system_id} onChange={e => setForm({ ...form, system_id: e.target.value })} className={INPUT}>
            <option value="">{t('form.noSystem')}</option>
            {systems.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <input type="number" min={0} value={form.affected_count} onChange={e => setForm({ ...form, affected_count: e.target.value })} placeholder={t('form.affected')} className={INPUT} />
          <textarea value={form.description} onChange={e => setForm({ ...form, description: e.target.value })} placeholder={t('form.description')} rows={2} className={`${INPUT} md:col-span-2`} />
          <input value={form.impact} onChange={e => setForm({ ...form, impact: e.target.value })} placeholder={t('form.impact')} className={`${INPUT} md:col-span-2`} />
          <div className="md:col-span-2 flex gap-2 justify-end">
            <button type="button" onClick={() => setShowNew(false)} className={BTN}>{t('form.cancel')}</button>
            <button type="submit" disabled={saving} className={BTN_PRIMARY}>{saving ? t('form.saving') : t('form.submit')}</button>
          </div>
        </form>
      )}

      <div className="flex flex-wrap gap-2 text-sm">
        <select value={status} onChange={e => setStatus(e.target.value)} className={INPUT}>
          <option value="open">{t('filters.open')}</option>
          <option value="all">{t('filters.all')}</option>
          {['investigating', 'contained', 'closed', 'rejected'].map(s => <option key={s} value={s}>{t(`status.${s}`)}</option>)}
        </select>
        <select value={severity} onChange={e => setSeverity(e.target.value)} className={INPUT}>
          <option value="">{t('filters.anySeverity')}</option>
          {SEVERITIES.map(s => <option key={s} value={s}>{t(`severity.${s}`)}</option>)}
        </select>
        <select value={kind} onChange={e => setKind(e.target.value)} className={INPUT}>
          <option value="">{t('filters.anyKind')}</option>
          {KINDS.map(k => <option key={k} value={k}>{t(`kind.${k}`)}</option>)}
        </select>
        <select value={systemId} onChange={e => setSystemId(e.target.value)} className={INPUT}>
          <option value="">{t('filters.anySystem')}</option>
          {systems.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      </div>

      <div className={PANEL}>
        {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('cols.number')}</th><th className="text-left px-4 py-2">{t('cols.title')}</th>
              <th className="text-left px-4 py-2">{t('cols.severity')}</th><th className="text-left px-4 py-2">{t('cols.status')}</th>
              <th className="text-left px-4 py-2">{t('cols.system')}</th><th className="text-left px-4 py-2">{t('cols.owner')}</th>
              <th className="text-right px-4 py-2">{t('cols.detected')}</th></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {items.map(i => (
                <tr key={i.id} className="hover:bg-dark/40">
                  <td className="px-4 py-2 font-mono text-xs text-mgray">{i.number}</td>
                  <td className="px-4 py-2"><Link href={`/incidents/${i.id}`} className="text-white hover:text-teal">{i.title}</Link>
                    <div className="text-xs text-mgray">{t(`kind.${i.kind}`)}{i.escalated_to ? ` · ${t('escalatedTo', { to: i.escalated_to.toUpperCase() })}` : ''}{i.actions_open ? ` · ${t('openActions', { n: i.actions_open })}` : ''}</div></td>
                  <td className="px-4 py-2"><span className={`px-2 py-0.5 rounded text-xs font-semibold ${SEVERITY_STYLE[i.severity]}`}>{t(`severity.${i.severity}`)}</span></td>
                  <td className="px-4 py-2"><span className={`px-2 py-0.5 rounded border text-xs ${STATUS_STYLE[i.status]}`}>{t(`status.${i.status}`)}</span></td>
                  <td className="px-4 py-2 text-mgray">{i.system_id ? <Link href={`/systems/${i.system_id}`} className="hover:text-teal">{i.system_name}</Link> : '—'}</td>
                  <td className="px-4 py-2 text-mgray">{i.owner_name ?? '—'}</td>
                  <td className="px-4 py-2 text-right text-xs text-mgray">{fmt.dateTime(i.detected_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
