const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * Period keys come from the API as "2026-01", "2026-Q1" or "2026".
 * @param {string} period
 */
export function formatPeriod(period) {
  const [year, part] = String(period).split('-');
  if (!part) return year;
  return part.startsWith('Q') ? `${part} ${year}` : `${MONTHS[Number(part) - 1] || part} ${year}`;
}

/**
 * Money received in the period by payment date. Payloads without `received` only
 * have `paid`, the amount paid on invoices issued in the period.
 *
 * @param {{ received?: string | number, paid?: string | number } | null | undefined} totals
 */
export function receivedAmount(totals) {
  return totals?.received ?? totals?.paid ?? 0;
}

/**
 * @param {string | number} value
 * @param {string | number} max
 */
export function getBarWidth(value, max) {
  if (!Number(max)) return 0;
  return Math.min((Number(value) / Number(max)) * 100, 100);
}
