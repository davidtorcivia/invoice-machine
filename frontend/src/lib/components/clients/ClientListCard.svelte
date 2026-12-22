<script lang="ts">
  import Icon from '#lib/components/Icons.svelte';
  import { getAvatarColor } from '#lib/clients/config.js';

  let { client = {}, ondelete } = $props();

  let name = $derived(client.business_name || client.name);
  let avatar = $derived(getAvatarColor(client.id));
</script>

<div class="client-card">
  <div class="client-card-header">
    <div class="client-avatar" style="background-color: {avatar.bg}; color: {avatar.fg};">
      {(name || '?').charAt(0).toUpperCase()}
    </div>
    <div class="client-identity">
      <h2 class="client-name"><a class="client-link" href="/clients/{client.id}">{name}</a></h2>
      {#if client.business_name && client.name}
        <p class="client-contact">{client.name}</p>
      {/if}
    </div>
    <div class="client-actions">
      <a class="btn btn-ghost btn-icon btn-sm" href="/clients/{client.id}/edit" title="Edit" aria-label="Edit {name}">
        <Icon name="pencil" size="sm" />
      </a>
      <button class="btn btn-ghost btn-icon btn-sm" onclick={() => ondelete?.(client)} title="Delete" aria-label="Delete {name}">
        <Icon name="trash" size="sm" />
      </button>
    </div>
  </div>

  <div class="client-details">
    {#if client.email}
      <div class="client-field">
        <Icon name="mail" size="sm" />
        <span>{client.email}</span>
      </div>
    {/if}
    {#if client.phone}
      <div class="client-field">
        <Icon name="phone" size="sm" />
        <span>{client.phone}</span>
      </div>
    {/if}
    {#if client.city || client.state}
      <div class="client-field">
        <Icon name="location" size="sm" />
        <span>{[client.city, client.state].filter(Boolean).join(', ')}</span>
      </div>
    {/if}
  </div>

  <div class="client-footer">
    <span class="payment-terms">Net {client.payment_terms_days ?? 30} days</span>
  </div>
</div>

<style>
  .client-card {
    position: relative;
    display: flex;
    flex-direction: column;
    height: 100%;
    padding: var(--space-5);
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
    transition: border-color var(--transition-fast), box-shadow var(--transition-fast);
  }

  .client-card:hover {
    border-color: var(--color-border-dark);
    box-shadow: var(--shadow-md);
  }

  /* The name is the card's one link; its hit area covers the card, and the
     actions sit above it so they never open the client. */
  .client-link {
    color: var(--color-text);
  }

  .client-link::after {
    content: '';
    position: absolute;
    inset: 0;
    border-radius: var(--radius-lg);
  }

  .client-link:focus-visible {
    outline: none;
  }

  .client-link:focus-visible::after {
    outline: 2px solid var(--color-border-focus);
    outline-offset: 2px;
  }

  .client-card-header {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
  }

  .client-avatar {
    width: 40px;
    height: 40px;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 700;
    flex-shrink: 0;
  }

  .client-identity {
    min-width: 0;
    flex: 1;
  }

  .client-name {
    margin: 0;
    font-size: 1rem;
    overflow-wrap: anywhere;
  }

  .client-contact {
    margin: 0;
    color: var(--color-text-secondary);
    font-size: var(--text-base);
  }

  .client-actions {
    position: relative;
    z-index: 1;
    display: flex;
    gap: var(--space-1);
  }

  .client-details {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin: var(--space-4) 0;
  }

  .client-field {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--color-text-secondary);
    font-size: var(--text-base);
    min-width: 0;
    overflow-wrap: anywhere;
  }

  .client-footer {
    margin-top: auto;
    padding-top: var(--space-3);
    border-top: 1px solid var(--color-border-light);
  }

  .payment-terms {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }
</style>
