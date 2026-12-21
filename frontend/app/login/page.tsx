'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { apiLogin, apiPublicTenant, apiSetLocale, saveSession, type PublicTenant } from '@/lib/auth';
import { effectiveLocale, getActiveLocale, getLocaleCookie, setLocaleCookie } from '@/lib/locale';
import { isLocale } from '@/i18n/locales';
import LanguagePicker from '@/components/LanguagePicker';
import PasswordInput from '@/components/PasswordInput';

export default function LoginPage() {
  const t = useTranslations('auth.login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [tenant, setTenant] = useState<PublicTenant | null>(null);

  // Adres organizacji ({slug}.<domena>) — nazwa organizacji i jej domyślny język,
  // o ile użytkownik nie wybrał języka sam (ciasteczko). 404 = adres uniwersalny.
  useEffect(() => {
    apiPublicTenant().then(tn => {
      if (!tn) return;
      setTenant(tn);
      if (!getLocaleCookie() && isLocale(tn.default_locale) && tn.default_locale !== getActiveLocale()) {
        setLocaleCookie(tn.default_locale);
        window.location.reload();
      }
    });
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const data = await apiLogin(email, password);
      saveSession(data);
      let user = data.user;
      // Jawny wybór języka sprzed logowania (przełącznik tutaj albo ?lang= z
      // landing page) zapisujemy w profilu, jeśli użytkownik nie ma jeszcze
      // własnego — inaczej po zalogowaniu wygrałby domyślny język instancji.
      const chosen = getLocaleCookie();
      if (user.locale === null && chosen && chosen !== user.default_locale) {
        user = await apiSetLocale(chosen).catch(() => user);
      }
      setLocaleCookie(effectiveLocale(user));
      // Twarde przejście, nie router.replace — client-side nawigacja Next.js
      // potrafi oddać z cache'u routera wynik prefetchu sprzed zalogowania
      // (przekierowanie na /login, bo wtedy ciasteczka gai_session jeszcze
      // nie było), co objawia się jako "miganie" z powrotem do pustego logowania.
      // Pełne przeładowanie renderuje też aplikację już w języku użytkownika.
      // Hasło tymczasowe — najpierw zmiana hasła (API odrzuci inne żądania)
      window.location.href = data.user.must_change_password ? '/change-password' : '/dashboard';
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : t('error'));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="fixed inset-0 flex items-center justify-center bg-dark">
      <div className="w-full max-w-md p-8 rounded-2xl border border-blue/30 bg-navy shadow-2xl">

        {/* Logo */}
        <div className="mb-8 text-center flex flex-col items-center gap-4">
          <svg width="56" height="56" viewBox="0 0 100 100" xmlns="http://www.w3.org/2000/svg" aria-label="GOVai" className="text-white">
            <path d="M50 8 L86 22 V52 C86 72 70 86 50 94 C30 86 14 72 14 52 V22 Z" fill="none" stroke="currentColor" strokeWidth="9" strokeLinejoin="round"/>
            <rect x="34" y="34" width="14" height="14" rx="2" fill="currentColor"/>
            <rect x="52" y="34" width="14" height="14" rx="2" className="fill-accent"/>
            <rect x="34" y="52" width="14" height="14" rx="2" fill="currentColor"/>
            <rect x="52" y="52" width="14" height="14" rx="2" fill="currentColor"/>
          </svg>
          <div>
            <div className="text-3xl font-bold tracking-tight text-white leading-none">
              GOV<span className="font-medium text-accent">ai</span>
            </div>
            <div className="text-sm text-mgray mt-1">{t('tagline')}</div>
          </div>
          {tenant && (
            <div className="w-full px-4 py-2.5 rounded-lg bg-dark/60 border border-teal/30 text-sm text-mgray">
              {t.rich('tenant', { name: tenant.name, b: (c) => <span className="text-white font-semibold">{c}</span> })}
            </div>
          )}
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-xs text-mgray/70 mb-1.5 uppercase tracking-wider font-semibold">
              {t('email')}
            </label>
            <input
              type="email"
              value={email}
              onChange={e => setEmail(e.target.value)}
              required
              autoFocus
              className="w-full px-4 py-2.5 rounded-lg bg-dark border border-blue/40
                         text-white placeholder-mgray/30 focus:outline-none
                         focus:border-teal focus:ring-1 focus:ring-teal/50 transition-colors"
              placeholder={t('emailPlaceholder')}
            />
          </div>

          <div>
            <label className="block text-xs text-mgray/70 mb-1.5 uppercase tracking-wider font-semibold">
              {t('password')}
            </label>
            <PasswordInput
              value={password}
              onChange={e => setPassword(e.target.value)}
              required
              className="w-full px-4 py-2.5 rounded-lg bg-dark border border-blue/40
                         text-white placeholder-mgray/30 focus:outline-none
                         focus:border-teal focus:ring-1 focus:ring-teal/50 transition-colors"
              autoComplete="current-password"
              placeholder="••••••••••••"
            />
          </div>

          {error && (
            <div className="px-4 py-3 rounded-lg bg-govred/10 border border-govred/40 text-red-300 text-sm">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 rounded-lg bg-blue hover:bg-teal
                       disabled:opacity-50 disabled:cursor-not-allowed
                       text-onaccent font-semibold transition-colors mt-2"
          >
            {loading ? t('submitting') : t('submit')}
          </button>
        </form>

        <div className="mt-6 pt-5 border-t border-blue/30 flex items-center justify-between text-xs text-mgray/40">
          <span>EU AI Act Compliance Platform · v0.4.0</span>
          <LanguagePicker mode="compact" />
        </div>
      </div>
    </div>
  );
}
