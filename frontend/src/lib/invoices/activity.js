import { formatCurrency, formatDate, toast } from '#lib/stores.js';

/** @param {string | undefined} name */
const by = (name) => (name ? ` by ${name}` : '');

/** @param {string | undefined} address */
const to = (address) => (address ? ` to ${address}` : '');

/** @param {string | undefined} reason */
const because = (reason) => (reason ? `: ${reason}` : '');

/**
 * The addresses the mail server turned away in a send that reached others, or ''. They
 * got nothing, so every place that says "emailed" has to name them.
 *
 * @param {Record<string, any> | null | undefined} detail an event's detail or a send result
 */
export const refusedAddresses = (detail) => (detail?.refused || []).join(', ');

/** @param {Record<string, any>} detail */
const butRefused = (detail) =>
  refusedAddresses(detail) ? `, but the mail server refused ${refusedAddresses(detail)}` : '';

// Without this a schedule's failure reads as one the app is still working on.
/** @param {Record<string, any>} detail */
const notRetried = (detail) =>
  detail.retry === false
    ? `${/[.!?]$/.test(detail.error || '') ? '' : '.'} The app will not send it again by itself.`
    : '';

/**
 * Say how a send went.
 *
 * @param {string} what "Emailed" or "Reminder sent"
 * @param {Record<string, any> | null} result
 * @param {string | null} recipient who it was meant for, if the result does not say
 */
export function announceSent(what, result, recipient) {
  const message = `${what}${to(result?.recipient || recipient || '')}${butRefused(result || {})}`;
  // As an error it stays up long enough to read, and part of it is one.
  if (refusedAddresses(result)) toast.error(message);
  else toast.success(message);
}

/**
 * The latest email of this document that went out or may have, to warn before another
 * one. A failure that is not retried counts: the client may have the message.
 *
 * @param {import('#lib/types.js').InvoiceEvent[]} events newest first
 */
export function lastEmail(events) {
  return (
    events.find(
      ({ type, detail }) =>
        type === 'emailed' || (type === 'email_failed' && detail.retry === false && detail.source !== 'reminder')
    ) || null
  );
}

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
    `Emailed${detail.source === 'schedule' ? ' automatically' : ''}${to(detail.recipient)}${butRefused(detail)}`,
  reminder_sent: (detail) => `Reminder sent${to(detail.recipient)}${butRefused(detail)}`,
  email_failed: (detail) =>
    `${detail.source === 'reminder' ? 'Reminder' : 'Email'} failed${because(detail.error)}${notRetried(detail)}`,
  link_opened: () => 'Link opened',
  payment_recorded: (detail) => `Payment of ${formatCurrency(detail.amount, detail.currency_code)} recorded`,
  // The payment that Mark as Paid adds shrinks when the real one arrives for part of it.
  payment_deleted: (detail) =>
    detail.remaining
      ? `Payment lowered by ${formatCurrency(detail.amount, detail.currency_code)} to ${formatCurrency(detail.remaining, detail.currency_code)}`
      : `Payment of ${formatCurrency(detail.amount, detail.currency_code)} deleted`,
  payment_unrecorded: (detail) =>
    `${detail.amount ? `Payment of ${formatCurrency(detail.amount, detail.currency_code)}` : 'A payment'} received but not recorded${because(detail.reason)}`,
  status_changed: (detail) => `Status changed from ${detail.from} to ${detail.to}`,
  quote_accepted: (detail) =>
    `Accepted${by(detail.name)}${detail.total ? `, ${formatCurrency(detail.total, detail.currency_code)}` : ''}`,
  quote_declined: (detail) => `Declined${by(detail.name)}${because(detail.reason)}`,
  quote_response_cleared: (detail) =>
    `${detail.response === 'accepted' ? 'Acceptance' : 'Refusal'}${by(detail.name)} withdrawn: the quote was edited`,
  converted: (detail) => `Converted to invoice #${detail.invoice_number}`,
};

/** Entries that report a problem. @param {import('#lib/types.js').InvoiceEvent} event */
export const isProblem = ({ type, detail }) =>
  type === 'email_failed' || type === 'payment_unrecorded' || !!refusedAddresses(detail);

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
