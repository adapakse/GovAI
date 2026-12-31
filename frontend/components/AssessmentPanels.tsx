'use client';

// Ocena i dowody systemu AI (migracja 037): obowiązki w trzech kolumnach (deklaracja / walidacja / dowody),
// biblioteka dowodów z wysyłką plików, działania naprawcze i rejestr ryzyk. Uprawnienia sprawdza API;
// panel tylko chowa akcje, do których użytkownik nie ma prawa.

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import {
  api, downloadEvidence, uploadEvidence, ActionStatus, DeclaredStatus, Evidence, EvidenceKind, Obligation, Obligations,
  RemediationAction, Risk, RiskCategory, RiskTreatment, Severity, ComplianceDelta, ComplianceSnapshot,
} from '@/lib/api';
import Link from 'next/link';
import { useFormat } from '@/lib/format';
import ThreadPanel from '@/components/ThreadPanel';
import type { Incident } from '@/lib/api';

const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-dark font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';

const DECLARED_STYLE: Record<string, string> = {
  yes: 'bg-green-900/60 text-green-300', partial: 'bg-yellow-900/60 text-yellow-300', no: 'bg-red-900/60 text-red-300',
  na: 'bg-gray-500/20 text-mgray', undeclared: 'bg-orange-900/40 text-orange-300',
};
const VALIDATION_STYLE: Record<string, string> = {
  pending: 'text-mgray', validated: 'text-green-400', rejected: 'text-red-300',
};
const SEVERITY_STYLE: Record<Severity, string> = { critical: 'text-red-300', major: 'text-orange-300', minor: 'text-mgray' };
const ACTION_STYLE: Record<ActionStatus, string> = {
  open: 'bg-orange-900/40 text-orange-300', in_progress: 'bg-blue-900/60 text-blue-300', done: 'bg-green-900/60 text-green-300',
  cancelled: 'bg-gray-500/20 text-mgray',
};

function scoreStyle(score: number): string {
  if (score >= 15) return 'bg-red-900/60 text-red-300';
  if (score >= 8) return 'bg-orange-900/40 text-orange-300';
  return 'bg-green-900/60 text-green-300';
}

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }
function formatBytes(n: number): string {
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

export default function AssessmentPanels({ systemId, permissions }: { systemId: string; permissions: string[] }) {
  const can = (p: string) => permissions.includes(p);
  const [obligations, setObligations] = useState<Obligations | null>(null);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [actions, setActions] = useState<RemediationAction[]>([]);
  const [risks, setRisks] = useState<Risk[]>([]);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    Promise.all([api.aiSystems.obligations(systemId), api.aiSystems.evidence(systemId), api.aiSystems.actions(systemId), api.aiSystems.risks(systemId)])
      .then(([o, e, a, r]) => { setObligations(o); setEvidence(e); setActions(a); setRisks(r); setError(''); })
      .catch(e => setError(errMsg(e)));
  }, [systemId]);
  useEffect(() => { load(); }, [load]);

  return (
    <>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      <ObligationsPanel systemId={systemId} data={obligations} evidence={evidence} canDeclare={can('agents.registry_edit')}
        canValidate={can('compliance.validate')} onChanged={load} />
      <IncidentsPanel systemId={systemId} canManage={can('incidents.manage')} />
      <EvidencePanel systemId={systemId} items={evidence} obligations={obligations} canManage={can('evidence.manage')}
        canReview={can('compliance.validate')} onChanged={load} />
      <ActionsPanel systemId={systemId} items={actions} obligations={obligations} risks={risks} canManage={can('remediation.manage')} onChanged={load} />
      <RisksPanel systemId={systemId} items={risks} canAssess={can('risk.assess')} canAccept={can('risk.accept')} onChanged={load} />
      <ChangesPanel systemId={systemId} />
    </>
  );
}

// ── Obowiązki ─────────────────────────────────────────────────────────────────

