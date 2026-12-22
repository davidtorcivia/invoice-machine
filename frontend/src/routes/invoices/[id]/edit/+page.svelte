<script>
  import { run, preventDefault } from 'svelte/legacy';

  import { onMount, tick } from 'svelte';
  import { page } from '$app/state';
  import { invoicesApi, profileApi } from '#lib/api.js';
  import { createLineItem, focusLineItem, lineItemDraft, readLineItems } from '#lib/invoices/lineItems.js';
  import { notesToSave, usesDefaultNotes } from '#lib/invoices/notes.js';
  import { parseJsonArray, stringifyJsonArray } from '#lib/json.js';
  import { addDays, toast } from '#lib/stores.js';
  import { createUnsavedGuard } from '#lib/unsavedGuard.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import InvoiceEditDetailsCard from '#lib/components/invoices/InvoiceEditDetailsCard.svelte';
  import InvoiceLineItemsCard from '#lib/components/invoices/InvoiceLineItemsCard.svelte';
  import InvoiceNotesCard from '#lib/components/invoices/InvoiceNotesCard.svelte';
  import InvoicePaymentInstructionsCard from '#lib/components/invoices/InvoicePaymentInstructionsCard.svelte';
  import InvoiceTaxCard from '#lib/components/invoices/InvoiceTaxCard.svelte';
  import InvoiceTypeCard from '#lib/components/invoices/InvoiceTypeCard.svelte';

  // Fixed for this page's lifetime: +layout.svelte starts the next invoice afresh, and a
  // request still running when the user moves on must not pick up the new id.
  const invoiceId = page.params.id || '';

  /**
   * @typedef {{ id: string, name: string, instructions?: string }} PaymentMethod
   */

  let invoice = $state(/** @type {import('#lib/types.js').Invoice|null} */ (null));
  let profile = $state(/** @type {import('#lib/types.js').BusinessProfile|null} */ (null));
  let loading = $state(true);
  let saving = $state(false);
  let showDiscardModal = $state(false);

  let issueDate = $state('');
  let dueDate = $state('');
  let paymentTermsDays = $state(30);
  let notes = $state('');
  let status = $state('draft');
  let documentType = $state('invoice');
  let clientReference = $state('');
  let showPaymentInstructions = $state(true);
  /** @type {string[]} */
  let selectedPaymentMethods = $state([]);
  /** @type {import('#lib/invoices/lineItems.js').LineItemDraft[]} */
  let items = $state([]);

  let useDefaultNotes = $state(false);
  let defaultNotesInitialized = $state(false);

  let taxEnabled = $state(false);
  let taxRate = $state('');
  let taxName = $state('Tax');

  function formState() {
    return JSON.stringify({
      issueDate,
      dueDate,
      paymentTermsDays,
      notes,
      useDefaultNotes,
      status,
      documentType,
      clientReference,
      showPaymentInstructions,
      selectedPaymentMethods,
      items,
      taxEnabled,
      taxRate,
      taxName,
    });
  }

  const guard = createUnsavedGuard(formState);

  // Issue date and terms as last loaded or recomputed, so loading a saved invoice
  // never overwrites its stored due date.
  let dueDateBasis = '';
  $effect(() => {
    const basis = `${issueDate}|${paymentTermsDays}`;
    if (basis === dueDateBasis) return;
    dueDateBasis = basis;
    if (issueDate && paymentTermsDays != null && `${paymentTermsDays}` !== '') {
      dueDate = addDays(issueDate, Number(paymentTermsDays));
    }
  });

  let documentLabel = $derived(invoice?.document_type === 'quote' ? 'Quote' : 'Invoice');
  let defaultNotesText = $derived(profile?.default_notes || '');

  onMount(async () => {
    await Promise.all([loadInvoice(), loadProfile()]);
    // After the effect below flips useDefaultNotes, or the baseline is dirty from the start.
    await tick();
    guard.snapshot();
  });

  async function loadProfile() {
    try {
      profile = await profileApi.get();
    } catch (error) {
      console.error('Failed to load profile');
    }
  }

  /** @type {PaymentMethod[]} */
  let availablePaymentMethods = $derived(parseJsonArray(profile?.payment_methods));

  async function loadInvoice() {
    loading = true;
    try {
      const data = await invoicesApi.get(invoiceId);
      invoice = data;

      issueDate = data.issue_date || '';
      dueDate = data.due_date || '';
      paymentTermsDays = data.payment_terms_days ?? 30;
      notes = data.notes || '';
      status = data.status || 'draft';
      documentType = data.document_type || 'invoice';
      clientReference = data.client_reference || '';
      showPaymentInstructions = data.show_payment_instructions !== false;
      selectedPaymentMethods = parseJsonArray(data.selected_payment_methods);
      items = (data.items || []).map((item) => ({ id: item.id, ...lineItemDraft(item) }));

      if (items.length === 0) {
        items = [createLineItem()];
      }

      taxEnabled = data.tax_enabled || false;
      // Number() drops padding: 10.00 shows as 10.
      taxRate = `${Number(data.tax_rate) || ''}`;
      taxName = data.tax_name || 'Tax';

      dueDateBasis = `${issueDate}|${paymentTermsDays}`;
    } catch (error) {
      toast.error(error.message || 'Failed to load invoice');
      guard.leave('/invoices');
    } finally {
      loading = false;
    }
  }

  let effectiveNotes = $derived(useDefaultNotes && defaultNotesText ? defaultNotesText : notes);
  run(() => {
    if (!defaultNotesInitialized && profile && invoice) {
      // Settings can arrive after the form, and must not replace notes typed meanwhile.
      const untouched = notes === (invoice.notes || '');
      useDefaultNotes = untouched && usesDefaultNotes(invoice.notes, profile.default_notes);
      defaultNotesInitialized = true;
    }
  });

  async function saveInvoice() {
    const { items: lineItems, error: itemError } = readLineItems(items);
    if (itemError) {
      toast.error(itemError.message);
      focusLineItem(itemError);
      return;
    }

    saving = true;
    try {
      // One request, so a refused save changes nothing and the form keeps the edits.
      await invoicesApi.update(invoiceId, {
        issue_date: issueDate || undefined,
        due_date: dueDate || undefined,
        // An emptied number input binds null; 0 is a real value (due on receipt).
        payment_terms_days: paymentTermsDays == null ? undefined : Number(paymentTermsDays),
        notes: notesToSave(effectiveNotes, invoice?.notes, defaultNotesText),
        // Sent only when changed: the server may have moved it since the form was loaded.
        status: status !== invoice?.status ? status : undefined,
        document_type: documentType,
        client_reference: clientReference,
        show_payment_instructions: showPaymentInstructions,
        selected_payment_methods: stringifyJsonArray(selectedPaymentMethods),
        tax_enabled: taxEnabled ? 1 : 0,
        tax_rate: taxEnabled && taxRate ? Number(taxRate) : 0,
        tax_name: taxName || 'Tax',
        items: lineItems,
      });

      toast.success(`${documentLabel} updated successfully`);
      guard.leave(`/invoices/${invoiceId}`);
    } catch (error) {
      toast.error(error.message || `Failed to update ${documentLabel.toLowerCase()}`);
    } finally {
      saving = false;
    }
  }

  function cancel() {
    showDiscardModal = true;
  }

  function confirmDiscard() {
    showDiscardModal = false;
    guard.leave(`/invoices/${invoiceId}`);
  }
