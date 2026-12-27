'use client';

// Uprawnienia narzędzi — widok zbiorczy CTO (050): agenci według trybu (off / monitor / enforce), oczekujące wnioski
// o zmianę polityki i narzędzia bez przeglądu (wywoływane przez modele bez wpisu w polityce albo zapis/wykonanie
// bez akceptacji). Szczegóły i wnioski — zakładka „Narzędzia” na stronie agenta.

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, ToolsOverview } from '@/lib/api';
import KpiCard from '@/components/KpiCard';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';

export default function ToolsPage() {
  const t = useTranslations('tools');
  const fmt = useFormat();
  const [data, setData] = useState<ToolsOverview | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    api.tools.overview().then(setData).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  if (error) return <div className="text-red-400 text-sm">{error}</div>;
  if (!data) return <div className="text-mgray animate-pulse">{t('loading')}</div>;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('overviewTitle')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('overviewSubtitle')}</p>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        {(['off', 'monitor', 'enforce'] as const).map(m => (
          <KpiCard key={m} label={t(`modes.${m}`)} value={data.by_mode[m] ?? 0} sub={t(`modeHintShort.${m}`)} />
        ))}
        <KpiCard label={t('pendingTitle')} value={data.pending.length} sub={t('unreviewedCount', { n: data.unreviewed.length })}
          accent={data.pending.length || data.unreviewed.length ? 'orange' : 'green'} />
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('pendingTitle')}</h2></div>
        {data.pending.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noChanges')}</div> : (
          <ul className="divide-y divide-blue/10">
            {data.pending.map(c => (
              <li key={c.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <Link href={`/agents/${c.agent_id}`} className="text-white hover:text-teal">{c.agent_name}</Link>
                <span className="text-xs text-mgray">{t('requestedBy', { name: c.requested_by_name ?? '—' })} · {fmt.dateTime(c.created_at)}</span>
                {c.change.mode && <span className="text-xs text-orange-300">{t(`modes.${c.change.mode}`)}</span>}
                {(c.change.set?.length ?? 0) > 0 && <span className="text-xs text-mgray">{t('toolsCount', { n: c.change.set!.length })}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20">
          <h2 className="text-sm font-semibold text-white">{t('unreviewedTitle')}</h2>
          <p className="text-xs text-mgray mt-0.5">{t('unreviewedHint')}</p>
        </div>
        {data.unreviewed.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noUnreviewed')}</div> : (
          <ul className="divide-y divide-blue/10">
            {data.unreviewed.map(u => (
              <li key={`${u.agent_id}-${u.tool_name}-${u.reason}`} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className="font-mono text-white">{u.tool_name}</span>
                <Link href={`/agents/${u.agent_id}`} className="text-xs text-teal hover:underline">{u.agent_name}</Link>
                <span className="text-xs text-orange-300">{t(`reasons.${u.reason}`)}{u.access ? ` · ${t(`access.${u.access}`)}` : ''}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('agentsTitle')}</h2></div>
        <table className="w-full text-sm">
          <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
            <th className="text-left px-4 py-2">{t('cols.agent')}</th><th className="text-left px-4 py-2">{t('mode')}</th>
            <th className="text-left px-4 py-2">{t('defaultLabel')}</th><th className="text-right px-4 py-2">{t('cols.policies')}</th>
            <th className="text-right px-4 py-2">{t('cols.pending')}</th></tr></thead>
          <tbody className="divide-y divide-blue/10">
            {data.agents.map(a => (
              <tr key={a.id} className="hover:bg-dark/40">
                <td className="px-4 py-2"><Link href={`/agents/${a.id}`} className="text-white hover:text-teal">{a.name}</Link></td>
                <td className={`px-4 py-2 ${a.mode === 'enforce' ? 'text-red-300' : a.mode === 'monitor' ? 'text-teal' : 'text-mgray'}`}>{t(`modes.${a.mode}`)}</td>
                <td className="px-4 py-2 text-mgray">{t(`defaults.${a.default}`)}</td>
                <td className="px-4 py-2 text-right text-mgray">{a.policies}</td>
                <td className={`px-4 py-2 text-right ${a.pending ? 'text-orange-300' : 'text-mgray'}`}>{a.pending}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
