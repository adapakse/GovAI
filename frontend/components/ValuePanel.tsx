'use client';

// Wartość biznesowa systemu AI (054; CEO-02): przypadek wartości (wersje, walidacja Finansów), wyniki kwartałów,
// koszt użycia modeli informacyjnie. Na karcie systemu AI.

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import {
  api, OrgUnit, SystemValue, ValueBenefitKind, ValueBenefitLine, ValueCase, ValueCostKind, ValueCostLine,
} from '@/lib/api';
import { useAuth } from '@/components/AuthProvider';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';
const INPUT = 'bg-dark border border-blue/30 rounded px-2 py-1 text-sm text-white';
const BTN = 'px-3 py-1.5 rounded text-xs font-medium';
const BENEFIT_KINDS: ValueBenefitKind[] = ['cash_savings', 'released_capacity', 'additional_revenue', 'avoided_losses'];
const COST_KINDS: ValueCostKind[] = ['licences', 'development', 'run_and_support', 'staff', 'infrastructure', 'other'];
const READ = ['value.manage', 'value.validate', 'decisions.record', 'risk.accept', 'risk.assess', 'internal_audit.read'];

export const STATUS_CLS: Record<string, string> = {
  draft: 'text-mgray border-mgray/40', submitted: 'text-orange-300 border-orange-300/40',
  validated: 'text-green-400 border-green-400/40', rejected: 'text-red-400 border-red-400/40',
  pending: 'text-orange-300 border-orange-300/40',
};

export function useMoney(currency: string) {
  const fmt = useFormat();
  return (v: number | null | undefined) =>
    v === null || v === undefined ? '—' : fmt.number(v, { style: 'currency', currency, maximumFractionDigits: 0 });
}

function currentQuarter(back: number): string {
  const d = new Date();
  let q = Math.floor(d.getMonth() / 3) - back;
  const y = d.getFullYear() + Math.floor(q / 4);
  q = ((q % 4) + 4) % 4;
  return `${y}-Q${q + 1}`;
}

export default function ValuePanel({ systemId }: { systemId: string }) {
  const t = useTranslations('value');
  const { user } = useAuth();
  const fmt = useFormat();
  const [data, setData] = useState<SystemValue | null>(null);
  const [units, setUnits] = useState<OrgUnit[]>([]);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canRead = (user?.permissions ?? []).some(p => READ.includes(p));

  const load = useCallback(() => {
    api.value.forSystem(systemId).then(setData).catch(() => setData(null));
  }, [systemId]);
  useEffect(() => {
    if (!canRead) return;
    load();
    api.value.orgUnits().then(setUnits).catch(() => setUnits([]));
  }, [canRead, load]);

  if (!canRead || !data) return null;
  const money = (v: number | null | undefined) =>
    v === null || v === undefined ? '—' : fmt.number(v, { style: 'currency', currency: data.currency, maximumFractionDigits: 0 });
  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };
  const cur = data.current;
  const shown = cur && cur.status !== 'draft' ? cur : (data.validated ?? cur);
  const editable = data.can_manage && (!cur || cur.status !== 'submitted');

  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-semibold text-white">{t('panel.title')}</h2>
        {cur && <span className={`text-xs border rounded px-2 py-0.5 ${STATUS_CLS[cur.status]}`}>v{cur.version} · {t(`status.${cur.status}`)}</span>}
        {data.validated && cur && data.validated.id !== cur.id && (
          <span className="text-xs text-mgray">{t('panel.validatedVersion', { version: data.validated.version })}</span>
        )}
        <Link href="/value" className="ml-auto text-xs text-teal hover:underline">{t('panel.portfolio')}</Link>
      </div>
      {error && <p className="px-4 pt-3 text-xs text-red-400">{error}</p>}

      <div className="p-4 space-y-4">
        {!cur && !editing && <p className="text-sm text-mgray">{t('panel.empty')}</p>}

        {shown && !editing && <CaseView c={shown} money={money} t={t} />}

        {cur?.status === 'rejected' && cur.validation_note && (
          <p className="text-xs text-red-400">{t('panel.rejectedNote', { name: cur.validated_by_name ?? '—', note: cur.validation_note })}</p>
        )}
        {cur?.status === 'draft' && !editing && <p className="text-xs text-mgray">{t('panel.draftPending', { version: cur.version })}</p>}

        <p className="text-xs text-mgray">
          {t('panel.modelUsage', { annual: money(data.model_usage.annual), eur90: fmt.number(data.model_usage.cost_eur_90d, { style: 'currency', currency: 'EUR' }) })}
        </p>

        {editing ? (
          <CaseEditor initial={cur && cur.status !== 'validated' ? cur : data.validated ?? cur} units={units} orgUnitId={data.org_unit_id}
                      t={t} onCancel={() => setEditing(false)}
                      onSave={body => run(async () => { await api.value.save(systemId, body); setEditing(false); })} />
        ) : (
          <div className="flex flex-wrap gap-2">
            {editable && <button className={`${BTN} bg-teal/20 text-teal`} onClick={() => setEditing(true)}>{cur ? t('actions.edit') : t('actions.create')}</button>}
            {data.can_manage && cur && (cur.status === 'draft' || cur.status === 'rejected') && (
              <>
                <button className={`${BTN} bg-blue/30 text-white`} onClick={() => run(() => api.value.submit(systemId))}>{t('actions.submit')}</button>
                <button className={`${BTN} text-mgray hover:text-red-400`} onClick={() => run(() => api.value.deleteDraft(systemId))}>{t('actions.deleteDraft')}</button>
              </>
            )}
            {data.can_validate && cur?.status === 'submitted' && cur.submitted_by !== user?.id && (
              <DecisionButtons t={t} onDecide={(o, n) => run(() => api.value.decideCase(cur.id, o, n))} />
            )}
            {cur?.status === 'submitted' && <span className="text-xs text-orange-300 self-center">{t('panel.awaiting', { name: cur.submitted_by_name ?? '—' })}</span>}
          </div>
        )}

        <Actuals data={data} money={money} t={t} userId={user?.id} run={run} />
      </div>
    </div>
  );
}

