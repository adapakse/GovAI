'use client';

// Bezpieczeństwo konta (048): uwierzytelnianie dwuskładnikowe (TOTP) i kody zapasowe. Konto, które musi mieć MFA
// (super-admin, organizacja z security.require_mfa), a go nie ma, trafia tu po zalogowaniu hasłem — API
// przepuszcza wtedy wyłącznie konfigurację MFA.

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import QRCode from 'qrcode';
import { useAuth } from '@/components/AuthProvider';
import PasswordInput from '@/components/PasswordInput';
import { api } from '@/lib/api';

const PANEL = 'bg-navy rounded-lg border border-blue/30 p-5';
const INPUT = `px-3 py-2 rounded-lg bg-dark border border-blue/40 text-white focus:outline-none focus:border-teal`;
const BTN = 'px-4 py-2 rounded-lg bg-blue hover:bg-teal text-onaccent text-sm font-semibold disabled:opacity-50';
const BTN_GHOST = 'px-4 py-2 rounded-lg border border-blue/40 text-mgray hover:text-white text-sm disabled:opacity-50';

export default function SecurityPage() {
  const t = useTranslations('admin.security');
  const { user, refreshUser } = useAuth();
  const [enroll, setEnroll] = useState<{ secret: string; uri: string; qr: string } | null>(null);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [codes, setCodes] = useState<string[] | null>(null);
  const [mode, setMode] = useState<'idle' | 'disable' | 'regenerate'>('idle');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => { void refreshUser(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!user) return null;
  const enabled = !!user.mfa_enabled;

  async function run(fn: () => Promise<void>) {
    setError('');
    setBusy(true);
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  const startEnroll = () => run(async () => {
    const r = await api.mfa.enroll();
    const qr = await QRCode.toDataURL(r.otpauth_uri, { margin: 1, width: 220 });
    setEnroll({ secret: r.secret, uri: r.otpauth_uri, qr });
    setCode('');
  });

  const confirmEnroll = () => run(async () => {
    const r = await api.mfa.verify(code.trim());
    setCodes(r.recovery_codes);
    setEnroll(null);
    setCode('');
    await refreshUser();
  });

  const disable = () => run(async () => {
    await api.mfa.disable(password, code.trim());
    setMode('idle'); setPassword(''); setCode('');
    await refreshUser();
  });

  const regenerate = () => run(async () => {
    const r = await api.mfa.recoveryCodes(code.trim());
    setCodes(r.recovery_codes);
    setMode('idle'); setCode('');
    await refreshUser();
  });

  function downloadCodes() {
    if (!codes) return;
    const blob = new Blob([`GOVai — ${user!.email}\n${t('codesFileHeader')}\n\n${codes.join('\n')}\n`], { type: 'text/plain' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'govai-recovery-codes.txt';
    a.click();
    URL.revokeObjectURL(a.href);
  }

  return (
    <div className="space-y-6 max-w-3xl">
      <div>
        <h1 className="text-2xl font-bold text-white">{t('title')}</h1>
        <p className="text-mgray text-sm mt-0.5">{user.email}</p>
      </div>

      {user.mfa_setup_required && !enabled && (
        <div className="px-4 py-3 rounded-lg bg-orange-900/30 border border-orange-400/40 text-orange-200 text-sm">
          {user.is_super_admin ? t('requiredSuperAdmin') : t('requiredOrg')}
        </div>
      )}

      <div className={PANEL}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="text-white font-semibold">{t('mfaTitle')}</h2>
            <p className="text-sm text-mgray mt-1">{t('mfaInfo')}</p>
          </div>
          <span className={`shrink-0 px-2.5 py-1 rounded text-xs font-semibold ${enabled ? 'bg-green-900/50 text-green-300' : 'bg-dark text-mgray'}`}>
            {enabled ? t('on') : t('off')}
          </span>
        </div>

        {user.auth_method === 'sso' && <p className="mt-3 text-xs text-mgray">{t('ssoSession')}</p>}

        {!enabled && !enroll && (
          <button className={`${BTN} mt-4`} disabled={busy} onClick={startEnroll}>{t('enable')}</button>
        )}

        {enroll && (
          <div className="mt-5 grid grid-cols-1 sm:grid-cols-[220px_1fr] gap-5 items-start">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={enroll.qr} alt={t('qrAlt')} width={220} height={220} className="rounded bg-white p-1" />
            <div className="space-y-3 text-sm">
              <ol className="list-decimal pl-5 space-y-1 text-mgray">
                <li>{t('step1')}</li>
                <li>{t('step2')}</li>
                <li>{t('step3')}</li>
              </ol>
              <div className="text-xs text-mgray">
                {t('manualKey')}{' '}
                <code className="text-white break-all">{enroll.secret.replace(/(.{4})/g, '$1 ').trim()}</code>
              </div>
              <a href={enroll.uri} className="text-xs text-teal hover:underline">{t('openApp')}</a>
              <div className="flex items-center gap-2">
                <input value={code} onChange={e => setCode(e.target.value)} inputMode="numeric" autoComplete="one-time-code"
                  maxLength={6} placeholder="123456" className={`${INPUT} w-32 tracking-widest text-center`} />
                <button className={BTN} disabled={busy || code.trim().length !== 6} onClick={confirmEnroll}>{t('confirm')}</button>
                <button className={BTN_GHOST} disabled={busy} onClick={() => setEnroll(null)}>{t('cancel')}</button>
              </div>
            </div>
          </div>
        )}

        {codes && (
          <div className="mt-5 p-4 rounded-lg border border-teal/40 bg-dark/60">
            <h3 className="text-white font-semibold text-sm">{t('codesTitle')}</h3>
            <p className="text-xs text-mgray mt-1">{t('codesInfo')}</p>
            <div className="grid grid-cols-2 gap-x-6 gap-y-1 mt-3 font-mono text-sm text-white">
              {codes.map(c => <span key={c}>{c}</span>)}
            </div>
            <div className="flex gap-2 mt-4">
              <button className={BTN_GHOST} onClick={() => navigator.clipboard?.writeText(codes.join('\n'))}>{t('copy')}</button>
              <button className={BTN_GHOST} onClick={downloadCodes}>{t('download')}</button>
              <button className={BTN} onClick={() => { setCodes(null); if (user.mfa_setup_required) window.location.href = '/dashboard'; }}>
                {t('saved')}
              </button>
            </div>
          </div>
        )}

        {enabled && !codes && (
          <div className="mt-5 space-y-3">
            <p className="text-sm text-mgray">{t('codesLeft', { n: user.recovery_codes_left ?? 0 })}</p>
            {mode === 'idle' && (
              <div className="flex gap-2">
                <button className={BTN_GHOST} onClick={() => { setMode('regenerate'); setError(''); }}>{t('regenerate')}</button>
                {!user.mfa_required && (
                  <button className={BTN_GHOST} onClick={() => { setMode('disable'); setError(''); }}>{t('disable')}</button>
                )}
              </div>
            )}
            {user.mfa_required && mode === 'idle' && <p className="text-xs text-mgray/70">{t('requiredNote')}</p>}
            {mode !== 'idle' && (
              <div className="flex flex-wrap items-center gap-2">
                {mode === 'disable' && (
                  <PasswordInput value={password} onChange={e => setPassword(e.target.value)} placeholder={t('password')}
                    autoComplete="current-password" className={`${INPUT} w-56`} />
                )}
                <input value={code} onChange={e => setCode(e.target.value)} inputMode="numeric" maxLength={6}
                  placeholder={t('codePlaceholder')} className={`${INPUT} w-36 tracking-widest text-center`} />
                <button className={BTN} disabled={busy || code.trim().length !== 6 || (mode === 'disable' && !password)}
                  onClick={mode === 'disable' ? disable : regenerate}>
                  {mode === 'disable' ? t('disableConfirm') : t('regenerateConfirm')}
                </button>
                <button className={BTN_GHOST} onClick={() => { setMode('idle'); setCode(''); setPassword(''); }}>{t('cancel')}</button>
              </div>
            )}
          </div>
        )}

        {error && <div className="mt-4 text-sm text-red-300">{error}</div>}
      </div>
    </div>
  );
}
