<script>
  import { goto } from '$app/navigation';
  import { auth } from '#lib/stores.js';
  import Icon from '../Icons.svelte';
  import ThemeToggle from '../ThemeToggle.svelte';

  async function handleLogout() {
    await auth.logout();
    goto('/login');
  }
</script>

<div class="sidebar-footer">
  <ThemeToggle />
  <button class="logout-btn" onclick={handleLogout}>
    <Icon name="logout" size="sm" />
    <span>Sign Out</span>
  </button>
</div>

<style>
  .sidebar-footer {
    padding: var(--space-4);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .logout-btn {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    padding: var(--space-2) var(--space-3);
    background: none;
    border: 1px solid var(--color-border);
    border-radius: var(--radius-md);
    color: var(--color-text-secondary);
    font-size: var(--text-base);
    font-weight: 500;
    cursor: pointer;
    transition: all var(--transition-fast);
  }

  .logout-btn:hover {
    color: var(--color-text);
    background: var(--color-bg-hover);
  }

  @media (max-width: 768px) {
    .sidebar-footer {
      padding-top: var(--space-6);
    }
  }
</style>