function ObligationsPanel({ systemId, data, evidence, canDeclare, canValidate, onChanged }: {
  systemId: string; data: Obligations | null; evidence: Evidence[]; canDeclare: boolean; canValidate: boolean; onChanged: () => void;
}) {
  const t = useTranslations('systems.assessment');
  const fmt = useFormat();
  const [open, setOpen] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    try { await fn(); setError(''); setNote(''); setOpen(null); onChanged(); } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  }

  const s = data?.summary;
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-semibold text-white">{t('obligations.title')}</h2>
        {s && (
          <span className="text-xs text-mgray">
            {t('obligations.summary', { declared: s.declared, total: s.total, validated: s.validated, gaps: s.gaps })}
          </span>
        )}
      </div>
      <p className="px-4 pt-3 text-xs text-mgray">{t('obligations.intro')}</p>
      {error && <p className="px-4 pt-2 text-xs text-red-400">{error}</p>}
      {!data ? <div className="p-4 text-sm text-mgray">…</div> : data.items.length === 0 ? (
        <div className="p-4 text-sm text-mgray">{t('obligations.empty')}</div>
      ) : (
        <table className="w-full text-sm mt-2">
          <thead>
            <tr className="border-b border-blue/20 text-xs uppercase tracking-wider text-mgray">
              <th className="text-left px-4 py-2">{t('obligations.columns.requirement')}</th>
              <th className="text-left px-4 py-2">{t('obligations.columns.declaration')}</th>
              <th className="text-left px-4 py-2">{t('obligations.columns.validation')}</th>
              <th className="text-left px-4 py-2">{t('obligations.columns.evidence')}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-blue/10">
            {data.items.map(o => (
              <ObligationRow key={o.requirement_id} o={o} open={open === o.requirement_id} onToggle={() => setOpen(open === o.requirement_id ? null : o.requirement_id)}
                evidence={evidence.filter(e => e.requirement_ids.includes(o.requirement_id))} canDeclare={canDeclare} canValidate={canValidate}
                note={note} setNote={setNote} busy={busy} fmt={fmt}
                onDeclare={(st) => run(() => api.aiSystems.declare(systemId, o.requirement_id, st, note || undefined))}
                onValidate={(st) => run(() => api.aiSystems.validate(systemId, o.requirement_id, st, note || undefined))} />
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function ObligationRow({ o, open, onToggle, evidence, canDeclare, canValidate, note, setNote, busy, fmt, onDeclare, onValidate }: {
  o: Obligation; open: boolean; onToggle: () => void; evidence: Evidence[]; canDeclare: boolean; canValidate: boolean;
  note: string; setNote: (v: string) => void; busy: boolean; fmt: ReturnType<typeof useFormat>;
  onDeclare: (s: DeclaredStatus) => void; onValidate: (s: 'validated' | 'rejected') => void;
}) {
  const t = useTranslations('systems.assessment');
  const declared = o.declared_status ?? 'undeclared';
  return (
    <>
      <tr className="hover:bg-dark/40 cursor-pointer" onClick={onToggle}>
        <td className="px-4 py-2.5">
          <div className="text-white text-sm flex flex-wrap items-center gap-2">
            <span>{o.article_ref} · {o.title}</span>
            {o.release_version && <span className="text-[10px] px-1.5 py-0.5 rounded border border-blue/30 text-mgray font-normal">{o.jurisdiction}/{o.release_version}</span>}
            {o.upcoming && o.effective_from && <span className="text-[10px] px-1.5 py-0.5 rounded border border-blue-700 text-blue-300 bg-blue-900/20 font-normal">{t('obligations.upcoming', { date: fmt.date(o.effective_from) })}</span>}
            {o.needs_revalidation && <span className="text-[10px] px-1.5 py-0.5 rounded border border-orange-700 text-orange-300 bg-orange-900/20 font-normal">{t('obligations.needsRevalidation')}</span>}
            {o.informative && <span className="text-[10px] px-1.5 py-0.5 rounded border border-mgray/40 text-mgray font-normal">{t('obligations.informative')}</span>}
            {o.org_profile_unknown && <span title={t('obligations.mayApplyHint')} className="text-[10px] px-1.5 py-0.5 rounded border border-yellow-700 text-yellow-300 bg-yellow-900/20 font-normal">{t('obligations.mayApply')}</span>}
          </div>
          <div className="text-xs text-mgray"><span className={SEVERITY_STYLE[o.severity]}>{t(`severity.${o.severity}`)}</span> · {t('obligations.deadlineDays', { days: o.deadline_days })}</div>
        </td>
        <td className="px-4 py-2.5">
          <span className={`text-xs px-2 py-0.5 rounded ${DECLARED_STYLE[declared]}`}>{t(`declared.${declared}`)}</span>
          {o.declared_source === 'agent' && <div className="text-[11px] text-mgray/70 mt-0.5">{t('obligations.fromAgent')}</div>}
          {o.declared_by_name && <div className="text-[11px] text-mgray/70 mt-0.5">{o.declared_by_name}{o.declared_at ? ` · ${fmt.date(o.declared_at)}` : ''}</div>}
        </td>
        <td className="px-4 py-2.5">
          <span className={`text-xs ${VALIDATION_STYLE[o.validation_status]}`}>{t(`validation.${o.validation_status}`)}</span>
          {o.validated_by_name && <div className="text-[11px] text-mgray/70 mt-0.5">{o.validated_by_name}{o.validated_at ? ` · ${fmt.date(o.validated_at)}` : ''}</div>}
        </td>
        <td className="px-4 py-2.5 text-xs text-mgray">
          {o.evidence_count > 0 ? t('obligations.evidenceCount', { n: o.evidence_count, accepted: o.evidence_accepted }) : <span className="text-orange-300/80">{t('obligations.noEvidence')}</span>}
          {o.open_actions > 0 && <div className="text-[11px] text-orange-300/80">{t('obligations.openActions', { n: o.open_actions })}</div>}
        </td>
      </tr>
      {open && (
        <tr className="bg-dark/30">
          <td colSpan={4} className="px-4 py-3 text-xs text-mgray space-y-3">
            <p className="leading-relaxed">{o.text}</p>
            {o.declared_note && <p><span className="text-white">{t('obligations.declaredNote')}:</span> {o.declared_note}</p>}
            {o.validation_note && <p><span className="text-white">{t('obligations.validationNote')}:</span> {o.validation_note}</p>}
            {evidence.length > 0 && (
              <p><span className="text-white">{t('obligations.linkedEvidence')}:</span> {evidence.map(e => `${e.title} (v${e.version})`).join(', ')}</p>
            )}
            {(canDeclare || canValidate) && (
              <div className="space-y-2" onClick={e => e.stopPropagation()}>
                <input value={note} onChange={e => setNote(e.target.value)} placeholder={t('obligations.notePlaceholder')} className={INPUT} maxLength={2000} />
                <div className="flex flex-wrap gap-2">
                  {canDeclare && (['yes', 'partial', 'no', 'na'] as DeclaredStatus[]).map(st => (
                    <button key={st} disabled={busy} onClick={() => onDeclare(st)} className={`${BTN} ${o.declared_status === st && o.declared_source === 'system' ? 'border-teal text-white' : ''}`}>
                      {t('obligations.declareAs', { status: t(`declared.${st}`) })}
                    </button>
                  ))}
                  {canValidate && o.declared_source === 'system' && o.validation_status === 'pending' && (
                    <>
                      <button disabled={busy} onClick={() => onValidate('validated')} className="px-3 py-1.5 text-xs rounded-lg border border-green-400/50 text-green-400 hover:bg-green-500/10 disabled:opacity-40">{t('obligations.validate')}</button>
                      <button disabled={busy} onClick={() => onValidate('rejected')} className="px-3 py-1.5 text-xs rounded-lg border border-red-400/50 text-red-300 hover:bg-red-500/10 disabled:opacity-40">{t('obligations.reject')}</button>
                    </>
                  )}
                </div>
              </div>
            )}
            {o.obligation_id && <ThreadPanel objectType="obligation" objectId={o.obligation_id} compact />}
          </td>
        </tr>
      )}
    </>
  );
}

// ── Dowody ────────────────────────────────────────────────────────────────────

const EVIDENCE_KINDS: EvidenceKind[] = ['document', 'test_result', 'policy', 'certificate', 'assessment', 'other'];

function EvidencePanel({ systemId, items, obligations, canManage, canReview, onChanged }: {
  systemId: string; items: Evidence[]; obligations: Obligations | null; canManage: boolean; canReview: boolean; onChanged: () => void;
}) {
  const t = useTranslations('systems.assessment');
  const fmt = useFormat();
  const [adding, setAdding] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState('');
  const [kind, setKind] = useState<EvidenceKind>('document');
  const [description, setDescription] = useState('');
  const [validUntil, setValidUntil] = useState('');
  const [reqIds, setReqIds] = useState<string[]>([]);
  const [supersedes, setSupersedes] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function run(fn: () => Promise<unknown>, reset = false) {
    setBusy(true);
    try {
      await fn(); setError(''); onChanged();
      if (reset) { setAdding(false); setFile(null); setTitle(''); setKind('document'); setDescription(''); setValidUntil(''); setReqIds([]); setSupersedes(''); }
    } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  }

  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-white">{t('evidence.title')} <span className="text-mgray font-normal">({items.length})</span></h2>
        {canManage && !adding && <button onClick={() => setAdding(true)} className={BTN_PRIMARY}>{t('evidence.add')}</button>}
      </div>
      {error && <p className="px-4 pt-2 text-xs text-red-400">{error}</p>}
      {adding && (
        <div className="p-4 border-b border-blue/20 grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          <label className="space-y-1 text-mgray"><span>{t('evidence.fields.file')}</span>
            <input type="file" onChange={e => setFile(e.target.files?.[0] ?? null)} className="block w-full text-xs text-mgray" /></label>
          <label className="space-y-1 text-mgray"><span>{t('evidence.fields.title')}</span>
            <input value={title} onChange={e => setTitle(e.target.value)} className={INPUT} maxLength={200} /></label>
          <label className="space-y-1 text-mgray"><span>{t('evidence.fields.kind')}</span>
            <select value={kind} onChange={e => setKind(e.target.value as EvidenceKind)} className={INPUT}>
              {EVIDENCE_KINDS.map(k => <option key={k} value={k}>{t(`evidence.kinds.${k}`)}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('evidence.fields.validUntil')}</span>
            <input type="date" value={validUntil} onChange={e => setValidUntil(e.target.value)} className={INPUT} /></label>
          <label className="space-y-1 text-mgray md:col-span-2"><span>{t('evidence.fields.description')}</span>
            <textarea value={description} onChange={e => setDescription(e.target.value)} rows={2} className={INPUT} maxLength={4000} /></label>
          <label className="space-y-1 text-mgray"><span>{t('evidence.fields.requirements')}</span>
            <select multiple value={reqIds} onChange={e => setReqIds(Array.from(e.target.selectedOptions).map(o => o.value))} className={`${INPUT} h-28`}>
              {(obligations?.items ?? []).map(o => <option key={o.requirement_id} value={o.requirement_id}>{o.article_ref} · {o.title}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('evidence.fields.supersedes')}</span>
            <select value={supersedes} onChange={e => setSupersedes(e.target.value)} className={INPUT}>
              <option value="">—</option>
              {items.map(e => <option key={e.id} value={e.id}>{e.title} (v{e.version})</option>)}
            </select></label>
          <div className="md:col-span-2 flex gap-2">
            <button disabled={busy || !file || !title.trim()} className={BTN_PRIMARY}
              onClick={() => file && run(() => uploadEvidence(systemId, { file, title: title.trim(), kind, description: description || undefined,
                valid_until: validUntil || undefined, requirement_ids: reqIds, supersedes_id: supersedes || undefined }), true)}>
              {busy ? t('evidence.uploading') : t('evidence.upload')}
            </button>
            <button disabled={busy} onClick={() => setAdding(false)} className={BTN}>{t('cancel')}</button>
          </div>
        </div>
      )}
      {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('evidence.empty')}</div> : (
        <ul className="divide-y divide-blue/10">
          {items.map(e => {
            const expired = !!e.valid_until && new Date(e.valid_until) < new Date();
            return (
              <li key={e.id} className="px-4 py-3 text-xs text-mgray flex flex-wrap items-start gap-x-4 gap-y-1">
                <div className="flex-1 min-w-64">
                  <button onClick={() => downloadEvidence(systemId, e).catch(err => setError(errMsg(err)))} className="text-white text-sm hover:text-teal text-left">
                    {e.title} <span className="text-mgray">v{e.version}</span>
                  </button>
                  <div>{t(`evidence.kinds.${e.kind}`)} · {e.file_name} · {formatBytes(e.size_bytes)} ·{e.uploaded_by_name ?? '—'} · {fmt.date(e.created_at)}</div>
                  {e.description && <div className="text-mgray/80 mt-0.5">{e.description}</div>}
                  {e.requirement_ids.length > 0 && obligations && (
                    <div className="mt-0.5">{t('evidence.covers')}: {obligations.items.filter(o => e.requirement_ids.includes(o.requirement_id)).map(o => o.article_ref).join(', ')}</div>
                  )}
                </div>
                <div className="text-right space-y-1">
                  <div className={VALIDATION_STYLE[e.review_status === 'accepted' ? 'validated' : e.review_status === 'rejected' ? 'rejected' : 'pending']}>
                    {t(`evidence.review.${e.review_status}`)}{e.reviewed_by_name ? ` · ${e.reviewed_by_name}` : ''}
                  </div>
                  {e.valid_until && <div className={expired ? 'text-red-300' : ''}>{t('evidence.validUntil', { date: fmt.date(e.valid_until) })}</div>}
                  {e.review_note && <div className="text-mgray/80">{e.review_note}</div>}
                  <div className="flex gap-2 justify-end">
                    {canReview && e.review_status === 'pending' && (
                      <>
                        <input value={note} onChange={ev => setNote(ev.target.value)} placeholder={t('evidence.reviewNote')} className="bg-dark border border-blue/30 rounded px-2 py-1 text-xs text-white w-40" />
                        <button disabled={busy} onClick={() => run(() => api.aiSystems.reviewEvidence(systemId, e.id, 'accepted', note || undefined))} className="text-green-400 hover:underline">{t('evidence.accept')}</button>
                        <button disabled={busy} onClick={() => run(() => api.aiSystems.reviewEvidence(systemId, e.id, 'rejected', note || undefined))} className="text-red-300 hover:underline">{t('evidence.rejectBtn')}</button>
                      </>
                    )}
                    {canManage && <button disabled={busy} onClick={() => run(() => api.aiSystems.withdrawEvidence(systemId, e.id))} className="text-mgray hover:text-white underline">{t('evidence.withdraw')}</button>}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

// ── Działania naprawcze ───────────────────────────────────────────────────────

function ActionsPanel({ systemId, items, obligations, risks, canManage, onChanged }: {
  systemId: string; items: RemediationAction[]; obligations: Obligations | null; risks: Risk[]; canManage: boolean; onChanged: () => void;
}) {
  const t = useTranslations('systems.assessment');
  const fmt = useFormat();
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ title: '', description: '', severity: 'major' as Severity, due_date: '', requirement_id: '', risk_id: '' });
  const [closing, setClosing] = useState<string | null>(null);
  const [closureNote, setClosureNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    try { await fn(); setError(''); setAdding(false); setClosing(null); setClosureNote(''); setForm({ title: '', description: '', severity: 'major', due_date: '', requirement_id: '', risk_id: '' }); onChanged(); }
    catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  }

  const openCount = items.filter(a => a.status === 'open' || a.status === 'in_progress').length;
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-white">{t('actions.title')} <span className="text-mgray font-normal">({t('actions.openCount', { n: openCount })})</span></h2>
        {canManage && !adding && <button onClick={() => setAdding(true)} className={BTN_PRIMARY}>{t('actions.add')}</button>}
      </div>
      {error && <p className="px-4 pt-2 text-xs text-red-400">{error}</p>}
      {adding && (
        <div className="p-4 border-b border-blue/20 grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          <label className="space-y-1 text-mgray md:col-span-2"><span>{t('actions.fields.title')}</span>
            <input value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} className={INPUT} maxLength={200} /></label>
          <label className="space-y-1 text-mgray md:col-span-2"><span>{t('actions.fields.description')}</span>
            <textarea value={form.description} onChange={e => setForm({ ...form, description: e.target.value })} rows={2} className={INPUT} /></label>
          <label className="space-y-1 text-mgray"><span>{t('actions.fields.severity')}</span>
            <select value={form.severity} onChange={e => setForm({ ...form, severity: e.target.value as Severity })} className={INPUT}>
              {(['critical', 'major', 'minor'] as Severity[]).map(s => <option key={s} value={s}>{t(`severity.${s}`)}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('actions.fields.dueDate')}</span>
            <input type="date" value={form.due_date} onChange={e => setForm({ ...form, due_date: e.target.value })} className={INPUT} /></label>
          <label className="space-y-1 text-mgray"><span>{t('actions.fields.requirement')}</span>
            <select value={form.requirement_id} onChange={e => setForm({ ...form, requirement_id: e.target.value })} className={INPUT}>
              <option value="">—</option>
              {(obligations?.items ?? []).map(o => <option key={o.requirement_id} value={o.requirement_id}>{o.article_ref} · {o.title}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('actions.fields.risk')}</span>
            <select value={form.risk_id} onChange={e => setForm({ ...form, risk_id: e.target.value })} className={INPUT}>
              <option value="">—</option>
              {risks.map(r => <option key={r.id} value={r.id}>{r.title}</option>)}
            </select></label>
          <div className="md:col-span-2 flex gap-2">
            <button disabled={busy || !form.title.trim()} className={BTN_PRIMARY}
              onClick={() => run(() => api.aiSystems.createAction(systemId, { title: form.title.trim(), description: form.description || null, severity: form.severity,
                due_date: form.due_date || null, requirement_id: form.requirement_id || null, risk_id: form.risk_id || null,
                source: form.risk_id ? 'risk' : form.requirement_id ? 'gap' : 'manual' }))}>{t('save')}</button>
            <button disabled={busy} onClick={() => setAdding(false)} className={BTN}>{t('cancel')}</button>
          </div>
        </div>
      )}
      {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('actions.empty')}</div> : (
        <ul className="divide-y divide-blue/10">
          {items.map(a => (
            <li key={a.id} className="px-4 py-3 text-xs text-mgray">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`px-2 py-0.5 rounded ${ACTION_STYLE[a.status]}`}>{t(`actions.status.${a.status}`)}</span>
                <span className="text-white text-sm">{a.title}</span>
                <span className={SEVERITY_STYLE[a.severity]}>{t(`severity.${a.severity}`)}</span>
                {a.article_ref && <span>· {a.article_ref}</span>}
                {a.due_date && <span className={a.overdue ? 'text-red-300' : ''}>· {t('actions.due', { date: fmt.date(a.due_date) })}{a.overdue ? ` · ${t('actions.overdue')}` : ''}</span>}
                {a.owner_name && <span>· {a.owner_name}</span>}
                {canManage && (a.status === 'open' || a.status === 'in_progress') && (
                  <span className="ml-auto flex gap-2">
                    {a.status === 'open' && <button disabled={busy} onClick={() => run(() => api.aiSystems.updateAction(systemId, a.id, { status: 'in_progress' }))} className="hover:text-white underline">{t('actions.start')}</button>}
                    <button disabled={busy} onClick={() => setClosing(closing === a.id ? null : a.id)} className="hover:text-white underline">{t('actions.close')}</button>
                  </span>
                )}
              </div>
              {a.description && <div className="mt-1 text-mgray/80">{a.description}</div>}
              {a.closure_note && <div className="mt-1">{t('actions.closedWith', { name: a.closed_by_name ?? '—' })}: {a.closure_note}</div>}
              {closing === a.id && (
                <div className="mt-2 flex gap-2">
                  <input value={closureNote} onChange={e => setClosureNote(e.target.value)} placeholder={t('actions.closureNote')} className={INPUT} />
                  <button disabled={busy || !closureNote.trim()} onClick={() => run(() => api.aiSystems.updateAction(systemId, a.id, { status: 'done', closure_note: closureNote }))} className={BTN_PRIMARY}>{t('actions.done')}</button>
                  <button disabled={busy || !closureNote.trim()} onClick={() => run(() => api.aiSystems.updateAction(systemId, a.id, { status: 'cancelled', closure_note: closureNote }))} className={BTN}>{t('actions.cancelAction')}</button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ── Rejestr ryzyk ─────────────────────────────────────────────────────────────

const CATEGORIES: RiskCategory[] = ['legal', 'operational', 'model', 'data', 'security', 'ethical', 'financial'];
const TREATMENTS: RiskTreatment[] = ['mitigate', 'accept', 'transfer', 'avoid'];

function RisksPanel({ systemId, items, canAssess, canAccept, onChanged }: {
  systemId: string; items: Risk[]; canAssess: boolean; canAccept: boolean; onChanged: () => void;
}) {
  const t = useTranslations('systems.assessment');
  const fmt = useFormat();
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ title: '', description: '', category: 'operational' as RiskCategory, likelihood: 3, impact: 3, treatment: 'mitigate' as RiskTreatment, review_date: '' });
  const [accepting, setAccepting] = useState<string | null>(null);
  const [acceptNote, setAcceptNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    try { await fn(); setError(''); setAdding(false); setAccepting(null); setAcceptNote(''); setForm({ title: '', description: '', category: 'operational', likelihood: 3, impact: 3, treatment: 'mitigate', review_date: '' }); onChanged(); }
    catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  }

  const maxScore = items.filter(r => r.status !== 'closed').reduce((m, r) => Math.max(m, r.score), 0);
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-white">{t('risks.title')} <span className="text-mgray font-normal">({items.length}{maxScore ? ` · ${t('risks.maxScore', { score: maxScore })}` : ''})</span></h2>
        {canAssess && !adding && <button onClick={() => setAdding(true)} className={BTN_PRIMARY}>{t('risks.add')}</button>}
      </div>
      {error && <p className="px-4 pt-2 text-xs text-red-400">{error}</p>}
      {adding && (
        <div className="p-4 border-b border-blue/20 grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
          <label className="space-y-1 text-mgray md:col-span-3"><span>{t('risks.fields.title')}</span>
            <input value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} className={INPUT} maxLength={200} /></label>
          <label className="space-y-1 text-mgray md:col-span-3"><span>{t('risks.fields.description')}</span>
            <textarea value={form.description} onChange={e => setForm({ ...form, description: e.target.value })} rows={2} className={INPUT} /></label>
          <label className="space-y-1 text-mgray"><span>{t('risks.fields.category')}</span>
            <select value={form.category} onChange={e => setForm({ ...form, category: e.target.value as RiskCategory })} className={INPUT}>
              {CATEGORIES.map(c => <option key={c} value={c}>{t(`risks.categories.${c}`)}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('risks.fields.likelihood')}</span>
            <input type="number" min={1} max={5} value={form.likelihood} onChange={e => setForm({ ...form, likelihood: Number(e.target.value) })} className={INPUT} /></label>
          <label className="space-y-1 text-mgray"><span>{t('risks.fields.impact')}</span>
            <input type="number" min={1} max={5} value={form.impact} onChange={e => setForm({ ...form, impact: Number(e.target.value) })} className={INPUT} /></label>
          <label className="space-y-1 text-mgray"><span>{t('risks.fields.treatment')}</span>
            <select value={form.treatment} onChange={e => setForm({ ...form, treatment: e.target.value as RiskTreatment })} className={INPUT}>
              {TREATMENTS.filter(x => x !== 'accept' || canAccept).map(x => <option key={x} value={x}>{t(`risks.treatments.${x}`)}</option>)}
            </select></label>
          <label className="space-y-1 text-mgray"><span>{t('risks.fields.reviewDate')}</span>
            <input type="date" value={form.review_date} onChange={e => setForm({ ...form, review_date: e.target.value })} className={INPUT} /></label>
          <div className="md:col-span-3 flex gap-2">
            <button disabled={busy || !form.title.trim()} className={BTN_PRIMARY}
              onClick={() => run(() => api.aiSystems.createRisk(systemId, { title: form.title.trim(), description: form.description || null, category: form.category,
                likelihood: form.likelihood, impact: form.impact, treatment: form.treatment, review_date: form.review_date || null }))}>{t('save')}</button>
            <button disabled={busy} onClick={() => setAdding(false)} className={BTN}>{t('cancel')}</button>
          </div>
        </div>
      )}
      {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('risks.empty')}</div> : (
        <ul className="divide-y divide-blue/10">
          {items.map(r => (
            <li key={r.id} className="px-4 py-3 text-xs text-mgray">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`px-2 py-0.5 rounded font-semibold ${scoreStyle(r.score)}`}>{r.score}</span>
                <span className="text-white text-sm">{r.title}</span>
                <span>· {t(`risks.categories.${r.category}`)} · {t('risks.lxi', { l: r.likelihood, i: r.impact })} · {t(`risks.treatments.${r.treatment}`)} · {t(`risks.status.${r.status}`)}</span>
                {r.owner_name && <span>· {r.owner_name}</span>}
                {r.review_date && <span>· {t('risks.review', { date: fmt.date(r.review_date) })}</span>}
                {r.open_actions > 0 && <span>· {t('obligations.openActions', { n: r.open_actions })}</span>}
                {canAssess && r.status !== 'closed' && (
                  <span className="ml-auto flex gap-2">
                    {r.status === 'open' && <button disabled={busy} onClick={() => run(() => api.aiSystems.updateRisk(systemId, r.id, { status: 'mitigating' }))} className="hover:text-white underline">{t('risks.mitigate')}</button>}
                    {canAccept && r.status !== 'accepted' && <button disabled={busy} onClick={() => setAccepting(accepting === r.id ? null : r.id)} className="hover:text-white underline">{t('risks.accept')}</button>}
                    <button disabled={busy} onClick={() => run(() => api.aiSystems.updateRisk(systemId, r.id, { status: 'closed' }))} className="hover:text-white underline">{t('risks.closeRisk')}</button>
                  </span>
                )}
              </div>
              {r.description && <div className="mt-1 text-mgray/80">{r.description}</div>}
              {r.acceptance_note && <div className="mt-1">{t('risks.acceptedBy', { name: r.accepted_by_name ?? '—' })}: {r.acceptance_note}</div>}
              {accepting === r.id && (
                <div className="mt-2 flex gap-2">
                  <input value={acceptNote} onChange={e => setAcceptNote(e.target.value)} placeholder={t('risks.acceptanceNote')} className={INPUT} />
                  <button disabled={busy || !acceptNote.trim()} onClick={() => run(() => api.aiSystems.updateRisk(systemId, r.id, { status: 'accepted', treatment: 'accept', acceptance_note: acceptNote }))} className={BTN_PRIMARY}>{t('risks.confirmAccept')}</button>
                </div>
              )}
              <ThreadPanel objectType="risk" objectId={r.id} compact />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ── Zmiany przepisów (041): różnice z wdrożeń wydań katalogu i migawki oceny systemu ──
const DELTA_STYLE: Record<string, string> = {
  new_gap: 'border-red-700 text-red-300 bg-red-900/20', changed_revalidate: 'border-orange-700 text-orange-300 bg-orange-900/20',
  relaxed: 'border-green-700 text-green-300 bg-green-900/20', withdrawn: 'border-green-700 text-green-300 bg-green-900/20',
  date_shift: 'border-blue/40 text-blue-300 bg-blue/10', classification_review: 'border-purple-700 text-purple-300 bg-purple-900/20',
};

function ChangesPanel({ systemId }: { systemId: string }) {
  const t = useTranslations('regulatory');
  const fmt = useFormat();
  const [items, setItems] = useState<ComplianceDelta[]>([]);
  const [snapshots, setSnapshots] = useState<ComplianceSnapshot[]>([]);
  useEffect(() => {
    api.aiSystems.changes(systemId).then(r => { setItems(r.items); setSnapshots(r.snapshots); }).catch(() => { setItems([]); setSnapshots([]); });
  }, [systemId]);
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between">
        <h2 className="text-sm font-semibold text-white">{t('system.title')}</h2>
        {snapshots[0] && <span className="text-xs text-mgray">{t('system.snapshot', { version: snapshots[0].release_version ?? '—', overall: t(`system.overall.${snapshots[0].overall}`), gaps: snapshots[0].gaps, upcoming: snapshots[0].upcoming_gaps, date: fmt.date(snapshots[0].computed_at) })}</span>}
      </div>
      {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('system.empty')}</div> : (
        <ul className="divide-y divide-blue/10">
          {items.map(d => (
            <li key={d.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
              <span className={`text-[10px] px-1.5 py-0.5 rounded border ${DELTA_STYLE[d.kind] ?? ''}`}>{t(`kinds.${d.kind}`)}</span>
              <span className="text-white">{d.article_ref} — {d.title}</span>
              <span className="text-xs text-mgray">{d.jurisdiction}/{d.release_version}{d.effective_from ? ` · ${t('changes.effectiveFrom', { date: fmt.date(d.effective_from) })}` : ''}</span>
              {d.action_id && <span className={`text-xs ml-auto ${d.action_status === 'done' ? 'text-green-400' : 'text-orange-300'}`}>{t('changes.action', { status: d.action_status ?? '' })}{d.action_due_date ? ` · ${fmt.date(d.action_due_date)}` : ''}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ── Incydenty systemu (044) ─────────────────────────────────────────────────
function IncidentsPanel({ systemId, canManage }: { systemId: string; canManage: boolean }) {
  const t = useTranslations('incidents');
  const fmt = useFormat();
  const [items, setItems] = useState<Incident[] | null>(null);
  useEffect(() => { api.incidents.list({ system_id: systemId }).then(r => setItems(r.items)).catch(() => setItems([])); }, [systemId]);
  if (items === null) return null;
  const sevStyle = (s: string) => (s === 'critical' ? 'text-red-300' : s === 'major' ? 'text-orange-300' : 'text-mgray');
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between">
        <h2 className="text-sm font-semibold text-white">{t('systemPanel.title')}</h2>
        <div className="flex items-center gap-3">
          {canManage && <Link href={`/incidents?system=${systemId}&new=1`} className="text-xs text-teal hover:underline">{t('systemPanel.report')}</Link>}
          <Link href={`/incidents?system=${systemId}`} className="text-xs text-teal hover:underline">{t('systemPanel.all')}</Link>
        </div>
      </div>
      {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('systemPanel.none')}</div> : (
        <ul className="divide-y divide-blue/10">
          {items.slice(0, 8).map(i => (
            <li key={i.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
              <span className={`text-xs font-mono ${sevStyle(i.severity)}`}>{i.number}</span>
              <Link href={`/incidents/${i.id}`} className="text-white hover:text-teal">{i.title}</Link>
              <span className="text-xs text-mgray">{t(`severity.${i.severity}`)} · {t(`status.${i.status}`)}</span>
              <span className="text-xs text-mgray ml-auto">{fmt.dateTime(i.detected_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
