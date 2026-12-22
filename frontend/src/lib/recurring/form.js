import { createLineItem } from '#lib/invoices/lineItems.js';
import { formatDate } from '#lib/stores.js';

/**
 * @typedef {import('#lib/invoices/lineItems.js').LineItemDraft} LineItemDraft
 * @typedef {{
 *   id?: number|string,
 *   client_id: string | number,
 *   name: string,
 *   frequency: string,
 *   schedule_day: string | number,
 *   schedule_month: string | number,
 *   quarter_month: string | number,
 *   currency_code: string,
 *   payment_terms_days: string | number,
 *   notes: string,
 *   line_items: LineItemDraft[],
 *   is_active: boolean,
 *   tax_enabled: boolean | null,
 *   no_tax: boolean,
 *   tax_rate: string | number,
 *   tax_name: string,
 *   show_payment_instructions: boolean,
 *   selected_payment_methods: string[],
 *   auto_email_enabled: boolean,
 *   email_subject_template: string,
 *   email_body_template: string,
 *   use_default_notes: boolean
 * }} ScheduleFormData
 * @typedef {{
 *   id: number|string,
 *   client_id: number|string,
 *   name: string,
 *   frequency: string,
 *   schedule_day: number,
 *   schedule_month?: number,
 *   quarter_month?: number,
 *   currency_code: string,
 *   payment_terms_days: number,
 *   notes?: string,
 *   line_items?: LineItemDraft[],
 *   is_active: boolean,
 *   tax_enabled: boolean | null,
 *   tax_rate?: string | number,
 *   tax_name?: string,
 *   show_payment_instructions?: boolean,
 *   selected_payment_methods?: string[],
 *   auto_email_enabled?: boolean,
 *   email_subject_template?: string,
 *   email_body_template?: string,
 *   use_default_notes?: boolean,
 *   client_name?: string,
 *   client_business?: string,
 *   next_invoice_date?: string
 * }} RecurringSchedule
 */

export const weekdayOptions = [
  { value: 0, label: 'Monday' },
  { value: 1, label: 'Tuesday' },
  { value: 2, label: 'Wednesday' },
  { value: 3, label: 'Thursday' },
  { value: 4, label: 'Friday' },
  { value: 5, label: 'Saturday' },
  { value: 6, label: 'Sunday' }
];

export const quarterMonthOptions = [
  { value: 1, label: '1st month (Jan, Apr, Jul, Oct)' },
  { value: 2, label: '2nd month (Feb, May, Aug, Nov)' },
  { value: 3, label: '3rd month (Mar, Jun, Sep, Dec)' }
];

export const monthOptions = [
  { value: 1, label: 'January' },
  { value: 2, label: 'February' },
  { value: 3, label: 'March' },
  { value: 4, label: 'April' },
  { value: 5, label: 'May' },
  { value: 6, label: 'June' },
  { value: 7, label: 'July' },
  { value: 8, label: 'August' },
  { value: 9, label: 'September' },
  { value: 10, label: 'October' },
  { value: 11, label: 'November' },
  { value: 12, label: 'December' }
];

/**
 * What a new schedule for this client bills in, as New Invoice would.
 *
 * @param {import('#lib/types.js').Client | null | undefined} client
 * @param {import('#lib/types.js').BusinessProfile | null | undefined} profile
 */
export function clientScheduleDefaults(client, profile) {
  return {
    currency_code: client?.preferred_currency || profile?.default_currency_code || 'USD',
    payment_terms_days: client?.payment_terms_days ?? profile?.default_payment_terms_days ?? 30
  };
}

/**
 * @param {import('#lib/types.js').BusinessProfile | null} [profile]
 * @returns {ScheduleFormData}
 */
export function createScheduleFormData(profile = null) {
  return {
    client_id: '',
    name: '',
    frequency: 'monthly',
    schedule_day: 1,
    schedule_month: 1,
    quarter_month: 1,
    ...clientScheduleDefaults(null, profile),
    notes: '',
    line_items: [createLineItem()],
    is_active: true,
    tax_enabled: null,
    no_tax: false,
    tax_rate: '',
    tax_name: 'Tax',
    show_payment_instructions: true,
    selected_payment_methods: [],
    auto_email_enabled: false,
    email_subject_template: '',
    email_body_template: '',
    use_default_notes: true
  };
}

