'use client';

// Widok komitetu (047; BOARD-06/07): dane w zakresie mandatu (bloki i systemy komitetu), pytania i wątki adresowane
// do komitetu, decyzje i zobowiązania; pakiety komitetu — migawki z różnicą od poprzedniego pakietu TEGO komitetu i PDF.

import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import KpiCard from '@/components/KpiCard';
import GovernanceBlock from '@/components/GovernanceBlock';
import ThreadPanel from '@/components/ThreadPanel';
import { api, downloadCommitteePackPdf, Committee, CommitteeSnapshot, Governance, Workspace } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN_PRIMARY = 'px-3 py-1.5 rounded bg-teal text-onaccent text-sm font-semibold hover:bg-teal/90 disabled:opacity-50';

type View = Workspace & { committee: Committee; governance: Governance };

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }

export default function CommitteePage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations('governance');
  const tw = useTranslations('workspace');
  const fmt = useFormat();
  const [view, setView] = useState<View | null>(null);
  const [packs, setPacks] = useState<CommitteeSnapshot[]>([]);
  const [canPack, setCanPack] = useState(false);
  const [title, setTitle] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.committees.view(id).then(v => { setView(v); setError(''); }).catch(e => setError(errMsg(e)));
    api.committees.packs(id).then(r => { setPacks(r.items); setCanPack(r.can_create); }).catch(() => setPacks([]));
  }, [id]);
  useEffect(() => { load(); }, [load]);

  const savePack = async () => {
    setBusy(true); setError('');
    try { await api.committees.createPack(id, { title: title.trim() || undefined }); setTitle(''); load(); }
    catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };

  if (error && !view) return <div className="text-red-400 text-sm">{error}</div>;
  if (!view) return <div className="text-mgray animate-pulse">…</div>;
  const c = view.committee;
  const changed = (p: CommitteeSnapshot) => (p.diff ? Object.values(p.diff).filter(d => d.delta !== 0).length : null);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link href="/committees" className="text-xs text-teal hover:underline">← {t('committeesTitle')}</Link>
          <h1 className="text-2xl font-bold text-white mt-1">{c.name}</h1>
          <p className="text-mgray text-sm mt-0.5">{t(`mandates.${c.mandate}`)}{c.cadence ? ` · ${c.cadence}` : ''} · {t(`filters.${c.system_filter}`)}</p>
        </div>
        {canPack && (
          <form className="flex items-center gap-2" onSubmit={e => { e.preventDefault(); void savePack(); }}>
            <input value={title} onChange={e => setTitle(e.target.value)} maxLength={200} placeholder={t('packTitle')}
              className="bg-dark border border-blue/30 rounded px-3 py-1.5 text-sm text-white placeholder:text-mgray/60 w-64" />
            <button type="submit" disabled={busy} className={BTN_PRIMARY}>{t('savePack')}</button>
          </form>
        )}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
        <KpiCard label={tw('kpi.systems')} value={view.systems.total} sub={t('scope', { filter: t(`filters.${c.system_filter}`) })} />
        {view.risks && <KpiCard label={tw('kpi.risksOpen')} value={view.risks.open} sub={tw('kpi.risksSub', { high: view.risks.high, max: view.risks.max_score })} accent={view.risks.high > 0 ? 'red' : 'green'} />}
        {view.actions && <KpiCard label={tw('kpi.actionsOpen')} value={view.actions.open} sub={tw('kpi.actionsSub', { overdue: view.actions.overdue, critical: view.actions.critical_open })} accent={view.actions.overdue > 0 ? 'red' : 'teal'} />}
        <KpiCard label={t('kpiQuestions')} value={view.governance.questions.filter(q => q.status !== 'closed').length} sub={t('kpiQuestionsSub')} />
        <KpiCard label={t('kpiCommitments')} value={view.governance.commitments_summary.open} sub={t('kpiCommitmentsSub', { overdue: view.governance.commitments_summary.overdue })} accent={view.governance.commitments_summary.overdue > 0 ? 'red' : 'teal'} />
      </div>

      <GovernanceBlock gov={view.governance} />

      {view.risks?.items && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{tw('topRisks')}</h2></div>
          {view.risks.items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {view.risks.items.map(r => (
                <li key={r.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className="text-xs font-semibold text-white">{r.score}</span>
                  <Link href={`/systems/${r.system_id}`} className="text-white hover:text-teal">{r.title}</Link>
                  <span className="text-xs text-mgray ml-auto">{r.system_name}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <ThreadPanel objectType="committee" objectId={c.id} title={t('committeeThreads')} />

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20">
          <h2 className="text-sm font-semibold text-white">{t('packsTitle')}</h2>
          <p className="text-xs text-mgray mt-0.5">{t('packsHint')}</p>
        </div>
        {packs.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noPack')}</div> : (
          <ul className="divide-y divide-blue/10">
            {packs.map(p => {
              const n = changed(p);
              return (
                <li key={p.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className="text-white">{p.title}</span>
                  <span className="text-xs text-mgray">{fmt.dateTime(p.created_at)}{p.created_by_name ? ` · ${p.created_by_name}` : ''}</span>
                  <span className={`text-xs ${n === null ? 'text-mgray' : n > 0 ? 'text-orange-300' : 'text-green-400'}`}>
                    {n === null ? tw('snapshots.first') : n > 0 ? tw('snapshots.changed', { n }) : tw('snapshots.unchanged')}
                  </span>
                  <button type="button" onClick={() => downloadCommitteePackPdf(c.id, p).catch(e => setError(errMsg(e)))}
                    className="ml-auto text-xs px-2 py-1 rounded border border-blue/30 text-teal hover:bg-blue/10">PDF</button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
