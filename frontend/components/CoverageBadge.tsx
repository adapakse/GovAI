'use client';

import { useTranslations } from 'next-intl';
import type { Coverage } from '@/lib/api';

// Pokrycie systemu AI monitoringiem bramki (migracja 032): liczone z komponentów po stronie API.
export const COVERAGE_STYLE: Record<Coverage, string> = {
  unmanaged: 'bg-red-500/15 text-red-300',
  known: 'bg-gray-500/20 text-mgray',
  monitored: 'bg-blue-500/15 text-blue-300',
  controlled: 'bg-green-500/15 text-green-400',
};

export default function CoverageBadge({ coverage }: { coverage: Coverage }) {
  const t = useTranslations('systems');
  return (
    <span className={`text-xs px-2 py-0.5 rounded ${COVERAGE_STYLE[coverage]}`} title={t(`coverageHelp.${coverage}`)}>
      {t(`coverage.${coverage}`)}
    </span>
  );
}
