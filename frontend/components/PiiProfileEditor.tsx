'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, PiiAction, PiiProfile, PiiProfileTemplates } from '@/lib/api';

// Profil PII agenta (docs/local-gateway-design.md §8): szablon → macierz kategoria → akcja, tryb cienia,
// wyjątki organizacji. null = profil wyprowadzony z trybu PII (mask/audit/block) — dotychczasowe zachowanie.
type Props = {
  value: PiiProfile | null;
  onChange: (profile: PiiProfile | null) => void;
  disabled?: boolean;
};

const SELECT = 'bg-dark border border-blue/30 rounded-lg px-2 py-1.5 text-sm text-white focus:outline-none focus:border-teal';

export default function PiiProfileEditor({ value, onChange, disabled }: Props) {
  const t = useTranslations('agents.piiProfile');
  const [meta, setMeta] = useState<PiiProfileTemplates | null>(null);

  useEffect(() => { api.agents.piiProfileTemplates().then(setMeta).catch(() => setMeta(null)); }, []);

  if (!meta) return <p className="text-xs text-mgray/50">{t('loading')}</p>;

  function applyTemplate(name: string) {
    if (name === '') { onChange(null); return; }
    if (name === 'custom') { onChange({ ...(value ?? meta!.templates[Object.keys(meta!.templates)[0]]), template: 'custom' }); return; }
    const tpl = meta!.templates[name];
    onChange({ ...tpl, shadow: value?.shadow ?? true, allowlist: value?.allowlist ?? [] });
  }

  function setCategory(category: string, action: PiiAction) {
    if (!value) return;
    onChange({ ...value, template: 'custom', by_category: { ...value.by_category, [category]: action } });
  }

  const templateValue = value ? (value.template ?? 'custom') : '';

  return (
    <div className="space-y-3">
      <div>
        <label className="text-xs text-mgray mb-1 block">{t('template')}</label>
        <select className={`w-full ${SELECT}`} value={templateValue} disabled={disabled}
                onChange={e => applyTemplate(e.target.value)}>
          <option value="">{t('templates.legacy')}</option>
          {Object.keys(meta.templates).map(name => (
            <option key={name} value={name}>{t(`templates.${name}`)}</option>
          ))}
          <option value="custom">{t('templates.custom')}</option>
        </select>
        <p className="text-xs text-mgray/50 mt-1">
          {templateValue ? t(`templateHints.${templateValue}`) : t('templateHints.legacy')}
        </p>
      </div>

      {value && (
        <>
          <div className="grid grid-cols-1 gap-2">
            <div className="flex items-center gap-2 text-xs text-mgray">
              <span className="w-44">{t('default')}</span>
              <select className={SELECT} value={value.default} disabled={disabled}
                      onChange={e => onChange({ ...value, template: 'custom', default: e.target.value as PiiAction })}>
                {meta.actions.map(a => <option key={a} value={a}>{t(`actions.${a}`)}</option>)}
              </select>
            </div>
            {meta.categories.map(cat => (
              <div key={cat} className="flex items-center gap-2 text-xs text-mgray">
                <span className="w-44" title={t(`categoryHints.${cat}`)}>{t(`categories.${cat}`)}</span>
                <select className={SELECT} value={value.by_category[cat] ?? ''} disabled={disabled}
                        onChange={e => setCategory(cat, e.target.value as PiiAction)}>
                  <option value="">{t('inherit', { action: t(`actions.${value.default}`) })}</option>
                  {meta.actions.map(a => <option key={a} value={a}>{t(`actions.${a}`)}</option>)}
                </select>
              </div>
            ))}
          </div>

          <label className="flex items-start gap-2 text-xs text-mgray cursor-pointer">
            <input type="checkbox" className="mt-0.5" checked={!!value.shadow} disabled={disabled}
                   onChange={e => onChange({ ...value, shadow: e.target.checked })} />
            <span>
              <span className="text-white">{t('shadow')}</span>
              <span className="block text-mgray/50">{t('shadowHint')}</span>
            </span>
          </label>

          <div>
            <label className="text-xs text-mgray mb-1 block">{t('allowlist')}</label>
            <textarea rows={2} disabled={disabled}
              className="w-full bg-dark border border-blue/30 rounded-lg px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-teal resize-none"
              value={(value.allowlist ?? []).join('\n')}
              onChange={e => onChange({ ...value, allowlist: e.target.value.split('\n').map(s => s.trim()).filter(Boolean) })} />
            <p className="text-xs text-mgray/50 mt-1">{t('allowlistHint')}</p>
          </div>
        </>
      )}
    </div>
  );
}
