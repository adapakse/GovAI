'use client';

// Skrzynka powiadomień (041): własne powiadomienia użytkownika, nieprzeczytane najpierw. Klik oznacza przeczytane
// i prowadzi do obiektu (zmiany przepisów). Treść powiadomienia pochodzi z payloadu (listy per rola), nie z e-maila.

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { api, Notification } from '@/lib/api';
import { useFormat } from '@/lib/format';

const PANEL = 'bg-navy rounded-lg border border-blue/30';

function targetOf(n: Notification): string {
  if (n.kind.startsWith('thread.')) return `/threads?id=${String((n.payload as Record<string, unknown>).thread_id ?? n.object_id ?? '')}`;
  if (n.kind === 'commitment.overdue') return '/decisions';
  if (n.kind === 'incident.opened' || n.kind === 'incident.escalated') return n.object_id ? `/incidents/${n.object_id}` : '/incidents';
  if (n.kind === 'kri.breach') return '/kris';
  if (n.kind === 'access.key_rotation') return n.payload && (n.payload as Record<string, unknown>).agent_id ? `/agents/${(n.payload as Record<string, unknown>).agent_id}` : '/access';
  if (n.kind === 'provider.health') return '/providers';
  if (n.kind.startsWith('discovery.')) return '/discovery';
  if (n.kind === 'integration.disabled') return '/integrations';
  if (n.kind === 'value.submitted' || n.kind === 'value.actual_submitted') return '/value';
  if (n.kind === 'value.decided') return n.payload && (n.payload as Record<string, unknown>).system_id ? `/systems/${(n.payload as Record<string, unknown>).system_id}` : '/value';
  if (n.kind === 'policy.tests_failed') return '/policies';
  if (n.object_type === 'catalog_release' && n.object_id) return `/compliance/changes?release=${n.object_id}`;
  return '/compliance/changes';
}

