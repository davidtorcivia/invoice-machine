/** Unit tests for the line-item form helpers. Run: node --test tests/lineItems.test.mjs */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { applyPastLine, createLineItem, lineItemDraft, readLineItems } from '#lib/invoices/lineItems.js';

const design = { description: 'Design', unit_type: 'hours', unit_price: '150.00' };
const logo = { description: 'Logo', unit_type: 'qty', unit_price: '900.00' };

test('a past line fills a blank row, and another pick replaces its price', () => {
  const row = createLineItem();
  applyPastLine(row, design);
  assert.deepEqual([row.description, row.unit_price, row.unit_type], ['Design', '150.00', 'hours']);
  applyPastLine(row, logo);
  assert.deepEqual([row.description, row.unit_price, row.unit_type], ['Logo', '900.00', 'qty']);
});

test('a price the user entered survives a pick, even zero or the suggested amount', () => {
  for (const price of [175, 0, 150]) {
    const row = createLineItem();
    applyPastLine(row, design);
    // What a number input binds once it has been typed in.
    row.unit_price = price;
    applyPastLine(row, logo);
    assert.deepEqual([row.description, row.unit_price, row.unit_type], ['Logo', price, 'hours']);
  }
});

test('copied rows carry no id, so saving them cannot name lines of the original', () => {
  const saved = { id: 7, sort_order: 0, total: '300.00', quantity: '2', ...design };
  const { items } = readLineItems([lineItemDraft(saved)]);
  assert.deepEqual(items, [{ description: 'Design', quantity: 2, unit_type: 'hours', unit_price: 150, sort_order: 0 }]);
});
