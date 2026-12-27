'use client';

// Symulator polityk (etap 2b, CTO-08 / CORE-10): przykładowa rozmowa → decyzja bramki krok po kroku
// (agent → model → PII → polityki → wrażliwość → routing → koszt) bez wywołania dostawcy i bez audytu ruchu.
// Przypadki testowe: zapisane rozmowy z oczekiwanym wynikiem, uruchamiane ręcznie i po każdej zmianie polityk.

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Agent, PolicyTestCase, SimulationResult, SimulationStep, TestRunResult } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const OUTCOMES = ['allowed', 'blocked', 'oversight_required'] as const;

function outcomeColor(o: string): string {
  if (o === 'allowed') return 'text-green-400 border-green-800 bg-green-900/20';
  if (o === 'oversight_required') return 'text-orange-300 border-orange-800 bg-orange-900/20';
  return 'text-red-300 border-red-800 bg-red-900/20';
}
function statusDot(s: SimulationStep['status']): string {
  return s === 'ok' ? 'bg-green-400' : s === 'warn' ? 'bg-orange-300' : s === 'blocked' ? 'bg-red-400' : 'bg-mgray/40';
}

export default function PolicySimulator() {
  const t = useTranslations('policies');
  const fmt = useFormat();
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agentId, setAgentId] = useState('');
  const [system, setSystem] = useState('');
  const [user, setUser] = useState('');
  const [model, setModel] = useState('');
  const [draftKeywords, setDraftKeywords] = useState('');
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<SimulationResult | null>(null);
  const [error, setError] = useState('');
  const [cases, setCases] = useState<PolicyTestCase[]>([]);
  const [caseName, setCaseName] = useState('');
  const [expected, setExpected] = useState<typeof OUTCOMES[number]>('allowed');
  const [runAll, setRunAll] = useState<TestRunResult | null>(null);
  const [runningAll, setRunningAll] = useState(false);

  useEffect(() => { api.agents.list().then(a => { setAgents(a); if (a[0] && !agentId) setAgentId(a[0].id); }).catch(() => setAgents([])); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const loadCases = useCallback(() => { api.policies.testCases.list().then(setCases).catch(() => setCases([])); }, []);
  useEffect(() => { loadCases(); }, [loadCases]);

  const messages = useMemo(() => [
    ...(system.trim() ? [{ role: 'system', content: system.trim() }] : []),
    { role: 'user', content: user },
  ], [system, user]);

  const simulate = async () => {
    if (!agentId || !user.trim()) return;
    setRunning(true); setError(''); setResult(null);
    try {
      const overrides: Record<string, unknown> = {};
      const kws = draftKeywords.split(',').map(s => s.trim()).filter(Boolean);
      if (kws.length) overrides.policies = [{ policy_code: 'DRAFT', name: t('simulator.draftRuleName'), rule_type: 'deny', condition_json: { keywords: kws }, action_json: {}, priority: 1 }];
      const r = await api.policies.simulate({ agent_id: agentId, messages, ...(model.trim() ? { model: model.trim() } : {}), ...(Object.keys(overrides).length ? { overrides } : {}) });
      setResult(r);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setRunning(false); }
  };

  const saveCase = async () => {
    if (!agentId || !user.trim()) return;
    try {
      const pii = result?.steps.find(s => s.step === 'pii');
      const detected = Array.isArray(pii?.entities) ? (pii!.entities as { entity: string }[]).map(e => e.entity) : [];
      await api.policies.testCases.create({ agent_id: agentId, name: caseName.trim() || user.slice(0, 40), messages, model: model.trim() || null, expected, expected_pii: detected });
      setCaseName(''); loadCases();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };
  const deleteCase = async (id: string) => { try { await api.policies.testCases.delete(id); loadCases(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } };
  const runCases = async () => {
    setRunningAll(true); setError('');
    try { setRunAll(await api.policies.testCases.run()); loadCases(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setRunningAll(false); }
  };

  const stepLine = (s: SimulationStep): string => {
    switch (s.step) {
      case 'agent': return `${s.name} · ${t('simulator.steps.agentDetail', { status: String(s.agent_status), stage: String(s.lifecycle_stage ?? '') })}${s.reason ? ` · ${t(`simulator.reasons.${s.reason}`)}` : ''}`;
      case 'model': return s.status === 'ok' ? String(s.model) : t('simulator.reasons.model_not_allowed', { model: String(s.requested) });
      case 'pii': {
        const ents = Array.isArray(s.entities) ? (s.entities as { entity: string; action: string }[]) : [];
        return t('simulator.steps.piiDetail', { count: Number(s.count), profile: String(s.profile), mode: String(s.mode) })
          + (ents.length ? ` · ${ents.map(e => `${e.entity} → ${e.action}`).join(', ')}` : '') + (s.would_block ? ` · ${t('simulator.steps.wouldBlock')}` : '');
      }
      case 'policies': return t('simulator.steps.policiesDetail', { rules: Number(s.rules), source: t(`simulator.sources.${String(s.source)}`), decision: String(s.decision) }) + (s.policy_id ? ` · ${s.policy_id}` : '');
      case 'tools': {
        const removed = (s.removed_if_enforced as string[] | undefined) ?? [];
        const approval = (s.approval_required as string[] | undefined) ?? [];
        return t('simulator.steps.toolsDetail', { mode: String(s.mode), count: ((s.declared as string[] | undefined) ?? []).length })
          + (removed.length ? ` · ${t('simulator.steps.toolsRemoved', { list: removed.join(', ') })}` : '')
          + (approval.length ? ` · ${t('simulator.steps.toolsApproval', { list: approval.join(', ') })}` : '')
          + (s.reason ? ` · ${t('simulator.reasons.tool_not_allowed', { tool: String(s.tool ?? '') })}` : '');
      }
      case 'sensitivity': return String(s.level);
      case 'routing': {
        if (s.status === 'blocked') return t('simulator.reasons.no_eligible_provider', { model: String(s.model) });
        const prov = s.provider as { name: string; circuit: string };
        const fo = Array.isArray(s.failover) ? (s.failover as { provider: { name: string }; model: string }[]) : [];
        return `${prov.name} · ${String(s.model)}${prov.circuit !== 'closed' ? ` · ${t('simulator.steps.circuit', { state: prov.circuit })}` : ''}`
          + (s.failover_allowed ? (fo.length ? ` · ${t('simulator.steps.failoverTo', { list: fo.map(f => `${f.provider.name}/${f.model}`).join(', ') })}` : ` · ${t('simulator.steps.noFailover')}`) : ` · ${t('simulator.steps.failoverDisabled')}`);
      }
      case 'cost': return t('simulator.steps.costDetail', { tokens: Number(s.tokens_in_estimate), max: Number(s.tokens_out_max), cost: Number(s.cost_eur_estimate).toFixed(4) });
      default: return s.reason ? String(s.reason) : '';
    }
  };

  return (
    <div className="space-y-6">
      <p className="text-xs text-mgray">{t('simulator.intro')}</p>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className={`${PANEL} p-4 space-y-3`}>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('simulator.agent')}</label>
              <select className={INPUT} value={agentId} onChange={e => setAgentId(e.target.value)}>
                {agents.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>
            </div>
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('simulator.model')}</label>
              <input className={INPUT} value={model} onChange={e => setModel(e.target.value)} placeholder={t('simulator.modelPlaceholder')} />
            </div>
          </div>
          <div>
            <label className="text-xs text-mgray mb-1 block">{t('simulator.system')}</label>
            <textarea rows={2} className={`${INPUT} font-mono`} value={system} onChange={e => setSystem(e.target.value)} placeholder={t('simulator.systemPlaceholder')} />
          </div>
          <div>
            <label className="text-xs text-mgray mb-1 block">{t('simulator.user')}</label>
            <textarea rows={4} className={`${INPUT} font-mono`} value={user} onChange={e => setUser(e.target.value)} placeholder={t('simulator.userPlaceholder')} />
          </div>
          <div>
            <label className="text-xs text-mgray mb-1 block">{t('simulator.draftKeywords')}</label>
            <input className={INPUT} value={draftKeywords} onChange={e => setDraftKeywords(e.target.value)} placeholder={t('simulator.draftKeywordsPlaceholder')} />
            <p className="text-[11px] text-mgray/60 mt-1">{t('simulator.draftHint')}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button onClick={simulate} disabled={running || !agentId || !user.trim()} className="px-4 py-2 rounded bg-teal text-onaccent text-sm font-semibold hover:bg-teal/90 disabled:opacity-50">
              {running ? t('simulator.running') : t('simulator.run')}
            </button>
            <input className={`${INPUT} flex-1 min-w-[10rem]`} value={caseName} onChange={e => setCaseName(e.target.value)} placeholder={t('simulator.caseNamePlaceholder')} />
            <select className={INPUT + ' w-auto'} value={expected} onChange={e => setExpected(e.target.value as typeof OUTCOMES[number])}>
              {OUTCOMES.map(o => <option key={o} value={o}>{t(`simulator.outcomes.${o}`)}</option>)}
            </select>
            <button onClick={saveCase} disabled={!agentId || !user.trim()} className="px-3 py-2 rounded border border-blue/30 text-sm text-teal hover:bg-blue/10 disabled:opacity-50">{t('simulator.saveCase')}</button>
          </div>
          {error && <div className="text-red-400 text-sm">{error}</div>}
        </div>

        <div className={`${PANEL} p-4`}>
          <h3 className="text-sm font-semibold text-white mb-3">{t('simulator.resultTitle')}</h3>
          {!result ? <div className="text-sm text-mgray">{t('simulator.noResult')}</div> : (
            <div className="space-y-3">
              <div className={`inline-flex items-center gap-2 px-3 py-1 rounded border text-sm font-semibold ${outcomeColor(result.result.outcome)}`}>
                {t(`simulator.outcomes.${result.result.outcome}`)} <span className="text-xs font-normal opacity-80">HTTP {result.result.http_status}{result.result.code ? ` · ${result.result.code}` : ''}</span>
              </div>
              <ol className="space-y-2">
                {result.steps.map((s, i) => (
                  <li key={i} className="flex gap-3 text-sm">
                    <span className={`mt-1.5 w-2 h-2 rounded-full flex-shrink-0 ${statusDot(s.status)}`} />
                    <div>
                      <div className="text-white font-medium">{t(`simulator.steps.${s.step}`)}</div>
                      <div className="text-xs text-mgray break-words">{stepLine(s)}</div>
                    </div>
                  </li>
                ))}
              </ol>
              {result.tools_declared.length > 0 && <div className="text-xs text-mgray">{t('simulator.toolsDeclared', { list: result.tools_declared.join(', ') })}</div>}
            </div>
          )}
        </div>
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20 flex items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-white">{t('simulator.casesTitle')}</h3>
            <p className="text-xs text-mgray mt-0.5">{t('simulator.casesHint')}</p>
          </div>
          <button onClick={runCases} disabled={runningAll || cases.length === 0} className="px-3 py-1.5 rounded border border-blue/30 text-sm text-teal hover:bg-blue/10 disabled:opacity-50">
            {runningAll ? t('simulator.running') : t('simulator.runAll')}
          </button>
        </div>
        {runAll && <div className="px-4 py-2 text-xs text-mgray border-b border-blue/10">{t('simulator.runSummary', { passed: runAll.passed, total: runAll.total, failed: runAll.failed, errors: runAll.errors })}</div>}
        {cases.length === 0 ? <div className="p-4 text-sm text-mgray">{t('simulator.noCases')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('simulator.cols.name')}</th><th className="text-left px-4 py-2">{t('simulator.cols.agent')}</th>
              <th className="text-left px-4 py-2">{t('simulator.cols.expected')}</th><th className="text-left px-4 py-2">{t('simulator.cols.last')}</th><th className="px-4 py-2" /></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {cases.map(c => (
                <tr key={c.id}>
                  <td className="px-4 py-2 text-white">{c.name}</td>
                  <td className="px-4 py-2 text-mgray">{c.agent_name}</td>
                  <td className="px-4 py-2"><span className={`px-2 py-0.5 rounded border text-xs ${outcomeColor(c.expected)}`}>{t(`simulator.outcomes.${c.expected}`)}</span></td>
                  <td className="px-4 py-2 text-xs">
                    {c.last_result ? <span className={c.last_result === 'pass' ? 'text-green-400' : c.last_result === 'fail' ? 'text-red-300' : 'text-orange-300'}>{t(`simulator.results.${c.last_result}`)}{c.last_outcome && c.last_result !== 'pass' ? ` (${c.last_outcome})` : ''}</span> : <span className="text-mgray">—</span>}
                    {c.last_run_at && <span className="text-mgray ml-2">{fmt.dateTime(c.last_run_at)}</span>}
                  </td>
                  <td className="px-4 py-2 text-right"><button onClick={() => deleteCase(c.id)} className="text-xs text-red-400/70 hover:text-red-300">{t('simulator.deleteCase')}</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
