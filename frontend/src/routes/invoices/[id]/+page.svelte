<script>
  import { onDestroy, onMount } from 'svelte';
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { invoicesApi, paymentsApi } from '#lib/api.js';
  import { formatCurrency, localToday, toast } from '#lib/stores.js';
  import Header from '#lib/components/Header.svelte';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import InvoiceActivityCard from '#lib/components/invoices/InvoiceActivityCard.svelte';
  import InvoiceClientCard from '#lib/components/invoices/InvoiceClientCard.svelte';
  import InvoiceConversionLinkCard from '#lib/components/invoices/InvoiceConversionLinkCard.svelte';
  import InvoiceDetailHeader from '#lib/components/invoices/InvoiceDetailHeader.svelte';
  import InvoiceEmailSender from '#lib/components/invoices/InvoiceEmailSender.svelte';
  import InvoiceLineItemsSummaryCard from '#lib/components/invoices/InvoiceLineItemsSummaryCard.svelte';
  import InvoiceClientLinkCard from '#lib/components/invoices/InvoiceClientLinkCard.svelte';
  import InvoicePaymentsCard from '#lib/components/invoices/InvoicePaymentsCard.svelte';
  import InvoiceReminderSender from '#lib/components/invoices/InvoiceReminderSender.svelte';
  import InvoiceSidebarDetailsCard from '#lib/components/invoices/InvoiceSidebarDetailsCard.svelte';
  import InvoiceStatusBanner from '#lib/components/invoices/InvoiceStatusBanner.svelte';
  import QuoteResponseCard from '#lib/components/invoices/QuoteResponseCard.svelte';
  import RecordPaymentModal from '#lib/components/invoices/RecordPaymentModal.svelte';

  // Fixed for this page's lifetime: +layout.svelte starts the next invoice afresh, and a
  // request still running when the user moves on must not pick up the new id.
  const invoiceId = page.params.id || '';

  let left = false;
  onDestroy(() => (left = true));

  let invoice = $state(/** @type {import('#lib/types.js').Invoice|null} */ (null));
  let items = $state([]);
  let loading = $state(true);
  let generatingPdf = $state(false);
  let showDeleteModal = $state(false);
  let deleting = $state(false);
  let showConvertModal = $state(false);
  let converting = $state(false);
  let emailSender = $state(/** @type {any} */ (null));
  let reminderSender = $state(/** @type {any} */ (null));
  let activityCard = $state(/** @type {any} */ (null));
  let payments = $state([]);
  let showRecordPaymentModal = $state(false);
  let savingPayment = $state(false);
  let paymentsBusy = $state(false);
  let deletePaymentTarget = $state(/** @type {any} */ (null));
  let savingStatus = $state(false);
  let pickedStatus = $state('');

  async function loadInvoice() {
    // A refresh keeps the page up: swapping it for a spinner would lose the scroll
    // position and the focused control.
    if (!invoice) loading = true;
    try {
      const data = await invoicesApi.get(invoiceId);
      invoice = data;
      items = data.items || [];
      // Not there yet on the first load, when the card loads itself.
      activityCard?.reload();
      await loadPayments();
    } catch (error) {
      if (!left) toast.error(error.message || 'Failed to load invoice');
    } finally {
      loading = false;
    }
  }

  async function loadPayments() {
    // Quotes are not owed, so they carry no payment ledger.
    if (isQuote) {
      payments = [];
      return;
    }
    try {
      const data = await paymentsApi.list(invoiceId);
      payments = data.payments || [];
      if (invoice) {
        invoice = { ...invoice, amount_paid: data.amount_paid, amount_due: data.amount_due };
      }
    } catch (error) {
      payments = [];
    }
  }

  async function savePayment(detail) {
    savingPayment = true;
    try {
      await paymentsApi.record(invoiceId, detail);
      toast.success('Payment recorded');
      showRecordPaymentModal = false;
      await loadInvoice();
    } catch (error) {
      toast.error(error.message || 'Failed to record payment');
    } finally {
      savingPayment = false;
    }
  }

  async function confirmDeletePayment() {
    if (!deletePaymentTarget) return;
    paymentsBusy = true;
    try {
      await paymentsApi.delete(deletePaymentTarget.id);
      toast.success('Payment deleted');
      await loadInvoice();
    } catch (error) {
      toast.error(error.message || 'Failed to delete payment');
    } finally {
      paymentsBusy = false;
      deletePaymentTarget = null;
    }
  }

  async function generatePdf() {
    generatingPdf = true;
    // Opened before the await: popup blockers only allow window.open inside the click.
    const pdfWindow = window.open('', '_blank');
    try {
      await invoicesApi.generatePdf(invoiceId);
      toast.success('PDF generated successfully');
      if (pdfWindow) pdfWindow.location.href = invoicesApi.getPdfUrl(invoiceId);
    } catch (error) {
      pdfWindow?.close();
      toast.error(error.message || 'Failed to generate PDF');
    } finally {
      generatingPdf = false;
    }
  }

  function downloadPdf() {
    window.open(invoicesApi.getPdfUrl(invoiceId), '_blank');
  }

  async function updateStatus(status) {
    if (savingStatus) return;
    savingStatus = true;
    try {
      await invoicesApi.update(invoiceId, { status });
      toast.success(`${documentLabel} marked as ${status}`);
      await loadInvoice();
    } catch (error) {
      toast.error(error.message || 'Failed to update status');
    } finally {
      savingStatus = false;
    }
  }

  // A focused select changes on every arrow key, so passing over Paid would record a
  // payment. The buttons beside it are deliberate and are not confirmed.
  function pickStatus(status) {
    if (status === invoice?.status) return;
    if (['paid', 'cancelled'].includes(status) || invoice?.status === 'paid') {
      pickedStatus = status;
    } else {
      updateStatus(status);
    }
  }

  function describePickedStatus() {
    const change = `Mark ${documentLabel.toLowerCase()} #${invoice?.invoice_number} as ${pickedStatus}?`;
    if (pickedStatus === 'paid' && Number(invoice?.amount_due) > 0) {
      return `${change} This records a payment of ${formatCurrency(invoice?.amount_due, invoice?.currency_code)} received today.`;
    }
    if (invoice?.status === 'paid' && payments.some((payment) => payment.method === 'system_mark_paid')) {
      return `${change} The payment added when it was marked paid will be removed. Payments you recorded yourself are kept.`;
    }
    return change;
  }

  async function confirmPickedStatus() {
    await updateStatus(pickedStatus);
    pickedStatus = '';
  }

  function openDeleteModal() {
    showDeleteModal = true;
  }

  async function confirmDelete() {
    deleting = true;
    try {
      await invoicesApi.delete(invoiceId);
      toast.success(`${documentLabel} moved to trash`);
      if (!left) goto('/invoices');
    } catch (error) {
      toast.error(error.message || `Failed to delete ${documentLabel.toLowerCase()}`);
    } finally {
      deleting = false;
    }
  }

  function cancelDelete() {
    showDeleteModal = false;
  }

  function openConvertModal() {
    showConvertModal = true;
  }

  async function confirmConvert() {
    converting = true;
    try {
      // Creates a linked invoice and leaves the quote intact, so there is still
      // a record of exactly what the client accepted.
      const created = await invoicesApi.convertQuote(invoiceId);
      toast.success(`Created invoice ${created.invoice_number}`);
      if (!left) await goto(`/invoices/${created.id}`);
    } catch (error) {
      toast.error(error.message || 'Failed to convert quote');
    } finally {
      converting = false;
      showConvertModal = false;
    }
  }

  function cancelConvert() {
    showConvertModal = false;
  }

  onMount(loadInvoice);

  let isQuote = $derived(invoice?.document_type === 'quote');
  let documentLabel = $derived(isQuote ? 'Quote' : 'Invoice');
  let canRemind = $derived(
    !!invoice &&
      !isQuote &&
      ['sent', 'overdue'].includes(invoice.status) &&
      Number(invoice.amount_due) > 0 &&
      (invoice.is_overdue || (!!invoice.due_date && invoice.due_date <= localToday()))
  );
