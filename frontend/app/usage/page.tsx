'use client';

// Wykorzystanie i budżety agentów: koszty, wywołania i tokeny w wybranym okresie (filtry: agent, funkcja, klient),
// wykres, budżety bieżącego miesiąca z prognozą i edycją (partner / it_admin), podziały i historia powiadomień.

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { chartTheme } from '@/lib/theme';
import {
  ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, CartesianGrid, Legend,
} from 'recharts';
import {
  api, AgentBudget, BudgetAlert, BudgetEnforcement, UsageReport, UsageRow,
} from '@/lib/api';
import KpiCard from '@/components/KpiCard';
import { useAuth } from '@/components/AuthProvider';
import { useFormat } from '@/lib/format';

const INPUT = 'bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const PANEL = 'bg-navy rounded-lg border border-blue/30';

type Preset = 'thisMonth' | 'lastMonth' | 'last7' | 'last30' | 'last90' | 'custom';
type Dimension = 'agent' | 'feature' | 'client' | 'model';
type Metric = 'cost' | 'calls';

// Kolory agentów na wykresie: paleta kategoryczna (kolejność stała, bez powtarzania) sprawdzona na tle navy;
// agenci poza pierwszą siódemką (wg kosztu w okresie) trafiają do „Pozostali” w kolorze neutralnym.
const AGENT_COLORS = ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181', '#9085e9', '#e66767'];
const OTHER_COLOR = '#8aa0b8';
const OTHER_KEY = '__other';

const iso = (d: Date) => d.toISOString().slice(0, 10);

function presetRange(p: Preset): { from: string; to: string } {
  const now = new Date();
  const today = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
  const daysAgo = (n: number) => new Date(today.getTime() - n * 86_400_000);
  switch (p) {
    case 'lastMonth': {
      const first = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth() - 1, 1));
      const last = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), 0));
      return { from: iso(first), to: iso(last) };
    }
    case 'last7': return { from: iso(daysAgo(6)), to: iso(today) };
    case 'last30': return { from: iso(daysAgo(29)), to: iso(today) };
    case 'last90': return { from: iso(daysAgo(89)), to: iso(today) };
    default: return { from: iso(new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), 1))), to: iso(today) };
  }
}

const STATE_STYLE: Record<string, string> = {
  no_budget: 'bg-gray-500/20 text-mgray',
  ok: 'bg-green-500/15 text-green-400',
  at_risk: 'bg-yellow-500/15 text-yellow-300',
  threshold: 'bg-orange-500/15 text-orange-300',
  exceeded: 'bg-red-500/15 text-red-300',
  blocked: 'bg-red-600/25 text-red-300',
};
const BAR_STYLE: Record<string, string> = {
  ok: 'bg-green-500', at_risk: 'bg-yellow-400', threshold: 'bg-orange-400', exceeded: 'bg-red-500', blocked: 'bg-red-600',
  no_budget: 'bg-gray-500',
};

