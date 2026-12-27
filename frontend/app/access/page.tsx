'use client';

// Dostęp agentów — widok zbiorczy CTO (051): agenci według najpoważniejszego ustalenia najmniejszych uprawnień,
// klucze do rotacji, klucze wspólne dla wszystkich agentów i wnioski o rozszerzenie dostępu czekające na decyzję.

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, AccessOverview } from '@/lib/api';
import KpiCard from '@/components/KpiCard';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN_SM = 'px-2 py-1 rounded text-xs border border-blue/40 text-mgray hover:text-white disabled:opacity-50';
const SEV: Record<string, string> = { critical: 'text-red-300', major: 'text-orange-300', minor: 'text-mgray' };

export default function AccessPage() {
  const t = useTranslations('access');
  const fmt = useFormat();
  const [data, setData] = useState<AccessOverview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => api.access.overview().then(d => { setData(d); setError(''); })
    .catch(e => setError(e instanceof Error ? e.message : String(e))), []);
  useEffect(() => { void load(); }, [load]);

  async function decide(id: string, ok: boolean) {
    setBusy(true);
    try { await (ok ? api.access.approve(id) : api.access.reject(id)); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  if (error && !data) return <div className="text-red-400 text-sm">{error}</div>;
  if (!data) return <div className="text-mgray animate-pulse">{t('loading')}</div>;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('overview.title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('overview.subtitle')}</p>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <KpiCard label={t('overview.critical')} value={data.totals.critical} accent={data.totals.critical ? 'red' : 'green'} />
        <KpiCard label={t('overview.major')} value={data.totals.major} accent={data.totals.major ? 'orange' : 'green'} />
        <KpiCard label={t('overview.rotation')} value={data.keys_overdue_rotation.length} sub={t('overview.rotationSub', { days: data.key_max_age_days })} accent={data.keys_overdue_rotation.length ? 'orange' : 'green'} />
        <KpiCard label={t('overview.pending')} value={data.pending.length} accent={data.pending.length ? 'orange' : 'teal'} />
      </div>

      {data.pending.length > 0 && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('pendingTitle')}</h2></div>
          <ul className="divide-y divide-blue/10">
            {data.pending.map(r => (
              <li key={r.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <Link href={`/agents/${r.agent_id}`} className="text-white hover:text-teal">{r.agent_name}</Link>
                <span className="text-xs text-mgray">{t(`requestKinds.${r.kind}`)} · {r.requested_by_name} · {fmt.dateTime(r.created_at)}</span>
                <span className="ml-auto flex gap-1.5">
                  <button className={BTN_SM} disabled={busy} onClick={() => decide(r.id, true)}>{t('actions.approve')}</button>
                  <button className={BTN_SM} disabled={busy} onClick={() => decide(r.id, false)}>{t('actions.reject')}</button>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('overview.agentsTitle')}</h2></div>
        <ul className="divide-y divide-blue/10">
          {data.agents.map(a => (
            <li key={a.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
              <Link href={`/agents/${a.id}`} className="text-white hover:text-teal">{a.name}</Link>
              <span className="text-xs text-mgray">{a.lifecycle_stage ? t(`stages.${a.lifecycle_stage}`) : '—'} · {t('overview.keys', { n: a.keys })}</span>
              {a.worst ? <span className={`text-xs ml-auto ${SEV[a.worst]}`}>{t('overview.findingsCount', { n: a.findings.length })} · {t(`severity.${a.worst}`)}</span>
                : <span className="text-xs ml-auto text-green-400">{t('noFindings')}</span>}
            </li>
          ))}
        </ul>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('overview.rotationTitle')}</h2></div>
          {data.keys_overdue_rotation.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.keys_overdue_rotation.map(k => (
                <li key={k.id} className="px-4 py-2 text-sm flex items-center gap-3">
                  <code className="text-xs text-mgray">{k.prefix}…</code><span className="text-white">{k.name}</span>
                  <span className="text-xs text-mgray ml-auto">{k.owner_name ?? '—'} · {k.created_at ? fmt.date(k.created_at) : '—'}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('overview.sharedTitle')}</h2></div>
          {data.shared_keys.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.shared_keys.map(k => (
                <li key={k.id} className="px-4 py-2 text-sm flex items-center gap-3">
                  <code className="text-xs text-mgray">{k.prefix}…</code><span className="text-white">{k.name}</span>
                  <span className="text-xs text-mgray ml-auto">{k.last_used_at ? fmt.dateTime(k.last_used_at) : '—'}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
