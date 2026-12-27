'use client';

// Uprawnienia narzędzi agenta (050; Ricardo CTO-04): tryb off / monitor / enforce, polityka czytaj/pisz/wykonaj per
// narzędzie, narzędzia obserwowane w ruchu, „byłoby zablokowane” (monitor) i wnioski o zmianę z akceptacją innej
// osoby (maker–checker). Zmiany wchodzą do bramki dopiero po akceptacji. Bramka widzi deklaracje i wywołania modelu,
// nie wykonanie — narzędzia są „obserwowane”.

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, ToolAccess, ToolChange, ToolDecision, ToolMode, ToolsState, ToolsObserved } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN = 'px-3 py-1.5 rounded text-sm font-semibold bg-teal text-onaccent hover:bg-teal/90 disabled:opacity-50';
const BTN_GHOST = 'px-3 py-1.5 rounded text-sm border border-blue/40 text-mgray hover:text-white disabled:opacity-50';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1 text-sm text-white';

type DraftRule = { tool_name: string; access: ToolAccess; decision: ToolDecision; note: string };

function decisionColor(d: string) {
  return d === 'deny' ? 'text-red-300' : d === 'approval_required' ? 'text-orange-300' : 'text-green-400';
}

export default function ToolPermissionsPanel({ agentId }: { agentId: string }) {
  const t = useTranslations('tools');
  const fmt = useFormat();
  const [state, setState] = useState<ToolsState | null>(null);
  const [observed, setObserved] = useState<ToolsObserved | null>(null);
  const [draft, setDraft] = useState<DraftRule[]>([]);
  const [remove, setRemove] = useState<string[]>([]);
  const [mode, setMode] = useState<ToolMode | ''>('');
  const [def, setDef] = useState<'allow' | 'deny' | ''>('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try {
      const [s, o] = await Promise.all([api.tools.get(agentId), api.tools.observed(agentId)]);
      setState(s); setObserved(o); setError('');
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }, [agentId]);
  useEffect(() => { void load(); }, [load]);

  if (error && !state) return <div className="text-red-400 text-sm">{error}</div>;
  if (!state || !observed) return <div className="text-mgray animate-pulse text-sm">{t('loading')}</div>;

  const hasDraft = draft.length > 0 || remove.length > 0 || mode !== '' || def !== '';

  function addDraft(name = '') {
    setDraft(d => [...d, { tool_name: name, access: 'read', decision: 'allow', note: '' }]);
  }
  function fromObserved() {
    const names = observed!.tools.filter(o => !o.in_policy).map(o => o.tool_name);
    setDraft(d => [...d, ...names.filter(n => !d.some(x => x.tool_name === n)).map(n => ({ tool_name: n, access: 'read' as ToolAccess, decision: 'allow' as ToolDecision, note: t('fromObservation') }))]);
  }
  async function submit() {
    setBusy(true); setError('');
    try {
      await api.tools.request(agentId, {
        set: draft.filter(d => d.tool_name.trim()).map(d => ({ ...d, tool_name: d.tool_name.trim(), note: d.note || undefined })),
        remove, mode: mode || undefined, default: def || undefined, note: note || undefined,
      });
      setDraft([]); setRemove([]); setMode(''); setDef(''); setNote('');
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  async function decide(c: ToolChange, action: 'approve' | 'reject' | 'cancel') {
    setBusy(true); setError('');
    try {
      if (action === 'approve') await api.tools.approve(c.id);
      else if (action === 'reject') await api.tools.reject(c.id);
      else await api.tools.cancel(c.id);
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  function describe(c: ToolChange): string {
    const parts: string[] = [];
    if (c.change.mode) parts.push(t('change.mode', { from: t(`modes.${c.previous?.mode ?? 'monitor'}`), to: t(`modes.${c.change.mode}`) }));
    if (c.change.default) parts.push(t('change.default', { to: t(`defaults.${c.change.default}`) }));
    for (const s of c.change.set ?? []) parts.push(`${s.tool_name}: ${t(`access.${s.access}`)} / ${t(`decisions.${s.decision}`)}`);
    if (c.change.remove?.length) parts.push(t('change.remove', { list: c.change.remove.join(', ') }));
    return parts.join(' · ');
  }

  const blockedByTool = new Map<string, number>();
  for (const w of observed.would_block) blockedByTool.set(w.tool_name, (blockedByTool.get(w.tool_name) ?? 0) + w.count);

  return (
    <div className="space-y-5">
      {error && <div className="text-red-400 text-sm">{error}</div>}

      {/* Tryb */}
      <div className={`${PANEL} p-4`}>
        <div className="flex flex-wrap items-center gap-3">
          <h3 className="text-sm font-semibold text-white">{t('mode')}</h3>
          <span className={`px-2 py-0.5 rounded text-xs font-semibold ${state.mode === 'enforce' ? 'bg-red-900/50 text-red-300' : state.mode === 'monitor' ? 'bg-blue/20 text-teal' : 'bg-dark text-mgray'}`}>{t(`modes.${state.mode}`)}</span>
          <span className="text-xs text-mgray">{t('defaultLabel')}: {t(`defaults.${state.default}`)}</span>
        </div>
        <p className="text-xs text-mgray mt-2">{t(`modeHint.${state.mode}`)}</p>
        <p className="text-xs text-mgray/70 mt-1">{t('observedNote')}</p>
        {state.outdated_gateways.length > 0 && (
          <p className="text-xs text-orange-300 mt-2">{t('outdatedGateways', { version: state.lgw_min_version, list: state.outdated_gateways.map(g => `${g.name} (${g.gateway_version})`).join(', ') })}</p>
        )}
      </div>

      {/* Polityka */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h3 className="text-sm font-semibold text-white">{t('policy')}</h3></div>
        {state.policies.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noPolicy')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('cols.tool')}</th><th className="text-left px-4 py-2">{t('cols.access')}</th>
              <th className="text-left px-4 py-2">{t('cols.decision')}</th><th className="text-left px-4 py-2">{t('cols.note')}</th>
              <th className="text-left px-4 py-2">{t('cols.approved')}</th>{state.can_manage && <th />}</tr></thead>
            <tbody className="divide-y divide-blue/10">
              {state.policies.map(p => (
                <tr key={p.id} className={remove.includes(p.tool_name) ? 'opacity-40 line-through' : ''}>
                  <td className="px-4 py-2 font-mono text-white">{p.tool_name}</td>
                  <td className="px-4 py-2 text-mgray">{t(`access.${p.access}`)}</td>
                  <td className={`px-4 py-2 ${decisionColor(p.decision)}`}>{t(`decisions.${p.decision}`)}</td>
                  <td className="px-4 py-2 text-mgray text-xs">{p.note}</td>
                  <td className="px-4 py-2 text-mgray text-xs">{p.approved_by_name ? `${p.approved_by_name} · ${p.approved_at ? fmt.date(p.approved_at) : ''}` : t('notApproved')}</td>
                  {state.can_manage && (
                    <td className="px-4 py-2 text-right space-x-2">
                      <button className="text-xs text-teal hover:underline" onClick={() => setDraft(d => [...d, { tool_name: p.tool_name, access: p.access, decision: p.decision, note: p.note ?? '' }])}>{t('edit')}</button>
                      <button className="text-xs text-red-300 hover:underline" onClick={() => setRemove(r => r.includes(p.tool_name) ? r.filter(x => x !== p.tool_name) : [...r, p.tool_name])}>{t('remove')}</button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Obserwowane w ruchu */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-white">{t('observedTitle', { days: observed.days })}</h3>
            <p className="text-xs text-mgray">{t('observedHint', { days: observed.block_days })}</p>
          </div>
          {state.can_manage && observed.tools.some(o => !o.in_policy) && (
            <button className={BTN_GHOST} onClick={fromObserved}>{t('policyFromObserved')}</button>
          )}
        </div>
        {observed.tools.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noObserved')}</div> : (
          <table className="w-full text-sm">
            <thead><tr className="text-xs uppercase tracking-wider text-mgray border-b border-blue/20">
              <th className="text-left px-4 py-2">{t('cols.tool')}</th><th className="text-right px-4 py-2">{t('cols.declared')}</th>
              <th className="text-right px-4 py-2">{t('cols.called')}</th><th className="text-right px-4 py-2">{t('cols.wouldBlock')}</th>
              <th className="text-left px-4 py-2">{t('cols.lastSeen')}</th><th className="text-left px-4 py-2">{t('cols.inPolicy')}</th></tr></thead>
            <tbody className="divide-y divide-blue/10">
              {observed.tools.map(o => (
                <tr key={o.tool_name}>
                  <td className="px-4 py-2 font-mono text-white">{o.tool_name} <span className="text-[10px] text-mgray/70 uppercase ml-1">{t('observedLabel')}</span></td>
                  <td className="px-4 py-2 text-right text-mgray">{o.declared}</td>
                  <td className="px-4 py-2 text-right text-mgray">{o.called}</td>
                  <td className={`px-4 py-2 text-right ${blockedByTool.get(o.tool_name) ? 'text-orange-300' : 'text-mgray'}`}>{blockedByTool.get(o.tool_name) ?? 0}</td>
                  <td className="px-4 py-2 text-mgray text-xs">{o.last_seen ? fmt.dateTime(o.last_seen) : ''}</td>
                  <td className={`px-4 py-2 text-xs ${o.in_policy ? 'text-green-400' : 'text-orange-300'}`}>{o.in_policy ? t('yes') : t('no')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Wniosek o zmianę */}
      {state.can_manage && (
        <div className={`${PANEL} p-4 space-y-3`}>
          <h3 className="text-sm font-semibold text-white">{t('requestTitle')}</h3>
          <p className="text-xs text-mgray">{t('requestHint')}</p>
          {draft.map((d, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <input className={`${INPUT} font-mono w-48`} value={d.tool_name} placeholder={t('cols.tool')} maxLength={100}
                onChange={e => setDraft(x => x.map((y, j) => j === i ? { ...y, tool_name: e.target.value } : y))} />
              <select className={INPUT} value={d.access} onChange={e => setDraft(x => x.map((y, j) => j === i ? { ...y, access: e.target.value as ToolAccess } : y))}>
                {(['read', 'write', 'execute'] as ToolAccess[]).map(a => <option key={a} value={a}>{t(`access.${a}`)}</option>)}
              </select>
              <select className={INPUT} value={d.decision} onChange={e => setDraft(x => x.map((y, j) => j === i ? { ...y, decision: e.target.value as ToolDecision } : y))}>
                {(['allow', 'deny', 'approval_required'] as ToolDecision[]).map(a => <option key={a} value={a}>{t(`decisions.${a}`)}</option>)}
              </select>
              <input className={`${INPUT} flex-1 min-w-40`} value={d.note} placeholder={t('cols.note')} maxLength={500}
                onChange={e => setDraft(x => x.map((y, j) => j === i ? { ...y, note: e.target.value } : y))} />
              <button className="text-xs text-mgray hover:text-white" onClick={() => setDraft(x => x.filter((_, j) => j !== i))}>✕</button>
            </div>
          ))}
          <div className="flex flex-wrap items-center gap-3">
            <button className={BTN_GHOST} onClick={() => addDraft()}>{t('addTool')}</button>
            <label className="text-xs text-mgray flex items-center gap-2">{t('mode')}
              <select className={INPUT} value={mode} onChange={e => setMode(e.target.value as ToolMode | '')}>
                <option value="">{t('noChange')}</option>
                {(['off', 'monitor', 'enforce'] as ToolMode[]).filter(m => m !== state.mode).map(m => <option key={m} value={m}>{t(`modes.${m}`)}</option>)}
              </select>
            </label>
            <label className="text-xs text-mgray flex items-center gap-2">{t('defaultLabel')}
              <select className={INPUT} value={def} onChange={e => setDef(e.target.value as 'allow' | 'deny' | '')}>
                <option value="">{t('noChange')}</option>
                {(['allow', 'deny'] as const).filter(x => x !== state.default).map(x => <option key={x} value={x}>{t(`defaults.${x}`)}</option>)}
              </select>
            </label>
          </div>
          {mode === 'enforce' && (
            <p className="text-xs text-orange-300">{t('enforceWarning', { count: observed.would_block.reduce((a, w) => a + w.count, 0), days: observed.block_days })}{state.outdated_gateways.length > 0 ? ` ${t('enforceOldGateways', { version: state.lgw_min_version })}` : ''}</p>
          )}
          <input className={`${INPUT} w-full`} value={note} placeholder={t('justification')} maxLength={1000} onChange={e => setNote(e.target.value)} />
          <button className={BTN} disabled={busy || !hasDraft} onClick={() => void submit()}>{t('submit')}</button>
        </div>
      )}

      {/* Wnioski i historia */}
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h3 className="text-sm font-semibold text-white">{t('changesTitle')}</h3></div>
        {state.history.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noChanges')}</div> : (
          <ul className="divide-y divide-blue/10">
            {state.history.map(c => (
              <li key={c.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
                <span className={`text-xs px-2 py-0.5 rounded ${c.status === 'approved' ? 'bg-green-900/40 text-green-300' : c.status === 'pending' ? 'bg-orange-900/40 text-orange-300' : 'bg-dark text-mgray'}`}>{t(`status.${c.status}`)}</span>
                <span className="text-white">{describe(c)}</span>
                <span className="text-xs text-mgray">{t('requestedBy', { name: c.requested_by_name ?? '—' })} · {fmt.dateTime(c.created_at)}{c.decided_by_name ? ` · ${t('decidedBy', { name: c.decided_by_name })}` : ''}</span>
                {c.note && <span className="text-xs text-mgray/80 italic">„{c.note}”</span>}
                {c.status === 'pending' && (
                  <span className="ml-auto space-x-2">
                    {state.can_approve && <button className={BTN} disabled={busy} onClick={() => void decide(c, 'approve')}>{t('approve')}</button>}
                    {state.can_approve && <button className={BTN_GHOST} disabled={busy} onClick={() => void decide(c, 'reject')}>{t('reject')}</button>}
                    <button className={BTN_GHOST} disabled={busy} onClick={() => void decide(c, 'cancel')}>{t('cancel')}</button>
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
