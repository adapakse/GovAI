'use client';

// Panel platformy: ekstrakcja różnicy katalogu z tekstu aktu (Prompt A, 042) i przegląd prawny pozycja po pozycji.
// Model dostaje poprzednie wydanie i tekst aktu; każda propozycja ma cytat zweryfikowany znakowo w tekście. Przyjęcie
// (także z poprawkami) tworzy pozycję wydania tym samym mechanizmem co ręczny formularz; odrzucenie zostawia ślad.

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, CatalogExtraction, CatalogExtractionItem, CatalogRelease, LegalDocument, LegalSource, RiskLevel } from '@/lib/api';
import { Modal } from '@/components/SecretModal';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1.5 text-sm text-white focus:outline-none focus:border-teal w-full';
const BTN = 'px-3 py-1.5 rounded text-sm font-semibold disabled:opacity-40';
const CONF: Record<string, string> = { high: 'text-green-300 border-green-700', medium: 'text-orange-300 border-orange-700', low: 'text-red-300 border-red-700' };
const REVIEW: Record<string, string> = { proposed: 'text-mgray border-mgray/40', accepted: 'text-green-300 border-green-700', edited: 'text-teal border-teal/40', rejected: 'text-red-300 border-red-700' };

type EditForm = { requirement_title: string; requirement_text: string; change_kind: string; risk_level: RiskLevel; article_ref: string; effective_from: string; note: string };

