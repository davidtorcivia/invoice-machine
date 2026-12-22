<script lang="ts">
  import StatCard from '#lib/components/StatCard.svelte';
  import { formatCurrency, otherCurrencyLines } from '#lib/stores.js';

  interface Props {
    /** One entry of GET /api/analytics/clients, or null when it failed to load. */
    stats?: any;
  }

  let { stats = null }: Props = $props();

  let currency = $derived(stats?.currency || 'USD');
  let headline = $derived(stats?.by_currency?.[currency]);

  function money(key) {
    if (!stats) return '---';
    return formatCurrency(headline?.[key] ?? 0, currency);
  }

  function others(key) {
    return otherCurrencyLines(stats?.by_currency, currency, (totals) => totals[key]);
  }
</script>

<div class="stat-grid">
  <StatCard label="Billed" value={money('invoiced')} extra={others('invoiced')} />
  <StatCard label="Paid" value={money('paid')} extra={others('paid')} />
  <StatCard label="Outstanding" value={money('outstanding')} extra={others('outstanding')} />
  <StatCard label="Invoices" value={stats ? stats.invoice_count : '---'} />
</div>
