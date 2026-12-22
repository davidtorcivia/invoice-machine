<script>
  import { sidebarOpen, toggleSidebar } from '#lib/stores.js';
  import Icon from './Icons.svelte';
  import SidebarSearch from './sidebar/SidebarSearch.svelte';
  import SidebarNav from './sidebar/SidebarNav.svelte';
  import SidebarFooter from './sidebar/SidebarFooter.svelte';

  /** @type {HTMLElement | undefined} */
  let sidebar;
  /** @type {HTMLElement | null} */
  let opener = null;

  // The width at which the CSS below turns the sidebar into a full-screen menu.
  function isMobile() {
    return window.matchMedia('(max-width: 768px)').matches;
  }

  function closeSidebarOnMobile() {
    if (isMobile()) sidebarOpen.set(false);
  }

  function handleKeydown(event) {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    if (!$sidebarOpen || !isMobile() || document.querySelector('[role="dialog"]')) return;
    sidebarOpen.set(false);
  }

  // The menu covers the page, so focus follows it in and back out.
  $effect(() => {
    if (!isMobile()) return;
    if ($sidebarOpen) {
      opener = /** @type {HTMLElement | null} */ (document.activeElement);
      /** @type {HTMLElement | null | undefined} */ (sidebar?.querySelector('.mobile-close'))?.focus();
    } else if (opener) {
      if (opener.isConnected) opener.focus();
      opener = null;
    }
  });
</script>

<svelte:window onkeydown={handleKeydown} />

{#if $sidebarOpen}
  <div
    class="sidebar-overlay"
    onclick={toggleSidebar}
    role="presentation"
  ></div>
{/if}

<aside id="sidebar" class="sidebar" bind:this={sidebar} class:open={$sidebarOpen}>
  <div class="sidebar-header">
    <div class="logo">
      <span class="logo-mark">Invoice</span>
      <span class="logo-text">Machine</span>
    </div>
    <button class="btn btn-ghost btn-icon mobile-close" onclick={toggleSidebar} aria-label="Close menu">
      <Icon name="x" size="md" />
    </button>
  </div>

  <SidebarSearch onnavigate={closeSidebarOnMobile} />
  <SidebarNav onnavigate={closeSidebarOnMobile} />
  <SidebarFooter />
</aside>

<style>
  .sidebar-overlay {
    position: fixed;
    inset: 0;
    background: rgb(0 0 0 / 0.3);
    z-index: 45;
    display: none;
  }

  .sidebar {
    width: var(--sidebar-width);
    background: var(--color-bg-elevated);
    border-right: 1px solid var(--color-border);
    height: 100vh;
    height: 100dvh;
    position: fixed;
    left: 0;
    top: 0;
    display: flex;
    flex-direction: column;
    z-index: 50;
    transition: transform var(--transition-slow);
  }

  .sidebar-header {
    padding: var(--space-5) var(--space-6);
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .logo {
    font-size: 1.375rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    display: flex;
  }

  .logo-mark {
    color: var(--color-primary);
  }

  .logo-text {
    color: var(--color-text);
  }

  .mobile-close {
    display: none;
  }

  @media (max-width: 768px) {
    .sidebar-overlay {
      display: block;
    }

    /* Hidden, not just moved: off-screen links would still take Tab stops.
       The delay lets the slide-out finish first. */
    .sidebar {
      transform: translateX(-100%);
      visibility: hidden;
      transition: transform var(--transition-slow), visibility 0s linear 300ms;
    }

    .sidebar.open {
      transform: translateX(0);
      visibility: visible;
      transition: transform var(--transition-slow);
    }

    .mobile-close {
      display: flex;
      /* A button that fades from hidden to visible cannot be focused on opening. */
      transition: none;
    }
  }
</style>
