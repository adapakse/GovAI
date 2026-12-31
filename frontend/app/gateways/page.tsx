'use client';

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Gateway, GatewayCommand, GatewayCommandName, SignedBundle } from '@/lib/api';
import { useAuth } from '@/components/AuthProvider';
import { useFormat } from '@/lib/format';
import SecretModal, { ConfirmModal } from '@/components/SecretModal';

// Zakładka „Bramki” (Local Gateway, plan E2.5): rejestracja bramki z tokenem pokazywanym raz,
// stan z heartbeat, polecenia, podgląd i eksport podpisanego pakietu konfiguracji (pakiet awaryjny
// dla bramek bez łączności z platformą).

const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const STATUS_STYLE: Record<Gateway['status'], string> = {
  pending: 'text-yellow-400', active: 'text-green-400', revoked: 'text-mgray/50',
};
const COMMANDS: GatewayCommandName[] = ['reload', 'restart', 'flush', 'diagnostics', 'set_log_level'];
const STALE_MINUTES = 15;

type Secret = { title: string; label: string; value: string; description: string };

function isStale(g: Gateway): boolean {
  if (g.status !== 'active' || !g.last_seen_at) return false;
  return Date.now() - new Date(g.last_seen_at).getTime() > STALE_MINUTES * 60_000;
}

// Bramki starsze niż 0.3.0 nie mają odporności (2b: ponowienia, wyłącznik, przełączenie, zdarzenie provider_failover);
// starsze niż 0.2.0 nie znają też etapów cyklu życia (034): system niezatwierdzony widzą jako zawieszonego,
// ale etap „pilot” przepuszczają każdym kluczem — panel oznacza je do aktualizacji.
// Z agentami w trybie enforce polityki narzędzi (050) minimum to 0.4.0 — starsze bramki ignorują politykę narzędzi.
const LGW_MIN_LIFECYCLE_VERSION = [0, 3, 0];
const LGW_MIN_TOOLS_VERSION = [0, 4, 0];
function isOutdated(version: string | null | undefined, min: number[] = LGW_MIN_LIFECYCLE_VERSION): boolean {
  const m = /(\d+)\.(\d+)\.(\d+)/.exec(version ?? '');
  if (!m) return false;
  const v = [Number(m[1]), Number(m[2]), Number(m[3])];
  for (let i = 0; i < 3; i++) { if (v[i] !== min[i]) return v[i] < min[i]; }
  return false;
}

