<script lang="ts">
  import StatCard from '#lib/components/StatCard.svelte';
  import { formatCurrency, otherCurrencyLines } from '#lib/stores.js';
  import { receivedAmount } from '#lib/reports/format.js';

  interface Props {
    /** GET /api/analytics/revenue */
    revenueData?: any;
    year: number;
  }

  let { revenueData = null, year }: Props = $props();

  // Outstanding and overdue are balances as of today, whatever year is shown.
  let cards = $derived([
    { label: `Invoiced ${year}`, icon: 'invoice', tone: 'info' as const, pick: (totals) => totals.invoiced },
    { label: `Received ${year}`, icon: 'check', tone: 'success' as const, pick: receivedAmount },
    { label: 'Outstanding', icon: 'clock', tone: 'warning' as const, pick: (totals) => totals.outstanding },
    { label: 'Overdue', icon: 'warning', tone: 'danger' as const, pick: (totals) => totals.overdue }
  ]);

  let currency = $derived(revenueData?.currency || 'USD');
</script>

<div class="stat-grid">
  {#each cards as card (card.label)}
    <StatCard
      label={card.label}
      icon={card.icon}
      tone={card.tone}
      value={formatCurrency(card.pick(revenueData?.totals || {}), currency)}
      extra={otherCurrencyLines(revenueData?.by_currency, currency, card.pick)}
    />
  {/each}
</div>
