<script>
  import { run, preventDefault } from 'svelte/legacy';

  import { onMount, tick } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { clientsApi, invoicesApi, profileApi } from '#lib/api.js';
  import { buildClientPayload, createClientDraft } from '#lib/clients/config.js';
  import { createLineItem, focusLineItem, lineItemDraft, readLineItems } from '#lib/invoices/lineItems.js';
  import { usesDefaultNotes } from '#lib/invoices/notes.js';
  import { parseJsonArray, stringifyJsonArray } from '#lib/json.js';
  import { localToday, toast } from '#lib/stores.js';
  import { createUnsavedGuard } from '#lib/unsavedGuard.js';
  import Header from '#lib/components/Header.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import ClientQuickCreateModal from '#lib/components/clients/ClientQuickCreateModal.svelte';
  import InvoiceClientDetailsCard from '#lib/components/invoices/InvoiceClientDetailsCard.svelte';
  import InvoiceDocumentTypeCard from '#lib/components/invoices/InvoiceDocumentTypeCard.svelte';
  import InvoiceLineItemsCard from '#lib/components/invoices/InvoiceLineItemsCard.svelte';
  import InvoiceNotesCard from '#lib/components/invoices/InvoiceNotesCard.svelte';
  import InvoicePaymentInstructionsCard from '#lib/components/invoices/InvoicePaymentInstructionsCard.svelte';
  import InvoiceTaxCard from '#lib/components/invoices/InvoiceTaxCard.svelte';

  /**
   * @typedef {{ id: string, name: string, instructions?: string }} PaymentMethod
   * @typedef {{ id: number|string, name?: string, business_name?: string, preferred_currency?: string, payment_terms_days?: number, tax_enabled?: boolean | null, tax_rate?: string|number, tax_name?: string }} ClientSummary
   * @typedef {{ name: string, business_name: string, email: string, phone: string, address_line1: string, city: string, state: string, postal_code: string, payment_terms_days: string | number }} NewClientDraft
   */

  /** @type {ClientSummary[]} */
  let clients = $state([]);
  let profile = $state(/** @type {import('#lib/types.js').BusinessProfile|null} */ (null));
  let loading = $state(true);
  let saving = $state(false);

  /** @type {number|''} */
  let clientId = $state('');
  let issueDate = $state(localToday());
  let paymentTermsDays = $state(30);
  let currencyCode = $state('USD');
  let notes = $state('');
  let useDefaultNotes = $state(true);
  let isQuote = $state(false);
  let clientReference = $state('');
  let showPaymentInstructions = $state(true);
  let invoiceNumberOverride = $state('');
  /** @type {string[]} */
  let selectedPaymentMethods = $state([]);

  let taxEnabled = $state(false);
  let taxRate = $state('');
  let taxName = $state('Tax');

  /** @type {import('#lib/invoices/lineItems.js').LineItemDraft[]} */
  let items = $state([createLineItem()]);

  const guard = createUnsavedGuard(() =>
    JSON.stringify({
      clientId,
      issueDate,
      paymentTermsDays,
      currencyCode,
      notes,
      useDefaultNotes,
      isQuote,
      clientReference,
      showPaymentInstructions,
      invoiceNumberOverride,
      selectedPaymentMethods,
      taxEnabled,
      taxRate,
      taxName,
      items
    })
  );

  let showClientModal = $state(false);
  let clientModalSaving = $state(false);
  let showDiscardModal = $state(false);

  /** @type {NewClientDraft} */
  let newClient = $state({
    name: '',
    business_name: '',
    email: '',
    phone: '',
    address_line1: '',
    city: '',
    state: '',
    postal_code: '',
    payment_terms_days: 30,
  });

  // What a copy (?from=<id>) could not carry over, or that nothing was copied.
  let copyNotice = $state('');
  let copyFailed = $state(false);

  onMount(async () => {
    // In this order: business defaults arriving second would replace the currency and
    // terms of a client preselected by the URL.
    await loadProfile();
    await loadClients();
    const from = page.url.searchParams.get('from');
    if (from) await copyFrom(from);
    loading = false;
    // After the effect applies a preselected client's defaults.
    await tick();
    guard.snapshot();
  });

  async function loadClients() {
    try {
      clients = await clientsApi.list();
      // Preselect a client when arriving from a client page (?client=<id>).
      const requested = page.url.searchParams.get('client');
      if (requested && clients.some((c) => c.id === parseInt(requested))) {
        clientId = Number(requested);
      }
    } catch (error) {
      toast.error(error.message || 'Failed to load clients');
    }
  }

  /** Fill the form from another invoice or quote. Nothing is saved until it is submitted. */
  async function copyFrom(id) {
    let source;
    try {
      source = await invoicesApi.get(encodeURIComponent(id));
    } catch (error) {
      copyFailed = true;
      copyNotice = `Nothing was copied: ${error.message || 'the document could not be loaded'}. If it is in the trash, restore it first and duplicate it again.`;
      return;
    }

    isQuote = source.document_type === 'quote';
    paymentTermsDays = source.payment_terms_days;
    currencyCode = source.currency_code;
    showPaymentInstructions = source.show_payment_instructions !== false;
    selectedPaymentMethods = parseJsonArray(source.selected_payment_methods);
    notes = source.notes || '';
    useDefaultNotes = usesDefaultNotes(source.notes, profile?.default_notes);
    taxEnabled = !!source.tax_enabled;
    if (taxEnabled) {
      taxRate = `${Number(source.tax_rate) || ''}`;
      taxName = source.tax_name || 'Tax';
    }
    if (source.items?.length) items = source.items.map(lineItemDraft);

    copyNotice = `Copied from ${isQuote ? 'quote' : 'invoice'} #${source.invoice_number}. Nothing is saved until you create it.`;
    if (source.client_reference) {
      copyNotice += ` The reference ${source.client_reference} was left out; enter it again if it still applies.`;
    }
    if (clients.some((c) => c.id === source.client_id)) {
      // Counts as applied, or the client's defaults would replace the copied values.
      appliedClientId = source.client_id;
      clientId = source.client_id;
    } else if (source.client_id) {
      copyNotice += ` ${source.client_business || source.client_name} is no longer in your client list. Restore the client from the trash, or choose another client.`;
    }
  }

  async function loadProfile() {
    try {
      const loaded = await profileApi.get();
      profile = loaded;

      // Seed the form from the business defaults.
      if (loaded.default_payment_terms_days != null) paymentTermsDays = loaded.default_payment_terms_days;
      if (loaded.default_currency_code) currencyCode = loaded.default_currency_code;
      if (loaded.default_tax_enabled) taxEnabled = true;
      // Number() drops padding: 10.00 shows as 10.
      taxRate = `${Number(loaded.default_tax_rate) || ''}`;
      if (loaded.default_tax_name) taxName = loaded.default_tax_name;
    } catch (error) {
      console.error('Failed to load profile');
    }
  }

  // Apply client defaults ONLY when the selected client actually changes, so a
  // background clients refresh (or any other reactive recompute) can't clobber
  // values the user has since edited by hand.
  let appliedClientId = null;

  function applyClientDefaults(client) {
    if (!client) {
      appliedClientId = null;
      return;
    }
    if (client.id === appliedClientId) return;
    appliedClientId = client.id;

    if (client.preferred_currency) {
      currencyCode = client.preferred_currency;
    }
    if (client.payment_terms_days != null) {
      paymentTermsDays = client.payment_terms_days;
    }
    // Apply client tax settings only if the client has explicit overrides.
    if (client.tax_enabled !== null && client.tax_enabled !== undefined) {
      taxEnabled = !!client.tax_enabled;
      if (client.tax_rate) {
        taxRate = String(client.tax_rate);
      }
      if (client.tax_name) {
        taxName = client.tax_name;
      }
    }
  }


  async function saveInvoice() {
    if (!clientId) {
      toast.error('Please select a client');
      return;
    }

    const { items: lineItems, error: itemError } = readLineItems(items);
    if (itemError) {
      toast.error(itemError.message);
      focusLineItem(itemError);
      return;
    }

    saving = true;
    try {
      const invoiceData = {
        client_id: Number(clientId),
        issue_date: issueDate || undefined,
        // An emptied number input binds null; 0 is a real value (due on receipt).
        payment_terms_days: paymentTermsDays == null ? undefined : Number(paymentTermsDays),
        currency_code: currencyCode,
        // Blank is sent too: it means the default notes were removed, and leaving them out
        // would print them. Unless they failed to load, when nobody saw them to remove.
        notes: profile || notes ? effectiveNotes : undefined,
        document_type: isQuote ? 'quote' : 'invoice',
        client_reference: clientReference || undefined,
        show_payment_instructions: showPaymentInstructions,
        selected_payment_methods: stringifyJsonArray(selectedPaymentMethods),
        tax_enabled: taxEnabled ? 1 : 0,
        tax_rate: taxEnabled && taxRate ? Number(taxRate) : 0,
        tax_name: taxName || 'Tax',
        items: lineItems,
      };

      if (invoiceNumberOverride.trim()) {
        invoiceData.invoice_number_override = invoiceNumberOverride.trim();
      }

      const invoice = await invoicesApi.create(invoiceData);

      toast.success(isQuote ? 'Quote created successfully' : 'Invoice created successfully');
      guard.allowLeave();
      goto(`/invoices/${invoice.id}`);
    } catch (error) {
      toast.error(error.message || 'Failed to create invoice');
    } finally {
      saving = false;
    }
  }

  function openClientModal() {
    newClient = createClientDraft();
    showClientModal = true;
  }

  function closeClientModal() {
    showClientModal = false;
  }

  async function saveNewClient() {
    if (!newClient.name && !newClient.business_name) {
      toast.error('Please enter a name or business name');
      return;
    }

    clientModalSaving = true;
    try {
      const client = await clientsApi.create(buildClientPayload(newClient));

      toast.success('Client created successfully');
      await loadClients();
      clientId = client.id;
      closeClientModal();
    } catch (error) {
      toast.error(error.message || 'Failed to create client');
    } finally {
      clientModalSaving = false;
    }
  }

  function cancel() {
    showDiscardModal = true;
  }

  function confirmDiscard() {
    showDiscardModal = false;
    guard.allowLeave();
    goto('/invoices');
  }

  let defaultNotesText = $derived(profile?.default_notes || '');
  let effectiveNotes = $derived(useDefaultNotes && defaultNotesText ? defaultNotesText : notes);
  let selectedClient = $derived(clients.find(c => c.id === clientId) || null);
  run(() => {
    applyClientDefaults(selectedClient);
  });

  /** @type {PaymentMethod[]} */
  let availablePaymentMethods = $derived(parseJsonArray(profile?.payment_methods));
