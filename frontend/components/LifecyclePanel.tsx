'use client';

// Panel cyklu życia systemu AI (migracja 034): etap, oczekujący wniosek z bramkami i decyzjami,
// złożenie / wycofanie wniosku, historia. Uprawnienia do bramek rozstrzyga API (can_decide_gates).

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, ApprovalRequest, GateDecision, LifecycleStage, LifecycleTarget, SystemLifecycle } from '@/lib/api';
import { useFormat } from '@/lib/format';

const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const PANEL = 'bg-navy rounded-lg border border-blue/30';
export const STAGE_STYLE: Record<LifecycleStage, string> = {
  proposed: 'bg-gray-500/20 text-mgray', assessment: 'bg-yellow-500/15 text-yellow-300', pilot: 'bg-blue-500/15 text-blue-300',
  production: 'bg-green-500/15 text-green-400', rejected: 'bg-red-500/15 text-red-300', retired: 'bg-gray-600/30 text-mgray/70',
};
const GATE_STYLE: Record<string, string> = {
  pending: 'text-mgray', approved: 'text-green-400', rejected: 'text-red-300', returned: 'text-orange-300',
};

export function StageBadge({ stage }: { stage: LifecycleStage }) {
  const t = useTranslations('systems.lifecycle');
  return <span className={`text-xs px-2 py-0.5 rounded ${STAGE_STYLE[stage]}`}>{t(`stages.${stage}`)}</span>;
}

