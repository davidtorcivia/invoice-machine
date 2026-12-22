<script>
  import { page } from '$app/state';

  let { children } = $props();
</script>

<!-- SvelteKit reuses the page from one client to the next, so an open dialog or a late
     response would act on the wrong one. The key starts each client afresh. -->
{#key page.params.id}
  {@render children?.()}
{/key}
