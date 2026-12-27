'use client';

// Karta incydentu (044): oś zdarzeń, przejścia statusów (zamknięcie z dowodem, maker–checker po stronie API),
// eskalacja do CRO / zarządu, containment = zawieszenie agenta z potwierdzeniem, działania naprawcze.

import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useAuth } from '@/components/AuthProvider';
import ThreadPanel from '@/components/ThreadPanel';
import { api, Agent, Evidence, Incident, IncidentStatus, Severity } from '@/lib/api';
import { useFormat } from '@/lib/format';
import { SEVERITY_STYLE, STATUS_STYLE } from '@/lib/incidents-ui';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-onaccent font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';
const BTN_DANGER = 'px-3 py-1.5 text-xs rounded-lg border border-red-700 text-red-300 hover:bg-red-900/30 disabled:opacity-40';
const OPEN: IncidentStatus[] = ['open', 'investigating', 'contained'];
const NEXT: Record<IncidentStatus, IncidentStatus[]> = {
  open: ['investigating', 'closed', 'rejected'], investigating: ['closed', 'rejected'], contained: ['investigating', 'closed'], closed: [], rejected: [],
};

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }

export default function IncidentPage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations('incidents');
  const fmt = useFormat();
  const { user } = useAuth();
  const can = (p: string) => (user?.permissions ?? []).includes(p);
  const [inc, setInc] = useState<Incident | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [target, setTarget] = useState<IncidentStatus | ''>('');
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [evidenceId, setEvidenceId] = useState('');
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agentId, setAgentId] = useState('');
  const [confirmContain, setConfirmContain] = useState(false);
  const [escalateTo, setEscalateTo] = useState<'cro' | 'ceo'>('cro');
  const [action, setAction] = useState({ title: '', severity: 'major' as Severity, due_date: '' });
  const [rootCause, setRootCause] = useState('');

  const load = useCallback(() => {
    api.incidents.get(id).then(i => { setInc(i); setRootCause(i.root_cause ?? ''); setAgentId(i.agent_id ?? ''); setError(''); }).catch(e => setError(errMsg(e)));
  }, [id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!inc?.system_id) return;
    api.aiSystems.evidence(inc.system_id).then(setEvidence).catch(() => setEvidence([]));
  }, [inc?.system_id]);
  useEffect(() => { api.agents.list().then(a => setAgents(Array.isArray(a) ? a : [])).catch(() => setAgents([])); }, []);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError('');
    try { await fn(); setNote(''); setTarget(''); setConfirmContain(false); load(); } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };

  if (error && !inc) return <div className="text-red-400 text-sm">{error}</div>;
  if (!inc) return <div className="text-mgray animate-pulse">{t('loading')}</div>;
  const isOpen = OPEN.includes(inc.status);
  const needsEvidence = target === 'closed' && (inc.severity === 'critical' || inc.severity === 'major');

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="text-xs text-mgray font-mono"><Link href="/incidents" className="hover:text-teal">{t('title')}</Link> / {inc.number}</div>
          <h1 className="text-2xl font-bold text-white mt-1">{inc.title}</h1>
          <div className="flex flex-wrap items-center gap-2 mt-2 text-xs">
            <span className={`px-2 py-0.5 rounded font-semibold ${SEVERITY_STYLE[inc.severity]}`}>{t(`severity.${inc.severity}`)}</span>
            <span className={`px-2 py-0.5 rounded border ${STATUS_STYLE[inc.status]}`}>{t(`status.${inc.status}`)}</span>
            <span className="text-mgray">{t(`kind.${inc.kind}`)} · {t(`source.${inc.source}`)}</span>
            {inc.escalated_to && <span className="px-2 py-0.5 rounded border border-red-700 text-red-300">{t('escalatedTo', { to: inc.escalated_to.toUpperCase() })}</span>}
          </div>
        </div>
        <div className="text-xs text-mgray text-right space-y-0.5">
          <div>{t('detail.detected')}: <span className="text-white">{fmt.dateTime(inc.detected_at)}</span></div>
          {inc.contained_at && <div>{t('detail.contained')}: <span className="text-white">{fmt.dateTime(inc.contained_at)}</span></div>}
          {inc.closed_at && <div>{t('detail.closed')}: <span className="text-white">{fmt.dateTime(inc.closed_at)}</span></div>}
          <div>{t('detail.owner')}: <span className="text-white">{inc.owner_name ?? '—'}</span></div>
          <div>{t('detail.reportedBy')}: <span className="text-white">{inc.created_by_name ?? '—'}</span></div>
        </div>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 space-y-6">
          <div className={`${PANEL} p-4 space-y-3 text-sm`}>
            <div><div className="text-xs uppercase tracking-wider text-mgray">{t('detail.description')}</div><p className="text-white mt-0.5 whitespace-pre-wrap">{inc.description || '—'}</p></div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div><div className="text-xs uppercase tracking-wider text-mgray">{t('detail.system')}</div>
                <div className="text-white mt-0.5">{inc.system_id ? <Link href={`/systems/${inc.system_id}`} className="hover:text-teal">{inc.system_name}</Link> : '—'}</div></div>
              <div><div className="text-xs uppercase tracking-wider text-mgray">{t('detail.agent')}</div>
                <div className="text-white mt-0.5">{inc.agent_name ?? '—'}{inc.agent_status ? <span className="text-xs text-mgray"> · {inc.agent_status}</span> : null}</div></div>
              <div><div className="text-xs uppercase tracking-wider text-mgray">{t('detail.impact')}</div><div className="text-white mt-0.5">{inc.impact || '—'}{inc.affected_count != null ? ` (${t('detail.affected', { n: inc.affected_count })})` : ''}</div></div>
              <div><div className="text-xs uppercase tracking-wider text-mgray">{t('detail.rootCause')}</div>
                {isOpen && can('incidents.manage') ? (
                  <div className="flex gap-2 mt-0.5">
                    <input value={rootCause} onChange={e => setRootCause(e.target.value)} className={`${INPUT} flex-1`} placeholder={t('detail.rootCausePlaceholder')} />
                    <button type="button" disabled={busy || rootCause === (inc.root_cause ?? '')} onClick={() => run(() => api.incidents.update(inc.id, { root_cause: rootCause || null }))} className={BTN}>{t('detail.save')}</button>
                  </div>
                ) : <div className="text-white mt-0.5">{inc.root_cause || '—'}</div>}
              </div>
            </div>
            {(inc.closure_note || inc.closure_evidence_title) && (
              <div className="border-t border-blue/20 pt-3">
                <div className="text-xs uppercase tracking-wider text-mgray">{t('detail.closure')}</div>
                <div className="text-white mt-0.5">{inc.closure_note || '—'}</div>
                {inc.closure_evidence_title && <div className="text-xs text-mgray mt-0.5">{t('detail.closureEvidence')}: {inc.closure_evidence_title}</div>}
              </div>
            )}
          </div>

          {/* Działania naprawcze */}
          <div className={PANEL}>
            <div className="p-4 border-b border-blue/20 flex items-center justify-between"><h2 className="text-sm font-semibold text-white">{t('detail.actions')}</h2></div>
            {(inc.actions ?? []).length === 0 ? <div className="p-4 text-sm text-mgray">{t('detail.noActions')}</div> : (
              <ul className="divide-y divide-blue/10">
                {(inc.actions ?? []).map(a => (
                  <li key={a.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                    <span className={`text-xs ${a.severity === 'critical' ? 'text-red-300' : a.severity === 'major' ? 'text-orange-300' : 'text-mgray'}`}>{t(`severity.${a.severity}`)}</span>
                    <Link href={`/systems/${a.system_id}`} className="text-white hover:text-teal">{a.title}</Link>
                    <span className="text-xs text-mgray">{a.status}{a.owner_name ? ` · ${a.owner_name}` : ''}</span>
                    {a.due_date && <span className="text-xs text-mgray ml-auto">{fmt.date(a.due_date)}</span>}
                  </li>
                ))}
              </ul>
            )}
            {isOpen && (can('remediation.manage') || can('incidents.manage')) && inc.system_id && (
              <form className="p-4 border-t border-blue/20 flex flex-wrap gap-2" onSubmit={e => { e.preventDefault(); void run(async () => { await api.incidents.addAction(inc.id, { title: action.title.trim(), severity: action.severity, due_date: action.due_date || undefined }); setAction({ title: '', severity: 'major', due_date: '' }); }); }}>
                <input required minLength={3} value={action.title} onChange={e => setAction({ ...action, title: e.target.value })} placeholder={t('detail.actionTitle')} className={`${INPUT} flex-1 min-w-[200px]`} />
                <select value={action.severity} onChange={e => setAction({ ...action, severity: e.target.value as Severity })} className={INPUT}>
                  {(['critical', 'major', 'minor'] as Severity[]).map(s => <option key={s} value={s}>{t(`severity.${s}`)}</option>)}
                </select>
                <input type="date" value={action.due_date} onChange={e => setAction({ ...action, due_date: e.target.value })} className={INPUT} />
                <button type="submit" disabled={busy} className={BTN_PRIMARY}>{t('detail.addAction')}</button>
              </form>
            )}
          </div>

          {/* Oś zdarzeń */}
          <div className={PANEL}>
            <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('detail.timeline')}</h2></div>
            <ul className="divide-y divide-blue/10">
              {(inc.events ?? []).map(e => (
                <li key={e.id} className="px-4 py-2.5 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-white">{t(`event.${e.kind}`, { from: e.from_status ? t(`status.${e.from_status}`) : '', to: e.to_status ? t(`status.${e.to_status}`) : '', agent: String((e.payload as Record<string, unknown>).agent_name ?? ''), to_role: String((e.payload as Record<string, unknown>).escalated_to ?? '').toUpperCase() })}</span>
                    <span className="text-xs text-mgray ml-auto">{e.user_name ?? '—'} · {fmt.dateTime(e.created_at)}</span>
                  </div>
                  {e.note && <p className="text-xs text-mgray mt-0.5">{e.note}</p>}
                </li>
              ))}
            </ul>
          </div>
        </div>

        {/* Akcje */}
        <div className="space-y-6">
          {isOpen && (can('incidents.manage') || can('incidents.close')) && (
            <div className={`${PANEL} p-4 space-y-3`}>
              <h2 className="text-sm font-semibold text-white">{t('detail.changeStatus')}</h2>
              <select value={target} onChange={e => setTarget(e.target.value as IncidentStatus | '')} className={`${INPUT} w-full`}>
                <option value="">{t('detail.pickStatus')}</option>
                {NEXT[inc.status].filter(s => (s === 'closed' || s === 'rejected') ? can('incidents.close') : can('incidents.manage')).map(s => <option key={s} value={s}>{t(`status.${s}`)}</option>)}
              </select>
              {needsEvidence && (
                <div>
                  <select value={evidenceId} onChange={e => setEvidenceId(e.target.value)} className={`${INPUT} w-full`}>
                    <option value="">{t('detail.pickEvidence')}</option>
                    {evidence.filter(e => e.status === 'current').map(e => <option key={e.id} value={e.id}>{e.title} (v{e.version})</option>)}
                  </select>
                  <p className="text-xs text-mgray mt-1">{inc.system_id ? t('detail.evidenceHint') : t('detail.evidenceNoSystem')}</p>
                </div>
              )}
              <textarea value={note} onChange={e => setNote(e.target.value)} rows={2} placeholder={t('detail.note')} className={`${INPUT} w-full`} />
              {target === 'closed' && inc.severity === 'critical' && <p className="text-xs text-orange-300">{t('detail.makerChecker')}</p>}
              <button type="button" disabled={busy || !target || (needsEvidence && !evidenceId)}
                onClick={() => run(() => api.incidents.transition(inc.id, { status: target as IncidentStatus, note: note || undefined, closure_evidence_id: needsEvidence ? evidenceId : undefined }))}
                className={`${BTN_PRIMARY} w-full`}>{t('detail.apply')}</button>
            </div>
          )}

          {isOpen && can('incidents.manage') && (
            <div className={`${PANEL} p-4 space-y-3`}>
              <h2 className="text-sm font-semibold text-white">{t('detail.escalate')}</h2>
              <select value={escalateTo} onChange={e => setEscalateTo(e.target.value as 'cro' | 'ceo')} className={`${INPUT} w-full`}>
                <option value="cro">{t('detail.toCro')}</option><option value="ceo">{t('detail.toCeo')}</option>
              </select>
              <button type="button" disabled={busy} onClick={() => run(() => api.incidents.escalate(inc.id, escalateTo, note || undefined))} className={`${BTN} w-full`}>{t('detail.escalateNow')}</button>
            </div>
          )}

          {isOpen && (can('incidents.manage') || can('agents.status')) && (
            <div className={`${PANEL} p-4 space-y-3`}>
              <h2 className="text-sm font-semibold text-white">{t('detail.containment')}</h2>
              <p className="text-xs text-mgray">{t('detail.containmentHint')}</p>
              {inc.contained_agent_id ? (
                <button type="button" disabled={busy} onClick={() => run(() => api.incidents.release(inc.id, note || undefined))} className={`${BTN} w-full`}>{t('detail.release')}</button>
              ) : (
                <>
                  <select value={agentId} onChange={e => setAgentId(e.target.value)} className={`${INPUT} w-full`}>
                    <option value="">{t('detail.pickAgent')}</option>
                    {agents.filter(a => a.status !== 'retired').map(a => <option key={a.id} value={a.id}>{a.name} · {a.status}</option>)}
                  </select>
                  {!confirmContain ? (
                    <button type="button" disabled={busy || !agentId} onClick={() => setConfirmContain(true)} className={`${BTN_DANGER} w-full`}>{t('detail.suspendAgent')}</button>
                  ) : (
                    <div className="space-y-2">
                      <p className="text-xs text-red-300">{t('detail.suspendConfirm', { agent: agents.find(a => a.id === agentId)?.name ?? '' })}</p>
                      <div className="flex gap-2">
                        <button type="button" onClick={() => setConfirmContain(false)} className={`${BTN} flex-1`}>{t('form.cancel')}</button>
                        <button type="button" disabled={busy} onClick={() => run(() => api.incidents.contain(inc.id, agentId, note || undefined))} className={`${BTN_DANGER} flex-1`}>{t('detail.suspendNow')}</button>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </div>
      {inc && <ThreadPanel objectType="incident" objectId={inc.id} />}
    </div>
  );
}