export default function LifecyclePanel({ systemId, canSubmit, onChanged }: {
  systemId: string; canSubmit: boolean; onChanged?: () => void;
}) {
  const t = useTranslations('systems.lifecycle');
  const fmt = useFormat();
  const [lc, setLc] = useState<SystemLifecycle | null>(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.aiSystems.lifecycle(systemId).then(x => { setLc(x); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, [systemId]);
  useEffect(() => { load(); }, [load]);

  async function run(fn: () => Promise<SystemLifecycle>) {
    setBusy(true);
    try { setLc(await fn()); setError(''); setComment(''); setNote(''); onChanged?.(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  if (!lc) return <div className={`${PANEL} p-4 text-sm text-mgray`}>{error || '…'}</div>;
  const cur = lc.current;
  const gateLabel = (g: string) => (['classification', 'technical', 'risk', 'production'].includes(g) ? t(`gate.${g}`) : g);

  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-semibold text-white">{t('title')}</h2>
        <StageBadge stage={lc.stage} />
        <span className="text-xs text-mgray">{lc.settings.lifecycle_enforced ? t('enforced') : t('notEnforced')}</span>
      </div>
      <div className="p-4 space-y-4 text-sm">
        {lc.note === 'legacy_unapproved' && <p className="text-xs text-orange-300">{t('legacy')}</p>}
        {error && <p className="text-red-400 text-xs">{error}</p>}

        {cur ? (
          <div className="space-y-3">
            <div className="text-white">
              {t('pending', { stage: t(`stages.${cur.target_stage}`) })}
              <span className="text-mgray text-xs ml-2">{t('requestedBy', { name: cur.requested_by_name ?? '—' })} · {fmt.dateTime(cur.created_at)}</span>
            </div>
            <GateList request={cur} gateLabel={gateLabel} />
            {cur.self_approval_conflict && <p className="text-xs text-orange-300">{t('selfConflict')}</p>}
            {!cur.self_approval_conflict && (cur.can_decide_gates ?? []).length === 0 && <p className="text-xs text-mgray">{t('noRights')}</p>}
            {(cur.can_decide_gates ?? []).length > 0 && (
              <div className="space-y-2">
                <textarea value={comment} onChange={e => setComment(e.target.value)} rows={2} placeholder={t('comment')} className={INPUT} />
                {(cur.can_decide_gates ?? []).map(g => (
                  <div key={g} className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-mgray w-56">{gateLabel(g)}</span>
                    {(['approve', 'reject', 'return', 'reservation'] as GateDecision[]).map(d => (
                      <button key={d} disabled={busy}
                        onClick={() => run(() => api.aiSystems.decide(systemId, cur.id, g, d, comment || undefined))}
                        className={`text-xs px-3 py-1 rounded border ${d === 'approve' ? 'border-green-400/50 text-green-400 hover:bg-green-500/10'
                          : d === 'reject' ? 'border-red-400/50 text-red-300 hover:bg-red-500/10'
                          : 'border-blue/40 text-mgray hover:text-white'} disabled:opacity-40`}>
                        {t(`decide.${d}`)}
                      </button>
                    ))}
                  </div>
                ))}
              </div>
            )}
            {canSubmit && (
              <button disabled={busy} onClick={() => run(() => api.aiSystems.cancelRequest(systemId))}
                className="text-xs text-mgray hover:text-white underline">{t('cancel')}</button>
            )}
          </div>
        ) : canSubmit && (lc.can_request.pilot || lc.can_request.production) ? (
          <div className="space-y-2">
            <input value={note} onChange={e => setNote(e.target.value)} placeholder={t('note')} className={INPUT} maxLength={1000} />
            <div className="flex flex-wrap gap-2">
              {(['pilot', 'production'] as LifecycleTarget[]).filter(tg => lc.can_request[tg]).map(tg => (
                <button key={tg} disabled={busy} onClick={() => run(() => api.aiSystems.requestStage(systemId, tg, note || undefined))}
                  className="px-3 py-1.5 text-xs bg-teal text-dark font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50">
                  {t(`request.${tg}`)}
                </button>
              ))}
            </div>
            <p className="text-xs text-mgray/70">{t('templatesHint', { risk: lc.risk_level })}
              {(['pilot', 'production'] as LifecycleTarget[]).map(tg => lc.templates[tg] && (
                <span key={tg} className="ml-2">{t(`stages.${tg}`)}: {lc.templates[tg]!.blocked ? t('blocked')
                  : (lc.templates[tg]!.gates.map(g => gateLabel(g.gate)).join(' → ') || '—')}</span>
              ))}
            </p>
          </div>
        ) : null}

        {lc.history.filter(h => h.status !== 'pending').length > 0 && (
          <div>
            <h3 className="text-xs uppercase tracking-wider text-mgray mb-1">{t('history')}</h3>
            <ul className="divide-y divide-blue/10">
              {lc.history.filter(h => h.status !== 'pending').map(h => (
                <li key={h.id} className="py-1.5 text-xs text-mgray flex flex-wrap gap-x-3">
                  <span className="text-white">{t(`stages.${h.target_stage}`)}</span>
                  <span>{t(`requestStatus.${h.status}`)}</span>
                  <span>{fmt.dateTime(h.decided_at ?? h.created_at)}</span>
                  <span>{h.requested_by_name ?? ''}</span>
                  {(h.decisions ?? []).map(d => (
                    <span key={d.id} className="text-mgray/70">{gateLabel(d.gate)}: {t(`decide.${d.decision}`)} ({d.user_name ?? d.user_email ?? '—'}){d.comment ? ` — ${d.comment}` : ''}</span>
                  ))}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

export function GateList({ request, gateLabel }: { request: ApprovalRequest; gateLabel: (g: string) => string }) {
  const t = useTranslations('systems.lifecycle');
  return (
    <div>
      <div className="text-xs uppercase tracking-wider text-mgray mb-1">{t('gates')}</div>
      <ul className="space-y-1">
        {request.gates.map(g => (
          <li key={g.gate} className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-white w-56">{gateLabel(g.gate)}</span>
            <span className={GATE_STYLE[g.status]}>{t(`gateStatus.${g.status}`)}</span>
            <span className="text-mgray">{t('approvals', { n: g.approvals, min: g.min_approvals })}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
