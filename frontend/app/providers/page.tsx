'use client';

import { useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, FailoverPlan, Provider, ProviderHealthCheck, DataSensitivityLevel, ProviderType } from '@/lib/api';
import SearchBox from '@/components/SearchBox';
import { matchesQuery } from '@/lib/search';
import { useFormat } from '@/lib/format';
import { useAuth } from '@/components/AuthProvider';
import PlatformBadge from '@/components/PlatformBadge';

// ── Stałe ─────────────────────────────────────────────────────────────────────

const SENSITIVITY_ORDER: DataSensitivityLevel[] = ['public', 'internal', 'confidential', 'privileged'];

// Etykiety poziomów wrażliwości: providers.sensitivity.<level>
const SENSITIVITY_STYLE: Record<DataSensitivityLevel, string> = {
  public:       'text-green-400 border-green-800 bg-green-900/20',
  internal:     'text-blue-300 border-blue-800 bg-blue-900/20',
  confidential: 'text-orange-300 border-orange-800 bg-orange-900/20',
  privileged:   'text-purple-300 border-purple-800 bg-purple-900/20',
};

const PROVIDER_TYPES: ProviderType[] = ['anthropic', 'openai', 'azure', 'deepseek', 'google', 'ollama', 'vllm', 'bielik', 'custom'];

const TYPE_ICON: Record<string, string> = {
  anthropic: '◈',
  openai:    '◇',
  azure:     '◫',
  deepseek:  '◆',
  google:    '◉',
  ollama:    '⬡',
  vllm:      '⬢',
  bielik:    '⊛',
  custom:    '◎',
};

// Etykiety typów providerów: providers.types.<type>

// ── Formularz dodawania providera ─────────────────────────────────────────────

const EMPTY_FORM = {
  name: '',
  provider_type: 'anthropic' as ProviderType,
  model_ids: '',
  base_url: '',
  api_key_env: '',
  api_key: '',
  max_data_sensitivity: 'internal' as DataSensitivityLevel,
  priority: '10',
  notes: '',
  api_version: '',
};

