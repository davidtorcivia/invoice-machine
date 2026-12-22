<script>
  import { onDestroy } from 'svelte';
  import { emailApi, invoicesApi } from '#lib/api.js';
  import { announceSent, lastEmail } from '#lib/invoices/activity.js';
  import { toast } from '#lib/stores.js';
  import SendInvoiceEmailModal from './SendInvoiceEmailModal.svelte';

  /** `onattempt` also runs after a failed send: that is logged on the invoice too. */
  let { invoiceId, documentLabel, onattempt = () => {} } = $props();

  let show = $state(false);
  let emailLoading = $state(false);
  let emailSending = $state(false);
  let emailRecipient = $state('');
  let emailSubject = $state('');
  let emailBody = $state('');
  let lastSent = $state(/** @type {import('#lib/types.js').InvoiceEvent | null} */ (null));

  // What the open dialog is about. `invoiceId` may change under it, and a preview may
  // arrive after its dialog was closed and another opened: either would mail one
  // client's document to another.
  let targetId = $state(/** @type {number | string} */ (''));
  let openSeq = 0;
  onDestroy(() => (openSeq += 1));

  // Called by the page through bind:this.
  export async function open() {
    const seq = ++openSeq;
    const id = invoiceId;
    targetId = id;
    show = true;
    emailLoading = true;
    emailRecipient = '';
    lastSent = null;

    try {
      const [preview, events] = await Promise.all([
        emailApi.previewEmail(id, {}),
        // Only warns about sending twice, so it must not stop the first send.
        invoicesApi.events(id).catch(() => [])
      ]);
      if (seq !== openSeq) return;
      lastSent = lastEmail(events);
      // The address the server itself would use, which may be newer than the invoice's copy.
      emailRecipient = preview.recipient_email || '';
      emailSubject = preview.subject;
      emailBody = preview.body;
    } catch (error) {
      if (seq !== openSeq) return;
      toast.error(error.message || 'Failed to load email preview');
      show = false;
    } finally {
      if (seq === openSeq) emailLoading = false;
    }
  }

  function cancel() {
    openSeq += 1;
    show = false;
    emailSubject = '';
    emailBody = '';
    emailRecipient = '';
  }

  async function confirm() {
    if (!emailRecipient) {
      toast.error('Recipient email is required');
      return;
    }

    const id = targetId;
    emailSending = true;
    try {
      const result = await emailApi.sendInvoice(id, {
        recipient_email: emailRecipient,
        subject: emailSubject,
        body: emailBody
      });
      announceSent('Emailed', result, emailRecipient);
      cancel();
      await onattempt();
    } catch (error) {
      toast.error(error.message || 'Failed to send email');
      // The dialog stays open, so it has to say when that try may have arrived after all.
      lastSent = lastEmail(await invoicesApi.events(id).catch(() => [])) || lastSent;
      await onattempt();
    } finally {
      emailSending = false;
    }
  }
</script>

<SendInvoiceEmailModal
  {show}
  {documentLabel}
  {emailLoading}
  {emailSending}
  {lastSent}
  bind:emailRecipient
  bind:emailSubject
  bind:emailBody
  oncancel={cancel}
  onconfirm={confirm}
/>