export default function UsagePage() {
  const t = useTranslations('usage');
  const fmt = useFormat();
  const { user } = useAuth();
  const canEdit = user?.role === 'partner' || user?.role === 'it_admin';

  const [preset, setPreset] = useState<Preset>('thisMonth');
  const [range, setRange] = useState(presetRange('thisMonth'));
  const [agentId, setAgentId] = useState('');
  const [feature, setFeature] = useState('');
  const [client, setClient] = useState('');
  const [report, setReport] = useState<UsageReport | null>(null);
  const [alerts, setAlerts] = useState<BudgetAlert[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [dimension, setDimension] = useState<Dimension>('agent');
  const [editing, setEditing] = useState<AgentBudget | null>(null);

  const params = useMemo(() => {
    const p: Record<string, string> = { from: range.from, to: range.to };
    if (agentId) p.agent_id = agentId;
    if (feature) p.feature = feature;
    if (client) p.client = client;
    return p;
  }, [range, agentId, feature, client]);

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    Promise.all([
      api.usage.report(params),
      api.usage.alerts({ from: range.from, to: range.to, ...(agentId ? { agent_id: agentId } : {}) }),
    ])
      .then(([r, a]) => { setReport(r); setAlerts(a); })
      .catch(e => setError(e?.message || t('loadError')))
      .finally(() => setLoading(false));
  }, [params, range, agentId, t]);

  useEffect(() => { load(); }, [load]);

  function choosePreset(p: Preset) {
    setPreset(p);
    if (p !== 'custom') setRange(presetRange(p));
  }

  const eur = (v: number, digits = 2) => fmt.number(v, { style: 'currency', currency: 'EUR', minimumFractionDigits: digits, maximumFractionDigits: digits });
  const smallEur = (v: number) => eur(v, v > 0 && v < 1 ? 4 : 2);
  const num = (v: number) => fmt.number(v);

  // Nazwy agentów do filtra i wykresu; powtarzające się nazwy rozróżnione (wycofany / początek identyfikatora).
  const agentNames = useMemo(() => {
    const names: Record<string, string> = {};
    for (const r of report?.breakdowns.agent ?? []) if (r.key) names[r.key] = r.label || r.key;
    for (const a of report?.filters.agents ?? []) names[a.id] = a.name;
    const retired = new Set((report?.filters.agents ?? []).filter(a => a.status === 'retired').map(a => a.id));
    const count: Record<string, number> = {};
    for (const n of Object.values(names)) count[n] = (count[n] ?? 0) + 1;
    const out: Record<string, string> = { '': t('breakdown.unlabeled') };
    for (const [id, n] of Object.entries(names)) {
      out[id] = count[n] > 1 ? `${n} (${retired.has(id) ? t('filters.retired') : `#${id.slice(0, 4)}`})` : n;
    }
    return out;
  }, [report, t]);

  const [metric, setMetric] = useState<Metric>('cost');
  const chart = useMemo(() => {
    const points = report?.timeseries_by_agent ?? [];
    const totalCost: Record<string, number> = {};
    for (const p of points) for (const [id, v] of Object.entries(p.agents)) totalCost[id] = (totalCost[id] ?? 0) + v.cost_eur;
    const ranked = Object.keys(totalCost).sort((a, b) => totalCost[b] - totalCost[a]);
    const top = ranked.slice(0, ranked.length > AGENT_COLORS.length ? AGENT_COLORS.length - 1 : AGENT_COLORS.length);
    const hasOther = ranked.length > top.length;
    const series = [
      ...top.map((id, i) => ({ key: id, name: agentNames[id] ?? id, color: AGENT_COLORS[i] })),
      ...(hasOther ? [{ key: OTHER_KEY, name: t('chart.other', { count: ranked.length - top.length }), color: OTHER_COLOR }] : []),
    ];
    const topSet = new Set(top);
    const data = points.map(p => {
      const row: Record<string, string | number> = {
        label: report?.period.bucket === 'hour'
          ? fmt.time(p.bucket, { hour: '2-digit', minute: '2-digit' })
          : fmt.date(p.bucket, { day: '2-digit', month: '2-digit' }),
      };
      for (const s of series) { row[`cost:${s.key}`] = 0; row[`calls:${s.key}`] = 0; }
      for (const [id, v] of Object.entries(p.agents)) {
        const k = topSet.has(id) ? id : OTHER_KEY;
        row[`cost:${k}`] = (row[`cost:${k}`] as number) + v.cost_eur;
        row[`calls:${k}`] = (row[`calls:${k}`] as number) + v.calls;
      }
      return row;
    });
    return { series, data };
  }, [report, agentNames, fmt, t]);

  function exportCsv() {
    if (!report) return;
    const rows: string[][] = [[t('breakdown.col.name'), t('breakdown.col.calls'), t('breakdown.col.cost'),
      t('breakdown.col.tokensIn'), t('breakdown.col.tokensOut'), t('breakdown.col.blocked')]];
    for (const r of report.breakdowns[dimension]) {
      rows.push([r.label || t('breakdown.unlabeled'), String(r.calls), r.cost_eur.toFixed(6),
        String(r.tokens_in), String(r.tokens_out), String(r.blocked)]);
    }
    const csv = rows.map(r => r.map(c => `"${c.replace(/"/g, '""')}"`).join(';')).join('\n');
    const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `govai-usage-${dimension}-${range.from}_${range.to}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  const totals = report?.totals;
  const avgCost = totals && totals.calls > 0 ? totals.cost_eur / totals.calls : 0;
  const breakdownRows: UsageRow[] = report?.breakdowns[dimension] ?? [];
  const breakdownTotal = breakdownRows.reduce((s, r) => s + r.cost_eur, 0);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
      </div>

      {/* Filtry */}
      <div className={`${PANEL} p-4 flex flex-wrap items-end gap-3`}>
        <label className="flex flex-col gap-1 text-xs text-mgray">
          {t('period.label')}
          <select value={preset} onChange={e => choosePreset(e.target.value as Preset)} className={INPUT}>
            {(['thisMonth', 'lastMonth', 'last7', 'last30', 'last90', 'custom'] as Preset[]).map(p =>
              <option key={p} value={p}>{t(`period.${p}`)}</option>)}
          </select>
        </label>
        {preset === 'custom' && (
          <>
            <label className="flex flex-col gap-1 text-xs text-mgray">
              {t('period.from')}
              <input type="date" value={range.from} max={range.to}
                onChange={e => setRange(r => ({ ...r, from: e.target.value }))} className={INPUT} />
            </label>
            <label className="flex flex-col gap-1 text-xs text-mgray">
              {t('period.to')}
              <input type="date" value={range.to} min={range.from}
                onChange={e => setRange(r => ({ ...r, to: e.target.value }))} className={INPUT} />
            </label>
          </>
        )}
        <label className="flex flex-col gap-1 text-xs text-mgray">
          {t('filters.agent')}
          <select value={agentId} onChange={e => setAgentId(e.target.value)} className={INPUT}>
            <option value="">{t('filters.all')}</option>
            {report?.filters.agents.map(a => <option key={a.id} value={a.id}>{agentNames[a.id] ?? a.name}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-mgray">
          {t('filters.feature')}
          <select value={feature} onChange={e => setFeature(e.target.value)} className={INPUT}>
            <option value="">{t('filters.all')}</option>
            {report?.filters.features.map(f => <option key={f} value={f}>{f}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-mgray">
          {t('filters.client')}
          <select value={client} onChange={e => setClient(e.target.value)} className={INPUT}>
            <option value="">{t('filters.all')}</option>
            {report?.filters.clients.map(c => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <div className="flex gap-2 ml-auto">
          <button onClick={load} className="px-4 py-2 text-sm text-teal border border-teal/40 rounded-lg hover:bg-teal/10">
            {t('actions.refresh')}
          </button>
          <button onClick={exportCsv} disabled={!report}
            className="px-4 py-2 text-sm text-mgray border border-blue/30 rounded-lg hover:text-white disabled:opacity-40">
            {t('actions.exportCsv')}
          </button>
        </div>
      </div>

      {error && <div className="text-red-400 text-sm">{error}</div>}
      {loading && !report && <div className="text-mgray animate-pulse">{t('loading')}</div>}

      {report && totals && (
        <>
          {/* Wskaźniki */}
          <div className="grid grid-cols-2 lg:grid-cols-5 gap-4">
            <KpiCard label={t('kpi.cost')} value={eur(totals.cost_eur)} sub={t('kpi.avgCost', { value: smallEur(avgCost) })} />
            <KpiCard label={t('kpi.calls')} value={num(totals.calls)} accent="green"
              sub={t('kpi.latency', { ms: num(Math.round(totals.avg_latency_ms)) })} />
            <KpiCard label={t('kpi.tokens')} value={num(totals.tokens_in + totals.tokens_out)}
              sub={t('kpi.tokensSub', { in: num(totals.tokens_in), out: num(totals.tokens_out) })} />
            <KpiCard label={t('kpi.blocked')} value={num(totals.blocked)} accent="orange"
              sub={t('kpi.errors', { count: num(totals.errors) })} />
            <KpiCard label={t('kpi.budgetBlocked')} value={num(totals.budget_blocked)}
              accent={totals.budget_blocked > 0 ? 'red' : 'teal'} />
          </div>

          {/* Wykres */}
          <div className={`${PANEL} p-4`}>
            <div className="flex flex-wrap items-center gap-2 mb-3">
              <h2 className="text-sm font-semibold text-white mr-4">
                {t(report.period.bucket === 'hour' ? 'chart.titleHourly' : 'chart.titleDaily')}
              </h2>
              {(['cost', 'calls'] as Metric[]).map(m => (
                <button key={m} onClick={() => setMetric(m)}
                  className={`text-xs px-3 py-1 rounded-full border ${metric === m ? 'border-teal text-teal bg-teal/10' : 'border-blue/30 text-mgray hover:text-white'}`}>
                  {t(`chart.${m}`)}
                </button>
              ))}
            </div>
            <div className="h-72">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chart.data}>
                  <CartesianGrid strokeDasharray="3 3" stroke={chartTheme().grid} vertical={false} />
                  <XAxis dataKey="label" tick={{ fill: chartTheme().tick, fontSize: 11 }} />
                  <YAxis tick={{ fill: chartTheme().tick, fontSize: 11 }}
                    tickFormatter={(v: number) => metric === 'cost' ? eur(v, v > 0 && v < 1 ? 2 : 0) : num(v)} />
                  <Tooltip cursor={{ fill: 'rgba(138,160,184,0.08)' }}
                    content={<AgentTooltip series={chart.series} metric={metric} money={smallEur} count={num} />} />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                  {chart.series.map(s => (
                    <Bar key={s.key} dataKey={`${metric}:${s.key}`} name={s.name} stackId="agents" fill={s.color}
                      stroke="#1B355E" strokeWidth={1} isAnimationActive={false} />
                  ))}
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Budżety */}
          <div className={PANEL}>
            <div className="p-4 border-b border-blue/20">
              <h2 className="text-sm font-semibold text-white">{t('budgets.title')}</h2>
              <p className="text-xs text-mgray mt-0.5">{t('budgets.subtitle', { month: report.month })}</p>
            </div>
            {report.budgets.length === 0 ? (
              <p className="p-4 text-sm text-mgray">{t('budgets.empty')}</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-xs text-mgray uppercase">
                    <tr className="text-left">
                      <th className="px-4 py-2">{t('budgets.col.agent')}</th>
                      <th className="px-4 py-2 text-right">{t('budgets.col.spend')}</th>
                      <th className="px-4 py-2 w-56">{t('budgets.col.used')}</th>
                      <th className="px-4 py-2 text-right">{t('budgets.col.forecast')}</th>
                      <th className="px-4 py-2">{t('budgets.col.mode')}</th>
                      <th className="px-4 py-2">{t('budgets.col.state')}</th>
                      {canEdit && <th className="px-4 py-2" />}
                    </tr>
                  </thead>
                  <tbody>
                    {report.budgets.map(b => (
                      <tr key={b.agent_id} className="border-t border-blue/10">
                        <td className="px-4 py-2 text-white">{b.agent_name}</td>
                        <td className="px-4 py-2 text-right text-white">
                          {smallEur(b.month_spend_eur)}
                          <div className="text-xs text-mgray">{t('budgets.calls', { count: num(b.month_calls) })}</div>
                        </td>
                        <td className="px-4 py-2">
                          {b.monthly_budget_eur > 0 ? (
                            <div>
                              <div className="flex justify-between text-xs text-mgray mb-1">
                                <span>{fmt.number(b.percent_used ?? 0, { maximumFractionDigits: 1 })}%</span>
                                <span>{t('budgets.of', { budget: eur(b.monthly_budget_eur) })}</span>
                              </div>
                              <div className="h-2 bg-dark rounded-full overflow-hidden relative">
                                <div className={`h-full ${BAR_STYLE[b.state]}`}
                                  style={{ width: `${Math.min(b.percent_used ?? 0, 100)}%` }} />
                                <div className="absolute top-0 h-full w-px bg-white/50"
                                  style={{ left: `${Math.min(b.effective_threshold_eur / b.monthly_budget_eur * 100, 100)}%` }}
                                  title={t('budgets.thresholdMarker', { value: eur(b.effective_threshold_eur) })} />
                              </div>
                            </div>
                          ) : <span className="text-xs text-mgray">{t('budgets.none')}</span>}
                        </td>
                        <td className={`px-4 py-2 text-right ${b.monthly_budget_eur > 0 && b.forecast_eur > b.monthly_budget_eur ? 'text-orange-300' : 'text-mgray'}`}>
                          {b.monthly_budget_eur > 0 ? eur(b.forecast_eur) : '—'}
                        </td>
                        <td className="px-4 py-2 text-xs text-mgray">{t(`mode.${b.budget_enforcement}`)}</td>
                        <td className="px-4 py-2">
                          <span className={`text-xs px-2 py-0.5 rounded ${STATE_STYLE[b.state]}`}>{t(`state.${b.state}`)}</span>
                          {b.month_budget_blocked > 0 && (
                            <div className="text-xs text-red-300 mt-1">{t('budgets.rejected', { count: num(b.month_budget_blocked) })}</div>
                          )}
                        </td>
                        {canEdit && (
                          <td className="px-4 py-2 text-right">
                            <button onClick={() => setEditing(b)}
                              className="text-xs text-teal border border-teal/30 px-2 py-1 rounded hover:bg-teal/10">
                              {t('budgets.edit')}
                            </button>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Podziały */}
          <div className={PANEL}>
            <div className="p-4 border-b border-blue/20 flex flex-wrap items-center gap-2">
              <h2 className="text-sm font-semibold text-white mr-4">{t('breakdown.title')}</h2>
              {(['agent', 'feature', 'client', 'model'] as Dimension[]).map(d => (
                <button key={d} onClick={() => setDimension(d)}
                  className={`text-xs px-3 py-1 rounded-full border ${dimension === d ? 'border-teal text-teal bg-teal/10' : 'border-blue/30 text-mgray hover:text-white'}`}>
                  {t(`breakdown.tab.${d}`)}
                </button>
              ))}
            </div>
            {breakdownRows.length === 0 ? (
              <p className="p-4 text-sm text-mgray">{t('breakdown.empty')}</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-xs text-mgray uppercase">
                    <tr className="text-left">
                      <th className="px-4 py-2">{t('breakdown.col.name')}</th>
                      <th className="px-4 py-2 text-right">{t('breakdown.col.calls')}</th>
                      <th className="px-4 py-2 text-right">{t('breakdown.col.cost')}</th>
                      <th className="px-4 py-2 w-40">{t('breakdown.col.share')}</th>
                      <th className="px-4 py-2 text-right">{t('breakdown.col.tokensIn')}</th>
                      <th className="px-4 py-2 text-right">{t('breakdown.col.tokensOut')}</th>
                      <th className="px-4 py-2 text-right">{t('breakdown.col.blocked')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {breakdownRows.map(r => {
                      const share = breakdownTotal > 0 ? r.cost_eur / breakdownTotal * 100 : 0;
                      return (
                        <tr key={r.key || '-'} className="border-t border-blue/10">
                          <td className="px-4 py-2 text-white">{r.label || <span className="text-mgray">{t('breakdown.unlabeled')}</span>}</td>
                          <td className="px-4 py-2 text-right">{num(r.calls)}</td>
                          <td className="px-4 py-2 text-right text-white">{smallEur(r.cost_eur)}</td>
                          <td className="px-4 py-2">
                            <div className="flex items-center gap-2">
                              <div className="h-1.5 flex-1 bg-dark rounded-full overflow-hidden">
                                <div className="h-full bg-teal" style={{ width: `${share}%` }} />
                              </div>
                              <span className="text-xs text-mgray w-10 text-right">{fmt.number(share, { maximumFractionDigits: 0 })}%</span>
                            </div>
                          </td>
                          <td className="px-4 py-2 text-right text-mgray">{num(r.tokens_in)}</td>
                          <td className="px-4 py-2 text-right text-mgray">{num(r.tokens_out)}</td>
                          <td className="px-4 py-2 text-right text-mgray">{num(r.blocked)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Powiadomienia */}
          <div className={PANEL}>
            <div className="p-4 border-b border-blue/20">
              <h2 className="text-sm font-semibold text-white">{t('alerts.title')}</h2>
              <p className="text-xs text-mgray mt-0.5">{t('alerts.subtitle')}</p>
            </div>
            {alerts.length === 0 ? (
              <p className="p-4 text-sm text-mgray">{t('alerts.empty')}</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-xs text-mgray uppercase">
                    <tr className="text-left">
                      <th className="px-4 py-2">{t('alerts.col.date')}</th>
                      <th className="px-4 py-2">{t('alerts.col.agent')}</th>
                      <th className="px-4 py-2">{t('alerts.col.level')}</th>
                      <th className="px-4 py-2 text-right">{t('alerts.col.spend')}</th>
                      <th className="px-4 py-2">{t('alerts.col.recipients')}</th>
                      <th className="px-4 py-2">{t('alerts.col.delivery')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {alerts.map(a => (
                      <tr key={a.id} className="border-t border-blue/10">
                        <td className="px-4 py-2 text-mgray">{fmt.dateTime(a.created_at)}</td>
                        <td className="px-4 py-2 text-white">{a.agent_name}</td>
                        <td className="px-4 py-2">
                          <span className={`text-xs px-2 py-0.5 rounded ${a.level === 'exceeded' ? STATE_STYLE.exceeded : STATE_STYLE.threshold}`}>
                            {t(`alerts.level.${a.level}`)}
                          </span>
                        </td>
                        <td className="px-4 py-2 text-right">{smallEur(a.spend_eur)} / {eur(a.budget_eur)}</td>
                        <td className="px-4 py-2 text-xs text-mgray" title={a.recipients.join(', ')}>
                          {t('alerts.recipients', { count: a.recipients.length })}
                        </td>
                        <td className="px-4 py-2 text-xs">
                          <span className={a.delivery === 'sent' ? 'text-green-400' : a.delivery === 'pending' ? 'text-mgray' : 'text-orange-300'}>
                            {t(`alerts.delivery.${a.delivery}`)}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {editing && (
        <BudgetModal budget={editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load(); }} />
      )}
    </div>
  );
}

// Podpowiedź wykresu: agenci w przedziale (kolor, koszt, wywołania), malejąco wg wybranej miary, z sumą.
function AgentTooltip({ active, payload, label, series, metric, money, count }: {
  active?: boolean; payload?: { payload: Record<string, number> }[]; label?: string;
  series: { key: string; name: string; color: string }[]; metric: Metric;
  money: (v: number) => string; count: (v: number) => string;
}) {
  const t = useTranslations('usage');
  if (!active || !payload?.length) return null;
  const row = payload[0].payload;
  const rows = series
    .map(s => ({ ...s, cost: row[`cost:${s.key}`] ?? 0, calls: row[`calls:${s.key}`] ?? 0 }))
    .filter(r => r.cost > 0 || r.calls > 0)
    .sort((a, b) => (metric === 'cost' ? b.cost - a.cost : b.calls - a.calls));
  const total = rows.reduce((s, r) => ({ cost: s.cost + r.cost, calls: s.calls + r.calls }), { cost: 0, calls: 0 });
  return (
    <div className="bg-dark border border-blue/40 rounded-lg px-3 py-2 text-xs shadow-lg min-w-[14rem]">
      <div className="text-white font-semibold mb-1">{label}</div>
      {rows.length === 0 ? <div className="text-mgray">{t('chart.empty')}</div> : (
        <table className="w-full">
          <thead className="text-mgray">
            <tr>
              <th />
              <th className="text-right font-normal pl-3">{t('chart.cost')}</th>
              <th className="text-right font-normal pl-3">{t('chart.calls')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(r => (
              <tr key={r.key}>
                <td className="text-white pr-2 py-0.5">
                  <span className="inline-block w-2.5 h-2.5 rounded-sm mr-1.5 align-middle" style={{ background: r.color }} />
                  {r.name}
                </td>
                <td className="text-right text-white pl-3">{money(r.cost)}</td>
                <td className="text-right text-mgray pl-3">{count(r.calls)}</td>
              </tr>
            ))}
            {rows.length > 1 && (
              <tr className="border-t border-blue/30">
                <td className="text-mgray pt-1">{t('chart.total')}</td>
                <td className="text-right text-white pl-3 pt-1">{money(total.cost)}</td>
                <td className="text-right text-mgray pl-3 pt-1">{count(total.calls)}</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
    </div>
  );
}

function BudgetModal({ budget, onClose, onSaved }: { budget: AgentBudget; onClose: () => void; onSaved: () => void }) {
  const t = useTranslations('usage');
  const [amount, setAmount] = useState(budget.monthly_budget_eur ? String(budget.monthly_budget_eur) : '');
  const [threshold, setThreshold] = useState(budget.cost_alert_threshold_eur ? String(budget.cost_alert_threshold_eur) : '');
  const [mode, setMode] = useState<BudgetEnforcement>(budget.budget_enforcement);
  const [emails, setEmails] = useState(budget.budget_notify_emails.join('\n'));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  async function save() {
    const amountNum = amount.trim() === '' ? 0 : Number(amount.replace(',', '.'));
    const thresholdNum = threshold.trim() === '' ? 0 : Number(threshold.replace(',', '.'));
    if (!Number.isFinite(amountNum) || amountNum < 0 || !Number.isFinite(thresholdNum) || thresholdNum < 0) {
      setError(t('edit.invalidNumber'));
      return;
    }
    if (amountNum > 0 && thresholdNum >= amountNum) {
      setError(t('edit.thresholdTooHigh'));
      return;
    }
    setSaving(true);
    setError('');
    try {
      await api.agents.updateRegistry(budget.agent_id, {
        monthly_budget_eur: amountNum,
        cost_alert_threshold_eur: thresholdNum,
        budget_notify_emails: emails.split(/[\s,;]+/).map(e => e.trim()).filter(Boolean),
        ...(mode !== budget.budget_enforcement ? { budget_enforcement: mode } : {}),
      });
      onSaved();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : t('edit.error'));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div className="bg-navy border border-blue/30 rounded-xl p-6 w-full max-w-lg space-y-4" onClick={e => e.stopPropagation()}>
        <h3 className="text-lg font-semibold text-white">{t('edit.title', { agent: budget.agent_name })}</h3>
        <label className="block text-sm text-mgray space-y-1">
          <span>{t('edit.budget')}</span>
          <input value={amount} onChange={e => setAmount(e.target.value)} inputMode="decimal" placeholder="0"
            className={`${INPUT} w-full`} />
          <span className="block text-xs text-mgray/70">{t('edit.budgetHelp')}</span>
        </label>
        <label className="block text-sm text-mgray space-y-1">
          <span>{t('edit.threshold')}</span>
          <input value={threshold} onChange={e => setThreshold(e.target.value)} inputMode="decimal"
            placeholder={t('edit.thresholdPlaceholder')} className={`${INPUT} w-full`} />
          <span className="block text-xs text-mgray/70">{t('edit.thresholdHelp')}</span>
        </label>
        <div className="text-sm text-mgray space-y-2">
          <span>{t('edit.mode')}</span>
          {(['off', 'alert', 'block'] as BudgetEnforcement[]).map(m => (
            <label key={m} className="flex gap-2 items-start cursor-pointer">
              <input type="radio" name="mode" checked={mode === m} onChange={() => setMode(m)} className="mt-1" />
              <span>
                <span className="text-white">{t(`mode.${m}`)}</span>
                <span className="block text-xs text-mgray/70">{t(`modeHelp.${m}`)}</span>
              </span>
            </label>
          ))}
        </div>
        <label className="block text-sm text-mgray space-y-1">
          <span>{t('edit.emails')}</span>
          <textarea value={emails} onChange={e => setEmails(e.target.value)} rows={3}
            placeholder="finanse@firma.pl" className={`${INPUT} w-full font-mono`} />
          <span className="block text-xs text-mgray/70">
            {t('edit.alwaysNotified', { owner: budget.owner_email || '—', technical: budget.technical_contact_email || '—' })}
          </span>
        </label>
        {error && <p className="text-sm text-red-400">{error}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <button onClick={onClose} className="px-4 py-2 text-sm text-mgray hover:text-white">{t('edit.cancel')}</button>
          <button onClick={save} disabled={saving}
            className="px-4 py-2 text-sm bg-teal text-navy font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50">
            {saving ? t('edit.saving') : t('edit.save')}
          </button>
        </div>
      </div>
    </div>
  );
}
