'use client';

import { useMemo, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Agent, FeatureRule, FeatureRuleMatch, FeatureRuleSource } from '@/lib/api';

// Reguły funkcji agenta (docs/gateway-api.md §6a): gdy jedna aplikacja woła kilka funkcji jednym kluczem,
// bramka rozpoznaje funkcję po komunikacie systemowym albo nazwie schematu odpowiedzi. Reguła może też
// skierować wywołanie do agenta docelowego tej samej organizacji (E8.7). Kolejność ma znaczenie — wygrywa
// pierwsza pasująca. Limity i dopasowanie jak w gateway/attribution.py.
export const MAX_FEATURE_RULES = 20;
const MAX_PATTERN_LEN = 200;
const SOURCES: FeatureRuleSource[] = ['system', 'schema_name'];
const MATCHES: FeatureRuleMatch[] = ['prefix', 'contains', 'regex'];
const INPUT = 'bg-dark border border-blue/30 rounded-lg px-2 py-1.5 text-sm text-white focus:outline-none focus:border-teal';

type Props = {
  value: FeatureRule[];
  onChange: (rules: FeatureRule[]) => void;
  agentId: string;
  // Aktywni agenci organizacji — kandydaci na agenta docelowego
  agents: Agent[];
  disabled?: boolean;
};

// Błąd reguły (klucz tłumaczenia featureRules.errors.*) albo null — ta sama walidacja co w API.
export function featureRuleError(rule: FeatureRule): string | null {
  const pattern = rule.pattern.trim();
  if (!pattern) return 'patternRequired';
  if (pattern.length > MAX_PATTERN_LEN) return 'patternTooLong';
  if (!rule.feature.trim()) return 'featureRequired';
  if (rule.match === 'regex' && regexFor(pattern) === undefined) return 'regexInvalid';
  return null;
}

// RegExp JS jest zbliżony do re Pythona w bramce; składnia tylko z Pythona (np. (?P<n>…)) daje undefined.
function regexFor(pattern: string): RegExp | undefined {
  try {
    return new RegExp(pattern, 'is');
  } catch {
    return undefined;
  }
}

// Podgląd dopasowania — odwzorowanie match_rule z gateway/attribution.py.
function matchRule(rules: FeatureRule[], texts: Record<FeatureRuleSource, string>): number {
  for (let i = 0; i < rules.length; i++) {
    const r = rules[i];
    const pattern = r.pattern.trim().slice(0, MAX_PATTERN_LEN);
    const text = texts[r.source] ?? '';
    if (!pattern || !r.feature.trim() || !text) continue;
    const lowered = text.toLowerCase();
    let hit = false;
    if (r.match === 'prefix') hit = lowered.trimStart().startsWith(pattern.toLowerCase());
    else if (r.match === 'contains') hit = lowered.includes(pattern.toLowerCase());
    else hit = !!regexFor(pattern)?.test(text);
    if (hit) return i;
  }
  return -1;
}

