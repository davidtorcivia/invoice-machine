<script>
  import { lineHistoryApi } from '#lib/api.js';
  import { formatCurrency, formatDate } from '#lib/stores.js';

  /** @typedef {import('#lib/invoices/lineItems.js').PastLine} PastLine */

  /**
   * @typedef {Object} Props
   * @property {string} id
   * @property {string} [value]
   * @property {string} currencyCode only lines in this currency are offered
   * @property {number | string | null} [clientId] whose lines come first
   * @property {(line: PastLine) => void} onpick
   */

  /** @type {Props} */
  let { id, value = $bindable(''), currencyCode, clientId = null, onpick } = $props();

  let lines = $state(/** @type {PastLine[]} */ ([]));
  let open = $state(false);
  let active = $state(-1);
  let list = $state(/** @type {HTMLElement | undefined} */ (undefined));
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let debounce;
  // A slow answer to an earlier query, or one that lands after the list was closed,
  // no longer has the newest number and is dropped.
  let requestNumber = 0;

  async function search({ selectFirst = false } = {}) {
    clearTimeout(debounce);
    const request = ++requestNumber;
    /** @type {PastLine[]} */
    let found = [];
    try {
      found = await lineHistoryApi.list({
        q: value.trim().slice(0, 200),
        client_id: clientId,
        currency_code: currencyCode
      });
    } catch {
      // Suggestions are a convenience: the field works as plain text without them.
    }
    if (request !== requestNumber) return;
    lines = found;
    open = found.length > 0;
    active = open && selectFirst ? 0 : -1;
  }

  function close() {
    clearTimeout(debounce);
    requestNumber++;
    open = false;
    active = -1;
  }

  /** @param {PastLine} line */
  function pick(line) {
    close();
    onpick(line);
  }

  function handleInput() {
    clearTimeout(debounce);
    // The highlighted line answered the text before this keystroke.
    active = -1;
    if (value.trim()) {
      debounce = setTimeout(search, 200);
    } else {
      close();
    }
  }

  /** @param {number} step */
  function move(step) {
    const from = active === -1 && step < 0 ? 0 : active;
    active = (from + step + lines.length) % lines.length;
    list?.children[active]?.scrollIntoView({ block: 'nearest' });
  }

  /** @param {KeyboardEvent} event */
  function handleKeydown(event) {
    // Enter and the arrows belong to an input method while it is composing.
    if (event.isComposing) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (open) move(1);
      else search({ selectFirst: true });
    } else if (event.key === 'ArrowUp' && open) {
      event.preventDefault();
      move(-1);
    } else if (event.key === 'Enter' && open && active >= 0) {
      event.preventDefault();
      pick(lines[active]);
    } else if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  }
</script>

<div class="description-field">
  <input
    {id}
    type="text"
    class="input"
    placeholder="Service or product description"
    autocomplete="off"
    role="combobox"
    aria-autocomplete="list"
    aria-expanded={open}
    aria-controls="{id}-list"
    aria-activedescendant={open && active >= 0 ? `${id}-option-${active}` : undefined}
    bind:value
    oninput={handleInput}
    onkeydown={handleKeydown}
    onclick={() => !open && !value.trim() && search()}
    onblur={close}
  />

  <!-- Cancelling mousedown keeps the focus in the field, so its blur does not close
       the list before the click lands. -->
  <ul
    id="{id}-list"
    class="past-lines"
    role="listbox"
    aria-label="Past line items"
    hidden={!open}
    bind:this={list}
    onmousedown={(event) => event.preventDefault()}
  >
    {#each lines as line, index}
      <!-- Keys are handled by the field, which keeps the focus. -->
      <!-- svelte-ignore a11y_click_events_have_key_events -->
      <li
        id="{id}-option-{index}"
        role="option"
        class="past-line"
        class:active={index === active}
        aria-selected={index === active}
        onclick={() => pick(line)}
      >
        <span class="past-line-main">
          <span class="past-line-description">{line.description}</span>
          <span class="past-line-price">
            {formatCurrency(line.unit_price, line.currency_code)} {line.unit_type === 'hours' ? 'per hour' : 'each'}
          </span>
        </span>
        <span class="past-line-used">
          Last used {formatDate(line.last_used)}{line.same_client || !line.client_name ? '' : ` for ${line.client_name}`}
        </span>
      </li>
    {/each}
  </ul>
  <span class="sr-only" role="status">
    {open ? `${lines.length} past ${lines.length === 1 ? 'item' : 'items'}. Use the arrow keys to choose one.` : ''}
  </span>
</div>

<style>
  .description-field {
    position: relative;
  }

  .past-lines {
    position: absolute;
    top: calc(100% + var(--space-1));
    left: 0;
    z-index: 20;
    /* Wider than a narrow field, so descriptions stay readable beside the price. */
    width: max(100%, min(420px, 100vw - 6rem));
    max-height: 320px;
    overflow-y: auto;
    margin: 0;
    padding: var(--space-1);
    list-style: none;
    background: var(--color-bg-elevated);
    border: 1px solid var(--color-border-dark);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-lg);
  }

  .past-lines[hidden] {
    display: none;
  }

  .past-line {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-sm);
    cursor: pointer;
  }

  .past-line:hover,
  .past-line.active {
    background: var(--color-bg-hover);
  }

  .past-line.active {
    box-shadow: inset 0 0 0 2px var(--color-border-focus);
  }

  .past-line-main {
    display: flex;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .past-line-description {
    min-width: 0;
    overflow-wrap: anywhere;
    color: var(--color-text);
  }

  .past-line-price {
    flex-shrink: 0;
    font-variant-numeric: tabular-nums;
    color: var(--color-text);
  }

  .past-line-used {
    font-size: var(--text-sm);
    color: var(--color-text-secondary);
  }
</style>