/**
 * @param {RecurringSchedule} schedule
 * @returns {ScheduleFormData}
 */
export function createScheduleFormDataFromSchedule(schedule) {
  return {
    client_id: schedule.client_id,
    name: schedule.name,
    frequency: schedule.frequency,
    schedule_day: schedule.schedule_day,
    schedule_month: schedule.schedule_month ?? new Date().getMonth() + 1,
    quarter_month: schedule.quarter_month || 1,
    currency_code: schedule.currency_code,
    payment_terms_days: schedule.payment_terms_days,
    notes: schedule.notes || '',
    // Copies of each item, so edits abandoned by Cancel never reach the schedule shown on the page.
    line_items: schedule.line_items?.length ? schedule.line_items.map((item) => ({ ...item })) : [createLineItem()],
    is_active: schedule.is_active,
    tax_enabled: schedule.tax_enabled,
    // An unticked box cannot tell "no tax" from "use the defaults", so remember which it was.
    no_tax: schedule.tax_enabled === false,
    tax_rate: schedule.tax_rate || '',
    tax_name: schedule.tax_name || 'Tax',
    show_payment_instructions: schedule.show_payment_instructions !== false,
    selected_payment_methods: [...(schedule.selected_payment_methods || [])],
    auto_email_enabled: schedule.auto_email_enabled || false,
    email_subject_template: schedule.email_subject_template || '',
    email_body_template: schedule.email_body_template || '',
    use_default_notes: schedule.use_default_notes !== false
  };
}

/**
 * @param {ScheduleFormData} formData
 * @returns {string} what stops the schedule from being saved, or ''
 */
export function scheduleError(formData) {
  if (!formData.client_id) return 'Please select a client';
  if (!formData.name) return 'Please enter a schedule name';
  // An emptied number input binds null, which Number() turns into 0: due on receipt.
  if (formData.payment_terms_days == null || formData.payment_terms_days === '') {
    return 'Enter the payment terms in days (0 = due on receipt)';
  }
  return '';
}

/**
 * Build the request body for a create/update.
 *
 * Only fields the API actually accepts are sent — `id` and any UI-only state are
 * dropped rather than relying on the server to ignore them.
 *
 * @param {ScheduleFormData} formData
 * @param {Array<Record<string, unknown>>} lineItems the form's rows as read by readLineItems
 */
export function buildSchedulePayload(formData, lineItems) {
  return {
    client_id: Number(formData.client_id),
    name: formData.name,
    frequency: formData.frequency,
    schedule_day: Number(formData.schedule_day),
    schedule_month: formData.frequency === 'yearly' ? Number(formData.schedule_month) : null,
    quarter_month: formData.frequency === 'quarterly' ? Number(formData.quarter_month) : 1,
    currency_code: formData.currency_code,
    payment_terms_days: Number(formData.payment_terms_days),
    notes: formData.use_default_notes ? '' : formData.notes,
    use_default_notes: !!formData.use_default_notes,
    line_items: lineItems,
    show_payment_instructions: !!formData.show_payment_instructions,
    selected_payment_methods: formData.selected_payment_methods || [],
    auto_email_enabled: !!formData.auto_email_enabled,
    email_subject_template: formData.email_subject_template || null,
    email_body_template: formData.email_body_template || null,
    is_active: !!formData.is_active,
    // null uses the client or global default. A schedule set to no tax has to stay so, or
    // renaming it would start charging tax.
    tax_enabled: formData.tax_enabled ? true : formData.no_tax ? false : null,
    tax_rate: formData.tax_enabled && formData.tax_rate ? Number(formData.tax_rate) : null,
    tax_name: formData.tax_name || null
  };
}

/**
 * @param {string} frequency
 */
export function formatFrequency(frequency) {
  const labels = {
    daily: 'Daily',
    weekly: 'Weekly',
    monthly: 'Monthly',
    quarterly: 'Quarterly',
    yearly: 'Yearly'
  };
  return labels[frequency] || frequency;
}

/**
 * @param {string | undefined} dateStr
 */
export function formatScheduleDate(dateStr) {
  return dateStr ? formatDate(dateStr) : '-';
}
