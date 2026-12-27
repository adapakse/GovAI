'use client';

// Inwentarz systemów AI (migracja 032, krok 1b): system = jedno zastosowanie AI w procesie biznesowym,
// agenci w bramce są jego komponentami. Lista z ryzykiem (max z komponentów), pokryciem monitoringiem
// i jurysdykcjami; nowy system bez agenta (np. usługa AI spoza bramki) przez formularz.

import Link from 'next/link';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, AiSystem, Coverage } from '@/lib/api';
import { useAuth } from '@/components/AuthProvider';
import { matchesQuery } from '@/lib/search';
import RiskBadge from '@/components/RiskBadge';
import SearchBox from '@/components/SearchBox';
import CoverageBadge from '@/components/CoverageBadge';
import { StageBadge } from '@/components/LifecyclePanel';

const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const COVERAGES: Coverage[] = ['unmanaged', 'known', 'monitored', 'controlled'];
const COLUMNS = ['name', 'components', 'risk', 'stage', 'coverage', 'jurisdictions', 'owner', 'version'] as const;

export default function SystemsPage() {
  const t = useTranslations('systems');
  const { user } = useAuth();
  const canCreate = user?.permissions?.includes('agents.register')
    ?? (user?.role === 'partner' || user?.role === 'it_admin' || user?.role === 'associate');

  const [systems, setSystems] = useState<AiSystem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [coverage, setCoverage] = useState<Coverage | ''>('');
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({ name: '', description: '' });
  const [saving, setSaving] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    api.aiSystems.list()
      .then(s => { setSystems(s); setError(''); })
      .catch(e => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); }, [load]);

  const visible = useMemo(() => systems
    .filter(s => !coverage || s.coverage === coverage)
    .filter(s => matchesQuery([s.name, s.owner_name, s.business_process, s.description], query)), [systems, coverage, query]);

  async function create() {
    if (!form.name.trim()) return;
    setSaving(true);
    try {
      const created = await api.aiSystems.create({ name: form.name.trim(), description: form.description || null });
      setShowForm(false);
      setForm({ name: '', description: '' });
      setSystems(prev => [...prev, created].sort((a, b) => a.name.localeCompare(b.name)));
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-0.5 max-w-3xl">{t('subtitle')}</p>
        </div>
        {canCreate && (
          <button onClick={() => setShowForm(true)}
            className="px-4 py-2 bg-teal text-dark text-sm font-semibold rounded-lg hover:bg-teal/90 whitespace-nowrap">
            {t('newButton')}
          </button>
        )}
      </div>

      <div className="flex gap-3 flex-wrap items-center">
        <SearchBox value={query} onChange={setQuery} placeholder={t('search')} count={visible.length} total={systems.length} />
        <select value={coverage} onChange={e => setCoverage(e.target.value as Coverage | '')}
          className="bg-navy border border-blue/40 text-sm text-white rounded-lg px-3 py-2 focus:outline-none focus:border-teal">
          <option value="">{t('coverage.all')}</option>
          {COVERAGES.map(c => <option key={c} value={c}>{t(`coverage.${c}`)}</option>)}
        </select>
        <span className="text-xs text-mgray">{t('count', { count: systems.length })}</span>
      </div>

      {error && <div className="text-red-400 text-sm">{error}</div>}

      <div className="bg-navy rounded-lg border border-blue/30 overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-blue/30">
              {COLUMNS.map(c => (
                <th key={c} className="px-4 py-3 text-left text-xs uppercase tracking-wider text-mgray font-semibold">{t(`columns.${c}`)}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-blue/20">
            {loading && <tr><td colSpan={COLUMNS.length} className="px-4 py-8 text-center text-mgray animate-pulse">{t('loading')}</td></tr>}
            {!loading && visible.length === 0 && <tr><td colSpan={COLUMNS.length} className="px-4 py-8 text-center text-mgray">{t('empty')}</td></tr>}
            {visible.map(s => (
              <tr key={s.id} className="hover:bg-dark/40">
                <td className="px-4 py-3">
                  <Link href={`/systems/${s.id}`} className="text-white font-medium hover:text-teal">{s.name}</Link>
                  {s.business_process && <div className="text-xs text-mgray mt-0.5">{s.business_process}</div>}
                </td>
                <td className="px-4 py-3 text-mgray">{t('components', { active: s.agents_active, total: s.agents_total })}</td>
                <td className="px-4 py-3">{s.risk_level ? <RiskBadge level={s.risk_level} /> : <span className="text-mgray">{t('noRisk')}</span>}</td>
                <td className="px-4 py-3"><StageBadge stage={s.lifecycle_stage} /></td>
                <td className="px-4 py-3"><CoverageBadge coverage={s.coverage} /></td>
                <td className="px-4 py-3 text-mgray text-xs">
                  {s.effective_jurisdictions.join(', ')}
                  {s.jurisdictions.length === 0 && <span className="ml-1 text-mgray/60">{t('inherited')}</span>}
                </td>
                <td className="px-4 py-3 text-mgray">{s.owner_name || '—'}</td>
                <td className="px-4 py-3 text-mgray text-xs">v{s.passport_version}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {showForm && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4" onClick={() => setShowForm(false)}>
          <div className="bg-navy border border-blue/30 rounded-xl p-6 w-full max-w-lg space-y-4" onClick={e => e.stopPropagation()}>
            <h3 className="text-lg font-semibold text-white">{t('create.title')}</h3>
            <p className="text-xs text-mgray">{t('create.hint')}</p>
            <label className="block text-sm text-mgray space-y-1">
              <span>{t('create.name')}</span>
              <input value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} className={INPUT} maxLength={200} />
            </label>
            <label className="block text-sm text-mgray space-y-1">
              <span>{t('create.description')}</span>
              <textarea value={form.description} onChange={e => setForm(f => ({ ...f, description: e.target.value }))} rows={3} className={INPUT} />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <button onClick={() => setShowForm(false)} className="px-4 py-2 text-sm text-mgray hover:text-white">{t('create.cancel')}</button>
              <button onClick={create} disabled={saving || !form.name.trim()}
                className="px-4 py-2 text-sm bg-teal text-dark font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50">
                {t('create.submit')}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
