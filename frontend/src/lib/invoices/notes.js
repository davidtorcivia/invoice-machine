/**
 * Whether stored notes stand for the default notes from Settings. Null means the notes
 * were never set, and the PDF and client page then print the defaults, so the form has
 * to show them. An empty string means they were removed.
 *
 * @param {string | null | undefined} stored
 * @param {string | null | undefined} defaults
 */
export function usesDefaultNotes(stored, defaults) {
  return !!defaults && (stored == null || stored === defaults);
}

/**
 * The notes to send when saving an existing document. Never-set notes stay that way when
 * the form had no defaults to show or remove, or saving an unrelated change would drop
 * notes the client has been shown.
 *
 * @param {string} shown what the form shows
 * @param {string | null | undefined} stored
 * @param {string | null | undefined} defaults blank when there are none or they failed to load
 */
export function notesToSave(shown, stored, defaults) {
  return shown || stored != null || defaults ? shown : undefined;
}
