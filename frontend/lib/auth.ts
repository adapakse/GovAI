import { getActiveLocale, type LocalePreference } from './locale';
import type { Locale } from '@/i18n/locales';
import type { WorkspaceKind } from '@/lib/api';

const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

const T_ACCESS  = 'gai_access';
const T_REFRESH = 'gai_refresh';
const T_USER    = 'gai_user';

export interface AuthUser extends LocalePreference {
  id: string;
  email: string;
  full_name: string;
  role: string;
  // Multitenancy — sesje zapisane przed wdrożeniem nie mają tych pól
  is_super_admin?: boolean;
  tenant?: AuthTenant | null;
  // Hasło tymczasowe (nadane przez administratora) — do zmiany przed dalszą pracą
  must_change_password?: boolean;
  // Super-admin działający w kontekście cudzej organizacji (POST /platform/tenants/{id}/enter)
  acting_as?: boolean;
  // Suma uprawnień aktywnych ról (migracja 031, docs/permissions.md); panel przechodzi na nie z `role` stopniowo
  permissions?: string[];
  // Motyw interfejsu z profilu (036): 'light' | 'dark'; null = domyślny (jasny)
  theme?: string | null;
  // Kody ról (user_roles) i dostępne widoki ról (z uprawnień) — menu „Widoki ról” (1g)
  roles?: string[];
  workspaces?: WorkspaceKind[];
  // MFA i SSO (048): sposób logowania sesji, stan MFA, sesja ograniczona do konfiguracji MFA
  auth_method?: 'pwd' | 'mfa' | 'sso';
  mfa_enabled?: boolean;
  mfa_required?: boolean;
  mfa_setup_required?: boolean;
  recovery_codes_left?: number;
  sso_exempt?: boolean;
}

export interface AuthTenant {
  id: string;
  slug: string;
  name: string;
  is_demo: boolean;
}

// Logowanie hasłem przy włączonym MFA: drugi krok przez apiLoginMfa (token pośredni ważny 5 min)
export interface MfaChallenge {
  mfa_required: true;
  mfa_token: string;
  expires_in: number;
}

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: AuthUser;
}

// ── Storage helpers ───────────────────────────────────────────────────────────

export function getAccessToken(): string | null {
  if (typeof window === 'undefined') return null;
  return localStorage.getItem(T_ACCESS);
}

export function getRefreshToken(): string | null {
  if (typeof window === 'undefined') return null;
  return localStorage.getItem(T_REFRESH);
}

export function getUser(): AuthUser | null {
  if (typeof window === 'undefined') return null;
  const raw = localStorage.getItem(T_USER);
  try { return raw ? JSON.parse(raw) : null; } catch { return null; }
}

export function saveSession(data: LoginResponse): void {
  localStorage.setItem(T_ACCESS, data.access_token);
  localStorage.setItem(T_REFRESH, data.refresh_token);
  localStorage.setItem(T_USER, JSON.stringify(data.user));
  document.cookie = `gai_session=1; path=/; max-age=${60 * 60 * 24 * 7}; SameSite=Lax`;
}

export function clearSession(): void {
  localStorage.removeItem(T_ACCESS);
  localStorage.removeItem(T_REFRESH);
  localStorage.removeItem(T_USER);
  localStorage.removeItem(T_PLATFORM);
  document.cookie = 'gai_session=; path=/; max-age=0';
}

// ── Wejście super-admina do organizacji ───────────────────────────────────────
// Token z POST /platform/tenants/{id}/enter zastępuje bieżący; sesja super-admina
// (access + refresh + user) czeka w T_PLATFORM na powrót. Refresh token super-admina
// odkładamy — odświeżenie dałoby zwykły token platformy i po cichu zmieniło kontekst.

const T_PLATFORM = 'gai_platform_session';

interface PlatformSession {
  access: string;
  refresh: string | null;
  user: string | null;
}

function getPlatformSession(): PlatformSession | null {
  if (typeof window === 'undefined') return null;
  const raw = localStorage.getItem(T_PLATFORM);
  try { return raw ? JSON.parse(raw) : null; } catch { return null; }
}

// Powrót po wygaśnięciu tokenu wejścia (60 min) — strona organizacji pokazuje komunikat
export const ACTING_EXPIRED_URL = '/platform/tenants?actingExpired=1';

export function isActingAsTenant(): boolean {
  return getPlatformSession() !== null;
}

export function enterTenantSession(accessToken: string): void {
  // Przy przejściu z jednej organizacji do drugiej zachowujemy oryginalną sesję platformy
  if (!getPlatformSession()) {
    const backup: PlatformSession = {
      access: localStorage.getItem(T_ACCESS) ?? '',
      refresh: localStorage.getItem(T_REFRESH),
      user: localStorage.getItem(T_USER),
    };
    localStorage.setItem(T_PLATFORM, JSON.stringify(backup));
  }
  localStorage.setItem(T_ACCESS, accessToken);
  localStorage.removeItem(T_REFRESH);
}

