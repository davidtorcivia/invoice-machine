<script>
  import { onDestroy, tick } from 'svelte';
  import { goto } from '$app/navigation';
  import { emailApi, invoicesApi } from '#lib/api.js';
  import { announceSent } from '#lib/invoices/activity.js';
  import { formatCurrency, toast } from '#lib/stores.js';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';
  import Icon from '#lib/components/Icons.svelte';
  import InvoiceEmailSender from '#lib/components/invoices/InvoiceEmailSender.svelte';

  /** @typedef {import('#lib/types.js').AttentionItem} AttentionItem */

  /**
   * @typedef {Object} Props
   * @property {AttentionItem[]} [items]
   * @property {number} [total] every match, which may be more than the items
   * @property {() => Promise<void>} [onchanged] reload the dashboard
   */

  /** @type {Props} */
  let { items = [], total = 0, onchanged = async () => {} } = $props();

  // Enough for a normal week without pushing the rest of the page out of sight.
  const FIRST = 8;

  /** @type {Record<string, { label: string, badge: string }>} */
  const KINDS = {
    payment_unrecorded: { label: 'Check payment', badge: 'badge-overdue' },
    email_failed: { label: 'Email failed', badge: 'badge-overdue' },
    quote_accepted: { label: 'Quote accepted', badge: 'badge-paid' },
    overdue: { label: 'Overdue', badge: 'badge-overdue' },
    overdue_no_email: { label: 'Overdue', badge: 'badge-overdue' },
    draft: { label: 'Draft', badge: 'badge-draft' },
    quote_no_response: { label: 'Quote waiting', badge: 'badge-sent' },
    quote_declined: { label: 'Quote declined', badge: 'badge-draft' }
  };

  let showAll = $state(false);
  let shown = $derived(showAll ? items : items.slice(0, FIRST));

  let confirming = $state(/** @type {AttentionItem | null} */ (null));
  let working = $state(false);
  let emailing = $state(/** @type {AttentionItem | null} */ (null));
  let emailSender = $state(/** @type {any} */ (null));
  let actedOn = { id: 0, index: 0 };

  let left = false;
  onDestroy(() => (left = true));

  /** @type {HTMLElement | undefined} */
  let panel = $state();

  /** @param {AttentionItem} item */
  function actionLabel(item) {
    return (
      {
        send_reminder: item.kind === 'email_failed' ? 'Retry' : 'Send reminder',
        send_email: 'Retry',
        follow_up: 'Follow up',
        convert: 'Convert to invoice',
        add_email: 'Add email',
        review: 'Review'
      }[item.action] || (item.in_trash ? 'Open trash' : 'Open')
    );
  }

  /** A document in the trash has no page until it is restored. @param {AttentionItem} item */
  const documentHref = (item) => (item.in_trash ? '/trash' : `/invoices/${item.invoice_id}`);

  /** Actions that only go somewhere are links. @param {AttentionItem} item */
  function actionHref(item) {
    if (item.action === 'add_email') return `/clients/${item.client_id}/edit`;
    if (['review', 'open'].includes(item.action)) return documentHref(item);
    return null;
  }

  /** @param {AttentionItem} item @param {number} index */
  async function act(item, index) {
    actedOn = { id: item.invoice_id, index };
    if (item.action === 'follow_up') {
      // Nudging a client about a quote takes a few words of your own, so show the message.
      emailing = item;
      await tick();
      emailSender?.open();
    } else {
      confirming = item;
    }
  }

  /** @param {AttentionItem | null} item */
  function confirmation(item) {
    if (!item) return { title: '', message: '', confirmText: '' };
    const document = `${item.document_type} #${item.invoice_number}`;
    const amount = formatCurrency(item.amount, item.currency_code);
    if (item.action === 'convert') {
      return {
        title: 'Convert to invoice',
        message: `Create an invoice for ${amount} from ${document}? The quote is kept as a record of what was accepted.`,
        confirmText: 'Create invoice'
      };
    }
    if (item.action === 'send_reminder') {
      const lateness = item.kind === 'overdue' ? ` ${item.reason}.` : '';
      return {
        title: 'Send reminder',
        message: `Email a payment reminder for ${document} to ${item.recipient_email}? ${amount} is still due.${lateness}`,
        confirmText: 'Send reminder'
      };
    }
    return {
      title: 'Send again',
      message: `Email ${document} to ${item.recipient_email}? It goes out with your standard message.`,
      confirmText: 'Send email'
    };
  }

  async function confirm() {
    const item = confirming;
    if (!item) return;
    working = true;
    try {
      if (item.action === 'convert') {
        const created = await invoicesApi.convertQuote(item.invoice_id);
        toast.success(`Created invoice ${created.invoice_number}`);
        if (!left) await goto(`/invoices/${created.id}`);
        return;
      }
      if (item.action === 'send_reminder') {
        announceSent('Reminder sent', await emailApi.sendReminder(item.invoice_id), item.recipient_email);
      } else {
        announceSent('Emailed', await emailApi.sendInvoice(item.invoice_id), item.recipient_email);
      }
    } catch (error) {
      toast.error(error.message || 'That did not work. Try again.');
    } finally {
      working = false;
      confirming = null;
    }
    await refresh();
  }

  async function refresh() {
    await onchanged();
    await tick();
    // The dialog gives focus back to the button that opened it, but its row may have
    // moved or gone, which would send a keyboard user to the top of the page. The row
    // after a finished one takes its place.
    if (document.activeElement !== document.body) return;
    const actions = /** @type {HTMLElement[]} */ ([...(panel?.querySelectorAll('.action') || [])]);
    const same = actions.find((action) => action.dataset.invoice === String(actedOn.id));
    (same || actions[Math.min(actedOn.index, actions.length - 1)] || panel)?.focus();
  }

  let dialog = $derived(confirmation(confirming));