type T = ReturnType<typeof useTranslations>;

function CaseView({ c, money, t }: { c: ValueCase; money: (v: number | null) => string; t: T }) {
  const m = c.metrics;
  return (
    <div className="space-y-3">
      {c.summary && <p className="text-sm text-white">{c.summary}</p>}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <Metric label={t('metrics.annualBenefit')} value={money(m.annual_benefit)} />
        <Metric label={t('metrics.annualCost')} value={money(m.annual_cost)} sub={t('metrics.costSub', { oneOff: money(m.one_off_cost), years: m.horizon_years })} />
        <Metric label={t('metrics.annualNet')} value={money(m.annual_net)} accent={m.annual_net >= 0 ? 'text-green-400' : 'text-red-400'} />
        <Metric label={t('metrics.roi')} value={m.roi_pct === null ? '—' : `${m.roi_pct}%`} />
        <Metric label={t('metrics.payback')} value={m.payback_months === null ? '—' : t('metrics.months', { n: m.payback_months })} />
      </div>
      <table className="w-full text-xs">
        <thead><tr className="text-mgray text-left"><th className="py-1">{t('lines.benefit')}</th><th>{t('lines.kind')}</th><th className="text-right">{t('lines.annual')}</th></tr></thead>
        <tbody>
          {c.benefits.map((b, i) => (
            <tr key={i} className="border-t border-blue/10"><td className="py-1 text-white">{b.description}{b.hours_per_year ? ` (${t('lines.hours', { n: b.hours_per_year })})` : ''}</td>
              <td className="text-mgray">{t(`benefitKinds.${b.kind}`)}</td><td className="text-right text-white">{money(b.annual_amount)}</td></tr>
          ))}
        </tbody>
        <thead><tr className="text-mgray text-left"><th className="pt-3 pb-1">{t('lines.cost')}</th><th className="pt-3">{t('lines.kind')}</th><th className="pt-3 text-right">{t('lines.amount')}</th></tr></thead>
        <tbody>
          {c.costs.map((x, i) => (
            <tr key={i} className="border-t border-blue/10"><td className="py-1 text-white">{x.description}</td>
              <td className="text-mgray">{t(`costKinds.${x.kind}`)} · {t(`recurrence.${x.recurrence}`)}</td><td className="text-right text-white">{money(x.amount)}</td></tr>
          ))}
        </tbody>
      </table>
      {c.assumptions && <p className="text-xs text-mgray">{t('panel.assumptions')}: {c.assumptions}</p>}
      {c.status === 'validated' && (
        <p className="text-xs text-green-400">{t('panel.validatedBy', { name: c.validated_by_name ?? '—', date: (c.validated_at ?? '').slice(0, 10) })}{c.validation_note ? ` — ${c.validation_note}` : ''}</p>
      )}
    </div>
  );
}

function Metric({ label, value, sub, accent }: { label: string; value: string; sub?: string; accent?: string }) {
  return (
    <div className="bg-dark rounded p-2.5">
      <div className="text-[11px] text-mgray">{label}</div>
      <div className={`text-sm font-semibold ${accent ?? 'text-white'}`}>{value}</div>
      {sub && <div className="text-[11px] text-mgray">{sub}</div>}
    </div>
  );
}

