'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useAuth } from '@/components/AuthProvider';
import { isActingAsTenant } from '@/lib/auth';

// label = klucz shell.nav.<label> w messages/<locale>/shell.json
const NAV = [
  { href: '/dashboard', label: 'dashboard', icon: <DashIcon /> },
  { href: '/systems',   label: 'systems', icon: <AgentsIcon /> },
  { href: '/approvals', label: 'approvals', icon: <OversightIcon /> },
  { href: '/agents',    label: 'agents', icon: <AgentsIcon /> },
  { href: '/oversight', label: 'oversight', icon: <OversightIcon /> },
  { href: '/incidents', label: 'incidents', icon: <OversightIcon /> },
  { href: '/kris',      label: 'kris', icon: <ReportsIcon /> },
  { href: '/committees', label: 'committees', icon: <UsersIcon /> },
  { href: '/value',     label: 'value', icon: <ReportsIcon /> },
  { href: '/decisions', label: 'decisions', icon: <PoliciesIcon /> },
  { href: '/threads',   label: 'threads', icon: <OversightIcon /> },
  { href: '/audit',     label: 'audit', icon: <AuditIcon /> },
  { href: '/policies',  label: 'policies', icon: <PoliciesIcon /> },
  { href: '/tools',     label: 'tools', icon: <PoliciesIcon /> },
  { href: '/access',    label: 'access', icon: <PoliciesIcon /> },
  { href: '/discovery', label: 'discovery', icon: <ProvidersIcon /> },
  { href: '/compliance/changes', label: 'changes', icon: <PoliciesIcon /> },
  { href: '/notifications', label: 'notifications', icon: <OversightIcon /> },
  { href: '/providers', label: 'providers', icon: <ProvidersIcon /> },
  { href: '/usage',     label: 'usage', icon: <ReportsIcon /> },
  { href: '/reports',   label: 'reports', icon: <ReportsIcon /> },
];

// access: kto widzi pozycję — 'all' (każdy zalogowany, API pilnuje uprawnień),
// 'orgAdmin' (partner / it_admin), 'superAdmin' (super-admin platformy, nie w trybie
// działania w cudzej organizacji — wtedy wraca się paskiem u góry).
type NavAccess = 'all' | 'orgAdmin' | 'superAdmin';

const ADMIN_NAV: { href: string; label: string; icon: React.ReactNode; access: NavAccess }[] = [
  { href: '/demo',             label: 'demo', icon: <DemoIcon />, access: 'all' },
  { href: '/settings',         label: 'settings', icon: <SettingsIcon />, access: 'all' },
  { href: '/users',            label: 'users', icon: <UsersIcon />, access: 'orgAdmin' },
  { href: '/sso',              label: 'sso', icon: <KeyIcon />, access: 'all' },
  { href: '/integrations',     label: 'integrations', icon: <ProvidersIcon />, access: 'all' },
  { href: '/api-keys',         label: 'apiKeys', icon: <KeyIcon />, access: 'orgAdmin' },
  { href: '/gateways',         label: 'gateways', icon: <ProvidersIcon />, access: 'orgAdmin' },
  { href: '/platform/tenants', label: 'tenants', icon: <TenantsIcon />, access: 'superAdmin' },
  { href: '/platform/catalog', label: 'catalog', icon: <PoliciesIcon />, access: 'superAdmin' },
  { href: '/platform/audit',   label: 'platformAudit', icon: <AuditIcon />, access: 'superAdmin' },
];

const WORKSPACE_KINDS = ['cro', 'compliance', 'cto', 'ceo', 'board'] as const;
// Wartość biznesowa (054) — uprawnienia odczytu jak w API (services/value.py READ_PERMISSIONS)
const VALUE_READ = ['value.manage', 'value.validate', 'decisions.record', 'risk.accept', 'risk.assess', 'internal_audit.read'];

// Strony bez paska bocznego
const NO_SIDEBAR = ['/login', '/change-password'];

