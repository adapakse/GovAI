'use client';

// Logowanie jednokrotne organizacji (048, uprawnienie sso.manage): dostawca OIDC (preset Entra ID), domeny e-mail
// kierujące logowanie do dostawcy (weryfikacja rekordem TXT), wymuszenie SSO z kontami awaryjnymi, zakładanie kont
// przy pierwszym logowaniu i dziennik logowań. Sekret klienta jest tylko zapisywany — API go nie zwraca.

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, type AuthEvent, type OrgUser, type SsoConfigInput, type SsoSettings } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30 p-5';
const INPUT = 'w-full px-3 py-2 rounded-lg bg-dark border border-blue/40 text-white text-sm focus:outline-none focus:border-teal';
const LABEL = 'block text-xs text-mgray/80 mb-1';
const BTN = 'px-4 py-2 rounded-lg bg-blue hover:bg-teal text-onaccent text-sm font-semibold disabled:opacity-50';
const BTN_GHOST = 'px-3 py-1.5 rounded-lg border border-blue/40 text-mgray hover:text-white text-xs disabled:opacity-50';
const ROLE_SUGGESTIONS = ['associate', 'reviewer', 'compliance_officer', 'it_admin', 'business_owner', 'compliance', 'cro', 'cto', 'reviewer_bank'];

const EMPTY: SsoConfigInput = {
  provider_kind: 'entra', display_name: 'Microsoft Entra ID', entra_tenant_id: '', issuer: '', client_id: '',
  client_secret: null, scopes: 'openid email profile', email_claim: 'email', name_claim: 'name', groups_claim: null,
  group_role_map: {}, default_role: 'associate', enabled: false, enforce: false, jit_provisioning: false,
};

