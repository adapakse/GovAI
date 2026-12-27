'use client';

// Panel platformy: wersjonowany katalog wymagań (krok 1h). Wydania per jurysdykcja (draft → in_review → published →
// superseded), pozycje wydania (różnica względem poprzedniego: nowe / zmienione / złagodzone / wycofane / przesunięty
// termin), publikacja z nazwiskiem recenzenta (bramka prawna) oraz źródła prawa z wgrywanymi tekstami aktów.

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import {
  api, downloadLegalDocument, uploadLegalDocument, CatalogItem, CatalogItemBody, CatalogRelease, LegalDocument, LegalSource,
  RiskLevel, ReleaseRollout,
} from '@/lib/api';
import { useAuth } from '@/components/AuthProvider';
import { ConfirmModal, Modal } from '@/components/SecretModal';
import RiskBadge from '@/components/RiskBadge';
import { useFormat } from '@/lib/format';
import ExtractionPanel from '@/components/ExtractionPanel';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1.5 text-sm text-white focus:outline-none focus:border-teal w-full';
const BTN = 'px-3 py-1.5 rounded text-sm font-semibold disabled:opacity-40';
const CHANGE_KINDS = ['new', 'changed', 'relaxed', 'withdrawn', 'date_shift', 'editorial', 'unchanged'] as const;
const ADDRESSEES = ['both', 'provider', 'deployer'] as const;
const RISKS: RiskLevel[] = ['unacceptable', 'high', 'limited', 'minimal'];
const SOURCE_KINDS = ['regulation', 'amending_regulation', 'consolidated_text', 'national_act', 'implementing_act', 'authority_notice', 'commentary'] as const;
const STATUS_STYLE: Record<CatalogRelease['status'], string> = {
  draft: 'border-mgray/40 text-mgray', in_review: 'border-orange-700 text-orange-300 bg-orange-900/20',
  published: 'border-green-700 text-green-300 bg-green-900/20', superseded: 'border-blue/40 text-mgray/70',
};
const CHANGE_STYLE: Record<string, string> = {
  new: 'text-teal', changed: 'text-orange-300', relaxed: 'text-green-300', withdrawn: 'text-red-300', date_shift: 'text-blue-300',
  editorial: 'text-mgray', unchanged: 'text-mgray/60',
};

const EMPTY_ITEM: CatalogItemBody = {
  risk_level: 'high', article_ref: '', requirement_title: '', requirement_text: '', change_kind: 'new', addressee: 'both',
  informative: false, effective_from: '', quote: '', supersedes_key: '', requirement_key: '', default_severity: 'major',
  default_deadline_days: 30, decl_key: '',
};

