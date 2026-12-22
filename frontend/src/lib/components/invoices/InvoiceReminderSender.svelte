<script>
  import { onDestroy } from 'svelte';
  import { emailApi } from '#lib/api.js';
  import { announceSent } from '#lib/invoices/activity.js';
  import { formatCurrency, formatDate, toast } from '#lib/stores.js';
  import ConfirmModal from '#lib/components/ConfirmModal.svelte';

  /** `onattempt` also runs after a failed send: that is logged on the invoice too. */
  let { invoice, onattempt = () => {} } = $props();

  let recipient = $state('');
  let sending = $state(false);
  let opening = false;
  let gone = false;
  onDestroy(() => (gone = true));

  // Called by the page through bind:this.
  export async function open() {
    if (opening) return;
    opening = true;
    try {
      // The address the server would use, which may be newer than the invoice's copy.
      const preview = await emailApi.previewEmail(invoice.id, {});
      if (gone) return;
      recipient = preview.recipient_email || '';
      if (!recipient) toast.error('This client has no email address. Add one, then send the reminder.');
    } catch (error) {
      if (!gone) toast.error(error.message || 'Failed to prepare the reminder');
    } finally {
      opening = false;
    }
  }

  async function confirm() {
    sending = true;
    try {
      announceSent('Reminder sent', await emailApi.sendReminder(invoice.id), recipient);
    } catch (error) {
      toast.error(error.message || 'Failed to send the reminder');
    } finally {
      sending = false;
      recipient = '';
      await onattempt();
    }
  }

  let message = $derived(
    `Email a payment reminder for invoice #${invoice?.invoice_number} to ${recipient}? ` +
      `${formatCurrency(invoice?.amount_due, invoice?.currency_code)} is still due.` +
      (invoice?.last_reminder_sent_at
        ? ` The last reminder went out on ${formatDate(invoice.last_reminder_sent_at)}.`
        : '')
  );
</script>

<ConfirmModal
  show={!!recipient}
  title="Send reminder"
  {message}
  confirmText="Send reminder"
  variant="primary"
  icon="mail"
  loading={sending}
  onConfirm={confirm}
  onCancel={() => (recipient = '')}
/>
