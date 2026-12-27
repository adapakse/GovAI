'use client';

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Agent, AuditEntry } from '@/lib/api';
import PolicyBadge from '@/components/PolicyBadge';
import CallTrace from '@/components/CallTrace';
import { useFormat } from '@/lib/format';

const COLUMNS = ['time', 'agent', 'result', 'eventType', 'pii', 'latency', 'details'] as const;
const RESULTS = ['allowed', 'blocked', 'oversight_required', 'error'] as const;
const DAYS = ['1', '7', '30', 'custom'] as const;
// Kategorie wykrywane przez skaner bramki (gateway/pii_scanner.py SUPPORTED_ENTITIES) — etykiety w audit.piiCategory.*
const PII_CATEGORIES = ['PERSON', 'EMAIL_ADDRESS', 'PHONE_NUMBER', 'LOCATION', 'CREDIT_CARD', 'IBAN_CODE',
  'DATE_TIME', 'PL_PESEL', 'PL_NIP', 'PL_ID_CARD'] as const;
const SELECT = 'bg-navy border border-blue/40 text-sm text-white rounded-lg px-3 py-2 focus:outline-none focus:border-teal';

// datetime-local (czas lokalny przeglądarki) ↔ ISO UTC dla API
const toLocalInput = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
const fromLocalInput = (v: string) => (v ? new Date(v).toISOString() : '');

