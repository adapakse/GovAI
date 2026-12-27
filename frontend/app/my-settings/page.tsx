'use client';

// Moje ustawienia: preferencje i bezpieczeństwo konta zalogowanego użytkownika (język, motyw, hasło, MFA).
// Wcześniej w stopce paska bocznego — przeniesione tu, żeby menu było krótsze i przewijało się w całości.

import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { useAuth } from '@/components/AuthProvider';
import LanguagePicker from '@/components/LanguagePicker';
import ThemePicker from '@/components/ThemePicker';

const PANEL = 'bg-navy rounded-lg border border-blue/30 p-5';
const BTN = 'inline-block px-4 py-2 rounded-lg border border-blue/40 text-sm text-teal hover:bg-blue/10';

export default function MySettingsPage() {
  const t = useTranslations('shell.mySettings');
  const ts = useTranslations('shell');
  const { user } = useAuth();
  if (!user) return null;

  return (
    <div className="space-y-6 max-w-2xl">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{t('subtitle')}</p>
      </div>

      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white mb-3">{t('account')}</h2>
        <dl className="grid grid-cols-[10rem_1fr] gap-y-1.5 text-sm">
          <dt className="text-mgray">{t('name')}</dt><dd className="text-white">{user.full_name}</dd>
          <dt className="text-mgray">{t('email')}</dt><dd className="text-white">{user.email}</dd>
          {user.tenant?.name && (<><dt className="text-mgray">{t('organization')}</dt><dd className="text-white">{user.tenant.name}</dd></>)}
          <dt className="text-mgray">{t('role')}</dt><dd className="text-white">{ts(`roles.${user.role}`)}</dd>
        </dl>
      </div>

      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white mb-1">{t('preferences')}</h2>
        <p className="text-xs text-mgray mb-4">{t('preferencesHint')}</p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 max-w-md">
          <LanguagePicker mode="user" />
          <ThemePicker />
        </div>
      </div>

      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white mb-1">{ts('changePassword')}</h2>
        <p className="text-xs text-mgray mb-4">{t('passwordHint')}</p>
        <Link href="/change-password" className={BTN}>{ts('changePassword')}</Link>
      </div>

      <div className={PANEL}>
        <h2 className="text-sm font-semibold text-white mb-1">{ts('security')}</h2>
        <p className="text-xs text-mgray mb-4">{t('securityHint')}</p>
        <Link href="/security" className={BTN}>{t('openSecurity')}</Link>
      </div>
    </div>
  );
}
