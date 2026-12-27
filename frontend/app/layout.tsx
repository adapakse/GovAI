import type { Metadata } from 'next';
import { NextIntlClientProvider } from 'next-intl';
import { getLocale, getMessages, getTranslations } from 'next-intl/server';
import { cookies } from 'next/headers';
import './globals.css';
import { DEFAULT_THEME, THEME_COOKIE, isTheme } from '@/lib/theme';
import Sidebar from '@/components/Sidebar';
import AuthProvider from '@/components/AuthProvider';
import ActingBanner from '@/components/ActingBanner';

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations('shell.meta');
  return {
    title: t('title'),
    description: t('description'),
  };
}

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const locale = await getLocale();
  const messages = await getMessages();
  // Motyw z ciasteczka (kopia users.theme) — pierwszy render już we właściwych kolorach, bez mignięcia.
  const themeCookie = cookies().get(THEME_COOKIE)?.value;
  const theme = isTheme(themeCookie) ? themeCookie : DEFAULT_THEME;
  return (
    <html lang={locale} data-theme={theme}>
      <body className="flex h-screen overflow-hidden bg-dark text-white">
        <NextIntlClientProvider locale={locale} messages={messages} timeZone="Europe/Warsaw">
          <AuthProvider>
            <Sidebar />
            <div className="flex-1 flex flex-col min-w-0">
              <ActingBanner />
              <main className="flex-1 overflow-y-auto p-6">
                {children}
              </main>
            </div>
          </AuthProvider>
        </NextIntlClientProvider>
      </body>
    </html>
  );
}
