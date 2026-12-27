'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { api, Agent, AgentStatus, AgentTransferResult, RiskLevel, Provider } from '@/lib/api';
import RiskBadge from '@/components/RiskBadge';
import SearchBox from '@/components/SearchBox';
import { useAuth } from '@/components/AuthProvider';
import { matchesQuery, providerFieldsForModel } from '@/lib/search';

const STATUS_STYLE: Record<AgentStatus, string> = {
  active:      'text-green-400',
  suspended:   'text-yellow-400',
  quarantined: 'text-red-400',
  retired:     'text-mgray/50',
};

// Etykiety tłumaczone przy renderze: options.riskFilter.<labelKey>
const RISK_OPTS: { value: RiskLevel | ''; labelKey: string }[] = [
  { value: '', labelKey: 'all' },
  { value: 'minimal', labelKey: 'minimal' },
  { value: 'limited', labelKey: 'limited' },
  { value: 'high', labelKey: 'high' },
  { value: 'unacceptable', labelKey: 'unacceptable' },
];

const STATUS_OPTS: AgentStatus[] = ['active', 'suspended', 'quarantined', 'retired'];

const COLUMNS = ['name', 'risk', 'status', 'owner', 'model', 'oversight', 'actions'] as const;

export default function AgentsPage() {
  const t = useTranslations('agents');
  const tc = useTranslations('common');
  const { user } = useAuth();
  // Wycofanie i usunięcie — jak w API: partner / administrator IT
  const isOrgAdmin = user?.role === 'partner' || user?.role === 'it_admin';
  const [agents, setAgents] = useState<Agent[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [loading, setLoading] = useState(true);
  const [filterRisk, setFilterRisk] = useState<RiskLevel | ''>('');
  const [filterStatus, setFilterStatus] = useState<AgentStatus | ''>('');
  const [query, setQuery] = useState('');
  const [showForm, setShowForm] = useState(false);
  const [retiring, setRetiring] = useState<Agent | null>(null);

  const load = useCallback(() => {
    const params: Record<string, string> = {};
    if (filterRisk)   params.risk_level = filterRisk;
    if (filterStatus) params.status = filterStatus;
    api.agents.list(params)
      .then(setAgents)
      .catch(console.error)
      .finally(() => setLoading(false));
  }, [filterRisk, filterStatus]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { api.providers.list().then(setProviders).catch(() => {}); }, []);

  const visibleAgents = useMemo(() => agents.filter(a => matchesQuery(
    [a.name, a.model_id, a.owner_name, a.team, a.annex_iii_cat, ...providerFieldsForModel(a.model_id, providers)],
    query,
  )), [agents, providers, query]);

  async function changeStatus(id: string, status: AgentStatus) {
    await api.agents.updateStatus(id, status);
    load();
  }

  async function remove(a: Agent) {
    if (!confirm(t('list.actions.deleteConfirm', { name: a.name }))) return;
    try {
      await api.agents.delete(a.id);
      load();
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('list.title')}</h1>
          <p className="text-mgray text-sm mt-0.5">
            {query
              ? t('list.countFiltered', { shown: visibleAgents.length, total: agents.length })
              : t('list.count', { count: agents.length })}
          </p>
        </div>
        <button
          onClick={() => setShowForm(true)}
          className="px-4 py-2 bg-teal text-dark text-sm font-semibold rounded-lg hover:bg-teal/90 transition-colors"
        >
          {t('list.registerButton')}
        </button>
      </div>

      {/* Filtry */}
      <div className="flex gap-3 flex-wrap items-center">
        <SearchBox
          value={query}
          onChange={setQuery}
          placeholder={t('list.searchPlaceholder')}
          count={visibleAgents.length}
          total={agents.length}
        />
        <select
          value={filterRisk}
          onChange={e => setFilterRisk(e.target.value as RiskLevel | '')}
          className="bg-navy border border-blue/40 text-sm text-white rounded-lg px-3 py-2 focus:outline-none focus:border-teal"
        >
          {RISK_OPTS.map(o => <option key={o.value} value={o.value}>{t(`options.riskFilter.${o.labelKey}`)}</option>)}
        </select>
        <select
          value={filterStatus}
          onChange={e => setFilterStatus(e.target.value as AgentStatus | '')}
          className="bg-navy border border-blue/40 text-sm text-white rounded-lg px-3 py-2 focus:outline-none focus:border-teal"
        >
          <option value="">{t('list.filters.allStatuses')}</option>
          {STATUS_OPTS.map(s => <option key={s} value={s}>{tc(`agentStatus.${s}`)}</option>)}
        </select>
      </div>

      {/* Tabela */}
      <div className="bg-navy rounded-lg border border-blue/30 overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-blue/30">
              {COLUMNS.map(h => (
                <th key={h} className="px-4 py-3 text-left text-xs uppercase tracking-wider text-mgray font-semibold">
                  {t(`list.columns.${h}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-blue/20">
            {loading && (
              <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray animate-pulse">{t('list.loading')}</td></tr>
            )}
            {!loading && agents.length === 0 && (
              <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray/50">{t('list.empty')}</td></tr>
            )}
            {!loading && agents.length > 0 && visibleAgents.length === 0 && (
              <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray/50">{t('list.noMatches', { query })}</td></tr>
            )}
            {visibleAgents.map(a => (
              <tr key={a.id} className="hover:bg-blue/10 transition-colors">
                <td className="px-4 py-3">
                  <Link href={`/agents/${a.id}`} className="text-white font-medium hover:text-teal transition-colors">
                    {a.name}
                  </Link>
                  {a.annex_iii_cat && (
                    <div className="text-xs text-mgray/60 mt-0.5">{t('list.annexIII', { category: a.annex_iii_cat })}</div>
                  )}
                </td>
                <td className="px-4 py-3"><RiskBadge level={a.risk_level} /></td>
                <td className="px-4 py-3">
                  <span className={`text-xs font-semibold ${STATUS_STYLE[a.status]}`}>
                    {tc(`agentStatus.${a.status}`).toUpperCase()}
                  </span>
                </td>
                <td className="px-4 py-3">
                  <div className="text-xs text-white">{a.owner_name}</div>
                  <div className="text-xs text-mgray/60">{a.team}</div>
                </td>
                <td className="px-4 py-3 text-xs text-mgray">{a.model_id.split('-').slice(0,2).join('-')}</td>
                <td className="px-4 py-3">
                  {a.requires_oversight
                    ? <span className="text-orange-400 text-xs font-semibold">{t('list.oversightRequired')}</span>
                    : <span className="text-mgray/40 text-xs">—</span>}
                </td>
                <td className="px-4 py-3">
                  <div className="flex gap-2">
                    {a.status === 'active' && (
                      <button
                        onClick={() => changeStatus(a.id, 'suspended')}
                        className="text-xs text-yellow-400 border border-yellow-700/50 px-2 py-1 rounded hover:bg-yellow-900/30 transition-colors"
                      >
                        {t('list.actions.suspend')}
                      </button>
                    )}
                    {a.status === 'suspended' && (
                      <button
                        onClick={() => changeStatus(a.id, 'active')}
                        className="text-xs text-green-400 border border-green-700/50 px-2 py-1 rounded hover:bg-green-900/30 transition-colors"
                      >
                        {t('list.actions.activate')}
                      </button>
                    )}
                    {isOrgAdmin && (a.status === 'active' || a.status === 'suspended') && (
                      <button
                        onClick={() => setRetiring(a)}
                        className="text-xs text-mgray border border-mgray/30 px-2 py-1 rounded hover:bg-blue/20 transition-colors"
                      >
                        {t('list.actions.retire')}
                      </button>
                    )}
                    {isOrgAdmin && a.status === 'retired' && (
                      <button
                        onClick={() => remove(a)}
                        className="text-xs text-red-400 border border-red-700/50 px-2 py-1 rounded hover:bg-red-900/30 transition-colors"
                      >
                        {t('list.actions.delete')}
                      </button>
                    )}
                    <Link
                      href={`/agents/${a.id}`}
                      className="text-xs text-teal border border-teal/30 px-2 py-1 rounded hover:bg-teal/10 transition-colors"
                    >
                      {t('list.actions.details')}
                    </Link>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Modal rejestracji */}
      {showForm && <RegisterModal onClose={() => setShowForm(false)} onDone={() => { setShowForm(false); load(); }} />}

      {/* Wycofanie z przeniesieniem kluczy API i reguł funkcji */}
      {retiring && (
        <RetireModal agent={retiring} agents={agents}
          onClose={() => { setRetiring(null); load(); }} />
      )}
    </div>
  );
}

// Pola tekstowe formularza rejestracji — etykiety/placeholdery z form.fields.*
const TEXT_FIELDS = [
  { key: 'name', labelKey: 'name', placeholderKey: 'namePlaceholder', required: true },
  { key: 'owner_name', labelKey: 'owner', placeholderKey: 'ownerPlaceholder', required: true },
  { key: 'owner_email', labelKey: 'ownerEmail', placeholderKey: 'ownerEmailPlaceholder', required: true },
  { key: 'team', labelKey: 'team', placeholderKey: 'teamPlaceholder', required: false },
] as const;

// Wycofanie agenta. API odmawia (409), gdy agent ma aktywne klucze API albo wskazują go reguły funkcji innych
// agentów — wtedy najpierw przenosimy powiązania na agenta docelowego (POST /agents/{id}/transfer).
function RetireModal({ agent, agents, onClose }: { agent: Agent; agents: Agent[]; onClose: () => void }) {
  const t = useTranslations('agents.list.retireModal');
  const ta = useTranslations('agents.list.actions');
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [transferred, setTransferred] = useState<AgentTransferResult | null>(null);
  const [done, setDone] = useState(false);
  const targets = agents.filter(a => a.id !== agent.id && a.status === 'active');

  async function submit() {
    setBusy(true); setError('');
    try {
      if (target && !transferred) setTransferred(await api.agents.transfer(agent.id, target));
      await api.agents.updateStatus(agent.id, 'retired');
      setDone(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    // !mt-0: okno jest dzieckiem space-y-6 strony — bez tego nakładka dostaje margines i nie przykrywa górnych 24 px
    <div className="fixed inset-0 !mt-0 bg-black/70 z-50 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-dark border border-blue/40 rounded-xl w-full max-w-lg shadow-2xl" onClick={e => e.stopPropagation()}>
        <div className="px-6 py-4 border-b border-blue/30">
          <h2 className="text-lg font-bold text-white">{t('title', { name: agent.name })}</h2>
          {!done && <p className="text-xs text-mgray mt-0.5">{ta('retireConfirm', { name: agent.name })}</p>}
        </div>
        <div className="px-6 py-4 space-y-4">
          {!done && (
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('target')}</label>
              <select value={target} disabled={busy || !!transferred} onChange={e => { setTarget(e.target.value); setError(''); }}
                className="w-full bg-navy border border-blue/40 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal">
                <option value="">{t('noTransfer')}</option>
                {targets.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>
              <p className="text-xs text-mgray/50 mt-1">{t('targetHint')}</p>
            </div>
          )}
          {transferred && (
            <div className="bg-navy border border-blue/30 rounded-lg px-4 py-3 text-xs text-mgray">
              {t('transferResult', {
                keys: transferred.api_keys_moved,
                refs: transferred.rule_references_rewritten,
                rules: transferred.feature_rules_copied,
              })}
            </div>
          )}
          {done && (
            <div className="bg-green-900/30 border border-green-700 rounded-lg px-4 py-3 text-green-300 text-sm">
              {t('done', { name: agent.name })}
            </div>
          )}
          {error && (
            <div className="text-red-400 text-xs space-y-1">
              <p>{error}</p>
              {!target && targets.length > 0 && <p className="text-mgray">{t('chooseTargetHint')}</p>}
            </div>
          )}
          <div className="flex gap-3 pt-2">
            <button type="button" onClick={onClose}
              className="flex-1 py-2.5 border border-blue/40 rounded-lg text-sm text-mgray hover:bg-blue/20">
              {done ? t('close') : t('cancel')}
            </button>
            {!done && (
              <button type="button" onClick={submit} disabled={busy}
                className="flex-1 py-2.5 bg-red-700 text-onaccent font-semibold rounded-lg text-sm hover:bg-red-600 disabled:opacity-50">
                {busy ? t('working') : (target && !transferred ? t('transferAndRetire') : t('retire'))}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function RegisterModal({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const t = useTranslations('agents');
  const tc = useTranslations('common');
  const [form, setForm] = useState({
    name: '', description: '', owner_name: '', owner_email: '',
    team: '', model_id: 'claude-haiku-4-5-20251001', monthly_budget_eur: '50',
  });
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<Agent | null>(null);
  const [error, setError] = useState('');

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true); setError('');
    try {
      const res = await api.agents.create({ ...form, monthly_budget_eur: parseFloat(form.monthly_budget_eur) });
      setResult(res);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : t('form.errors.register'));
    } finally {
      setLoading(false);
    }
  }

  return (
    // !mt-0: okno jest dzieckiem space-y-6 strony — bez tego nakładka dostaje margines i nie przykrywa górnych 24 px
    <div className="fixed inset-0 !mt-0 bg-black/70 z-50 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-dark border border-blue/40 rounded-xl w-full max-w-lg shadow-2xl" onClick={e => e.stopPropagation()}>
        <div className="px-6 py-4 border-b border-blue/30">
          <h2 className="text-lg font-bold text-white">{t('form.title')}</h2>
          <p className="text-xs text-mgray mt-0.5">{t('form.subtitle')}</p>
        </div>

        {result ? (
          <div className="px-6 py-6 space-y-4">
            <div className="bg-green-900/30 border border-green-700 rounded-lg px-4 py-3 text-green-300 text-sm">
              {t('form.success')}
            </div>
            <div className="space-y-2 text-sm">
              <div className="flex justify-between">
                <span className="text-mgray">{t('form.result.riskLevel')}</span>
                <span className="text-white font-semibold">{tc(`risk.${result.risk_level}`).toUpperCase()}</span>
              </div>
              {result.annex_iii_cat && (
                <div className="flex justify-between">
                  <span className="text-mgray">{t('form.result.annexIIICategory')}</span>
                  <span className="text-white">{String(result.annex_iii_cat)}</span>
                </div>
              )}
              <div className="flex justify-between">
                <span className="text-mgray">{t('form.result.oversightRequired')}</span>
                <span className={result.requires_oversight ? 'text-orange-400 font-semibold' : 'text-green-400'}>
                  {result.requires_oversight ? t('form.result.yes') : t('form.result.no')}
                </span>
              </div>
              {result.legal_basis && (
                <div className="mt-3 bg-navy rounded-lg p-3 text-xs text-mgray">{String(result.legal_basis)}</div>
              )}
              {result.classification_confidence && result.classification_confidence !== 'high' && (
                <div className={`mt-2 rounded-lg p-3 text-xs border ${
                  result.classification_confidence === 'low'
                    ? 'bg-orange-900/20 border-orange-700/60 text-orange-200'
                    : 'bg-yellow-900/15 border-yellow-700/50 text-yellow-100'
                }`}>
                  <span className="font-semibold">{t('detail.classification.confidenceLabel')}</span>{' '}
                  {t(`detail.classification.confidence.${result.classification_confidence}`)}
                  {result.classification_note && <> — {result.classification_note}</>}
                </div>
              )}
            </div>
            <button onClick={onDone} className="w-full py-2.5 bg-teal text-dark font-semibold rounded-lg hover:bg-teal/90">
              {t('form.done')}
            </button>
          </div>
        ) : (
          <form onSubmit={submit} className="px-6 py-4 space-y-4">
            {TEXT_FIELDS.map(({ key, labelKey, placeholderKey, required }) => (
              <div key={key}>
                <label className="text-xs text-mgray mb-1 block">{t(`form.fields.${labelKey}`)}</label>
                <input
                  required={required}
                  value={form[key]}
                  onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))}
                  placeholder={t(`form.fields.${placeholderKey}`)}
                  className="w-full bg-navy border border-blue/40 rounded-lg px-3 py-2 text-sm text-white placeholder-mgray/50 focus:outline-none focus:border-teal"
                />
              </div>
            ))}
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('form.fields.description')}</label>
              <textarea
                required
                value={form.description}
                onChange={e => setForm(f => ({ ...f, description: e.target.value }))}
                placeholder={t('form.fields.descriptionPlaceholder')}
                className="w-full bg-navy border border-blue/40 rounded-lg px-3 py-2 text-sm text-white placeholder-mgray/50 focus:outline-none focus:border-teal resize-none"
                rows={4}
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="text-xs text-mgray mb-1 block">{t('form.fields.model')}</label>
                <select
                  value={form.model_id}
                  onChange={e => setForm(f => ({ ...f, model_id: e.target.value }))}
                  className="w-full bg-navy border border-blue/40 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal"
                >
                  <option value="claude-haiku-4-5-20251001">claude-haiku-4-5</option>
                  <option value="claude-sonnet-4-6">claude-sonnet-4-6</option>
                </select>
              </div>
              <div>
                <label className="text-xs text-mgray mb-1 block">{t('form.fields.monthlyBudget')}</label>
                <input
                  type="number"
                  value={form.monthly_budget_eur}
                  onChange={e => setForm(f => ({ ...f, monthly_budget_eur: e.target.value }))}
                  className="w-full bg-navy border border-blue/40 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal"
                />
              </div>
            </div>
            {error && <div className="text-red-400 text-xs">{error}</div>}
            <div className="flex gap-3 pt-2">
              <button type="button" onClick={onClose} className="flex-1 py-2.5 border border-blue/40 rounded-lg text-sm text-mgray hover:bg-blue/20">
                {t('form.cancel')}
              </button>
              <button type="submit" disabled={loading} className="flex-1 py-2.5 bg-teal text-dark font-semibold rounded-lg text-sm hover:bg-teal/90 disabled:opacity-50">
                {loading ? t('form.submitting') : t('form.submit')}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
