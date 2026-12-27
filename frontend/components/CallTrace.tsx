'use client';

// Oś czasu wywołania (etap 2b, CTO-03): zdarzenia audytu skorelowane po call_id / task_id — PII, polityki,
// próby u dostawców i przełączenie, odpowiedź, narzędzia (obserwowane — wykonanie poza bramką), nadzór, incydenty.

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, CallTrace as Trace, TraceStep } from '@/lib/api';
import { useFormat } from '@/lib/format';

const KIND_COLOR: Record<string, string> = {
  pii: 'bg-yellow-400', policy: 'bg-red-400', attempt: 'bg-orange-300', failover: 'bg-orange-300', event: 'bg-teal',
  tools_declared: 'bg-blue-300', tool_calls: 'bg-blue-300', oversight: 'bg-purple-300',
};

export default function CallTrace({ callId, taskId }: { callId?: string; taskId?: string }) {
  const t = useTranslations('audit');
  const fmt = useFormat();
  const [trace, setTrace] = useState<Trace | null>(null);
  const [error, setError] = useState('');
  const [mode, setMode] = useState<'call' | 'task'>('call');

  useEffect(() => {
    setTrace(null); setError('');
    const p = mode === 'task' && taskId ? api.audit.traceTask(taskId) : callId ? api.audit.trace(callId) : null;
    if (!p) return;
    p.then(setTrace).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, [callId, taskId, mode]);

  const line = (s: TraceStep): string => {
    switch (s.kind) {
      case 'pii': return t('trace.pii', { count: Number(s.count), categories: (s.categories as string[]).join(', ') }) + (s.shadow ? ` · ${t('trace.shadow')}` : '');
      case 'policy': return `${String(s.result)}${s.policy_id ? ` · ${s.policy_id}` : ''}${s.reason ? ` · ${s.reason}` : ''}`;
      case 'attempt': return t('trace.attempt', { kind: String(s.attempt_kind), provider: String(s.provider ?? '—'), model: String(s.model ?? ''), result: String(s.result), error: String(s.error ?? s.http_status ?? '') });
      case 'failover': return t('trace.failover', { from: String(s.from_provider), to: String(s.to_provider), model: String(s.model ?? '') });
      case 'event': return `${String(s.event_type)} · ${String(s.result)}${s.provider ? ` · ${s.provider}` : ''}${s.model ? ` · ${s.model}` : ''}${s.latency_ms ? ` · ${s.latency_ms} ms` : ''}${s.cost_eur != null ? ` · ${Number(s.cost_eur).toFixed(5)} €` : ''}${s.block_reason ? ` · ${s.block_reason}` : ''}`;
      case 'tools_declared': return t('trace.toolsDeclared', { list: (s.tools as string[]).join(', ') });
      case 'tool_calls': return t('trace.toolCalls', { list: (s.tools as string[]).join(', ') });
      case 'oversight': return t('trace.oversight', { status: String(s.status), type: String(s.decision_type ?? '') });
      default: return '';
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-xs">
        <span className="text-mgray">{t('trace.scope')}:</span>
        {(['call', 'task'] as const).map(m => (
          <button key={m} onClick={() => setMode(m)} disabled={m === 'task' && !taskId}
            className={`px-2 py-0.5 rounded border ${mode === m ? 'border-teal text-teal' : 'border-blue/30 text-mgray hover:text-white'} disabled:opacity-40`}>
            {t(`trace.scopes.${m}`)}
          </button>
        ))}
        {trace && <span className="text-mgray ml-auto">{t('trace.callsCount', { n: trace.calls.length })}</span>}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      {!trace && !error && <div className="text-mgray text-sm animate-pulse">{t('trace.loading')}</div>}
      {trace && (
        <ol className="space-y-2 max-h-80 overflow-y-auto pr-1">
          {trace.steps.map((s, i) => (
            <li key={i} className="flex gap-3 text-sm">
              <span className={`mt-1.5 w-2 h-2 rounded-full flex-shrink-0 ${KIND_COLOR[s.kind] ?? 'bg-mgray'}`} />
              <div className="min-w-0">
                <div className="text-white text-xs font-medium flex flex-wrap items-center gap-2">
                  {t(`trace.kinds.${s.kind}`)}
                  {s.verified === false && <span className="px-1.5 py-0.5 rounded border border-blue/30 text-[10px] text-mgray">{t('trace.observed')}</span>}
                  <span className="text-mgray font-normal">{fmt.dateTime(s.time)}</span>
                </div>
                <div className="text-xs text-mgray break-words">{line(s)}</div>
              </div>
            </li>
          ))}
        </ol>
      )}
      {trace && trace.incidents.length > 0 && (
        <div className="text-xs text-mgray">{t('trace.incidents')}: {trace.incidents.map(i => `${i.number} ${i.title} (${i.status})`).join('; ')}</div>
      )}
      {trace && <p className="text-[11px] text-mgray/60">{t('trace.observedNote')}</p>}
    </div>
  );
}
