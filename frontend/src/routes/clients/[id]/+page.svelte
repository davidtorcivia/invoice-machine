<script>
  import { onDestroy, onMount } from 'svelte';
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { analyticsApi, clientsApi, invoicesApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import ClientInvoicesCard from '#lib/components/clients/ClientInvoicesCard.svelte';
  import ClientSidebarDetails from '#lib/components/clients/ClientSidebarDetails.svelte';
  import ClientStatsGrid from '#lib/components/clients/ClientStatsGrid.svelte';

  // Fixed for this page's lifetime: +layout.svelte starts the next client afresh, and a
  // request still running when the user moves on must not pick up the new id.
  const clientId = page.params.id || '';

  let left = false;
  onDestroy(() => (left = true));

  let client = $state(/** @type {import('#lib/types.js').Client|null} */ (null));
  let invoices = $state([]);
  let pagination = $state(/** @type {any} */ ({ page: 1, total: 0 }));
  /** Lifetime totals from the analytics endpoint; null when they failed to load. */
  let stats = $state(/** @type {any} */ (null));
  let loading = $state(true);
  let loadingInvoices = $state(false);
  let loadSeq = 0;
  let showDeleteModal = $state(false);
  let deleting = $state(false);


  const PER_PAGE = 25;

  /** @param {number} pageNumber */
  function fetchInvoices(pageNumber) {
    return invoicesApi.listPaginated({
      client_id: clientId,
      sort_by: 'issue_date',
      sort_dir: 'desc',
      page: pageNumber,
      per_page: PER_PAGE
    });
  }

  async function fetchStats() {
    try {
      // Totals come from the server: the table only holds one page of invoices.
      const [entry] = await analyticsApi.getClientLifetimeValues({ client_id: clientId });
      return entry ?? null;
    } catch (error) {
      console.error('Failed to load client totals', error);
      return null;
    }
  }

  async function loadData() {
    const seq = ++loadSeq;
    loading = true;
    try {
      const [clientData, invoicesData, statsData] = await Promise.all([
        clientsApi.get(clientId),
        fetchInvoices(1),
        fetchStats()
      ]);
      if (seq !== loadSeq) return;
      client = clientData;
      invoices = invoicesData.items;
      pagination = invoicesData.pagination;
      stats = statsData;
    } catch (error) {
      if (left || seq !== loadSeq) return;
      toast.error(error.message || 'Failed to load client');
      goto('/clients');
    } finally {
      if (seq === loadSeq) loading = false;
    }
  }

  /** @param {number} pageNumber */
  async function changePage(pageNumber) {
    const seq = ++loadSeq;
    loadingInvoices = true;
    try {
      const invoicesData = await fetchInvoices(pageNumber);
      if (seq !== loadSeq) return;
      invoices = invoicesData.items;
      pagination = invoicesData.pagination;
    } catch (error) {
      if (seq === loadSeq) toast.error(error.message || 'Failed to load invoices');
    } finally {
      if (seq === loadSeq) loadingInvoices = false;
    }
  }

  function openDeleteModal() {
    showDeleteModal = true;
  }

  async function confirmDelete() {
    deleting = true;
    try {
      await clientsApi.delete(clientId);
      toast.success('Client moved to trash');
      if (!left) goto('/clients');
    } catch (error) {
      toast.error(error.message || 'Failed to delete client');
    } finally {
      deleting = false;
    }
  }

  function cancelDelete() {
    showDeleteModal = false;
  }

  onMount(loadData);
</script>

<Header title={client?.business_name || client?.name || 'Client'} />

<div class="page-content">
  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if client}
    <div class="page-header">
      <div class="page-header-text">
        <h1>{client.business_name || client.name}</h1>
        {#if client.business_name && client.name}
          <p class="page-subtitle">{client.name}</p>
        {/if}
      </div>
      <div class="page-actions">
        <a href="/clients/{clientId}/edit" class="btn btn-secondary">
          <Icon name="pencil" size="sm" />
          Edit
        </a>
        <a href="/invoices/new?client={clientId}" class="btn btn-primary">
          <Icon name="plus" size="sm" />
          New Invoice
        </a>
      </div>
    </div>

    <div class="client-layout">
      <div class="client-main">
        <ClientStatsGrid {stats} />
        <ClientInvoicesCard
          {invoices}
          {pagination}
          {clientId}
          loading={loadingInvoices}
          onopeninvoice={(detail) => goto(`/invoices/${detail}`)}
          onpagechange={changePage}
        />
      </div>

      <div class="client-sidebar">
        <ClientSidebarDetails {client} />

        <div class="card">
          <div class="card-header">
            <h3 class="card-title">Actions</h3>
          </div>
          <div class="action-list">
            <button class="btn btn-ghost btn-danger-text btn-block" onclick={openDeleteModal}>
              <Icon name="trash" size="sm" />
              Delete Client
            </button>
          </div>
        </div>
      </div>
    </div>
  {/if}
</div>

<ConfirmModal
  show={showDeleteModal}
  title="Delete Client"
  message="Move &quot;{client?.business_name || client?.name}&quot; to trash? You can restore them later from the Trash."
  confirmText="Delete"
  cancelText="Cancel"
  variant="danger"
  icon="trash"
  loading={deleting}
  onConfirm={confirmDelete}
  onCancel={cancelDelete}
/>

<style>
  .client-layout {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 320px;
    align-items: start;
    gap: var(--space-6);
  }

  .client-main,
  .client-sidebar {
    display: flex;
    flex-direction: column;
    gap: var(--space-6);
    min-width: 0;
  }

  .btn-block {
    width: 100%;
  }

  /* Beside the sidebar there is no room for four amounts in a row. */
  @media (min-width: 1280px) and (max-width: 1439px) {
    .client-main :global(.stat-grid) {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  /* Below this the invoice table needs the full width to itself. */
  @media (max-width: 1279px) {
    .client-layout {
      grid-template-columns: minmax(0, 1fr);
    }

    .client-sidebar {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr));
    }
  }

  @media (max-width: 480px) {
    .client-layout,
    .client-main,
    .client-sidebar {
      gap: var(--space-4);
    }

    .page-actions,
    .page-actions .btn {
      flex: 1;
    }
  }
</style>