</script>

<Header
  title={invoice ? `Edit ${documentLabel} #${invoice.invoice_number}` : 'Edit Invoice'}
  subtitle={invoice ? (invoice.client_business || invoice.client_name || '') : ''}
/>

<div class="page-content">
  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else}
    <form onsubmit={preventDefault(saveInvoice)} class="form-layout">
      <InvoiceTypeCard
        bind:documentType
        helpText="Changing document type will not regenerate the number. Create a new document if you need a different number format."
      />

      <InvoiceEditDetailsCard
        {invoice}
        {documentType}
        bind:issueDate
        bind:dueDate
        bind:paymentTermsDays
        bind:status
        bind:clientReference
      />

      <InvoiceLineItemsCard
        bind:items
        {taxEnabled}
        {taxRate}
        {taxName}
        currencyCode={invoice?.currency_code || 'USD'}
        clientId={invoice?.client_id}
      />

      <InvoiceTaxCard
        bind:taxEnabled
        bind:taxRate
        bind:taxName
        enabledHint="This will override any client or global default tax settings."
      />

      <InvoicePaymentInstructionsCard
        {availablePaymentMethods}
        bind:selectedPaymentMethods
        bind:showPaymentInstructions
      />

      <InvoiceNotesCard bind:useDefaultNotes {defaultNotesText} bind:notes />

      <div class="form-actions">
        <button
          type="button"
          class="btn btn-secondary"
          onclick={cancel}
          disabled={saving}
        >
          Cancel
        </button>
        <button
          type="submit"
          class="btn btn-primary"
          disabled={saving}
        >
          <Icon name="check" size="sm" />
          {saving ? 'Saving...' : 'Save Changes'}
        </button>
      </div>
    </form>
  {/if}
</div>

<ConfirmModal
  show={showDiscardModal}
  title="Discard Changes?"
  message="Are you sure you want to discard your changes?"
  confirmText="Discard"
  icon="warning"
  variant="warning"
  onConfirm={confirmDiscard}
  onCancel={() => showDiscardModal = false}
/>

<style>
  .page-content {
    padding: var(--space-8);
    max-width: 900px;
  }

  .loading-container {
    display: flex;
    justify-content: center;
    padding: var(--space-12);
  }

  .form-layout {
    display: flex;
    flex-direction: column;
    gap: var(--space-6);
  }

  .form-actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--space-3);
  }

  @media (min-width: 1400px) {
    .page-content {
      max-width: 1100px;
    }
  }

  @media (max-width: 768px) {
    .page-content {
      padding: var(--space-4);
    }
  }

  @media (max-width: 480px) {
    .page-content {
      padding: var(--space-3);
    }

    .form-actions {
      flex-direction: column-reverse;
    }

    .form-actions .btn {
      width: 100%;
    }
  }
</style>
