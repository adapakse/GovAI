'use client';

// Widok roli (krok 1g): strona startowa CRO / Compliance / CTO / CEO / Rady. Jeden komponent, układ bloków
// zależny od rodzaju; dane z GET /workspace/{kind}. Dostęp rozstrzyga API z uprawnień — użytkownik z kilkoma
// rolami przełącza się między widokami w menu.

import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, downloadSnapshotPdf, Snapshot, Workspace, WorkspaceKind } from '@/lib/api';
import KpiCard from '@/components/KpiCard';
import GovernanceBlock from '@/components/GovernanceBlock';
import { AskBoardQuestion } from '@/components/ThreadPanel';
import RiskBadge from '@/components/RiskBadge';
import { StageBadge } from '@/components/LifecyclePanel';
import { useFormat } from '@/lib/format';
import type { LifecycleStage, RiskLevel } from '@/lib/api';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const KINDS: WorkspaceKind[] = ['cro', 'compliance', 'cto', 'ceo', 'board'];

function heatColor(l: number, i: number): string {
  const s = l * i;
  if (s >= 15) return 'bg-red-900/60 text-red-300';
  if (s >= 8) return 'bg-orange-900/40 text-orange-300';
  return 'bg-green-900/60 text-green-300';
}

export default function WorkspacePage() {
  const { kind } = useParams<{ kind: string }>();
  const t = useTranslations('workspace');
  const tg = useTranslations('governance');
  const ts = useTranslations('systems');
  const tk = useTranslations('kris');
  const fmt = useFormat();
  const [data, setData] = useState<Workspace | null>(null);
  const [error, setError] = useState('');
  const [snaps, setSnaps] = useState<Snapshot[]>([]);
  const [canSnap, setCanSnap] = useState(false);
  const [snapTitle, setSnapTitle] = useState('');
  const [saving, setSaving] = useState(false);
  const [snapError, setSnapError] = useState('');

  const loadSnaps = (k: WorkspaceKind) => api.workspace.snapshots.list(k).then(r => { setSnaps(r.items); setCanSnap(r.can_create); }).catch(() => { setSnaps([]); setCanSnap(false); });
  const saveSnapshot = async () => {
    setSaving(true); setSnapError('');
    try { await api.workspace.snapshots.create(kind as WorkspaceKind, { title: snapTitle.trim() || undefined }); setSnapTitle(''); await loadSnaps(kind as WorkspaceKind); }
    catch (e) { setSnapError(e instanceof Error ? e.message : String(e)); }
    finally { setSaving(false); }
  };
  const changedCount = (s: Snapshot) => s.diff ? Object.values(s.diff).filter(d => d.delta !== 0).length : null;

  useEffect(() => {
    if (!KINDS.includes(kind as WorkspaceKind)) { setError(t('unknown')); return; }
    setData(null);
    api.workspace.get(kind as WorkspaceKind).then(d => { setData(d); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
    loadSnaps(kind as WorkspaceKind);
  }, [kind, t]);

  if (error) return <div className="text-red-400 text-sm">{error}</div>;
  if (!data) return <div className="text-mgray animate-pulse">{t('loading')}</div>;

  const sys = data.systems;
  const pct = (a: number, b: number) => (b > 0 ? Math.round((a / b) * 100) : 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t(`kinds.${kind}.title`)}</h1>
          <p className="text-mgray text-sm mt-0.5">{t(`kinds.${kind}.subtitle`)}</p>
          {kind === 'compliance' && <Link href="/compliance/changes" className="text-xs text-teal hover:underline">{t('goChanges')}</Link>}
        </div>
        {canSnap && (
          <form className="flex items-center gap-2" onSubmit={e => { e.preventDefault(); void saveSnapshot(); }}>
            <input value={snapTitle} onChange={e => setSnapTitle(e.target.value)} maxLength={200} placeholder={t('snapshots.titlePlaceholder')}
              className="bg-dark border border-blue/30 rounded px-3 py-1.5 text-sm text-white placeholder:text-mgray/60 w-64" />
            <button type="submit" disabled={saving} className="px-3 py-1.5 rounded bg-teal text-onaccent text-sm font-semibold hover:bg-teal/90 disabled:opacity-50">
              {saving ? t('snapshots.saving') : t('snapshots.save')}
            </button>
          </form>
        )}
      </div>
      {snapError && <div className="text-red-400 text-sm">{snapError}</div>}

      {/* Wskaźniki nagłówkowe — zależne od roli */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
        <KpiCard label={t('kpi.systems')} value={sys.total} sub={t('kpi.systemsSub', { high: (sys.by_risk.high ?? 0) + (sys.by_risk.unacceptable ?? 0), production: sys.by_stage.production ?? 0 })} />
        {data.risks && <KpiCard label={t('kpi.risksOpen')} value={data.risks.open} sub={t('kpi.risksSub', { high: data.risks.high, max: data.risks.max_score })} accent={data.risks.high > 0 ? 'red' : 'green'} />}
        {data.obligations && <KpiCard label={t('kpi.validated')} value={`${pct(data.obligations.validated, data.obligations.declared)}%`} sub={t('kpi.validatedSub', { validated: data.obligations.validated, declared: data.obligations.declared, gaps: data.obligations.declared_gaps })} accent={data.obligations.declared_gaps > 0 ? 'orange' : 'green'} />}
        {data.evidence && <KpiCard label={t('kpi.evidence')} value={data.evidence.current} sub={t('kpi.evidenceSub', { review: data.evidence.awaiting_review, expiring: data.evidence.expiring + data.evidence.expired })} accent={data.evidence.expired > 0 ? 'red' : data.evidence.awaiting_review > 0 ? 'orange' : 'teal'} />}
        {data.regulatory && <KpiCard label={t('kpi.regulatory')} value={data.regulatory.latest ? `${data.regulatory.latest.jurisdiction}/${data.regulatory.latest.version}` : '—'} sub={data.regulatory.latest ? t('kpi.regulatorySub', { systems: data.regulatory.latest.systems_affected, gaps: data.regulatory.latest.new_gaps, reval: data.regulatory.needs_revalidation }) : t('kpi.regulatoryNone')} accent={data.regulatory.latest && data.regulatory.latest.new_gaps > 0 ? 'orange' : 'teal'} />}
        {data.actions && <KpiCard label={t('kpi.actionsOpen')} value={data.actions.open} sub={t('kpi.actionsSub', { overdue: data.actions.overdue, critical: data.actions.critical_open })} accent={data.actions.overdue > 0 ? 'red' : 'teal'} />}
        {data.approvals && <KpiCard label={t('kpi.approvals')} value={data.approvals.length} sub={t('kpi.approvalsSub')} accent={data.approvals.length > 0 ? 'orange' : 'green'} />}
        {typeof data.approvals_pending === 'number' && <KpiCard label={t('kpi.approvals')} value={data.approvals_pending} sub={t('kpi.approvalsAllSub')} />}
        {data.incidents && <KpiCard label={t('kpi.incidents')} value={data.incidents.open} sub={t('kpi.incidentsSub', { critical: data.incidents.open_critical, escalated: data.incidents.escalated_open })} accent={data.incidents.open_critical > 0 ? 'red' : data.incidents.open > 0 ? 'orange' : 'green'} />}
        {data.discovery && data.discovery.resources > 0 && <KpiCard label={t('kpi.discovery')} value={data.discovery.coverage.unmanaged} sub={t('kpi.discoverySub', { total: data.discovery.resources, monitored: data.discovery.coverage.monitored + data.discovery.coverage.controlled, security: data.discovery.security_findings })} accent={data.discovery.coverage.unmanaged > 0 || data.discovery.security_findings > 0 ? 'orange' : 'green'} />}
        {data.access && <KpiCard label={t('kpi.access')} value={data.access.keys_overdue_rotation + data.access.shared_keys} sub={t('kpi.accessSub', { rotation: data.access.keys_overdue_rotation, shared: data.access.shared_keys, pending: data.access.requests_pending })} accent={data.access.requests_pending > 0 || data.access.keys_overdue_rotation > 0 ? 'orange' : 'green'} />}
        {data.integrations && <KpiCard label={t('kpi.integrations')} value={data.integrations.webhooks_total} sub={t('kpi.integrationsSub', { disabled: data.integrations.webhooks_disabled, failed: data.integrations.failed_24h, sentinel: data.integrations.sentinel_enabled ? (data.integrations.sentinel_error ? t('kpi.sentinelError') : t('kpi.sentinelOn')) : t('kpi.sentinelOff') })} accent={data.integrations.webhooks_disabled > 0 || data.integrations.failed_24h > 0 || data.integrations.sentinel_error ? 'orange' : 'teal'} />}
        {data.value && <KpiCard label={t('kpi.value')} value={fmt.number(data.value.annual_net, { style: 'currency', currency: data.value.currency, maximumFractionDigits: 0 })} sub={t('kpi.valueSub', { withCase: data.value.with_validated_case, systems: data.value.systems, accelerate: data.value.by_recommendation.accelerate, overrides: data.value.risk_overrides, pending: data.value.pending_validations })} accent={data.value.risk_overrides > 0 || data.value.without_case > 0 ? 'orange' : 'green'} />}
        {data.kris && <KpiCard label={t('kpi.kris')} value={data.kris.breaches_open} sub={t('kpi.krisSub', { critical: data.kris.critical, warn: data.kris.warn })} accent={data.kris.critical > 0 ? 'red' : data.kris.warn > 0 ? 'orange' : 'green'} />}
        {data.gateway && <KpiCard label={t('kpi.calls', { days: data.gateway.calls.days })} value={fmt.number ? fmt.number(data.gateway.calls.total) : data.gateway.calls.total} sub={t('kpi.callsSub', { blocked: data.gateway.calls.blocked, pii: data.gateway.calls.pii_detected, cost: data.gateway.calls.cost_eur.toFixed(2) })} />}
      </div>

      {/* Rada (BOARD-01): pytanie do zarządu z tematem karty */}
      {kind === 'board' && data.governance && (
        <AskBoardQuestion topics={(['risks', 'incidents', 'kris', 'obligations', 'regulatory', 'decisions'] as const)
          .filter(k => k === 'decisions' || data[k] !== undefined).map(k => ({ key: k, label: tg(`blocks.${k}`) }))} />
      )}

      {/* Ład (047): pytania rady, opinie niezależne, decyzje i zobowiązania */}
      {data.governance && <GovernanceBlock gov={data.governance} />}

      {/* Systemy wg etapu i ryzyka */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className={`${PANEL} p-4`}>
          <h2 className="text-sm font-semibold text-white mb-3">{t('systemsByStage')}</h2>
          <div className="flex flex-wrap gap-2">
            {(['proposed', 'assessment', 'pilot', 'production', 'rejected', 'retired'] as LifecycleStage[]).filter(s => sys.by_stage[s]).map(s => (
              <div key={s} className="flex items-center gap-2 text-sm"><StageBadge stage={s} /><span className="text-white font-semibold">{sys.by_stage[s]}</span></div>
            ))}
          </div>
          <h2 className="text-sm font-semibold text-white mt-4 mb-3">{t('systemsByRisk')}</h2>
          <div className="flex flex-wrap gap-3">
            {(['unacceptable', 'high', 'limited', 'minimal'] as RiskLevel[]).filter(r => sys.by_risk[r]).map(r => (
              <div key={r} className="flex items-center gap-2 text-sm"><RiskBadge level={r} /><span className="text-white font-semibold">{sys.by_risk[r]}</span></div>
            ))}
            {sys.by_risk.none ? <span className="text-xs text-mgray">{t('noRiskYet', { n: sys.by_risk.none })}</span> : null}
          </div>
        </div>

        {data.risks && 'heatmap' in data.risks && (
          <div className={`${PANEL} p-4`}>
            <h2 className="text-sm font-semibold text-white mb-3">{t('heatmap')}</h2>
            <div className="grid grid-cols-6 gap-1 text-xs">
              <div />
              {[1, 2, 3, 4, 5].map(i => <div key={i} className="text-center text-mgray">{t('impactShort')} {i}</div>)}
              {[5, 4, 3, 2, 1].map(l => (
                <div key={l} className="contents">
                  <div className="text-mgray">{t('likelihoodShort')} {l}</div>
                  {[1, 2, 3, 4, 5].map(i => {
                    const n = data.risks!.heatmap?.find(h => h.likelihood === l && h.impact === i)?.n ?? 0;
                    return <div key={i} className={`h-9 rounded flex items-center justify-center font-semibold ${n ? heatColor(l, i) : 'bg-dark/40 text-mgray/30'}`}>{n || ''}</div>;
                  })}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Wnioski do decyzji */}
      {data.approvals && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">{t('approvalsTitle')}</h2>
            <Link href="/approvals" className="text-xs text-teal hover:underline">{t('goApprovals')}</Link>
          </div>
          {data.approvals.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.approvals.map(a => (
                <li key={a.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <Link href={`/systems/${a.system_id}`} className="text-white hover:text-teal">{a.system_name}</Link>
                  <span className="text-mgray text-xs">→ {ts(`lifecycle.stages.${a.target_stage}`)}</span>
                  <RiskBadge level={a.risk_level} />
                  <span className="text-xs text-mgray">{t('pendingGates')}: {(a.pending_gates ?? []).map(g => ts(`lifecycle.gate.${g}`)).join(', ')}</span>
                  <span className="text-xs text-mgray ml-auto">{fmt.dateTime(a.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Ryzyka */}
      {data.risks && 'items' in data.risks && data.risks.items && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('topRisks')}</h2></div>
          {data.risks.items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.risks.items.map(r => (
                <li key={r.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className={`px-2 py-0.5 rounded text-xs font-semibold ${heatColor(r.likelihood, r.impact)}`}>{r.score}</span>
                  <Link href={`/systems/${r.system_id}`} className="text-white hover:text-teal">{r.title}</Link>
                  <span className="text-xs text-mgray">{r.system_name} · {ts(`assessment.risks.categories.${r.category}`)} · {ts(`assessment.risks.treatments.${r.treatment}`)} · {ts(`assessment.risks.status.${r.status}`)}</span>
                  {r.owner_name && <span className="text-xs text-mgray ml-auto">{r.owner_name}</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Obowiązki per system */}
      {data.obligations && 'systems' in data.obligations && data.obligations.systems && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('obligationsTitle')}</h2></div>
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('cols.system')}</th><th className="text-left px-4 py-2">{t('cols.risk')}</th>
              <th className="text-left px-4 py-2">{t('cols.stage')}</th><th className="text-right px-4 py-2">{t('cols.declared')}</th>
              <th className="text-right px-4 py-2">{t('cols.validated')}</th><th className="text-right px-4 py-2">{t('cols.gaps')}</th></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {data.obligations.systems.map(s => (
                <tr key={s.system_id} className="hover:bg-dark/40">
                  <td className="px-4 py-2"><Link href={`/systems/${s.system_id}`} className="text-white hover:text-teal">{s.name}</Link></td>
                  <td className="px-4 py-2"><RiskBadge level={s.risk_level} /></td>
                  <td className="px-4 py-2"><StageBadge stage={s.lifecycle_stage} /></td>
                  <td className="px-4 py-2 text-right text-mgray">{s.declared}/{s.required}</td>
                  <td className="px-4 py-2 text-right text-green-400">{s.validated}</td>
                  <td className={`px-4 py-2 text-right ${s.required - s.declared + s.declared_gaps > 0 ? 'text-orange-300' : 'text-mgray'}`}>{s.required - s.declared + s.declared_gaps}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Dowody wygasające */}
      {data.evidence?.expiring_items && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('evidenceExpiring')}</h2></div>
          {data.evidence.expiring_items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.evidence.expiring_items.map(e => (
                <li key={e.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <Link href={`/systems/${e.system_id}`} className="text-white hover:text-teal">{e.title}</Link>
                  <span className="text-xs text-mgray">{e.system_name} · {ts(`assessment.evidence.review.${e.review_status}`)}</span>
                  <span className={`text-xs ml-auto ${e.valid_until && new Date(e.valid_until) < new Date() ? 'text-red-300' : 'text-orange-300'}`}>{e.valid_until ? fmt.date(e.valid_until) : ''}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Działania */}
      {data.actions && 'items' in data.actions && data.actions.items && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('actionsTitle')}</h2></div>
          {data.actions.items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.actions.items.map(a => (
                <li key={a.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className={`text-xs ${a.severity === 'critical' ? 'text-red-300' : a.severity === 'major' ? 'text-orange-300' : 'text-mgray'}`}>{ts(`assessment.severity.${a.severity}`)}</span>
                  <Link href={`/systems/${a.system_id}`} className="text-white hover:text-teal">{a.title}</Link>
                  <span className="text-xs text-mgray">{a.system_name} · {ts(`assessment.actions.status.${a.status}`)}{a.owner_name ? ` · ${a.owner_name}` : ''}</span>
                  {a.due_date && <span className={`text-xs ml-auto ${a.overdue ? 'text-red-300' : 'text-mgray'}`}>{fmt.date(a.due_date)}{a.overdue ? ` · ${ts('assessment.actions.overdue')}` : ''}</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Bramki i agenci (CTO) */}
      {data.gateway && 'gateways' in data.gateway && data.gateway.gateways && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">{t('gatewaysTitle')}</h2>
            {data.gateway.agents && <span className="text-xs text-mgray">{t('agentsSummary', { active: data.gateway.agents.active, suspended: data.gateway.agents.suspended, oversight: data.gateway.oversight_pending })}</span>}
          </div>
          {data.gateway.gateways.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noGateways')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.gateway.gateways.map(g => (
                <li key={g.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className="text-white">{g.name}</span>
                  <span className="text-xs text-mgray font-mono">{g.gateway_version ?? '—'}</span>
                  <span className={`text-xs ${g.stale ? 'text-orange-300' : 'text-green-400'}`}>{g.stale ? t('stale') : g.status}</span>
                  {g.last_seen_at && <span className="text-xs text-mgray ml-auto">{fmt.dateTime(g.last_seen_at)}</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Incydenty (044) */}
      {data.incidents?.items && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">{t('incidentsTitle')}</h2>
            <Link href="/incidents" className="text-xs text-teal hover:underline">{t('goIncidents')}</Link>
          </div>
          {data.incidents.items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.incidents.items.map(i => (
                <li key={i.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className={`text-xs font-mono ${i.severity === 'critical' ? 'text-red-300' : i.severity === 'major' ? 'text-orange-300' : 'text-mgray'}`}>INC-{String(i.seq).padStart(4, '0')}</span>
                  <Link href={`/incidents/${i.id}`} className="text-white hover:text-teal">{i.title}</Link>
                  <span className="text-xs text-mgray">{i.system_name ?? '—'}{i.owner_name ? ` · ${i.owner_name}` : ''}{i.escalated_to ? ` · ↑ ${i.escalated_to.toUpperCase()}` : ''}</span>
                  <span className="text-xs text-mgray ml-auto">{fmt.dateTime(i.detected_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* KRI poza normą (044) */}
      {data.kris?.items && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">{t('krisTitle')}</h2>
            <Link href="/kris" className="text-xs text-teal hover:underline">{t('goKris')}</Link>
          </div>
          {data.kris.items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('krisOk')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.kris.items.map(k => (
                <li key={k.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className={`px-2 py-0.5 rounded text-xs font-semibold ${k.last_status === 'critical' ? 'bg-red-900/60 text-red-300' : 'bg-orange-900/40 text-orange-300'}`}>{k.last_value ?? '—'}{k.unit}</span>
                  <Link href="/kris" className="text-white hover:text-teal">{k.is_default ? tk(`codes.${k.code}`) : k.name}</Link>
                  <span className="text-xs text-mgray">{k.scope_name ?? ''}</span>
                  <span className="text-xs text-mgray ml-auto">{k.warn_threshold ?? '—'} / {k.critical_threshold ?? '—'}{k.unit}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Decyzje (CEO, rada) */}
      {data.decisions && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('decisionsTitle')}</h2></div>
          {data.decisions.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {data.decisions.map(d => (
                <li key={d.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className={`text-xs ${d.status === 'approved' ? 'text-green-400' : 'text-red-300'}`}>{ts(`lifecycle.requestStatus.${d.status}`)}</span>
                  <span className="text-white">{d.system_name}</span>
                  <span className="text-xs text-mgray">→ {ts(`lifecycle.stages.${d.target_stage}`)}</span>
                  <RiskBadge level={d.risk_level} />
                  {d.decided_at && <span className="text-xs text-mgray ml-auto">{fmt.dateTime(d.decided_at)}</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Zaległe przeglądy (compliance) */}
      {data.reviews_overdue && data.reviews_overdue.length > 0 && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('reviewsOverdue')}</h2></div>
          <ul className="divide-y divide-blue/10">
            {data.reviews_overdue.map(r => (
              <li key={r.id} className="px-4 py-2.5 text-sm flex items-center gap-3">
                <Link href={r.system_id ? `/systems/${r.system_id}` : `/agents/${r.id}`} className="text-white hover:text-teal">{r.name}</Link>
                <RiskBadge level={r.risk_level} />
                <span className="text-xs text-red-300 ml-auto">{fmt.date(r.next_review_date)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Migawki pakietu — zamrożony stan widoku z datą, różnica do poprzedniej, PDF */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20">
          <h2 className="text-sm font-semibold text-white">{t('snapshots.title')}</h2>
          <p className="text-xs text-mgray mt-0.5">{t('snapshots.hint')}</p>
        </div>
        {snaps.length === 0 ? <div className="p-4 text-sm text-mgray">{t('snapshots.none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {snaps.map(s => {
              const n = changedCount(s);
              return (
                <li key={s.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                  <span className="text-white">{s.title}</span>
                  <span className="text-xs text-mgray">{fmt.dateTime(s.created_at)}{s.created_by_name ? ` · ${t('snapshots.by', { by: s.created_by_name })}` : ''}</span>
                  <span className={`text-xs ${n === null ? 'text-mgray' : n > 0 ? 'text-orange-300' : 'text-green-400'}`}>
                    {n === null ? t('snapshots.first') : n > 0 ? t('snapshots.changed', { n }) : t('snapshots.unchanged')}
                  </span>
                  <button type="button" onClick={() => downloadSnapshotPdf(kind as WorkspaceKind, s).catch(e => setSnapError(e instanceof Error ? e.message : String(e)))}
                    className="ml-auto text-xs px-2 py-1 rounded border border-blue/30 text-teal hover:bg-blue/10">{t('snapshots.pdf')}</button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
