<script>
  import { emailApi, invoicesApi } from '#lib/api.js';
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

  // Called by the page through bind:this.
  export async function open() {
    show = true;
    emailLoading = true;
    emailRecipient = '';
    lastSent = null;

    try {
      const [preview, events] = await Promise.all([
        emailApi.previewEmail(invoiceId, {}),
        // Only warns about sending twice, so it must not stop the first send.
        invoicesApi.events(invoiceId).catch(() => [])
      ]);
      lastSent = events.find((event) => event.type === 'emailed') || null;
      // The address the server itself would use, which may be newer than the invoice's copy.
      emailRecipient = preview.recipient_email || '';
      emailSubject = preview.subject;
      emailBody = preview.body;
    } catch (error) {
      toast.error(error.message || 'Failed to load email preview');
      show = false;
    } finally {
      emailLoading = false;
    }
  }

  function cancel() {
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

    emailSending = true;
    try {
      await emailApi.sendInvoice(invoiceId, {
        recipient_email: emailRecipient,
        subject: emailSubject,
        body: emailBody
      });
      toast.success('Email sent successfully');
      cancel();
      await onattempt();
    } catch (error) {
      toast.error(error.message || 'Failed to send email');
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
