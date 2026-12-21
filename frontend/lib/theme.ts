// Motyw interfejsu: jasny (domyślny) albo ciemny.
//
// Kolejność ustalania (jak język w lib/locale.ts):
//   1. users.theme — wybór zapisany w profilu (null = domyślny: jasny)
//   2. ciasteczko govai_theme — kopia wyboru, którą czyta layout serwera,
//      żeby pierwszy render miał już właściwy <html data-theme> (bez mignięcia)
//   3. jasny
// Kolory komponentów to tokeny Tailwind (globals.css); wykresy Recharts dostają
// kolory z chartTheme(), bo przyjmują tylko wartości szesnastkowe.

export const THEMES = ['light', 'dark'] as const;
export type ThemeName = (typeof THEMES)[number];
export const DEFAULT_THEME: ThemeName = 'light';
export const THEME_COOKIE = 'govai_theme';

const ONE_YEAR = 60 * 60 * 24 * 365;

export function isTheme(value: unknown): value is ThemeName {
  return typeof value === 'string' && (THEMES as readonly string[]).includes(value);
}

export function getThemeCookie(): ThemeName | null {
  if (typeof document === 'undefined') return null;
  const match = document.cookie.match(new RegExp(`(?:^|; )${THEME_COOKIE}=([^;]*)`));
  const value = match ? decodeURIComponent(match[1]) : null;
  return isTheme(value) ? value : null;
}

export function setThemeCookie(theme: ThemeName): void {
  document.cookie = `${THEME_COOKIE}=${theme}; path=/; max-age=${ONE_YEAR}; SameSite=Lax`;
}

// Motyw bieżącego renderu (<html data-theme>).
export function getActiveTheme(): ThemeName {
  if (typeof document === 'undefined') return DEFAULT_THEME;
  const value = document.documentElement.dataset.theme;
  return isTheme(value) ? value : DEFAULT_THEME;
}

export function applyTheme(theme: ThemeName): void {
  document.documentElement.dataset.theme = theme;
}

export function effectiveTheme(pref: { theme?: string | null }): ThemeName {
  return isTheme(pref.theme) ? pref.theme : DEFAULT_THEME;
}

export interface ChartTheme {
  tick: string; grid: string; label: string;
  tooltipBg: string; tooltipBorder: string;
  ok: string; blocked: string; total: string; cost: string; calls: string;
}

const CHART: Record<ThemeName, ChartTheme> = {
  light: { tick: '#5B6B82', grid: '#D6DEE9', label: '#1B355E', tooltipBg: '#FFFFFF', tooltipBorder: '#C9D4E3',
           ok: '#2D9C61', blocked: '#C0392B', total: '#0E7C9B', cost: '#0E9F8A', calls: '#1E6FBF' },
  dark:  { tick: '#CBD5E1', grid: '#1E3A5F', label: '#CBD5E1', tooltipBg: '#0D1B2A', tooltipBorder: '#1E6FBF',
           ok: '#2D9C61', blocked: '#C0392B', total: '#00B4D8', cost: '#14b8a6', calls: '#60a5fa' },
};

export function chartTheme(theme: ThemeName = getActiveTheme()): ChartTheme {
  return CHART[theme];
}
