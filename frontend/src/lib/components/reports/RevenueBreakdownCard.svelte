<script>
  import Icon from '#lib/components/Icons.svelte';
  import { formatCurrency } from '#lib/stores.js';
  import { formatPeriod, getBarWidth, receivedAmount } from '#lib/reports/format.js';

  /**
   * @typedef {{ period: string, invoiced: string | number, paid?: string | number, received?: string | number }} Period
   * @typedef {Object} Props
   * @property {{ currency?: string, other_currencies?: string[], breakdown?: Period[] } | null} [revenueData]
   * @property {any} [year]
   * @property {string} [groupBy]
   * @property {any} changeYear
   * @property {any} changeGroupBy
   */

  /** @type {Props} */
  let {
    revenueData = null,
    year = new Date().getFullYear(),
    groupBy = 'month',
    changeYear,
    changeGroupBy
  } = $props();

  let breakdown = $derived(revenueData?.breakdown || []);
  let currency = $derived(revenueData?.currency || 'USD');
  // Both series share one scale: money received can exceed what was invoiced.
  let max = $derived(
    Math.max(0, ...breakdown.flatMap((period) => [Number(period.invoiced), Number(receivedAmount(period))]))
  );
</script>

<div class="card">
  <div class="card-header">
    <div>
      <h2 class="card-title">Invoiced and received{revenueData?.other_currencies?.length ? `, ${currency} only` : ''}</h2>
      <p class="card-subtitle">Invoices by issue date, money received by payment date</p>
    </div>
    <div class="card-controls">
      <div class="year-nav">
        <button class="btn btn-ghost btn-icon btn-sm" onclick={() => changeYear(-1)} aria-label="Previous year">
          <Icon name="chevronLeft" size="sm" />
        </button>
        <span class="year-label num">{year}</span>
        <button class="btn btn-ghost btn-icon btn-sm" onclick={() => changeYear(1)} aria-label="Next year" disabled={year >= new Date().getFullYear()}>
          <Icon name="chevronRight" size="sm" />
        </button>
      </div>

      <div class="group-tabs">
        <button class="tab" class:active={groupBy === 'month'} aria-pressed={groupBy === 'month'} onclick={() => changeGroupBy('month')}>Monthly</button>
        <button class="tab" class:active={groupBy === 'quarter'} aria-pressed={groupBy === 'quarter'} onclick={() => changeGroupBy('quarter')}>Quarterly</button>
      </div>
    </div>
  </div>

  {#if breakdown.length > 0}
    <div class="chart-legend">
      <span class="legend-item"><span class="legend-dot invoiced"></span>Invoiced</span>
      <span class="legend-item"><span class="legend-dot received"></span>Received</span>
    </div>

    <div class="breakdown-chart">
      {#each breakdown as period (period.period)}
        {@const received = receivedAmount(period)}
        <div class="chart-row">
          <span class="chart-label">{formatPeriod(period.period)}</span>
          <div class="chart-line">
            <div class="bar-track">
              <div class="bar invoiced" style="width: {getBarWidth(period.invoiced, max)}%"></div>
            </div>
            <span class="chart-value"><span class="sr-only">Invoiced </span>{formatCurrency(period.invoiced, currency)}</span>
          </div>
          <div class="chart-line">
            <div class="bar-track">
              <div class="bar received" style="width: {getBarWidth(received, max)}%"></div>
            </div>
            <span class="chart-value"><span class="sr-only">Received </span>{formatCurrency(received, currency)}</span>
          </div>
        </div>
      {/each}
    </div>
  {:else}
    <div class="empty-state">
      <div class="empty-state-icon">
        <Icon name="chart" size="xl" />
      </div>
      <div class="empty-state-title">Nothing invoiced in {year}</div>
      <div class="empty-state-description">Issued invoices show up here by month or quarter.</div>
    </div>
  {/if}
</div>

<style>
  .card-header {
    flex-wrap: wrap;
  }

  .card-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2) var(--space-4);
  }

  .year-nav {
    display: flex;
    align-items: center;
    gap: var(--space-1);
  }

  .year-label {
    font-weight: 600;
    min-width: 44px;
    text-align: center;
  }

  .group-tabs {
    display: flex;
    background: var(--color-bg-sunken);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-md);
    padding: 2px;
  }

  .tab {
    padding: var(--space-1) var(--space-3);
    font-size: var(--text-sm);
    font-weight: 500;
    background: none;
    border: none;
    border-radius: calc(var(--radius-md) - 3px);
    cursor: pointer;
    color: var(--color-text-secondary);
    transition: all var(--transition-fast);
  }

  .tab:hover {
    color: var(--color-text);
  }

  .tab.active {
    background: var(--color-bg-elevated);
    color: var(--color-text);
    box-shadow: var(--shadow-sm);
  }

  .breakdown-chart {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .chart-row {
    display: grid;
    grid-template-columns: 80px minmax(0, 1fr);
    column-gap: var(--space-3);
    align-items: center;
  }

  .chart-label {
    grid-row: span 2;
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--color-text-secondary);
  }

  .chart-line {
    grid-column: 2;
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(84px, auto);
    align-items: center;
    gap: var(--space-3);
  }

  .bar-track {
    height: 8px;
  }

  .bar {
    height: 100%;
    border-radius: 0 4px 4px 0;
    transition: width 0.3s ease;
  }

  .invoiced {
    background: var(--chart-invoiced);
  }

  .received {
    background: var(--chart-received);
  }

  .chart-value {
    font-size: var(--text-xs);
    line-height: 1.5;
    text-align: right;
    font-variant-numeric: tabular-nums;
    color: var(--color-text);
  }

  .chart-legend {
    display: flex;
    gap: var(--space-4);
    margin-bottom: var(--space-4);
  }

  .legend-item {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }

  .legend-dot {
    width: 10px;
    height: 10px;
    border-radius: 3px;
  }

  @media (max-width: 480px) {
    .chart-row {
      grid-template-columns: minmax(0, 1fr);
      row-gap: 2px;
    }

    .chart-label,
    .chart-line {
      grid-row: auto;
      grid-column: 1;
    }
  }
</style>