export default function Sidebar() {
  const path = usePathname();
  const [pendingCount, setPendingCount] = useState(0);
  const [unreadCount, setUnreadCount] = useState(0);
  const { user, logout } = useAuth();
  const t = useTranslations('shell');
  const isOrgAdmin = user?.role === 'partner' || user?.role === 'it_admin';
  const isPlatformAdmin = user?.is_super_admin === true && !user?.acting_as && !isActingAsTenant();
  const adminNav = ADMIN_NAV.filter(({ href, access }) => {
    // Symulator (/demo) tylko w organizacji demo — API i tak zwraca 403 dla pozostałych
    if (href === '/demo') return user?.tenant?.is_demo === true;
    // Logowanie jednokrotne (048) — tylko z uprawnieniem sso.manage
    if (href === '/sso') return (user?.permissions ?? []).includes('sso.manage');
    // Integracje (053) — webhooki i Sentinel, uprawnienie integrations.manage
    if (href === '/integrations') return (user?.permissions ?? []).includes('integrations.manage');
    if (access === 'orgAdmin') return isOrgAdmin;
    if (access === 'superAdmin') return isPlatformAdmin;
    return true;
  });
  const isAdminPath = ADMIN_NAV.some(({ href }) => path === href || path.startsWith(href + '/'));
  const [adminOpen, setAdminOpen] = useState(isAdminPath);

  useEffect(() => {
    if (NO_SIDEBAR.includes(path)) return;
    const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

    async function fetchCount() {
      try {
        const { getAccessToken } = await import('@/lib/auth');
        const token = getAccessToken();
        if (!token) return;
        const r = await fetch(`${API}/oversight/pending`, {
          cache: 'no-store',
          headers: { Authorization: `Bearer ${token}`, 'Accept-Language': document.documentElement.lang },
        });
        if (r.ok) {
          const data = await r.json();
          setPendingCount(Array.isArray(data) ? data.length : 0);
        }
        // skrzynka powiadomień (041): licznik nieprzeczytanych przy pozycji menu
        const n = await fetch(`${API}/notifications/unread-count`, {
          cache: 'no-store',
          headers: { Authorization: `Bearer ${token}`, 'Accept-Language': document.documentElement.lang },
        });
        if (n.ok) setUnreadCount(Number((await n.json()).unread ?? 0));
      } catch {}
    }

    fetchCount();
    const id = setInterval(fetchCount, 30_000);
    return () => clearInterval(id);
  }, [path]);

  if (NO_SIDEBAR.includes(path)) return null;

  return (
    <aside className="w-52 h-screen bg-navy flex flex-col flex-shrink-0 border-r border-blue/30 overflow-hidden">
      {/* Logo */}
      <div className="px-5 py-5 border-b border-blue/30 flex items-center gap-3">
        {/* Znak GOVai (branding/logo-mark-dark-bg.svg) inline */}
        <svg width="30" height="30" viewBox="0 0 100 100" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" className="text-white">
          <path d="M50 8 L86 22 V52 C86 72 70 86 50 94 C30 86 14 72 14 52 V22 Z" fill="none" stroke="currentColor" strokeWidth="9" strokeLinejoin="round"/>
          <rect x="34" y="34" width="14" height="14" rx="2" fill="currentColor"/>
          <rect x="52" y="34" width="14" height="14" rx="2" className="fill-accent"/>
          <rect x="34" y="52" width="14" height="14" rx="2" fill="currentColor"/>
          <rect x="52" y="52" width="14" height="14" rx="2" fill="currentColor"/>
        </svg>
        <div>
          <div className="text-white font-bold text-xl tracking-tight leading-none">
            GOV<span className="font-medium text-accent">ai</span>
          </div>
          <div className="text-mgray text-[11px] mt-0.5 tracking-wide">EU AI Act Compliance</div>
        </div>
      </div>

      {/* Nav */}
      <nav className="flex-1 min-h-0 overflow-y-auto py-3">
        {/* Widoki ról (1g): strona startowa roli; użytkownik z kilkoma rolami przełącza się między nimi */}
        {(user?.workspaces ?? []).length > 0 && (
          <div className="mb-1">
            <div className="px-4 pt-1 pb-1 text-[10px] uppercase tracking-wider text-mgray/50">{t('nav.workspaces')}</div>
            {WORKSPACE_KINDS.filter(k => user?.workspaces?.includes(k)).map(k => {
              const href = `/workspace/${k}`; const active = path === href;
              return (
                <Link key={k} href={href} className={`flex items-center gap-3 px-4 py-2 text-sm transition-colors ${active ? 'bg-blue/30 text-teal border-r-2 border-teal' : 'text-mgray hover:bg-blue/20 hover:text-white'}`}>
                  <span className={`w-4 h-4 flex-shrink-0 ${active ? 'text-teal' : 'text-mgray/70'}`}><DashIcon /></span>
                  <span className="flex-1 font-medium">{t(`workspaces.${k}`)}</span>
                </Link>
              );
            })}
            <div className="mx-4 my-2 border-t border-blue/20" />
          </div>
        )}
        {NAV.filter(({ href }) => href !== '/value' || VALUE_READ.some(p => (user?.permissions ?? []).includes(p))).map(({ href, icon, label }) => {
          const active = path === href || path.startsWith(href + '/');
          const badge = href === '/oversight' ? pendingCount : href === '/notifications' ? unreadCount : 0;
          const showBadge = badge > 0;
          return (
            <Link
              key={href}
              href={href}
              className={`flex items-center gap-3 px-4 py-2.5 text-sm transition-colors ${
                active
                  ? 'bg-blue/30 text-teal border-r-2 border-teal'
                  : 'text-mgray hover:bg-blue/20 hover:text-white'
              }`}
            >
              <span className={`w-4 h-4 flex-shrink-0 ${active ? 'text-teal' : 'text-mgray/70'}`}>
                {icon}
              </span>
              <span className="flex-1 font-medium">{t(`nav.${label}`)}</span>
              {showBadge && (
                <span className="text-xs font-bold bg-orange-500 text-onaccent rounded-full w-5 h-5 flex items-center justify-center">
                  {badge > 9 ? '9+' : badge}
                </span>
              )}
            </Link>
          );
        })}

        {/* Admin — symulator i parametry, schowane pod jednym rozwijanym menu */}
        <button
          onClick={() => setAdminOpen(v => !v)}
          className={`w-full flex items-center gap-3 px-4 py-2.5 text-sm transition-colors ${
            isAdminPath ? 'text-teal' : 'text-mgray hover:bg-blue/20 hover:text-white'
          }`}
        >
          <span className={`w-4 h-4 flex-shrink-0 ${isAdminPath ? 'text-teal' : 'text-mgray/70'}`}>
            <AdminIcon />
          </span>
          <span className="flex-1 font-medium text-left">{t('nav.admin')}</span>
          <span className={`w-3 h-3 flex-shrink-0 transition-transform ${adminOpen ? 'rotate-90' : ''}`}>
            <ChevronIcon />
          </span>
        </button>
        {adminOpen && adminNav.map(({ href, icon, label }) => {
          const active = path === href || path.startsWith(href + '/');
          return (
            <Link
              key={href}
              href={href}
              className={`flex items-center gap-3 pl-8 pr-4 py-2.5 text-sm transition-colors ${
                active
                  ? 'bg-blue/30 text-teal border-r-2 border-teal'
                  : 'text-mgray hover:bg-blue/20 hover:text-white'
              }`}
            >
              <span className={`w-4 h-4 flex-shrink-0 ${active ? 'text-teal' : 'text-mgray/70'}`}>
                {icon}
              </span>
              <span className="flex-1 font-medium">{t(`nav.${label}`)}</span>
            </Link>
          );
        })}
      </nav>

      {/* Footer */}
      <div className="px-4 py-4 border-t border-blue/30 text-xs text-mgray/60">
        {user && (
          <div className="mb-2.5">
            {user.tenant?.name && (
              <div className="text-mgray/50 truncate text-[10px] mb-0.5" title={user.tenant.name}>{user.tenant.name}</div>
            )}
            <div className="text-white/80 font-medium truncate">{user.full_name}</div>
            <div className="text-mgray/50 truncate uppercase tracking-wider text-[10px] mt-0.5">{t(`roles.${user.role}`)}</div>
          </div>
        )}
        {user && (
          <Link
            href="/my-settings"
            className={`flex items-center gap-2 mb-1.5 transition-colors ${path === '/my-settings' ? 'text-white' : 'text-mgray/60 hover:text-white'}`}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" />
            </svg>
            {t('nav.mySettings')}
          </Link>
        )}
        <button
          onClick={logout}
          className="text-mgray/50 hover:text-govred transition-colors"
        >
          {t('logout')}
        </button>
        <div className="mt-1 text-[10px] text-mgray/30">EU AI Act 2024/1689</div>
      </div>
    </aside>
  );
}

