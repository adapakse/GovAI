'use client';

// Zasoby AI z subskrypcji Azure klienta powiązane z systemem (052, etap 3c) — na karcie systemu AI.

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, DiscoveredResource } from '@/lib/api';

const PANEL = 'bg-navy rounded-lg border border-blue/30';

export default function DiscoveredResourcesPanel({ systemId }: { systemId: string }) {
  const t = useTranslations('discovery');
  const [items, setItems] = useState<DiscoveredResource[] | null>(null);

  useEffect(() => {
    api.discovery.forSystem(systemId).then(setItems).catch(() => setItems([]));
  }, [systemId]);

  if (!items || items.length === 0) return null;
  return (
    <div className={PANEL}>
      <div className="p-4 border-b border-blue/20 flex items-center justify-between">
        <h2 className="text-sm font-semibold text-white">{t('systemPanel.title')}</h2>
        <Link href="/discovery" className="text-xs text-teal hover:underline">{t('systemPanel.open')}</Link>
      </div>
      <ul className="divide-y divide-blue/10">
        {items.map(r => (
          <li key={r.id} className="px-4 py-2.5 text-sm flex flex-wrap items-center gap-3">
            <span className="text-white">{r.name}</span>
            <span className="text-xs text-mgray">{t(`types.${r.resource_type.replace(/[./]/g, '_')}`)} · {r.location ?? '—'}</span>
            <span className="text-xs text-mgray">{r.deployments.map(d => d.model || d.name).join(', ') || '—'}</span>
            <span className={`ml-auto text-xs ${r.coverage === 'unmanaged' ? 'text-orange-300' : r.coverage === 'known' ? 'text-mgray' : 'text-green-400'}`}>{t(`coverage.${r.coverage}`)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
