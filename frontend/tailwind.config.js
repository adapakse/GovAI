/** @type {import('tailwindcss').Config} */
// Kolory są tokenami motywu (zmienne CSS w app/globals.css): te same klasy
// (bg-navy, text-white, border-blue/30, text-red-300…) dają jasny albo ciemny interfejs
// zależnie od atrybutu <html data-theme>. Nie dodawaj kolorów szesnastkowych
// w komponentach — nowy odcień = nowy token tutaj i w globals.css.
const token = (name) => `rgb(var(--c-${name}) / <alpha-value>)`;
const palette = (hue, shade) => `rgb(var(--p-${hue}-${shade}) / <alpha-value>)`;

module.exports = {
  content: ['./app/**/*.{ts,tsx}', './components/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        dark:     token('dark'),      // tło strony
        navy:     token('navy'),      // powierzchnie: karty, pasek boczny
        teal:     token('teal'),      // akcent, przyciski, aktywne elementy
        mgray:    token('mgray'),     // tekst drugorzędny
        lgray:    token('lgray'),     // tekst pomocniczy o wyższym kontraście
        govred:   token('govred'),
        white:    token('white'),     // tekst główny (w jasnym motywie: granat)
        accent:   token('accent'),    // „ai” w logo, znak
        onaccent: token('onaccent'),  // tekst na wypełnionych przyciskach (zawsze biały)
        // blue bez odcienia = token marki (obramowania, linki); blue-300…900 = paleta odbijana w jasnym motywie
        blue:     { DEFAULT: token('blue'), 100: palette('blue', 100), 200: palette('blue', 200), 300: palette('blue', 300), 400: palette('blue', 400), 500: palette('blue', 500), 600: palette('blue', 600), 700: palette('blue', 700), 800: palette('blue', 800), 900: palette('blue', 900) },
        red: { 100: palette('red', 100), 200: palette('red', 200), 300: palette('red', 300), 400: palette('red', 400), 500: palette('red', 500), 600: palette('red', 600), 700: palette('red', 700), 800: palette('red', 800), 900: palette('red', 900) },
        green: { 100: palette('green', 100), 200: palette('green', 200), 300: palette('green', 300), 400: palette('green', 400), 500: palette('green', 500), 600: palette('green', 600), 700: palette('green', 700), 800: palette('green', 800), 900: palette('green', 900) },
        yellow: { 100: palette('yellow', 100), 200: palette('yellow', 200), 300: palette('yellow', 300), 400: palette('yellow', 400), 500: palette('yellow', 500), 600: palette('yellow', 600), 700: palette('yellow', 700), 800: palette('yellow', 800), 900: palette('yellow', 900) },
        orange: { 100: palette('orange', 100), 200: palette('orange', 200), 300: palette('orange', 300), 400: palette('orange', 400), 500: palette('orange', 500), 600: palette('orange', 600), 700: palette('orange', 700), 800: palette('orange', 800), 900: palette('orange', 900) },
        purple: { 100: palette('purple', 100), 200: palette('purple', 200), 300: palette('purple', 300), 400: palette('purple', 400), 500: palette('purple', 500), 600: palette('purple', 600), 700: palette('purple', 700), 800: palette('purple', 800), 900: palette('purple', 900) },
        gray: { 100: palette('gray', 100), 200: palette('gray', 200), 300: palette('gray', 300), 400: palette('gray', 400), 500: palette('gray', 500), 600: palette('gray', 600), 700: palette('gray', 700), 800: palette('gray', 800), 900: palette('gray', 900) },
      },
    },
  },
  plugins: [],
};
