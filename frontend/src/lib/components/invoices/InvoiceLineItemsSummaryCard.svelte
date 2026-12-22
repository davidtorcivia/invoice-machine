<script lang="ts">
  import { formatCurrency } from '#lib/stores.js';

  let { invoice = {}, items = [] } = $props();

  // As on the PDF: "Hours" only when every line is, and a unit beside the hours when
  // the document mixes both.
  let allHours = $derived(items.every((item) => item.unit_type === 'hours'));
  let mixedUnits = $derived(!allHours && items.some((item) => item.unit_type === 'hours'));
  const quantity = (item) =>
    mixedUnits && item.unit_type === 'hours'
      ? `${item.quantity} ${Number(item.quantity) === 1 ? 'hr' : 'hrs'}`
      : item.quantity;
</script>

<div class="card">
  <div class="card-header">
    <h3 class="card-title">Line Items</h3>
  </div>

  {#if items.length > 0}
    <div class="items-table-wrapper">
      <table class="items-table">
        <thead>
          <tr>
            <th class="col-desc">Description</th>
            <th class="col-price text-right">Price</th>
            <th class="col-qty text-center">{allHours ? 'Hours' : 'Qty'}</th>
            <th class="col-total text-right">Total</th>
          </tr>
        </thead>
        <tbody>
          {#each items as item}
            <tr>
              <td class="col-desc">
                {item.description}
                <span class="item-breakdown">{quantity(item)} &times; {formatCurrency(item.unit_price, invoice.currency_code)}</span>
              </td>
              <td class="col-price text-right text-secondary">{formatCurrency(item.unit_price, invoice.currency_code)}</td>
              <td class="col-qty text-center text-secondary nowrap">{quantity(item)}</td>
              <td class="col-total text-right font-medium">{formatCurrency(item.total, invoice.currency_code)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>

    <div class="totals">
      <div class="total-row">
        <span class="total-label">Subtotal</span>
        <span class="total-value">{formatCurrency(invoice.subtotal, invoice.currency_code)}</span>
      </div>
      {#if invoice.tax_enabled && parseFloat(invoice.tax_amount) > 0}
        <div class="total-row tax-row">
          <span class="total-label">{invoice.tax_name || 'Tax'} ({Number(invoice.tax_rate)}%)</span>
          <span class="total-value">{formatCurrency(invoice.tax_amount, invoice.currency_code)}</span>
        </div>
      {/if}
      <div class="total-row total-final">
        <span class="total-label">Total</span>
        <span class="total-value total-amount">{formatCurrency(invoice.total, invoice.currency_code)}</span>
      </div>
    </div>
  {:else}
    <p class="text-secondary">No line items.</p>
  {/if}
</div>

<style>
  .items-table-wrapper {
    margin: 0 calc(var(--card-padding) * -1);
    overflow-x: auto;
  }

  .items-table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-md);
    font-variant-numeric: tabular-nums;
  }

  .items-table th {
    text-align: left;
    white-space: nowrap;
    padding: var(--space-3) var(--card-padding);
    font-size: var(--text-xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--color-text-secondary);
    background: var(--color-bg-sunken);
    border-top: 1px solid var(--color-border-light);
    border-bottom: 1px solid var(--color-border-light);
  }

  .items-table td {
    padding: var(--space-3) var(--card-padding);
    border-bottom: 1px solid var(--color-border-light);
  }

  .items-table tr:last-child td {
    border-bottom: none;
  }

  .items-table th.text-right { text-align: right; }
  .items-table th.text-center { text-align: center; }

  .col-desc { width: auto; overflow-wrap: anywhere; }
  .item-breakdown {
    display: none;
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }

  .col-price { width: 120px; }
  .col-qty { width: 80px; }
  .col-total { width: 120px; }

  .totals {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: var(--space-2);
    padding-top: var(--space-4);
  }

  .total-row {
    display: flex;
    gap: var(--space-8);
    min-width: 200px;
    justify-content: space-between;
  }

  .total-label {
    color: var(--color-text-secondary);
  }

  .tax-row .total-label {
    color: var(--color-text-tertiary);
  }

  .tax-row .total-value {
    color: var(--color-text-secondary);
  }

  .total-value {
    font-weight: 500;
    font-variant-numeric: tabular-nums;
  }

  .total-final {
    padding-top: var(--space-3);
    border-top: 2px solid var(--color-border);
  }

  .total-amount {
    font-size: 1.25rem;
    font-weight: 700;
    color: var(--color-primary);
  }

  @media (max-width: 480px) {
    .col-price,
    .col-qty {
      display: none;
    }

    .item-breakdown {
      display: block;
    }

    .total-row {
      min-width: auto;
    }
  }
</style>
