<script lang="ts">
  import Icon from './Icons.svelte';

  interface Props {
    message?: string;
    onretry?: () => void;
  }

  let { message = "Couldn't load this page.", onretry }: Props = $props();
</script>

<div class="load-error" role="alert">
  <p>{message}</p>
  <button type="button" class="btn btn-secondary" onclick={() => onretry?.()}>
    <Icon name="refresh" size="sm" />
    Retry
  </button>
</div>

<style>
  .load-error {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--space-4);
    padding: var(--space-12) var(--space-4);
    text-align: center;
    color: var(--color-text-secondary);
  }

  .load-error p {
    margin: 0;
  }
</style>
