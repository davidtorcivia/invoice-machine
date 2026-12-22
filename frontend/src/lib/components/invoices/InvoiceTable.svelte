<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';
  import { formatDate, formatCurrency } from '#lib/stores.js';
  import { getEffectiveStatus, isBulkEligible, isOverdue } from '#lib/invoices/list.js';

  interface Props {
    ondelete?: (detail?: any) => void;
    onmarkpaid?: (detail?: any) => void;
    onnavigate?: (detail?: any) => void;
    onsort?: (detail?: any) => void;
    ontoggleselect?: (detail?: any) => void;
    ontoggleselectall?: (detail?: any) => void;
    invoices?: any;
    selectedIds?: any;
    allSelected?: boolean;
    sortBy?: string;
    sortDir?: string;
    statusConfig?: any;
  }

  let {
    invoices = [],
    selectedIds = new Set(),
    allSelected = false,
    sortBy = 'issue_date',
    sortDir = 'desc',
    statusConfig = {}, ondelete, onmarkpaid, onnavigate, onsort, ontoggleselect, ontoggleselectall }: Props = $props();

  const COLUMNS = [
    { field: 'invoice_number', label: 'Invoice' },
    { field: 'client', label: 'Client' },
    { field: '', label: 'Line items', class: 'items-col' },
    { field: 'issue_date', label: 'Issued' },
    { field: 'due_date', label: 'Due' },
    { field: 'status', label: 'Status' },
    { field: 'total', label: 'Total', class: 'text-right' }
  ];
</script>

<div class="table-container table-view">
  <table class="table">
    <thead>
      <tr>
        <th class="checkbox-col">
          <input type="checkbox" checked={allSelected} onchange={() => ontoggleselectall?.()} aria-label="Select all invoices" />
        </th>
        {#each COLUMNS as column (column.field || column.label)}
          <th
            class={column.class}
            aria-sort={column.field && sortBy === column.field ? (sortDir === 'asc' ? 'ascending' : 'descending') : undefined}
          >
            {#if column.field}
              <button class="sortable-header" class:active={sortBy === column.field} onclick={() => onsort?.(column.field)}>
                {column.label}
                {#if sortBy === column.field}
                  <Icon name={sortDir === 'asc' ? 'chevronUp' : 'chevronDown'} size="xs" />
                {/if}
              </button>
            {:else}
              {column.label}
            {/if}
          </th>
        {/each}
        <th class="actions-col"><span class="sr-only">Actions</span></th>
      </tr>
    </thead>
    <tbody>
      {#each invoices as invoice (invoice.id)}
        {@const effectiveStatus = getEffectiveStatus(invoice)}
        {@const client = invoice.client_business || invoice.client_name || '---'}
        <tr
          onclick={() => onnavigate?.(invoice.id)}
          class="clickable-row"
          class:row-selected={selectedIds.has(invoice.id)}
        >
          <td class="checkbox-col" onclick={(event) => event.stopPropagation()}>
            <input
              type="checkbox"
              checked={selectedIds.has(invoice.id)}
              onchange={() => ontoggleselect?.(invoice.id)}
              aria-label="Select invoice {invoice.invoice_number}"
            />
          </td>
          <td>
            <a class="cell-link font-mono" href="/invoices/{invoice.id}" onclick={(event) => event.stopPropagation()}>
              #{invoice.invoice_number}
            </a>
          </td>
          <td class="client-col" title={client}>{client}</td>
          <td class="items-col" title={invoice.line_items_preview}>
            {invoice.line_items_count > 0 ? invoice.line_items_preview : '---'}
          </td>
          <td class="text-secondary nowrap">{formatDate(invoice.issue_date)}</td>
          <td class="nowrap {isOverdue(invoice) ? 'text-overdue' : 'text-secondary'}">
            {invoice.due_date ? formatDate(invoice.due_date) : '---'}
          </td>
          <td>
            <span class="badge {statusConfig[effectiveStatus]?.class || 'badge-draft'}">
              {statusConfig[effectiveStatus]?.label || effectiveStatus}
            </span>
          </td>
          <td class="text-right nowrap invoice-total">{formatCurrency(invoice.total, invoice.currency_code)}</td>
          <td class="actions-col">
            <div class="action-buttons">
              {#if isBulkEligible('mark_paid', invoice)}
                <button class="btn btn-ghost btn-icon btn-sm" onclick={(event) => { event.stopPropagation(); onmarkpaid?.(invoice.id); }} title="Mark as paid" aria-label="Mark invoice {invoice.invoice_number} as paid">
                  <Icon name="check" size="sm" />
                </button>
              {/if}
              <a class="btn btn-ghost btn-icon btn-sm duplicate-link" href="/invoices/new?from={invoice.id}" onclick={(event) => event.stopPropagation()} title="Duplicate" aria-label="Duplicate {invoice.document_type === 'quote' ? 'quote' : 'invoice'} {invoice.invoice_number}">
                <Icon name="copy" size="sm" />
              </a>
              <button class="btn btn-ghost btn-icon btn-sm" onclick={(event) => { event.stopPropagation(); ondelete?.(invoice); }} title="Delete" aria-label="Delete invoice {invoice.invoice_number}">
                <Icon name="trash" size="sm" />
              </button>
            </div>
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>

<style>
  .table-view {
    background: var(--color-bg-elevated);
  }

  .checkbox-col {
    width: 1%;
  }

  .checkbox-col input {
    display: block;
    width: 16px;
    height: 16px;
    accent-color: var(--color-primary);
    cursor: pointer;
  }

  .sortable-header {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    background: none;
    border: none;
    padding: 0;
    color: var(--color-text-secondary);
    cursor: pointer;
    transition: color var(--transition-fast);
  }

  .sortable-header:hover {
    color: var(--color-text);
  }

  .sortable-header.active {
    color: var(--color-primary);
  }

  .row-selected,
  .table tbody .row-selected:hover {
    background: color-mix(in srgb, var(--color-primary-light) 45%, var(--color-bg-elevated));
  }

  .text-overdue {
    color: var(--color-danger);
    font-weight: 500;
  }

  .client-col {
    max-width: 200px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 500;
  }

  /* Takes whatever width is left over and truncates, so it never pushes the
     total or the actions off screen. */
  td.items-col {
    width: 100%;
    max-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--color-text-secondary);
    font-size: var(--text-sm);
  }

  .invoice-total {
    font-weight: 600;
  }

  .actions-col {
    width: 1%;
  }

  .action-buttons {
    display: flex;
    gap: var(--space-1);
    justify-content: flex-end;
  }

  @media (max-width: 1365px) {
    .items-col {
      display: none;
    }

    /* No column left to give up the width; the invoice page has the same action. */
    .duplicate-link {
      display: none;
    }
  }

  /* InvoiceCards takes over: with the sidebar open the columns no longer fit. */
  @media (max-width: 1100px) {
    .table-view {
      display: none;
    }
  }
</style>
