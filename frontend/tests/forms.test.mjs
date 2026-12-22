/** Unit tests for activity wording, notes, schedule forms and help. Run: npm run test:unit */
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import { get } from 'svelte/store';

// These modules reach SvelteKit's $app/env, which only exists in a build. Imported
// after the hook, because static imports are resolved before any code here runs.
registerHooks({
  resolve: (specifier, context, next) =>
    specifier === '$app/env'
      ? { url: 'data:text/javascript,export const browser = false', shortCircuit: true }
      : next(specifier, context),
});
const { announceSent, describeEvent, isProblem, lastEmail } = await import('#lib/invoices/activity.js');
const { notesToSave, usesDefaultNotes } = await import('#lib/invoices/notes.js');
const { buildSchedulePayload, createScheduleFormData, createScheduleFormDataFromSchedule, scheduleError } =
  await import('#lib/recurring/form.js');
const { toast } = await import('#lib/stores.js');
const help = JSON.stringify(await import('#lib/help/content.js'));

const event = (type, detail = {}) => ({ id: 1, type, detail, created_at: '2026-12-22T10:00:00' });

test('refused addresses are named wherever a send is reported', (t) => {
  const detail = { recipient: 'ok@example.com', refused: ['ap@example.com', 'cfo@example.com'] };
  const refused = 'to ok@example.com, but the mail server refused ap@example.com, cfo@example.com';
  assert.equal(describeEvent(event('emailed', detail)), `Emailed ${refused}`);
  assert.equal(describeEvent(event('reminder_sent', detail)), `Reminder sent ${refused}`);
  assert.equal(isProblem(event('emailed', detail)), true);
  assert.equal(isProblem(event('emailed', { recipient: 'ok@example.com' })), false);

  // Toasts expire on a timer that would keep the test process alive.
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const latest = () => {
    const { type, message } = get(toast).at(-1);
    return [type, message];
  };
  announceSent('Emailed', detail, 'typed@example.com');
  assert.deepEqual(latest(), ['error', `Emailed ${refused}`]);
  announceSent('Emailed', { recipient: 'ok@example.com' }, 'typed@example.com');
  assert.deepEqual(latest(), ['success', 'Emailed to ok@example.com']);
});

test('a failure the app will not retry says so', () => {
  const failed = (detail) => describeEvent(event('email_failed', detail));
  assert.equal(failed({ error: 'Connection refused' }), 'Email failed: Connection refused');
  assert.equal(
    failed({ error: 'No answer. It may have been delivered.', retry: false }),
    'Email failed: No answer. It may have been delivered. The app will not send it again by itself.',
  );
  assert.equal(
    failed({ error: 'No line items', retry: false }),
    'Email failed: No line items. The app will not send it again by itself.',
  );
});

test('the send dialog warns about an email that may have arrived', () => {
  const sent = event('emailed', { recipient: 'a@example.com' });
  const unknown = event('email_failed', { retry: false });
  assert.equal(lastEmail([unknown, sent]), unknown);
  // Plain failures did not arrive, and a reminder is another message.
  assert.equal(lastEmail([event('email_failed'), event('email_failed', { retry: false, source: 'reminder' }), sent]), sent);
  assert.equal(lastEmail([]), null);
});

test('money that arrived but was not recorded reads as a sentence', () => {
  const unrecorded = event('payment_unrecorded', { amount: '100.00', currency_code: 'USD', reason: 'the invoice is in the trash' });
  assert.equal(
    describeEvent(unrecorded),
    'Payment of $100.00 received but not recorded: the invoice is in the trash',
  );
  assert.equal(isProblem(unrecorded), true);
});

test('a payment deleted in part says what is left of it', () => {
  const deleted = (detail) => describeEvent(event('payment_deleted', { amount: '300.00', currency_code: 'USD', ...detail }));
  assert.equal(deleted({}), 'Payment of $300.00 deleted');
  assert.equal(deleted({ remaining: '700.00' }), 'Payment lowered by $300.00 to $700.00');
});

test('never-set notes show the defaults, removed ones do not', () => {
  assert.equal(usesDefaultNotes(null, 'Thanks'), true);
  assert.equal(usesDefaultNotes('Thanks', 'Thanks'), true);
  assert.equal(usesDefaultNotes('', 'Thanks'), false);
  assert.equal(usesDefaultNotes(null, ''), false);
});

test('saving keeps never-set notes unless the form had defaults to remove', () => {
  assert.equal(notesToSave('', null, 'Thanks'), '');
  assert.equal(notesToSave('', 'Old notes', ''), '');
  assert.equal(notesToSave('', null, ''), undefined);
  assert.equal(notesToSave('New', null, ''), 'New');
});

test('editing a schedule keeps "no tax" apart from "use the defaults"', () => {
  const saved = (tax_enabled, edit = {}) => {
    const form = createScheduleFormDataFromSchedule({ client_id: 1, name: 'Retainer', payment_terms_days: 30, tax_enabled });
    return buildSchedulePayload({ ...form, ...edit }, []).tax_enabled;
  };
  assert.equal(saved(false), false);
  assert.equal(saved(null), null);
  assert.equal(saved(true), true);
  assert.equal(saved(false, { tax_enabled: true }), true);
  assert.equal(saved(true, { tax_enabled: false }), null);
});

test('a schedule needs payment terms, and zero days are terms', () => {
  const form = { ...createScheduleFormData(), client_id: 1, name: 'Retainer' };
  assert.equal(scheduleError({ ...form, payment_terms_days: 0 }), '');
  for (const blank of [null, undefined, '']) {
    assert.match(scheduleError({ ...form, payment_terms_days: blank }), /payment terms/);
  }
});

test('the help states what the app does', () => {
  assert.match(help, /checkout\.session\.completed.*checkout\.session\.async_payment_succeeded/);
  assert.match(help, /Three actions.*Sending a payment reminder/);
  assert.match(help, /Received leaves out payments on cancelled, draft, and trashed invoices/);
});
