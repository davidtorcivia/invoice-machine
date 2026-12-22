<script>
  import Icon from '#lib/components/Icons.svelte';
  import { getNormalizedStatus, statusConfig } from '#lib/invoices/list.js';
  import { formatCurrency, formatDate } from '#lib/stores.js';

  /**
   * @typedef {Object} Props
   * @property {(detail?: any) => void} [onconvert]
   * @property {(detail?: any) => void} [ondelete]
   * @property {(status: string) => void} [onstatuschange] a button was pressed
   * @property {(status: string) => void} [onstatuspick] an option was picked in the select
   * @property {import('#lib/types.js').Invoice} invoice
   * @property {boolean} [isQuote]
   * @property {boolean} [busy] a status change is being saved
   */

  /** @type {Props} */
  let { invoice, isQuote = false, busy = false, onconvert, ondelete, onstatuschange, onstatuspick } = $props();

  let statusOptions = $derived(isQuote
    ? [
        { value: 'draft', label: 'Draft' },
        { value: 'sent', label: 'Sent' },
        { value: 'cancelled', label: 'Cancelled' }
      ]
    : [
        { value: 'draft', label: 'Draft' },
        { value: 'sent', label: 'Sent' },
        { value: 'paid', label: 'Paid' },
        { value: 'overdue', label: 'Overdue' },
        { value: 'cancelled', label: 'Cancelled' }
      ]);

  /**
   * @param {Event} event
   * @returns {HTMLSelectElement}
   */
  function getSelectTarget(event) {
    return /** @type {HTMLSelectElement} */ (event.currentTarget);
  }

  let currentStatus = $derived(getNormalizedStatus({
    status: invoice.status,
    document_type: isQuote ? 'quote' : 'invoice'
  }));

  // What is still owed leads while something is; otherwise the total does.
  let showBalance = $derived(!isQuote && ['draft', 'sent', 'overdue'].includes(currentStatus));

  /** @type {HTMLSelectElement | undefined} */
  let select = $state();
  let wasBusy = false;
  $effect(() => {
    // Saving disables the control that was used, and it may be gone afterwards, so a
    // keyboard user would be sent back to the top of the page.
    if (wasBusy && !busy && document.activeElement === document.body) select?.focus();
    wasBusy = busy;
  });
</script>