export default function AuditPage() {
  const t = useTranslations('audit');
  const tc = useTranslations('common');
  const fmt = useFormat();
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState<AuditEntry | null>(null);
  const [showTrace, setShowTrace] = useState(false);

  const [filterResult, setFilterResult] = useState('');
  const [filterPii, setFilterPii]       = useState('');
  const [filterDays, setFilterDays]     = useState('7');
  const [dateFrom, setDateFrom]         = useState(() => toLocalInput(new Date(Date.now() - 86_400_000)));
  const [dateTo, setDateTo]             = useState(() => toLocalInput(new Date()));
  const [filterAgent, setFilterAgent]   = useState('');
  const [filterFeature, setFilterFeature] = useState('');
  const [filterCategory, setFilterCategory] = useState('');
  const [agents, setAgents]             = useState<Agent[]>([]);
  const [features, setFeatures]         = useState<string[]>([]);
  const [error, setError]               = useState('');

  useEffect(() => {
    api.agents.list().then(setAgents).catch(() => setAgents([]));
  }, []);

  const periodParams = useCallback((): Record<string, string> => {
    if (filterDays !== 'custom') return { days: filterDays };
    const p: Record<string, string> = {};
    if (dateFrom) p.from = fromLocalInput(dateFrom);
    if (dateTo) p.to = fromLocalInput(dateTo);
    return p;
  }, [filterDays, dateFrom, dateTo]);

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    const params: Record<string, string> = { ...periodParams(), limit: '500' };
    if (filterResult)   params.policy_result = filterResult;
    if (filterPii)      params.has_pii       = filterPii;
    if (filterAgent)    params.agent_id      = filterAgent;
    if (filterFeature)  params.feature       = filterFeature;
    if (filterCategory) params.pii_category  = filterCategory;
    api.audit.list(params)
      .then(setEntries)
      .catch(e => { setEntries([]); setError(e?.message || t('table.loadError')); })
      .finally(() => setLoading(false));
  }, [periodParams, filterResult, filterPii, filterAgent, filterFeature, filterCategory, t]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    const p = periodParams();
    const range: Record<string, string> = p.days
      ? { from: new Date(Date.now() - Number(p.days) * 86_400_000).toISOString() }
      : p;
    api.audit.filters(range).then(f => setFeatures(f.features)).catch(() => setFeatures([]));
  }, [periodParams]);

  function resetFilters() {
    setFilterResult(''); setFilterPii(''); setFilterDays('7'); setFilterAgent('');
    setFilterFeature(''); setFilterCategory('');
  }

  const catLabel = (c: string) => (PII_CATEGORIES as readonly string[]).includes(c) ? t(`piiCategory.${c}`) : c;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('header.title')}</h1>
          <p className="text-mgray text-sm mt-0.5">
            {t('header.subtitle')}
          </p>
        </div>
        <div className="text-sm text-mgray bg-navy px-3 py-1.5 rounded-full border border-blue/30">
          {t('count', { count: entries.length })}
        </div>
      </div>

      {/* Filtry */}
      <div className="flex gap-3 flex-wrap items-end">
        <select value={filterDays} onChange={e => setFilterDays(e.target.value)} className={SELECT}>
          {DAYS.map(d => (
            <option key={d} value={d}>{t(`filters.days.${d}`)}</option>
          ))}
        </select>
        {filterDays === 'custom' && (
          <>
            <label className="flex flex-col gap-1 text-xs text-mgray">
              {t('filters.from')}
              <input type="datetime-local" value={dateFrom} max={dateTo || undefined}
                onChange={e => setDateFrom(e.target.value)} className={SELECT} />
            </label>
            <label className="flex flex-col gap-1 text-xs text-mgray">
              {t('filters.to')}
              <input type="datetime-local" value={dateTo} min={dateFrom || undefined}
                onChange={e => setDateTo(e.target.value)} className={SELECT} />
            </label>
          </>
        )}
        <select value={filterAgent} onChange={e => setFilterAgent(e.target.value)} className={SELECT}>
          <option value="">{t('filters.agent.all')}</option>
          {agents.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <select value={filterFeature} onChange={e => setFilterFeature(e.target.value)} className={SELECT}>
          <option value="">{t('filters.feature.all')}</option>
          {features.map(f => <option key={f} value={f}>{f}</option>)}
        </select>
        <select value={filterCategory} onChange={e => setFilterCategory(e.target.value)} className={SELECT}>
          <option value="">{t('filters.piiCategory.all')}</option>
          {PII_CATEGORIES.map(c => <option key={c} value={c}>{catLabel(c)}</option>)}
        </select>
        <select
          value={filterResult}
          onChange={e => setFilterResult(e.target.value)}
          className={SELECT}
        >
          <option value="">{t('filters.result.all')}</option>
          {RESULTS.map(r => (
            <option key={r} value={r}>{tc(`policyResult.${r}`)}</option>
          ))}
        </select>
        <select
          value={filterPii}
          onChange={e => setFilterPii(e.target.value)}
          className="bg-navy border border-blue/40 text-sm text-white rounded-lg px-3 py-2 focus:outline-none focus:border-teal"
        >
          <option value="">{t('filters.pii.all')}</option>
          <option value="new">{t('filters.pii.new')}</option>
          <option value="true">{t('filters.pii.with')}</option>
          <option value="false">{t('filters.pii.without')}</option>
        </select>
        <button onClick={resetFilters} className="text-xs text-mgray hover:text-white px-2 py-2">{t('filters.reset')}</button>
      </div>
      {error && <div className="text-sm text-red-400">{error}</div>}

      {/* Tabela */}
      <div className="bg-navy rounded-lg border border-blue/30 overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-blue/30">
              {COLUMNS.map(h => (
                <th key={h} className="px-4 py-3 text-left text-xs uppercase tracking-wider text-mgray font-semibold">
                  {t(`table.columns.${h}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-blue/20">
            {loading && (
              <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray animate-pulse">{t('table.loading')}</td></tr>
            )}
            {!loading && entries.length === 0 && (
              <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray/50">{t('table.empty')}</td></tr>
            )}
            {entries.map((e, i) => (
              <tr key={i} className={`hover:bg-blue/10 transition-colors ${
                e.policy_result === 'blocked' ? 'bg-red-900/10' :
                e.policy_result === 'oversight_required' ? 'bg-orange-900/10' :
                e.policy_result === 'error' ? 'bg-purple-900/10' : ''
              }`}>
                <td className="px-4 py-2.5">
                  <div className="text-xs text-white font-mono">
                    {fmt.time(e.time)}
                  </div>
                  <div className="text-xs text-mgray/60">
                    {fmt.date(e.time)}
                  </div>
                </td>
                <td className="px-4 py-2.5">
                  <div className="text-xs text-white font-medium">{e.agent_name}</div>
                </td>
                <td className="px-4 py-2.5">
                  <PolicyBadge result={e.policy_result} />
                </td>
                <td className="px-4 py-2.5 text-xs text-mgray">{e.event_type}</td>
                <td className="px-4 py-2.5">
                  {(() => {
                    // Bieżąca wiadomość (bez historii rozmowy); starsze wpisy — tylko liczba z całego żądania
                    const known = e.pii_new_count !== undefined;
                    const current = known ? e.pii_new_count! : e.pii_count;
                    const cats = known ? (e.pii_new_categories ?? []) : e.pii_categories;
                    const history = known ? e.pii_count - current : 0;
                    return (
                      <div title={t('table.piiTotalHint', { count: e.pii_count })}>
                        {current > 0 ? (
                          <span className="text-xs text-yellow-400 font-semibold">{t('table.piiEntities', { count: current })}</span>
                        ) : (
                          <span className="text-xs text-mgray/40">—</span>
                        )}
                        {current > 0 && cats.length > 0 && (
                          <div className="text-[11px] text-mgray">{cats.map(catLabel).join(', ')}</div>
                        )}
                        {history > 0 && (
                          <div className="text-[11px] text-mgray/60">{t('table.piiHistory', { count: history })}</div>
                        )}
                      </div>
                    );
                  })()}
                </td>
                <td className="px-4 py-2.5 text-xs text-mgray">
                  {e.latency_ms ? `${e.latency_ms} ms` : '—'}
                </td>
                <td className="px-4 py-2.5">
                  <button
                    onClick={() => { setSelected(e); setShowTrace(false); }}
                    className="text-xs text-teal hover:underline"
                  >
                    {t('table.show')}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Modal szczegółów */}
      {selected && (
        <div className="fixed inset-0 bg-black/70 z-50 flex items-center justify-center p-4" onClick={() => setSelected(null)}>
          <div className="bg-dark border border-blue/40 rounded-xl w-full max-w-2xl shadow-2xl" onClick={e => e.stopPropagation()}>
            <div className="px-6 py-4 border-b border-blue/30 flex items-center justify-between">
              <h2 className="text-base font-bold text-white">{t('details.title')}</h2>
              <button onClick={() => setSelected(null)} className="text-mgray hover:text-white text-xl">×</button>
            </div>
            <div className="px-6 py-5 space-y-3 text-sm">
              {[
                [t('details.fields.agent'),         selected.agent_name],
                [t('details.fields.callId'),        selected.call_id],
                [t('details.fields.taskId'),        selected.task_id],
                [t('details.fields.result'),        selected.policy_result],
                [t('details.fields.eventType'),     selected.event_type],
                ...(selected.pii_new_count !== undefined
                  ? [[t('details.fields.piiNew'),
                      selected.pii_new_count > 0
                        ? `${selected.pii_new_count} — ${(selected.pii_new_categories ?? []).map(catLabel).join(', ')}`
                        : '—'] as [string, string]]
                  : []),
                [t('details.fields.piiTotal'),
                  selected.pii_count > 0
                    ? `${selected.pii_count} — ${(selected.pii_categories ?? []).map(catLabel).join(', ')}`
                    : '—'],
                [t('details.fields.inputHash'),     selected.input_hash ?? '—'],
                [t('details.fields.latency'),       selected.latency_ms ? `${selected.latency_ms} ms` : '—'],
                [t('details.fields.cost'),          selected.cost_eur ? `${Number(selected.cost_eur).toFixed(6)} EUR` : '—'],
                // Atrybucja wywołania bramki — tylko gdy aplikacja ją przekazała
                ...([
                  [t('details.fields.feature'),    selected.attribution?.feature],
                  [t('details.fields.endUser'),    selected.attribution?.end_user],
                  [t('details.fields.client'),     selected.attribution?.client],
                  [t('details.fields.openaiUser'), selected.attribution?.user],
                  [t('details.fields.apiKeyId'),   selected.attribution?.api_key_id],
                  [t('details.fields.piiMode'),    selected.pii_mode ? t(`details.piiModes.${selected.pii_mode}`) : undefined],
                  [t('details.fields.hasImages'),  selected.has_images ? t('details.yes') : undefined],
                ].filter(([, value]) => !!value) as [string, string][]),
              ].map(([label, value]) => (
                <div key={label} className="flex gap-3">
                  <span className="text-mgray w-32 flex-shrink-0">{label}:</span>
                  <span className="text-white break-all">{value}</span>
                </div>
              ))}
              {/* Oś czasu wywołania (2b, CTO-03) */}
              <div className="pt-3 border-t border-blue/20">
                {showTrace ? <CallTrace callId={selected.call_id} taskId={selected.task_id || undefined} />
                  : <button onClick={() => setShowTrace(true)} className="text-xs text-teal hover:underline">{t('trace.open')}</button>}
              </div>
              {selected.block_reason && (
                <div className={`mt-3 rounded-lg px-3 py-2 text-xs border ${
                  selected.policy_result === 'error'
                    ? 'bg-purple-900/20 border-purple-700/50 text-purple-300'
                    : 'bg-red-900/20 border-red-700/50 text-red-300'
                }`}>
                  {selected.policy_result === 'error' ? t('details.errorDetails') : t('details.blockReason')}: {selected.block_reason}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
