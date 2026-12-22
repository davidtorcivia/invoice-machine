<script>
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { analyticsApi, invoicesApi, clientsApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import LoadError from '#lib/components/LoadError.svelte';
  import DashboardStatsGrid from '#lib/components/dashboard/DashboardStatsGrid.svelte';
  import RecentInvoicesPanel from '#lib/components/dashboard/RecentInvoicesPanel.svelte';

  let summary = $state(/** @type {any} */ ({}));
  let clientCount = $state(0);
  let recentInvoices = $state([]);
  let loading = $state(true);
  let loadError = $state(false);

  async function load() {
    loading = true;
    loadError = false;
    try {
      const [dashboardData, invoicesData, clientsData] = await Promise.all([
        analyticsApi.getDashboardSummary(),
        // The list defaults to entry order, which puts a backdated invoice first.
        invoicesApi.list({ document_type: 'invoice', sort_by: 'issue_date', sort_dir: 'desc', limit: 10 }),
        // Only the count is needed here — ask for one row and read the total,
        // instead of materializing the entire client list.
        clientsApi.listPaginated({ per_page: 1 })
      ]);

      summary = dashboardData;
      clientCount = clientsData.total ?? (clientsData.clients?.length || 0);
      recentInvoices = invoicesData;
    } catch (error) {
      loadError = true;
      toast.error(error.message || 'Failed to load dashboard');
    } finally {
      loading = false;
    }
  }

  onMount(load);
</script>

<Header title="Dashboard" />

<div class="page-content">
  <div class="page-header">
    <div class="page-header-text">
      <h1>Dashboard</h1>
      <p class="page-subtitle">Overview of your invoicing activity</p>
    </div>
    <a href="/invoices/new" class="btn btn-primary">
      <Icon name="plus" size="sm" />
      New Invoice
    </a>
  </div>

  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if loadError}
    <LoadError message="Couldn't load the dashboard." onretry={load} />
  {:else}
    <div class="page-stack">
      <DashboardStatsGrid {summary} {clientCount} />
      <RecentInvoicesPanel {recentInvoices} onopen={(detail) => goto(`/invoices/${detail}`)} />
    </div>
  {/if}
</div>
