// Wspólne style plakietek incydentów (044) — strony Next.js nie mogą eksportować nic poza komponentem.
import type { IncidentSeverity } from '@/lib/api';

export const SEVERITY_STYLE: Record<IncidentSeverity, string> = {
  critical: 'bg-red-900/60 text-red-300', major: 'bg-orange-900/40 text-orange-300', minor: 'bg-gray-500/20 text-mgray',
};
export const STATUS_STYLE: Record<string, string> = {
  open: 'border-orange-700 text-orange-300', investigating: 'border-blue/40 text-blue-300', contained: 'border-purple-700 text-purple-300',
  closed: 'border-green-700 text-green-300', rejected: 'border-blue/30 text-mgray',
};
