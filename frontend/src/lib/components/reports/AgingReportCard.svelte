<script>
  import { formatCurrency, formatDate } from '#lib/stores.js';

  
  /**
   * @typedef {Object} Props
   * @property {{ as_of?: string, by_currency?: Record<string, any>, invoices?: any[] } | null} [aging]
   */

  /** @type {Props} */
  let { aging = null } = $props();

  const BUCKET_LABELS = {
    current: 'Not yet due',
    '1_30': '1-30 days',
    '31_60': '31-60 days',
    '61_90': '61-90 days',
    over_90: 'Over 90 days'
  };

  const BUCKET_ORDER = ['current', '1_30', '31_60', '61_90', 'over_90'];

  let byCurrency = $derived(aging?.by_currency || {});
  let currencies = $derived(Object.keys(byCurrency));
  let overdueInvoices = $derived((aging?.invoices || []).filter((invoice) => invoice.days_overdue > 0));
</script>

<div class="card">
  <div class="card-header">
    <div>
      <h2 class="card-title">Accounts receivable</h2>
      <p class="card-subtitle">
        Outstanding balances by how far past due, as of {formatDate(aging?.as_of)}
      </p>
    </div>
  </div>

  {#if currencies.length === 0}
    <p class="empty">Nothing outstanding. Every issued invoice has been paid.</p>
  {:else}
    {#each currencies as currency (currency)}
      {@const data = byCurrency[currency]}
      <div class="currency-block">
        {#if currencies.length > 1}
          <h3 class="currency-heading">{currency}</h3>
        {/if}

        <div class="bucket-grid">
          {#each BUCKET_ORDER as bucket (bucket)}
            <div class="bucket" class:severe={bucket === 'over_90' && data.counts[bucket] > 0} class:zero={!data.counts[bucket]}>
              <span class="bucket-label">{BUCKET_LABELS[bucket]}</span>
              <span class="bucket-value">{formatCurrency(data.buckets[bucket], currency)}</span>
              <span class="bucket-count">
                {data.counts[bucket]} invoice{data.counts[bucket] === 1 ? '' : 's'}
              </span>
            </div>
          {/each}
        </div>

        <p class="currency-total">
          Total outstanding:
          <strong>{formatCurrency(data.total_outstanding, currency)}</strong>
          across {data.invoice_count} invoice{data.invoice_count === 1 ? '' : 's'}
        </p>
      </div>
    {/each}

    {#if overdueInvoices.length > 0}
      <div class="table-container">
        <table class="table">
          <thead>
            <tr>
              <th scope="col">Invoice</th>
              <th scope="col">Client</th>
              <th scope="col" class="due-col">Due</th>
              <th scope="col" class="text-right nowrap">Days late</th>
              <th scope="col" class="text-right nowrap">Balance</th>
            </tr>
          </thead>
          <tbody>
            {#each overdueInvoices as invoice (invoice.invoice_id)}
              <tr>
                <td>
                  <a class="cell-link font-mono" href="/invoices/{invoice.invoice_id}">#{invoice.invoice_number}</a>
                </td>
                <td>{invoice.client_name || 'No client'}</td>
                <td class="due-col nowrap text-secondary">{formatDate(invoice.due_date)}</td>
                <td class="text-right nowrap">{invoice.days_overdue}</td>
                <td class="text-right nowrap balance">
                  {formatCurrency(invoice.amount_due, invoice.currency_code)}
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/if}
  {/if}
</div>

<style>
  .empty {
    margin: 0;
    color: var(--color-text-secondary);
    font-size: var(--text-base);
  }

  .currency-block + .currency-block {
    margin-top: var(--space-6);
  }

  .currency-heading {
    margin: 0 0 var(--space-3);
    font-size: var(--text-md);
  }

  .bucket-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
    gap: var(--space-3);
  }

  .bucket {
    display: flex;
    flex-direction: column;
    gap: 0.125rem;
    min-width: 0;
    padding: var(--space-3);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-md);
  }

  .bucket.severe {
    border-color: var(--color-danger);
  }

  .bucket.zero .bucket-value {
    color: var(--color-text-tertiary);
    font-weight: 500;
  }

  .bucket-label {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }

  .bucket-value {
    font-size: 1rem;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    overflow-wrap: anywhere;
  }

  .bucket-count {
    font-size: var(--text-xs);
    color: var(--color-text-secondary);
  }

  .currency-total {
    margin: var(--space-3) 0 0;
    font-size: var(--text-base);
    color: var(--color-text-secondary);
  }

  .card > .table-container {
    margin-top: var(--space-6);
  }

  .balance {
    font-weight: 600;
  }

  @media (max-width: 640px) {
    .due-col {
      display: none;
    }
  }
</style>
