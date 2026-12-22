'use client';

// Logowanie (048): najpierw e-mail — domena z SSO prowadzi do dostawcy tożsamości organizacji, pozostałe konta
// logują się hasłem; konto z MFA podaje potem kod z aplikacji uwierzytelniającej albo kod zapasowy.
// Powrót od dostawcy: /login?sso_code=… (wymiana na sesję) albo /login?sso_error=….

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import {
  apiLogin, apiLoginMfa, apiPublicTenant, apiSetLocale, apiSsoDiscover, apiSsoExchange, isMfaChallenge,
  saveSession, ssoStart, type LoginResponse, type PublicTenant, type SsoDiscovery,
} from '@/lib/auth';
import { effectiveLocale, getActiveLocale, getLocaleCookie, setLocaleCookie } from '@/lib/locale';
import { isLocale } from '@/i18n/locales';
import LanguagePicker from '@/components/LanguagePicker';
import PasswordInput from '@/components/PasswordInput';

const INPUT = `w-full px-4 py-2.5 rounded-lg bg-dark border border-blue/40 text-white placeholder-mgray/30
  focus:outline-none focus:border-teal focus:ring-1 focus:ring-teal/50 transition-colors`;
const LABEL = 'block text-xs text-mgray/70 mb-1.5 uppercase tracking-wider font-semibold';
const PRIMARY = `w-full py-2.5 rounded-lg bg-blue hover:bg-teal disabled:opacity-50 disabled:cursor-not-allowed
  text-onaccent font-semibold transition-colors`;
const SSO_ERRORS = new Set(['invalid_token', 'domain_not_allowed', 'no_account', 'account_inactive', 'provider_unreachable',
  'provider_error', 'invalid_state', 'invalid_bind', 'invalid_code', 'sso_disabled', 'token_exchange_failed', 'no_email']);

type Step = 'email' | 'password' | 'mfa';

