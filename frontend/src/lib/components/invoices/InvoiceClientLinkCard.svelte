<script>
  import { invoicesApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';

  /** @type {{ invoice: import('#lib/types.js').Invoice, isQuote: boolean, onupdated?: () => any }} */
  let { invoice, isQuote, onupdated = () => {} } = $props();

  let busy = $state(false);
  let confirmingReplace = $state(false);
  let kind = $derived(isQuote ? 'quote' : 'invoice');
  // Emailed once and moved back to draft still counts as issued.
  let hidden = $derived(invoice.status === 'draft' && !invoice.first_sent_at);

  /** @param {(id: number) => Promise<{ warning: string | null }>} request @param {string} done */
  async function change(request, done) {
    busy = true;
    try {
      const { warning } = await request(invoice.id);
      if (warning) toast.error(warning);
      else toast.success(done);
      await onupdated();
    } catch (error) {
      toast.error(error.message || 'Could not create the link');
    } finally {
      busy = false;
      confirmingReplace = false;
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(invoice.payment_link_url || '');
      toast.success('Client link copied');
    } catch (error) {
      toast.error('Could not copy the link');
    }
  }
</script>

<div class="card">
  <div class="card-header">
    <h2 class="card-title">Client link</h2>
  </div>
  {#if invoice.payment_link_url}
    <p class="link-hint">
      {#if hidden}
        Clients see "Not available yet" until you email this {kind} or mark it as sent.
      {:else if isQuote}
        Your client can read this quote, download the PDF, and accept or decline it.
        Anyone with the link can open it.
      {:else}
        Your client can see this invoice, download the PDF, and pay if online payments are on.
        Anyone with the link can open it.
      {/if}
    </p>
    <div class="link-actions">
      <button type="button" class="btn btn-secondary btn-sm" onclick={copy}>Copy link</button>
      <a
        href={invoice.payment_link_url}
        target="_blank"
        rel="noopener noreferrer"
        class="btn btn-secondary btn-sm"
      >Open</a>
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        disabled={busy}
        onclick={() => (confirmingReplace = true)}
      >Replace link</button>
    </div>
  {:else}
    <p class="link-hint">
      Give your client a private web page for this {kind}, with the PDF
      {isQuote ? 'and buttons to accept or decline it' : 'and a way to pay if online payments are on'}.
    </p>
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      disabled={busy}
      onclick={() => change(invoicesApi.createClientLink, 'Client link created')}
    >
      {busy ? 'Creating...' : 'Create link'}
    </button>
  {/if}
</div>

<ConfirmModal
  show={confirmingReplace}
  title="Replace link"
  message="Create a new link for this {kind}? The old one stops working at once, including in emails and PDFs your client already has, so you will need to send them the new one."
  confirmText="Replace link"
  cancelText="Cancel"
  variant="warning"
  loading={busy}
  onConfirm={() => change(invoicesApi.replaceClientLink, 'Client link replaced')}
  onCancel={() => (confirmingReplace = false)}
/>

<style>
  .link-hint {
    margin: 0 0 var(--space-3);
    color: var(--color-text-secondary);
    font-size: 0.85rem;
    line-height: 1.5;
  }

  .link-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
</style>
