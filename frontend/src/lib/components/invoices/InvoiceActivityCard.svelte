<script>
  import { onMount } from 'svelte';
  import { invoicesApi } from '#lib/api.js';
  import { describeEvent, hasUnrecordedPast, paymentDay } from '#lib/invoices/activity.js';
  import { formatDateTime } from '#lib/stores.js';

  const FIRST = 6;

  /** @type {{ invoice: import('#lib/types.js').Invoice }} */
  let { invoice } = $props();

  let events = $state(/** @type {import('#lib/types.js').InvoiceEvent[] | null} */ (null));
  let failed = $state(false);
  let showAll = $state(false);

  let latestRequest = 0;

  // Called by the page through bind:this after anything that adds to the history.
  export async function reload() {
    const request = ++latestRequest;
    try {
      const loaded = await invoicesApi.events(invoice.id);
      if (request !== latestRequest) return;
      events = loaded;
      failed = false;
    } catch {
      if (request === latestRequest) failed = true;
    }
  }

  onMount(reload);

  let shown = $derived(showAll ? events || [] : (events || []).slice(0, FIRST));
</script>

<section class="card" aria-labelledby="activity-title">
  <div class="card-header">
    <h2 class="card-title" id="activity-title">Activity</h2>
  </div>

  {#if failed}
    <p class="note">Couldn't load the activity.</p>
    <button type="button" class="btn btn-secondary btn-sm mt-2" onclick={reload}>Retry</button>
  {:else if events}
    <ul class="events" id="activity-list">
      {#each shown as event (event.id)}
        {@const receivedOn = paymentDay(event)}
        <li>
          <span class="what" class:text-danger={event.type === 'email_failed'}>{describeEvent(event)}</span>
          <span class="note">
            {#if event.type === 'email_failed' && event.detail.recipient}To {event.detail.recipient},{/if}
            <time datetime={event.created_at}>{formatDateTime(event.created_at)}</time>{#if receivedOn}, received {receivedOn}{/if}
          </span>
        </li>
      {/each}
    </ul>
    {#if events.length > FIRST}
      <button
        type="button"
        class="btn btn-ghost btn-sm mt-2"
        aria-expanded={showAll}
        aria-controls="activity-list"
        onclick={() => (showAll = !showAll)}
      >
        {showAll ? 'Show fewer' : `Show all ${events.length}`}
      </button>
    {/if}
    {#if hasUnrecordedPast(invoice, events)}
      <p class="note mt-4">Emails sent before the app kept this history are not listed.</p>
    {/if}
  {/if}
</section>

<style>
  .events {
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .events li {
    display: flex;
    flex-direction: column;
  }

  .what {
    font-size: var(--text-base);
    line-height: 1.45;
    overflow-wrap: anywhere;
  }

  .note {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
    overflow-wrap: anywhere;
  }
</style>
