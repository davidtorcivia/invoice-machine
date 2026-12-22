import { onDestroy } from 'svelte';
import { beforeNavigate, goto } from '$app/navigation';

/**
 * Warn before navigating away from a form with unsaved edits.
 *
 * Call at component init. `getState` should return a stable serialization of the
 * form (e.g. JSON.stringify of the bound fields). After loading initial data call
 * `snapshot()`, and to go on after a save or a discard call `leave()`, so the guard
 * doesn't fire on the redirect.
 *
 * @param {() => string} getState
 */
export function createUnsavedGuard(getState) {
  let initial = '';
  let allow = false;
  let left = false;
  onDestroy(() => (left = true));

  beforeNavigate((nav) => {
    const dirty = !allow && initial !== '' && getState() !== initial;
    if (dirty && !confirm('You have unsaved changes. Leave without saving?')) {
      nav.cancel();
    }
  });

  return {
    /** Capture the current form state as the clean baseline. */
    snapshot() {
      initial = getState();
    },
    /**
     * Go to another page without the warning. Does nothing once the user has gone
     * elsewhere: a slow save would pull them off the page they are on by then.
     *
     * @param {string} path
     */
    leave(path) {
      if (left) return;
      allow = true;
      goto(path);
    }
  };
}
