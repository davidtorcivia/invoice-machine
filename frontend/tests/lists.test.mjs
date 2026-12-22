/** Unit tests for the pure list and report helpers. Run: node --test tests/lists.test.mjs */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  getBulkActionMessage,
  getBulkResultMessage,
  getEffectiveStatus,
  isBulkEligible,
  isOverdue,
} from '#lib/invoices/list.js';
import { formatPeriod, getBarWidth, receivedAmount } from '#lib/reports/format.js';

const past = { status: 'sent', document_type: 'invoice', due_date: '2000-01-01' };

test('the API decides what is overdue, with the due date as fallback', () => {
  assert.equal(isOverdue(past), true);
  assert.equal(isOverdue({ ...past, is_overdue: false }), false);
  assert.equal(getEffectiveStatus({ ...past, is_overdue: false }), 'sent');
  assert.equal(getEffectiveStatus({ ...past, due_date: '2999-01-01', is_overdue: true }), 'overdue');
});

test('the bulk dialog and result leave out what the server would refuse', () => {
  const selected = [
    past,
    { status: 'draft', document_type: 'invoice' },
    { status: 'paid', document_type: 'invoice' },
    { status: 'sent', document_type: 'quote' },
  ];
  assert.deepEqual(selected.filter((invoice) => isBulkEligible('mark_paid', invoice)), [past]);
  assert.match(getBulkActionMessage('mark_paid', selected), /^Mark 1 invoice as paid\? 3 .*skipped/);
  assert.equal(
    getBulkResultMessage('mark_paid', { successful: 1, failed: 0 }, 3),
    '1 invoice marked as paid, 3 skipped',
  );
});

test('report periods read as dates', () => {
  assert.equal(formatPeriod('2026-01'), 'Jan 2026');
  assert.equal(formatPeriod('2026-Q3'), 'Q3 2026');
  assert.equal(formatPeriod('2026'), '2026');
});

test('received falls back to paid only when the API does not report it', () => {
  assert.equal(receivedAmount({ received: '0.00', paid: '5.00' }), '0.00');
  assert.equal(receivedAmount({ paid: '5.00' }), '5.00');
  assert.equal(getBarWidth('5', '0.00'), 0);
});
