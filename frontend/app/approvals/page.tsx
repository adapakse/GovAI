'use client';

// Akceptacje (CORE-04): wnioski o pilota i produkcję oczekujące w organizacji; decyzje podejmuje się
// w paszporcie systemu, gdzie widać bramki i historię.

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import ThreadPanel from '@/components/ThreadPanel';
import { api, PendingApproval } from '@/lib/api';
import { useFormat } from '@/lib/format';
import RiskBadge from '@/components/RiskBadge';

export default function ApprovalsPage() {
  const t = useTranslations('systems.approvals');
  const tl = useTranslations('systems.lifecycle');
  const fmt = useFormat();
  const [items, setItems] = useState<PendingApproval[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    api.aiSystems.pending().then(setItems).catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setLoading(false));
  }, []);

  const gateLabel = (g: string) => (['classification', 'technical', 'risk', 'production'].includes(g) ? tl(`gate.${g}`) : g);
  const cols = ['system', 'target', 'risk', 'gates', 'requested', 'by'] as const;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      <div className="bg-navy rounded-lg border border-blue/30 overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-blue/30">
              {cols.map(c => <th key={c} className="px-4 py-3 text-left text-xs uppercase tracking-wider text-mgray font-semibold">{t(`columns.${c}`)}</th>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-blue/20">
            {loading && <tr><td colSpan={cols.length} className="px-4 py-8 text-center text-mgray animate-pulse">…</td></tr>}
            {!loading && items.length === 0 && <tr><td colSpan={cols.length} className="px-4 py-8 text-center text-mgray">{t('empty')}</td></tr>}
            {items.map(r => ([
              <tr key={r.id} className="hover:bg-dark/40">
                <td className="px-4 py-3"><Link href={`/systems/${r.system_id}`} className="text-white font-medium hover:text-teal">{r.system_name}</Link></td>
                <td className="px-4 py-3 text-mgray">{tl(`stages.${r.target_stage}`)}</td>
                <td className="px-4 py-3"><RiskBadge level={r.risk_level} /></td>
                <td className="px-4 py-3 text-xs">
                  {r.gates.map(g => (
                    <div key={g.gate} className={g.status === 'approved' ? 'text-green-400' : r.can_decide_gates.includes(g.gate) ? 'text-teal' : 'text-mgray'}>
                      {gateLabel(g.gate)} · {tl(`gateStatus.${g.status}`)}
                      {g.status === 'pending' && <span className="ml-1 text-mgray/70">({r.can_decide_gates.includes(g.gate) ? t('mine') : t('others')})</span>}
                    </div>
                  ))}
                </td>
                <td className="px-4 py-3 text-mgray text-xs">{fmt.dateTime(r.created_at)}</td>
                <td className="px-4 py-3 text-mgray">{r.requested_by_name ?? '—'}</td>
              </tr>,
              <tr key={`${r.id}-threads`}><td colSpan={cols.length} className="px-4 pb-3"><ThreadPanel objectType="lifecycle_request" objectId={r.id} compact /></td></tr>,
            ]))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