</script>

<Header title={invoice ? `${documentLabel} #${invoice.invoice_number}` : 'Invoice'} />

<div class="page-content">
  {#if loading}
    <div class="loading-container">
      <div class="spinner"></div>
    </div>
  {:else if invoice}
    <InvoiceDetailHeader
      {invoiceId}
      {invoice}
      {documentLabel}
      {generatingPdf}
      ongeneratepdf={generatePdf}
      ondownloadpdf={downloadPdf}
      onsendemail={() => emailSender?.open()}
      onsendreminder={canRemind ? () => reminderSender?.open() : undefined}
    />

    <div class="invoice-layout">
      <div class="invoice-lead">
        <InvoiceStatusBanner
          {invoice}
          {isQuote}
          busy={savingStatus}
          onstatuschange={updateStatus}
          onstatuspick={pickStatus}
          onconvert={openConvertModal}
          ondelete={openDeleteModal}
        />
        {#if isQuote}
          <QuoteResponseCard {invoice} />
        {/if}
      </div>

      <div class="invoice-sidebar">
        {#if !isQuote}
          <InvoicePaymentsCard
            {payments}
            currencyCode={invoice.currency_code}
            total={invoice.total}
            amountPaid={invoice.amount_paid}
            amountDue={invoice.amount_due}
            busy={paymentsBusy}
            onrecord={() => (showRecordPaymentModal = true)}
            ondelete={(detail) => (deletePaymentTarget = detail)}
          />
        {/if}

        <InvoiceClientLinkCard {invoice} {isQuote} onupdated={loadInvoice} />

        <div class="invoice-meta">
          <InvoiceActivityCard bind:this={activityCard} {invoice} />
          <InvoiceSidebarDetailsCard {invoice} {documentLabel} {isQuote} />
          <InvoiceConversionLinkCard {invoice} />
        </div>
      </div>

      <div class="invoice-main">
        <InvoiceClientCard {invoice} />
        <InvoiceLineItemsSummaryCard {invoice} {items} />

        {#if invoice.notes}
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Notes</h3>
            </div>
            <p class="notes-text">{invoice.notes}</p>
          </div>
        {/if}
      </div>
    </div>
  {:else}
    <div class="error-state">
      <p class="error-title">This {documentLabel.toLowerCase()} could not be loaded.</p>
      <p class="error-hint">It may have been deleted, or the connection failed.</p>
      <div class="error-actions">
        <button class="btn btn-secondary" onclick={loadInvoice}>Retry</button>
        <button class="btn btn-primary" onclick={() => goto('/invoices')}>Back to Invoices</button>
      </div>
    </div>
  {/if}
</div>

<ConfirmModal
  show={showDeleteModal}
  title="Delete {documentLabel}"
  message="Move {documentLabel.toLowerCase()} #{invoice?.invoice_number} to trash? You can restore it later from the Trash."
  confirmText="Delete"
  cancelText="Cancel"
  variant="danger"
  icon="trash"
  loading={deleting}
  onConfirm={confirmDelete}
  onCancel={cancelDelete}
/>

<ConfirmModal
  show={!!pickedStatus}
  title="Change status"
  message={describePickedStatus()}
  confirmText="Mark as {pickedStatus}"
  cancelText="Cancel"
  variant={pickedStatus === 'paid' ? 'primary' : 'warning'}
  icon={pickedStatus === 'paid' ? 'check' : 'warning'}
  loading={savingStatus}
  onConfirm={confirmPickedStatus}
  onCancel={() => (pickedStatus = '')}
/>

<ConfirmModal
  show={showConvertModal}
  title="Convert to Invoice"
  message="Create an invoice from quote {invoice?.invoice_number}? The quote is kept as a record of what was accepted, and the new invoice is linked to it."
  confirmText="Create invoice"
  cancelText="Cancel"
  variant="primary"
  icon="check"
  loading={converting}
  onConfirm={confirmConvert}
  onCancel={cancelConvert}
/>

<RecordPaymentModal
  open={showRecordPaymentModal}
  currencyCode={invoice?.currency_code || 'USD'}
  amountDue={invoice?.amount_due || '0'}
  saving={savingPayment}
  onsave={savePayment}
  oncancel={() => (showRecordPaymentModal = false)}
/>

<ConfirmModal
  show={!!deletePaymentTarget}
  title="Delete payment"
  message="Delete this payment? The invoice balance will be recalculated, and a fully paid invoice will revert to unpaid."
  confirmText="Delete"
  cancelText="Cancel"
  variant="danger"
  icon="trash"
  loading={paymentsBusy}
  onConfirm={confirmDeletePayment}
  onCancel={() => (deletePaymentTarget = null)}
/>

<InvoiceEmailSender
  bind:this={emailSender}
  {invoiceId}
  {documentLabel}
  onattempt={loadInvoice}
/>

<InvoiceReminderSender bind:this={reminderSender} {invoice} onattempt={loadInvoice} />

<style>
  .page-content {
    padding: var(--space-8);
    max-width: 1400px;
  }

  .loading-container {
    display: flex;
    justify-content: center;
    padding: var(--space-12);
  }

  .error-state {
    text-align: center;
    padding: var(--space-12);
  }

  .error-title {
    font-size: 1.125rem;
    font-weight: 600;
    color: var(--color-text);
    margin: 0 0 var(--space-2);
  }

  .error-hint {
    color: var(--color-text-secondary);
    margin: 0 0 var(--space-6);
  }

  .error-actions {
    display: flex;
    gap: var(--space-3);
    justify-content: center;
  }

  .spinner {
    width: 32px;
    height: 32px;
    border: 3px solid var(--color-border);
    border-top-color: var(--color-primary);
    border-radius: 50%;
    animation: spin 0.75s linear infinite;
  }

  .invoice-layout {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 320px;
    grid-template-rows: auto 1fr;
    grid-template-areas:
      'lead sidebar'
      'main sidebar';
    gap: var(--space-6);
  }

  .invoice-lead {
    grid-area: lead;
  }

  .invoice-main {
    grid-area: main;
    display: flex;
    flex-direction: column;
    gap: var(--space-6);
  }

  .invoice-sidebar {
    grid-area: sidebar;
  }

  .invoice-sidebar,
  .invoice-meta {
    display: flex;
    flex-direction: column;
    gap: var(--space-6);
  }

  .notes-text {
    white-space: pre-line;
    overflow-wrap: anywhere;
    color: var(--color-text-secondary);
    line-height: 1.6;
  }

  @media (max-width: 1024px) {
    /* What is owed and how to settle it come first; the reference details go last. */
    .invoice-layout {
      display: flex;
      flex-direction: column;
    }

    .invoice-sidebar {
      display: contents;
    }

    .invoice-meta {
      order: 1;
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
  }

  @keyframes spin {
    to { transform: rotate(360deg); }
  }
</style>