export default function GatewaysPage() {
  const t = useTranslations('gateways');
  const tc = useTranslations('common');
  const fmt = useFormat();
  const { user } = useAuth();
  // agenci w trybie enforce polityki narzędzi wymagają bramki ≥ 0.4.0
  const [minVersion, setMinVersion] = useState<number[]>(LGW_MIN_LIFECYCLE_VERSION);
  useEffect(() => {
    api.tools.overview().then(o => { if ((o.by_mode.enforce ?? 0) > 0) setMinVersion(LGW_MIN_TOOLS_VERSION); }).catch(() => {});
  }, []);
  const isOrgAdmin = user?.role === 'partner' || user?.role === 'it_admin';

  const [gateways, setGateways] = useState<Gateway[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [form, setForm] = useState({ name: '', environment: 'prod' });
  const [creating, setCreating] = useState(false);
  const [secret, setSecret] = useState<Secret | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<Gateway | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [selected, setSelected] = useState<Gateway | null>(null);
  const [commands, setCommands] = useState<GatewayCommand[]>([]);
  const [logLevel, setLogLevel] = useState('INFO');
  // Adres podglądu treści (nadzór wariant A) — edytowany w szczegółach bramki
  const [contentUrl, setContentUrl] = useState('');
  const [contentUrlMsg, setContentUrlMsg] = useState<string | null>(null);
  const [bundle, setBundle] = useState<SignedBundle | null>(null);
  const [bundleOpen, setBundleOpen] = useState(false);

  const load = useCallback(async () => {
    try {
      setGateways(await api.gateways.list());
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); const id = setInterval(load, 30_000); return () => clearInterval(id); }, [load]);
  useEffect(() => {
    if (!selected) return;
    api.gateways.commands(selected.id).then(setCommands).catch(() => setCommands([]));
  }, [selected]);

  function showToken(g: { name: string }, token: string, expires: string) {
    setSecret({
      title: t('token.title', { name: g.name }),
      label: t('token.label'),
      value: token,
      description: t('token.description', { expires: fmt.dateTime(expires) }),
    });
  }

  async function create() {
    setCreating(true);
    try {
      const g = await api.gateways.create(form);
      setForm({ name: '', environment: 'prod' });
      showToken(g, g.enrollment_token, g.enrollment_expires_at);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setCreating(false);
    }
  }

  function select(g: Gateway | null) {
    setSelected(g);
    setContentUrl(g?.content_url ?? '');
    setContentUrlMsg(null);
  }

  async function saveContentUrl() {
    if (!selected) return;
    setBusy(selected.id);
    setContentUrlMsg(null);
    try {
      const updated = await api.gateways.update(selected.id, { content_url: contentUrl.trim() || null });
      setGateways(gs => gs.map(x => (x.id === updated.id ? updated : x)));
      setSelected(updated);
      setContentUrl(updated.content_url ?? '');
      setContentUrlMsg(t('details.contentUrlSaved'));
    } catch (e) {
      setContentUrlMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function renew(g: Gateway) {
    setBusy(g.id);
    try {
      const r = await api.gateways.renewToken(g.id);
      showToken(g, r.enrollment_token, r.enrollment_expires_at);
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function revoke() {
    if (!revokeTarget) return;
    setBusy(revokeTarget.id);
    try {
      await api.gateways.revoke(revokeTarget.id);
      setRevokeTarget(null);
      if (selected?.id === revokeTarget.id) setSelected(null);
      await load();
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function send(command: GatewayCommandName) {
    if (!selected) return;
    setBusy(selected.id);
    try {
      await api.gateways.sendCommand(selected.id, command, command === 'set_log_level' ? { level: logLevel } : {});
      setCommands(await api.gateways.commands(selected.id));
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function openBundle() {
    try {
      setBundle(await api.gateways.bundlePreview());
      setBundleOpen(true);
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  function downloadBundle() {
    if (!bundle) return;
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `govai-bundle-${bundle.payload.tenant.slug}-${bundle.digest.slice(0, 12)}.govai`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  if (!isOrgAdmin) {
    return <p className="text-mgray text-sm">{t('adminOnly')}</p>;
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
        </div>
        <button onClick={openBundle}
          className="px-4 py-2 text-sm text-teal border border-teal/40 rounded-lg hover:bg-teal/10 transition-colors">
          {t('bundle.preview')}
        </button>
      </div>

      {/* Nowa bramka */}
      <div className="bg-dark/60 border border-blue/30 rounded-xl p-5 space-y-3">
        <div className="font-semibold text-white text-sm">{t('create.title')}</div>
        <div className="grid grid-cols-3 gap-4">
          <div>
            <label className="text-xs text-mgray mb-1 block">{t('create.name')}</label>
            <input className={INPUT} value={form.name} placeholder="prod-aks"
              onChange={e => setForm(f => ({ ...f, name: e.target.value.toLowerCase() }))} />
          </div>
          <div>
            <label className="text-xs text-mgray mb-1 block">{t('create.environment')}</label>
            <input className={INPUT} value={form.environment}
              onChange={e => setForm(f => ({ ...f, environment: e.target.value.toLowerCase() }))} />
          </div>
          <div className="flex items-end">
            <button onClick={create} disabled={creating || form.name.length < 2}
              className="px-4 py-2 bg-teal text-dark text-sm font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-40">
              {creating ? '…' : t('create.submit')}
            </button>
          </div>
        </div>
        <p className="text-xs text-mgray/60">{t('create.hint')}</p>
        {error && <div className="text-sm text-red-300">{error}</div>}
      </div>

      {/* Lista */}
      <div className="bg-navy rounded-lg border border-blue/30 overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-blue/30">
              {(['name', 'status', 'deployment', 'version', 'lastSeen', 'outbox', 'actions'] as const).map(h => (
                <th key={h} className="px-4 py-3 text-left text-xs uppercase tracking-wider text-mgray font-semibold">{t(`columns.${h}`)}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-blue/20">
            {loading && <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray animate-pulse">{t('loading')}</td></tr>}
            {!loading && gateways.length === 0 && <tr><td colSpan={7} className="px-4 py-8 text-center text-mgray/50">{t('empty')}</td></tr>}
            {gateways.map(g => (
              <tr key={g.id} className={`hover:bg-blue/10 transition-colors ${selected?.id === g.id ? 'bg-blue/10' : ''}`}>
                <td className="px-4 py-3">
                  <button onClick={() => select(g)} className="text-white font-medium hover:text-teal text-left">{g.name}</button>
                  <div className="text-xs text-mgray/60">{g.environment}</div>
                </td>
                <td className="px-4 py-3">
                  <span className={`text-xs font-semibold ${STATUS_STYLE[g.status]}`}>{t(`status.${g.status}`).toUpperCase()}</span>
                  {isStale(g) && <div className="text-xs text-orange-400">{t('stale', { minutes: STALE_MINUTES })}</div>}
                  {(g.event_gaps ?? 0) > 0 && <div className="text-xs text-orange-400">{t('gaps', { count: g.event_gaps ?? 0 })}</div>}
                </td>
                <td className="px-4 py-3 text-xs text-mgray">{g.deployment_kind ?? '—'}</td>
                <td className="px-4 py-3 text-xs text-mgray font-mono">
                  {g.gateway_version ?? '—'}
                  {isOutdated(g.gateway_version, minVersion) && <div className="text-xs text-orange-400 font-sans" title={t('outdatedHint')}>{t('outdated')}</div>}
                </td>
                <td className="px-4 py-3 text-xs text-mgray">{g.last_seen_at ? fmt.dateTime(g.last_seen_at) : '—'}</td>
                <td className="px-4 py-3 text-xs text-mgray">{g.outbox_pending ?? '—'}</td>
                <td className="px-4 py-3">
                  <div className="flex gap-2">
                    {g.status === 'pending' && (
                      <button onClick={() => renew(g)} disabled={busy === g.id}
                        className="text-xs text-teal border border-teal/30 px-2 py-1 rounded hover:bg-teal/10">{t('actions.newToken')}</button>
                    )}
                    {g.status !== 'revoked' && (
                      <button onClick={() => setRevokeTarget(g)} disabled={busy === g.id}
                        className="text-xs text-red-400 border border-red-700/50 px-2 py-1 rounded hover:bg-red-900/30">{t('actions.revoke')}</button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Szczegóły i polecenia */}
      {selected && (
        <div className="bg-navy border border-blue/30 rounded-xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-white">{t('details.title', { name: selected.name })}</h3>
            <button onClick={() => select(null)} className="text-xs text-mgray hover:text-white">{tc('close')}</button>
          </div>
          <div className="grid grid-cols-4 gap-4 text-xs">
            <Info label={t('details.enrolledAt')} value={selected.enrolled_at ? fmt.dateTime(selected.enrolled_at) : '—'} />
            <Info label={t('details.bundleVersion')} value={selected.bundle_version ? String(selected.bundle_version) : '—'} />
            <Info label={t('details.lastSeq')} value={selected.last_event_seq != null ? String(selected.last_event_seq) : '—'} />
            <Info label={t('details.gaps')} value={String(selected.event_gaps ?? 0)} />
          </div>
          {selected.status !== 'revoked' && (
            <div className="space-y-1">
              <label className="text-xs text-mgray block">{t('details.contentUrl')}</label>
              <div className="flex gap-2">
                <input className={INPUT} value={contentUrl} placeholder="https://lgw.firma.local:8001"
                  onChange={e => setContentUrl(e.target.value)} />
                <button onClick={saveContentUrl} disabled={busy === selected.id || (contentUrl.trim() || null) === (selected.content_url ?? null)}
                  className="shrink-0 text-xs text-white border border-blue/40 px-3 py-1.5 rounded hover:bg-blue hover:text-onaccent hover:text-onaccent/20 disabled:opacity-40">
                  {t('details.contentUrlSave')}
                </button>
              </div>
              <p className="text-xs text-mgray/60">{t('details.contentUrlHint')}</p>
              {contentUrlMsg && <p className="text-xs text-teal">{contentUrlMsg}</p>}
            </div>
          )}
          {selected.status === 'active' && (
            <div className="space-y-2">
              <div className="text-xs text-mgray uppercase tracking-wider font-semibold">{t('commands.title')}</div>
              <div className="flex flex-wrap gap-2 items-center">
                {COMMANDS.filter(c => c !== 'set_log_level').map(c => (
                  <button key={c} onClick={() => send(c)} disabled={busy === selected.id}
                    className="text-xs text-white border border-blue/40 px-3 py-1.5 rounded hover:bg-blue hover:text-onaccent hover:text-onaccent/20">{t(`commands.names.${c}`)}</button>
                ))}
                <select className="bg-dark border border-blue/30 rounded px-2 py-1.5 text-xs text-white" value={logLevel}
                  onChange={e => setLogLevel(e.target.value)}>
                  {['DEBUG', 'INFO', 'WARNING', 'ERROR'].map(l => <option key={l}>{l}</option>)}
                </select>
                <button onClick={() => send('set_log_level')} disabled={busy === selected.id}
                  className="text-xs text-white border border-blue/40 px-3 py-1.5 rounded hover:bg-blue hover:text-onaccent hover:text-onaccent/20">{t('commands.names.set_log_level')}</button>
              </div>
              <p className="text-xs text-mgray/60">{t('commands.hint')}</p>
            </div>
          )}
          <div>
            <div className="text-xs text-mgray uppercase tracking-wider font-semibold mb-2">{t('commands.history')}</div>
            {commands.length === 0 ? <p className="text-xs text-mgray/50">{t('commands.none')}</p> : (
              <ul className="space-y-1 text-xs">
                {commands.map(c => (
                  <li key={c.id} className="flex gap-3 text-mgray">
                    <span className="w-36 text-white">{t(`commands.names.${c.command}`)}{c.params?.level ? ` (${c.params.level})` : ''}</span>
                    <span className={`w-20 ${c.status === 'acked' ? 'text-green-400' : c.status === 'failed' ? 'text-red-400' : ''}`}>{t(`commands.status.${c.status}`)}</span>
                    <span>{fmt.dateTime(c.created_at)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {/* Pakiet konfiguracji */}
      {bundleOpen && bundle && (
        <div className="bg-navy border border-blue/30 rounded-xl p-5 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-white">{t('bundle.title')}</h3>
            <div className="flex gap-2">
              <button onClick={downloadBundle} className="text-xs text-teal border border-teal/30 px-3 py-1.5 rounded hover:bg-teal/10">{t('bundle.download')}</button>
              <button onClick={() => setBundleOpen(false)} className="text-xs text-mgray hover:text-white">{tc('close')}</button>
            </div>
          </div>
          <div className="grid grid-cols-4 gap-4 text-xs">
            <Info label={t('bundle.digest')} value={bundle.digest.slice(0, 16) + '…'} mono />
            <Info label={t('bundle.keyId')} value={bundle.key_id} mono />
            <Info label={t('bundle.issuedAt')} value={fmt.dateTime(bundle.issued_at)} />
            <Info label={t('bundle.maxStale')} value={t('bundle.days', { count: bundle.payload.max_stale_days })} />
          </div>
          <p className="text-xs text-mgray">
            {t('bundle.contents', { agents: bundle.payload.agents.length, policies: bundle.payload.policies.length,
              keys: bundle.payload.api_keys.length, providers: bundle.payload.providers.length })}
          </p>
          <p className="text-xs text-mgray/60">{t('bundle.hint')}</p>
        </div>
      )}

      {secret && (
        <SecretModal title={secret.title} label={secret.label} secret={secret.value}
          description={secret.description} onClose={() => setSecret(null)} />
      )}
      {revokeTarget && (
        <ConfirmModal title={t('revoke.title')} message={t('revoke.message', { name: revokeTarget.name })}
          confirmLabel={t('actions.revoke')} danger busy={busy === revokeTarget.id}
          onConfirm={revoke} onCancel={() => setRevokeTarget(null)} />
      )}
    </div>
  );
}

function Info({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div>
      <div className="text-mgray/60">{label}</div>
      <div className={`text-white ${mono ? 'font-mono' : ''}`}>{value}</div>
    </div>
  );
}
