'use client';

// Dostęp agenta (051; Ricardo CTO-04 „least privilege and approval history”): efektywne uprawnienia w jednym miejscu,
// ustalenia najmniejszych uprawnień, poświadczenia (klucze API z rotacją/zawieszeniem/unieważnieniem, certyfikaty
// i tożsamości obciążeń — rejestr do etapu 3d), wnioski o rozszerzenie dostępu z akceptacją drugiej osoby,
// aktywność per poświadczenie i historia dostępu. Sekret klucza widać tylko raz — przy rotacji.

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, AccessCredential, AccessFinding, AccessHistoryItem, AccessActivity, AgentAccess } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN = 'px-3 py-1.5 rounded text-sm font-semibold bg-teal text-onaccent hover:bg-teal/90 disabled:opacity-50';
const BTN_SM = 'px-2 py-1 rounded text-xs border border-blue/40 text-mgray hover:text-white disabled:opacity-50';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1 text-sm text-white';

const SEV: Record<string, string> = { critical: 'text-red-300', major: 'text-orange-300', minor: 'text-mgray' };
const STATUS: Record<string, string> = {
  active: 'text-green-400', rotating: 'text-orange-300', pending: 'text-orange-300', suspended: 'text-orange-300',
  rotated: 'text-mgray', expired: 'text-mgray', revoked: 'text-red-300', rejected: 'text-red-300',
};