/* ── Ikony SVG ──────────────────────────────────────────────────────────────── */

function DashIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="currentColor">
      <rect x="1" y="1" width="6" height="6" rx="1"/>
      <rect x="9" y="1" width="6" height="6" rx="1"/>
      <rect x="1" y="9" width="6" height="6" rx="1"/>
      <rect x="9" y="9" width="6" height="6" rx="1"/>
    </svg>
  );
}

function AgentsIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="8" cy="5" r="3"/>
      <path d="M2 14c0-3.3 2.7-6 6-6s6 2.7 6 6" strokeLinecap="round"/>
    </svg>
  );
}

function OversightIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="8" cy="8" r="6"/>
      <circle cx="8" cy="8" r="2" fill="currentColor" stroke="none"/>
    </svg>
  );
}

function AuditIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <rect x="2" y="2" width="12" height="12" rx="1.5"/>
      <line x1="5" y1="6" x2="11" y2="6" strokeLinecap="round"/>
      <line x1="5" y1="9" x2="11" y2="9" strokeLinecap="round"/>
      <line x1="5" y1="12" x2="8" y2="12" strokeLinecap="round"/>
    </svg>
  );
}

function PoliciesIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M8 1L2 4v4c0 3.3 2.5 6 6 7 3.5-1 6-3.7 6-7V4L8 1z" strokeLinejoin="round"/>
    </svg>
  );
}

function ProvidersIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <rect x="1" y="1" width="6" height="6" rx="1"/>
      <rect x="9" y="1" width="6" height="6" rx="1"/>
      <rect x="1" y="9" width="6" height="6" rx="1"/>
      <path d="M9 12h6M12 9v6" strokeLinecap="round"/>
    </svg>
  );
}

function ReportsIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <rect x="2" y="2" width="12" height="12" rx="1.5"/>
      <polyline points="5,10 7,7 9,9 11,5" strokeLinecap="round" strokeLinejoin="round"/>
    </svg>
  );
}

function DemoIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="currentColor">
      <path d="M5 3l8 5-8 5V3z"/>
    </svg>
  );
}

function AdminIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M8 1l5.5 2.2v3.5c0 3.6-2.3 6.7-5.5 7.8-3.2-1.1-5.5-4.2-5.5-7.8V3.2L8 1z" strokeLinejoin="round"/>
      <path d="M5.5 8l1.8 1.8L10.5 6" strokeLinecap="round" strokeLinejoin="round"/>
    </svg>
  );
}

function ChevronIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M6 3l5 5-5 5" strokeLinecap="round" strokeLinejoin="round"/>
    </svg>
  );
}

function UsersIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="6" cy="5" r="2.5"/>
      <path d="M1.5 14c0-2.5 2-4.5 4.5-4.5s4.5 2 4.5 4.5" strokeLinecap="round"/>
      <path d="M10.5 3a2.5 2.5 0 010 4.5M12.5 9.8c1.2.6 2 1.9 2 3.4" strokeLinecap="round"/>
    </svg>
  );
}

function KeyIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="5" cy="10.5" r="3"/>
      <path d="M7.2 8.3L14 1.5M11.5 4l2 2M9.5 6l1.5 1.5" strokeLinecap="round"/>
    </svg>
  );
}

function TenantsIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <rect x="1.5" y="5" width="6" height="9.5" rx="0.5"/>
      <rect x="8.5" y="1.5" width="6" height="13" rx="0.5"/>
      <path d="M3.5 8h2M3.5 11h2M10.5 4.5h2M10.5 7.5h2M10.5 10.5h2" strokeLinecap="round"/>
    </svg>
  );
}

function SettingsIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="8" cy="8" r="2.5"/>
      <path d="M8 1v2M8 13v2M1 8h2M13 8h2M3 3l1.5 1.5M11.5 11.5L13 13M13 3l-1.5 1.5M4.5 11.5L3 13" strokeLinecap="round"/>
    </svg>
  );
}
