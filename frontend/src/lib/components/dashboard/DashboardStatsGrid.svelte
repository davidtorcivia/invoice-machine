<script lang="ts">
  import StatCard from '#lib/components/StatCard.svelte';
  import { formatCurrency, otherCurrencyLines } from '#lib/stores.js';

  interface Props {
    /** GET /api/analytics/dashboard */
    summary?: any;
  }

  let { summary = {} }: Props = $props();

  let currency = $derived(summary.currency || 'USD');
</script>

<div class="stat-grid">
  <StatCard
    label="Outstanding"
    value={formatCurrency(summary.total_outstanding, currency)}
    extra={otherCurrencyLines(summary.by_currency, currency, (totals) => totals.outstanding)}
    icon="clock"
    tone="warning"
  />
  <StatCard
    label="Overdue"
    value={formatCurrency(summary.total_overdue, currency)}
    extra={otherCurrencyLines(summary.by_currency, currency, (totals) => totals.overdue)}
    icon="warning"
    tone="danger"
  />
  <StatCard
    label="Received this month"
    value={formatCurrency(summary.paid_this_month, currency)}
    extra={otherCurrencyLines(summary.by_currency, currency, (totals) => totals.paid_this_month)}
    icon="check"
    tone="success"
  />
  <StatCard label="Draft invoices" value={summary.draft_count || 0} icon="pencil" tone="info" />
</div>