export default function ExtractionPanel({ release, releases, sources, editable, onChanged }: {
  release: CatalogRelease; releases: CatalogRelease[]; sources: LegalSource[]; editable: boolean; onChanged: () => void;
}) {
  const t = useTranslations('platform.catalog.extract');
  const tc = useTranslations('platform.catalog');
  const fmt = useFormat();
  const [docs, setDocs] = useState<(LegalDocument & { source_title: string })[]>([]);
  const [docId, setDocId] = useState('');
  const [baseId, setBaseId] = useState('');
  const [extractions, setExtractions] = useState<CatalogExtraction[]>([]);
  const [opened, setOpened] = useState<(CatalogExtraction & { items: CatalogExtractionItem[] }) | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [edit, setEdit] = useState<{ item: CatalogExtractionItem; form: EditForm } | null>(null);
  const [rejectNote, setRejectNote] = useState<Record<string, string>>({});

  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
  const load = useCallback(async () => {
    try {
      const list = await api.platform.catalog.extractions(release.id);
      setExtractions(list);
      const pool = release.source_ids.length ? sources.filter(s => release.source_ids.includes(s.id)) : sources.filter(s => s.jurisdiction === release.jurisdiction);
      const all = await Promise.all(pool.map(async s => (await api.platform.catalog.documents(s.id)).map(d => ({ ...d, source_title: s.title }))));
      setDocs(all.flat());
      setError('');
    } catch (e) { fail(e); }
  }, [release.id, release.source_ids, release.jurisdiction, sources]);
  useEffect(() => { void load(); }, [load]);

  const bases = releases.filter(r => r.jurisdiction === release.jurisdiction && r.id !== release.id && (r.status === 'published' || r.status === 'superseded'));
  const run = async (fn: () => Promise<void>) => { setBusy(true); try { await fn(); setError(''); } catch (e) { fail(e); } finally { setBusy(false); } };
  const openExtraction = (id: string) => run(async () => setOpened(await api.platform.catalog.extraction(id)));
  const extract = () => run(async () => {
    const d = docs.find(x => x.id === docId); if (!d) return;
    const r = await api.platform.catalog.extract(d.source_id, d.id, { release_id: release.id, base_release_id: baseId || undefined });
    setOpened(r); await load();
  });
  const review = (item: CatalogExtractionItem, status: 'accepted' | 'edited' | 'rejected', extra: Record<string, unknown> = {}) => run(async () => {
    if (!opened) return;
    await api.platform.catalog.reviewExtractionItem(opened.id, item.id, { status, ...extra });
    setOpened(await api.platform.catalog.extraction(opened.id)); setEdit(null); await load(); onChanged();
  });
  const startEdit = (item: CatalogExtractionItem) => setEdit({ item, form: {
    requirement_title: item.requirement_title ?? '', requirement_text: item.requirement_text ?? '', change_kind: item.change_kind,
    risk_level: (item.risk_level ?? 'high') as RiskLevel, article_ref: item.article_ref, effective_from: item.effective_from ?? '', note: '' } });
  const acceptRate = (s: Record<string, number>) => { const done = (s.accepted ?? 0) + (s.edited ?? 0) + (s.rejected ?? 0); return done ? Math.round(((s.accepted ?? 0) / done) * 100) : null; };

  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20">
        <h3 className="text-sm font-semibold text-white">{t('title')}</h3>
        <p className="text-xs text-mgray">{t('hint')}</p>
      </div>
      {error && <div className="px-4 pt-3 text-red-400 text-sm">{error}</div>}
      {editable && (
        <div className="p-4 grid md:grid-cols-4 gap-3 text-sm border-b border-blue/20">
          <label className="space-y-1 text-mgray md:col-span-2"><span>{t('document')}</span>
            <select className={INPUT} value={docId} onChange={e => setDocId(e.target.value)}>
              <option value="">—</option>
              {docs.map(d => <option key={d.id} value={d.id}>{d.source_title} · {d.file_name}{d.version_date ? ` (${fmt.date(d.version_date)})` : ''}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('baseRelease')}</span>
            <select className={INPUT} value={baseId} onChange={e => setBaseId(e.target.value)}>
              <option value="">{t('baseLatest')}</option>
              {bases.map(r => <option key={r.id} value={r.id}>{r.jurisdiction}/{r.version}</option>)}
            </select></label>
          <div className="flex items-end"><button onClick={extract} disabled={busy || !docId} className={`${BTN} bg-teal text-onaccent w-full`}>{busy ? t('running') : t('run')}</button></div>
          {docs.length === 0 && <div className="md:col-span-4 text-xs text-mgray">{t('noDocuments')}</div>}
        </div>
      )}
      {extractions.length === 0 ? <div className="p-4 text-sm text-mgray">{t('empty')}</div> : (
        <ul className="divide-y divide-blue/10">
          {extractions.map(e => {
            const rate = acceptRate(e.stats as Record<string, number>);
            return (
              <li key={e.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <button onClick={() => openExtraction(e.id)} className={`text-left ${opened?.id === e.id ? 'text-teal' : 'text-white hover:text-teal'}`}>{e.document_name}</button>
                <span className="text-xs text-mgray">{fmt.dateTime(e.created_at)} · {e.model}{e.created_by_name ? ` · ${e.created_by_name}` : ''}</span>
                <span className={`text-[10px] px-1.5 py-0.5 rounded border ${e.status === 'done' ? 'border-green-700 text-green-300' : e.status === 'failed' ? 'border-red-700 text-red-300' : 'border-orange-700 text-orange-300'}`}>{t(`status.${e.status}`)}</span>
                <span className="text-xs text-mgray">{t('stats', { items: e.items_count, proposed: Number(e.stats.proposed ?? 0), noQuote: Number(e.stats.rejected_no_quote ?? 0), schema: Number(e.stats.rejected_schema ?? 0) })}</span>
                {rate !== null && <span className="text-xs text-mgray ml-auto">{t('acceptRate', { pct: rate })}</span>}
                {e.error && <span className="text-xs text-red-300">{e.error}</span>}
              </li>
            );
          })}
        </ul>
      )}
      {opened && (
        <div className="border-t border-blue/20">
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-3 py-2">{tc('itemCols.key')}</th><th className="text-left px-3 py-2">{tc('itemCols.change')}</th>
              <th className="text-left px-3 py-2">{t('cols.proposal')}</th><th className="text-left px-3 py-2">{t('cols.quote')}</th>
              <th className="text-left px-3 py-2">{t('cols.review')}</th><th className="px-3 py-2" /></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {opened.items.map(i => (
                <tr key={i.id} className="align-top hover:bg-dark/40">
                  <td className="px-3 py-2"><div className="font-mono text-xs text-teal">{i.article_ref}</div><div className="text-[11px] text-mgray/70">{i.requirement_key ?? t('newKey')}</div>
                    <span className={`text-[10px] px-1.5 py-0.5 rounded border ${CONF[i.confidence]}`}>{t(`confidence.${i.confidence}`)}</span></td>
                  <td className="px-3 py-2 text-xs text-orange-300">{tc(`changeKind.${i.change_kind}`)}<div className="text-[11px] text-mgray/70">{tc(`addressee.${i.addressee}`)}{i.effective_from ? ` · ${fmt.date(i.effective_from)}` : ''}</div></td>
                  <td className="px-3 py-2"><div className="text-white">{i.requirement_title ?? '—'}</div><div className="text-xs text-mgray line-clamp-3">{i.requirement_text}</div>{i.note && <div className="text-xs text-orange-300/80 mt-1">{i.note}</div>}</td>
                  <td className="px-3 py-2 text-xs text-mgray italic max-w-xs">„{i.quote}”</td>
                  <td className="px-3 py-2 text-xs"><span className={`text-[10px] px-1.5 py-0.5 rounded border ${REVIEW[i.review_status]}`}>{t(`review.${i.review_status}`)}</span>
                    {i.reviewed_by_name && <div className="text-[11px] text-mgray/70 mt-0.5">{i.reviewed_by_name}</div>}{i.review_note && <div className="text-[11px] text-mgray/70">{i.review_note}</div>}</td>
                  <td className="px-3 py-2 text-right whitespace-nowrap">
                    {i.review_status === 'proposed' && editable && (
                      <div className="flex flex-col items-end gap-1">
                        <button disabled={busy} onClick={() => review(i, 'accepted')} className="text-xs text-green-300 hover:underline">{t('accept')}</button>
                        <button disabled={busy} onClick={() => startEdit(i)} className="text-xs text-teal hover:underline">{t('edit')}</button>
                        <input value={rejectNote[i.id] ?? ''} onChange={e => setRejectNote(n => ({ ...n, [i.id]: e.target.value }))} placeholder={t('rejectNote')} className="bg-dark border border-blue/30 rounded px-1.5 py-0.5 text-[11px] text-white w-36" />
                        <button disabled={busy || !(rejectNote[i.id]?.trim())} onClick={() => review(i, 'rejected', { note: rejectNote[i.id].trim() })} className="text-xs text-red-300 hover:underline">{t('reject')}</button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {opened.items.length === 0 && <tr><td colSpan={6} className="px-3 py-4 text-sm text-mgray">{t('noItems')}</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {edit && (
        <Modal title={t('editTitle')} onClose={() => setEdit(null)} wide>
          <div className="grid md:grid-cols-4 gap-3 text-sm">
            <label className="space-y-1 text-mgray"><span>{tc('item.article')}</span><input className={INPUT} value={edit.form.article_ref} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, article_ref: e.target.value } }))} /></label>
            <label className="space-y-1 text-mgray"><span>{tc('itemCols.change')}</span><select className={INPUT} value={edit.form.change_kind} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, change_kind: e.target.value } }))}>{['new', 'changed', 'relaxed', 'withdrawn', 'date_shift', 'editorial'].map(k => <option key={k} value={k}>{tc(`changeKind.${k}`)}</option>)}</select></label>
            <label className="space-y-1 text-mgray"><span>{tc('item.riskLevel')}</span><select className={INPUT} value={edit.form.risk_level} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, risk_level: e.target.value as RiskLevel } }))}>{(['unacceptable', 'high', 'limited', 'minimal'] as RiskLevel[]).map(r => <option key={r} value={r}>{r}</option>)}</select></label>
            <label className="space-y-1 text-mgray"><span>{tc('fields.effectiveFrom')}</span><input type="date" className={INPUT} value={edit.form.effective_from} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, effective_from: e.target.value } }))} /></label>
            <label className="space-y-1 text-mgray md:col-span-4"><span>{tc('fields.title')}</span><input className={INPUT} value={edit.form.requirement_title} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, requirement_title: e.target.value } }))} /></label>
            <label className="space-y-1 text-mgray md:col-span-4"><span>{tc('item.text')}</span><textarea rows={4} className={INPUT} value={edit.form.requirement_text} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, requirement_text: e.target.value } }))} /></label>
            <label className="space-y-1 text-mgray md:col-span-4"><span>{t('editNote')}</span><input className={INPUT} value={edit.form.note} onChange={e => setEdit(x => x && ({ ...x, form: { ...x.form, note: e.target.value } }))} /></label>
          </div>
          <div className="text-xs text-mgray italic mt-2">„{edit.item.quote}”</div>
          <div className="flex justify-end gap-2 mt-4">
            <button onClick={() => setEdit(null)} className={`${BTN} border border-blue/30 text-mgray`}>{tc('cancel')}</button>
            <button disabled={busy} onClick={() => review(edit.item, 'edited', {
              requirement_title: edit.form.requirement_title || undefined, requirement_text: edit.form.requirement_text || undefined,
              change_kind: edit.form.change_kind, risk_level: edit.form.risk_level, article_ref: edit.form.article_ref || undefined,
              effective_from: edit.form.effective_from || undefined, note: edit.form.note || undefined,
            })} className={`${BTN} bg-teal text-onaccent`}>{t('acceptEdited')}</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
