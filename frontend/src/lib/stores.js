import { writable } from 'svelte/store';
import { browser } from '$app/env';
import { request, setCsrfToken } from '#lib/api.js';

/**
 * @typedef {{ id: number, message: string, type: 'success' | 'error' | 'info' }} ToastMessage
 */

// ===== Auth Store =====

const DEFAULT_AUTH_STATE = {
  loading: false,
  authenticated: false,
  needsSetup: false,
  username: null,
  checkFailed: false,
};

function buildAuthState(data = {}) {
  return {
    ...DEFAULT_AUTH_STATE,
    authenticated: !!data.authenticated,
    needsSetup: !!data.needs_setup,
    username: data.username ?? null,
    checkFailed: false,
  };
}

function createAuthStore() {
  const { subscribe, set } = writable({
    ...DEFAULT_AUTH_STATE,
    loading: true,
  });

  return {
    subscribe,
    check: async () => {
      try {
        const data = await request('/auth/status');
        if (data?.csrf_token) setCsrfToken(data.csrf_token);
        set(buildAuthState(data));
        return data;
      } catch (e) {
        set({ ...DEFAULT_AUTH_STATE, checkFailed: true });
        return { authenticated: false, needs_setup: false, check_failed: true };
      }
    },
    login: async (username, password) => {
      const data = await request('/auth/login', {
        method: 'POST',
        body: { username, password },
      });
      set(buildAuthState({ authenticated: true, username: data.username }));
      return data;
    },
    setup: async (username, password) => {
      const data = await request('/auth/setup', {
        method: 'POST',
        body: { username, password },
      });
      set(buildAuthState({ authenticated: true, username: data.username }));
      return data;
    },
    logout: async () => {
      await request('/auth/logout', { method: 'POST' });
      set(DEFAULT_AUTH_STATE);
    },
    changePassword: async (currentPassword, newPassword) => {
      return request('/auth/password', {
        method: 'POST',
        body: { current_password: currentPassword, new_password: newPassword },
      });
    },
  };
}

export const auth = createAuthStore();

// ===== UI State =====

export const sidebarOpen = writable(false);

export const toggleSidebar = () => {
  sidebarOpen.update((open) => !open);
};

// ===== Theme Store =====

function applyTheme(theme) {
  if (!browser) return;

  const root = document.documentElement;
  root.classList.remove('light', 'dark');

  if (theme === 'light') {
    root.classList.add('light');
  } else if (theme === 'dark') {
    root.classList.add('dark');
  }
}

function persistTheme(theme) {
  if (browser) {
    localStorage.setItem('theme', theme);
  }
}

function getNextTheme(theme) {
  return theme === 'system' ? 'light' : theme === 'light' ? 'dark' : 'system';
}

function createThemeStore() {
  const stored = browser ? localStorage.getItem('theme') : null;
  const initial = stored || 'system';

  const { subscribe, set, update } = writable(initial);

  if (browser) {
    applyTheme(initial);
  }

  return {
    subscribe,
    set: (value) => {
      persistTheme(value);
      applyTheme(value);
      set(value);
    },
    toggle: () => {
      update((current) => {
        const next = getNextTheme(current);
        persistTheme(next);
        applyTheme(next);
        return next;
      });
    },
  };
}

export const theme = createThemeStore();

// ===== Toast Notifications =====

function createToastStore() {
  /** @type {import('svelte/store').Writable<ToastMessage[]>} */
  const { subscribe, update } = writable([]);

  let nextId = 0;

  /** @param {string} message @param {'success' | 'error' | 'info'} [type='info'] */
  const show = (message, type = 'info') => {
    // Monotonic id so two toasts in the same millisecond don't collide.
    const id = ++nextId;
    update((toasts) => [...toasts, { id, message, type }]);

    // Errors linger so they can actually be read; others auto-dismiss quickly.
    const ttl = type === 'error' ? 8000 : 3000;
    setTimeout(() => {
      update((toasts) => toasts.filter((t) => t.id !== id));
    }, ttl);
  };

  return {
    subscribe,
    show,
    success: (message) => show(message, 'success'),
    error: (message) => show(message, 'error'),
    info: (message) => show(message, 'info'),
    dismiss: (id) => {
      update((toasts) => toasts.filter((t) => t.id !== id));
    },
  };
}

