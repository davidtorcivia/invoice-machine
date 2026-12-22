<script lang="ts">
  import { sidebarOpen, toggleSidebar } from '#lib/stores.js';
  import Icon from './Icons.svelte';

  
  interface Props {
    // Title/subtitle kept for accessibility but visually hidden
    title?: string;
    subtitle?: string;
  }

  let { title = '', subtitle = '' }: Props = $props();
</script>

<header class="header">
  <button
    class="btn btn-ghost btn-icon mobile-menu"
    onclick={toggleSidebar}
    aria-label="Toggle menu"
    aria-controls="sidebar"
    aria-expanded={$sidebarOpen}
  >
    <Icon name="menu" size="md" />
  </button>
  <a class="brand" href="/dashboard"><span>Invoice</span>Machine</a>

  <h1 class="sr-only">{title}</h1>
  {#if subtitle}
    <p class="sr-only">{subtitle}</p>
  {/if}
</header>

<style>
  .header {
    display: none;
    padding: var(--space-2) var(--space-3);
  }

  .mobile-menu {
    display: flex;
  }

  .brand {
    align-self: center;
    margin-left: var(--space-1);
    font-size: 1.125rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: var(--color-text);
  }

  .brand span {
    color: var(--color-primary);
  }

  @media (max-width: 768px) {
    .header {
      display: flex;
      position: sticky;
      top: 0;
      z-index: 30;
      background: var(--color-bg);
      border-bottom: 1px solid var(--color-border);
    }
  }
</style>
