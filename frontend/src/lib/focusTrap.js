const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Open traps, topmost last. Only the topmost acts, so Escape in a dialog opened
 * over another closes one of them.
 *
 * @type {Array<{ node: HTMLElement, onEscape?: () => void }>}
 */
const traps = [];

/** @param {HTMLElement} node @returns {HTMLElement[]} */
const focusables = (node) => Array.from(node.querySelectorAll(FOCUSABLE));

/** @param {KeyboardEvent} event */
function handleKeydown(event) {
  const trap = traps.at(-1);
  if (!trap) return;
  if (event.key === 'Escape') {
    // An open suggestion list uses the key itself; closing the dialog under it would
    // throw away the form.
    if (document.activeElement?.matches('[role=combobox][aria-expanded=true]')) return;
    event.stopPropagation();
    trap.onEscape?.();
    return;
  }
  if (event.key !== 'Tab') return;
  const items = focusables(trap.node);
  if (items.length === 0) {
    event.preventDefault();
    return;
  }
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  const outside = !trap.node.contains(active);
  if (event.shiftKey && (active === first || active === trap.node || outside)) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && (active === last || outside)) {
    event.preventDefault();
    first.focus();
  }
}

/**
 * Modal dialog focus handling: moves focus into the node on mount (to a
 * `[data-autofocus]` element if present), keeps Tab inside it, calls onEscape on
 * Escape, and returns focus to the previously focused element on destroy.
 *
 * @type {import('svelte/action').Action<HTMLElement, { onEscape?: () => void } | undefined>}
 */
export function focusTrap(node, params) {
  /** @type {{ node: HTMLElement, onEscape?: () => void }} */
  const trap = { node, onEscape: params?.onEscape };
  const opener = document.activeElement;
  // On document, not the node: a dialog disables the button it is submitting with,
  // which drops focus to <body>, and keys pressed there never reach the dialog.
  if (traps.length === 0) document.addEventListener('keydown', handleKeydown, true);
  traps.push(trap);

  /** @type {HTMLElement | null} */
  let lastFocused = null;
  /** @param {FocusEvent} event */
  const rememberFocus = (event) => {
    lastFocused = /** @type {HTMLElement} */ (event.target);
  };
  node.addEventListener('focusin', rememberFocus);
  // Give focus back to that button once it is enabled again.
  const observer = new MutationObserver(() => {
    if (traps.at(-1) === trap && document.activeElement === document.body && lastFocused?.isConnected) {
      lastFocused.focus();
    }
  });
  observer.observe(node, { subtree: true, attributes: true, attributeFilter: ['disabled'] });

  const initial = /** @type {HTMLElement | null} */ (node.querySelector('[data-autofocus]')) || focusables(node)[0];
  (initial || node).focus();

  return {
    update(next) {
      trap.onEscape = next?.onEscape;
    },
    destroy() {
      traps.splice(traps.indexOf(trap), 1);
      if (traps.length === 0) document.removeEventListener('keydown', handleKeydown, true);
      node.removeEventListener('focusin', rememberFocus);
      observer.disconnect();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    }
  };
}
