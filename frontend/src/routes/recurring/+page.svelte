<script>
  import { refusedAddresses } from '#lib/invoices/activity.js';
  import { onMount } from 'svelte';
  import { recurringApi, clientsApi, profileApi, emailApi } from '#lib/api.js';
  import { parseJsonArray } from '#lib/json.js';
  import { focusLineItem, readLineItems } from '#lib/invoices/lineItems.js';
  import { toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import LoadError from '#lib/components/LoadError.svelte';
  import RecurringScheduleCard from '#lib/components/recurring/RecurringScheduleCard.svelte';
  import RecurringScheduleModal from '#lib/components/recurring/RecurringScheduleModal.svelte';
  import {
    buildSchedulePayload,
    createScheduleFormData,
    createScheduleFormDataFromSchedule,
    scheduleError
  } from '#lib/recurring/form.js';

  let schedules = $state([]);
  let clients = $state([]);
  let profile = $state(/** @type {import('#lib/types.js').BusinessProfile|null} */ (null));
  // GET /api/profile deliberately omits SMTP settings, so the auto-email
  // toggle has to ask the endpoint that actually exposes them.
  let smtpEnabled = $state(false);
  let loading = $state(true);
  let loadError = $state(false);
  let saving = $state(false);
  let showModal = $state(false);
  let editingSchedule = $state(/** @type {import('#lib/types.js').RecurringSchedule|null} */ (null));
  let formData = $state(createScheduleFormData());

  let showDeleteModal = $state(false);
  let deleteTarget = $state(/** @type {any} */ (null));
  let deleting = $state(false);
  let triggering = $state(/** @type {any} */ (null));
  let triggerTarget = $state(/** @type {any} */ (null));

  let availablePaymentMethods = $derived(parseJsonArray(profile?.payment_methods));
  let defaultNotesText = $derived(profile?.default_notes || '');

  onMount(async () => {
    await Promise.all([loadSchedules(), loadClients(), loadProfile()]);
  });

  async function loadSchedules() {
    loading = true;
    loadError = false;
    try {
      schedules = await recurringApi.list({ active_only: false });
    } catch (error) {
      // A failed refresh keeps the list it was refreshing.
      loadError = schedules.length === 0;
      toast.error(error.message || 'Failed to load recurring schedules');
    } finally {
      loading = false;
    }
  }

  async function loadClients() {
    try {
      clients = await clientsApi.list();
    } catch (error) {
      console.error('Failed to load clients:', error);
    }
  }

  async function loadProfile() {
    try {
      profile = await profileApi.get();
    } catch (error) {
      console.error('Failed to load profile:', error);
    }

    try {
      smtpEnabled = !!(await emailApi.getSmtpSettings()).smtp_enabled;
    } catch (error) {
      // Without this the auto-email option simply stays hidden, which is the
      // safe default: offering it while mail is unconfigured would be worse.
      console.error('Failed to load SMTP settings:', error);
    }
  }

  function openCreateModal() {
    editingSchedule = null;
    formData = createScheduleFormData(profile);
    showModal = true;
  }

  function openEditModal(schedule) {
    editingSchedule = schedule;
    formData = createScheduleFormDataFromSchedule(schedule);
    showModal = true;
  }

  function closeModal() {
    showModal = false;
    editingSchedule = null;
    saving = false;
  }

  async function saveSchedule() {
    const problem = scheduleError(formData);
    if (problem) {
      toast.error(problem);
      return;
    }
    const { items, error: itemError } = readLineItems(formData.line_items);
    if (itemError) {
      toast.error(itemError.message);
      focusLineItem(itemError);
      return;
    }

    saving = true;
    try {
      const data = buildSchedulePayload(formData, items);
      if (editingSchedule) {
        await recurringApi.update(editingSchedule.id, data);
        toast.success('Schedule updated');
      } else {
        await recurringApi.create(data);
        toast.success('Schedule created');
      }

      closeModal();
      await loadSchedules();
    } catch (error) {
      toast.error(error.message || 'Failed to save schedule');
    } finally {
      saving = false;
    }
  }

  function openDeleteModal(schedule) {
    deleteTarget = schedule;
    showDeleteModal = true;
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    deleting = true;
    try {
      await recurringApi.delete(deleteTarget.id);
      toast.success('Schedule deleted');
      showDeleteModal = false;
      deleteTarget = null;
      await loadSchedules();
    } catch (error) {
      toast.error(error.message || 'Failed to delete schedule');
    } finally {
      deleting = false;
    }
  }

  async function toggleActive(schedule) {
    try {
      await recurringApi.update(schedule.id, { is_active: !schedule.is_active });
      await loadSchedules();
      toast.success(schedule.is_active ? 'Schedule paused' : 'Schedule activated');
    } catch (error) {
      toast.error(error.message || 'Failed to update schedule');
    }
  }

  function describeTrigger(schedule) {
    if (!schedule) return '';
    const client = schedule.client_name || schedule.client_business || 'the client';
    const email = schedule.auto_email_enabled && smtpEnabled
      ? `It will also be emailed to ${client} right away.`
      : 'No email will be sent.';
    return `Create an invoice for ${client} from "${schedule.name}" now? ${email}`;
  }

  async function triggerNow(schedule) {
    triggerTarget = null;
    triggering = schedule.id;
    try {
      const result = await recurringApi.trigger(schedule.id);
      if (result.emailed === false) {
        toast.error(
          `Invoice ${result.invoice_number} was created but not emailed: ${result.email_error || 'the email could not be sent'}`
        );
      } else if (refusedAddresses(result)) {
        toast.error(
          `Invoice ${result.invoice_number} created and emailed, but the mail server refused ${refusedAddresses(result)}`
        );
      } else {
        toast.success(`Invoice ${result.invoice_number} created${result.emailed ? ' and emailed' : ''}`);
      }
      await loadSchedules();
    } catch (error) {
      toast.error(error.message || 'Failed to create invoice');
    } finally {
      triggering = null;
    }
  }
</script>

<Header title="Recurring Invoices" subtitle="Automate your billing with scheduled invoices" />

<div class="page-content">
  <div class="page-header">
    <div class="page-header-text">
      <h1>Recurring Invoices</h1>
      {#if !loadError}
        <p class="page-subtitle">{schedules.length} schedule{schedules.length !== 1 ? 's' : ''}</p>
      {/if}
    </div>
    <button class="btn btn-primary" onclick={openCreateModal}>
      <Icon name="plus" size="sm" />
      New Schedule
    </button>
  </div>

  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if loadError}
    <LoadError message="Couldn't load recurring schedules." onretry={loadSchedules} />
  {:else if schedules.length === 0}
    <div class="card empty-state">
      <div class="empty-state-icon">
        <Icon name="repeat" size="xl" />
      </div>
      <div class="empty-state-title">No recurring schedules</div>
      <div class="empty-state-description">
        Create a schedule to generate invoices automatically on a regular basis.
      </div>
      <button class="btn btn-primary mt-6" onclick={openCreateModal}>
        <Icon name="plus" size="sm" />
        Create First Schedule
      </button>
    </div>
  {:else}
    <div class="schedules-grid">
      {#each schedules as schedule}
        <RecurringScheduleCard
          {schedule}
          isTriggering={triggering === schedule.id}
          ontrigger={() => (triggerTarget = schedule)}
          ontoggle={() => toggleActive(schedule)}
          onedit={() => openEditModal(schedule)}
          ondelete={() => openDeleteModal(schedule)}
        />
      {/each}
    </div>
  {/if}
</div>

<RecurringScheduleModal
  show={showModal}
  {editingSchedule}
  bind:formData
  {clients}
  {profile}
  {availablePaymentMethods}
  {defaultNotesText}
  {smtpEnabled}
  {saving}
  onclose={closeModal}
  onsave={saveSchedule}
/>

<ConfirmModal
  show={!!triggerTarget}
  title="Generate Invoice Now"
  message={describeTrigger(triggerTarget)}
  confirmText="Generate"
  variant="primary"
  icon="play"
  onConfirm={() => triggerNow(triggerTarget)}
  onCancel={() => (triggerTarget = null)}
/>

<ConfirmModal
  show={showDeleteModal}
  title="Delete Schedule"
  message="Are you sure you want to delete this recurring schedule? This cannot be undone."
  confirmText={deleting ? 'Deleting...' : 'Delete'}
  confirmVariant="danger"
  loading={deleting}
  onConfirm={confirmDelete}
  onCancel={() => {
    showDeleteModal = false;
    deleteTarget = null;
  }}
/>

<style>
  .schedules-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(320px, 100%), 1fr));
    gap: var(--space-4);
  }
</style>