function AddProviderForm({ onSaved }: { onSaved: () => void }) {
  const t = useTranslations('providers');
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);

  function f(key: keyof typeof EMPTY_FORM, val: string) {
    setForm(prev => ({ ...prev, [key]: val }));
  }

  async function save() {
    if (!form.name || !form.provider_type) return;
    setSaving(true);
    try {
      await api.providers.create({
        name:                 form.name,
        provider_type:        form.provider_type,
        model_ids:            form.model_ids.split('\n').map(s => s.trim()).filter(Boolean),
        base_url:             form.base_url || null,
        api_key_env:          form.api_key_env || null,
        // Własny klucz organizacji — tylko zapis, API szyfruje (nigdy nie wraca)
        ...(form.api_key ? { api_key: form.api_key } : {}),
        max_data_sensitivity: form.max_data_sensitivity,
        priority:             parseInt(form.priority) || 10,
        notes:                form.notes || null,
        ...(form.provider_type === 'azure' && form.api_version ? { api_version: form.api_version } : {}),
      });
      setOpen(false);
      setForm(EMPTY_FORM);
      onSaved();
    } catch (e) {
      alert(String(e));
    } finally {
      setSaving(false);
    }
  }

  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        className="px-4 py-2 border border-dashed border-blue/40 text-teal text-sm rounded-lg hover:border-teal/60 hover:bg-teal/5 transition-colors"
      >
        {t('form.addButton')}
      </button>
    );
  }

  const needsUrl = ['ollama', 'vllm', 'custom', 'azure'].includes(form.provider_type);
  const isAzure = form.provider_type === 'azure';

  return (
    <div className="bg-dark/60 border border-blue/30 rounded-xl p-5 space-y-4">
      <div className="font-semibold text-white text-sm">{t('form.title')}</div>

      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="text-xs text-mgray mb-1 block">{t('form.name')}</label>
          <input
            className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal"
            placeholder={t('form.namePlaceholder')}
            value={form.name}
            onChange={e => f('name', e.target.value)}
          />
        </div>
        <div>
          <label className="text-xs text-mgray mb-1 block">{t('form.type')}</label>
          <select
            className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal"
            value={form.provider_type}
            onChange={e => f('provider_type', e.target.value as ProviderType)}
          >
            {PROVIDER_TYPES.map(pt => (
              <option key={pt} value={pt}>{TYPE_ICON[pt]} {t(`types.${pt}`)}</option>
            ))}
          </select>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="text-xs text-mgray mb-1 block">{t('form.maxSensitivity')}</label>
          <select
            className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal"
            value={form.max_data_sensitivity}
            onChange={e => f('max_data_sensitivity', e.target.value as DataSensitivityLevel)}
          >
            {SENSITIVITY_ORDER.map(s => (
              <option key={s} value={s}>{t(`sensitivity.${s}`)}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="text-xs text-mgray mb-1 block">{t('form.priority')}</label>
          <input
            type="number"
            className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal"
            value={form.priority}
            onChange={e => f('priority', e.target.value)}
          />
        </div>
      </div>

      <div>
        <label className="text-xs text-mgray mb-1 block">{t('form.models')}</label>
        <textarea
          rows={3}
          className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-teal resize-none"
          placeholder={isAzure ? 'gpt-4o-crm' : "claude-sonnet-4-6\nclaude-haiku-4-5-20251001"}
          value={form.model_ids}
          onChange={e => f('model_ids', e.target.value)}
        />
        {isAzure && <p className="text-xs text-mgray/50 mt-1">{t('form.azureModelsHint')}</p>}
      </div>

      {needsUrl && (
        <div>
          <label className="text-xs text-mgray mb-1 block">{t('form.baseUrl')}</label>
          <input
            className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-teal"
            placeholder={isAzure ? 'https://<resource>.openai.azure.com' : 'http://ollama:11434'}
            value={form.base_url}
            onChange={e => f('base_url', e.target.value)}
          />
        </div>
      )}

      {isAzure && (
        <div>
          <label className="text-xs text-mgray mb-1 block">{t('form.apiVersion')}</label>
          <input
            className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-teal"
            placeholder="2024-10-21"
            value={form.api_version}
            onChange={e => f('api_version', e.target.value)}
          />
          <p className="text-xs text-mgray/50 mt-1">{t('form.apiVersionHint')}</p>
        </div>
      )}

      <div>
        <label className="text-xs text-mgray mb-1 block">{t('form.apiKeyEnv')}</label>
        <input
          className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-teal"
          placeholder="ANTHROPIC_API_KEY"
          value={form.api_key_env}
          onChange={e => f('api_key_env', e.target.value)}
        />
        <p className="text-xs text-mgray/50 mt-1">
          {t('form.apiKeyEnvHint')}
        </p>
      </div>

      <div>
        <label className="text-xs text-mgray mb-1 block">{t('form.apiKey')}</label>
        <input
          type="password"
          autoComplete="new-password"
          className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-teal"
          value={form.api_key}
          onChange={e => f('api_key', e.target.value)}
        />
        <p className="text-xs text-mgray/50 mt-1">
          {t('form.apiKeyHint')}
        </p>
      </div>

      <div>
        <label className="text-xs text-mgray mb-1 block">{t('form.notes')}</label>
        <textarea
          rows={2}
          className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal resize-none"
          placeholder={t('form.notesPlaceholder')}
          value={form.notes}
          onChange={e => f('notes', e.target.value)}
        />
      </div>

      <div className="flex gap-3">
        <button
          onClick={save}
          disabled={saving || !form.name || !form.model_ids.trim()}
          className="px-4 py-2 bg-teal text-dark text-sm font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-40"
        >
          {saving ? t('form.saving') : t('form.save')}
        </button>
        <button
          onClick={() => setOpen(false)}
          className="px-4 py-2 text-mgray text-sm border border-blue/30 rounded-lg hover:bg-blue/10"
        >
          {t('form.cancel')}
        </button>
      </div>
    </div>
  );
}

// ── Karta providera ───────────────────────────────────────────────────────────

function ProviderCard({ provider, onChanged }: { provider: Provider; onChanged: () => void }) {
  const t = useTranslations('providers');
  const fmt = useFormat();
  const { user } = useAuth();
  // Provider platformy — dla organizacji tylko do odczytu (API i tak zwraca 403)
  const readOnly = provider.is_platform === true && !user?.is_super_admin;
  const [toggling, setToggling] = useState(false);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [form, setForm] = useState({
    name:                 provider.name,
    model_ids:            provider.model_ids.join('\n'),
    base_url:             provider.base_url ?? '',
    api_key_env:          provider.api_key_env ?? '',
    api_key:              '',   // puste = bez zmian
    max_data_sensitivity: provider.max_data_sensitivity,
    priority:             String(provider.priority),
    notes:                provider.notes ?? '',
    api_version:          provider.api_version ?? '',
  });
  const [removingKey, setRemovingKey] = useState(false);

  function f(key: keyof typeof form, val: string) {
    setForm(prev => ({ ...prev, [key]: val }));
  }

  async function toggleActive() {
    setToggling(true);
    try {
      await api.providers.update(provider.id, { active: !provider.active });
      onChanged();
    } catch (e) {
      alert(String(e));
    } finally {
      setToggling(false);
    }
  }

  const [probeBusy, setProbeBusy] = useState(false);
  const [failover, setFailover] = useState<FailoverPlan | null>(null);
  const [history, setHistory] = useState<ProviderHealthCheck[] | null>(null);

  async function toggleProbe() {
    setProbeBusy(true);
    try { await api.providers.probeSettings(provider.id, { health_probe_enabled: !provider.health_probe_enabled }); onChanged(); }
    catch (e) { alert(String(e)); } finally { setProbeBusy(false); }
  }
  async function toggleAutoHealth() {
    try { await api.providers.probeSettings(provider.id, { auto_health: !(provider.auto_health ?? true) }); onChanged(); }
    catch (e) { alert(String(e)); }
  }
  async function probeNow() {
    setProbeBusy(true);
    try { const r = await api.providers.probeNow(provider.id); if (r.skipped) alert(t('health.noTraffic')); onChanged(); }
    catch (e) { alert(String(e)); } finally { setProbeBusy(false); }
  }
  async function runFailover() {
    setProbeBusy(true);
    try { setFailover(await api.providers.failoverTest(provider.id)); }
    catch (e) { alert(String(e)); } finally { setProbeBusy(false); }
  }
  async function loadHistory() {
    if (history) { setHistory(null); return; }
    try { const r = await api.providers.healthHistory(provider.id); setHistory(r.checks); if (!failover && r.last_failover_test) setFailover(r.last_failover_test.result); }
    catch (e) { alert(String(e)); }
  }

  async function toggleHealth() {
    try {
      await api.providers.setHealth(provider.id, !provider.is_healthy);
      onChanged();
    } catch (e) {
      alert(String(e));
    }
  }

  async function saveEdit() {
    setSaving(true);
    try {
      await api.providers.update(provider.id, {
        name:                 form.name,
        model_ids:            form.model_ids.split('\n').map(s => s.trim()).filter(Boolean),
        base_url:             form.base_url || null,
        api_key_env:          form.api_key_env || null,
        ...(form.api_key ? { api_key: form.api_key } : {}),
        max_data_sensitivity: form.max_data_sensitivity as DataSensitivityLevel,
        priority:             parseInt(form.priority) || 10,
        notes:                form.notes || null,
        // "" = domyślna api-version bramki
        ...(provider.provider_type === 'azure' ? { api_version: form.api_version } : {}),
      });
      f('api_key', '');
      setEditing(false);
      onChanged();
    } catch (e) {
      alert(String(e));
    } finally {
      setSaving(false);
    }
  }

  // "api_key": "" usuwa własny klucz organizacji
  async function removeApiKey() {
    setRemovingKey(true);
    try {
      await api.providers.update(provider.id, { api_key: '' });
      onChanged();
    } catch (e) {
      alert(String(e));
    } finally {
      setRemovingKey(false);
    }
  }

  async function remove() {
    if (!confirm(t('card.deleteConfirm', { name: provider.name }))) return;
    setDeleting(true);
    try {
      await api.providers.delete(provider.id);
      onChanged();
    } catch (e) {
      alert(String(e));
      setDeleting(false);
    }
  }

  const sensitivityStyle = SENSITIVITY_STYLE[provider.max_data_sensitivity];

  return (
    <div className={`border rounded-xl overflow-hidden transition-opacity ${!provider.active ? 'opacity-50' : ''}`}
         style={{ borderColor: provider.active ? 'rgb(30 111 191 / 0.4)' : 'rgb(100 116 139 / 0.3)' }}>

      {/* Header */}
      <div className="px-5 py-3 bg-dark/40 flex items-center gap-3 flex-wrap">
        {/* Toggle active */}
        <button
          onClick={toggleActive}
          disabled={toggling || readOnly}
          className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
            provider.active ? 'bg-teal' : 'bg-mgray/30'
          }`}
          title={provider.active ? t('card.deactivate') : t('card.activate')}
        >
          <span className={`absolute top-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
            provider.active ? 'translate-x-5' : 'translate-x-0.5'
          }`} />
        </button>

        {/* Type icon + name */}
        <span className="text-lg" title={t.has(`types.${provider.provider_type}`) ? t(`types.${provider.provider_type}`) : provider.provider_type}>
          {TYPE_ICON[provider.provider_type] ?? '◎'}
        </span>
        <span className="font-semibold text-white text-sm">{provider.name}</span>
        {provider.is_platform && <PlatformBadge />}

        {/* Sensitivity badge */}
        <span className={`text-xs font-bold px-2 py-0.5 rounded border ${sensitivityStyle}`}>
          {t(`sensitivity.${provider.max_data_sensitivity}`)}
        </span>

        {/* Health */}
        <button
          onClick={toggleHealth}
          disabled={readOnly}
          title={provider.is_healthy ? t('card.healthyHint') : t('card.unhealthyHint')}
          className={`text-xs px-2 py-0.5 rounded border transition-colors ${
            provider.is_healthy
              ? 'text-green-400 border-green-800 bg-green-900/20 hover:bg-green-900/40'
              : 'text-red-400 border-red-800 bg-red-900/20 hover:bg-red-900/40'
          }`}
        >
          {provider.is_healthy ? t('card.healthy') : t('card.unhealthy')}
        </button>

        <span className="ml-auto text-xs text-mgray/50">
          {t('card.priorityType', {
            priority: provider.priority,
            type: t.has(`types.${provider.provider_type}`) ? t(`types.${provider.provider_type}`) : '',
          })}
        </span>
      </div>

      {/* Body */}
      {editing && !readOnly ? (
        <div className="px-5 py-4 space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('card.name')}</label>
              <input
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white focus:outline-none focus:border-teal"
                value={form.name}
                onChange={e => f('name', e.target.value)}
              />
            </div>
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('card.maxSensitivity')}</label>
              <select
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white focus:outline-none focus:border-teal"
                value={form.max_data_sensitivity}
                onChange={e => f('max_data_sensitivity', e.target.value)}
              >
                {SENSITIVITY_ORDER.map(s => (
                  <option key={s} value={s}>{t(`sensitivity.${s}`)}</option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <label className="text-xs text-mgray mb-1 block">{t('card.models')}</label>
            <textarea
              rows={3}
              className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-teal resize-none"
              value={form.model_ids}
              onChange={e => f('model_ids', e.target.value)}
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('card.baseUrl')}</label>
              <input
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-teal"
                value={form.base_url}
                onChange={e => f('base_url', e.target.value)}
              />
            </div>
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('card.apiKeyEnv')}</label>
              <input
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-teal"
                value={form.api_key_env}
                onChange={e => f('api_key_env', e.target.value)}
              />
            </div>
          </div>
          {provider.provider_type === 'azure' && (
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('form.apiVersion')}</label>
              <input
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-teal"
                placeholder="2024-10-21"
                value={form.api_version}
                onChange={e => f('api_version', e.target.value)}
              />
            </div>
          )}
          {!provider.is_platform && (
            <div>
              <label className="text-xs text-mgray mb-1 flex items-center gap-2">
                {t('card.apiKey')}
                {provider.has_api_key && (
                  <span className="text-[10px] font-bold px-1.5 py-0.5 rounded border border-teal/40 text-teal bg-teal/10">
                    {t('card.apiKeySet')}
                  </span>
                )}
              </label>
              <div className="flex gap-2">
                <input
                  type="password"
                  autoComplete="new-password"
                  className="flex-1 bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-teal"
                  placeholder={provider.has_api_key ? t('card.apiKeyKeepPlaceholder') : ''}
                  value={form.api_key}
                  onChange={e => f('api_key', e.target.value)}
                />
                {provider.has_api_key && (
                  <button onClick={removeApiKey} disabled={removingKey}
                    className="px-3 py-1.5 text-xs text-red-400/70 hover:text-red-300 border border-red-900/30 rounded-lg disabled:opacity-40">
                    {removingKey ? '...' : t('card.apiKeyRemove')}
                  </button>
                )}
              </div>
              <p className="text-xs text-mgray/50 mt-1">{t('form.apiKeyHint')}</p>
            </div>
          )}
          <div className="grid grid-cols-4 gap-3">
            <div>
              <label className="text-xs text-mgray mb-1 block">{t('card.priority')}</label>
              <input
                type="number"
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white focus:outline-none focus:border-teal"
                value={form.priority}
                onChange={e => f('priority', e.target.value)}
              />
            </div>
            <div className="col-span-3">
              <label className="text-xs text-mgray mb-1 block">{t('card.notes')}</label>
              <input
                className="w-full bg-navy border border-blue/30 rounded-lg px-3 py-1.5 text-sm text-white focus:outline-none focus:border-teal"
                value={form.notes}
                onChange={e => f('notes', e.target.value)}
              />
            </div>
          </div>
          <div className="flex gap-2">
            <button onClick={saveEdit} disabled={saving}
              className="px-3 py-1.5 bg-teal text-dark text-sm font-semibold rounded-lg disabled:opacity-40">
              {saving ? '...' : t('card.save')}
            </button>
            <button onClick={() => setEditing(false)} className="px-3 py-1.5 text-mgray text-sm border border-blue/20 rounded-lg">
              {t('card.cancel')}
            </button>
          </div>
        </div>
      ) : (
        <div className="px-5 py-4 space-y-2">
          {/* Model IDs */}
          <div>
            <div className="text-xs text-mgray mb-1.5 font-semibold uppercase tracking-wide">
              {t('card.supportedModels')}
            </div>
            <div className="flex flex-wrap gap-1.5">
              {provider.model_ids.map(m => (
                <span key={m} className="text-xs font-mono bg-blue/10 border border-blue/20 text-blue-200 px-2 py-0.5 rounded">
                  {m}
                </span>
              ))}
              {provider.model_ids.length === 0 && (
                <span className="text-xs text-mgray/40 italic">{t('card.noModels')}</span>
              )}
            </div>
          </div>

          {/* Connection info */}
          <div className="flex gap-4 text-xs text-mgray/60">
            {provider.base_url && (
              <span>{t.rich('card.url', { url: provider.base_url, code: (c) => <code className="text-blue-300">{c}</code> })}</span>
            )}
            {provider.api_version && (
              <span>{t.rich('card.apiVersion', { version: provider.api_version, code: (c) => <code className="text-blue-300">{c}</code> })}</span>
            )}
            {provider.api_key_env && (
              <span>{t.rich('card.key', { env: provider.api_key_env, code: (c) => <code className="text-teal/70">{c}</code> })}</span>
            )}
            {provider.has_api_key && (
              <span className="text-teal/80">{t('card.apiKeySetInfo')}</span>
            )}
            {provider.last_health_check_at && (
              <span>{t('card.lastCheck', { date: fmt.date(provider.last_health_check_at) })}</span>
            )}
          </div>

          {/* Zdrowie dostawcy (2b, CORE-12): sonda / ocena z ruchu, histereza, test przełączenia */}
          {!readOnly && (
            <div className="rounded-lg border border-blue/20 bg-dark/40 p-3 space-y-2 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-white font-semibold">{t('health.title')}</span>
                <label className="flex items-center gap-1.5 text-mgray cursor-pointer">
                  <input type="checkbox" checked={!!provider.health_probe_enabled} onChange={toggleProbe} disabled={probeBusy} className="accent-teal" />
                  {t('health.probe')}
                </label>
                <label className="flex items-center gap-1.5 text-mgray cursor-pointer">
                  <input type="checkbox" checked={provider.auto_health ?? true} onChange={toggleAutoHealth} className="accent-teal" />
                  {t('health.auto')}
                </label>
                <span className="text-mgray/60">{provider.health_probe_enabled ? t('health.modeProbe', { s: provider.health_probe_interval_s ?? 300 }) : t('health.modeTraffic')}</span>
              </div>
              <div className="flex flex-wrap items-center gap-3 text-mgray/70">
                {provider.last_probe_at && <span>{t('health.lastProbe', { date: fmt.dateTime(provider.last_probe_at) })}{provider.last_probe_latency_ms != null ? ` · ${provider.last_probe_latency_ms} ms` : ''}{provider.last_probe_error ? ` · ${provider.last_probe_error}` : ''}</span>}
                {(provider.consecutive_failures ?? 0) > 0 && <span className="text-orange-300">{t('health.failures', { n: provider.consecutive_failures ?? 0 })}</span>}
                <button onClick={probeNow} disabled={probeBusy} className="text-teal hover:underline disabled:opacity-50">{t('health.checkNow')}</button>
                <button onClick={loadHistory} className="text-teal hover:underline">{history ? t('health.hideHistory') : t('health.history')}</button>
                <button onClick={runFailover} disabled={probeBusy} className="text-teal hover:underline disabled:opacity-50">{t('health.failoverTest')}</button>
              </div>
              {history && (
                <ul className="max-h-32 overflow-y-auto divide-y divide-blue/10">
                  {history.length === 0 && <li className="py-1 text-mgray">{t('health.noChecks')}</li>}
                  {history.map(c => (
                    <li key={c.id} className="py-1 flex gap-3">
                      <span className={c.ok ? 'text-green-400' : 'text-red-300'}>{c.ok ? '●' : '●'}</span>
                      <span className="text-mgray">{fmt.dateTime(c.checked_at)}</span>
                      <span className="text-mgray/70">{t(`health.sources.${c.source}`)}{c.latency_ms != null ? ` · ${c.latency_ms} ms` : ''}{c.error ? ` · ${c.error}` : ''}</span>
                    </li>
                  ))}
                </ul>
              )}
              {failover && (
                <div className="space-y-1">
                  <div className="text-white">{t('health.failoverSummary', { covered: failover.summary.covered ?? 0, uncovered: failover.summary.uncovered ?? 0, unaffected: failover.summary.unaffected ?? 0 })}</div>
                  {failover.agents.filter(a => a.status === 'uncovered').map(a => (
                    <div key={a.agent_id} className="text-red-300">{t('health.uncoveredAgent', { name: a.name, model: a.model })}{a.reason ? ` (${t(`health.reasons.${a.reason}`)})` : ''}</div>
                  ))}
                  {failover.agents.filter(a => a.status === 'covered').map(a => (
                    <div key={a.agent_id} className="text-mgray">{t('health.coveredAgent', { name: a.name, provider: a.fallback?.provider.name ?? '', model: a.fallback?.model ?? '' })}</div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Notes */}
          {provider.notes && (
            <p className="text-xs text-mgray/60 italic border-l-2 border-blue/20 pl-3">
              {provider.notes}
            </p>
          )}

          {/* Actions — wiersz platformy bez edycji/usuwania dla organizacji */}
          {!readOnly && <div className="flex gap-2 pt-1">
            <button onClick={() => setEditing(true)}
              className="text-xs text-mgray hover:text-white border border-blue/20 px-3 py-1 rounded transition-colors">
              {t('card.edit')}
            </button>
            <button onClick={remove} disabled={deleting}
              className="text-xs text-red-400/60 hover:text-red-300 border border-red-900/30 px-3 py-1 rounded transition-colors disabled:opacity-40">
              {deleting ? '...' : t('card.delete')}
            </button>
          </div>}
        </div>
      )}
    </div>
  );
}

// ── Strona główna ─────────────────────────────────────────────────────────────

export default function ProvidersPage() {
  const t = useTranslations('providers');
  const [providers, setProviders] = useState<Provider[]>([]);
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState('');

  async function load() {
    setLoading(true);
    try {
      setProviders(await api.providers.list());
    } catch (e) {
      console.error(e);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  const visible = useMemo(() => providers.filter(p => matchesQuery(
    [p.name, p.provider_type, p.base_url, p.max_data_sensitivity, p.notes, ...(p.model_ids ?? [])],
    query,
  )), [providers, query]);

  const byLevel: Record<DataSensitivityLevel, Provider[]> = {
    privileged:   visible.filter(p => p.max_data_sensitivity === 'privileged'),
    confidential: visible.filter(p => p.max_data_sensitivity === 'confidential'),
    internal:     visible.filter(p => p.max_data_sensitivity === 'internal'),
    public:       visible.filter(p => p.max_data_sensitivity === 'public'),
  };

  const activeCount  = providers.filter(p => p.active).length;
  const healthyCount = providers.filter(p => p.active && p.is_healthy).length;

  return (
    <div className="space-y-6">
      {/* Nagłówek */}
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-1">
            {t('subtitle')}
          </p>
        </div>
        <div className="flex gap-3 text-xs text-right flex-shrink-0">
          <div className="bg-dark border border-blue/20 rounded-lg px-3 py-2">
            <div className="text-white font-bold text-lg">{activeCount}</div>
            <div className="text-mgray">{t('stats.active')}</div>
          </div>
          <div className="bg-dark border border-green-900/30 rounded-lg px-3 py-2">
            <div className="text-green-400 font-bold text-lg">{healthyCount}</div>
            <div className="text-mgray">{t('stats.healthy')}</div>
          </div>
        </div>
      </div>

      {/* Banner — routing logic */}
      <div className="bg-navy border border-purple-900/30 rounded-lg px-5 py-3 text-xs text-mgray/80 leading-relaxed">
        {t.rich('routingInfo', {
          title: (c) => <span className="text-purple-300 font-semibold">{c}</span>,
        })}
      </div>

      {/* Formularz dodawania */}
      <AddProviderForm onSaved={load} />

      {/* Wyszukiwarka */}
      {providers.length > 0 && (
        <div className="flex items-center gap-3">
          <SearchBox
            value={query}
            onChange={setQuery}
            placeholder={t('searchPlaceholder')}
            count={visible.length}
            total={providers.length}
          />
        </div>
      )}

      {loading ? (
        <div className="text-mgray animate-pulse py-8">{t('loading')}</div>
      ) : providers.length === 0 ? (
        <div className="text-center py-12 text-mgray/40">
          {t('empty')}
        </div>
      ) : visible.length === 0 ? (
        <div className="text-center py-12 text-mgray/50">
          {t('noResults', { query })}
        </div>
      ) : (
        /* Grupowanie wg max_data_sensitivity */
        <div className="space-y-8">
          {SENSITIVITY_ORDER.slice().reverse().map(level => {
            const group = byLevel[level];
            if (group.length === 0) return null;
            const style = SENSITIVITY_STYLE[level];
            return (
              <div key={level}>
                <div className="flex items-center gap-3 mb-3">
                  <span className={`text-xs font-bold px-2 py-1 rounded border uppercase ${style}`}>
                    {t(`sensitivity.${level}`)}
                  </span>
                  <div className="h-px flex-1 bg-blue/10" />
                  <span className="text-xs text-mgray/50">{t('groupCount', { count: group.length })}</span>
                </div>
                <div className="space-y-3">
                  {group.map(p => (
                    <ProviderCard key={p.id} provider={p} onChanged={load} />
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
