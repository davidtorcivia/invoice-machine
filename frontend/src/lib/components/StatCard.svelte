<script lang="ts">
  import Icon from './Icons.svelte';

  interface Props {
    label: string;
    value: string | number;
    /** Lines under the value, such as the same figure in other currencies. */
    extra?: string[];
    icon?: string;
    tone?: 'primary' | 'success' | 'warning' | 'danger' | 'info';
  }

  let { label, value, extra = [], icon = '', tone = 'primary' }: Props = $props();
</script>

<div class="stat-card">
  <div class="stat-head">
    <span class="stat-label">{label}</span>
    {#if icon}
      <span class="stat-icon tone-{tone}"><Icon name={icon} size="md" /></span>
    {/if}
  </div>
  <div class="stat-value">{value}</div>
  {#each extra as line}
    <div class="stat-extra">{line}</div>
  {/each}
</div>
