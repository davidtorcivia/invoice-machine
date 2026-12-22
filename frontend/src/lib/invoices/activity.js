import { formatCurrency, formatDate } from '#lib/stores.js';

/** @param {string | undefined} name */
const by = (name) => (name ? ` by ${name}` : '');

/** @param {string | undefined} address */
const to = (address) => (address ? ` to ${address}` : '');

/** @param {string | undefined} reason */
const because = (reason) => (reason ? `: ${reason}` : '');

/**
 * What an activity entry says. Details a row from before the upgrade lacks are left
 * out, not guessed. "Emailed" means the mail server took the message, which is not
 * proof that it arrived.
 *
 * @type {Record<string, (detail: Record<string, any>) => string>}
 */
const SENTENCES = {
  created: (detail) => (detail.schedule_id ? 'Created by a schedule' : 'Created'),
  emailed: (detail) =>
    detail.source === 'schedule' ? `Emailed automatically${to(detail.recipient)}` : `Emailed${to(detail.recipient)}`,
  reminder_sent: (detail) => `Reminder sent${to(detail.recipient)}`,
  email_failed: (detail) =>
    `${detail.source === 'reminder' ? 'Reminder' : 'Email'} failed${because(detail.error)}`,
  link_opened: () => 'Link opened',
  payment_recorded: (detail) => `Payment of ${formatCurrency(detail.amount, detail.currency_code)} recorded`,
  payment_deleted: (detail) => `Payment of ${formatCurrency(detail.amount, detail.currency_code)} deleted`,
  status_changed: (detail) => `Status changed from ${detail.from} to ${detail.to}`,
  quote_accepted: (detail) =>
    `Accepted${by(detail.name)}${detail.total ? `, ${formatCurrency(detail.total, detail.currency_code)}` : ''}`,
  quote_declined: (detail) => `Declined${by(detail.name)}${because(detail.reason)}`,
  quote_response_cleared: (detail) =>
    `${detail.response === 'accepted' ? 'Acceptance' : 'Refusal'}${by(detail.name)} withdrawn: the quote was edited`,
  converted: (detail) => `Converted to invoice #${detail.invoice_number}`,
};

/** @param {import('#lib/types.js').InvoiceEvent} event */
export function describeEvent(event) {
  const sentence = SENTENCES[event.type];
  if (sentence) return sentence(event.detail);
  // A type this version has no sentence for: show it rather than drop it.
  const words = event.type.replaceAll('_', ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * The day the money arrived, when that is not the day it was typed in.
 *
 * @param {import('#lib/types.js').InvoiceEvent} event
 */
export function paymentDay(event) {
  const day = event.type === 'payment_recorded' ? formatDate(event.detail.payment_date) : '';
  return day && day !== formatDate(event.created_at) ? day : '';
}

/**
 * Whether the invoice left draft before activity was recorded. Its emails from then
 * are unknown, and a list without any would read as "never sent".
 *
 * @param {import('#lib/types.js').Invoice} invoice
 * @param {import('#lib/types.js').InvoiceEvent[]} events
 */
export function hasUnrecordedPast(invoice, events) {
  return (
    invoice.status !== 'draft' &&
    !events.some((event) => event.type === 'status_changed' && event.detail.from === 'draft')
  );
}