export function DecisionButtons({ t, onDecide }: { t: T; onDecide: (o: 'validated' | 'rejected', note?: string) => void }) {
  const [note, setNote] = useState('');
  return (
    <span className="flex flex-wrap items-center gap-2">
      <input className={`${INPUT} w-56`} placeholder={t('actions.notePlaceholder')} value={note} onChange={e => setNote(e.target.value)} />
      <button className={`${BTN} bg-green-600/30 text-green-300`} onClick={() => onDecide('validated', note || undefined)}>{t('actions.validate')}</button>
      <button className={`${BTN} bg-red-600/30 text-red-300`} disabled={!note.trim()} title={t('actions.rejectHint')}
              onClick={() => onDecide('rejected', note)}>{t('actions.reject')}</button>
    </span>
  );
}

function CaseEditor({ initial, units, orgUnitId, t, onSave, onCancel }: {
  initial: ValueCase | null; units: OrgUnit[]; orgUnitId: string | null; t: T;
  onSave: (body: Parameters<typeof api.value.save>[1]) => void; onCancel: () => void;
}) {
  const [summary, setSummary] = useState(initial?.summary ?? '');
  const [assumptions, setAssumptions] = useState(initial?.assumptions ?? '');
  const [horizon, setHorizon] = useState(initial?.horizon_years ?? 3);
  const [unit, setUnit] = useState(orgUnitId ?? '');
  const [benefits, setBenefits] = useState<ValueBenefitLine[]>(initial?.benefits ?? []);
  const [costs, setCosts] = useState<ValueCostLine[]>(initial?.costs ?? []);
  const setB = (i: number, p: Partial<ValueBenefitLine>) => setBenefits(bs => bs.map((b, j) => (j === i ? { ...b, ...p } : b)));
  const setC = (i: number, p: Partial<ValueCostLine>) => setCosts(cs => cs.map((c, j) => (j === i ? { ...c, ...p } : c)));
  return (
    <div className="space-y-3">
      {initial?.status === 'validated' && <p className="text-xs text-orange-300">{t('editor.newVersion')}</p>}
      <textarea className={`${INPUT} w-full`} rows={2} placeholder={t('editor.summary')} value={summary} onChange={e => setSummary(e.target.value)} />
      <textarea className={`${INPUT} w-full`} rows={2} placeholder={t('editor.assumptions')} value={assumptions} onChange={e => setAssumptions(e.target.value)} />
      <div className="flex flex-wrap gap-4 items-center text-xs text-mgray">
        <label>{t('editor.horizon')} <input type="number" min={1} max={10} className={`${INPUT} w-16 ml-1`} value={horizon} onChange={e => setHorizon(Number(e.target.value) || 1)} /></label>
        <label>{t('editor.orgUnit')} <select className={`${INPUT} ml-1`} value={unit} onChange={e => setUnit(e.target.value)}>
          <option value="">{t('editor.noUnit')}</option>
          {units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
        </select></label>
      </div>
      <div className="space-y-1.5">
        <div className="text-xs font-semibold text-white">{t('lines.benefits')}</div>
        {benefits.map((b, i) => (
          <div key={i} className="flex flex-wrap gap-2">
            <select className={INPUT} value={b.kind} onChange={e => setB(i, { kind: e.target.value as ValueBenefitKind })}>
              {BENEFIT_KINDS.map(k => <option key={k} value={k}>{t(`benefitKinds.${k}`)}</option>)}
            </select>
            <input className={`${INPUT} flex-1 min-w-40`} placeholder={t('lines.description')} value={b.description} onChange={e => setB(i, { description: e.target.value })} />
            <input type="number" min={0} className={`${INPUT} w-32`} placeholder={t('lines.annual')} value={b.annual_amount} onChange={e => setB(i, { annual_amount: Number(e.target.value) })} />
            {b.kind === 'released_capacity' && (
              <input type="number" min={0} className={`${INPUT} w-24`} placeholder={t('lines.hoursPh')} value={b.hours_per_year ?? ''}
                     onChange={e => setB(i, { hours_per_year: e.target.value === '' ? null : Number(e.target.value) })} />
            )}
            <button className="text-xs text-mgray hover:text-red-400" onClick={() => setBenefits(bs => bs.filter((_, j) => j !== i))}>✕</button>
          </div>
        ))}
        <button className="text-xs text-teal" onClick={() => setBenefits(bs => [...bs, { kind: 'cash_savings', description: '', annual_amount: 0 }])}>+ {t('lines.addBenefit')}</button>
      </div>
      <div className="space-y-1.5">
        <div className="text-xs font-semibold text-white">{t('lines.costs')}</div>
        {costs.map((c, i) => (
          <div key={i} className="flex flex-wrap gap-2">
            <select className={INPUT} value={c.kind} onChange={e => setC(i, { kind: e.target.value as ValueCostKind })}>
              {COST_KINDS.map(k => <option key={k} value={k}>{t(`costKinds.${k}`)}</option>)}
            </select>
            <input className={`${INPUT} flex-1 min-w-40`} placeholder={t('lines.description')} value={c.description} onChange={e => setC(i, { description: e.target.value })} />
            <input type="number" min={0} className={`${INPUT} w-32`} placeholder={t('lines.amount')} value={c.amount} onChange={e => setC(i, { amount: Number(e.target.value) })} />
            <select className={INPUT} value={c.recurrence} onChange={e => setC(i, { recurrence: e.target.value as 'one_off' | 'annual' })}>
              <option value="annual">{t('recurrence.annual')}</option><option value="one_off">{t('recurrence.one_off')}</option>
            </select>
            <button className="text-xs text-mgray hover:text-red-400" onClick={() => setCosts(cs => cs.filter((_, j) => j !== i))}>✕</button>
          </div>
        ))}
        <button className="text-xs text-teal" onClick={() => setCosts(cs => [...cs, { kind: 'licences', description: '', amount: 0, recurrence: 'annual' }])}>+ {t('lines.addCost')}</button>
        <p className="text-[11px] text-mgray">{t('editor.modelUsageNote')}</p>
      </div>
      <div className="flex gap-2">
        <button className={`${BTN} bg-teal/20 text-teal`} onClick={() => onSave({
          summary: summary || null, assumptions: assumptions || null, horizon_years: horizon,
          benefits: benefits.filter(b => b.description.trim()), costs: costs.filter(c => c.description.trim()),
          org_unit_id: unit || null, set_org_unit: (unit || null) !== orgUnitId,
        })}>{t('actions.saveDraft')}</button>
        <button className={`${BTN} text-mgray`} onClick={onCancel}>{t('actions.cancel')}</button>
      </div>
    </div>
  );
}

function Actuals({ data, money, t, userId, run }: {
  data: SystemValue; money: (v: number | null) => string; t: T; userId?: string; run: (fn: () => Promise<unknown>) => void;
}) {
  const [period, setPeriod] = useState(currentQuarter(1));
  const [benefit, setBenefit] = useState('');
  const [cost, setCost] = useState('');
  const [note, setNote] = useState('');
  if (!data.actuals.length && !data.can_manage) return null;
  return (
    <div className="space-y-2 border-t border-blue/20 pt-3">
      <div className="text-xs font-semibold text-white">{t('actuals.title')}</div>
      {data.actuals.length > 0 && (
        <table className="w-full text-xs">
          <thead><tr className="text-mgray text-left"><th className="py-1">{t('actuals.period')}</th><th className="text-right">{t('actuals.benefit')}</th>
            <th className="text-right">{t('actuals.cost')}</th><th className="pl-3">{t('actuals.status')}</th><th /></tr></thead>
          <tbody>
            {data.actuals.map(a => (
              <tr key={a.id} className="border-t border-blue/10">
                <td className="py-1 text-white">{a.period}</td><td className="text-right text-white">{money(a.benefit_amount)}</td>
                <td className="text-right text-white">{money(a.cost_amount)}</td>
                <td className="pl-3"><span className={`border rounded px-1.5 ${STATUS_CLS[a.status]}`}>{t(`status.${a.status}`)}</span>
                  {a.validation_note && <span className="text-mgray ml-2">{a.validation_note}</span>}</td>
                <td className="text-right">
                  {data.can_validate && a.status === 'pending' && a.recorded_by !== userId && (
                    <DecisionButtons t={t} onDecide={(o, n) => run(() => api.value.decideActual(a.id, o, n))} />
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data.can_manage && (
        <div className="flex flex-wrap gap-2 items-center">
          <input className={`${INPUT} w-24`} value={period} onChange={e => setPeriod(e.target.value)} placeholder="2026-Q4" />
          <input type="number" min={0} className={`${INPUT} w-32`} value={benefit} onChange={e => setBenefit(e.target.value)} placeholder={t('actuals.benefit')} />
          <input type="number" min={0} className={`${INPUT} w-32`} value={cost} onChange={e => setCost(e.target.value)} placeholder={t('actuals.cost')} />
          <input className={`${INPUT} flex-1 min-w-40`} value={note} onChange={e => setNote(e.target.value)} placeholder={t('actuals.note')} />
          <button className={`${BTN} bg-blue/30 text-white`} disabled={!benefit || !cost}
                  onClick={() => run(async () => {
                    await api.value.recordActual(data.system_id, { period, benefit_amount: Number(benefit), cost_amount: Number(cost), note: note || null });
                    setBenefit(''); setCost(''); setNote('');
                  })}>{t('actuals.record')}</button>
        </div>
      )}
    </div>
  );
}
