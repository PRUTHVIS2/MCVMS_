/** Light or dark mode: a class on <html> (colours in index.css), remembered in this browser. */
export type Theme = 'light' | 'dark';

// index.html reads the same key before the first paint
const THEME_KEY = 'mcvms_theme';

export function currentTheme(): Theme {
  return document.documentElement.classList.contains('light') ? 'light' : 'dark';
}

export function applyTheme(theme: Theme): void {
  document.documentElement.classList.remove('light', 'dark');
  document.documentElement.classList.add(theme);
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Storage is blocked: the choice lasts until the page is reloaded
  }
}
