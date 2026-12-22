<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';
  import Pagination from '#lib/components/Pagination.svelte';
  import { formatDate, formatCurrency } from '#lib/stores.js';
  import { statusConfig, getEffectiveStatus, isOverdue } from '#lib/invoices/list.js';

  let {
    invoices = [],
    pagination = { page: 1, per_page: 25, total: 0, total_pages: 0 },
    clientId = '',
    loading = false,
    onopeninvoice,
    onpagechange
  } = $props();

  let pageStart = $derived((pagination.page - 1) * pagination.per_page + 1);
</script>

<div class="card">
  <div class="card-header">
    <h2 class="card-title">Invoices and quotes</h2>
  </div>

  {#if invoices.length > 0}
    <div class="table-container">
      <table class="table">
        <thead>
          <tr>
            <th>Number</th>
            <th class="issued-col">Issued</th>
            <th class="due-col">Due</th>
            <th>Status</th>
            <th class="text-right">Total</th>
          </tr>
        </thead>
        <tbody>
          {#each invoices as invoice (invoice.id)}
            {@const effectiveStatus = getEffectiveStatus(invoice)}
            <tr onclick={() => onopeninvoice?.(invoice.id)} class="clickable-row">
              <td>
                <a class="cell-link font-mono" href="/invoices/{invoice.id}" onclick={(event) => event.stopPropagation()}>
                  #{invoice.invoice_number}
                </a>
              </td>
              <td class="issued-col nowrap text-secondary">{formatDate(invoice.issue_date)}</td>
              <td class="due-col nowrap {isOverdue(invoice) ? 'text-danger' : 'text-secondary'}">
                {invoice.due_date ? formatDate(invoice.due_date) : '---'}
              </td>
              <td>
                <span class="badge {statusConfig[effectiveStatus]?.class || 'badge-draft'}">
                  {statusConfig[effectiveStatus]?.label || effectiveStatus}
                </span>
              </td>
              <td class="text-right nowrap invoice-total">{formatCurrency(invoice.total, invoice.currency_code)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>

    {#if pagination.total_pages > 1}
      <Pagination
        {pageStart}
        pageEnd={pageStart + invoices.length - 1}
        {pagination}
        {loading}
        noun="document"
        {onpagechange}
      />
    {/if}
  {:else}
    <div class="empty-state">
      <div class="empty-state-icon">
        <Icon name="invoice" size="lg" />
      </div>
      <div class="empty-state-title">No invoices yet</div>
      <a class="btn btn-primary btn-sm" href="/invoices/new?client={clientId}">
        <Icon name="plus" size="sm" />
        Create Invoice
      </a>
    </div>
  {/if}
</div>

<style>
  .card-header {
    margin-bottom: 0;
    border-bottom: 0;
  }

  .invoice-total {
    font-weight: 600;
  }

  .card :global(.pagination-bar) {
    margin-top: var(--space-4);
  }

  @media (max-width: 640px) {
    .due-col {
      display: none;
    }
  }

  @media (max-width: 480px) {
    .issued-col {
      display: none;
    }
  }
</style>