/** Powrót do sesji super-admina. false — brak zapisanej sesji (trzeba się zalogować). */
export function exitTenantSession(): boolean {
  const backup = getPlatformSession();
  localStorage.removeItem(T_PLATFORM);
  if (!backup?.access) return false;
  localStorage.setItem(T_ACCESS, backup.access);
  if (backup.refresh) localStorage.setItem(T_REFRESH, backup.refresh);
  else localStorage.removeItem(T_REFRESH);
  if (backup.user) localStorage.setItem(T_USER, backup.user);
  else localStorage.removeItem(T_USER);
  return true;
}

/** Tokeny do wylogowania — przy działaniu w organizacji: sesja super-admina. */
export function logoutTokens(): { access: string | null; refresh: string | null } {
  const backup = getPlatformSession();
  if (backup) return { access: backup.access, refresh: backup.refresh };
  return { access: getAccessToken(), refresh: getRefreshToken() };
}

// ── API calls ─────────────────────────────────────────────────────────────────

export function isMfaChallenge(r: LoginResponse | MfaChallenge): r is MfaChallenge {
  return (r as MfaChallenge).mfa_required === true;
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(`${API}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Accept-Language': getActiveLocale() },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    const e = new Error(errorDetail(err) ?? `POST ${path} → ${r.status}`) as Error & { code?: string | null; status?: number };
    e.code = r.headers.get('X-GovAI-Error');
    e.status = r.status;
    throw e;
  }
  return r.json();
}

export function apiLoginMfa(mfaToken: string, code: { code?: string; recovery_code?: string }): Promise<LoginResponse> {
  return postJson<LoginResponse>('/auth/login/mfa', { mfa_token: mfaToken, ...code });
}

export interface SsoDiscovery { sso: boolean; provider?: string; tenant_slug?: string }

export function apiSsoDiscover(email: string): Promise<SsoDiscovery> {
  return postJson<SsoDiscovery>('/auth/sso/discover', { email });
}

const SSO_BIND = 'gai_sso_bind';

/** Start logowania SSO: sekret wiązania w sessionStorage (karta), hash idzie do API, powrót na bieżący origin. */
export async function ssoStart(tenantSlug: string, loginHint?: string): Promise<void> {
  const raw = new Uint8Array(32);
  crypto.getRandomValues(raw);
  const secret = Array.from(raw, b => b.toString(16).padStart(2, '0')).join('');
  sessionStorage.setItem(SSO_BIND, secret);
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(secret));
  const bind = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
  const params = new URLSearchParams({ bind, return: window.location.origin });
  if (loginHint) params.set('login_hint', loginHint);
  window.location.href = `${API}/auth/sso/${encodeURIComponent(tenantSlug)}/start?${params}`;
}

export async function apiSsoExchange(code: string): Promise<LoginResponse> {
  const secret = sessionStorage.getItem(SSO_BIND) ?? '';
  sessionStorage.removeItem(SSO_BIND);
  return postJson<LoginResponse>('/auth/sso/exchange', { code, bind_secret: secret });
}

export async function apiLogin(email: string, password: string): Promise<LoginResponse | MfaChallenge> {
  const r = await fetch(`${API}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Accept-Language': getActiveLocale() },
    body: JSON.stringify({ email, password }),
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    const e = new Error(err?.detail ?? `POST /auth/login → ${r.status}`) as Error & { code?: string | null };
    e.code = r.headers.get('X-GovAI-Error');
    throw e;
  }
  return r.json();
}

// Odświeżenie sesji wstrzymuje wszystkie żądania panelu (ensureFreshToken), więc ma limit czasu i jedną ponowną
// próbę: zawieszone połączenie po bezczynności nie może zablokować panelu na minuty.
const REFRESH_TIMEOUT_MS = 15_000;