<div class="status-banner">
  <div class="amount">
    <span class="amount-label">{showBalance ? 'Balance due' : 'Total'}</span>
    <span class="amount-value">
      {formatCurrency(showBalance ? invoice.amount_due : invoice.total, invoice.currency_code)}
    </span>
    <span class="amount-note">
      {#if showBalance}
        {#if invoice.is_partially_paid}of {formatCurrency(invoice.total, invoice.currency_code)},{/if}
        {#if invoice.due_date}
          <span class:past-due={invoice.is_overdue}>
            {invoice.is_overdue ? 'was due' : 'due'} {formatDate(invoice.due_date)}
          </span>
        {/if}
      {:else if currentStatus === 'paid'}
        Paid in full
      {/if}
    </span>
  </div>

  <div class="status-info">
    <label class="status-label" for="invoice-status">Status</label>
    <div class="status-select-wrapper">
      <select
        id="invoice-status"
        bind:this={select}
        disabled={busy}
        class="status-select {statusConfig[currentStatus]?.class || 'badge-draft'}"
        value={currentStatus}
        onchange={(event) => {
          // Show the saved status until the parent reloads it, so a failed change leaves no stale pick.
          const target = getSelectTarget(event);
          const next = target.value;
          target.value = currentStatus;
          onstatuspick?.(next);
        }}
      >
        {#each statusOptions as option}
          <option value={option.value}>{option.label}</option>
        {/each}
      </select>
    </div>
  </div>

  <div class="status-actions">
    {#if currentStatus === 'draft'}
      <button class="btn btn-secondary btn-sm" disabled={busy} onclick={() => onstatuschange?.('sent')}>
        <Icon name="send" size="sm" />
        Mark as Sent
      </button>
    {/if}
    {#if !isQuote && (currentStatus === 'sent' || currentStatus === 'overdue')}
      <button class="btn btn-primary btn-sm" disabled={busy} onclick={() => onstatuschange?.('paid')}>
        <Icon name="check" size="sm" />
        Mark as Paid
      </button>
    {/if}
    {#if !isQuote && currentStatus === 'paid'}
      <button class="btn btn-secondary btn-sm" disabled={busy} onclick={() => onstatuschange?.('sent')}>
        <Icon name="refresh" size="sm" />
        Revert to Sent
      </button>
    {/if}
    {#if isQuote && !invoice.converted_to_invoice_id}
      <button class="btn btn-primary btn-sm" disabled={busy} onclick={() => onconvert?.()}>
        <Icon name="check" size="sm" />
        Convert to Invoice
      </button>
    {/if}
    {#if currentStatus === 'sent' || (!isQuote && currentStatus === 'paid') || currentStatus === 'cancelled'}
      <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => onstatuschange?.('draft')}>
        <Icon name="pencil" size="sm" />
        Back to Draft
      </button>
    {/if}
    {#if isQuote && currentStatus !== 'cancelled'}
      <button class="btn btn-secondary btn-sm" disabled={busy} onclick={() => onstatuschange?.('cancelled')}>
        <Icon name="x" size="sm" />
        Cancel Quote
      </button>
    {/if}
    <button class="btn btn-ghost btn-sm text-danger" disabled={busy} onclick={() => ondelete?.()}>
      <Icon name="trash" size="sm" />
      Delete
    </button>
  </div>
</div>

<style>
  .status-banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: var(--space-5) var(--space-6);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
    flex-wrap: wrap;
    gap: var(--space-4);
  }

  .amount {
    display: flex;
    flex-direction: column;
    margin-right: var(--space-4);
  }

  .amount-label,
  .amount-note {
    font-size: 0.8125rem;
    color: var(--color-text-secondary);
  }

  .amount-value {
    font-size: 1.5rem;
    font-weight: 700;
    line-height: 1.3;
    color: var(--color-text);
    font-variant-numeric: tabular-nums;
  }

  .past-due {
    color: var(--color-danger);
    font-weight: 500;
  }

  .status-info {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }

  .status-label {
    font-size: 0.875rem;
    color: var(--color-text-secondary);
  }

  .status-select-wrapper {
    position: relative;
  }

  .status-select {
    appearance: none;
    padding: var(--space-2) var(--space-6) var(--space-2) var(--space-4);
    font-size: 0.875rem;
    font-weight: 500;
    border-radius: var(--radius-full);
    border: none;
    cursor: pointer;
    text-transform: capitalize;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E");
    background-repeat: no-repeat;
    background-position: right 10px center;
  }

  .status-select.badge-draft {
    background-color: var(--color-bg-sunken);
    color: var(--color-text-secondary);
  }

  .status-select.badge-sent {
    background-color: var(--color-info-light);
    color: var(--color-info);
  }

  .status-select.badge-paid {
    background-color: var(--color-success-light);
    color: var(--color-success);
  }

  .status-select.badge-overdue {
    background-color: var(--color-danger-light);
    color: var(--color-danger);
  }

  .status-select.badge-cancelled {
    background-color: var(--color-bg-sunken);
    color: var(--color-text-tertiary);
  }

  .status-select:focus {
    outline: none;
    box-shadow: 0 0 0 2px var(--color-border-focus);
  }

  .status-actions {
    display: flex;
    gap: var(--space-2);
    flex-wrap: wrap;
  }

  @media (max-width: 768px) {
    .status-banner {
      flex-direction: column;
      align-items: stretch;
    }

    .status-actions {
      justify-content: flex-start;
    }
  }

  @media (max-width: 480px) {
    .status-banner {
      padding: var(--space-4);
    }

    .status-actions .btn {
      flex: 1 1 40%;
      justify-content: center;
    }
  }
</style>
