'use client';

// Propozycje przemapowania systemów po zmianie przepisów (Prompt B, 042): Compliance przyjmuje hurtowo pozycje o wysokiej
// pewności albo zaznaczone pojedynczo (przyjęcie tworzy zadania naprawcze i propozycje przeglądu klasyfikacji), albo odrzuca
// z powodem. Model nigdy nie zmienia poziomu ryzyka ani deklaracji sam — to tylko propozycja za bramką człowieka.

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, RemapItem, RemapSuggestion } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const BTN = 'px-3 py-1.5 rounded text-sm font-semibold disabled:opacity-40';
const CONF_STYLE: Record<string, string> = { high: 'text-green-300 border-green-700', medium: 'text-orange-300 border-orange-700', low: 'text-red-300 border-red-700' };
const ACTION_STYLE: Record<string, string> = { new_gap: 'text-red-300', revalidate: 'text-orange-300', closed: 'text-green-300', keep: 'text-mgray' };

export default function RemapPanel({ systemId }: { systemId?: string }) {
  const t = useTranslations('regulatory.remap');
  const fmt = useFormat();
  const [items, setItems] = useState<RemapSuggestion[]>([]);
  const [canReview, setCanReview] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [picked, setPicked] = useState<Record<string, Set<string>>>({});
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showClosed, setShowClosed] = useState(false);

  const load = useCallback(() => {
    const p = systemId ? api.regulatory.systemRemap(systemId) : api.regulatory.remap();
    p.then(r => { setItems(r.items); setCanReview(r.can_review); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, [systemId]);
  useEffect(() => { load(); }, [load]);

  const run = async (fn: () => Promise<unknown>) => { setBusy(true); try { await fn(); setNote(''); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); } };
  const toggle = (sid: string, key: string) => setPicked(p => { const s = new Set(p[sid] ?? []); if (s.has(key)) s.delete(key); else s.add(key); return { ...p, [sid]: s }; });
  const pending = items.filter(s => s.status === 'pending_review');
  const closed = items.filter(s => s.status !== 'pending_review');
  if (items.length === 0 && !error) return null;

  const row = (s: RemapSuggestion, it: RemapItem) => (
    <li key={it.requirement_key} className="px-4 py-2.5 text-sm space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        {s.status === 'pending_review' && canReview && (
          <input type="checkbox" className="accent-teal" checked={picked[s.id]?.has(it.requirement_key) ?? false} onChange={() => toggle(s.id, it.requirement_key)} />
        )}
        <span className="text-white">{it.article_ref} — {it.title}</span>
        <span className={`text-[10px] px-1.5 py-0.5 rounded border ${CONF_STYLE[it.confidence] ?? ''}`}>{t(`confidence.${it.confidence}`)}</span>
        <span className={`text-xs ${it.applies === true ? 'text-teal' : it.applies === false ? 'text-mgray' : 'text-orange-300'}`}>{t(`applies.${String(it.applies)}`)}{it.deterministic ? ` · ${t('deterministic')}` : ''}{it.overridden ? ` · ${t('overridden')}` : ''}</span>
        <span className={`text-xs ${ACTION_STYLE[it.declaration_action] ?? ''}`}>{t(`declaration.${it.declaration_action}`)}</span>
        {it.risk_review_suggested && <span className="text-xs text-purple-300">{t('riskReview')}</span>}
        {it.decision && <span className="text-[10px] ml-auto text-mgray">{t(`decision.${it.decision}`)}</span>}
      </div>
      {it.reason && <div className="text-xs text-mgray italic">{it.reason}</div>}
      {it.risk_review_reason && <div className="text-xs text-purple-300/80">{it.risk_review_reason}</div>}
      {it.actions.length > 0 && (
        <ul className="text-xs text-mgray list-disc ml-5">
          {it.actions.map((a, i) => <li key={i}>{t(`roles.${a.owner_role}`)}: {a.title}{a.due_date ? ` · ${fmt.date(a.due_date)}` : ''}{a.action_id ? ` · ${t('actionCreated')}` : ''}</li>)}
        </ul>
      )}
    </li>
  );

  const card = (s: RemapSuggestion) => (
    <div key={s.id} className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex flex-wrap items-center gap-3">
        <button onClick={() => setOpen(open === s.id ? null : s.id)} className="text-sm font-semibold text-white hover:text-teal text-left">
          {systemId ? `${s.jurisdiction}/${s.release_version}` : s.system_name} <span className="text-xs text-mgray font-normal">· {s.jurisdiction}/{s.release_version} · {fmt.dateTime(s.created_at)} · {s.model}</span>
        </button>
        {!systemId && <Link href={`/systems/${s.system_id}`} className="text-xs text-teal hover:underline">{t('openSystem')}</Link>}
        <span className="text-xs text-mgray">{t('stats', { n: s.stats.items ?? s.items.length, high: s.stats.high ?? 0, overridden: s.stats.overridden ?? 0, unknown: s.stats.unknown ?? 0 })}</span>
        <span className={`text-[10px] px-1.5 py-0.5 rounded border ml-auto ${s.status === 'pending_review' ? 'border-orange-700 text-orange-300' : s.status === 'applied' ? 'border-green-700 text-green-300' : 'border-mgray/40 text-mgray'}`}>{t(`status.${s.status}`)}</span>
        {s.status !== 'pending_review' && typeof s.stats.human_change_rate === 'number' && <span className="text-xs text-mgray">{t('humanRate', { pct: Math.round(s.stats.human_change_rate * 100) })}</span>}
        {s.error && <span className="text-xs text-red-300">{s.error}</span>}
      </div>
      {open === s.id && (
        <>
          <ul className="divide-y divide-blue/10">{s.items.map(it => row(s, it))}</ul>
          {s.review_note && <div className="px-4 py-2 text-xs text-mgray border-t border-blue/20">{t('note')}: {s.review_note}{s.reviewed_by_name ? ` · ${s.reviewed_by_name}` : ''}</div>}
          {s.status === 'pending_review' && canReview && (
            <div className="p-4 border-t border-blue/20 flex flex-wrap items-center gap-2">
              <input value={note} onChange={e => setNote(e.target.value)} placeholder={t('notePlaceholder')} maxLength={1000}
                className="bg-dark border border-blue/30 rounded px-2 py-1.5 text-sm text-white flex-1 min-w-[12rem]" />
              <button disabled={busy} onClick={() => run(() => api.regulatory.applyRemap(s.id, { min_confidence: 'high', note: note || undefined }))} className={`${BTN} bg-teal text-onaccent`}>{t('acceptHigh')}</button>
              <button disabled={busy || !(picked[s.id]?.size)} onClick={() => run(() => api.regulatory.applyRemap(s.id, { requirement_keys: [...(picked[s.id] ?? [])], note: note || undefined }))} className={`${BTN} border border-teal/40 text-teal`}>{t('acceptPicked', { n: picked[s.id]?.size ?? 0 })}</button>
              <button disabled={busy || note.trim().length < 2} onClick={() => run(() => api.regulatory.dismissRemap(s.id, note.trim()))} className={`${BTN} border border-red-700 text-red-300`}>{t('dismiss')}</button>
            </div>
          )}
        </>
      )}
    </div>
  );

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div><h2 className="text-sm font-semibold text-white">{t('title')}</h2><p className="text-xs text-mgray">{t('hint')}</p></div>
        {closed.length > 0 && <button onClick={() => setShowClosed(v => !v)} className="text-xs text-teal hover:underline">{showClosed ? t('hideClosed') : t('showClosed', { n: closed.length })}</button>}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {pending.length === 0 && <div className="text-xs text-mgray">{t('nonePending')}</div>}
      {pending.map(card)}
      {showClosed && closed.map(card)}
    </div>
  );
}