export default function AgentAccessPanel({ agentId }: { agentId: string }) {
  const t = useTranslations('access');
  const fmt = useFormat();
  const [data, setData] = useState<AgentAccess | null>(null);
  const [history, setHistory] = useState<AccessHistoryItem[]>([]);
  const [activity, setActivity] = useState<AccessActivity[]>([]);
  const [secret, setSecret] = useState<{ prefix: string; key: string } | null>(null);
  const [cred, setCred] = useState({ kind: 'workload_identity', name: '', issuer: '', subject: '', audience: '', cert_thumbprint: '' });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try {
      const [a, h, act] = await Promise.all([api.access.get(agentId), api.access.history(agentId), api.access.activity(agentId)]);
      setData(a); setHistory(h); setActivity(act); setError('');
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }, [agentId]);
  useEffect(() => { void load(); }, [load]);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true); setError('');
    try { await fn(); await load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  if (error && !data) return <div className="text-red-400 text-sm">{error}</div>;
  if (!data) return <div className="text-mgray animate-pulse text-sm">{t('loading')}</div>;

  const keyActions = (c: AccessCredential) => c.type !== 'api_key' ? (
    c.status !== 'revoked' && <button className={BTN_SM} disabled={busy} onClick={() => run(() => api.access.revokeCredential(agentId, c.id))}>{t('actions.revoke')}</button>
  ) : (
    <span className="flex gap-1.5">
      {c.status === 'active' && <button className={BTN_SM} disabled={busy}
        onClick={() => run(async () => { const r = await api.access.rotate(c.id); setSecret({ prefix: r.key_prefix, key: r.key }); })}>{t('actions.rotate')}</button>}
      {c.status === 'active' && <button className={BTN_SM} disabled={busy} onClick={() => run(() => api.access.suspend(c.id))}>{t('actions.suspend')}</button>}
      {c.status === 'suspended' && <button className={BTN_SM} disabled={busy} onClick={() => run(() => api.access.reactivate(c.id))}>{t('actions.reactivate')}</button>}
      {['active', 'rotating', 'suspended', 'pending'].includes(c.status) &&
        <button className={`${BTN_SM} hover:text-red-300`} disabled={busy} onClick={() => run(() => api.access.revokeKey(c.id))}>{t('actions.revoke')}</button>}
    </span>
  );

  const finding = (f: AccessFinding, i: number) => (
    <li key={i} className="px-4 py-2 text-sm flex flex-wrap items-center gap-3">
      <span className={`text-xs font-semibold uppercase ${SEV[f.severity]}`}>{t(`severity.${f.severity}`)}</span>
      <span className="text-white">{t(`findings.${f.code}`, { key: String(f.params.key ?? ''), model: String(f.params.model ?? ''), count: Number(f.params.count ?? 0), days: Number(f.params.days ?? 0) })}</span>
      <span className="text-xs text-mgray ml-auto">{t(`suggest.${f.action}`)}</span>
    </li>
  );

  return (
    <div className="space-y-6">
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {secret && (
        <div className="bg-orange-900/30 border border-orange-500/40 rounded-lg p-4 text-sm">
          <div className="text-white font-semibold mb-1">{t('newKeyTitle', { prefix: secret.prefix })}</div>
          <div className="text-mgray text-xs mb-2">{t('newKeyHint')}</div>
          <code className="block bg-dark rounded px-3 py-2 text-teal break-all">{secret.key}</code>
          <button className={`${BTN_SM} mt-2`} onClick={() => setSecret(null)}>{t('actions.hide')}</button>
        </div>
      )}

      {/* Uprawnienia efektywne */}
      <div className={`${PANEL} p-4`}>
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h2 className="text-sm font-semibold text-white">{t('effective.title')}</h2>
          <span className="text-xs text-mgray">{data.requires_approval ? t('effective.approvalRequired') : t('effective.approvalNotRequired')}</span>
        </div>
        <dl className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-2 text-sm">
          <dt className="text-mgray">{t('effective.stage')}</dt><dd className="text-white">{data.agent.lifecycle_stage ? t(`stages.${data.agent.lifecycle_stage}`) : '—'}{data.agent.system_name ? ` · ${data.agent.system_name}` : ''}</dd>
          <dt className="text-mgray">{t('effective.owner')}</dt><dd className="text-white">{data.agent.owner_name ?? data.agent.technical_contact_email ?? '—'}</dd>
          <dt className="text-mgray">{t('effective.models')}</dt><dd className="text-white">{data.models.allowed.join(', ') || '—'}{data.models.default ? ` (${t('effective.default')}: ${data.models.default})` : ''}</dd>
          <dt className="text-mgray">{t('effective.providers')}</dt><dd className="text-white">{data.providers.map(p => `${p.name} (${t(`sensitivity.${p.max_data_sensitivity}`)})`).join(', ') || '—'}</dd>
          <dt className="text-mgray">{t('effective.maxSensitivity')}</dt><dd className="text-white">{data.data.max_sensitivity ? t(`sensitivity.${data.data.max_sensitivity}`) : '—'}</dd>
          <dt className="text-mgray">{t('effective.pii')}</dt><dd className="text-white">{data.data.pii_mode ?? '—'}{data.data.pii_profile ? ` · ${t('effective.piiProfile')}` : ''}{data.data.requires_oversight ? ` · ${t('effective.oversight')}` : ''}</dd>
          <dt className="text-mgray">{t('effective.tools')}</dt><dd className="text-white">{t('effective.toolsValue', { mode: data.tools.mode, total: data.tools.total, we: data.tools.write_execute })}</dd>
          <dt className="text-mgray">{t('effective.budget')}</dt><dd className="text-white">{data.budget.monthly_eur != null ? `${data.budget.monthly_eur} € · ${data.budget.enforcement ?? ''}` : '—'}</dd>
          <dt className="text-mgray">{t('effective.featureRules')}</dt><dd className="text-white">{data.feature_rules}</dd>
        </dl>
      </div>

      {/* Ustalenia najmniejszych uprawnień */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('findingsTitle')}</h2></div>
        {data.findings.length === 0 ? <div className="p-4 text-sm text-green-400">{t('noFindings')}</div> :
          <ul className="divide-y divide-blue/10">{data.findings.map(finding)}</ul>}
      </div>

      {/* Wnioski oczekujące */}
      {data.pending_requests.length > 0 && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('pendingTitle')}</h2></div>
          <ul className="divide-y divide-blue/10">
            {data.pending_requests.map(r => (
              <li key={r.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className="text-white">{t(`requestKinds.${r.kind}`)}</span>
                <span className="text-xs text-mgray">{r.requested_by_name} · {fmt.dateTime(r.created_at)}</span>
                <span className="ml-auto flex gap-1.5">
                  <button className={BTN_SM} disabled={busy} onClick={() => run(() => api.access.approve(r.id))}>{t('actions.approve')}</button>
                  <button className={BTN_SM} disabled={busy} onClick={() => run(() => api.access.reject(r.id))}>{t('actions.reject')}</button>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Poświadczenia */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20">
          <h2 className="text-sm font-semibold text-white">{t('credentialsTitle')}</h2>
          <p className="text-xs text-mgray mt-0.5">{t('credentialsHint')}</p>
        </div>
        <ul className="divide-y divide-blue/10">
          {data.credentials.map(c => (
            <li key={c.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
              <span className="text-xs uppercase text-mgray w-28">{t(`types.${c.type}`)}</span>
              <span className="text-white">{c.name}{c.prefix ? <code className="ml-2 text-xs text-mgray">{c.prefix}…</code> : null}</span>
              <span className={`text-xs ${STATUS[c.status] ?? 'text-mgray'}`}>{t(`status.${c.status}`)}</span>
              {c.direct === false && <span className="text-xs text-mgray">{t('viaRule', { agent: c.agent_name ?? '' })}</span>}
              {c.environment && <span className="text-xs text-mgray">{c.environment}</span>}
              <span className="text-xs text-mgray">{t('lastUsed')}: {c.last_used_at ? fmt.dateTime(c.last_used_at) : '—'}</span>
              {c.type !== 'api_key' && <span className="text-xs text-mgray">{t('notVerified')}</span>}
              <span className="ml-auto">{keyActions(c)}</span>
            </li>
          ))}
          {data.credentials.length === 0 && <li className="px-4 py-3 text-sm text-mgray">{t('none')}</li>}
        </ul>
        <div className="p-4 border-t border-blue/20 flex flex-wrap items-end gap-2 text-sm">
          <select className={INPUT} value={cred.kind} onChange={e => setCred({ ...cred, kind: e.target.value })}>
            <option value="workload_identity">{t('types.workload_identity')}</option>
            <option value="client_certificate">{t('types.client_certificate')}</option>
          </select>
          <input className={INPUT} placeholder={t('form.name')} value={cred.name} onChange={e => setCred({ ...cred, name: e.target.value })} />
          {cred.kind === 'workload_identity' ? (<>
            <input className={INPUT} placeholder="issuer" value={cred.issuer} onChange={e => setCred({ ...cred, issuer: e.target.value })} />
            <input className={INPUT} placeholder="subject" value={cred.subject} onChange={e => setCred({ ...cred, subject: e.target.value })} />
            <input className={INPUT} placeholder="audience" value={cred.audience} onChange={e => setCred({ ...cred, audience: e.target.value })} />
          </>) : (
            <input className={`${INPUT} w-96`} placeholder={t('form.thumbprint')} value={cred.cert_thumbprint} onChange={e => setCred({ ...cred, cert_thumbprint: e.target.value })} />
          )}
          <button className={BTN} disabled={busy || !cred.name}
            onClick={() => run(async () => {
              await api.access.addCredential(agentId, cred.kind === 'workload_identity'
                ? { kind: 'workload_identity', name: cred.name, issuer: cred.issuer, subject: cred.subject, audience: cred.audience || undefined }
                : { kind: 'client_certificate', name: cred.name, cert_thumbprint: cred.cert_thumbprint });
              setCred({ kind: cred.kind, name: '', issuer: '', subject: '', audience: '', cert_thumbprint: '' });
            })}>{t('actions.addCredential')}</button>
        </div>
      </div>

      {/* Aktywność per poświadczenie */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('activityTitle')}</h2></div>
        {activity.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('cols.credential')}</th><th className="text-left px-4 py-2">{t('cols.gateway')}</th>
              <th className="text-right px-4 py-2">{t('cols.calls')}</th><th className="text-right px-4 py-2">{t('cols.blocked')}</th>
              <th className="text-right px-4 py-2">{t('cols.last')}</th></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {activity.map((a, i) => (
                <tr key={i}>
                  <td className="px-4 py-2 text-white">{a.key_name ?? (a.api_key_id ? `${a.prefix ?? ''}…` : t('jwt'))}</td>
                  <td className="px-4 py-2 text-mgray">{a.gateway ?? t('hosted')}</td>
                  <td className="px-4 py-2 text-right text-white">{a.calls}</td>
                  <td className="px-4 py-2 text-right text-mgray">{a.blocked}</td>
                  <td className="px-4 py-2 text-right text-mgray">{a.last_at ? fmt.dateTime(a.last_at) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Historia dostępu */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('historyTitle')}</h2></div>
        {history.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {history.map((h, i) => (
              <li key={i} className="px-4 py-2 text-sm flex flex-wrap items-center gap-3">
                <span className="text-xs text-mgray w-36">{fmt.dateTime(h.at)}</span>
                <span className="text-white">{t.has(`events.${h.kind}`) ? t(`events.${h.kind}`) : h.kind}</span>
                <span className="text-xs text-mgray">{t(`sources.${h.source}`)}</span>
                {h.actor_name && <span className="text-xs text-mgray ml-auto">{h.actor_name}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
