'use client';

// Integracje (053, uprawnienie integrations.manage): webhooki zdarzeń z podpisem HMAC (ITSM, automatyzacje, własne SIEM)
// i eksport do Microsoft Sentinel (Azure Monitor Logs Ingestion API). Sekrety: sekret podpisu webhooka pokazywany raz
// (przy utworzeniu i rotacji), client secret Entra tylko zapisywany — API zwraca wyłącznie ostatnie 4 znaki.

import { Fragment, useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import {
  api, type IntegrationEventType, type IntegrationSeverity, type IntegrationsOverview, type SentinelConnector,
  type SentinelInput, type WebhookDelivery, type WebhookEndpoint,
} from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30 p-5';
const INPUT = 'w-full px-3 py-2 rounded-lg bg-dark border border-blue/40 text-white text-sm focus:outline-none focus:border-teal';
const LABEL = 'block text-xs text-mgray/80 mb-1';
const BTN = 'px-4 py-2 rounded-lg bg-blue hover:bg-teal text-onaccent text-sm font-semibold disabled:opacity-50';
const BTN_GHOST = 'px-3 py-1.5 rounded-lg border border-blue/40 text-mgray hover:text-white text-xs disabled:opacity-50';
const SEVERITIES: IntegrationSeverity[] = ['info', 'low', 'medium', 'high', 'critical'];
const typeKey = (type: string) => type.replace(/\./g, '_');

const EMPTY_SENTINEL: SentinelInput = {
  enabled: true, dce_url: '', dcr_immutable_id: '', stream_name: 'Custom-GovAIEvents_CL', entra_tenant_id: '', client_id: '',
  client_secret: null, authority_host: null, event_types: null, min_severity: 'info',
};

function TypePicker({ types, value, onChange, allowAll, t }: {
  types: IntegrationEventType[]; value: string[]; onChange: (v: string[]) => void; allowAll: boolean;
  t: ReturnType<typeof useTranslations>;
}) {
  const all = value.includes('*');
  const toggle = (x: string) => onChange(value.includes(x) ? value.filter(v => v !== x) : [...value.filter(v => v !== '*'), x]);
  return (
    <div className="space-y-2">
      {allowAll && (
        <label className="flex items-center gap-2 text-sm text-white">
          <input type="checkbox" checked={all} onChange={() => onChange(all ? [] : ['*'])} /> {t('form.allTypes')}
        </label>
      )}
      {!all && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-1 max-h-56 overflow-y-auto pr-1">
          {types.filter(x => x.type !== 'integration.test').map(x => (
            <label key={x.type} className="flex items-center gap-2 text-xs text-mgray">
              <input type="checkbox" checked={value.includes(x.type)} onChange={() => toggle(x.type)} />
              <span className="font-mono text-white/90">{x.type}</span>
            </label>
          ))}
        </div>
      )}
    </div>
  );
}