</script>

<Header title={isQuote ? "New Quote" : "New Invoice"} subtitle={isQuote ? "Create a new quote" : "Create a new invoice"} />

<div class="page-content">
  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else}
    <form onsubmit={preventDefault(saveInvoice)} class="form-layout">
      {#if copyNotice}
        <p class="copy-notice" class:failed={copyFailed} role={copyFailed ? 'alert' : 'status'}>{copyNotice}</p>
      {/if}

      <InvoiceDocumentTypeCard bind:isQuote />

      <InvoiceClientDetailsCard
        {clients}
        bind:clientId
        bind:issueDate
        bind:paymentTermsDays
        bind:currencyCode
        bind:clientReference
        bind:invoiceNumberOverride
        {isQuote}
        {openClientModal}
      />

      <InvoiceLineItemsCard bind:items {taxEnabled} {taxRate} {taxName} {currencyCode} {clientId} />

      <InvoiceTaxCard
        bind:taxEnabled
        bind:taxRate
        bind:taxName
        checkboxLabel="Apply Tax"
        enabledHint="Tax will be calculated on the subtotal and shown on the invoice."
        disabledHint={profile?.default_tax_enabled
          ? `Enable tax to add a tax line to this invoice. Default tax (${Number(profile.default_tax_rate)}%) is configured in Settings.`
          : 'Enable tax to add a tax line to this invoice.'}
      />

      <InvoicePaymentInstructionsCard
        {availablePaymentMethods}
        bind:selectedPaymentMethods
        bind:showPaymentInstructions
        selectionHint="Select payment methods to include on the PDF. Clients will see instructions for all selected methods."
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
          {saving ? 'Creating...' : (isQuote ? 'Create Quote' : 'Create Invoice')}
        </button>
      </div>
    </form>
  {/if}
</div>

<ConfirmModal
  show={showDiscardModal}
  title="Discard Changes?"
  message="Are you sure you want to discard your changes and return to invoices?"
  confirmText="Discard"
  icon="warning"
  variant="warning"
  onConfirm={confirmDiscard}
  onCancel={() => showDiscardModal = false}
/>

<ClientQuickCreateModal show={showClientModal} saving={clientModalSaving} draft={newClient} close={closeClientModal} save={saveNewClient} />

<style>
  .page-content {
    padding: var(--space-6) var(--space-8);
    max-width: 1000px;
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

  .copy-notice {
    margin: 0;
    padding: var(--space-3) var(--space-4);
    border-radius: var(--radius-md);
    background: var(--color-info-light);
    color: var(--color-info-text);
    overflow-wrap: anywhere;
  }

  .copy-notice.failed {
    background: var(--color-warning-light);
    color: var(--color-warning-text);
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
      min-height: 44px;
    }
  }
</style>
