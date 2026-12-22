export const sortOptions = [
  { value: 'issue_date-desc', label: 'Date (newest)', field: 'issue_date', dir: 'desc' },
  { value: 'issue_date-asc', label: 'Date (oldest)', field: 'issue_date', dir: 'asc' },
  { value: 'due_date-desc', label: 'Due Date (newest)', field: 'due_date', dir: 'desc' },
  { value: 'due_date-asc', label: 'Due Date (oldest)', field: 'due_date', dir: 'asc' },
  { value: 'client-asc', label: 'Client (A-Z)', field: 'client', dir: 'asc' },
  { value: 'client-desc', label: 'Client (Z-A)', field: 'client', dir: 'desc' },
  { value: 'invoice_number-desc', label: 'Invoice # (newest)', field: 'invoice_number', dir: 'desc' },
  { value: 'invoice_number-asc', label: 'Invoice # (oldest)', field: 'invoice_number', dir: 'asc' },
  { value: 'total-desc', label: 'Total (high-low)', field: 'total', dir: 'desc' },
  { value: 'total-asc', label: 'Total (low-high)', field: 'total', dir: 'asc' },
  { value: 'status-asc', label: 'Status (A-Z)', field: 'status', dir: 'asc' }
];

export const statusConfig = {
  draft: { class: 'badge-draft', label: 'Draft' },
  sent: { class: 'badge-sent', label: 'Sent' },
  paid: { class: 'badge-paid', label: 'Paid' },
  overdue: { class: 'badge-overdue', label: 'Overdue' },
  cancelled: { class: 'badge-cancelled', label: 'Cancelled' }
};

export const yearOptions = Array.from({ length: 6 }, (_, index) => new Date().getFullYear() - index);

/**
 * @param {{ status: string, document_type?: string }} invoice
 */
export function getNormalizedStatus(invoice) {
  if (invoice.document_type === 'quote' && ['paid', 'overdue'].includes(invoice.status)) {
    return 'sent';
  }
  return invoice.status;
}

/**
 * The API's `is_overdue` uses the business date and the balance, so it always
 * agrees with the Overdue filter. The date check below covers payloads without it.
 *
 * @param {{ status: string, due_date?: string, document_type?: string, is_overdue?: boolean }} invoice
 */
export function isOverdue(invoice) {
  if (typeof invoice.is_overdue === 'boolean') {
    return invoice.is_overdue;
  }
  if (invoice.document_type === 'quote') {
    return false;
  }
  if (invoice.status === 'paid' || invoice.status === 'cancelled' || invoice.status === 'draft') {
    return false;
  }
  if (!invoice.due_date) return false;
  // Parse as local date to avoid UTC timezone mismatch
  const [year, month, day] = invoice.due_date.split('-').map(Number);
  const dueDate = new Date(year, month - 1, day);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return dueDate < today;
}

/**
 * @param {{ status: string, due_date?: string, document_type?: string, is_overdue?: boolean }} invoice
 */
export function getEffectiveStatus(invoice) {
  const normalizedStatus = getNormalizedStatus(invoice);
  if (isOverdue(invoice) && invoice.status !== 'overdue') {
    return 'overdue';
  }
  return normalizedStatus;
}

export function getBulkActionLabel(action) {
  return {
    mark_sent: 'Mark as Sent',
    mark_paid: 'Mark as Paid',
    delete: 'Delete'
  }[action] || action;
}

/**
 * Whether the server would accept this bulk action for the invoice. The buttons,
 * the dialog text and the request all use it, so they cannot disagree.
 *
 * @param {string | null} action
 * @param {{ status: string, document_type?: string }} invoice
 */
export function isBulkEligible(action, invoice) {
  switch (action) {
    case 'mark_sent':
      return invoice.status === 'draft';
    case 'mark_paid':
      return invoice.document_type !== 'quote' && ['sent', 'overdue'].includes(invoice.status);
    default:
      return true;
  }
}

/** @param {number} count */
function countInvoices(count) {
  return `${count} invoice${count !== 1 ? 's' : ''}`;
}

/**
 * @param {string | null} action
 * @param {Array<{ status: string, document_type?: string }>} selectedInvoices
 */
export function getBulkActionMessage(action, selectedInvoices) {
  const count = selectedInvoices.filter((invoice) => isBulkEligible(action, invoice)).length;
  const skipped = selectedInvoices.length - count;
  switch (action) {
    case 'mark_sent':
      return `Mark ${countInvoices(count)} as sent?${skipped ? ` ${skipped} not in draft will be skipped.` : ''}`;
    case 'mark_paid':
      return `Mark ${countInvoices(count)} as paid?${skipped ? ` ${skipped} that cannot be marked paid will be skipped.` : ''}`;
    case 'delete':
      return `Move ${countInvoices(count)} to trash? You can restore them later.`;
    default:
      return `Apply action to ${countInvoices(count)}?`;
  }
}

/**
 * @param {string | null} action
 * @param {{ successful: number, failed: number }} result
 * @param {number} skipped rows left out because the action does not apply to them
 */
export function getBulkResultMessage(action, result, skipped) {
  const done = { mark_sent: 'marked as sent', mark_paid: 'marked as paid', delete: 'moved to trash' }[action] || 'updated';
  const parts = [`${countInvoices(result.successful)} ${done}`];
  if (skipped > 0) parts.push(`${skipped} skipped`);
  if (result.failed > 0) parts.push(`${result.failed} failed`);
  return parts.join(', ');
}