export default function IntegrationsPage() {
  const t = useTranslations('integrations');
  const fmt = useFormat();
  const [overview, setOverview] = useState<IntegrationsOverview | null>(null);
  const [hooks, setHooks] = useState<WebhookEndpoint[]>([]);
  const [types, setTypes] = useState<IntegrationEventType[]>([]);
  const [form, setForm] = useState({ name: '', url: '', event_types: [] as string[], min_severity: 'info' as IntegrationSeverity });
  const [secretShown, setSecretShown] = useState<{ name: string; secret: string } | null>(null);
  const [openHook, setOpenHook] = useState<string | null>(null);
  const [deliveries, setDeliveries] = useState<WebhookDelivery[]>([]);
  const [sentinel, setSentinel] = useState<SentinelConnector | null>(null);
  const [sForm, setSForm] = useState<SentinelInput>(EMPTY_SENTINEL);
  const [sAll, setSAll] = useState(true);
  const [openType, setOpenType] = useState<string | null>(null);
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [o, h, c, s] = await Promise.all([api.integrations.overview(), api.integrations.webhooks(),
        api.integrations.eventTypes(), api.integrations.sentinel()]);
      setOverview(o); setHooks(h); setTypes(c.types); setSentinel(s.connector);
      if (s.connector) {
        const x = s.connector;
        setSForm({ enabled: x.enabled, dce_url: x.dce_url ?? '', dcr_immutable_id: x.dcr_immutable_id ?? '', stream_name: x.stream_name,
          entra_tenant_id: x.entra_tenant_id ?? '', client_id: x.client_id ?? '', client_secret: null,
          authority_host: x.authority_host, event_types: x.event_types, min_severity: x.min_severity });
        setSAll(!x.event_types || x.event_types.length === 0);
      }
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  async function run(fn: () => Promise<unknown>, ok?: string) {
    setBusy(true); setError(''); setMsg('');
    try { await fn(); if (ok) setMsg(ok); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  async function showDeliveries(id: string) {
    if (openHook === id) { setOpenHook(null); return; }
    setOpenHook(id);
    try { setDeliveries(await api.integrations.deliveries(id)); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  const statusOf = (h: WebhookEndpoint) => h.enabled ? t('status.enabled') : t(`status.disabled_${h.disabled_reason ?? 'manual'}`);

  return (
    <div className="space-y-6 max-w-6xl">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {msg && <div className="text-green-400 text-sm">{msg}</div>}

      {overview && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
          {[['cards.webhooks', overview.webhooks.webhooks_total], ['cards.disabled', overview.webhooks.webhooks_disabled],
            ['cards.pending', overview.webhooks.pending], ['cards.failed24h', overview.webhooks.failed_24h],
            ['cards.delivered24h', overview.webhooks.delivered_24h]].map(([k, v]) => (
            <div key={String(k)} className={PANEL}>
              <div className="text-[11px] uppercase tracking-wider text-mgray">{t(String(k))}</div>
              <div className="text-2xl font-bold text-white mt-1">{Number(v)}</div>
            </div>
          ))}
        </div>
      )}
      {overview && (overview.webhooks.webhooks_disabled > 0 || overview.webhooks.failed_24h > 0) && (
        <div className="text-orange-300 text-sm">{t('warnings.attention')}</div>
      )}

      {secretShown && (
        <div className="bg-orange-900/30 border border-orange-500/40 rounded-lg p-4 text-sm">
          <div className="text-white font-semibold">{t('secret.title', { name: secretShown.name })}</div>
          <p className="text-mgray mt-1">{t('secret.hint')}</p>
          <code className="block mt-2 p-2 rounded bg-dark text-teal break-all select-all">{secretShown.secret}</code>
          <button className={`${BTN_GHOST} mt-2`} onClick={() => setSecretShown(null)}>{t('secret.done')}</button>
        </div>
      )}

      {/* Webhooki */}
      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white">{t('webhooks.title')}</h2>
        <p className="text-xs text-mgray mt-1 mb-4">{t('webhooks.hint')}</p>
        {hooks.length === 0 ? <div className="text-sm text-mgray">{t('webhooks.none')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="py-2 pr-3">{t('webhooks.cols.name')}</th><th className="py-2 pr-3">{t('webhooks.cols.events')}</th>
              <th className="py-2 pr-3">{t('webhooks.cols.status')}</th><th className="py-2 pr-3">{t('webhooks.cols.last')}</th><th />
            </tr></thead>
            <tbody className="divide-y divide-blue/10">
              {hooks.map(h => (
                <Fragment key={h.id}>
                  <tr>
                    <td className="py-2 pr-3"><div className="text-white">{h.name}</div><div className="text-xs text-mgray font-mono break-all">{h.url}</div></td>
                    <td className="py-2 pr-3 text-xs text-mgray">
                      {h.event_types.includes('*') ? t('form.allTypes') : t('webhooks.typesCount', { n: h.event_types.length })}
                      <div>{t('webhooks.minSeverity', { severity: t(`severity.${h.min_severity}`) })}</div>
                    </td>
                    <td className="py-2 pr-3 text-xs">
                      <span className={h.enabled ? 'text-green-400' : 'text-orange-300'}>{statusOf(h)}</span>
                      {h.consecutive_failures > 0 && <div className="text-orange-300">{t('webhooks.failures', { n: h.consecutive_failures })}</div>}
                      {h.pending > 0 && <div className="text-mgray">{t('webhooks.pending', { n: h.pending })}</div>}
                    </td>
                    <td className="py-2 pr-3 text-xs text-mgray">{h.last_success_at ? fmt.dateTime(h.last_success_at) : '—'}</td>
                    <td className="py-2 text-right whitespace-nowrap space-x-1">
                      <button className={BTN_GHOST} disabled={busy} onClick={() => run(async () => {
                        const r = await api.integrations.testWebhook(h.id);
                        if (!r.ok) throw new Error(t('webhooks.testFailed', { error: r.error ?? String(r.status_code) }));
                      }, t('webhooks.testOk'))}>{t('webhooks.test')}</button>
                      <button className={BTN_GHOST} onClick={() => showDeliveries(h.id)}>{t('webhooks.deliveries')}</button>
                      <button className={BTN_GHOST} disabled={busy} onClick={() => run(async () => {
                        const r = await api.integrations.rotateSecret(h.id);
                        if (r.secret) setSecretShown({ name: h.name, secret: r.secret });
                      })}>{t('webhooks.rotate')}</button>
                      <button className={BTN_GHOST} disabled={busy} onClick={() => run(() => api.integrations.updateWebhook(h.id, { enabled: !h.enabled }))}>
                        {h.enabled ? t('webhooks.disable') : t('webhooks.enable')}</button>
                      <button className={BTN_GHOST} disabled={busy} onClick={() => { if (window.confirm(t('webhooks.confirmDelete', { name: h.name }))) void run(() => api.integrations.deleteWebhook(h.id)); }}>
                        {t('webhooks.delete')}</button>
                    </td>
                  </tr>
                  {openHook === h.id && (
                    <tr><td colSpan={5} className="pb-3">
                      {deliveries.length === 0 ? <div className="text-xs text-mgray">{t('deliveries.none')}</div> : (
                        <table className="w-full text-xs mt-1">
                          <thead><tr className="text-left text-mgray">
                            <th className="py-1 pr-2">{t('deliveries.cols.time')}</th><th className="py-1 pr-2">{t('deliveries.cols.type')}</th>
                            <th className="py-1 pr-2">{t('deliveries.cols.status')}</th><th className="py-1 pr-2">{t('deliveries.cols.attempts')}</th>
                            <th className="py-1 pr-2">{t('deliveries.cols.result')}</th><th />
                          </tr></thead>
                          <tbody>
                            {deliveries.map(d => (
                              <tr key={d.id} className="border-t border-blue/10">
                                <td className="py-1 pr-2 text-mgray">{d.created_at ? fmt.dateTime(d.created_at) : '—'}</td>
                                <td className="py-1 pr-2 font-mono text-white/90">{d.event_type}{d.is_test ? ` · ${t('deliveries.test')}` : ''}</td>
                                <td className={`py-1 pr-2 ${d.status === 'delivered' ? 'text-green-400' : d.status === 'failed' ? 'text-red-300' : 'text-orange-300'}`}>{t(`deliveries.status.${d.status}`)}</td>
                                <td className="py-1 pr-2 text-mgray">{d.attempts}</td>
                                <td className="py-1 pr-2 text-mgray">{d.status_code ?? '—'}{d.error ? ` · ${d.error}` : ''}{d.status === 'pending' && d.next_attempt_at ? ` · ${t('deliveries.next', { at: fmt.dateTime(d.next_attempt_at) })}` : ''}</td>
                                <td className="py-1 text-right">
                                  {d.status !== 'delivered' && <button className={BTN_GHOST} disabled={busy} onClick={() => run(async () => {
                                    await api.integrations.retryDelivery(h.id, d.id); setDeliveries(await api.integrations.deliveries(h.id));
                                  }, t('deliveries.queued'))}>{t('deliveries.retry')}</button>}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}

        <div className="mt-6 border-t border-blue/20 pt-4">
          <h3 className="text-sm font-semibold text-white mb-3">{t('form.newTitle')}</h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div><label className={LABEL}>{t('form.name')}</label><input className={INPUT} value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} /></div>
            <div className="md:col-span-2"><label className={LABEL}>{t('form.url')}</label><input className={INPUT} placeholder="https://" value={form.url} onChange={e => setForm({ ...form, url: e.target.value })} /></div>
            <div><label className={LABEL}>{t('form.minSeverity')}</label>
              <select className={INPUT} value={form.min_severity} onChange={e => setForm({ ...form, min_severity: e.target.value as IntegrationSeverity })}>
                {SEVERITIES.map(s => <option key={s} value={s}>{t(`severity.${s}`)}</option>)}
              </select></div>
            <div className="md:col-span-2"><label className={LABEL}>{t('form.eventTypes')}</label>
              <TypePicker types={types} value={form.event_types} onChange={v => setForm({ ...form, event_types: v })} allowAll t={t} /></div>
          </div>
          <p className="text-xs text-mgray mt-2">{overview?.allow_private_targets ? t('form.privateAllowed') : t('form.httpsOnly')}</p>
          <button className={`${BTN} mt-3`} disabled={busy || !form.name || !form.url || form.event_types.length === 0} onClick={() => run(async () => {
            const r = await api.integrations.createWebhook(form);
            if (r.secret) setSecretShown({ name: r.name, secret: r.secret });
            setForm({ name: '', url: '', event_types: [], min_severity: 'info' });
          }, t('form.created'))}>{t('form.create')}</button>
        </div>
      </div>

      {/* Microsoft Sentinel */}
      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white">{t('sentinel.title')}</h2>
        <p className="text-xs text-mgray mt-1 mb-4">{t('sentinel.hint')}</p>
        {sentinel && (
          <div className="text-xs text-mgray mb-4 space-y-0.5">
            <div>{t('sentinel.state', { state: sentinel.enabled ? t('status.enabled') : t('status.disabled_manual'), sent: sentinel.sent_total })}</div>
            <div>{t('sentinel.lastSuccess', { at: sentinel.last_success_at ? fmt.dateTime(sentinel.last_success_at) : '—' })}</div>
            {sentinel.last_error && <div className="text-red-300">{t('sentinel.lastError', { error: sentinel.last_error, at: sentinel.last_error_at ? fmt.dateTime(sentinel.last_error_at) : '—' })}</div>}
          </div>
        )}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {([['dce_url', 'https://…ingest.monitor.azure.com'], ['dcr_immutable_id', 'dcr-…'], ['stream_name', 'Custom-GovAIEvents_CL'],
            ['entra_tenant_id', '00000000-…'], ['client_id', '00000000-…']] as const).map(([k, ph]) => (
            <div key={k}><label className={LABEL}>{t(`sentinel.fields.${k}`)}</label>
              <input className={INPUT} placeholder={ph} value={String(sForm[k] ?? '')} onChange={e => setSForm({ ...sForm, [k]: e.target.value })} /></div>
          ))}
          <div><label className={LABEL}>{t('sentinel.fields.client_secret')}</label>
            <input className={INPUT} type="password" autoComplete="new-password"
              placeholder={sentinel?.secret_set ? t('sentinel.secretSet', { last4: sentinel.secret_last4 ?? '' }) : ''}
              value={sForm.client_secret ?? ''} onChange={e => setSForm({ ...sForm, client_secret: e.target.value || null })} /></div>
          <div><label className={LABEL}>{t('sentinel.fields.authority_host')}</label>
            <input className={INPUT} placeholder="https://login.microsoftonline.com" value={sForm.authority_host ?? ''}
              onChange={e => setSForm({ ...sForm, authority_host: e.target.value || null })} /></div>
          <div><label className={LABEL}>{t('form.minSeverity')}</label>
            <select className={INPUT} value={sForm.min_severity} onChange={e => setSForm({ ...sForm, min_severity: e.target.value as IntegrationSeverity })}>
              {SEVERITIES.map(s => <option key={s} value={s}>{t(`severity.${s}`)}</option>)}
            </select></div>
          <div className="md:col-span-2">
            <label className="flex items-center gap-2 text-sm text-white mb-2">
              <input type="checkbox" checked={sAll} onChange={() => setSAll(!sAll)} /> {t('sentinel.allTypes')}
            </label>
            {!sAll && <TypePicker types={types} value={sForm.event_types ?? []} onChange={v => setSForm({ ...sForm, event_types: v })} allowAll={false} t={t} />}
          </div>
          <label className="flex items-center gap-2 text-sm text-white">
            <input type="checkbox" checked={sForm.enabled} onChange={() => setSForm({ ...sForm, enabled: !sForm.enabled })} /> {t('sentinel.enabled')}
          </label>
        </div>
        <div className="flex flex-wrap gap-2 mt-4">
          <button className={BTN} disabled={busy || !sForm.dce_url || !sForm.dcr_immutable_id || !sForm.entra_tenant_id || !sForm.client_id}
            onClick={() => run(() => api.integrations.saveSentinel({ ...sForm, event_types: sAll ? null : (sForm.event_types ?? []) }), t('sentinel.saved'))}>
            {t('sentinel.save')}</button>
          {sentinel && <button className={BTN_GHOST} disabled={busy} onClick={() => run(async () => {
            const r = await api.integrations.testSentinel();
            if (!r.ok) throw new Error(t('sentinel.testFailed', { error: r.error ?? '' }));
          }, t('sentinel.testOk'))}>{t('sentinel.test')}</button>}
          {sentinel?.enabled && <button className={BTN_GHOST} disabled={busy} onClick={() => run(() => api.integrations.disableSentinel())}>{t('sentinel.disable')}</button>}
        </div>
        <p className="text-xs text-mgray mt-3">{t('sentinel.docs')}</p>
      </div>

      {/* Katalog typów zdarzeń */}
      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white">{t('catalog.title')}</h2>
        <p className="text-xs text-mgray mt-1 mb-3">{t('catalog.hint')}</p>
        <ul className="divide-y divide-blue/10">
          {types.map(x => (
            <li key={x.type} className="py-2">
              <button className="w-full text-left flex flex-wrap items-center gap-3 text-sm" onClick={() => setOpenType(openType === x.type ? null : x.type)}>
                <span className="font-mono text-white">{x.type}</span>
                <span className="text-xs text-mgray">{t(`severity.${x.severity}`)}</span>
                <span className="text-xs text-mgray">{t(`types.${typeKey(x.type)}`)}</span>
              </button>
              {openType === x.type && <pre className="mt-2 p-2 rounded bg-dark text-xs text-mgray overflow-x-auto">{JSON.stringify(x.example, null, 2)}</pre>}
            </li>
          ))}
        </ul>
      </div>

      {/* Dziennik zmian konfiguracji */}
      {overview && overview.audit.length > 0 && (
        <div className={PANEL}>
          <h2 className="text-sm font-semibold text-white mb-3">{t('audit.title')}</h2>
          <ul className="text-xs divide-y divide-blue/10">
            {overview.audit.map(a => (
              <li key={a.id} className="py-1.5 flex flex-wrap gap-3">
                <span className="text-mgray">{a.created_at ? fmt.dateTime(a.created_at) : '—'}</span>
                <span className="text-white">{t(`audit.actions.${a.action.replace('.', '_')}`)}</span>
                <span className="text-mgray">{a.actor_name ?? '—'}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
