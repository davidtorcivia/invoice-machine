<script>
  import { request } from '#lib/api.js';
  import { formatCurrency, formatDate } from '#lib/stores.js';

  /** @type {{ invoice: import('#lib/types.js').Invoice }} */
  let { invoice } = $props();

  let events = $state(/** @type {any[]} */ ([]));

  // The answer itself is on the quote. Its history holds the amount it was given for,
  // the client's reason, and any answer an edit has since withdrawn.
  $effect(() => {
    const id = invoice.id;
    // Read so that saving the quote reloads the history too.
    void invoice.updated_at;
    request(`/invoices/${id}/events`)
      .then((loaded) => {
        if (id === invoice.id) events = loaded;
      })
      .catch(() => (events = []));
  });

  let latest = $derived(events.find((event) => event.type.startsWith('quote_')));
  let answered = $derived(!!invoice.quote_response);
  let accepted = $derived(invoice.quote_response === 'accepted');
  let detail = $derived(answered ? latest?.detail : null);
  let withdrawn = $derived(!answered && latest?.type === 'quote_response_cleared' ? latest.detail : null);
</script>

{#if answered}
  <div class="response" class:accepted role="status">
    <p class="headline">
      {accepted ? `Accepted by ${invoice.quote_responded_name}` : 'Declined by the client'}
      on {formatDate(invoice.quote_responded_at)}{#if accepted && detail?.total}{' '}for {formatCurrency(detail.total, detail.currency_code)}{/if}
    </p>
    {#if detail?.reason}
      <p class="reason">{detail.reason}</p>
    {/if}
    <p class="note">Changing the line items or tax withdraws this answer.</p>
  </div>
{:else if withdrawn}
  <div class="response" role="status">
    <p class="headline">
      This quote changed after {withdrawn.name || 'the client'} {withdrawn.response} it
    </p>
    <p class="note">That answer no longer counts. Send the quote again to get a new one.</p>
  </div>
{/if}

<style>
  .response {
    margin-top: var(--space-4);
    padding: var(--space-4) var(--card-padding);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border);
    border-left: 4px solid var(--color-text-tertiary);
    border-radius: var(--radius-lg);
    overflow-wrap: anywhere;
  }

  .accepted {
    border-left-color: var(--color-success);
  }

  p {
    margin: 0;
  }

  .headline {
    font-weight: 600;
    color: var(--color-text);
  }

  .reason {
    margin-top: var(--space-1);
    white-space: pre-line;
    color: var(--color-text);
  }

  .note {
    margin-top: var(--space-1);
    font-size: 0.8125rem;
    color: var(--color-text-secondary);
  }
</style>