</script>

{#if items.length === 0}
  <section class="quiet" bind:this={panel} tabindex="-1" aria-label="Needs attention">
    <Icon name="check" size="sm" />
    Nothing needs attention
  </section>
{:else}
  <section class="card" bind:this={panel} tabindex="-1" aria-labelledby="attention-title">
    <div class="card-header">
      <h2 class="card-title" id="attention-title">Needs attention <span class="count num">{total}</span></h2>
    </div>

    <ul id="attention-list">
      {#each shown as item, index (item.invoice_id)}
        {@const label = actionLabel(item)}
        {@const href = actionHref(item)}
        {@const name = item.client_name || 'No client'}
        <li class="row">
          <a class="client" href={documentHref(item)}>{name}</a>
          <span class="amount num">{formatCurrency(item.amount, item.currency_code)}</span>
          <span class="meta"><span class="num">#{item.invoice_number}</span> &middot; {item.reason}</span>
          <span class="badge {KINDS[item.kind]?.badge || 'badge-draft'}">{KINDS[item.kind]?.label || 'To do'}</span>
          {#if href}
            <a
              class="btn btn-secondary btn-sm action"
              data-invoice={item.invoice_id}
              {href}
              aria-label="{label}: {name} #{item.invoice_number}"
            >
              {label}
            </a>
          {:else}
            <button
              type="button"
              class="btn btn-secondary btn-sm action"
              data-invoice={item.invoice_id}
              aria-label="{label}: {name} #{item.invoice_number}"
              onclick={() => act(item, index)}
            >
              {label}
            </button>
          {/if}
        </li>
      {/each}
    </ul>

    {#if items.length > FIRST || total > items.length}
      <div class="more">
        {#if items.length > FIRST}
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            aria-expanded={showAll}
            aria-controls="attention-list"
            onclick={() => (showAll = !showAll)}
          >
            {showAll ? 'Show fewer' : `Show ${items.length - FIRST} more`}
          </button>
        {/if}
        {#if total > items.length}
          <span class="meta">These are the {items.length} most pressing of {total}.</span>
        {/if}
      </div>
    {/if}
  </section>
{/if}

<ConfirmModal
  show={!!confirming}
  title={dialog.title}
  message={dialog.message}
  confirmText={dialog.confirmText}
  variant="primary"
  icon={confirming?.action === 'convert' ? 'check' : 'mail'}
  loading={working}
  onConfirm={confirm}
  onCancel={() => (confirming = null)}
/>

<InvoiceEmailSender
  bind:this={emailSender}
  invoiceId={emailing?.invoice_id}
  documentLabel={emailing?.document_type === 'quote' ? 'Quote' : 'Invoice'}
  onattempt={refresh}
/>

<style>
  .quiet {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-base);
    color: var(--color-text-secondary);
  }

  .card-header {
    margin-bottom: 0;
    border-bottom: 0;
  }

  .count {
    margin-left: var(--space-1);
    font-weight: 500;
    color: var(--color-text-secondary);
  }

  ul {
    /* The sidebar takes a varying share of the window, so the rows go by their own width. */
    container-type: inline-size;
    list-style: none;
    margin: 0 calc(var(--card-padding) * -1);
  }

  ul:last-child {
    margin-bottom: calc(var(--card-padding) * -1);
  }

  .row {
    position: relative;
    display: grid;
    grid-template-columns: 7.5rem minmax(0, 1fr) auto 9.5rem;
    grid-template-areas:
      'badge client amount action'
      'badge meta   amount action';
    align-items: center;
    column-gap: var(--space-4);
    padding: var(--space-3) var(--card-padding);
    border-top: 1px solid var(--color-border-light);
  }

  .row:hover {
    background: var(--color-bg-hover);
  }

  .client {
    grid-area: client;
    font-weight: 500;
    color: var(--color-text);
    overflow-wrap: anywhere;
  }

  /* The whole row opens the document, as one link; the action sits above it. */
  .client::after {
    content: '';
    position: absolute;
    inset: 0;
  }

  .action {
    grid-area: action;
    position: relative;
    justify-self: end;
  }

  .amount {
    grid-area: amount;
    justify-self: end;
    font-weight: 600;
    white-space: nowrap;
  }

  .row .meta {
    grid-area: meta;
  }

  .meta {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
    overflow-wrap: anywhere;
  }

  .badge {
    grid-area: badge;
    justify-self: start;
    text-transform: none;
  }

  .more {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
    margin: 0 calc(var(--card-padding) * -1);
    padding: var(--space-3) var(--card-padding) 0;
    border-top: 1px solid var(--color-border-light);
  }

  @container (max-width: 640px) {
    .row {
      grid-template-columns: minmax(0, 1fr) auto;
      grid-template-areas:
        'client amount'
        'meta   meta'
        'badge  action';
      row-gap: var(--space-1);
    }

    .action {
      margin-top: var(--space-1);
    }
  }
</style>
