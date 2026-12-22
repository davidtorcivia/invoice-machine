<script>
  import { onDestroy, onMount } from 'svelte';
  import { afterNavigate, goto } from '$app/navigation';
  import { page } from '$app/state';
  import { clientsApi } from '#lib/api.js';
  import { clientSortOptions } from '#lib/clients/config.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import LoadError from '#lib/components/LoadError.svelte';
  import ClientListCard from '#lib/components/clients/ClientListCard.svelte';
  import ClientsToolbar from '#lib/components/clients/ClientsToolbar.svelte';
  import Pagination from '#lib/components/Pagination.svelte';

  const PER_PAGE = 24;

  let clients = $state([]);
  let loading = $state(true);
  let loadError = $state(false);
  let loadSeq = 0;
  /** Query string of the clients on screen; null until a load succeeds. */
  let loadedQuery = /** @type {string|null} */ (null);
  let searchQuery = $state('');
  let sortBy = $state('created_at');
  let sortDir = $state('desc');
  let currentPage = 1;
  let pagination = $state({ page: 1, per_page: PER_PAGE, total: 0, total_pages: 0, has_next: false, has_prev: false });
  let showDeleteModal = $state(false);
  let deleteTargetId = null;
  let deleteTargetName = $state('');
  let deleting = $state(false);

  let selectedSortOption = $derived(`${sortBy}-${sortDir}`);
  let pageStart = $derived(pagination.total === 0 ? 0 : (pagination.page - 1) * pagination.per_page + 1);
  let pageEnd = $derived(pagination.total === 0 ? 0 : Math.min(pagination.total, pageStart + clients.length - 1));

  onMount(async () => {
    hydrateFromUrl();
    await loadClients();
  });

  // Leaving the page abandons its load, whose syncUrl() would otherwise
  // navigate the next page.
  onDestroy(() => loadSeq++);

  // The sidebar link and back/forward change the URL without remounting the page.
  afterNavigate(({ type, to }) => {
    // onMount handles the first load. Our own syncUrl() is a goto to the query
    // just loaded, and must not undo a search or sort made since.
    if (type === 'enter' || (type === 'goto' && to?.url.search === loadedQuery)) return;
    const before = viewQuery();
    hydrateFromUrl();
    if (viewQuery() !== before) loadClients();
  });

  function hydrateFromUrl() {
    const p = page.url.searchParams;
    searchQuery = p.get('search') || '';
    sortBy = p.get('sort_by') || 'created_at';
    sortDir = p.get('sort_dir') || 'desc';
    currentPage = Number(p.get('page')) || 1;
  }

  /** The search, sort and page state as a query string, empty for the defaults. */
  function viewQuery() {
    const p = new URLSearchParams();
    if (searchQuery) p.set('search', searchQuery);
    if (sortBy !== 'created_at') p.set('sort_by', sortBy);
    if (sortDir !== 'desc') p.set('sort_dir', sortDir);
    if (currentPage > 1) p.set('page', String(currentPage));
    const qs = p.toString();
    return qs ? `?${qs}` : '';
  }

  function syncUrl() {
    const query = viewQuery();
    if (query === page.url.search) return;
    goto(query || page.url.pathname, {
      replace: true,
      reset: false
    });
  }

  async function loadClients() {
    // Only the newest request may touch the page: a slow earlier response would
    // show clients that do not match the search.
    const seq = ++loadSeq;
    const query = viewQuery();
    loading = true;
    loadError = false;
    try {
      const params = { sort_by: sortBy, sort_dir: sortDir, page: currentPage, per_page: PER_PAGE };
      if (searchQuery) params.search = searchQuery;
      const result = await clientsApi.listPaginated(params);
      if (seq !== loadSeq) return;
      clients = result.clients;
      pagination = result;
      currentPage = result.page || currentPage;
      loadedQuery = viewQuery();
      syncUrl();
    } catch (error) {
      if (seq !== loadSeq) return;
      loadError = query !== loadedQuery;
      toast.error(error.message || 'Failed to load clients');
    } finally {
      if (seq === loadSeq) loading = false;
    }
  }

  // Search/sort changes reset to the first page.
  function reloadFromFirstPage() {
    currentPage = 1;
    return loadClients();
  }

  function changePage(page) {
    currentPage = page;
    loadClients();
  }

  function handleSortChange(value) {
    const option = clientSortOptions.find((item) => item.value === value);
    if (!option) return;
    sortBy = option.field;
    sortDir = option.dir;
    reloadFromFirstPage();
  }

  function openDeleteModal(client) {
    deleteTargetId = client.id;
    deleteTargetName = client.business_name || client.name;
    showDeleteModal = true;
  }

  async function confirmDelete() {
    if (!deleteTargetId) return;
    deleting = true;
    try {
      await clientsApi.delete(deleteTargetId);
      toast.success('Client moved to trash');
      showDeleteModal = false;
      await loadClients();
      // If we deleted the last client on this page, step back a page.
      if (clients.length === 0 && currentPage > 1) {
        changePage(currentPage - 1);
      }
    } catch (error) {
      toast.error(error.message || 'Failed to delete client');
    } finally {
      deleting = false;
      deleteTargetId = null;
      deleteTargetName = '';
    }
  }

  function cancelDelete() {
    showDeleteModal = false;
    deleteTargetId = null;
    deleteTargetName = '';
  }
</script>

<Header title="Clients" />

<div class="page-content">
  <div class="page-header">
    <div class="page-header-text">
      <h1>Clients</h1>
      {#if !loadError}
        <p class="page-subtitle">{pagination.total} client{pagination.total !== 1 ? 's' : ''}</p>
      {/if}
    </div>
    <a href="/clients/new" class="btn btn-primary">
      <Icon name="plus" size="sm" />
      New Client
    </a>
  </div>

  <ClientsToolbar
    bind:searchQuery
    {selectedSortOption}
    sortOptions={clientSortOptions}
    onsearch={reloadFromFirstPage}
    onclear={() => {
      searchQuery = '';
      reloadFromFirstPage();
    }}
    onsortchange={(detail) => handleSortChange(detail)}
  />

  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if loadError}
    <LoadError message="Couldn't load clients." onretry={loadClients} />
  {:else if clients.length > 0}
    <div class="clients-grid">
      {#each clients as client (client.id)}
        <ClientListCard
          {client}
          ondelete={(detail) => openDeleteModal(detail)}
        />
      {/each}
    </div>
    <Pagination
      {pageStart}
      {pageEnd}
      {pagination}
      {loading}
      noun="client"
      onpagechange={(detail) => changePage(detail)}
    />
  {:else}
    <div class="card empty-state">
      <div class="empty-state-icon">
        <Icon name="users" size="xl" />
      </div>
      <div class="empty-state-title">{searchQuery ? 'No clients found' : 'No clients yet'}</div>
      <div class="empty-state-description">
        {#if searchQuery}
          Try a different search term or create a new client.
        {:else}
          Add your first client to start creating invoices.
        {/if}
      </div>
      <a class="btn btn-primary mt-6" href="/clients/new">
        <Icon name="plus" size="sm" />
        Add Client
      </a>
    </div>
  {/if}
</div>

<ConfirmModal
  show={showDeleteModal}
  title="Delete Client"
  message="Move &quot;{deleteTargetName}&quot; to trash? You can restore them later from the Trash."
  confirmText="Delete"
  cancelText="Cancel"
  variant="danger"
  icon="trash"
  loading={deleting}
  onConfirm={confirmDelete}
  onCancel={cancelDelete}
/>

<style>
  .clients-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(300px, 100%), 1fr));
    gap: var(--space-4);
  }
</style>
