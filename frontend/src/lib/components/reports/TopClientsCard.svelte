<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';
  import { formatCurrency, otherCurrencyLines } from '#lib/stores.js';
  import { getBarWidth } from '#lib/reports/format.js';

  let { clientData = [] } = $props();

  let paying = $derived(clientData.filter((client) => client.invoice_count > 0));

  // A bar only compares with clients paying in the same currency.
  let maxPaid = $derived(
    paying.reduce((max, client) => {
      max[client.currency] = Math.max(max[client.currency] || 0, Number(client.total_paid));
      return max;
    }, {} as Record<string, number>)
  );
</script>

<div class="card">
  <div class="card-header">
    <div>
      <h2 class="card-title">Top clients</h2>
      <p class="card-subtitle">By amount paid, all time</p>
    </div>
  </div>

  {#if paying.length > 0}
    <ol class="clients-list">
      {#each paying as client, index (client.client_id)}
        <li class="client-row">
          <span class="client-rank num">{index + 1}</span>
          <div class="client-info">
            <a class="client-name" href="/clients/{client.client_id}">{client.name}</a>
            <span class="client-stats">
              {client.invoice_count} invoice{client.invoice_count !== 1 ? 's' : ''}
              {#if client.first_invoice}
                &middot; since {String(client.first_invoice).slice(0, 4)}
              {/if}
            </span>
          </div>
          <div class="revenue-track">
            <div class="revenue-bar" style="width: {getBarWidth(client.total_paid, maxPaid[client.currency])}%"></div>
          </div>
          <div class="revenue-value num">
            {formatCurrency(client.total_paid, client.currency)}
            {#each otherCurrencyLines(client.by_currency, client.currency, (totals) => totals.paid) as line}
              <span class="revenue-extra">{line}</span>
            {/each}
          </div>
        </li>
      {/each}
    </ol>
  {:else}
    <div class="empty-state">
      <div class="empty-state-icon">
        <Icon name="users" size="xl" />
      </div>
      <div class="empty-state-title">No billed clients yet</div>
      <div class="empty-state-description">Clients appear here once they have an invoice.</div>
    </div>
  {/if}
</div>

<style>
  .clients-list {
    list-style: none;
  }

  .client-row {
    display: grid;
    grid-template-columns: 24px minmax(0, 1fr) minmax(0, 1fr) minmax(110px, auto);
    gap: var(--space-3);
    align-items: center;
    padding: var(--space-3) 0;
    border-bottom: 1px solid var(--color-border-light);
  }

  .client-row:first-child {
    padding-top: 0;
  }

  .client-row:last-child {
    padding-bottom: 0;
    border-bottom: none;
  }

  .client-rank {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }

  .client-info {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }

  .client-name {
    font-weight: 500;
    color: var(--color-text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .client-name:hover {
    text-decoration: underline;
  }

  .client-stats,
  .revenue-extra {
    font-size: var(--text-xs);
    font-weight: 400;
    color: var(--color-text-secondary);
  }

  .revenue-track {
    height: 8px;
  }

  .revenue-bar {
    height: 100%;
    background: var(--chart-received);
    border-radius: 0 4px 4px 0;
    transition: width 0.3s ease;
  }

  .revenue-value {
    display: flex;
    flex-direction: column;
    text-align: right;
    font-size: var(--text-base);
    font-weight: 600;
  }

  @media (max-width: 768px) {
    .client-row {
      grid-template-columns: 20px minmax(0, 1fr) auto;
    }

    .revenue-track {
      grid-column: 2 / -1;
      grid-row: 2;
    }
  }
</style>
