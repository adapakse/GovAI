'use client';

// Wątki opinii i pytań przy obiekcie (047): zastrzeżenie, pytanie (rady), opinia niezależna, komentarz.
// Posty są tylko dopisywane — panel nie ma edycji ani usuwania; poprawka to nowy post. Opinia niezależna
// wyświetla stanowisko obok oceny i jej nie zmienia. Uprawnienia sprawdza API; panel tylko chowa akcje.

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Stance, Thread, ThreadKind, ThreadObject } from '@/lib/api';
import { useFormat } from '@/lib/format';

const INPUT = 'w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-teal';
const BTN = 'px-3 py-1.5 text-xs rounded-lg border border-blue/40 text-mgray hover:text-white hover:border-teal disabled:opacity-40';
const BTN_PRIMARY = 'px-3 py-1.5 text-xs bg-teal text-onaccent font-semibold rounded-lg hover:bg-teal/90 disabled:opacity-50';
const KINDS: ThreadKind[] = ['question', 'challenge', 'independent_opinion', 'comment'];
const ADDRESSEES = ['decisions.record', 'risk.assess', 'compliance.validate', 'gateways.manage', 'internal_audit.read'];

export const STANCE_STYLE: Record<Stance, string> = {
  concur: 'bg-green-900/60 text-green-300', qualified: 'bg-yellow-900/60 text-yellow-300', dissent: 'bg-red-900/60 text-red-300',
};
export const THREAD_STATUS_STYLE: Record<string, string> = {
  open: 'bg-orange-900/40 text-orange-300', answered: 'bg-blue-900/40 text-blue-300', closed: 'bg-gray-500/20 text-mgray',
};

function errMsg(e: unknown): string { return e instanceof Error ? e.message : String(e); }
// kody uprawnień mają kropki — next-intl traktuje je jak zagnieżdżenie, więc klucz tłumaczenia z podkreślnikiem
export const roleKey = (code: string) => code.split('.').join('_');

export function ThreadView({ threadId, onChanged }: { threadId: string; onChanged?: () => void }) {
  const t = useTranslations('governance');
  const fmt = useFormat();
  const [th, setTh] = useState<Thread | null>(null);
  const [reply, setReply] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = useCallback(() => { api.threads.get(threadId).then(setTh).catch(e => setError(errMsg(e))); }, [threadId]);
  useEffect(() => { load(); }, [load]);
  if (!th) return error ? <div className="text-red-400 text-xs">{error}</div> : <div className="text-mgray text-xs">…</div>;

  const send = async () => {
    if (!reply.trim()) return;
    setBusy(true); setError('');
    try { setTh(await api.threads.post(th.id, reply.trim())); setReply(''); onChanged?.(); load(); }
    catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };
  const close = async () => {
    setBusy(true); setError('');
    try { await api.threads.close(th.id); onChanged?.(); load(); } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };

  return (
    <div className="space-y-2">
      <ul className="space-y-2">
        {(th.posts ?? []).map(p => (
          <li key={p.id} className="bg-dark/40 rounded-lg px-3 py-2">
            <div className="text-xs text-mgray">
              <span className="text-white">{p.author_name ?? '—'}</span>
              {p.author_role_snapshot && <span> · {t(`roles.${roleKey(p.author_role_snapshot)}`)}</span>}
              <span> · {fmt.dateTime(p.created_at)}</span>
            </div>
            <p className="text-sm text-white whitespace-pre-wrap mt-1">{p.body}</p>
          </li>
        ))}
      </ul>
      {error && <div className="text-red-400 text-xs">{error}</div>}
      {th.can_post && (
        <div className="space-y-2">
          <textarea className={INPUT} rows={2} value={reply} maxLength={8000} onChange={e => setReply(e.target.value)} placeholder={t('replyPlaceholder')} />
          <p className="text-[11px] text-mgray/70">{t('immutableHint')}</p>
        </div>
      )}
      <div className="flex gap-2">
        {th.can_post && <button className={BTN_PRIMARY} disabled={busy || !reply.trim()} onClick={() => void send()}>{t('reply')}</button>}
        {th.can_close && <button className={BTN} disabled={busy} onClick={() => void close()}>{t('close')}</button>}
      </div>
    </div>
  );
}

