<script>
  import { emailApi } from '#lib/api.js';
  import { toast } from '#lib/stores.js';
  import SendInvoiceEmailModal from './SendInvoiceEmailModal.svelte';

  let { invoiceId, documentLabel, onsent = () => {} } = $props();

  let show = $state(false);
  let emailLoading = $state(false);
  let emailSending = $state(false);
  let emailRecipient = $state('');
  let emailSubject = $state('');
  let emailBody = $state('');

  // Called by the page through bind:this.
  export async function open() {
    show = true;
    emailLoading = true;
    emailRecipient = '';

    try {
      const preview = await emailApi.previewEmail(invoiceId, {});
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
      await onsent();
    } catch (error) {
      toast.error(error.message || 'Failed to send email');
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
  bind:emailRecipient
  bind:emailSubject
  bind:emailBody
  oncancel={cancel}
  onconfirm={confirm}
/>