export default function SsoPage() {
  const t = useTranslations('admin.sso');
  const fmt = useFormat();
  const [data, setData] = useState<SsoSettings | null>(null);
  const [form, setForm] = useState<SsoConfigInput>(EMPTY);
  const [secret, setSecret] = useState('');
  const [domain, setDomain] = useState('');
  const [users, setUsers] = useState<OrgUser[]>([]);
  const [events, setEvents] = useState<AuthEvent[]>([]);
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  function load(d: SsoSettings) {
    setData(d);
    if (d.config) {
      const c = d.config;
      setForm({ provider_kind: c.provider_kind, display_name: c.display_name, entra_tenant_id: c.entra_tenant_id ?? '',
        issuer: c.issuer, client_id: c.client_id, client_secret: null, scopes: c.scopes, email_claim: c.email_claim,
        name_claim: c.name_claim, groups_claim: c.groups_claim, group_role_map: c.group_role_map ?? {},
        default_role: c.default_role, enabled: c.enabled, enforce: c.enforce, jit_provisioning: c.jit_provisioning });
    }
  }

  useEffect(() => {
    api.sso.get().then(load).catch(e => setError(e instanceof Error ? e.message : String(e)));
    api.users.list().then(setUsers).catch(() => setUsers([]));
    api.sso.events(50).then(setEvents).catch(() => setEvents([]));
  }, []);

  async function run(fn: () => Promise<void>) {
    setError(''); setMsg(''); setBusy(true);
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  const save = () => run(async () => {
    const body: SsoConfigInput = { ...form, client_secret: secret ? secret : null,
      entra_tenant_id: form.provider_kind === 'entra' ? form.entra_tenant_id : null,
      issuer: form.provider_kind === 'oidc' ? form.issuer : null };
    load(await api.sso.save(body));
    setSecret('');
    setMsg(t('saved'));
  });

  const test = () => run(async () => {
    const r = await api.sso.test();
    setMsg(r.ok ? t('testOk', { keys: r.keys ?? 0 }) : t('testFailed', { error: r.error ?? '' }));
    load(await api.sso.get());
  });

  const set = <K extends keyof SsoConfigInput>(k: K, v: SsoConfigInput[K]) => setForm(f => ({ ...f, [k]: v }));
  const exemptIds = new Set((data?.exempt_users ?? []).map(u => u.id));

  if (!data) return <div className="text-mgray animate-pulse">{error || t('loading')}</div>;

  return (
    <div className="space-y-6 max-w-4xl">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
      </div>
      {error && <div className="text-sm text-red-300">{error}</div>}
      {msg && <div className="text-sm text-green-300">{msg}</div>}

      {/* Dostawca */}
      <div className={PANEL}>
        <h2 className="text-white font-semibold mb-4">{t('provider')}</h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className={LABEL}>{t('kind')}</label>
            <select className={INPUT} value={form.provider_kind} onChange={e => set('provider_kind', e.target.value as SsoConfigInput['provider_kind'])}>
              <option value="entra">Microsoft Entra ID</option>
              <option value="oidc">{t('kindOidc')}</option>
            </select>
          </div>
          <div>
            <label className={LABEL}>{t('displayName')}</label>
            <input className={INPUT} value={form.display_name} onChange={e => set('display_name', e.target.value)} />
          </div>
          {form.provider_kind === 'entra' ? (
            <div>
              <label className={LABEL}>{t('entraTenant')}</label>
              <input className={INPUT} value={form.entra_tenant_id ?? ''} placeholder="00000000-0000-0000-0000-000000000000"
                onChange={e => set('entra_tenant_id', e.target.value)} />
            </div>
          ) : (
            <div>
              <label className={LABEL}>{t('issuer')}</label>
              <input className={INPUT} value={form.issuer ?? ''} placeholder="https://accounts.google.com"
                onChange={e => set('issuer', e.target.value)} />
            </div>
          )}
          <div>
            <label className={LABEL}>{t('clientId')}</label>
            <input className={INPUT} value={form.client_id} onChange={e => set('client_id', e.target.value)} />
          </div>
          <div>
            <label className={LABEL}>{t('clientSecret')}</label>
            <input className={INPUT} type="password" autoComplete="new-password" value={secret} onChange={e => setSecret(e.target.value)}
              placeholder={data.config?.has_client_secret ? t('secretKept') : ''} />
          </div>
          <div>
            <label className={LABEL}>{t('scopes')}</label>
            <input className={INPUT} value={form.scopes ?? ''} onChange={e => set('scopes', e.target.value)} />
          </div>
          <div>
            <label className={LABEL}>{t('defaultRole')}</label>
            <input className={INPUT} list="sso-roles" value={form.default_role} onChange={e => set('default_role', e.target.value)} />
            <datalist id="sso-roles">{ROLE_SUGGESTIONS.map(r => <option key={r} value={r} />)}</datalist>
          </div>
          <div>
            <label className={LABEL}>{t('groupsClaim')}</label>
            <input className={INPUT} value={form.groups_claim ?? ''} placeholder="groups" onChange={e => set('groups_claim', e.target.value || null)} />
          </div>
        </div>
        <div className="mt-4">
          <label className={LABEL}>{t('redirectUri')}</label>
          <code className="block text-sm text-white bg-dark/60 rounded px-3 py-2 break-all">{data.redirect_uri ?? t('redirectMissing')}</code>
        </div>
        <div className="mt-4 space-y-2 text-sm text-mgray">
          <label className="flex items-center gap-2"><input type="checkbox" checked={form.enabled} onChange={e => set('enabled', e.target.checked)} />{t('enabled')}</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={form.jit_provisioning} onChange={e => set('jit_provisioning', e.target.checked)} />{t('jit')}</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={form.enforce} onChange={e => set('enforce', e.target.checked)} />{t('enforce')}</label>
          <p className="text-xs text-mgray/70 pl-6">{t('enforceHint')}</p>
        </div>
        <div className="flex flex-wrap gap-2 mt-5">
          <button className={BTN} disabled={busy || !form.client_id} onClick={save}>{t('save')}</button>
          {data.config && <button className={BTN_GHOST} disabled={busy} onClick={test}>{t('test')}</button>}
          {data.config?.last_test_at && (
            <span className={`text-xs self-center ${data.config.last_test_ok ? 'text-green-300' : 'text-red-300'}`}>
              {t('lastTest', { when: fmt.dateTime(data.config.last_test_at) })}
            </span>
          )}
        </div>
      </div>

      {/* Domeny */}
      <div className={PANEL}>
        <h2 className="text-white font-semibold">{t('domains')}</h2>
        <p className="text-xs text-mgray mt-1">{t('domainsHint')}</p>
        <div className="mt-4 space-y-3">
          {data.domains.map(d => (
            <div key={d.id} className="rounded border border-blue/20 p-3 text-sm">
              <div className="flex items-center justify-between gap-3">
                <span className="text-white font-medium">{d.domain}</span>
                <span className={`text-xs ${d.verified ? 'text-green-300' : 'text-orange-300'}`}>{d.verified ? t('verified') : t('unverified')}</span>
              </div>
              {!d.verified && (
                <div className="mt-2 text-xs text-mgray space-y-1">
                  <div>{t('txtInstruction')}</div>
                  <div><span className="text-mgray/70">{t('txtName')}:</span> <code className="text-white">{d.txt_name}</code></div>
                  <div><span className="text-mgray/70">{t('txtValue')}:</span> <code className="text-white break-all">{d.txt_value}</code></div>
                </div>
              )}
              <div className="flex gap-2 mt-2">
                {!d.verified && (
                  <button className={BTN_GHOST} disabled={busy} onClick={() => run(async () => {
                    const r = await api.sso.verifyDomain(d.id);
                    setMsg(r.verified ? t('verifyOk') : t('verifyMissing'));
                    load(await api.sso.get());
                  })}>{t('verify')}</button>
                )}
                <button className={BTN_GHOST} disabled={busy} onClick={() => run(async () => {
                  await api.sso.removeDomain(d.id);
                  load(await api.sso.get());
                })}>{t('remove')}</button>
              </div>
            </div>
          ))}
        </div>
        <div className="flex gap-2 mt-4">
          <input className={`${INPUT} max-w-xs`} value={domain} placeholder="firma.pl" onChange={e => setDomain(e.target.value)} />
          <button className={BTN} disabled={busy || !domain.trim()} onClick={() => run(async () => {
            await api.sso.addDomain(domain.trim());
            setDomain('');
            load(await api.sso.get());
          })}>{t('addDomain')}</button>
        </div>
      </div>

      {/* Konta awaryjne */}
      <div className={PANEL}>
        <h2 className="text-white font-semibold">{t('exempt')}</h2>
        <p className="text-xs text-mgray mt-1">{t('exemptHint')}</p>
        <table className="w-full text-sm mt-3">
          <tbody>
            {users.filter(u => u.status === 'active').map(u => (
              <tr key={u.id} className="border-t border-blue/15">
                <td className="py-2 pr-3"><div className="text-white">{u.full_name}</div><div className="text-xs text-mgray/60">{u.email}</div></td>
                <td className="py-2 text-right">
                  <label className="inline-flex items-center gap-2 text-xs text-mgray">
                    <input type="checkbox" checked={exemptIds.has(u.id)} disabled={busy}
                      onChange={e => run(async () => { await api.sso.setExempt(u.id, e.target.checked); load(await api.sso.get()); })} />
                    {t('exemptToggle')}
                  </label>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Dziennik logowań */}
      <div className={PANEL}>
        <h2 className="text-white font-semibold mb-3">{t('events')}</h2>
        {events.length === 0 ? <p className="text-sm text-mgray">{t('noEvents')}</p> : (
          <table className="w-full text-xs">
            <tbody>
              {events.map(e => (
                <tr key={e.id} className="border-t border-blue/15">
                  <td className="py-1.5 pr-3 text-mgray/70">{fmt.dateTime(e.created_at)}</td>
                  <td className="py-1.5 pr-3 text-white">{e.email ?? '—'}</td>
                  <td className="py-1.5 pr-3 text-mgray">{t(`methods.${e.method}`)}</td>
                  <td className={`py-1.5 pr-3 ${e.result === 'ok' ? 'text-green-300' : 'text-red-300'}`}>{e.result === 'ok' ? t('resultOk') : t('resultFailed')}</td>
                  <td className="py-1.5 text-mgray/70">{e.reason ?? ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
