<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';
  import { formatDate, formatCurrency } from '#lib/stores.js';
  import { getEffectiveStatus, isBulkEligible, isOverdue } from '#lib/invoices/list.js';

  let { invoices = [], selectedIds = new Set(), statusConfig = {}, ondelete, onmarkpaid, ontoggleselect } = $props();
</script>

<div class="invoice-cards">
  {#each invoices as invoice (invoice.id)}
    {@const effectiveStatus = getEffectiveStatus(invoice)}
    {@const overdue = isOverdue(invoice)}
    <div class="invoice-card" class:card-selected={selectedIds.has(invoice.id)}>
      <div class="card-checkbox">
        <input
          type="checkbox"
          checked={selectedIds.has(invoice.id)}
          onchange={() => ontoggleselect?.(invoice.id)}
          aria-label="Select invoice {invoice.invoice_number}"
        />
      </div>
      <a class="invoice-card-main" href="/invoices/{invoice.id}">
        <div class="invoice-card-header">
          <span class="invoice-card-number font-mono">#{invoice.invoice_number}</span>
          <span class="badge {statusConfig[effectiveStatus]?.class || 'badge-draft'}">
            {statusConfig[effectiveStatus]?.label || effectiveStatus}
          </span>
        </div>
        <div class="invoice-card-client">{invoice.client_business || invoice.client_name || '---'}</div>
        {#if invoice.line_items_count > 0}
          <div class="invoice-card-items" title={invoice.line_items_preview}>{invoice.line_items_preview}</div>
        {/if}
        <div class="invoice-card-footer">
          <span class="invoice-card-date" class:text-overdue={overdue}>
            {invoice.due_date ? `Due ${formatDate(invoice.due_date)}` : `Issued ${formatDate(invoice.issue_date)}`}
          </span>
          <span class="invoice-card-total num">{formatCurrency(invoice.total, invoice.currency_code)}</span>
        </div>
      </a>
      <div class="invoice-card-actions">
        {#if isBulkEligible('mark_paid', invoice)}
          <button class="btn btn-ghost btn-icon" onclick={() => onmarkpaid?.(invoice.id)} title="Mark as paid" aria-label="Mark invoice {invoice.invoice_number} as paid">
            <Icon name="check" size="sm" />
          </button>
        {/if}
        <button class="btn btn-ghost btn-icon" onclick={() => ondelete?.(invoice)} title="Delete" aria-label="Delete invoice {invoice.invoice_number}">
          <Icon name="trash" size="sm" />
        </button>
      </div>
    </div>
  {/each}
</div>

<style>
  .invoice-cards {
    display: none;
    grid-template-columns: repeat(auto-fill, minmax(min(320px, 100%), 1fr));
    gap: var(--space-3);
  }

  .invoice-card {
    display: grid;
    grid-template-columns: auto 1fr auto;
    gap: var(--space-3);
    align-items: flex-start;
    padding: var(--space-3) var(--space-4);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
  }

  .card-selected {
    border-color: var(--color-primary);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--color-primary) 20%, transparent);
  }

  .invoice-card-main {
    min-width: 0;
    color: var(--color-text);
  }

  .invoice-card-header,
  .invoice-card-footer {
    display: flex;
    justify-content: space-between;
    gap: var(--space-3);
    align-items: center;
  }

  .invoice-card-header {
    margin-bottom: var(--space-2);
  }

  .invoice-card-number,
  .invoice-card-total {
    font-weight: 600;
  }

  .invoice-card-client {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 500;
    margin-bottom: var(--space-1);
  }

  .invoice-card-items {
    color: var(--color-text-secondary);
    font-size: var(--text-sm);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    margin-bottom: var(--space-2);
  }

  .invoice-card-date {
    color: var(--color-text-secondary);
    font-size: var(--text-sm);
  }

  .invoice-card-actions {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .text-overdue {
    color: var(--color-danger);
    font-weight: 500;
  }

  .card-checkbox input {
    display: block;
    width: 18px;
    height: 18px;
    accent-color: var(--color-primary);
  }

  @media (max-width: 1180px) {
    .invoice-cards {
      display: grid;
    }
  }
</style>
