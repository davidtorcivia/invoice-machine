<script>
  import CollapsibleSection from '#lib/components/CollapsibleSection.svelte';

  /** @type {{ open?: boolean, enabled?: boolean }} */
  let { open = $bindable(false), enabled = $bindable(false) } = $props();
</script>

<CollapsibleSection
  title="Client links"
  subtitle="A web page for each invoice and quote"
  icon="external"
  bind:open
>
  <label class="toggle">
    <input type="checkbox" bind:checked={enabled} />
    <span>Give clients a web page for each invoice and quote</span>
  </label>
  <p class="hint">
    Every invoice and quote you email gets a private link. Your client can read it there,
    download the PDF, accept or decline a quote, and pay if online payments are on. They do
    not need an account.
  </p>
  <p class="hint">
    Clients have to be able to reach this app. Set the Application URL under MCP Integration
    to a public address, and if the app is behind a login wall such as Cloudflare Access, let
    <code>/pay/*</code> through.
  </p>
</CollapsibleSection>

<style>
  .toggle {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: 0.9375rem;
    color: var(--color-text);
    cursor: pointer;
  }

  .toggle input {
    width: 18px;
    height: 18px;
    flex-shrink: 0;
    accent-color: var(--color-primary);
    cursor: pointer;
  }

  .hint {
    margin: var(--space-2) 0 0;
    font-size: 0.8125rem;
    line-height: 1.5;
    color: var(--color-text-secondary);
  }
</style>
