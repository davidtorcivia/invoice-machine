<script>
  import { theme } from '#lib/stores.js';
  import Icon from './Icons.svelte';

  let currentTheme = $derived($theme);
  let icon = $derived(currentTheme === 'light' ? 'sun' : currentTheme === 'dark' ? 'moon' : 'monitor');
  let label = $derived(currentTheme === 'light' ? 'Light' : currentTheme === 'dark' ? 'Dark' : 'System');
</script>

<button
  class="theme-toggle"
  onclick={theme.toggle}
  title="Toggle theme ({label})"
  aria-label="Toggle theme, currently {label}"
>
  <Icon name={icon} size="sm" />
  <span class="theme-label">{label}</span>
</button>

<style>
  .theme-toggle {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    background: var(--color-bg-sunken);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-md);
    color: var(--color-text-secondary);
    font-size: 0.875rem;
    font-weight: 500;
    cursor: pointer;
    transition: all var(--transition-fast);
    width: 100%;
    justify-content: flex-start;
  }

  .theme-toggle:hover {
    background: var(--color-bg-hover);
    color: var(--color-text);
    border-color: var(--color-border);
  }

  .theme-label {
    min-width: 50px;
    text-align: left;
  }
</style>