export default function NotificationsPage() {
  const t = useTranslations('regulatory');
  const fmt = useFormat();
  const [items, setItems] = useState<Notification[]>([]);
  const [unread, setUnread] = useState(0);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.notifications.list().then(r => { setItems(r.items); setUnread(r.unread); setError(''); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const markRead = async (n: Notification) => { if (!n.read_at) { try { await api.notifications.read(n.id); load(); } catch { /* nic */ } } };
  const markAll = async () => { try { await api.notifications.readAll(); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } };

  const kindTitle = (n: Notification) => {
    const p = n.payload as Record<string, unknown>;
    if (n.kind.startsWith('thread.') || n.kind === 'commitment.overdue') return t(`notifications.kinds.${n.kind.replace('.', '_')}`, { title: String(p.title ?? '') });
    if (n.kind === 'incident.opened' || n.kind === 'incident.escalated') return t(`notifications.kinds.${n.kind === 'incident.opened' ? 'incident' : 'escalated'}`, { number: `INC-${String(p.seq ?? 0).padStart(4, '0')}`, title: String(p.title ?? '') });
    if (n.kind === 'kri.breach') return t('notifications.kinds.kri', { total: Number(p.total ?? 0) });
    if (n.kind === 'access.key_rotation') return t('notifications.kinds.key_rotation', { prefix: String(p.prefix ?? ''), name: String(p.name ?? '') });
    if (n.kind === 'provider.health') return t(`notifications.kinds.${p.healthy ? 'provider_recovered' : 'provider_unhealthy'}`, { name: String(p.name ?? '') });
    if (n.kind === 'discovery.unmanaged' || n.kind === 'discovery.security') return t(`notifications.kinds.${n.kind === 'discovery.unmanaged' ? 'discovery_unmanaged' : 'discovery_security'}`, { name: String(p.name ?? '') });
    if (n.kind === 'policy.tests_failed') return t('notifications.kinds.tests_failed', { failed: Number(p.failed ?? 0) });
    if (n.kind === 'integration.disabled') return t('notifications.kinds.integration_disabled', { name: String(p.name ?? '') });
    if (n.kind.startsWith('value.')) return t(`notifications.kinds.${n.kind === 'value.decided' ? String(p.audience ?? 'value_validated') : 'value'}`, { name: String(p.name ?? ''), title: String(p.title ?? '') });
    const key = n.kind === 'catalog.release_announced' ? 'announced' : 'applied';
    return t(`notifications.kinds.${key}`, { jurisdiction: String(p.jurisdiction ?? ''), version: String(p.version ?? '') });
  };
  const summary = (n: Notification) => {
    const p = n.payload as Record<string, unknown>;
    const audience = String(p.audience ?? 'compliance');
    const total = Number(p.total ?? 0);
    if (n.kind.startsWith('thread.')) return t('notifications.summary.thread', { name: String(p.name || '—'), due: String(p.due_date ?? '—') });
    if (n.kind === 'commitment.overdue') return t('notifications.summary.commitment', { name: String(p.name || '—'), due: String(p.due_date ?? '—') });
    const systems = Array.isArray(p.systems) ? p.systems.length : Number(p.systems_affected ?? 0);
    if (n.kind === 'incident.opened' || n.kind === 'incident.escalated') return t('notifications.summary.incident', { severity: String(p.severity ?? ''), system: String(p.system_name ?? '—') });
    if (n.kind === 'kri.breach') return t('notifications.summary.kri', { total, critical: Number(p.critical ?? 0) });
    if (n.kind === 'access.key_rotation') return t('notifications.summary.key_rotation', { days: Number(p.days ?? 0), agent: String(p.agent_name ?? '—') });
    if (n.kind === 'catalog.release_announced') return t('notifications.summary.announced', { title: String(p.title ?? '') });
    if (n.kind === 'discovery.unmanaged' || n.kind === 'discovery.security') return t(`notifications.summary.${n.kind === 'discovery.unmanaged' ? 'discovery_unmanaged' : 'discovery_security'}`, { type: String(p.resource_type ?? '') });
    if (n.kind === 'provider.health') return t('notifications.summary.provider_health', { name: String(p.name ?? ''), source: String(p.source ?? ''), error: String(p.error ?? '—') });
    if (n.kind === 'integration.disabled') return t('notifications.summary.integration_disabled', { error: String(p.error ?? '—') });
    if (n.kind === 'policy.tests_failed') return t('notifications.summary.policy_tests', { failed: Number(p.failed ?? 0), total: Number(p.total ?? 0) });
    return t(`notifications.summary.${audience}`, { total, systems, title: String(p.title ?? '') });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">{t('notifications.title')}</h1>
          <p className="text-mgray text-sm mt-0.5">{t('notifications.subtitle', { unread })}</p>
        </div>
        <Link href="/threads" className="px-3 py-1.5 rounded border border-blue/30 text-sm text-teal hover:bg-blue/10">{t('notifications.threads')}</Link>
        {unread > 0 && <button onClick={markAll} className="px-3 py-1.5 rounded border border-blue/30 text-sm text-teal hover:bg-blue/10">{t('notifications.markAll')}</button>}
      </div>
      {error && <div className="text-red-400 text-sm">{error}</div>}
      <div className={PANEL}>
        {items.length === 0 ? <div className="p-4 text-sm text-mgray">{t('notifications.empty')}</div> : (
          <ul className="divide-y divide-blue/10">
            {items.map(n => {
              const p = n.payload as Record<string, unknown>;
              const list = (Array.isArray(p.items) ? p.items : Array.isArray(p.critical_production) ? p.critical_production : []) as Record<string, string>[];
              return (
                <li key={n.id} className={`px-4 py-3 text-sm ${n.read_at ? 'opacity-70' : ''}`}>
                  <div className="flex flex-wrap items-center gap-3">
                    {!n.read_at && <span className="w-2 h-2 rounded-full bg-teal flex-shrink-0" aria-hidden="true" />}
                    <Link href={targetOf(n)} onClick={() => void markRead(n)} className="text-white font-medium hover:text-teal">{kindTitle(n)}</Link>
                    <span className="text-xs px-1.5 py-0.5 rounded border border-blue/30 text-mgray">{t(`notifications.audience.${String(p.audience ?? 'compliance')}`)}</span>
                    <span className="text-xs text-mgray ml-auto">{fmt.dateTime(n.created_at)}{n.sent_email_at ? ` · ${t('notifications.emailed')}` : ''}</span>
                  </div>
                  <p className="text-mgray text-xs mt-1">{summary(n)}</p>
                  {list.length > 0 && (
                    <ul className="mt-1.5 text-xs text-mgray/80 space-y-0.5">
                      {list.slice(0, 6).map((it, i) => <li key={i}>• {it.system_name ? `${it.system_name}: ` : ''}{it.article_ref} — {it.title}{it.due_date ? ` (${fmt.date(it.due_date)})` : ''}</li>)}
                      {list.length > 6 && <li>…</li>}
                    </ul>
                  )}
                  {!n.read_at && <button onClick={() => void markRead(n)} className="mt-1.5 text-xs text-teal hover:underline">{t('notifications.markRead')}</button>}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
