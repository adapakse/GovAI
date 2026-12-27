'use client';

// Zmiany przepisów (041): wydania katalogu wdrożone w organizacji (stan: zapowiedziane / wdrożone), różnice per system
// (nowa luka, do ponownej walidacji, złagodzone, wycofane, przesunięty termin, propozycja przeglądu klasyfikacji)
// z powiązanymi zadaniami naprawczymi. Dane z GET /compliance/changes.

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, downloadImpactReport, ComplianceDelta, ComplianceChangeRelease } from '@/lib/api';
import RemapPanel from '@/components/RemapPanel';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const KIND_STYLE: Record<string, string> = {
  new_gap: 'border-red-700 text-red-300 bg-red-900/20', changed_revalidate: 'border-orange-700 text-orange-300 bg-orange-900/20',
  relaxed: 'border-green-700 text-green-300 bg-green-900/20', withdrawn: 'border-green-700 text-green-300 bg-green-900/20',
  date_shift: 'border-blue/40 text-blue-300 bg-blue/10', classification_review: 'border-purple-700 text-purple-300 bg-purple-900/20',
};
const STATUS_STYLE: Record<string, string> = {
  pending: 'border-blue/40 text-mgray', announced: 'border-orange-700 text-orange-300', applied: 'border-green-700 text-green-300', failed: 'border-red-700 text-red-300',
};

export default function ChangesPage() {
  const t = useTranslations('regulatory');
  const fmt = useFormat();
  const [releases, setReleases] = useState<ComplianceChangeRelease[]>([]);
  const [items, setItems] = useState<ComplianceDelta[]>([]);
  const [release, setRelease] = useState<string>('');
  const [kind, setKind] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    try { setRelease(new URLSearchParams(window.location.search).get('release') ?? ''); } catch { /* SSR */ }
    api.regulatory.changes().then(r => { setReleases(r.releases); setItems(r.items); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  const shown = useMemo(() => items.filter(d => (!release || d.to_release_id === release) && (!kind || d.kind === kind)), [items, release, kind]);
  const bySystem = useMemo(() => {
    const m = new Map<string, { name: string; items: ComplianceDelta[] }>();
    for (const d of shown) { const e = m.get(d.system_id) ?? { name: d.system_name, items: [] }; e.items.push(d); m.set(d.system_id, e); }
    return [...m.entries()];
  }, [shown]);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('changes.title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('changes.subtitle')}</p>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('changes.releasesTitle')}</h2></div>
        {releases.length === 0 ? <div className="p-4 text-sm text-mgray">{t('changes.noReleases')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('changes.cols.release')}</th><th className="text-left px-4 py-2">{t('changes.cols.published')}</th>
              <th className="text-left px-4 py-2">{t('changes.cols.status')}</th><th className="text-right px-4 py-2">{t('changes.cols.systems')}</th>
              <th className="text-right px-4 py-2">{t('changes.cols.deltas')}</th><th className="px-4 py-2" /></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {releases.map(r => (
                <tr key={r.id} className={`hover:bg-dark/40 cursor-pointer ${release === r.id ? 'bg-blue/10' : ''}`} onClick={() => setRelease(release === r.id ? '' : r.id)}>
                  <td className="px-4 py-2 text-white">{r.jurisdiction}/{r.version} · {r.title}</td>
                  <td className="px-4 py-2 text-mgray">{r.published_at ? fmt.date(r.published_at) : '—'}</td>
                  <td className="px-4 py-2"><span className={`text-[10px] px-1.5 py-0.5 rounded border ${STATUS_STYLE[r.rollout_status] ?? ''}`}>{t(`rollouts.status.${r.rollout_status}`)}</span>
                    {r.rollout_status === 'announced' && r.announced_at && <span className="text-xs text-mgray ml-2">{t('changes.announcedAt', { date: fmt.date(r.announced_at) })}</span>}</td>
                  <td className="px-4 py-2 text-right text-mgray">{r.systems}</td>
                  <td className="px-4 py-2 text-right text-white">{r.deltas}</td>
                  <td className="px-4 py-2 text-right">{r.rollout_status === 'applied' && <button onClick={e => { e.stopPropagation(); downloadImpactReport(r).catch(err => setError(err instanceof Error ? err.message : String(err))); }} className="text-xs px-2 py-1 rounded border border-blue/30 text-teal hover:bg-blue/10">{t('report.pdf')}</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-mgray">{t('changes.filterKind')}:</span>
        {['', 'new_gap', 'changed_revalidate', 'date_shift', 'classification_review', 'relaxed', 'withdrawn'].map(k => (
          <button key={k} onClick={() => setKind(k)} className={`px-2 py-1 rounded border ${kind === k ? 'border-teal text-teal' : 'border-blue/30 text-mgray hover:text-white'}`}>{k ? t(`kinds.${k}`) : t('changes.all')}</button>
        ))}
        {release && <button onClick={() => setRelease('')} className="ml-auto text-teal hover:underline">{t('changes.clearRelease')}</button>}
      </div>

      {bySystem.length === 0 ? <div className={`${PANEL} p-4 text-sm text-mgray`}>{t('changes.empty')}</div> : bySystem.map(([sid, s]) => (
        <div key={sid} className={PANEL}>
          <div className="p-4 border-b border-blue/20 flex items-center justify-between">
            <Link href={`/systems/${sid}`} className="text-sm font-semibold text-white hover:text-teal">{s.name}</Link>
            <span className="text-xs text-mgray">{t('changes.count', { n: s.items.length })}</span>
          </div>
          <ul className="divide-y divide-blue/10">
            {s.items.map(d => (
              <li key={d.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className={`text-[10px] px-1.5 py-0.5 rounded border ${KIND_STYLE[d.kind] ?? ''}`}>{t(`kinds.${d.kind}`)}</span>
                <span className="text-white">{d.article_ref} — {d.title}</span>
                <span className="text-xs text-mgray">{d.jurisdiction}/{d.release_version}{d.effective_from ? ` · ${t('changes.effectiveFrom', { date: fmt.date(d.effective_from) })}` : ''}</span>
                {d.action_id && <span className={`text-xs ml-auto ${d.action_status === 'done' ? 'text-green-400' : 'text-orange-300'}`}>{t('changes.action', { status: d.action_status ?? '' })}{d.action_due_date ? ` · ${fmt.date(d.action_due_date)}` : ''}</span>}
              </li>
            ))}
          </ul>
        </div>
      ))}

      <RemapPanel />
    </div>
  );
}
