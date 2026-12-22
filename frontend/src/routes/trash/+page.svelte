<script>
  import { onMount } from 'svelte';
  import { trashApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import LoadError from '#lib/components/LoadError.svelte';
  import TrashList from '#lib/components/trash/TrashList.svelte';
  import { getTrashItemName } from '#lib/trash/helpers.js';

  let items = $state([]);
  let loading = $state(true);
  let loadError = $state(false);
  let emptying = $state(false);
  let restoring = $state(false);
  let showRestoreModal = $state(false);
  let showEmptyModal = $state(false);
  let selectedItem = $state(/** @type {any} */ (null));

  onMount(async () => {
    await loadTrash();
  });

  async function loadTrash() {
    loading = true;
    loadError = false;
    try {
      items = await trashApi.list();
    } catch (error) {
      // A failed refresh keeps the list it was refreshing.
      loadError = items.length === 0;
      toast.error(error.message || 'Failed to load trash');
    } finally {
      loading = false;
    }
  }

  function openRestoreModal(item) {
    selectedItem = item;
    showRestoreModal = true;
  }

  function closeRestoreModal() {
    showRestoreModal = false;
    selectedItem = null;
  }

  async function confirmRestore() {
    if (!selectedItem) return;

    restoring = true;
    try {
      await trashApi.restore(selectedItem.type, selectedItem.id);
      toast.success('Item restored successfully');
      closeRestoreModal();
      await loadTrash();
    } catch (error) {
      toast.error(error.message || 'Failed to restore item');
    } finally {
      restoring = false;
    }
  }

  function openEmptyModal() {
    showEmptyModal = true;
  }

  function closeEmptyModal() {
    showEmptyModal = false;
  }

  async function confirmEmptyTrash() {
    emptying = true;
    try {
      await trashApi.empty();
      toast.success('Trash emptied successfully');
      closeEmptyModal();
      await loadTrash();
    } catch (error) {
      toast.error(error.message || 'Failed to empty trash');
    } finally {
      emptying = false;
    }
  }
</script>

<Header title="Trash" />

<div class="page-content">
  <div class="page-header">
    <div class="page-header-text">
      <h1>Trash</h1>
      {#if !loadError}
        <p class="page-subtitle">{items.length} item{items.length !== 1 ? 's' : ''}</p>
      {/if}
    </div>
    {#if items.length > 0}
      <button class="btn btn-danger" onclick={openEmptyModal}>
        <Icon name="trash" size="sm" />
        Empty Trash
      </button>
    {/if}
  </div>

  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if loadError}
    <LoadError message="Couldn't load the trash." onretry={loadTrash} />
  {:else}
    <div class="trash-info">
      <Icon name="info" size="sm" />
      <p>Items in trash will be permanently deleted after 90 days.</p>
    </div>

    <TrashList {items} onrestore={(detail) => openRestoreModal(detail)} />
  {/if}
</div>

<ConfirmModal
  show={showRestoreModal && !!selectedItem}
  title="Restore Item"
  message={selectedItem ? `Are you sure you want to restore ${getTrashItemName(selectedItem)}? This ${selectedItem.type} will be moved back to your active items.` : 'Restore this item?'}
  confirmText={restoring ? 'Restoring...' : 'Restore'}
  cancelText="Cancel"
  variant="primary"
  icon="refresh"
  loading={restoring}
  onConfirm={confirmRestore}
  onCancel={closeRestoreModal}
/>

<ConfirmModal
  show={showEmptyModal}
  title="Empty Trash"
  message={`Permanently delete all ${items.length} item${items.length === 1 ? '' : 's'} in the trash now? This cannot be undone.`}
  confirmText={emptying ? 'Emptying...' : 'Empty Trash'}
  cancelText="Cancel"
  variant="danger"
  icon="trash"
  loading={emptying}
  onConfirm={confirmEmptyTrash}
  onCancel={closeEmptyModal}
/>

<style>
  .page-content {
    max-width: 900px;
  }

  .trash-info {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-3) var(--space-4);
    background: var(--color-bg-sunken);
    border-radius: var(--radius-lg);
    margin-bottom: var(--space-4);
    color: var(--color-text-secondary);
  }

  .trash-info p {
    font-size: var(--text-base);
  }
</style>
