'use client';

// Blok ładu (047): pytania rady z odpowiedziami, opinie niezależne, rejestr decyzji, zobowiązania — widok rady, zarządu i komitetu.

import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { STANCE_STYLE, THREAD_STATUS_STYLE } from '@/components/ThreadPanel';
import type { Governance } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';

export default function GovernanceBlock({ gov }: { gov: Governance }) {
  const t = useTranslations('governance');
  const fmt = useFormat();
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('questionsTitle')}</h2></div>
        {gov.questions.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {gov.questions.map(q => (
              <li key={q.id} className="px-4 py-2.5 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Link href={`/threads?id=${q.id}`} className="text-white hover:text-teal">{q.title}</Link>
                  <span className={`text-xs px-1.5 py-0.5 rounded ${THREAD_STATUS_STYLE[q.status]}`}>{t(`status.${q.status}`)}</span>
                  <span className="text-xs text-mgray ml-auto">{q.created_by_name} · {fmt.date(q.created_at)}</span>
                </div>
                {q.last_answer && <p className="text-xs text-mgray mt-1 line-clamp-2">↳ {q.last_answer_by}: {q.last_answer}</p>}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('opinionsTitle')}</h2></div>
        {gov.opinions.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {gov.opinions.map(o => (
              <li key={o.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-2">
                <Link href={`/threads?id=${o.id}`} className="text-white hover:text-teal">{o.title}</Link>
                {o.stance && <span className={`text-xs px-1.5 py-0.5 rounded ${STANCE_STYLE[o.stance]}`}>{t(`stances.${o.stance}`)}</span>}
                <span className="text-xs text-mgray ml-auto">{o.system_name ? `${o.system_name} · ` : ''}{o.created_by_name}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-white">{t('register')}</h2>
          <Link href="/decisions" className="text-xs text-teal hover:underline">{t('allDecisions')}</Link>
        </div>
        {gov.decisions.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {gov.decisions.map(d => (
              <li key={d.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs text-mgray">{d.number}</span>
                <span className="text-white">{d.title}</span>
                <span className="text-xs text-mgray">{t(`outcomes.${d.outcome}`)} · {t(`bodies.${d.body}`)}</span>
                <span className="text-xs text-mgray ml-auto">{fmt.date(d.decided_at)}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="px-4 pb-3 text-[11px] text-mgray/70">{t('resolutionsNote')}</p>
      </div>
      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('commitmentsTitle')}</h2></div>
        {gov.commitments.length === 0 ? <div className="p-4 text-sm text-mgray">{t('none')}</div> : (
          <ul className="divide-y divide-blue/10">
            {gov.commitments.map(c => (
              <li key={c.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-2">
                <span className="text-white">{c.title}</span>
                <span className="text-xs text-mgray">{c.owner_name ?? '—'}</span>
                {c.due_date && <span className={`text-xs ml-auto ${c.overdue ? 'text-red-300' : 'text-mgray'}`}>{fmt.date(c.due_date)}{c.overdue ? ` · ${t('overdue')}` : ''}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

