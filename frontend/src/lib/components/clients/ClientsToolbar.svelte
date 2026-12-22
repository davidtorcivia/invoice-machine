<script>
  import Icon from '#lib/components/Icons.svelte';

  /**
   * @typedef {Object} Props
   * @property {(detail?: any) => void} [onclear]
   * @property {(detail?: any) => void} [onsearch]
   * @property {(detail?: any) => void} [onsortchange]
   * @property {string} [searchQuery]
   * @property {string} [selectedSortOption]
   * @property {any} [sortOptions]
   */

  /** @type {Props} */
  let { searchQuery = $bindable(''), selectedSortOption = '', sortOptions = [], onclear, onsearch, onsortchange } = $props();

  /**
   * @param {KeyboardEvent} event
   */
  function handleKeydown(event) {
    if (event.key === 'Enter') {
      onsearch?.();
    }
  }

  /**
   * @param {Event} event
   */
  function handleSortChange(event) {
    onsortchange?.(/** @type {HTMLSelectElement} */ (event.currentTarget).value);
  }
</script>

<div class="search-bar">
  <div class="search-group">
    <label for="client-search" class="sort-label">Search</label>
    <div class="search-controls">
      <div class="search-input-wrapper">
        <Icon name="search" size="md" />
        <input
          id="client-search"
          type="text"
          class="search-input"
          placeholder="Search clients..."
          bind:value={searchQuery}
          onkeydown={handleKeydown}
        />
        {#if searchQuery}
          <button class="btn btn-ghost btn-icon btn-sm clear-button" onclick={() => onclear?.()} aria-label="Clear search">
            <Icon name="x" size="sm" />
          </button>
        {/if}
      </div>
      <button class="btn btn-secondary search-button" onclick={() => onsearch?.()}>Search</button>
    </div>
  </div>
  <div class="sort-group">
    <label for="sort-select" class="sort-label">Sort</label>
    <select id="sort-select" class="select" value={selectedSortOption} onchange={handleSortChange}>
      {#each sortOptions as option}
        <option value={option.value}>{option.label}</option>
      {/each}
    </select>
  </div>
</div>

<style>
  .search-bar {
    display: flex;
    align-items: flex-end;
    justify-content: space-between;
    gap: var(--space-4);
    margin-bottom: var(--space-6);
    padding: var(--space-4) var(--space-5);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
  }

  .search-group {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  .search-controls {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
  }

  .search-input-wrapper {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex: 1;
    min-width: 0;
    min-height: 2.5rem;
    padding: 0 var(--space-3);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border-dark);
    border-radius: var(--radius-md);
    transition: border-color var(--transition-fast), box-shadow var(--transition-fast);
  }

  .search-input-wrapper:focus-within {
    border-color: var(--color-border-focus);
    box-shadow: var(--focus-ring);
  }

  .search-input-wrapper :global(.icon) {
    flex-shrink: 0;
    color: var(--color-text-tertiary);
  }

  .search-input {
    flex: 1;
    min-width: 0;
    border: 0;
    background: transparent;
    color: var(--color-text);
    padding: var(--space-2) 0;
  }

  .search-input:focus {
    outline: none;
  }

  .search-input::placeholder {
    color: var(--color-text-tertiary);
  }

  .clear-button {
    flex-shrink: 0;
  }

  .search-button {
    flex-shrink: 0;
  }

  .sort-group {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .sort-label {
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--color-text-secondary);
  }

  .sort-group .select {
    min-width: 180px;
  }

  @media (max-width: 768px) {
    .search-bar {
      flex-direction: column;
      align-items: stretch;
    }

    .sort-group .select {
      width: 100%;
    }
  }
</style>
