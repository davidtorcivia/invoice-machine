<script>
  import { onDestroy, onMount } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import { afterNavigate, goto } from '$app/navigation';
  import { page } from '$app/state';
  import { invoicesApi, clientsApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import LoadError from '#lib/components/LoadError.svelte';
  import InvoiceBulkActionBar from '#lib/components/invoices/InvoiceBulkActionBar.svelte';
  import InvoiceCards from '#lib/components/invoices/InvoiceCards.svelte';
  import InvoiceFiltersBar from '#lib/components/invoices/InvoiceFiltersBar.svelte';
  import Pagination from '#lib/components/Pagination.svelte';
  import InvoiceTable from '#lib/components/invoices/InvoiceTable.svelte';
  import {
    getBulkActionLabel,
    getBulkActionMessage,
    getBulkResultMessage,
    isBulkEligible,
    sortOptions,
    statusConfig,
    yearOptions
  } from '#lib/invoices/list.js';

  let invoices = $state([]);
  let clients = $state([]);
  let loading = $state(true);
  let loadError = $state(false);
  let loadSeq = 0;
  /** Query string of the rows on screen; null until a load succeeds. */
  let loadedQuery = /** @type {string|null} */ (null);
  let filterStatus = $state('');
  // string|number: empty string when unset, or the numeric id/year the <select>
  // binds from its option values.
  /** @type {string|number} */
  let filterClient = $state('');
  let filterDocumentType = $state('');
  /** @type {string|number} */
  let filterYear = $state('');
  let filterFromDate = $state('');
  let filterToDate = $state('');
  let sortBy = $state('issue_date');
  let sortDir = $state('desc');
  let currentPage = 1;
  let perPage = 25;
  let pagination = $state({
    page: 1,
    per_page: 25,
    total: 0,
    total_pages: 0,
    has_next: false,
    has_prev: false
  });

  let showDeleteModal = $state(false);
  let deleteTargetId = null;
  let deleteTargetNumber = $state('');
  let deleting = $state(false);

  const selectedIds = new SvelteSet();
  let showBulkModal = $state(false);
  let bulkAction = $state(/** @type {any} */ (null));
  let bulkActionLoading = $state(false);

  let selectedSortOption = $derived(`${sortBy}-${sortDir}`);
  let pageStart = $derived(pagination.total === 0 ? 0 : ((pagination.page - 1) * pagination.per_page) + 1);
  let pageEnd = $derived(pagination.total === 0 ? 0 : Math.min(pagination.total, pageStart + invoices.length - 1));
  let allSelected = $derived(invoices.length > 0 && selectedIds.size === invoices.length);
  let selectedInvoices = $derived(invoices.filter((invoice) => selectedIds.has(invoice.id)));
  let canMarkSent = $derived(selectedInvoices.some((invoice) => isBulkEligible('mark_sent', invoice)));
  let canMarkPaid = $derived(selectedInvoices.some((invoice) => isBulkEligible('mark_paid', invoice)));
  let hasFilters = $derived(Boolean(filterStatus || filterClient || filterDocumentType || filterYear || filterFromDate || filterToDate));

  onMount(async () => {
    // Restore any filter/sort/page state encoded in the URL so back-navigation
    // and bookmarks land on the same view.
    hydrateFromUrl();
    // Clients populate the filter dropdown and never change as you page/sort/filter
    // invoices, so fetch them once here instead of on every loadData().
    await Promise.all([loadClients(), loadData()]);
  });

  // Leaving the page abandons its load, whose syncUrl() would otherwise
  // navigate the next page.
  onDestroy(() => loadSeq++);

  // The sidebar link and back/forward change the URL without remounting the page.
  afterNavigate(({ type, to }) => {
    // onMount handles the first load. Our own syncUrl() is a goto to the query
    // just loaded, and must not undo a filter picked since.
    if (type === 'enter' || (type === 'goto' && to?.url.search === loadedQuery)) return;
    const before = viewQuery();
    hydrateFromUrl();
    if (viewQuery() !== before) loadData();
  });

  function hydrateFromUrl() {
    const p = page.url.searchParams;
    filterStatus = p.get('status') || '';
    // Numeric so it matches the <option value={client.id}> / {year} types.
    filterClient = p.get('client') ? Number(p.get('client')) : '';
    filterDocumentType = p.get('type') || '';
    filterYear = p.get('year') ? Number(p.get('year')) : '';
    filterFromDate = p.get('from') || '';
    filterToDate = p.get('to') || '';
    sortBy = p.get('sort_by') || 'issue_date';
    sortDir = p.get('sort_dir') || 'desc';
    currentPage = Number(p.get('page')) || 1;
  }

  /** The filter, sort and page state as a query string, empty for the defaults. */
  function viewQuery() {
    const p = new URLSearchParams();
    if (filterStatus) p.set('status', filterStatus);
    if (filterClient) p.set('client', String(filterClient));
    if (filterDocumentType) p.set('type', filterDocumentType);
    if (filterYear) p.set('year', String(filterYear));
    if (filterFromDate) p.set('from', filterFromDate);
    if (filterToDate) p.set('to', filterToDate);
    if (sortBy !== 'issue_date') p.set('sort_by', sortBy);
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
    try {
      clients = await clientsApi.list();
    } catch (error) {
      // Non-fatal: the client filter just stays empty.
      console.error('Failed to load clients', error);
    }
  }

  async function loadData() {
    // Only the newest request may touch the page: a slow earlier response would
    // show rows that do not match the filters.
    const seq = ++loadSeq;
    const query = viewQuery();
    loading = true;
    loadError = false;
    clearSelection();
    try {
      const params = {
        sort_by: sortBy,
        sort_dir: sortDir,
        page: currentPage,
        per_page: perPage
      };
      if (filterStatus) params.status = filterStatus;
      if (filterClient) params.client_id = filterClient;
      if (filterDocumentType) params.document_type = filterDocumentType;

      if (filterYear) {
        params.from_date = `${filterYear}-01-01`;
        params.to_date = `${filterYear}-12-31`;
      } else {
        if (filterFromDate) params.from_date = filterFromDate;
        if (filterToDate) params.to_date = filterToDate;
      }

      const invoicesData = await invoicesApi.listPaginated(params);
      if (seq !== loadSeq) return;

      invoices = invoicesData.items || [];
      pagination = invoicesData.pagination || pagination;
      currentPage = pagination.page || currentPage;
      // The server does not clamp the page: deleting the last rows of the last page leaves it empty.
      if (invoices.length === 0 && currentPage > pagination.total_pages && pagination.total_pages >= 1) {
        currentPage = pagination.total_pages;
        await loadData();
        return;
      }
      loadedQuery = viewQuery();
      // Reflect the loaded view in the URL.
      syncUrl();
    } catch (error) {
      if (seq !== loadSeq) return;
      // A failed refresh keeps the rows it was refreshing; rows of another
      // filter would be the wrong list.
      loadError = query !== loadedQuery;
      toast.error(error.message || 'Failed to load invoices');
    } finally {
      if (seq === loadSeq) loading = false;
    }
  }

  function loadFirstPage() {
    currentPage = 1;
    loadData();
  }

  function changePage(nextPage) {
    if (nextPage < 1 || nextPage > pagination.total_pages || nextPage === currentPage) return;
    currentPage = nextPage;
    loadData();
  }

  function handleSort(field) {
    if (sortBy === field) {
      sortDir = sortDir === 'asc' ? 'desc' : 'asc';
    } else {
      sortBy = field;
      sortDir = ['client', 'status'].includes(field) ? 'asc' : 'desc';
    }
    loadFirstPage();
  }

  function handleSortDropdown(value) {
    const option = sortOptions.find((item) => item.value === value);
    if (!option) return;
    sortBy = option.field;
    sortDir = option.dir;
    loadFirstPage();
  }

  function handleYearChange() {
    if (filterYear) {
      filterFromDate = '';
      filterToDate = '';
    }
    loadFirstPage();
  }

  function handleDateChange() {
    if (filterFromDate || filterToDate) {
      filterYear = '';
    }
    loadFirstPage();
  }

  function clearAllFilters() {
    filterStatus = '';
    filterClient = '';
    filterDocumentType = '';
    filterYear = '';
    filterFromDate = '';
    filterToDate = '';
    sortBy = 'issue_date';
    sortDir = 'desc';
    loadFirstPage();
  }

  function toggleSelect(id) {
    if (selectedIds.has(id)) {
      selectedIds.delete(id);
    } else {
      selectedIds.add(id);
    }
  }

  function toggleSelectAll() {
    if (allSelected) {
      selectedIds.clear();
    } else {
      invoices.forEach((invoice) => selectedIds.add(invoice.id));
    }
  }

  function clearSelection() {
    selectedIds.clear();
  }

  function openBulkActionModal(action) {
    bulkAction = action;
    showBulkModal = true;
  }

  async function executeBulkAction() {
    if (!bulkAction || selectedIds.size === 0) return;

    bulkActionLoading = true;
    try {
      const eligible = selectedInvoices.filter((invoice) => isBulkEligible(bulkAction, invoice));
      const result = await invoicesApi.bulkAction(bulkAction, eligible.map((invoice) => invoice.id));
      const message = getBulkResultMessage(bulkAction, result, selectedInvoices.length - eligible.length);

      if (result.successful === 0) {
        toast.error(message);
      } else if (result.failed > 0) {
        toast.info(message);
      } else {
        toast.success(message);
      }

      showBulkModal = false;
      clearSelection();
      await loadData();
    } catch (error) {
      toast.error(error.message || 'Bulk action failed');
    } finally {
      bulkActionLoading = false;
    }
  }

  function cancelBulkAction() {
    showBulkModal = false;
    bulkAction = null;
  }

  function openDeleteModal(invoice) {
    deleteTargetId = invoice.id;
    deleteTargetNumber = invoice.invoice_number;
    showDeleteModal = true;
  }

  async function confirmDelete() {
    if (!deleteTargetId) return;
    deleting = true;
    try {
      await invoicesApi.delete(deleteTargetId);
      toast.success('Invoice moved to trash');
      showDeleteModal = false;
      await loadData();
    } catch (error) {
      toast.error(error.message || 'Failed to delete invoice');
    } finally {
      deleting = false;
      deleteTargetId = null;
      deleteTargetNumber = '';
    }
  }

  function cancelDelete() {
    showDeleteModal = false;
    deleteTargetId = null;
    deleteTargetNumber = '';
  }

  async function markAsPaid(id) {
    try {
      await invoicesApi.update(id, { status: 'paid' });
      toast.success('Invoice marked as paid');
      await loadData();
    } catch (error) {
      toast.error(error.message || 'Failed to update invoice');
    }
  }
</script>

<Header title="Invoices" />

<div class="page-content">
  <div class="page-header">
    <div class="page-header-text">
      <h1>Invoices</h1>
      {#if !loadError}
        <p class="page-subtitle">
          {pagination.total} invoice{pagination.total !== 1 ? 's' : ''}
          {#if pagination.total_pages > 1}
            &middot; page {pagination.page} of {pagination.total_pages}
          {/if}
        </p>
      {/if}
    </div>
    <a href="/invoices/new" class="btn btn-primary">
      <Icon name="plus" size="sm" />
      New Invoice
    </a>
  </div>

  <InvoiceFiltersBar
    {clients}
    {sortOptions}
    {yearOptions}
    {selectedSortOption}
    bind:filterStatus
    bind:filterClient
    bind:filterDocumentType
    bind:filterYear
    bind:filterFromDate
    bind:filterToDate
    {hasFilters}
    onfilterchange={loadFirstPage}
    onyearchange={handleYearChange}
    ondatechange={handleDateChange}
    onsortchange={handleSortDropdown}
    onclear={clearAllFilters}
  />

  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if loadError}
    <LoadError message="Couldn't load invoices." onretry={loadData} />
  {:else if invoices.length > 0}
    <InvoiceTable
      {invoices}
      {selectedIds}
      {allSelected}
      {sortBy}
      {sortDir}
      {statusConfig}
      onnavigate={(detail) => goto(`/invoices/${detail}`)}
      ontoggleselect={(detail) => toggleSelect(detail)}
      ontoggleselectall={toggleSelectAll}
      onsort={(detail) => handleSort(detail)}
      ondelete={(detail) => openDeleteModal(detail)}
      onmarkpaid={(detail) => markAsPaid(detail)}
    />

    <InvoiceCards
      {invoices}
      {selectedIds}
      {statusConfig}
      ontoggleselect={(detail) => toggleSelect(detail)}
      ondelete={(detail) => openDeleteModal(detail)}
      onmarkpaid={(detail) => markAsPaid(detail)}
    />

    <Pagination {pageStart} {pageEnd} {pagination} {loading} noun="invoice" onpagechange={(detail) => changePage(detail)} />
  {:else}
    <div class="card empty-state">
      <div class="empty-state-icon">
        <Icon name="invoice" size="xl" />
      </div>
      <div class="empty-state-title">No invoices found</div>
      <div class="empty-state-description">
        {#if hasFilters}
          Nothing matches the current filters.
        {:else}
          Create your first invoice to get started.
        {/if}
      </div>
      {#if hasFilters}
        <button class="btn btn-secondary mt-6" onclick={clearAllFilters}>Clear filters</button>
      {:else}
        <a class="btn btn-primary mt-6" href="/invoices/new">
          <Icon name="plus" size="sm" />
          Create Invoice
        </a>
      {/if}
    </div>
  {/if}
</div>

<InvoiceBulkActionBar
  selectedCount={selectedIds.size}
  {canMarkSent}
  {canMarkPaid}
  onclear={clearSelection}
  onaction={(detail) => openBulkActionModal(detail)}
/>

<ConfirmModal
  show={showBulkModal}
  title={bulkAction === 'delete' ? 'Delete Invoices' : 'Confirm Bulk Action'}
  message={getBulkActionMessage(bulkAction, selectedInvoices)}
  confirmText={getBulkActionLabel(bulkAction)}
  cancelText="Cancel"
  variant={bulkAction === 'delete' ? 'danger' : 'primary'}
  icon={bulkAction === 'delete' ? 'trash' : 'check'}
  loading={bulkActionLoading}
  onConfirm={executeBulkAction}
  onCancel={cancelBulkAction}
/>

<ConfirmModal
  show={showDeleteModal}
  title="Delete Invoice"
  message="Move invoice #{deleteTargetNumber} to trash? You can restore it later from the Trash."
  confirmText="Delete"
  cancelText="Cancel"
  variant="danger"
  icon="trash"
  loading={deleting}
  onConfirm={confirmDelete}
  onCancel={cancelDelete}
/>
