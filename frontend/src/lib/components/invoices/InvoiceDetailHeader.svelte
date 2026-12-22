<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';

  interface Props {
    ondownloadpdf?: (detail?: any) => void;
    ongeneratepdf?: (detail?: any) => void;
    onsendemail?: (detail?: any) => void;
    /** Leave out when a reminder would be refused. */
    onsendreminder?: () => void;
    invoiceId?: string;
    invoice?: any;
    documentLabel?: string;
    generatingPdf?: boolean;
  }

  let {
    invoiceId = '',
    invoice = {},
    documentLabel = 'Invoice',
    generatingPdf = false, ondownloadpdf, ongeneratepdf, onsendemail, onsendreminder }: Props = $props();
</script>

<div class="page-header">
  <div class="page-header-text">
    <h1>{documentLabel} #{invoice.invoice_number}</h1>
    <p class="page-subtitle">{invoice.client_business || invoice.client_name || ''}</p>
  </div>
  <div class="page-actions">
    <a href="/invoices/{invoiceId}/edit" class="btn btn-secondary">
      <Icon name="pencil" size="sm" />
      Edit
    </a>
    <a href="/invoices/new?from={invoiceId}" class="btn btn-secondary">
      <Icon name="copy" size="sm" />
      Duplicate
    </a>
    <button class="btn btn-secondary" onclick={() => ongeneratepdf?.()} disabled={generatingPdf}>
      <Icon name="refresh" size="sm" />
      {generatingPdf ? 'Generating...' : 'Generate PDF'}
    </button>
    <button class="btn btn-primary" onclick={() => ondownloadpdf?.()}>
      <Icon name="download" size="sm" />
      Download PDF
    </button>
    <button class="btn btn-secondary" onclick={() => onsendemail?.()}>
      <Icon name="mail" size="sm" />
      Send Email
    </button>
    {#if onsendreminder}
      <button class="btn btn-secondary" onclick={() => onsendreminder()}>
        <Icon name="clock" size="sm" />
        Send reminder
      </button>
    {/if}
  </div>
</div>

<style>
  .page-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: var(--space-6);
    gap: var(--space-4);
    flex-wrap: wrap;
  }

  .page-header h1 {
    font-size: 1.5rem;
    font-weight: 600;
    color: var(--color-text);
    margin: 0;
  }

  .page-subtitle {
    color: var(--color-text-secondary);
    font-size: 0.875rem;
    margin: var(--space-1) 0 0 0;
  }

  .page-actions {
    display: flex;
    gap: var(--space-2);
    flex-wrap: wrap;
  }
  @media (max-width: 768px) {
    .page-header {
      flex-direction: column;
      align-items: stretch;
      gap: var(--space-3);
    }

    .page-actions {
      flex-wrap: wrap;
    }

    .page-actions .btn {
      flex: 1;
      min-width: fit-content;
    }
  }

  @media (max-width: 480px) {
    .page-header h1 {
      font-size: 1.25rem;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      max-width: 100%;
    }
  }
</style>
