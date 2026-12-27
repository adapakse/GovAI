'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { wsUrl } from '@/lib/api';
import { ensureFreshToken } from '@/lib/auth';
import { formatDistanceToNow } from 'date-fns';
import { useDateFnsLocale } from '@/lib/format';

interface FeedEvent {
  type: string;
  payload: Record<string, unknown>;
  ts?: string;
  receivedAt: number;
}

// labelKey — klucz w common.components.liveFeed.events
const TYPE_STYLE: Record<string, { labelKey: string; dot: string }> = {
  'audit:blocked':            { labelKey: 'auditBlocked',       dot: 'bg-red-500' },
  'audit:error':              { labelKey: 'auditError',         dot: 'bg-purple-500' },
  'oversight:pending':        { labelKey: 'oversightPending',   dot: 'bg-orange-400' },
  'oversight:escalated':      { labelKey: 'oversightEscalated', dot: 'bg-red-700' },
  'audit:new_call':           { labelKey: 'auditNewCall',       dot: 'bg-green-500' },
};

export default function LiveFeed() {
  const t = useTranslations('common.components.liveFeed');
  const dateLocale = useDateFnsLocale();
  const [events, setEvents] = useState<FeedEvent[]>([]);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    let ws: WebSocket;
    let retry: ReturnType<typeof setTimeout>;
    // React 18 StrictMode (dev) montuje efekt dwukrotnie (mount → cleanup → mount).
    // Bez tej flagi pierwszy WebSocket potrafi jeszcze dostarczyć wiadomość (onmessage)
    // między cleanupem a faktycznym zamknięciem połączenia — każde zdarzenie z Redis
    // renderowało się wtedy dwa razy. `cancelled` gwarantuje, że "martwe" połączenie
    // z pierwszego mountu nic już nie dopisze do stanu.
    let cancelled = false;

    async function connect() {
      if (cancelled) return;
      // Token idzie pierwszą wiadomością po otwarciu, nie w adresie (adres trafia do logów dostępu);
      // przy każdym ponownym połączeniu świeży token.
      const token = await ensureFreshToken();
      if (cancelled) return;
      if (!token) { retry = setTimeout(connect, 3000); return; }
      ws = new WebSocket(wsUrl('/ws/live-feed'));
      ws.onopen  = () => { ws.send(JSON.stringify({ type: 'auth', token })); };
      ws.onclose = () => { if (!cancelled) { setConnected(false); retry = setTimeout(connect, 3000); } };
      ws.onerror = () => ws.close();
      ws.onmessage = (e) => {
        if (cancelled) return;
        try {
          const evt = JSON.parse(e.data) as Omit<FeedEvent, 'receivedAt'>;
          if ((evt as { type?: string }).type === 'ready') { setConnected(true); return; }
          setEvents(prev => {
            // Deduplikacja po (type, call_id) — druga warstwa obok `cancelled`, na
            // wypadek gdyby przeglądarka nie zamknęła "martwego" WS wystarczająco
            // szybko (StrictMode dev mount) i oba połączenia zdążyły dostarczyć tę
            // samą wiadomość z Redis.
            const callId = (evt.payload as Record<string, unknown>)?.call_id;
            if (callId && prev.some(p => p.type === evt.type && (p.payload as Record<string, unknown>)?.call_id === callId)) {
              return prev;
            }
            return [{ ...evt, receivedAt: Date.now() }, ...prev].slice(0, 60);
          });
        } catch {}
      };
    }
    connect();
    return () => { cancelled = true; clearTimeout(retry); ws?.close(); };
  }, []);

  return (
    <div className="bg-navy rounded-lg border border-blue/30 flex flex-col h-full">
      <div className="px-4 py-3 border-b border-blue/30 flex items-center justify-between">
        <span className="text-sm font-semibold text-white">{t('title')}</span>
        <span className={`flex items-center gap-1.5 text-xs ${connected ? 'text-green-400' : 'text-red-400'}`}>
          <span className={`w-2 h-2 rounded-full ${connected ? 'bg-green-400 animate-pulse' : 'bg-red-400'}`} />
          {connected ? t('connected') : t('disconnected')}
        </span>
      </div>

      <div className="flex-1 overflow-y-auto divide-y divide-blue/20">
        {events.length === 0 && (
          <div className="px-4 py-6 text-center text-mgray/50 text-sm">
            {t('waiting')}
          </div>
        )}
        {events.map((ev, i) => {
          const style = TYPE_STYLE[ev.type];
          const label = style ? t(`events.${style.labelKey}`) : ev.type;
          const dot = style?.dot ?? 'bg-blue-400';
          const agentName = String((ev.payload as Record<string, unknown>)?.agent_name ?? '');
          const reason = String((ev.payload as Record<string, unknown>)?.block_reason ?? '');
          return (
            <div key={i} className="px-4 py-2.5 hover:bg-blue/10 transition-colors">
              <div className="flex items-center gap-2">
                <span className={`w-2 h-2 rounded-full flex-shrink-0 ${dot}`} />
                <span className="text-xs font-semibold text-mgray">{label}</span>
                <span className="ml-auto text-xs text-mgray/50">
                  {formatDistanceToNow(ev.receivedAt, { addSuffix: true, locale: dateLocale })}
                </span>
              </div>
              {agentName && <div className="text-xs text-white mt-0.5 pl-4">{agentName}</div>}
              {reason && <div className="text-xs text-red-300 mt-0.5 pl-4 truncate">{reason}</div>}
            </div>
          );
        })}
      </div>
    </div>
  );
}