export function ThreadRow({ th, open, onToggle, onChanged, showObject }: {
  th: Thread; open: boolean; onToggle: () => void; onChanged?: () => void; showObject?: boolean;
}) {
  const t = useTranslations('governance');
  const fmt = useFormat();
  return (
    <li className="px-4 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <button onClick={onToggle} className="text-white hover:text-teal text-left">{th.title}</button>
        <span className="text-xs px-1.5 py-0.5 rounded border border-blue/30 text-mgray">{th.is_board_question ? t('boardQuestion') : t(`kinds.${th.kind}`)}</span>
        {th.stance && <span className={`text-xs px-1.5 py-0.5 rounded ${STANCE_STYLE[th.stance]}`}>{t(`stances.${th.stance}`)}</span>}
        <span className={`text-xs px-1.5 py-0.5 rounded ${THREAD_STATUS_STYLE[th.status]}`}>{t(`status.${th.status}`)}</span>
        {showObject && th.system_name && <span className="text-xs text-mgray">{th.system_name}</span>}
        <span className="text-xs text-mgray ml-auto">
          {th.created_by_name ?? '—'} · {fmt.date(th.created_at)}
          {th.due_date && <span className={th.overdue ? ' text-red-300' : ''}> · {t('due', { date: fmt.date(th.due_date) })}</span>}
          {th.addressed_to && <span> · {t('to', { who: t(`roles.${roleKey(th.addressed_to)}`) })}</span>}
          {th.addressed_committee_name && <span> · {t('to', { who: th.addressed_committee_name })}</span>}
        </span>
      </div>
      {!open && th.last_answer && <p className="text-xs text-mgray mt-1 line-clamp-2">↳ {th.last_answer_by}: {th.last_answer}</p>}
      {open && <div className="mt-2"><ThreadView threadId={th.id} onChanged={onChanged} /></div>}
    </li>
  );
}

export default function ThreadPanel({ objectType, objectId, compact = false, title }: {
  objectType: ThreadObject; objectId: string; compact?: boolean; title?: string;
}) {
  const t = useTranslations('governance');
  const [items, setItems] = useState<Thread[]>([]);
  const [caps, setCaps] = useState({ post: false, board: false, opinion: false });
  const [expanded, setExpanded] = useState(!compact);
  const [openId, setOpenId] = useState<string | null>(null);
  const [form, setForm] = useState<{ kind: ThreadKind; title: string; body: string; stance: Stance; addressed_to: string; due_date: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.threads.list({ object_type: objectType, object_id: objectId })
      .then(r => { setItems(r.items); setCaps({ post: r.can_post, board: r.can_board_question, opinion: r.can_opinion }); })
      .catch(e => setError(errMsg(e)));
  }, [objectType, objectId]);
  useEffect(() => { if (expanded) load(); }, [expanded, load]);

  const allowedKinds = KINDS.filter(k => (k === 'independent_opinion' ? caps.opinion : k === 'question' ? caps.post || caps.board : caps.post));
  const start = () => setForm({ kind: allowedKinds[0] ?? 'question', title: '', body: '', stance: 'concur', addressed_to: caps.board && !caps.post ? 'decisions.record' : '', due_date: '' });
  const submit = async () => {
    if (!form) return;
    setBusy(true); setError('');
    try {
      const th = await api.threads.create({
        object_type: objectType, object_id: objectId, kind: form.kind, title: form.title.trim(), body: form.body.trim(),
        stance: form.kind === 'independent_opinion' ? form.stance : undefined, addressed_to: form.addressed_to || undefined,
        due_date: form.due_date || undefined,
      });
      setForm(null); setOpenId(th.id); load();
    } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };

  if (compact && !expanded) {
    return <button className="text-xs text-teal hover:underline" onClick={() => setExpanded(true)}>{t('openThreads')}</button>;
  }
  return (
    <div className={compact ? 'mt-2 border border-blue/20 rounded-lg' : 'bg-navy rounded-lg border border-blue/30'}>
      <div className="p-3 border-b border-blue/20 flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-white">{title ?? t('panelTitle')}</h3>
        <span className="text-xs text-mgray">{t('panelHint')}</span>
        <div className="ml-auto flex gap-2">
          {allowedKinds.length > 0 && !form && <button className={BTN_PRIMARY} onClick={start}>{caps.board && !caps.post ? t('askBoard') : t('new')}</button>}
          {compact && <button className={BTN} onClick={() => setExpanded(false)}>{t('hide')}</button>}
        </div>
      </div>
      {error && <div className="px-3 pt-2 text-red-400 text-xs">{error}</div>}
      {form && (
        <div className="p-3 space-y-2 border-b border-blue/20">
          <div className="flex flex-wrap gap-2">
            {allowedKinds.map(k => (
              <button key={k} onClick={() => setForm({ ...form, kind: k })}
                className={`px-2.5 py-1 rounded text-xs border ${form.kind === k ? 'border-teal text-teal' : 'border-blue/30 text-mgray'}`}>
                {caps.board && !caps.post && k === 'question' ? t('boardQuestion') : t(`kinds.${k}`)}
              </button>
            ))}
          </div>
          <input className={INPUT} maxLength={200} value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} placeholder={t('titlePlaceholder')} />
          <textarea className={INPUT} rows={3} maxLength={8000} value={form.body} onChange={e => setForm({ ...form, body: e.target.value })} placeholder={t('bodyPlaceholder')} />
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            {form.kind === 'independent_opinion' && (
              <select className={INPUT} value={form.stance} onChange={e => setForm({ ...form, stance: e.target.value as Stance })}>
                {(['concur', 'qualified', 'dissent'] as Stance[]).map(s => <option key={s} value={s}>{t(`stances.${s}`)}</option>)}
              </select>
            )}
            <select className={INPUT} value={form.addressed_to} onChange={e => setForm({ ...form, addressed_to: e.target.value })}>
              <option value="">{t('noAddressee')}</option>
              {ADDRESSEES.map(a => <option key={a} value={a}>{t(`roles.${roleKey(a)}`)}</option>)}
            </select>
            <input type="date" className={INPUT} value={form.due_date} onChange={e => setForm({ ...form, due_date: e.target.value })} />
          </div>
          {form.kind === 'independent_opinion' && <p className="text-[11px] text-mgray/70">{t('opinionHint')}</p>}
          <div className="flex gap-2">
            <button className={BTN_PRIMARY} disabled={busy || form.title.trim().length < 3 || !form.body.trim()} onClick={() => void submit()}>{t('submit')}</button>
            <button className={BTN} onClick={() => setForm(null)}>{t('cancel')}</button>
          </div>
        </div>
      )}
      {items.length === 0 ? <div className="p-3 text-xs text-mgray">{t('none')}</div> : (
        <ul className="divide-y divide-blue/10">
          {items.map(th => <ThreadRow key={th.id} th={th} open={openId === th.id} onToggle={() => setOpenId(openId === th.id ? null : th.id)} onChanged={load} />)}
        </ul>
      )}
    </div>
  );
}