export default function LoginPage() {
  const t = useTranslations('auth.login');
  const [step, setStep] = useState<Step>('email');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [sso, setSso] = useState<SsoDiscovery | null>(null);
  const [mfaToken, setMfaToken] = useState('');
  const [code, setCode] = useState('');
  const [useRecovery, setUseRecovery] = useState(false);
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

  // Powrót od dostawcy tożsamości
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const ssoCode = params.get('sso_code');
    const ssoError = params.get('sso_error');
    if (ssoCode || ssoError) window.history.replaceState(null, '', '/login');
    if (ssoError) setError(t(`ssoErrors.${SSO_ERRORS.has(ssoError) ? ssoError : 'generic'}`));
    if (ssoCode) {
      setLoading(true);
      apiSsoExchange(ssoCode).then(finish).catch(e => {
        setError(e instanceof Error ? e.message : t('error'));
        setLoading(false);
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function finish(data: LoginResponse) {
    saveSession(data);
    let user = data.user;
    // Jawny wybór języka sprzed logowania (przełącznik tutaj albo ?lang= z landing page) zapisujemy w profilu,
    // jeśli użytkownik nie ma jeszcze własnego — inaczej po zalogowaniu wygrałby domyślny język instancji.
    const chosen = getLocaleCookie();
    if (user.locale === null && chosen && chosen !== user.default_locale) {
      user = await apiSetLocale(chosen).catch(() => user);
    }
    setLocaleCookie(effectiveLocale(user));
    // Twarde przejście (bez cache routera Next.js); hasło tymczasowe — najpierw zmiana hasła.
    // Konto, które musi mieć MFA, a go nie ma, API i AuthProvider skierują na /security.
    window.location.href = data.user.must_change_password ? '/change-password' : '/dashboard';
  }

  async function submitEmail(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const d = await apiSsoDiscover(email).catch(() => ({ sso: false }) as SsoDiscovery);
      setSso(d.sso ? d : null);
      setStep('password');
    } finally {
      setLoading(false);
    }
  }

  async function submitPassword(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const r = await apiLogin(email, password);
      if (isMfaChallenge(r)) {
        setMfaToken(r.mfa_token);
        setStep('mfa');
        setLoading(false);
        return;
      }
      await finish(r);
    } catch (err: unknown) {
      const c = (err as { code?: string | null })?.code;
      if (c === 'sso_required' && !sso) {
        const d = await apiSsoDiscover(email).catch(() => null);
        if (d?.sso) setSso(d);
      }
      setError(err instanceof Error ? err.message : t('error'));
      setLoading(false);
    }
  }

  async function submitMfa(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      await finish(await apiLoginMfa(mfaToken, useRecovery ? { recovery_code: code } : { code }));
    } catch (err: unknown) {
      const status = (err as { status?: number })?.status;
      if (status === 401 && /expired|wygas/i.test(String((err as Error).message))) setStep('password');
      setError(err instanceof Error ? err.message : t('error'));
      setCode('');
      setLoading(false);
    }
  }

  function back() {
    setStep('email');
    setPassword('');
    setCode('');
    setMfaToken('');
    setError('');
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

        {step === 'email' && (
          <form onSubmit={submitEmail} className="space-y-4">
            <div>
              <label className={LABEL}>{t('email')}</label>
              <input type="email" value={email} onChange={e => setEmail(e.target.value)} required autoFocus
                autoComplete="username" className={INPUT} placeholder={t('emailPlaceholder')} />
            </div>
            {error && <ErrorBox text={error} />}
            <button type="submit" disabled={loading} className={`${PRIMARY} mt-2`}>
              {loading ? t('submitting') : t('next')}
            </button>
          </form>
        )}

        {step === 'password' && (
          <div className="space-y-4">
            <AccountLine email={email} onChange={back} changeLabel={t('changeAccount')} />
            {sso && (
              <div className="space-y-2">
                <button type="button" disabled={loading} onClick={() => { setLoading(true); void ssoStart(sso.tenant_slug!, email); }}
                  className={PRIMARY}>
                  {t('ssoButton', { provider: sso.provider ?? 'SSO' })}
                </button>
                <p className="text-xs text-mgray/70 text-center">{t('ssoHint')}</p>
                <div className="flex items-center gap-3 text-xs text-mgray/50 pt-2">
                  <span className="flex-1 border-t border-blue/20" />{t('orPassword')}<span className="flex-1 border-t border-blue/20" />
                </div>
              </div>
            )}
            <form onSubmit={submitPassword} className="space-y-4">
              <input type="email" value={email} readOnly hidden autoComplete="username" />
              <div>
                <label className={LABEL}>{t('password')}</label>
                <PasswordInput value={password} onChange={e => setPassword(e.target.value)} required autoFocus={!sso}
                  className={INPUT} autoComplete="current-password" placeholder="••••••••••••" />
              </div>
              {error && <ErrorBox text={error} />}
              <button type="submit" disabled={loading}
                className={sso ? 'w-full py-2.5 rounded-lg border border-blue/40 text-mgray hover:text-white disabled:opacity-50' : PRIMARY}>
                {loading ? t('submitting') : t('submit')}
              </button>
            </form>
          </div>
        )}

        {step === 'mfa' && (
          <form onSubmit={submitMfa} className="space-y-4">
            <AccountLine email={email} onChange={back} changeLabel={t('changeAccount')} />
            <p className="text-sm text-mgray">{useRecovery ? t('mfa.recoveryInfo') : t('mfa.info')}</p>
            <div>
              <label className={LABEL}>{useRecovery ? t('mfa.recoveryCode') : t('mfa.code')}</label>
              <input value={code} onChange={e => setCode(e.target.value)} required autoFocus
                inputMode={useRecovery ? 'text' : 'numeric'} autoComplete="one-time-code"
                maxLength={useRecovery ? 20 : 6} className={`${INPUT} tracking-widest text-center text-lg`}
                placeholder={useRecovery ? 'xxxxx-xxxxx' : '123456'} />
            </div>
            {error && <ErrorBox text={error} />}
            <button type="submit" disabled={loading} className={PRIMARY}>
              {loading ? t('submitting') : t('mfa.verify')}
            </button>
            <button type="button" onClick={() => { setUseRecovery(!useRecovery); setCode(''); setError(''); }}
              className="w-full text-xs text-teal hover:underline">
              {useRecovery ? t('mfa.useApp') : t('mfa.useRecovery')}
            </button>
          </form>
        )}

        <div className="mt-6 pt-5 border-t border-blue/30 flex items-center justify-between text-xs text-mgray/40">
          <span>EU AI Act Compliance Platform · v0.4.0</span>
          <LanguagePicker mode="compact" />
        </div>
      </div>
    </div>
  );
}

function ErrorBox({ text }: { text: string }) {
  return <div className="px-4 py-3 rounded-lg bg-govred/10 border border-govred/40 text-red-300 text-sm">{text}</div>;
}

function AccountLine({ email, onChange, changeLabel }: { email: string; onChange: () => void; changeLabel: string }) {
  return (
    <div className="flex items-center justify-between px-3 py-2 rounded-lg bg-dark/60 border border-blue/20 text-sm">
      <span className="text-white truncate">{email}</span>
      <button type="button" onClick={onChange} className="text-xs text-teal hover:underline shrink-0 ml-3">{changeLabel}</button>
    </div>
  );
}
