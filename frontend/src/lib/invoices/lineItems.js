/**
 * @typedef {{
 *   id?: number | string,
 *   description: string,
 *   quantity: number | string | null,
 *   unit_price: number | string | null,
 *   unit_type: string
 * }} LineItemDraft
 * @typedef {{ index: number, field: 'desc' | 'qty' | 'price', message: string }} LineItemError
 */

/** @returns {LineItemDraft} */
export function createLineItem() {
  return { description: '', quantity: 1, unit_price: '', unit_type: 'qty' };
}

/** An emptied number input binds null. @param {unknown} value */
const isBlank = (value) => value == null || String(value).trim() === '';

/**
 * Turn the form's rows into request items, or report the first row to fix.
 *
 * Only a completely empty row is skipped. Dropping a row that is half filled in
 * would bill the client for less than the form shows.
 *
 * @param {LineItemDraft[]} drafts
 * @returns {{ items: Array<Record<string, unknown>>, error: LineItemError | null }}
 */
export function readLineItems(drafts) {
  /** @type {Array<Record<string, unknown>>} */
  const items = [];
  /** @param {number} index @param {LineItemError['field']} field @param {string} message */
  const fail = (index, field, message) => ({ items: [], error: { index, field, message } });

  for (const [index, draft] of drafts.entries()) {
    const line = `Line ${index + 1}`;
    const noDescription = isBlank(draft.description);
    // Zero is a valid price, so test for blank rather than falsy.
    const noPrice = isBlank(draft.unit_price);
    if (noDescription && noPrice) {
      // The only row cannot be removed, so the message below fits it better.
      if (!draft.id || drafts.length === 1) continue;
      return fail(index, 'desc', `${line} is empty. Fill it in, or use its remove button to delete it.`);
    }
    if (noDescription) return fail(index, 'desc', `${line} needs a description`);
    if (noPrice) return fail(index, 'price', `${line} needs a price`);
    if (!(Number(draft.quantity) > 0)) {
      return fail(index, 'qty', `${line} needs ${draft.unit_type === 'hours' ? 'hours' : 'a quantity'} above zero`);
    }
    items.push({
      ...(draft.id ? { id: draft.id } : {}),
      description: draft.description,
      quantity: Number(draft.quantity),
      unit_type: draft.unit_type || 'qty',
      unit_price: Number(draft.unit_price),
      sort_order: index
    });
  }
  if (items.length === 0) {
    return fail(0, 'desc', 'Add at least one line item with a description and a price');
  }
  return { items, error: null };
}

/** @param {LineItemError} error */
export function focusLineItem(error) {
  document.getElementById(`item-${error.field}-${error.index}`)?.focus();
}