export function MyThreadsLink() {
  const t = useTranslations('governance');
  return <Link href="/threads" className="text-xs text-teal hover:underline">{t('mine')}</Link>;
}

// Pytanie rady z widoku rady (BOARD-01 „Raise governance question”): temat karty + treść; wątek wisi przy komitecie
// o mandacie rady (rada nie ma list obiektów operacyjnych), adresat domyślnie zarząd (decisions.record).
export function AskBoardQuestion({ topics }: { topics: { key: string; label: string }[] }) {
  const t = useTranslations('governance');
  const [boardId, setBoardId] = useState<string | null>(null);
  const [topic, setTopic] = useState<string | null>(null);
  const [body, setBody] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  useEffect(() => {
    api.committees.list().then(r => setBoardId(r.items.find(c => c.mandate === 'board')?.id ?? null)).catch(() => setBoardId(null));
  }, []);
  if (!boardId) return null;
  const send = async () => {
    if (!topic || !body.trim()) return;
    setBusy(true); setMsg('');
    try {
      const label = topics.find(x => x.key === topic)?.label ?? topic;
      await api.threads.create({ object_type: 'committee', object_id: boardId, kind: 'question', title: `${label}: ${body.trim().slice(0, 120)}`,
        body: body.trim(), addressed_to: 'decisions.record' });
      setBody(''); setTopic(null); setMsg(t('questionSent'));
    } catch (e) { setMsg(errMsg(e)); } finally { setBusy(false); }
  };
  return (
    <div className="bg-navy rounded-lg border border-blue/30 p-4 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-white">{t('askQuestion')}</span>
        {topics.map(x => (
          <button key={x.key} onClick={() => setTopic(topic === x.key ? null : x.key)}
            className={`px-2 py-1 rounded text-xs border ${topic === x.key ? 'border-teal text-teal' : 'border-blue/30 text-mgray hover:text-white'}`}>{x.label}</button>
        ))}
        {msg && <span className="text-xs text-mgray ml-auto">{msg}</span>}
      </div>
      {topic && (
        <div className="flex flex-wrap gap-2">
          <textarea className={INPUT} rows={2} maxLength={8000} value={body} onChange={e => setBody(e.target.value)} placeholder={t('boardQuestionPlaceholder')} />
          <button className={BTN_PRIMARY} disabled={busy || body.trim().length < 3} onClick={() => void send()}>{t('askQuestion')}</button>
        </div>
      )}
    </div>
  );
}
