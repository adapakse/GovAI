'use client';

// Portfel wartości biznesowej (054; CEO-03): macierz wartość × ryzyko z rekomendacją (limity ryzyka wygrywają
// z wartością), sumy per jednostka organizacyjna (CEO-06), kolejka walidacji Finansów (CEO-02).

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, ValueActual, ValueCase, ValuePortfolio, ValueRecommendation } from '@/lib/api';
import { useAuth } from '@/components/AuthProvider';
import { DecisionButtons, STATUS_CLS, useMoney } from '@/components/ValuePanel';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1 text-sm text-white';
const QUADRANTS: { rec: ValueRecommendation; cls: string }[] = [
  { rec: 'control', cls: 'border-orange-300/50' }, { rec: 'accelerate', cls: 'border-green-400/50' },
  { rec: 'stop', cls: 'border-red-400/50' }, { rec: 'reassess', cls: 'border-mgray/50' },
];
const REC_CLS: Record<ValueRecommendation, string> = {
  accelerate: 'text-green-400', control: 'text-orange-300', reassess: 'text-mgray', stop: 'text-red-400',
};

export default function ValuePage() {
  const t = useTranslations('value');
  const { user } = useAuth();
  const [data, setData] = useState<ValuePortfolio | null>(null);
  const [queue, setQueue] = useState<{ cases: ValueCase[]; actuals: ValueActual[]; can_validate: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [unitCode, setUnitCode] = useState('');
  const [unitName, setUnitName] = useState('');

  const load = useCallback(() => {
    api.value.portfolio().then(p => {
      setData(p);
      if (p.can_validate || p.can_manage) api.value.validations().then(setQueue).catch(() => setQueue(null));
    }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);
  useEffect(load, [load]);
  const money = useMoney(data?.currency ?? 'EUR');
  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };

  if (error && !data) return <p className="text-red-400 text-sm">{error}</p>;
  if (!data) return <p className="text-mgray text-sm">{t('loading')}</p>;
  const s = data.summary;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-white">{t('page.title')}</h1>
        <p className="text-sm text-mgray mt-1">{t('page.subtitle', { limit: data.risk_score_limit, roi: data.high_roi_pct })}</p>
      </div>
      {error && <p className="text-xs text-red-400">{error}</p>}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <Kpi label={t('kpi.annualNet')} value={money(s.annual_net)} sub={t('kpi.annualNetSub', { benefit: money(s.annual_benefit), cost: money(s.annual_cost) })} />
        <Kpi label={t('kpi.realised')} value={money(s.realised_benefit)} sub={t('kpi.realisedSub', { cost: money(s.realised_cost) })} />
        <Kpi label={t('kpi.coverage')} value={`${s.with_validated_case}/${s.systems}`} sub={t('kpi.coverageSub', { n: s.without_case })} />
        <Kpi label={t('kpi.modelUsage')} value={money(s.model_usage_annual)} sub={t('kpi.modelUsageSub')} />
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20">
          <h2 className="text-sm font-semibold text-white">{t('matrix.title')}</h2>
          <p className="text-xs text-mgray mt-1">{t('matrix.hint')}</p>
        </div>
        <div className="p-4 grid grid-cols-1 md:grid-cols-2 gap-3">
          {QUADRANTS.map(({ rec, cls }) => {
            const items = data.items.filter(i => i.recommendation === rec);
            return (
              <div key={rec} className={`rounded border ${cls} p-3 min-h-24`}>
                <div className="flex items-baseline justify-between">
                  <span className={`text-sm font-semibold ${REC_CLS[rec]}`}>{t(`rec.${rec}`)}</span>
                  <span className="text-[11px] text-mgray">{t(`quadrant.${rec}`)}</span>
                </div>
                <ul className="mt-2 space-y-1">
                  {items.map(i => (
                    <li key={i.system_id} className="text-xs flex flex-wrap gap-2">
                      <Link href={`/systems/${i.system_id}`} className="text-white hover:underline">{i.name}</Link>
                      {i.metrics && <span className="text-mgray">{money(i.metrics.annual_net)} · ROI {i.metrics.roi_pct ?? '—'}%</span>}
                      {i.risk_override && <span className="text-orange-300">{t('matrix.override')}</span>}
                    </li>
                  ))}
                  {items.length === 0 && <li className="text-xs text-mgray">—</li>}
                </ul>
              </div>
            );
          })}
        </div>
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('table.title')}</h2></div>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className="text-mgray text-left">
              <th className="px-4 py-2">{t('table.system')}</th><th>{t('table.unit')}</th><th className="text-right">{t('table.net')}</th>
              <th className="text-right">{t('table.roi')}</th><th className="text-right">{t('table.realised')}</th><th className="pl-3">{t('table.risk')}</th>
              <th>{t('table.recommendation')}</th><th>{t('table.decision')}</th>
            </tr></thead>
            <tbody>
              {data.items.map(i => (
                <tr key={i.system_id} className="border-t border-blue/10 align-top">
                  <td className="px-4 py-2"><Link href={`/systems/${i.system_id}`} className="text-white hover:underline">{i.name}</Link>
                    <div className="text-mgray">{i.validated_version ? t('table.validatedV', { v: i.validated_version }) : t('table.noCase')}
                      {i.latest_status && i.latest_status !== 'validated' && <span className={`ml-2 border rounded px-1 ${STATUS_CLS[i.latest_status]}`}>v{i.latest_version} · {t(`status.${i.latest_status}`)}</span>}</div></td>
                  <td className="text-mgray">{i.org_unit_name ?? '—'}</td>
                  <td className="text-right text-white">{money(i.metrics?.annual_net)}</td>
                  <td className="text-right text-white">{i.metrics?.roi_pct ?? '—'}{i.metrics?.roi_pct !== null && i.metrics ? '%' : ''}</td>
                  <td className="text-right text-white">{i.actuals ? money(i.actuals.benefit - i.actuals.cost) : '—'}</td>
                  <td className="pl-3">{i.risk_level === 'high' ? <span className="text-red-400">{i.reasons.filter(r => !r.startsWith('roi_') && r !== 'no_validated_case').map(r => t(`reasons.${r}`)).join(', ')}</span>
                    : <span className="text-mgray">{t('table.withinLimits', { score: i.max_risk_score })}</span>}</td>
                  <td className={REC_CLS[i.recommendation]}>{t(`rec.${i.recommendation}`)}</td>
                  <td>{i.last_decision ? <Link href={`/decisions?id=${i.last_decision.id}`} className="text-teal hover:underline">DEC-{String(i.last_decision.seq).padStart(4, '0')}</Link>
                    : data.can_decide ? <Link href="/decisions" className="text-mgray hover:text-teal">{t('table.recordDecision')}</Link> : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="px-4 py-3 text-[11px] text-mgray">{t('table.decisionHint')}</p>
      </div>

      <div className={PANEL}>
        <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('units.title')}</h2></div>
        <table className="w-full text-xs">
          <thead><tr className="text-mgray text-left"><th className="px-4 py-2">{t('units.unit')}</th><th className="text-right">{t('units.systems')}</th>
            <th className="text-right">{t('kpi.annualBenefit')}</th><th className="text-right">{t('kpi.annualCost')}</th><th className="text-right px-4">{t('kpi.annualNet')}</th></tr></thead>
          <tbody>
            {data.by_org_unit.map(g => (
              <tr key={g.org_unit_id ?? 'none'} className="border-t border-blue/10">
                <td className="px-4 py-1.5 text-white">{g.name ?? t('units.none')}</td><td className="text-right text-white">{g.systems}</td>
                <td className="text-right text-white">{money(g.annual_benefit)}</td><td className="text-right text-white">{money(g.annual_cost)}</td>
                <td className="text-right px-4 text-white">{money(g.annual_net)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {data.can_manage && (
          <div className="p-4 flex flex-wrap gap-2 items-center border-t border-blue/20">
            <input className={`${INPUT} w-36`} placeholder={t('units.code')} value={unitCode} onChange={e => setUnitCode(e.target.value)} />
            <input className={`${INPUT} flex-1 min-w-40`} placeholder={t('units.name')} value={unitName} onChange={e => setUnitName(e.target.value)} />
            <button className="px-3 py-1.5 rounded text-xs bg-teal/20 text-teal" disabled={!unitCode.trim() || !unitName.trim()}
                    onClick={() => run(async () => { await api.value.createOrgUnit(unitCode.trim(), unitName.trim()); setUnitCode(''); setUnitName(''); })}>
              {t('units.add')}</button>
          </div>
        )}
      </div>

      {queue && (
        <div className={PANEL}>
          <div className="p-4 border-b border-blue/20"><h2 className="text-sm font-semibold text-white">{t('validations.title')}</h2></div>
          <ul className="divide-y divide-blue/10">
            {queue.cases.map(c => (
              <li key={c.id} className="px-4 py-3 text-xs flex flex-wrap items-center gap-3">
                <Link href={`/systems/${c.system_id}`} className="text-white hover:underline">{c.system_name} · v{c.version}</Link>
                <span className="text-mgray">{t('validations.case', { net: money(c.metrics.annual_net), roi: c.metrics.roi_pct ?? '—', name: c.submitted_by_name ?? '—' })}</span>
                {queue.can_validate && c.submitted_by !== user?.id
                  ? <span className="ml-auto"><DecisionButtons t={t} onDecide={(o, n) => run(() => api.value.decideCase(c.id, o, n))} /></span>
                  : <span className="ml-auto text-mgray">{t('validations.otherPerson')}</span>}
              </li>
            ))}
            {queue.actuals.map(a => (
              <li key={a.id} className="px-4 py-3 text-xs flex flex-wrap items-center gap-3">
                <Link href={`/systems/${a.system_id}`} className="text-white hover:underline">{a.system_name} · {a.period}</Link>
                <span className="text-mgray">{t('validations.actual', { benefit: money(a.benefit_amount), cost: money(a.cost_amount), name: a.recorded_by_name ?? '—' })}</span>
                {queue.can_validate && a.recorded_by !== user?.id
                  ? <span className="ml-auto"><DecisionButtons t={t} onDecide={(o, n) => run(() => api.value.decideActual(a.id, o, n))} /></span>
                  : <span className="ml-auto text-mgray">{t('validations.otherPerson')}</span>}
              </li>
            ))}
            {queue.cases.length + queue.actuals.length === 0 && <li className="px-4 py-3 text-xs text-mgray">{t('validations.empty')}</li>}
          </ul>
        </div>
      )}
    </div>
  );
}

function Kpi({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className={`${PANEL} p-4`}>
      <div className="text-xs text-mgray">{label}</div>
      <div className="text-lg font-semibold text-white mt-1">{value}</div>
      {sub && <div className="text-[11px] text-mgray mt-1">{sub}</div>}
    </div>
  );
}
