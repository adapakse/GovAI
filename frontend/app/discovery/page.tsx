'use client';

// Odkrywanie systemów AI (052, etap 3c; CTO-01): zasoby AI z subskrypcji Azure klienta, skanowane przez jego bramkę
// lokalną jego tożsamością (do GOVai tylko metadane). Pokrycie względem odkrytych zasobów i znanych systemów —
// z zastrzeżeniem, że odkrywanie nie dowodzi kompletności inwentarza.

import Link from 'next/link';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, AiSystem, DiscoveredResource, DiscoveryCoverage, DiscoveryOverview } from '@/lib/api';
import KpiCard from '@/components/KpiCard';
import { useAuth } from '@/components/AuthProvider';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN = 'px-3 py-1.5 rounded border border-blue/40 text-sm text-teal hover:bg-blue/10 disabled:opacity-50';
const BTN_SM = 'px-2 py-1 rounded text-xs border border-blue/40 text-mgray hover:text-white disabled:opacity-50';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1 text-sm text-white';
const COV_CLASS: Record<DiscoveryCoverage, string> = {
  unmanaged: 'text-orange-300', known: 'text-mgray', monitored: 'text-teal', controlled: 'text-green-400',
};
const COVERAGES: DiscoveryCoverage[] = ['unmanaged', 'known', 'monitored', 'controlled'];
const KNOWN_ERRORS = ['forbidden', 'credential_unavailable'];
const typeKey = (t: string) => t.replace(/[./]/g, '_');

