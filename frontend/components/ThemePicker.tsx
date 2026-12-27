'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { apiSetTheme, getAccessToken } from '@/lib/auth';
import { THEMES, applyTheme, getActiveTheme, isTheme, setThemeCookie, type ThemeName } from '@/lib/theme';

// Przełącznik motywu (jasny / ciemny) w stopce paska bocznego — zapis w profilu
// (users.theme) i w ciasteczku; strona przełącza się od razu, bez przeładowania.
// Wykresy Recharts czytają kolory przy renderze, więc po zmianie motywu
// przeładowujemy tylko strony z wykresami (pulpit, wykorzystanie).
const RELOAD_PATHS = ['/dashboard', '/usage'];

export default function ThemePicker() {
  const t = useTranslations('shell.theme');
  const [busy, setBusy] = useState(false);
  const [current, setCurrent] = useState<ThemeName>('light');
  // Motyw bieżącego renderu znany dopiero w przeglądarce (SSR nie widzi <html data-theme>).
  useEffect(() => { setCurrent(getActiveTheme()); }, []);

  async function onChange(value: string) {
    if (!isTheme(value)) return;
    setBusy(true);
    setCurrent(value);
    applyTheme(value);
    setThemeCookie(value);
    try {
      if (getAccessToken()) await apiSetTheme(value);
    } catch {
      // zapis w profilu nie powiódł się — wybór zostaje w ciasteczku tej przeglądarki
    } finally {
      setBusy(false);
      if (RELOAD_PATHS.some(p => window.location.pathname.startsWith(p))) window.location.reload();
    }
  }

  return (
    <label className="block">
      <span className="block text-[10px] uppercase tracking-wider text-mgray/40 mb-1">{t('label')}</span>
      <select
        value={current}
        disabled={busy}
        onChange={e => onChange(e.target.value)}
        className="w-full rounded-md border border-blue/40 bg-dark text-mgray text-xs px-2 py-1
                   focus:outline-none focus:border-teal disabled:opacity-50"
      >
        {THEMES.map(name => <option key={name} value={name}>{t(name)}</option>)}
      </select>
    </label>
  );
}
