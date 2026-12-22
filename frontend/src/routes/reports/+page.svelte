<script>
  import { onMount } from 'svelte';
  import { analyticsApi, exportApi, paymentsApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import LoadError from '#lib/components/LoadError.svelte';
  import AgingReportCard from '#lib/components/reports/AgingReportCard.svelte';
  import ConsolidatedCard from '#lib/components/reports/ConsolidatedCard.svelte';
  import ReportSummaryGrid from '#lib/components/reports/ReportSummaryGrid.svelte';
  import RevenueBreakdownCard from '#lib/components/reports/RevenueBreakdownCard.svelte';
  import TopClientsCard from '#lib/components/reports/TopClientsCard.svelte';

  const EXPORT_KINDS = [
    { kind: 'invoices', label: 'Invoices' },
    { kind: 'line_items', label: 'Line items' },
    { kind: 'payments', label: 'Payments' },
    { kind: 'clients', label: 'Clients' }
  ];

  let loading = $state(true);
  let loadError = $state(false);
  let loadSeq = 0;
  let revenueData = $state(/** @type {any} */ (null));
  let clientData = $state([]);
  let agingData = $state(/** @type {any} */ (null));
  let consolidatedData = $state(/** @type {any} */ (null));
  let groupBy = $state('month');
  let year = $state(new Date().getFullYear());

  let fromDate = $derived(`${year}-01-01`);
  let toDate = $derived(`${year}-12-31`);

  onMount(async () => {
    await loadData();
  });

  async function loadData() {
    // Only the newest request may touch the page, or a slow earlier year would
    // show its figures under this year's labels.
    const seq = ++loadSeq;
    loading = true;
    loadError = false;
    try {
      const [revenue, clients, aging, consolidated] = await Promise.all([
        analyticsApi.getRevenue({ from_date: fromDate, to_date: toDate, group_by: groupBy }),
        analyticsApi.getClientLifetimeValues({ limit: 10 }),
        paymentsApi.aging(),
        analyticsApi.getConsolidated({ from_date: fromDate, to_date: toDate })
      ]);
      if (seq !== loadSeq) return;
      revenueData = revenue;
      clientData = clients;
      agingData = aging;
      // Only worth showing once more than one currency is actually in play.
      consolidatedData =
        (consolidated?.coverage?.total_invoices || 0) > 0 &&
        (Object.keys(revenue?.by_currency || {}).length > 1 ||
          !consolidated?.coverage?.complete)
          ? consolidated
          : null;
    } catch (error) {
      if (seq !== loadSeq) return;
      loadError = true;
      toast.error(error.message || 'Failed to load analytics');
      console.error(error);
    } finally {
      if (seq === loadSeq) loading = false;
    }
  }

  function exportUrl(kind) {
    return exportApi.url(kind, { from_date: fromDate, to_date: toDate });
  }

  async function changeYear(delta) {
    year += delta;
    await loadData();
  }

  async function changeGroupBy(nextGroupBy) {
    groupBy = nextGroupBy;
    await loadData();
  }
</script>

<Header title="Reports" subtitle="Revenue analytics and client insights" />

<div class="page-content">
  <div class="page-header">
    <div class="page-header-text">
      <h1>Reports</h1>
      <p class="page-subtitle">Outstanding and overdue are balances as of today</p>
    </div>
  </div>

  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if loadError}
    <LoadError message="Couldn't load analytics." onretry={loadData} />
  {:else}
    <div class="page-stack">
      <ReportSummaryGrid {revenueData} {year} />
      <RevenueBreakdownCard {revenueData} {year} {groupBy} {changeYear} {changeGroupBy} />
      <ConsolidatedCard consolidated={consolidatedData} />
      <AgingReportCard aging={agingData} />
      <TopClientsCard {clientData} />

      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Export</h2>
            <p class="card-subtitle">
              Download {year} records as CSV for your spreadsheet or accountant
            </p>
          </div>
        </div>
        <div class="export-actions">
          {#each EXPORT_KINDS as option (option.kind)}
            <a class="btn btn-secondary btn-sm" href={exportUrl(option.kind)} download>
              <Icon name="download" size="sm" />
              {option.label}
            </a>
          {/each}
        </div>
      </div>
    </div>
  {/if}
</div>

<style>
  .export-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
  }
</style>