export default function DiscoveryPage() {
  const t = useTranslations('discovery');
  const fmt = useFormat();
  const { user } = useAuth();
  const perms = new Set(user?.permissions ?? []);
  const [data, setData] = useState<DiscoveryOverview | null>(null);
  const [systems, setSystems] = useState<AiSystem[]>([]);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [fCoverage, setFCoverage] = useState<string>('');
  const [fType, setFType] = useState<string>('');
  const [fStatus, setFStatus] = useState<string>('');
  const [linkTo, setLinkTo] = useState('');
  const [ignoreNote, setIgnoreNote] = useState('');

  const load = useCallback(() => api.discovery.overview().then(d => { setData(d); setError(''); })
    .catch(e => setError(e instanceof Error ? e.message : String(e))), []);
  useEffect(() => { void load(); api.aiSystems.list().then(setSystems).catch(() => setSystems([])); }, [load]);

  const types = useMemo(() => Array.from(new Set((data?.resources ?? []).map(r => r.resource_type))).sort(), [data]);
  const rows = useMemo(() => (data?.resources ?? []).filter(r =>
    (!fCoverage || r.coverage === fCoverage) && (!fType || r.resource_type === fType) && (!fStatus || r.status === fStatus)), [data, fCoverage, fType, fStatus]);

  async function act(fn: () => Promise<unknown>, okMsg?: string) {
    setBusy(true); setError(''); setInfo('');
    try { await fn(); if (okMsg) setInfo(okMsg); setLinkTo(''); setIgnoreNote(''); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  if (error && !data) return <div className="text-red-400 text-sm">{error}</div>;
  if (!data) return <div className="text-mgray animate-pulse">{t('loading')}</div>;
  const s = data.summary;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
        </div>
        {perms.has('gateways.manage') && (
          <button className={BTN} disabled={busy || !data.can_scan} title={data.can_scan ? '' : t('scanUnavailable')}
            onClick={() => act(() => api.discovery.scan(), t('scanRequested'))}>{t('scanNow')}</button>
        )}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {info && <div className="text-green-400 text-sm">{info}</div>}

      <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
        <KpiCard label={t('kpi.resources')} value={s.resources} sub={t('kpi.systemsWithout', { n: s.systems_without_resource })} />
        {COVERAGES.map(c => (
          <KpiCard key={c} label={t(`coverage.${c}`)} value={s.coverage[c]}
            accent={c === 'unmanaged' ? (s.coverage[c] ? 'orange' : 'green') : c === 'known' ? 'teal' : 'green'} />
        ))}
      </div>
      <p className="text-xs text-mgray">{t('disclaimer')}</p>

      {!data.can_scan && (
        <div className={`${PANEL} p-4 text-sm text-mgray`}>
          <div className="text-white font-semibold mb-1">{t('setup.title')}</div>
          <p>{t('setup.body')}</p>
        </div>
      )}

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20 flex flex-wrap items-center gap-3">
          <h2 className="text-sm font-semibold text-white mr-auto">{t('resourcesTitle')}</h2>
          <select className={INPUT} value={fCoverage} onChange={e => setFCoverage(e.target.value)}>
            <option value="">{t('filters.allCoverage')}</option>
            {COVERAGES.map(c => <option key={c} value={c}>{t(`coverage.${c}`)}</option>)}
          </select>
          <select className={INPUT} value={fType} onChange={e => setFType(e.target.value)}>
            <option value="">{t('filters.allTypes')}</option>
            {types.map(x => <option key={x} value={x}>{t(`types.${typeKey(x)}`)}</option>)}
          </select>
          <select className={INPUT} value={fStatus} onChange={e => setFStatus(e.target.value)}>
            <option value="">{t('filters.allStatus')}</option>
            {(['new', 'linked', 'ignored', 'gone'] as const).map(x => <option key={x} value={x}>{t(`status.${x}`)}</option>)}
          </select>
        </div>
        {rows.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noResources')}</div> : (
          <ul className="divide-y divide-blue/10">
            {rows.map(r => <ResourceRow key={r.id} r={r} open={open === r.id} onToggle={() => setOpen(open === r.id ? null : r.id)}
              busy={busy} perms={perms} systems={systems} linkTo={linkTo} setLinkTo={setLinkTo}
              ignoreNote={ignoreNote} setIgnoreNote={setIgnoreNote} act={act} />)}
          </ul>
        )}
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('runsTitle')}</h2></div>
        {data.runs.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noRuns')}</div> : (
          <ul className="divide-y divide-blue/10">
            {data.runs.map(r => (
              <li key={r.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className={r.status === 'completed' ? 'text-green-400' : r.status === 'failed' ? 'text-red-300' : 'text-orange-300'}>{t(`runStatus.${r.status}`)}</span>
                <span className="text-white">{r.gateway_name ?? '—'}</span>
                <span className="text-xs text-mgray">{t('runSummary', { total: r.resources_total, added: r.new_resources, gone: r.gone_resources, scopes: r.scanned_scopes.length, of: r.scopes.length })}</span>
                {r.errors.length > 0 && <span className="text-xs text-red-300">{r.errors.map(e => `${e.scope}: ${KNOWN_ERRORS.includes(e.code) ? t(`errorCodes.${e.code}`) : e.code}`).join('; ')}</span>}
                <span className="ml-auto text-xs text-mgray">{fmt.dateTime(r.received_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('gatewaysTitle')}</h2></div>
        {data.gateways.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noGateways')}</div> : (
          <ul className="divide-y divide-blue/10">
            {data.gateways.map(g => (
              <li key={g.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className="text-white">{g.name}</span>
                <span className="text-xs text-mgray font-mono">{g.gateway_version ?? '—'}</span>
                <span className={`text-xs ${g.can_scan ? 'text-green-400' : 'text-mgray'}`}>
                  {!g.version_ok ? t('gw.outdated') : g.discovery_enabled ? t('gw.enabled', { scopes: g.discovery_scopes }) : t('gw.disabled')}
                </span>
                {g.discovery_last_run && <span className="ml-auto text-xs text-mgray">{t('gw.lastRun', { at: fmt.dateTime(g.discovery_last_run) })}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function ResourceRow({ r, open, onToggle, busy, perms, systems, linkTo, setLinkTo, ignoreNote, setIgnoreNote, act }: {
  r: DiscoveredResource; open: boolean; onToggle: () => void; busy: boolean; perms: Set<string>; systems: AiSystem[];
  linkTo: string; setLinkTo: (v: string) => void; ignoreNote: string; setIgnoreNote: (v: string) => void;
  act: (fn: () => Promise<unknown>, okMsg?: string) => Promise<void>;
}) {
  const t = useTranslations('discovery');
  const fmt = useFormat();
  const canProvider = r.resource_type === 'microsoft.cognitiveservices/accounts' && ['openai', 'aiservices'].includes((r.kind ?? '').toLowerCase()) && !!r.endpoint && !r.provider_id;
  return (
    <li className="px-4 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-3">
        <button onClick={onToggle} className="text-white hover:text-teal text-left">{r.name}</button>
        <span className="text-xs text-mgray">{t(`types.${typeKey(r.resource_type)}`)}{r.kind ? ` · ${r.kind}` : ''} · {r.location ?? '—'}</span>
        {r.security_finding && <span className="text-xs text-red-300">{t('securityFinding')}</span>}
        <span className="text-xs text-mgray">{t(`status.${r.status}`)}</span>
        {r.ai_system_name && <Link href={`/systems/${r.ai_system_id}`} className="text-xs text-teal hover:underline">{r.ai_system_name}</Link>}
        {r.provider_name && <span className="text-xs text-teal">{r.provider_name}</span>}
        <span className={`ml-auto text-xs font-semibold ${COV_CLASS[r.coverage]}`}>{t(`coverage.${r.coverage}`)}</span>
      </div>
      {open && (
        <div className="mt-3 grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs">
          <dl className="grid grid-cols-[10rem_1fr] gap-y-1">
            <dt className="text-mgray">{t('detail.resourceId')}</dt><dd className="text-white font-mono break-all">{r.resource_id}</dd>
            <dt className="text-mgray">{t('detail.subscription')}</dt><dd className="text-white font-mono">{r.subscription_id ?? '—'} / {r.resource_group ?? '—'}</dd>
            <dt className="text-mgray">{t('detail.endpoint')}</dt><dd className="text-white break-all">{r.endpoint ?? '—'}</dd>
            <dt className="text-mgray">{t('detail.network')}</dt><dd className="text-white">{t('detail.networkValue', { access: r.public_network_access ?? '—', private: r.private_endpoints })}</dd>
            <dt className="text-mgray">{t('detail.localAuth')}</dt><dd className="text-white">{r.local_auth_enabled === null ? '—' : r.local_auth_enabled ? t('detail.yes') : t('detail.no')}</dd>
            <dt className="text-mgray">{t('detail.seen')}</dt><dd className="text-white">{fmt.dateTime(r.first_seen_at)} → {fmt.dateTime(r.last_seen_at)}</dd>
            {r.matched_provider && (<><dt className="text-mgray">{t('detail.matched')}</dt><dd className="text-white">{r.matched_provider.name}{r.matched_provider.traffic ? ` · ${t('detail.traffic')}` : ''}</dd></>)}
            {r.note && (<><dt className="text-mgray">{t('detail.note')}</dt><dd className="text-white">{r.note}{r.decided_by_name ? ` — ${r.decided_by_name}` : ''}</dd></>)}
            {Object.keys(r.tags).length > 0 && (<><dt className="text-mgray">{t('detail.tags')}</dt><dd className="text-white">{Object.entries(r.tags).map(([k, v]) => `${k}=${v}`).join(', ')}</dd></>)}
          </dl>
          <div className="space-y-3">
            <div>
              <div className="text-mgray mb-1">{t('detail.deployments')}</div>
              {r.deployments.length === 0 ? <div className="text-mgray">—</div> : (
                <ul className="space-y-0.5">{r.deployments.map(d => (
                  <li key={d.name} className="text-white">{d.name}: {d.model ?? '—'} {d.version ?? ''} {d.sku ? `· ${d.sku}` : ''}{d.capacity ? ` (${d.capacity})` : ''}</li>
                ))}</ul>
              )}
            </div>
            {r.status !== 'gone' && (
              <div className="space-y-2">
                {perms.has('agents.registry_edit') && (
                  <div className="flex flex-wrap items-center gap-2">
                    <select className={INPUT} value={linkTo} onChange={e => setLinkTo(e.target.value)}>
                      <option value="">{t('actions.pickSystem')}</option>
                      {systems.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
                    </select>
                    <button className={BTN_SM} disabled={busy || !linkTo} onClick={() => act(() => api.discovery.link(r.id, { ai_system_id: linkTo }))}>{t('actions.link')}</button>
                  </div>
                )}
                <div className="flex flex-wrap gap-2">
                  {perms.has('agents.register') && !r.ai_system_id && (
                    <button className={BTN_SM} disabled={busy} onClick={() => act(() => api.discovery.createSystem(r.id, {}), t('actions.systemCreated'))}>{t('actions.createSystem')}</button>
                  )}
                  {perms.has('providers.manage') && canProvider && (
                    <button className={BTN_SM} disabled={busy} onClick={() => act(() => api.discovery.createProvider(r.id, {}), t('actions.providerCreated'))}>{t('actions.createProvider')}</button>
                  )}
                </div>
                {perms.has('gateways.manage') && r.status !== 'ignored' && (
                  <div className="flex flex-wrap items-center gap-2">
                    <input className={`${INPUT} flex-1 min-w-[12rem]`} placeholder={t('actions.ignoreReason')} value={ignoreNote} onChange={e => setIgnoreNote(e.target.value)} />
                    <button className={BTN_SM} disabled={busy || ignoreNote.trim().length < 3} onClick={() => act(() => api.discovery.ignore(r.id, ignoreNote.trim()))}>{t('actions.ignore')}</button>
                  </div>
                )}
                <p className="text-mgray">{t('actions.providerHint')}</p>
              </div>
            )}
          </div>
        </div>
      )}
    </li>
  );
}
