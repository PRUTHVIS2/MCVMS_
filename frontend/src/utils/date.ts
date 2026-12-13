export const TIMEZONE = 'Asia/Kolkata';

/**
 * Format timestamp (epoch ms) to local 24h time in Asia/Kolkata (HH:mm:ss).
 */
export function formatLocalTime(tsMs?: number | string | null): string {
  if (!tsMs) return '';
  const num = typeof tsMs === 'string' ? Number(tsMs) : tsMs;
  if (isNaN(num) || num <= 0) return '';
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: TIMEZONE,
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(new Date(num));
  } catch {
    return '';
  }
}

/**
 * Format timestamp (epoch ms) to local date and time in Asia/Kolkata.
 */
export function formatLocalDateTime(tsMs?: number | string | null): string {
  if (!tsMs) return '';
  const num = typeof tsMs === 'string' ? Number(tsMs) : tsMs;
  if (isNaN(num) || num <= 0) return '';
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: TIMEZONE,
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(new Date(num));
  } catch {
    return '';
  }
}

/**
 * Format timestamp (epoch ms) to date in Asia/Kolkata.
 */
export function formatLocalDate(tsMs?: number | string | null): string {
  if (!tsMs) return '';
  const num = typeof tsMs === 'string' ? Number(tsMs) : tsMs;
  if (isNaN(num) || num <= 0) return '';
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: TIMEZONE,
      year: 'numeric',
      month: 'short',
      day: '2-digit',
    }).format(new Date(num));
  } catch {
    return '';
  }
}

/**
 * Returns date formatted as YYYY-MM-DD in Asia/Kolkata timezone.
 */
export function getLocalDateString(tsMs?: number | string | null): string {
  if (!tsMs) return '';
  const num = typeof tsMs === 'string' ? Number(tsMs) : tsMs;
  if (isNaN(num) || num <= 0) return '';
  try {
    return new Intl.DateTimeFormat('en-CA', {
      timeZone: TIMEZONE,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).format(new Date(num));
  } catch {
    return '';
  }
}

/**
 * Returns 24h time formatted as HH:MM in Asia/Kolkata timezone.
 */
export function getLocalTimeString(tsMs?: number | string | null): string {
  if (!tsMs) return '';
  const num = typeof tsMs === 'string' ? Number(tsMs) : tsMs;
  if (isNaN(num) || num <= 0) return '';
  try {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: TIMEZONE,
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(num));
  } catch {
    return '';
  }
}

/**
 * Normalizes user-entered date string (YYYY-MM-DD or DD/MM/YYYY) into YYYY-MM-DD.
 */
export function normalizeDateInput(val?: string | null): string | null {
  if (!val || !val.trim()) return null;
  const s = val.trim();
  const mIso = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (mIso) {
    const y = mIso[1];
    const m = mIso[2].padStart(2, '0');
    const d = mIso[3].padStart(2, '0');
    return `${y}-${m}-${d}`;
  }
  const mDmy = s.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
  if (mDmy) {
    const d = mDmy[1].padStart(2, '0');
    const m = mDmy[2].padStart(2, '0');
    const y = mDmy[3];
    return `${y}-${m}-${d}`;
  }
  return null;
}

/**
 * Start of a YYYY-MM-DD day in Asia/Kolkata (always UTC+05:30) as epoch ms; undefined when it is not a real date.
 */
export function localDayStartMs(day?: string | null): number | undefined {
  const ms = day ? Date.parse(`${day}T00:00:00+05:30`) : NaN;
  return isNaN(ms) ? undefined : ms;
}

/**
 * Normalizes user-entered time string (HH:MM or H:MM) into HH:MM (24h).
 */
export function normalizeTimeInput(val?: string | null): string | null {
  if (!val || !val.trim()) return null;
  const s = val.trim();
  const m = s.match(/^(\d{1,2}):(\d{1,2})$/);
  if (m) {
    const hh = m[1].padStart(2, '0');
    const mm = m[2].padStart(2, '0');
    return `${hh}:${mm}`;
  }
  return null;
}