export const toast = createToastStore();

// ===== Formatters =====

// Same list as service/common.py, so the screen, the PDF and the server's rounding
// agree. Intl's own list differs from it for the krona and the ariary.
const ZERO_DECIMAL_CURRENCIES = new Set(
  'BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF UGX VND VUV XAF XOF XPF'.split(' ')
);

/** Decimals an amount is rounded to. @param {string} currency */
export const currencyDecimals = (currency) => (ZERO_DECIMAL_CURRENCIES.has(currency) ? 0 : 2);

export const formatCurrency = (amount, currency = 'USD') => {
  const num = typeof amount === 'string' ? parseFloat(amount) : Number(amount);
  const safe = Number.isFinite(num) ? num : 0;
  // A price of 0.50 yen a word is valid, so a fraction is shown when there is one.
  const digits = currencyDecimals(currency) === 0 && Number.isInteger(Number(safe.toFixed(2))) ? 0 : 2;
  try {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: currency || 'USD',
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }).format(safe);
  } catch {
    // Unknown/invalid currency code: fall back to amount + code.
    return `${safe.toFixed(2)} ${currency}`;
  }
};

/**
 * One line per currency other than the headline one. Currencies are never added
 * together, so each needs its own line or it would go unseen.
 *
 * @param {Record<string, any> | null | undefined} byCurrency
 * @param {string} headline currency already shown
 * @param {(totals: any) => string | number | null | undefined} pick
 */
export function otherCurrencyLines(byCurrency, headline, pick) {
  return Object.entries(byCurrency || {})
    .filter(([code, totals]) => code !== headline && Number(pick(totals)))
    .map(([code, totals]) => formatCurrency(pick(totals), code));
}

/** @param {Date} date */
const toLocalIsoDate = (date) => {
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
};

/** Today's calendar date in the browser's timezone, as YYYY-MM-DD. */
export const localToday = () => toLocalIsoDate(new Date());

/**
 * Calendar-day arithmetic on a YYYY-MM-DD string, in local time so no UTC shift.
 * @param {string} isoDate
 * @param {number} days
 */
export const addDays = (isoDate, days) => {
  const [year, month, day] = isoDate.split('-').map(Number);
  return toLocalIsoDate(new Date(year, month - 1, day + days));
};

/**
 * A datetime is an instant. The API's are UTC, and SQLite drops the offset, so a bare
 * one is read as UTC too.
 *
 * @param {string} str
 */
const parseInstant = (str) => new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(str) ? str : `${str}Z`);

/** An API datetime in the reader's own timezone, such as "Dec 2, 2026, 3:04 PM". */
export const formatDateTime = (dateStr) => {
  const date = parseInstant(String(dateStr || ''));
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
};

export const formatDate = (dateStr, format = 'short') => {
  if (!dateStr) return '';
  const str = String(dateStr);
  let date;
  if (str.includes('T')) {
    // Show an instant's local day.
    date = parseInstant(str);
    if (Number.isNaN(date.getTime())) return '';
  } else {
    // A bare date is a calendar day; new Date("YYYY-MM-DD") would parse it as UTC.
    const [year, month, day] = str.split('-').map(Number);
    if (!year || !month || !day) return '';
    date = new Date(year, month - 1, day);
  }
  if (format === 'short') {
    return date.toLocaleDateString('en-US', {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    });
  }
  return date.toLocaleDateString('en-US', {
    month: 'long',
    day: 'numeric',
    year: 'numeric',
  });
};

