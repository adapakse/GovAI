'use client';

// Decyzje i zobowiązania (047; CEO-04, BOARD-05): rejestr decyzji zarządczych (bez edycji — korekta to nowa decyzja
// zastępująca), decyzje z cyklu życia systemów obok, zobowiązania z terminami i zamknięciem z dowodem.
// Rejestr nie zastępuje uchwał organów — dopisek na górze strony i w PDF pakietów.

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useAuth } from '@/components/AuthProvider';
import ThreadPanel from '@/components/ThreadPanel';
import { api, Commitment, CommitmentStatus, Decision, DecisionBody, LifecycleDecision } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-onaccent font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';
const BODIES: DecisionBody[] = ['management', 'risk_committee', 'board', 'audit_committee'];
const OUTCOME_STYLE: Record<string, string> = { approved: 'text-green-400', rejected: 'text-red-300', deferred: 'text-orange-300' };

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }

type DecisionForm = { title: string; context: string; recommendation: string; alternatives: string; body: DecisionBody;
  outcome: Decision['outcome']; rationale: string; decided_at: string; supersedes_id?: string };

export default function DecisionsPage() {
  const t = useTranslations('governance');
  const fmt = useFormat();
  const { user } = useAuth();
  const [items, setItems] = useState<Decision[]>([]);
  const [lifecycle, setLifecycle] = useState<LifecycleDecision[]>([]);
  const [commitments, setCommitments] = useState<Commitment[]>([]);
  const [canRecord, setCanRecord] = useState(false);
  const [canCommit, setCanCommit] = useState(false);
  const [form, setForm] = useState<DecisionForm | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [cform, setCform] = useState<{ decision_id: string; title: string; due_date: string } | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.decisions.list().then(r => { setItems(r.items); setLifecycle(r.lifecycle); setCanRecord(r.can_record); }).catch(e => setError(errMsg(e)));
    api.commitments.list().then(r => { setCommitments(r.items); setCanCommit(r.can_create); }).catch(e => setError(errMsg(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const blank = (supersedes?: Decision): DecisionForm => ({
    title: supersedes ? supersedes.title : '', context: supersedes?.context ?? '', recommendation: supersedes?.recommendation ?? '',
    alternatives: (supersedes?.alternatives ?? []).map(a => a.title).join('\n'), body: supersedes?.body ?? 'management',
    outcome: 'approved', rationale: '', decided_at: new Date().toISOString().slice(0, 10), supersedes_id: supersedes?.id,
  });
  const save = async () => {
    if (!form) return;
    setBusy(true); setError('');
    try {
      await api.decisions.create({
        title: form.title.trim(), context: form.context || null, recommendation: form.recommendation || null, body: form.body,
        outcome: form.outcome, rationale: form.rationale || null, decided_at: form.decided_at,
        alternatives: form.alternatives.split('\n').map(s => s.trim()).filter(Boolean).map(title => ({ title })),
        ...(form.supersedes_id ? { supersedes_id: form.supersedes_id } : {}),
      });
      setForm(null); load();
    } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };
  const addCommitment = async () => {
    if (!cform) return;
    setBusy(true); setError('');
    try { await api.commitments.create({ decision_id: cform.decision_id, title: cform.title.trim(), due_date: cform.due_date || undefined }); setCform(null); load(); }
    catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };
  const setStatus = async (c: Commitment, status: CommitmentStatus) => {
    setError('');
    try { await api.commitments.update(c.id, { status }); load(); } catch (e) { setError(errMsg(e)); }
  };
  const canChange = (c: Commitment) => canRecord || (!!user?.id && c.owner_user_id === user.id);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('decisionsTitle')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('decisionsSubtitle')}</p>
        </div>
        {canRecord && !form && <button className={BTN_PRIMARY} onClick={() => setForm(blank())}>{t('newDecision')}</button>}
      </div>
      <div className="text-xs text-orange-300 border border-orange-900/50 bg-orange-900/10 rounded-lg px-3 py-2">{t('resolutionsNote')}</div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      {form && (
        <div className={`${PANEL} p-4 space-y-2`}>
          {form.supersedes_id && <p className="text-xs text-orange-300">{t('supersedesHint')}</p>}
          <input className={INPUT} maxLength={200} value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} placeholder={t('decisionTitle')} />
          <textarea className={INPUT} rows={2} value={form.context} onChange={e => setForm({ ...form, context: e.target.value })} placeholder={t('context')} />
          <textarea className={INPUT} rows={2} value={form.recommendation} onChange={e => setForm({ ...form, recommendation: e.target.value })} placeholder={t('recommendation')} />
          <textarea className={INPUT} rows={2} value={form.alternatives} onChange={e => setForm({ ...form, alternatives: e.target.value })} placeholder={t('alternativesHint')} />
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <select className={INPUT} value={form.body} onChange={e => setForm({ ...form, body: e.target.value as DecisionBody })}>
              {BODIES.map(b => <option key={b} value={b}>{t(`bodies.${b}`)}</option>)}
            </select>
            <select className={INPUT} value={form.outcome} onChange={e => setForm({ ...form, outcome: e.target.value as Decision['outcome'] })}>
              {(['approved', 'rejected', 'deferred'] as const).map(o => <option key={o} value={o}>{t(`outcomes.${o}`)}</option>)}
            </select>
            <input type="date" className={INPUT} value={form.decided_at} onChange={e => setForm({ ...form, decided_at: e.target.value })} />
          </div>
          <textarea className={INPUT} rows={2} value={form.rationale} onChange={e => setForm({ ...form, rationale: e.target.value })} placeholder={t('rationale')} />
          <div className="flex gap-2">
            <button className={BTN_PRIMARY} disabled={busy || form.title.trim().length < 3} onClick={() => void save()}>{t('submit')}</button>
            <button className={BTN} onClick={() => setForm(null)}>{t('cancel')}</button>
          </div>
        </div>
      )}

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('register')}</h2></div>
        {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {items.map(d => (
              <li key={d.id} className="px-4 py-3 text-sm">
                <div className="flex flex-wrap items-center gap-3">
                  <span className="font-mono text-xs text-mgray">{d.number}</span>
                  <button className="text-white hover:text-teal text-left" onClick={() => setOpenId(openId === d.id ? null : d.id)}>{d.title}</button>
                  <span className={`text-xs ${OUTCOME_STYLE[d.outcome]}`}>{t(`outcomes.${d.outcome}`)}</span>
                  <span className="text-xs text-mgray">{t(`bodies.${d.body}`)}{d.system_name ? ` · ${d.system_name}` : ''}</span>
                  {d.superseded_by && <span className="text-xs px-1.5 py-0.5 rounded bg-gray-500/20 text-mgray">{t('superseded')}</span>}
                  {d.supersedes_id && <span className="text-xs text-mgray">{t('supersedes')}</span>}
                  <span className="text-xs text-mgray ml-auto">{fmt.date(d.decided_at)} · {d.recorded_by_name ?? '—'}</span>
                </div>
                {openId === d.id && (
                  <div className="mt-2 space-y-2 text-xs text-mgray">
                    {d.context && <p><span className="text-white">{t('context')}:</span> {d.context}</p>}
                    {d.recommendation && <p><span className="text-white">{t('recommendation')}:</span> {d.recommendation}</p>}
                    {d.alternatives.length > 0 && <p><span className="text-white">{t('alternatives')}:</span> {d.alternatives.map(a => a.title).join(' · ')}</p>}
                    {d.rationale && <p><span className="text-white">{t('rationale')}:</span> {d.rationale}</p>}
                    <div className="flex gap-2">
                      {canRecord && !d.superseded_by && <button className={BTN} onClick={() => setForm(blank(d))}>{t('correct')}</button>}
                      {canCommit && <button className={BTN} onClick={() => setCform({ decision_id: d.id, title: '', due_date: '' })}>{t('addCommitment')}</button>}
                    </div>
                    {cform?.decision_id === d.id && (
                      <div className="flex flex-wrap gap-2">
                        <input className={`${INPUT} md:w-96`} value={cform.title} maxLength={200} onChange={e => setCform({ ...cform, title: e.target.value })} placeholder={t('commitmentTitle')} />
                        <input type="date" className={`${INPUT} md:w-44`} value={cform.due_date} onChange={e => setCform({ ...cform, due_date: e.target.value })} />
                        <button className={BTN_PRIMARY} disabled={busy || cform.title.trim().length < 3} onClick={() => void addCommitment()}>{t('submit')}</button>
                      </div>
                    )}
                    <ThreadPanel objectType="decision" objectId={d.id} compact />
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('commitmentsTitle')}</h2></div>
        {commitments.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {commitments.map(c => (
              <li key={c.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className="text-white">{c.title}</span>
                <span className="text-xs text-mgray">{c.decision_title ?? c.thread_title ?? ''}{c.owner_name ? ` · ${c.owner_name}` : ''}</span>
                <span className="text-xs px-1.5 py-0.5 rounded border border-blue/30 text-mgray">{t(`commitmentStatus.${c.status}`)}</span>
                {c.due_date && <span className={`text-xs ${c.overdue ? 'text-red-300' : 'text-mgray'}`}>{fmt.date(c.due_date)}{c.overdue ? ` · ${t('overdue')}` : ''}</span>}
                {canChange(c) && (c.status === 'open' || c.status === 'in_progress') && (
                  <span className="ml-auto flex gap-2">
                    {c.status === 'open' && <button className={BTN} onClick={() => void setStatus(c, 'in_progress')}>{t('commitmentStatus.in_progress')}</button>}
                    <button className={BTN} onClick={() => void setStatus(c, 'done')}>{t('commitmentStatus.done')}</button>
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('lifecycleDecisions')}</h2></div>
        {lifecycle.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {lifecycle.map(d => (
              <li key={d.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <Link href={`/systems/${d.system_id}`} className="text-white hover:text-teal">{d.system_name}</Link>
                <span className="text-xs text-mgray">→ {d.target_stage}</span>
                <span className={`text-xs ${OUTCOME_STYLE[d.outcome]}`}>{t(`outcomes.${d.outcome}`)}</span>
                <span className="text-xs text-mgray ml-auto">{d.decided_at ? fmt.date(d.decided_at) : ''}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
