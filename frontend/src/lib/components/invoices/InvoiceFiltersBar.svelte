<script>
  import Icon from '#lib/components/Icons.svelte';

  
  
  /**
   * @typedef {Object} Props
   * @property {(detail?: any) => void} [onclear]
   * @property {(detail?: any) => void} [ondatechange]
   * @property {(detail?: any) => void} [onfilterchange]
   * @property {(detail?: any) => void} [onsortchange]
   * @property {(detail?: any) => void} [onyearchange]
   * @property {any} [clients]
   * @property {any} [sortOptions]
   * @property {any} [yearOptions]
   * @property {string} [selectedSortOption]
   * @property {string} [filterStatus]
   * @property {string|number} [filterClient]
   * @property {string} [filterDocumentType]
   * @property {string|number} [filterYear]
   * @property {string} [filterFromDate]
   * @property {string} [filterToDate]
   * @property {boolean} [hasFilters]
   */

  /** @type {Props} */
  let {
    clients = [],
    sortOptions = [],
    yearOptions = [],
    selectedSortOption = '',
    filterStatus = $bindable(''),
    filterClient = $bindable(''),
    filterDocumentType = $bindable(''),
    filterYear = $bindable(''),
    filterFromDate = $bindable(''),
    filterToDate = $bindable(''),
    hasFilters = false, onclear, ondatechange, onfilterchange, onsortchange, onyearchange } = $props();

  function handleSortChange(event) {
    onsortchange?.(/** @type {HTMLSelectElement} */ (event.currentTarget).value);
  }
</script>

<div class="filters-bar">
  <div class="filters-row">
    <div class="filter-group">
      <label for="status-filter" class="filter-label">Status</label>
      <select id="status-filter" class="select" bind:value={filterStatus} onchange={() => onfilterchange?.()}>
        <option value="">All Statuses</option>
        <option value="draft">Draft</option>
        <option value="sent">Sent</option>
        <option value="paid">Paid</option>
        <option value="overdue">Overdue</option>
        <option value="cancelled">Cancelled</option>
      </select>
    </div>

    <div class="filter-group">
      <label for="type-filter" class="filter-label">Type</label>
      <select id="type-filter" class="select" bind:value={filterDocumentType} onchange={() => onfilterchange?.()}>
        <option value="">All Types</option>
        <option value="invoice">Invoices</option>
        <option value="quote">Quotes</option>
      </select>
    </div>

    <div class="filter-group">
      <label for="client-filter" class="filter-label">Client</label>
      <select id="client-filter" class="select" bind:value={filterClient} onchange={() => onfilterchange?.()}>
        <option value="">All Clients</option>
        {#each clients as client}
          <option value={client.id}>{client.business_name || client.name}</option>
        {/each}
      </select>
    </div>

    <div class="filter-group">
      <label for="year-filter" class="filter-label">Year</label>
      <select id="year-filter" class="select" bind:value={filterYear} onchange={() => onyearchange?.()}>
        <option value="">All Years</option>
        {#each yearOptions as year}
          <option value={year}>{year}</option>
        {/each}
      </select>
    </div>

    <fieldset class="filter-group date-range-group">
      <legend class="filter-label">Date Range</legend>
      <div class="date-range-inputs">
        <input
          id="from-date-filter"
          type="date"
          class="input"
          bind:value={filterFromDate}
          onchange={() => ondatechange?.()}
          aria-label="From date"
        />
        <span class="date-range-separator">to</span>
        <input
          id="to-date-filter"
          type="date"
          class="input"
          bind:value={filterToDate}
          onchange={() => ondatechange?.()}
          aria-label="To date"
        />
      </div>
    </fieldset>

    <div class="filter-group sort-dropdown-mobile">
      <label for="sort-select" class="filter-label">Sort</label>
      <select id="sort-select" class="select" value={selectedSortOption} onchange={handleSortChange}>
        {#each sortOptions as option}
          <option value={option.value}>{option.label}</option>
        {/each}
      </select>
    </div>
  </div>

  {#if hasFilters}
    <button class="btn btn-ghost btn-sm clear-filters" onclick={() => onclear?.()}>
      <Icon name="x" size="sm" />
      Clear filters
    </button>
  {/if}
</div>

<style>
  .filters-bar {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    margin-bottom: var(--space-6);
    padding: var(--space-4) var(--space-5);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
  }

  .filters-row {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-end;
    gap: var(--space-3);
  }

  .filter-group {
    display: flex;
    flex: 1 1 130px;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  .filter-label {
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--color-text-secondary);
  }

  .filter-group .select {
    text-overflow: ellipsis;
  }

  .date-range-group {
    flex: 2 1 300px;
    border: 0;
    padding: 0;
    margin: 0;
  }

  .date-range-group legend {
    padding: 0;
    margin-bottom: var(--space-1);
  }

  .date-range-inputs {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .date-range-inputs .input {
    flex: 1 1 0;
    min-width: 0;
  }

  .date-range-separator {
    color: var(--color-text-tertiary);
    font-size: var(--text-sm);
  }

  .sort-dropdown-mobile {
    display: none;
  }

  .clear-filters {
    align-self: flex-start;
  }

  /* Matches the width where the sortable table gives way to cards. */
  @media (max-width: 1180px) {
    .sort-dropdown-mobile {
      display: flex;
    }
  }

  @media (max-width: 480px) {
    .filters-bar {
      padding: var(--space-4);
      margin-bottom: var(--space-4);
    }
  }
</style>
