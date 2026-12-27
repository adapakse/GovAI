'use client';

// Komitety (047; BOARD-06): lista komitetów widocznych dla użytkownika (członkostwo albo uprawnienia rady/zarządu),
// konfiguracja mandatu, członków, bloków widoku i filtra systemów (committees.manage).

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Committee, CommitteeMandate } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-onaccent font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';

type Form = { id?: string; name: string; mandate: CommitteeMandate; cadence: string; description: string; member_ids: string[];
  chair_user_id: string; blocks: string[]; system_filter: 'all' | 'high_risk' };

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }

export default function CommitteesPage() {
  const t = useTranslations('governance');
  const fmt = useFormat();
  const [items, setItems] = useState<Committee[]>([]);
  const [users, setUsers] = useState<{ id: string; name: string }[]>([]);
  const [mandates, setMandates] = useState<CommitteeMandate[]>([]);
  const [blocks, setBlocks] = useState<string[]>([]);
  const [canManage, setCanManage] = useState(false);
  const [form, setForm] = useState<Form | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.committees.list().then(r => {
      setItems(r.items); setUsers(r.users); setMandates(r.mandates); setBlocks(r.blocks); setCanManage(r.can_manage); setError('');
    }).catch(e => setError(errMsg(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const edit = (c?: Committee) => setForm(c ? {
    id: c.id, name: c.name, mandate: c.mandate, cadence: c.cadence ?? '', description: c.description ?? '', member_ids: c.member_ids,
    chair_user_id: c.chair_user_id ?? '', blocks: c.blocks, system_filter: c.system_filter,
  } : { name: '', mandate: 'custom', cadence: '', description: '', member_ids: [], chair_user_id: '', blocks: ['risks', 'incidents', 'decisions'], system_filter: 'all' });

  const save = async () => {
    if (!form) return;
    setBusy(true); setError('');
    const body = { name: form.name.trim(), mandate: form.mandate, cadence: form.cadence || null, description: form.description || null,
      member_ids: form.member_ids, chair_user_id: form.chair_user_id || null, blocks: form.blocks, system_filter: form.system_filter };
    try { if (form.id) await api.committees.update(form.id, body); else await api.committees.create(body); setForm(null); load(); }
    catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };
  const toggle = (list: string[], v: string) => (list.includes(v) ? list.filter(x => x !== v) : [...list, v]);
  const nameOf = (id: string) => users.find(u => u.id === id)?.name ?? '—';

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('committeesTitle')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('committeesSubtitle')}</p>
        </div>
        {canManage && !form && <button className={BTN_PRIMARY} onClick={() => edit()}>{t('newCommittee')}</button>}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}

      {form && (
        <div className={`${PANEL} p-4 space-y-3`}>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <input className={INPUT} value={form.name} maxLength={120} onChange={e => setForm({ ...form, name: e.target.value })} placeholder={t('committeeName')} />
            <select className={INPUT} value={form.mandate} onChange={e => setForm({ ...form, mandate: e.target.value as CommitteeMandate })}>
              {mandates.map(m => <option key={m} value={m}>{t(`mandates.${m}`)}</option>)}
            </select>
            <input className={INPUT} value={form.cadence} maxLength={120} onChange={e => setForm({ ...form, cadence: e.target.value })} placeholder={t('cadence')} />
          </div>
          <textarea className={INPUT} rows={2} value={form.description} onChange={e => setForm({ ...form, description: e.target.value })} placeholder={t('description')} />
          <div>
            <div className="text-xs text-mgray mb-1">{t('members')}</div>
            <div className="flex flex-wrap gap-2">
              {users.map(u => (
                <button key={u.id} onClick={() => setForm({ ...form, member_ids: toggle(form.member_ids, u.id) })}
                  className={`px-2 py-1 rounded text-xs border ${form.member_ids.includes(u.id) ? 'border-teal text-teal' : 'border-blue/30 text-mgray'}`}>{u.name}</button>
              ))}
            </div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            <select className={INPUT} value={form.chair_user_id} onChange={e => setForm({ ...form, chair_user_id: e.target.value })}>
              <option value="">{t('noChair')}</option>
              {users.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
            </select>
            <select className={INPUT} value={form.system_filter} onChange={e => setForm({ ...form, system_filter: e.target.value as Form['system_filter'] })}>
              <option value="all">{t('filters.all')}</option>
              <option value="high_risk">{t('filters.high_risk')}</option>
            </select>
          </div>
          <div>
            <div className="text-xs text-mgray mb-1">{t('blocksLabel')}</div>
            <div className="flex flex-wrap gap-2">
              {blocks.map(b => (
                <button key={b} onClick={() => setForm({ ...form, blocks: toggle(form.blocks, b) })}
                  className={`px-2 py-1 rounded text-xs border ${form.blocks.includes(b) ? 'border-teal text-teal' : 'border-blue/30 text-mgray'}`}>{t(`blocks.${b}`)}</button>
              ))}
            </div>
          </div>
          <div className="flex gap-2">
            <button className={BTN_PRIMARY} disabled={busy || form.name.trim().length < 2} onClick={() => void save()}>{t('submit')}</button>
            <button className={BTN} onClick={() => setForm(null)}>{t('cancel')}</button>
          </div>
        </div>
      )}

      <div className={PANEL}>
        {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('noCommittees')}</div> : (
          <ul className="divide-y divide-blue/10">
            {items.map(c => (
              <li key={c.id} className="px-4 py-3 text-sm flex flex-wrap items-center gap-3">
                <Link href={`/committees/${c.id}`} className="text-white font-medium hover:text-teal">{c.name}</Link>
                <span className="text-xs px-1.5 py-0.5 rounded border border-blue/30 text-mgray">{t(`mandates.${c.mandate}`)}</span>
                <span className="text-xs text-mgray">{t('membersCount', { n: c.member_ids.length })}{c.chair_user_id ? ` · ${t('chair')}: ${c.chair_name ?? nameOf(c.chair_user_id)}` : ''}</span>
                {c.open_threads > 0 && <span className="text-xs text-orange-300">{t('openThreadsCount', { n: c.open_threads })}</span>}
                <span className="text-xs text-mgray ml-auto">{c.last_pack_at ? t('lastPack', { date: fmt.date(c.last_pack_at) }) : t('noPack')}</span>
                {canManage && <button className={BTN} onClick={() => edit(c)}>{t('edit')}</button>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