export default function FeatureRulesEditor({ value, onChange, agentId, agents, disabled }: Props) {
  const t = useTranslations('agents.featureRules');
  const [sample, setSample] = useState<Record<FeatureRuleSource, string>>({ system: '', schema_name: '' });

  const targets = useMemo(() => agents.filter(a => a.id !== agentId && a.status === 'active'), [agents, agentId]);
  const agentName = (id?: string) => agents.find(a => a.id === id)?.name;

  function update(i: number, patch: Partial<FeatureRule>) {
    onChange(value.map((r, j) => {
      if (j !== i) return r;
      const next = { ...r, ...patch };
      if (!next.agent_id) delete next.agent_id;
      return next;
    }));
  }

  function move(i: number, delta: number) {
    const j = i + delta;
    if (j < 0 || j >= value.length) return;
    const next = [...value];
    [next[i], next[j]] = [next[j], next[i]];
    onChange(next);
  }

  function add() {
    onChange([...value, { source: 'system', match: 'prefix', pattern: '', feature: '' }]);
  }

  const hasSample = !!(sample.system.trim() || sample.schema_name.trim());
  const matched = hasSample ? matchRule(value, sample) : -1;

  return (
    <div className="space-y-3">
      <p className="text-xs text-mgray/70">{t('intro')}</p>

      {value.length === 0 && <p className="text-xs text-mgray/50 italic">{t('empty')}</p>}

      {value.map((rule, i) => {
        const error = featureRuleError(rule);
        const target = rule.agent_id;
        const targetMissing = !!target && !targets.some(a => a.id === target);
        return (
          <div key={i} className={`border rounded-lg p-3 space-y-2 ${
            hasSample && matched === i ? 'border-teal bg-teal/5' : 'border-blue/30 bg-dark/40'}`}>
            <div className="flex items-center gap-2 text-xs text-mgray">
              <span className="font-mono text-mgray/60">#{i + 1}</span>
              {hasSample && matched === i && <span className="text-teal font-semibold">{t('preview.matchedBadge')}</span>}
              <div className="ml-auto flex gap-1">
                <button type="button" disabled={disabled || i === 0} onClick={() => move(i, -1)}
                        className="px-2 py-0.5 border border-blue/30 rounded hover:bg-blue/20 disabled:opacity-30"
                        aria-label={t('moveUp')} title={t('moveUp')}>↑</button>
                <button type="button" disabled={disabled || i === value.length - 1} onClick={() => move(i, 1)}
                        className="px-2 py-0.5 border border-blue/30 rounded hover:bg-blue/20 disabled:opacity-30"
                        aria-label={t('moveDown')} title={t('moveDown')}>↓</button>
                <button type="button" disabled={disabled} onClick={() => onChange(value.filter((_, j) => j !== i))}
                        className="px-2 py-0.5 border border-red-700/50 text-red-400 rounded hover:bg-red-900/30 disabled:opacity-30">
                  {t('remove')}
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-4 gap-2">
              <div>
                <label className="text-xs text-mgray mb-1 block">{t('fields.source')}</label>
                <select className={`w-full ${INPUT}`} value={rule.source} disabled={disabled}
                        onChange={e => update(i, { source: e.target.value as FeatureRuleSource })}>
                  {SOURCES.map(s => <option key={s} value={s}>{t(`sources.${s}`)}</option>)}
                </select>
              </div>
              <div>
                <label className="text-xs text-mgray mb-1 block">{t('fields.match')}</label>
                <select className={`w-full ${INPUT}`} value={rule.match} disabled={disabled}
                        onChange={e => update(i, { match: e.target.value as FeatureRuleMatch })}>
                  {MATCHES.map(m => <option key={m} value={m}>{t(`matches.${m}`)}</option>)}
                </select>
              </div>
              <div className="md:col-span-2">
                <label className="text-xs text-mgray mb-1 block">{t('fields.pattern')}</label>
                <input className={`w-full font-mono ${INPUT}`} value={rule.pattern} disabled={disabled}
                       maxLength={MAX_PATTERN_LEN}
                       placeholder={rule.source === 'schema_name' ? t('placeholders.schemaName') : t('placeholders.system')}
                       onChange={e => update(i, { pattern: e.target.value })} />
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              <div>
                <label className="text-xs text-mgray mb-1 block">{t('fields.feature')}</label>
                <input className={`w-full font-mono ${INPUT}`} value={rule.feature} disabled={disabled} maxLength={64}
                       placeholder={t('placeholders.feature')}
                       onChange={e => update(i, { feature: e.target.value })} />
              </div>
              <div>
                <label className="text-xs text-mgray mb-1 block">{t('fields.target')}</label>
                <select className={`w-full ${INPUT}`} value={target ?? ''} disabled={disabled}
                        onChange={e => update(i, { agent_id: e.target.value || undefined })}>
                  <option value="">{t('targetSelf')}</option>
                  {targetMissing && <option value={target}>{agentName(target) ?? target} — {t('targetInactive')}</option>}
                  {targets.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
                </select>
              </div>
            </div>

            <p className="text-xs text-mgray/50">{t(`matchHints.${rule.match}`)}</p>
            {error && <p className="text-xs text-red-400">{t(`errors.${error}`)}</p>}
            {targetMissing && <p className="text-xs text-red-400">{t('errors.targetInactive')}</p>}
          </div>
        );
      })}

      <button type="button" onClick={add} disabled={disabled || value.length >= MAX_FEATURE_RULES}
              className="text-xs text-teal border border-teal/30 px-3 py-1.5 rounded hover:bg-teal/10 disabled:opacity-30">
        {value.length >= MAX_FEATURE_RULES ? t('limitReached', { max: MAX_FEATURE_RULES }) : t('add')}
      </button>

      {value.length > 0 && (
        <div className="border-t border-blue/20 pt-3 space-y-2">
          <h5 className="text-xs font-semibold text-white">{t('preview.title')}</h5>
          <p className="text-xs text-mgray/50">{t('preview.hint')}</p>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            <textarea rows={3} className={`w-full resize-none ${INPUT}`} placeholder={t('preview.systemPlaceholder')}
                      value={sample.system} onChange={e => setSample(s => ({ ...s, system: e.target.value }))} />
            <input className={`w-full font-mono h-fit ${INPUT}`} placeholder={t('preview.schemaPlaceholder')}
                   value={sample.schema_name} onChange={e => setSample(s => ({ ...s, schema_name: e.target.value }))} />
          </div>
          {hasSample && (
            <p className={`text-xs ${matched >= 0 ? 'text-teal' : 'text-yellow-400'}`}>
              {matched >= 0
                ? t('preview.result', {
                    n: matched + 1,
                    feature: value[matched].feature.trim(),
                    agent: agentName(value[matched].agent_id) ?? t('preview.thisAgent'),
                  })
                : t('preview.noMatch')}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