async function postRefresh(refresh_token: string): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REFRESH_TIMEOUT_MS);
  try {
    return await fetch(`${API}/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token }),
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timer);
  }
}

export async function apiRefresh(refresh_token: string): Promise<{ access_token: string }> {
  let r: Response;
  try {
    r = await postRefresh(refresh_token);
  } catch {
    // limit czasu albo błąd sieci — jedna ponowna próba na nowym połączeniu
    r = await postRefresh(refresh_token);
  }
  if (!r.ok) throw new Error(`POST /auth/refresh → ${r.status}`);
  return r.json();
}

export async function apiLogout(refresh_token: string, access_token: string): Promise<void> {
  await fetch(`${API}/auth/logout`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': `Bearer ${access_token}`,
    },
    body: JSON.stringify({ refresh_token }),
  }).catch(() => {});
}

// Zapis języka w profilu (null = domyślny instancji). Aktualizuje też
// użytkownika w localStorage, żeby AuthProvider nie przywrócił starego języka.
export async function apiSetLocale(locale: Locale | null): Promise<AuthUser> {
  const token = await ensureFreshToken();
  const r = await fetch(`${API}/auth/me/locale`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      'Accept-Language': locale ?? getActiveLocale(),
      ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ locale }),
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    throw new Error(err?.detail ?? `PUT /auth/me/locale → ${r.status}`);
  }
  const user: AuthUser = await r.json();
  const stored = getUser();
  if (stored) localStorage.setItem(T_USER, JSON.stringify({ ...stored, ...user }));
  return user;
}

// Odświeża zapisanego użytkownika z GET /auth/me (np. stara sesja bez tenant).
// Błędy połykane — zwraca null, a dotychczasowa sesja zostaje bez zmian.
export async function apiMe(): Promise<AuthUser | null> {
  try {
    const token = await ensureFreshToken();
    if (!token) return null;
    const r = await fetch(`${API}/auth/me`, {
      headers: { 'Authorization': `Bearer ${token}`, 'Accept-Language': getActiveLocale() },
    });
    if (!r.ok) return null;
    const user: AuthUser = await r.json();
    const stored = getUser();
    const merged = { ...(stored ?? {}), ...user } as AuthUser;
    localStorage.setItem(T_USER, JSON.stringify(merged));
    return merged;
  } catch {
    return null;
  }
}

// Zmiana własnego hasła. API unieważnia przy tym wszystkie sesje (refresh tokeny),
// więc wołający loguje się ponownie nowym hasłem.
export async function apiChangeOwnPassword(newPassword: string): Promise<void> {
  const token = await ensureFreshToken();
  const r = await fetch(`${API}/auth/me/password`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Accept-Language': getActiveLocale(),
      ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ new_password: newPassword }),
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    throw new Error(errorDetail(err) ?? `POST /auth/me/password → ${r.status}`);
  }
}

/** Komunikat z odpowiedzi FastAPI: detail jako tekst albo lista błędów walidacji (422). */
export function errorDetail(body: unknown): string | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const msgs = detail
      .map(d => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : ''))
      .filter(Boolean)
      // pydantic poprzedza błędy walidatorów prefiksem "Value error, "
      .map(m => m.replace(/^Value error, /, ''));
    return msgs.length ? msgs.join('; ') : null;
  }
  return null;
}

// Organizacja z adresu (subdomena {slug}.<domena>) — branding ekranu logowania.
// null = adres uniwersalny albo nieznana organizacja (404) lub błąd sieci.
export interface PublicTenant {
  slug: string;
  name: string;
  default_locale: string | null;
}

export async function apiPublicTenant(): Promise<PublicTenant | null> {
  try {
    const r = await fetch(`${API}/public/tenant`, { cache: 'no-store' });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

// ── Token refresh with retry ──────────────────────────────────────────────────

let _refreshPromise: Promise<string> | null = null;

export async function ensureFreshToken(): Promise<string | null> {
  const access = getAccessToken();
  if (!access) return null;

  // Check if token is about to expire (< 2 min) by decoding payload
  try {
    const payload = JSON.parse(atob(access.split('.')[1]));
    const expiresIn = payload.exp * 1000 - Date.now();
    if (expiresIn > 2 * 60 * 1000) return access;
  } catch {
    return access;
  }

  // Token wejścia do organizacji nie ma refresh tokenu — do wygaśnięcia używamy go,
  // potem wracamy do sesji super-admina (panel organizacji platformy).
  if (isActingAsTenant()) {
    try {
      const payload = JSON.parse(atob(access.split('.')[1]));
      if (payload.exp * 1000 > Date.now() + 5_000) return access;
    } catch { /* uszkodzony token — wróć */ }
    if (exitTenantSession() && typeof window !== 'undefined') window.location.href = ACTING_EXPIRED_URL;
    return null;
  }

  // Token expiring — refresh (deduplicate concurrent calls)
  if (!_refreshPromise) {
    const refreshToken = getRefreshToken();
    if (!refreshToken) return null;
    _refreshPromise = apiRefresh(refreshToken)
      .then(({ access_token }) => {
        localStorage.setItem(T_ACCESS, access_token);
        return access_token;
      })
      .finally(() => { _refreshPromise = null; });
  }
  return _refreshPromise;
}

// Zapis motywu interfejsu w profilu (null = domyślny, jasny) — jak apiSetLocale.
export async function apiSetTheme(theme: 'light' | 'dark' | null): Promise<AuthUser> {
  const token = await ensureFreshToken();
  const r = await fetch(`${API}/auth/me/theme`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      'Accept-Language': getActiveLocale(),
      ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ theme }),
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    throw new Error(err?.detail ?? `PUT /auth/me/theme → ${r.status}`);
  }
  const user: AuthUser = await r.json();
  const stored = getUser();
  if (stored) localStorage.setItem(T_USER, JSON.stringify({ ...stored, ...user }));
  return user;
}
