<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';
  import { formatCurrency, formatDate } from '#lib/stores.js';
  import { statusConfig, getEffectiveStatus } from '#lib/invoices/list.js';

  let { recentInvoices = [], onopen } = $props();
</script>

<section class="card">
  <div class="card-header">
    <h2 class="card-title">Recent Invoices</h2>
    {#if recentInvoices.length > 0}
      <a href="/invoices" class="section-link">
        View all
        <Icon name="arrowRight" size="sm" />
      </a>
    {/if}
  </div>

  {#if recentInvoices.length > 0}
    <ul class="recent-list">
      {#each recentInvoices as invoice (invoice.id)}
        {@const effectiveStatus = getEffectiveStatus(invoice)}
        <li>
          <a class="recent-item" href="/invoices/{invoice.id}">
            <span class="recent-client">{invoice.client_business || invoice.client_name || '---'}</span>
            <span class="amount num">{formatCurrency(invoice.total, invoice.currency_code)}</span>
            <span class="recent-meta num">#{invoice.invoice_number} &middot; {formatDate(invoice.issue_date)}</span>
            <span class="badge {statusConfig[effectiveStatus]?.class || 'badge-draft'}">
              {statusConfig[effectiveStatus]?.label || effectiveStatus}
            </span>
          </a>
        </li>
      {/each}
    </ul>

    <div class="table-container table-view">
      <table class="table">
        <thead>
          <tr>
            <th>Invoice</th>
            <th>Client</th>
            <th>Date</th>
            <th>Status</th>
            <th class="text-right">Total</th>
          </tr>
        </thead>
        <tbody>
          {#each recentInvoices as invoice (invoice.id)}
            {@const effectiveStatus = getEffectiveStatus(invoice)}
            <tr onclick={() => onopen?.(invoice.id)} class="clickable-row">
              <td>
                <a class="cell-link font-mono" href="/invoices/{invoice.id}" onclick={(event) => event.stopPropagation()}>
                  #{invoice.invoice_number}
                </a>
              </td>
              <td class="client-cell">{invoice.client_business || invoice.client_name || '---'}</td>
              <td class="text-secondary nowrap">{formatDate(invoice.issue_date)}</td>
              <td>
                <span class="badge {statusConfig[effectiveStatus]?.class || 'badge-draft'}">
                  {statusConfig[effectiveStatus]?.label || effectiveStatus}
                </span>
              </td>
              <td class="text-right nowrap amount">{formatCurrency(invoice.total, invoice.currency_code)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {:else}
    <div class="empty-state">
      <div class="empty-state-icon">
        <Icon name="invoice" size="xl" />
      </div>
      <div class="empty-state-title">No invoices yet</div>
      <div class="empty-state-description">
        Create your first invoice to get started tracking your income.
      </div>
      <a class="btn btn-primary mt-6" href="/invoices/new">
        <Icon name="plus" size="sm" />
        Create Invoice
      </a>
    </div>
  {/if}
</section>

<style>
  .card-header {
    margin-bottom: 0;
    border-bottom: 0;
  }

  .section-link {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-base);
    font-weight: 500;
  }

  .amount {
    font-weight: 600;
  }

  .client-cell {
    font-weight: 500;
  }

  .recent-list {
    display: none;
    list-style: none;
    margin: 0 calc(var(--card-padding) * -1) calc(var(--card-padding) * -1);
  }

  .recent-item {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--space-1) var(--space-3);
    padding: var(--space-3) var(--card-padding);
    border-top: 1px solid var(--color-border-light);
    color: var(--color-text);
  }

  .recent-item:hover {
    background: var(--color-bg-hover);
    color: var(--color-text);
  }

  .recent-item .amount,
  .recent-item .badge {
    justify-self: end;
  }

  .recent-client {
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .recent-meta {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }

  @media (max-width: 900px) {
    .table-view {
      display: none;
    }

    .recent-list {
      display: block;
    }
  }
</style>
