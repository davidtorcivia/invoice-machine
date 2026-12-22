<script lang="ts">
  import CollapsibleSection from '#lib/components/CollapsibleSection.svelte';
  import Icon from '#lib/components/Icons.svelte';

  interface Props {
    open?: boolean;
    smtpEnabled?: boolean;
    smtpHost?: string;
    smtpPort?: number;
    smtpUsername?: string;
    smtpPassword?: string;
    smtpFromEmail?: string;
    smtpFromName?: string;
    smtpUseTls?: boolean;
    smtpPasswordSet?: boolean;
    testingSmtp?: boolean;
    testSmtpConnection: any;
  }

  let {
    open = $bindable(false),
    smtpEnabled = $bindable(false),
    smtpHost = $bindable(''),
    smtpPort = $bindable(587),
    smtpUsername = $bindable(''),
    smtpPassword = $bindable(''),
    smtpFromEmail = $bindable(''),
    smtpFromName = $bindable(''),
    smtpUseTls = $bindable(true),
    smtpPasswordSet = false,
    testingSmtp = false,
    testSmtpConnection
  }: Props = $props();
</script>

<CollapsibleSection title="Email Settings (SMTP)" subtitle="Send invoices via email" icon="mail" bind:open={open}>
  <p class="form-hint mb-4">
    Configure SMTP to send invoices directly via email. Leave disabled if you prefer to download and send PDFs manually.
  </p>

  <div class="form-group">
    <label class="toggle-container">
      <input type="checkbox" bind:checked={smtpEnabled} />
      <span class="toggle-label">Enable email sending</span>
    </label>
  </div>

  {#if smtpEnabled}
    <div class="form-row">
      <div class="form-group">
        <label for="smtp-host" class="label">SMTP Host *</label>
        <input
          id="smtp-host"
          type="text"
          class="input"
          placeholder="smtp.example.com"
          bind:value={smtpHost}
        />
      </div>

      <div class="form-group">
        <label for="smtp-port" class="label">Port</label>
        <input
          id="smtp-port"
          type="number"
          class="input"
          placeholder="587"
          bind:value={smtpPort}
        />
      </div>
    </div>

    <div class="form-row">
      <div class="form-group">
        <label for="smtp-username" class="label">Username</label>
        <input
          id="smtp-username"
          type="text"
          class="input"
          placeholder="your@email.com"
          bind:value={smtpUsername}
        />
      </div>

      <div class="form-group">
        <label for="smtp-password" class="label">Password {smtpPasswordSet ? '(set)' : ''}</label>
        <input
          id="smtp-password"
          type="password"
          class="input"
          placeholder={smtpPasswordSet ? '••••••••' : 'Enter password'}
          bind:value={smtpPassword}
        />
        {#if smtpPasswordSet && !smtpUsername && !smtpPassword}
          <p class="form-hint">Saving without a username also removes the saved password</p>
        {:else}
          <p class="form-hint">Leave empty to keep existing password</p>
        {/if}
      </div>
    </div>

    <div class="form-row">
      <div class="form-group">
        <label for="smtp-from-email" class="label">From Email *</label>
        <input
          id="smtp-from-email"
          type="email"
          class="input"
          placeholder="invoices@example.com"
          bind:value={smtpFromEmail}
        />
      </div>

      <div class="form-group">
        <label for="smtp-from-name" class="label">From Name</label>
        <input
          id="smtp-from-name"
          type="text"
          class="input"
          placeholder="Your Business Name"
          bind:value={smtpFromName}
        />
      </div>
    </div>

    <div class="form-group">
      <label class="toggle-container">
        <input type="checkbox" bind:checked={smtpUseTls} />
        <span class="toggle-label">Use TLS encryption</span>
      </label>
      <p class="form-hint">Recommended for security. Use port 587 for STARTTLS or 465 for SSL.</p>
    </div>

    <div class="form-actions">
      <button
        type="button"
        class="btn btn-secondary"
        onclick={testSmtpConnection}
        disabled={testingSmtp || !smtpHost || !smtpFromEmail}
      >
        {#if testingSmtp}
          <span class="spinner-sm"></span>
          Testing...
        {:else}
          <Icon name="mail" size="sm" />
          Test Connection
        {/if}
      </button>
      <p class="form-hint">Saves your SMTP settings before testing.</p>
    </div>

    <div class="template-link">
      <a href="/settings/email-templates" class="btn btn-ghost">
        <Icon name="pencil" size="sm" />
        Configure Email Templates
      </a>
      <p class="form-hint">Customize the default subject and body for invoice emails</p>
    </div>
  {/if}
</CollapsibleSection>

<style>
  .form-hint {
    font-size: 0.8125rem;
    color: var(--color-text-tertiary);
    margin-top: var(--space-2);
  }

  .mb-4 {
    margin-bottom: var(--space-4);
  }

  .toggle-container {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    cursor: pointer;
    user-select: none;
  }

  .toggle-container input[type='checkbox'] {
    width: 18px;
    height: 18px;
    accent-color: var(--color-primary);
    cursor: pointer;
  }

  .toggle-label {
    font-weight: 500;
    color: var(--color-text);
  }

  .form-actions {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    flex-wrap: wrap;
  }

  .form-actions .form-hint {
    margin-top: 0;
  }

  .template-link {
    margin-top: var(--space-4);
  }

  .template-link .form-hint {
    margin-top: var(--space-2);
  }
</style>