export default function CatalogPage() {
  const t = useTranslations('platform.catalog');
  const { user } = useAuth();
  const fmt = useFormat();
  const [releases, setReleases] = useState<CatalogRelease[]>([]);
  const [sources, setSources] = useState<LegalSource[]>([]);
  const [selected, setSelected] = useState<(CatalogRelease & { items: CatalogItem[] }) | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [newRelease, setNewRelease] = useState(false);
  const [relForm, setRelForm] = useState({ jurisdiction: 'EU', version: '', title: '', notes: '', effective_from: '' });
  const [itemForm, setItemForm] = useState<CatalogItemBody | null>(null);
  const [editingItem, setEditingItem] = useState<CatalogItem | null>(null);
  const [publishOpen, setPublishOpen] = useState(false);
  const [reviewer, setReviewer] = useState('');
  const [deleteItem, setDeleteItem] = useState<CatalogItem | null>(null);
  const [sourceOpen, setSourceOpen] = useState<LegalSource | null>(null);
  const [documents, setDocuments] = useState<LegalDocument[]>([]);
  const [newSource, setNewSource] = useState(false);
  const [srcForm, setSrcForm] = useState({ key: '', jurisdiction: 'EU', kind: 'regulation', identifier: '', title: '', publisher: '', url: '', fetch_notes: '', version_date: '', authoritative: true });
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadDate, setUploadDate] = useState('');
  const [uploadNote, setUploadNote] = useState('');
  const [notice, setNotice] = useState('');

  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
  const load = useCallback(async () => {
    try {
      const [r, s] = await Promise.all([api.platform.catalog.releases(), api.platform.catalog.sources()]);
      setReleases(r); setSources(s); setError('');
    } catch (e) { fail(e); }
  }, []);
  const openRelease = useCallback(async (id: string) => {
    try { setSelected(await api.platform.catalog.release(id)); } catch (e) { fail(e); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { if (!selected && releases.length) void openRelease(releases[0].id); }, [releases, selected, openRelease]);

  if (!user?.is_super_admin) return <div className="text-mgray text-sm">{t('noAccess')}</div>;

  const editable = selected && (selected.status === 'draft' || selected.status === 'in_review');
  const run = async (fn: () => Promise<void>) => { setBusy(true); try { await fn(); setError(''); } catch (e) { fail(e); } finally { setBusy(false); } };

  const createRelease = () => run(async () => {
    const r = await api.platform.catalog.createRelease({ ...relForm, notes: relForm.notes || undefined, effective_from: relForm.effective_from || undefined });
    setNewRelease(false); setRelForm({ jurisdiction: 'EU', version: '', title: '', notes: '', effective_from: '' });
    await load(); await openRelease(r.id);
  });
  const setStatus = (status: 'draft' | 'in_review') => run(async () => { if (!selected) return; await api.platform.catalog.updateRelease(selected.id, { status }); await load(); await openRelease(selected.id); });
  const publish = () => run(async () => {
    if (!selected) return;
    const r = await api.platform.catalog.publish(selected.id, reviewer.trim());
    setPublishOpen(false); setReviewer('');
    await load(); await openRelease(selected.id);
    setError(''); setNotice(t('published', { moved: r.moved_obligations, revalidation: r.revalidation }));
  });
  const saveItem = () => run(async () => {
    if (!selected || !itemForm) return;
    const body: CatalogItemBody = { ...itemForm };
    for (const k of ['effective_from', 'effective_to', 'quote', 'supersedes_key', 'requirement_key', 'decl_key'] as const) if (!body[k]) delete body[k];
    if (editingItem) await api.platform.catalog.updateItem(selected.id, editingItem.id, body);
    else await api.platform.catalog.addItem(selected.id, body);
    setItemForm(null); setEditingItem(null); await openRelease(selected.id); await load();
  });
  const removeItem = () => run(async () => { if (!selected || !deleteItem) return; await api.platform.catalog.deleteItem(selected.id, deleteItem.id); setDeleteItem(null); await openRelease(selected.id); await load(); });
  const startEdit = (i: CatalogItem) => {
    setEditingItem(i);
    setItemForm({ risk_level: i.risk_level, article_ref: i.article_ref, requirement_title: i.requirement_title, requirement_text: i.requirement_text,
      change_kind: i.change_kind ?? 'new', addressee: i.addressee, informative: i.informative, effective_from: i.effective_from ?? '', effective_to: i.effective_to ?? '',
      quote: i.quote ?? '', requirement_key: i.requirement_key ?? '', supersedes_key: '', default_severity: i.default_severity, default_deadline_days: i.default_deadline_days, decl_key: i.decl_key ?? '' });
  };
  const openSource = (s: LegalSource) => run(async () => { setSourceOpen(s); setDocuments(await api.platform.catalog.documents(s.id)); });
  const createSource = () => run(async () => {
    await api.platform.catalog.createSource({ ...srcForm, identifier: srcForm.identifier || undefined, publisher: srcForm.publisher || undefined, fetch_notes: srcForm.fetch_notes || undefined, version_date: srcForm.version_date || undefined });
    setNewSource(false); await load();
  });
  const upload = () => run(async () => {
    if (!sourceOpen || !uploadFile) return;
    await uploadLegalDocument(sourceOpen.id, uploadFile, uploadDate || undefined, uploadNote || undefined);
    setUploadFile(null); setUploadDate(''); setUploadNote('');
    setDocuments(await api.platform.catalog.documents(sourceOpen.id)); await load();
  });

  const byJurisdiction = releases.reduce<Record<string, CatalogRelease[]>>((acc, r) => { (acc[r.jurisdiction] ||= []).push(r); return acc; }, {});
  const sourceName = (id: string) => sources.find(s => s.id === id)?.title ?? id;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
        </div>
        <button onClick={() => setNewRelease(v => !v)} className={`${BTN} bg-teal text-onaccent`}>{t('newRelease')}</button>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {notice && <div className="text-green-300 text-sm">{notice}</div>}

      {newRelease && (
        <div className={`${PANEL} p-4 grid md:grid-cols-5 gap-3 text-sm`}>
          <label className="space-y-1 text-mgray"><span>{t('fields.jurisdiction')}</span><input className={INPUT} maxLength={2} value={relForm.jurisdiction} onChange={e => setRelForm(f => ({ ...f, jurisdiction: e.target.value.toUpperCase() }))} /></label>
          <label className="space-y-1 text-mgray"><span>{t('fields.version')}</span><input className={INPUT} value={relForm.version} onChange={e => setRelForm(f => ({ ...f, version: e.target.value }))} placeholder="2.1" /></label>
          <label className="space-y-1 text-mgray md:col-span-2"><span>{t('fields.title')}</span><input className={INPUT} value={relForm.title} onChange={e => setRelForm(f => ({ ...f, title: e.target.value }))} /></label>
          <label className="space-y-1 text-mgray"><span>{t('fields.effectiveFrom')}</span><input type="date" className={INPUT} value={relForm.effective_from} onChange={e => setRelForm(f => ({ ...f, effective_from: e.target.value }))} /></label>
          <label className="space-y-1 text-mgray md:col-span-4"><span>{t('fields.notes')}</span><textarea rows={2} className={INPUT} value={relForm.notes} onChange={e => setRelForm(f => ({ ...f, notes: e.target.value }))} /></label>
          <div className="flex items-end gap-2">
            <button onClick={createRelease} disabled={busy || !relForm.version || !relForm.title || relForm.jurisdiction.length !== 2} className={`${BTN} bg-teal text-onaccent`}>{t('save')}</button>
            <button onClick={() => setNewRelease(false)} className={`${BTN} border border-blue/30 text-mgray`}>{t('cancel')}</button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-6">
        {/* Lista wydań */}
        <div className={`${PANEL} p-3 space-y-3`}>
          {Object.entries(byJurisdiction).map(([jur, list]) => (
            <div key={jur}>
              <div className="text-xs uppercase tracking-wider text-mgray mb-1">{jur}</div>
              <ul className="space-y-1">
                {list.map(r => (
                  <li key={r.id}>
                    <button onClick={() => openRelease(r.id)} className={`w-full text-left px-2 py-1.5 rounded text-sm ${selected?.id === r.id ? 'bg-blue/20 text-white' : 'text-mgray hover:bg-blue/10'}`}>
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold">{jur}/{r.version}</span>
                        <span className={`text-[10px] px-1.5 py-0.5 rounded border ${STATUS_STYLE[r.status]}`}>{t(`status.${r.status}`)}</span>
                      </div>
                      <div className="text-xs truncate">{r.title}</div>
                      <div className="text-[11px] text-mgray/70">{t('itemsCount', { n: r.items_count })}</div>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
          {releases.length === 0 && <div className="text-sm text-mgray">{t('empty')}</div>}
        </div>

        {/* Szczegół wydania */}
        <div className="lg:col-span-3 space-y-4">
          {selected && (
            <>
              <div className={`${PANEL} p-4`}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <h2 className="text-lg font-bold text-white">{selected.jurisdiction}/{selected.version} · {selected.title}</h2>
                      <span className={`text-[10px] px-1.5 py-0.5 rounded border ${STATUS_STYLE[selected.status]}`}>{t(`status.${selected.status}`)}</span>
                    </div>
                    <div className="text-xs text-mgray mt-1 space-x-3">
                      {selected.effective_from && <span>{t('fields.effectiveFrom')}: {fmt.date(selected.effective_from)}</span>}
                      {selected.prepared_by && <span>{t('fields.preparedBy')}: {selected.prepared_by}</span>}
                      {selected.reviewed_by && <span>{t('fields.reviewedBy')}: {selected.reviewed_by}</span>}
                      {selected.published_at && <span>{t('publishedAt')}: {fmt.dateTime(selected.published_at)}</span>}
                    </div>
                    {selected.notes && <p className="text-sm text-mgray mt-2 whitespace-pre-line">{selected.notes}</p>}
                    {selected.source_ids.length > 0 && <div className="text-xs text-mgray mt-2">{t('sourcesLabel')}: {selected.source_ids.map(sourceName).join(' · ')}</div>}
                  </div>
                  {editable && (
                    <div className="flex flex-wrap gap-2">
                      {selected.status === 'draft'
                        ? <button onClick={() => setStatus('in_review')} disabled={busy} className={`${BTN} border border-orange-700 text-orange-300`}>{t('toReview')}</button>
                        : <button onClick={() => setStatus('draft')} disabled={busy} className={`${BTN} border border-blue/30 text-mgray`}>{t('toDraft')}</button>}
                      <button onClick={() => { setEditingItem(null); setItemForm({ ...EMPTY_ITEM }); }} disabled={busy} className={`${BTN} border border-teal/40 text-teal`}>{t('newItem')}</button>
                      <button onClick={() => setPublishOpen(true)} disabled={busy || selected.items.length === 0} className={`${BTN} bg-teal text-onaccent`}>{t('publish')}</button>
                    </div>
                  )}
                </div>
                {!editable && <p className="text-xs text-mgray mt-2">{t('lockedHint')}</p>}
              </div>
              {(selected.status === 'published' || selected.status === 'superseded') && <RolloutsPanel releaseId={selected.id} />}
              <ExtractionPanel release={selected} releases={releases} sources={sources} editable={!!editable} onChanged={() => { void openRelease(selected.id); void load(); }} />

              <div className={PANEL}>
                <table className="w-full text-sm">
                  <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
                    <th className="text-left px-3 py-2">{t('itemCols.key')}</th><th className="text-left px-3 py-2">{t('itemCols.change')}</th>
                    <th className="text-left px-3 py-2">{t('itemCols.title')}</th><th className="text-left px-3 py-2">{t('itemCols.addressee')}</th>
                    <th className="text-left px-3 py-2">{t('itemCols.effective')}</th><th className="px-3 py-2" /></tr></thead>
                  <tbody className="divide-y divide-blue/10">
                    {selected.items.map(i => (
                      <tr key={i.id} className="hover:bg-dark/40 align-top">
                        <td className="px-3 py-2"><div className="font-mono text-xs text-teal">{i.article_ref}</div><div className="text-[11px] text-mgray/70">{i.requirement_key}</div><RiskBadge level={i.risk_level} /></td>
                        <td className={`px-3 py-2 text-xs ${CHANGE_STYLE[i.change_kind ?? 'new']}`}>{t(`changeKind.${i.change_kind ?? 'new'}`)}{i.supersedes_article_ref && <div className="text-[11px] text-mgray/70">← {i.supersedes_article_ref}</div>}{i.informative && <div className="text-[11px] text-mgray/70">{t('informative')}</div>}</td>
                        <td className="px-3 py-2"><div className="text-white">{i.requirement_title}</div><div className="text-xs text-mgray line-clamp-2">{i.requirement_text}</div>{i.quote && <div className="text-xs text-mgray/70 italic mt-1">„{i.quote}”</div>}</td>
                        <td className="px-3 py-2 text-xs text-mgray">{t(`addressee.${i.addressee}`)}</td>
                        <td className="px-3 py-2 text-xs text-mgray">{i.effective_from ? fmt.date(i.effective_from) : '—'}{i.effective_to ? ` → ${fmt.date(i.effective_to)}` : ''}</td>
                        <td className="px-3 py-2 text-right whitespace-nowrap">
                          {editable && <>
                            <button onClick={() => startEdit(i)} className="text-xs text-teal hover:underline mr-2">{t('edit')}</button>
                            <button onClick={() => setDeleteItem(i)} className="text-xs text-red-300 hover:underline">{t('delete')}</button>
                          </>}
                        </td>
                      </tr>
                    ))}
                    {selected.items.length === 0 && <tr><td colSpan={6} className="px-3 py-4 text-sm text-mgray">{t('noItems')}</td></tr>}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Źródła prawa */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20 flex items-center justify-between">
          <div><h2 className="text-sm font-semibold text-white">{t('sourcesTitle')}</h2><p className="text-xs text-mgray">{t('sourcesHint')}</p></div>
          <button onClick={() => setNewSource(v => !v)} className={`${BTN} border border-teal/40 text-teal`}>{t('newSource')}</button>
        </div>
        {newSource && (
          <div className="p-4 grid md:grid-cols-4 gap-3 text-sm border-b border-blue/20">
            <label className="space-y-1 text-mgray"><span>{t('source.key')}</span><input className={INPUT} value={srcForm.key} onChange={e => setSrcForm(f => ({ ...f, key: e.target.value }))} placeholder="pl-rozporzadzenie-2027" /></label>
            <label className="space-y-1 text-mgray"><span>{t('fields.jurisdiction')}</span><input className={INPUT} maxLength={2} value={srcForm.jurisdiction} onChange={e => setSrcForm(f => ({ ...f, jurisdiction: e.target.value.toUpperCase() }))} /></label>
            <label className="space-y-1 text-mgray"><span>{t('source.kind')}</span><select className={INPUT} value={srcForm.kind} onChange={e => setSrcForm(f => ({ ...f, kind: e.target.value }))}>{SOURCE_KINDS.map(k => <option key={k} value={k}>{t(`sourceKind.${k}`)}</option>)}</select></label>
            <label className="space-y-1 text-mgray"><span>{t('source.identifier')}</span><input className={INPUT} value={srcForm.identifier} onChange={e => setSrcForm(f => ({ ...f, identifier: e.target.value }))} placeholder="CELEX / Dz.U." /></label>
            <label className="space-y-1 text-mgray md:col-span-2"><span>{t('fields.title')}</span><input className={INPUT} value={srcForm.title} onChange={e => setSrcForm(f => ({ ...f, title: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray"><span>{t('source.publisher')}</span><input className={INPUT} value={srcForm.publisher} onChange={e => setSrcForm(f => ({ ...f, publisher: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray"><span>{t('source.versionDate')}</span><input type="date" className={INPUT} value={srcForm.version_date} onChange={e => setSrcForm(f => ({ ...f, version_date: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray md:col-span-3"><span>URL</span><input className={INPUT} value={srcForm.url} onChange={e => setSrcForm(f => ({ ...f, url: e.target.value }))} /></label>
            <label className="flex items-center gap-2 text-mgray mt-5"><input type="checkbox" checked={srcForm.authoritative} onChange={e => setSrcForm(f => ({ ...f, authoritative: e.target.checked }))} className="accent-teal" />{t('source.authoritative')}</label>
            <label className="space-y-1 text-mgray md:col-span-3"><span>{t('source.fetchNotes')}</span><input className={INPUT} value={srcForm.fetch_notes} onChange={e => setSrcForm(f => ({ ...f, fetch_notes: e.target.value }))} /></label>
            <div className="flex items-end gap-2">
              <button onClick={createSource} disabled={busy || !srcForm.key || !srcForm.title || !srcForm.url} className={`${BTN} bg-teal text-onaccent`}>{t('save')}</button>
              <button onClick={() => setNewSource(false)} className={`${BTN} border border-blue/30 text-mgray`}>{t('cancel')}</button>
            </div>
          </div>
        )}
        <ul className="divide-y divide-blue/10">
          {sources.map(s => (
            <li key={s.id} className="px-4 py-2.5 text-sm">
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-xs font-mono text-mgray">{s.jurisdiction}</span>
                <a href={s.url} target="_blank" rel="noreferrer" className="text-white hover:text-teal">{s.title}</a>
                <span className="text-xs text-mgray">{t(`sourceKind.${s.kind}`)}{s.identifier ? ` · ${s.identifier}` : ''}{s.version_date ? ` · ${fmt.date(s.version_date)}` : ''}{!s.authoritative ? ` · ${t('source.nonAuthoritative')}` : ''}</span>
                <button onClick={() => openSource(s)} className="ml-auto text-xs text-teal hover:underline">{t('documentsCount', { n: s.documents_count })}</button>
              </div>
              {sourceOpen?.id === s.id && (
                <div className="mt-2 ml-4 space-y-2">
                  {documents.map(d => (
                    <div key={d.id} className="flex flex-wrap items-center gap-3 text-xs text-mgray">
                      <span className="text-white">{d.file_name}</span><span>{(d.size_bytes / 1024).toFixed(0)} KB</span>
                      {d.version_date && <span>{t('source.versionDate')}: {fmt.date(d.version_date)}</span>}
                      <span>{fmt.dateTime(d.created_at)}{d.uploaded_by_name ? ` · ${d.uploaded_by_name}` : ''}</span>
                      {d.note && <span className="italic">{d.note}</span>}
                      <button onClick={() => downloadLegalDocument(d).catch(fail)} className="text-teal hover:underline">{t('download')}</button>
                    </div>
                  ))}
                  {documents.length === 0 && <div className="text-xs text-mgray">{t('noDocuments')}</div>}
                  <div className="flex flex-wrap items-end gap-2 text-xs">
                    <input type="file" onChange={e => setUploadFile(e.target.files?.[0] ?? null)} className="text-mgray" />
                    <label className="space-y-1 text-mgray"><span>{t('source.versionDate')}</span><input type="date" className={INPUT} value={uploadDate} onChange={e => setUploadDate(e.target.value)} /></label>
                    <label className="space-y-1 text-mgray"><span>{t('fields.notes')}</span><input className={INPUT} value={uploadNote} onChange={e => setUploadNote(e.target.value)} /></label>
                    <button onClick={upload} disabled={busy || !uploadFile} className={`${BTN} bg-teal text-onaccent`}>{t('upload')}</button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      </div>

      {/* Formularz pozycji */}
      {itemForm && selected && (
        <Modal title={editingItem ? t('editItem') : t('newItem')} onClose={() => { setItemForm(null); setEditingItem(null); }} wide>
          <div className="grid md:grid-cols-4 gap-3 text-sm">
            <label className="space-y-1 text-mgray"><span>{t('item.riskLevel')}</span><select className={INPUT} value={itemForm.risk_level} onChange={e => setItemForm(f => f && ({ ...f, risk_level: e.target.value as RiskLevel }))}>{RISKS.map(r => <option key={r} value={r}>{r}</option>)}</select></label>
            <label className="space-y-1 text-mgray"><span>{t('item.article')}</span><input className={INPUT} value={itemForm.article_ref} onChange={e => setItemForm(f => f && ({ ...f, article_ref: e.target.value }))} placeholder="Art. 9" /></label>
            <label className="space-y-1 text-mgray"><span>{t('item.key')}</span><input className={INPUT} value={itemForm.requirement_key ?? ''} onChange={e => setItemForm(f => f && ({ ...f, requirement_key: e.target.value }))} placeholder={t('item.keyAuto')} /></label>
            <label className="space-y-1 text-mgray"><span>{t('itemCols.change')}</span><select className={INPUT} value={itemForm.change_kind} onChange={e => setItemForm(f => f && ({ ...f, change_kind: e.target.value as CatalogItemBody['change_kind'] }))}>{CHANGE_KINDS.map(k => <option key={k} value={k}>{t(`changeKind.${k}`)}</option>)}</select></label>
            <label className="space-y-1 text-mgray md:col-span-4"><span>{t('fields.title')}</span><input className={INPUT} value={itemForm.requirement_title} onChange={e => setItemForm(f => f && ({ ...f, requirement_title: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray md:col-span-4"><span>{t('item.text')}</span><textarea rows={4} className={INPUT} value={itemForm.requirement_text} onChange={e => setItemForm(f => f && ({ ...f, requirement_text: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray md:col-span-4"><span>{t('item.quote')}</span><textarea rows={2} className={INPUT} value={itemForm.quote ?? ''} onChange={e => setItemForm(f => f && ({ ...f, quote: e.target.value }))} placeholder={t('item.quoteHint')} /></label>
            <label className="space-y-1 text-mgray"><span>{t('itemCols.addressee')}</span><select className={INPUT} value={itemForm.addressee} onChange={e => setItemForm(f => f && ({ ...f, addressee: e.target.value as CatalogItemBody['addressee'] }))}>{ADDRESSEES.map(a => <option key={a} value={a}>{t(`addressee.${a}`)}</option>)}</select></label>
            <label className="space-y-1 text-mgray"><span>{t('fields.effectiveFrom')}</span><input type="date" className={INPUT} value={itemForm.effective_from ?? ''} onChange={e => setItemForm(f => f && ({ ...f, effective_from: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray"><span>{t('item.effectiveTo')}</span><input type="date" className={INPUT} value={itemForm.effective_to ?? ''} onChange={e => setItemForm(f => f && ({ ...f, effective_to: e.target.value }))} /></label>
            <label className="space-y-1 text-mgray"><span>{t('item.supersedesKey')}</span><input className={INPUT} value={itemForm.supersedes_key ?? ''} onChange={e => setItemForm(f => f && ({ ...f, supersedes_key: e.target.value }))} placeholder={t('item.supersedesHint')} /></label>
            <label className="space-y-1 text-mgray"><span>{t('item.severity')}</span><select className={INPUT} value={itemForm.default_severity} onChange={e => setItemForm(f => f && ({ ...f, default_severity: e.target.value as CatalogItemBody['default_severity'] }))}>{(['critical', 'major', 'minor'] as const).map(s => <option key={s} value={s}>{s}</option>)}</select></label>
            <label className="space-y-1 text-mgray"><span>{t('item.deadlineDays')}</span><input type="number" min={0} className={INPUT} value={itemForm.default_deadline_days} onChange={e => setItemForm(f => f && ({ ...f, default_deadline_days: Number(e.target.value) }))} /></label>
            <label className="space-y-1 text-mgray"><span>{t('item.declKey')}</span><input className={INPUT} value={itemForm.decl_key ?? ''} onChange={e => setItemForm(f => f && ({ ...f, decl_key: e.target.value }))} /></label>
            <label className="flex items-center gap-2 text-mgray mt-5"><input type="checkbox" checked={!!itemForm.informative} onChange={e => setItemForm(f => f && ({ ...f, informative: e.target.checked }))} className="accent-teal" />{t('informative')}</label>
          </div>
          <div className="flex justify-end gap-2 mt-4">
            <button onClick={() => { setItemForm(null); setEditingItem(null); }} className={`${BTN} border border-blue/30 text-mgray`}>{t('cancel')}</button>
            <button onClick={saveItem} disabled={busy || !itemForm.article_ref || !itemForm.requirement_title || !itemForm.requirement_text} className={`${BTN} bg-teal text-onaccent`}>{t('save')}</button>
          </div>
        </Modal>
      )}

      {publishOpen && selected && (
        <Modal title={t('publishTitle', { version: `${selected.jurisdiction}/${selected.version}` })} onClose={() => setPublishOpen(false)}>
          <p className="text-sm text-mgray mb-3">{t('publishMessage')}</p>
          <label className="space-y-1 text-sm text-mgray block"><span>{t('fields.reviewedBy')}</span><input className={INPUT} value={reviewer} onChange={e => setReviewer(e.target.value)} placeholder={t('reviewerPlaceholder')} /></label>
          <div className="flex justify-end gap-2 mt-4">
            <button onClick={() => setPublishOpen(false)} className={`${BTN} border border-blue/30 text-mgray`}>{t('cancel')}</button>
            <button onClick={publish} disabled={busy || reviewer.trim().length < 2} className={`${BTN} bg-teal text-onaccent`}>{t('publishConfirm')}</button>
          </div>
        </Modal>
      )}

      {deleteItem && (
        <ConfirmModal title={t('deleteItemTitle')} message={`${deleteItem.article_ref} · ${deleteItem.requirement_title}`} confirmLabel={t('delete')} danger busy={busy}
          onConfirm={removeItem} onCancel={() => setDeleteItem(null)} />
      )}
    </div>
  );
}

// ── Wdrożenia wydania w organizacjach (041): stan per organizacja, ponowienie, natychmiastowy przebieg ──
function RolloutsPanel({ releaseId }: { releaseId: string }) {
  const t = useTranslations('regulatory');
  const fmt = useFormat();
  const [rows, setRows] = useState<ReleaseRollout[]>([]);
  const [msg, setMsg] = useState('');
  const load = useCallback(() => { api.platform.catalog.rollouts(releaseId).then(setRows).catch(() => setRows([])); }, [releaseId]);
  useEffect(() => { load(); }, [load]);
  const run = async () => { try { const r = await api.platform.catalog.runRollouts(); setMsg(t('rollouts.ran', r)); load(); } catch (e) { setMsg(e instanceof Error ? e.message : String(e)); } };
  const retry = async (tenantId: string) => { try { await api.platform.catalog.retryRollout(releaseId, tenantId); load(); } catch (e) { setMsg(e instanceof Error ? e.message : String(e)); } };
  const style: Record<string, string> = { pending: 'border-blue/40 text-mgray', announced: 'border-orange-700 text-orange-300', applied: 'border-green-700 text-green-300', failed: 'border-red-700 text-red-300' };
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-white">{t('rollouts.title')}</h3>
        <div className="flex items-center gap-3">
          {msg && <span className="text-xs text-mgray">{msg}</span>}
          <button onClick={run} className={`${BTN} border border-teal/40 text-teal`}>{t('rollouts.run')}</button>
        </div>
      </div>
      {rows.length === 0 ? <div className="p-4 text-sm text-mgray">{t('rollouts.empty')}</div> : (
        <table className="w-full text-sm">
          <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
            <th className="text-left px-3 py-2">{t('rollouts.cols.tenant')}</th><th className="text-left px-3 py-2">{t('rollouts.cols.status')}</th>
            <th className="text-right px-3 py-2">{t('rollouts.cols.systems')}</th><th className="text-right px-3 py-2">{t('rollouts.cols.deltas')}</th>
            <th className="text-left px-3 py-2">{t('rollouts.cols.updated')}</th><th className="px-3 py-2" /></tr></thead>
          <tbody className="divide-y divide-blue/10">
            {rows.map(r => (
              <tr key={r.id}>
                <td className="px-3 py-2 text-white">{r.tenant_name} <span className="text-xs text-mgray">({r.tenant_slug})</span></td>
                <td className="px-3 py-2"><span className={`text-[10px] px-1.5 py-0.5 rounded border ${style[r.status]}`}>{t(`rollouts.status.${r.status}`)}</span>{r.error && <span className="block text-[11px] text-red-300 mt-0.5 truncate max-w-xs" title={r.error}>{r.error}</span>}</td>
                <td className="px-3 py-2 text-right text-mgray">{r.systems_total}</td>
                <td className="px-3 py-2 text-right text-white">{r.deltas_total}</td>
                <td className="px-3 py-2 text-mgray text-xs">{fmt.dateTime(r.updated_at)}</td>
                <td className="px-3 py-2 text-right">{r.status !== 'applied' && <button onClick={() => retry(r.tenant_id)} className={`${BTN} border border-blue/30 text-mgray`}>{t('rollouts.retry')}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
