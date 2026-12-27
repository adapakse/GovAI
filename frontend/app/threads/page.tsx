'use client';

// „Do mnie” (047): otwarte wątki adresowane do użytkownika (osobiście, przez uprawnienie albo komitet) i założone
// przez niego. ?id=<wątek> otwiera wątek (cel powiadomień o wątkach).

import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Thread } from '@/lib/api';
import { ThreadRow } from '@/components/ThreadPanel';

const PANEL = 'bg-navy rounded-lg border border-blue/30';

export default function ThreadsPage() {
  const t = useTranslations('governance');
  const [items, setItems] = useState<Thread[]>([]);
  const [focus, setFocus] = useState<Thread | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.threads.mine().then(r => { setItems(r.items); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);
  useEffect(() => {
    load();
    let id = '';
    try { id = new URLSearchParams(window.location.search).get('id') ?? ''; } catch { /* SSR */ }
    if (id) { setOpenId(id); api.threads.get(id).then(setFocus).catch(() => setFocus(null)); }
  }, [load]);

  const addressed = items.filter(x => !x.mine);
  const mine = items.filter(x => x.mine);
  const focusInLists = focus && items.some(x => x.id === focus.id);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('mineTitle')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('mineSubtitle')}</p>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {focus && !focusInLists && (
        <div className={PANEL}>
          <ul><ThreadRow th={focus} open={openId === focus.id} onToggle={() => setOpenId(openId === focus.id ? null : focus.id)} onChanged={load} showObject /></ul>
        </div>
      )}
      {[{ key: 'addressed', list: addressed }, { key: 'started', list: mine }].map(({ key, list }) => (
        <div key={key} className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t(`mineSections.${key}`)}</h2></div>
          {list.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
            <ul className="divide-y divide-blue/10">
              {list.map(th => <ThreadRow key={th.id} th={th} open={openId === th.id} onToggle={() => setOpenId(openId === th.id ? null : th.id)} onChanged={load} showObject />)}
            </ul>
          )}
        </div>
      ))}
    </div>
  );
}
