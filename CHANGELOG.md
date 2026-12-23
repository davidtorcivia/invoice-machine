# Changelog

Notable changes to Invoice Machine. Format based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this project follows
[semantic versioning](https://semver.org/) from 0.2.0 onward.

## [Unreleased]

### Added

- Clients can open a web page for each invoice and quote, without an account. It
  shows what the PDF shows, offers the PDF as a download, and has a button to
  pay when online payments are on. Turn on "Give clients a web page for each
  invoice and quote" under Settings, Client links. Your Application URL has to
  be an address clients can reach.
- Clients can accept a quote on its page by typing their name, or decline it
  with an optional reason, until its valid until date. The answer shows on the
  quote and is emailed to you. Changing the quote's lines or tax afterwards
  withdraws the answer. Accepting does not convert the quote.
- "Replace link" on an invoice or quote issues a new link and turns the old one
  off.
- `{document_link}` in email templates: the link to the document's page.
- API: `POST /api/invoices/{id}/client-link` and `/client-link/replace`, and
  `client_links_enabled` on the business profile. MCP: `create_client_link`,
  `replace_client_link`, and `client_links_enabled` in
  `update_business_profile`.
- An invoice's or quote's history notes when its link was opened, at most once a
  day. Mail scanners open links too, so it does not prove anyone read it.
- **Needs attention** on the dashboard: one list of what to deal with next, most
  pressing first. It covers emails that failed, accepted quotes to convert,
  overdue invoices, forgotten drafts, drafts a schedule created, quotes with no
  answer after a week, and recent refusals. Each row has the one action that
  settles it, and anything that sends email names the recipient first. Also
  available as `GET /api/analytics/attention` and the `get_needs_attention` MCP
  tool.
- **Activity** on every invoice and quote: when it was created, emailed (and to
  whom), reminded, paid, or changed. "Emailed" means your mail server accepted
  the message, not that the client received it.
- **Send reminder** on an unpaid invoice that is due or overdue.
- The send dialog says when the document was already sent, and to whom.
- `total_overdue` and a per-currency `overdue` in the dashboard summary.
- Duplicate, on every invoice and quote. It opens New Invoice filled in with the
  same client, line items, tax, currency, terms, notes and payment instructions,
  dated today with a new number. Nothing is saved until you create it. The
  client reference is left out, because a purchase order often covers only one
  job. Also `POST /api/invoices/{id}/duplicate` and the MCP tool
  `duplicate_invoice`, which create a draft.
- Line item suggestions. Typing a description lists items you have billed before
  with their latest price and unit, this client's first and only in the
  invoice's currency. Choosing one fills in the price unless you already entered
  one. Works in new and edited invoices and in recurring schedules. Also `GET
  /api/line-history` and the MCP tool `find_past_line_items`.
- Reports show money received in a period, by payment date, next to what has
  been paid on the invoices issued in it. The revenue API returns both, as
  `received` and `paid`. Use `received` for cash-basis tax.
- `PUT /api/invoices/{id}` accepts `items`, the full list of line items. Lines
  with an `id` are updated, lines without one are added, and lines left out are
  deleted, together with the other fields in one transaction.
- `GET /api/invoices/{id}/events` lists an invoice's history, which the Activity
  card shows.
- Client analytics include what each client owes, per currency.
- Send a payment reminder on request: `POST /api/invoices/{id}/send-reminder`
  and the MCP tool `send_invoice_reminder`, which asks before sending. It works
  with automatic reminders off, and the schedule does not chase the same client
  again that day.
- Every invoice email, reminder and failed send is recorded in the invoice's
  history, along with when the client was first emailed.
- `{payment_summary}` email placeholder: the amount due, the due date and the
  pay link, as they apply to the document.
- `python -m invoice_machine.tasks.reset_password` sets a new password when the
  old one is lost, and signs out every session.
- Settings shows the age of the last backup, in red when automatic backups have
  stopped running. Pre-restore copies are listed too, so a wrong restore can be
  undone from the page.
- MCP: `get_invoice_activity` lists what happened to an invoice: emails sent,
  emails that failed, and so on.
- MCP: `create_client` and `update_client` accept `preferred_currency`, and
  `update_business_profile` accepts `default_currency_code`.
- A scheduled invoice whose automatic email failed is sent again, up to 5
  attempts in total within 7 days, and each failure is recorded in the invoice's
  history.
- The bot skill file documents payments, payment links, quote conversion, aging,
  the consolidated summary and exports.
- The invoice page opens with the balance, due date and status. On small screens
  payments come before the reference details.
- Invoices in the API carry `is_overdue`, `first_sent_at` and the client's
  response to a quote.
- MCP `download_pdf` tool. It returns an invoice's PDF as an embedded
  `application/pdf` resource, so a model can fetch the file itself instead of
  getting a URL that needs a browser login. Stale PDFs are re-rendered first.
- Books Machine export. Settings, Backup & Restore has a Download export link
  (`GET /api/export/books-machine.json`) that writes every client, invoice,
  quote, payment, recurring schedule, the business profile and the logo as a
  Books Machine `invoice-machine-import` bundle. Trashed records are included.
  Each invoice carries the client details printed on it, its paid date,
  reminders already sent and its stored total, and "mark paid" placeholders
  keep their role. Rows are read with raw SQL so decimals keep the scale
  SQLite stored. Anything Books Machine would reject is adjusted and listed in
  the bundle's warnings, which Books Machine shows before importing: invalid or
  multiple emails are blanked, invalid or duplicate invoice numbers are
  renamed, text over Books Machine's length limits is cut, invoices over 100
  lines combine the rest into one line, quantities over 10000 become one unit
  at the line total, payments on quotes are left out, and a cancelled invoice
  with payments is exported as issued. Passwords, API keys and Stripe keys are
  not exported.

### Changed

- **Take a backup before upgrading.** Migration 024 changes tax rates to three
  decimals and adds the invoice history. Stored totals are not recalculated.
  Every PDF is rendered again the next time it is downloaded or emailed, in the
  new layout.
- **Upgrade notes.** Invoices that were never reminded because their copied
  client address was missing or unusable (several addresses, for example) are
  not chased the moment you upgrade. Reminders for them start with the next date
  in your reminder schedule.
- Pay links already created on drafts keep working. Those drafts count as sent
  on the day the link was created.
- The upgrade rebuilds the invoice search index. A damaged index used to stop it
  with "database disk image is malformed".
- **If you take payments through Stripe, add
  `checkout.session.async_payment_succeeded` to your webhook endpoint** in the
  Stripe dashboard, next to `checkout.session.completed`. Bank debits and other
  payments that take days to clear are only confirmed by that event, and were
  never recorded without it.
- Reminders for an invoice you marked as sent by hand count from the day you
  marked it, not from its issue date. An invoice handed over late is no longer
  chased the same day.
- The app waits up to 5 minutes for the mail server to accept a message it has
  fully received. If no answer comes, the history says the message may have been
  delivered, and neither the hourly retry nor the reminder schedule sends it
  again. Check with the client before you resend.
- When the mail server refuses some of a client's addresses, the send result and
  the invoice's history name the refused ones instead of listing everyone as a
  recipient.
- Stopping the app waits up to about 40 seconds for an email that is being sent,
  so it is recorded and not sent again at the next start. `docker-compose.yml`
  sets `stop_grace_period: 45s`; add it to your own compose file, because
  Docker's default is 10 seconds.
- Removing the default notes from an invoice now removes them from the PDF and
  the client page as well. Invoices whose notes were emptied in an earlier edit
  stop printing the default notes too.
- A recurring schedule can no longer be saved with empty payment terms. They
  used to be stored as 0 days, so its invoices were due on the day they were
  issued. Enter 0 if that is what you want.
- Payment links you have already sent now open the invoice's page, with a button
  to pay, instead of going straight to Stripe.
- `{payment_link}` is blank when the client cannot pay online, for example when
  payments are off or the invoice is paid. Use
  `{document_link}` for a link that does not depend on payment. It is filled in
  once client links are on in Settings and the Application URL is one clients can
  reach.
- Changing the Application URL in Settings updates the links on existing
  invoices and quotes.
- A link can no longer be created while the Application URL is unset or points
  at localhost.
- The dashboard tiles are Outstanding, Overdue, Received this month, and Draft
  invoices. The client count is gone; the Clients page still has it.
- The `chase-overdue` prompt starts from the needs-attention list, so it knows
  when each client was last reminded and which emails failed.
- Currencies without a minor unit, such as the yen, are shown without decimals
  ("1,081 JPY") in the app, PDFs, emails and formatted API fields. CSV exports
  still use two decimals.
- Unit prices finer than two decimals and tax rates finer than three are refused
  instead of silently rounded. Existing recurring schedules still round.
- Invoices and recurring schedules created without a currency use the client's
  preferred currency, then the business default. They used to be USD.
- "Paid" in the revenue summary and client totals counts partial payments.
  Before, only fully paid invoices counted, so two Paid figures on the Reports
  page could disagree.
- "Received this month" on the dashboard is the sum of payments dated this month
  in the business timezone. It was the total of invoices paid this month.
- The Overdue filter includes invoices past due that the hourly sweep has not
  marked yet, and the Sent filter leaves them out.
- Changing the issue date keeps a due date you set yourself, unless it would
  fall before the new issue date.
- Changing the default currency clears the saved exchange rates, which were
  rates into the old currency.
- The invoices CSV shows 0.00 due for drafts, quotes and cancelled invoices.
- Invoices are emailed to the client's current address. The address copied onto
  the invoice is used only when the client has none.
- Emailing an invoice creates its pay link first when online payments are on and
  the app base URL is reachable by clients, so the PDF and the default email
  include it.
- The default email and reminder state the balance due rather than always the
  full total, and say so when an invoice is paid or cancelled. Quotes show
  "Valid until". `{line_items}` is cut at 500 characters. Saved templates are
  not changed.
- Reminders whose date had already passed when the client first got the invoice
  are skipped, so an invoice due on receipt is not chased the same day.
- Invoices are marked overdue hourly instead of once a day at 01:00 UTC.
- A nightly backup missed while the app was off is taken at the next start.
  Automatic invoice emails that failed are retried hourly.
- Client email addresses are checked when they are entered or changed.
- Frontend files are compressed and cached properly, and unknown `/api` and
  `/_app` paths return 404 instead of the app page.
- A recurring schedule created with only a first invoice date repeats on that
  day instead of the 1st.
- A recurring schedule needs at least one line item. Existing schedules without
  any still create a draft, but it is not emailed.
- MCP line items with unknown fields, such as `rate` instead of `unit_price`,
  are refused.
- MCP tools use the business timezone when a date is omitted.
- Invoice PDFs lead with what is owed now. A part-paid invoice shows Total, Paid
  and a large Balance Due, and a paid one says "Paid in full" with the date.
  Cancelled invoices are marked Cancelled. Quotes show Quote Total. Quotes,
  cancelled invoices and settled invoices no longer print payment details or a
  pay link; the stored setting is kept, so a converted quote still shows them.
- PDF layout: documents longer than one page have page numbers ("Page 1 of 3")
  and the document number on later pages, payment details and the pay link share
  one box, and Subtotal prints only when there is tax.
- PDFs print your business country under your address. The field defaults to
  United States, so check Settings if you are elsewhere and never set it.
- The Docker image runs Python 3.15.
- The Docker image includes Inter, DejaVu, WenQuanYi Zen Hei and Noto Color
  Emoji for PDFs, which makes it larger.
- Picking Paid or Cancelled in the status dropdown, or changing a paid invoice,
  asks first. An arrow key could record a full payment.
- Saving an edited invoice is one request, so a refused save changes nothing and
  the form keeps your edits.
- A new recurring schedule starts with the client's currency and payment terms.
- Quantities and hours accept up to three decimals, such as 1.33 hours, and tax
  rates such as 8.875% can be typed everywhere.
- Clearing the SMTP username also removes the saved SMTP password.
- Reports show Invoiced (by issue date) and Received (by payment date) as
  separate figures and bars, instead of one Paid number. Periods read "Jan 2026"
  and "Q1 2026", other currencies are listed under each headline amount, and the
  chart colours are distinguishable for colour-blind users.
- The invoice table fits a 1280px window with one line per invoice. Narrower
  windows and tablets get cards with a sort menu.
- The client page loads its invoices and quotes 25 at a time.
- The dashboard lists recent invoices by issue date.
- Text, badges and buttons have stronger contrast in both themes, keyboard focus
  is visible everywhere, and spacing and type sizes are consistent across pages.
- Bulk actions on invoices skip the ones they do not apply to, such as quotes
  when marking as paid, and say how many were skipped.
- The frontend is on SvelteKit 3 (adapter-static 4, TypeScript 6). SvelteKit
  2.70.4, the last 2.x release, carries a high-severity advisory with no 2.x
  fix. The kit config moved from `svelte.config.js` into the `sveltekit()`
  plugin in `vite.config.js`, `$lib` imports became `#lib` subpath imports,
  and `$app/stores` became `$app/state`. Node 22.17 or newer is required to
  build the frontend.
- Locked dependencies were bumped to clear audit advisories: Pillow 13.0.0,
  mcp 2.3.0, opentelemetry-api 1.46.1, brotli 1.2.1, certifi, vite and
  source-map-js.
- The database now enforces the NOT NULL constraints the models already
  declared; migrations had left 44 columns nullable. Migration 023 fills
  existing NULLs with the model default, except that a NULL flag the app already
  treated as off stays off (a schedule's active flag, TLS, backups, payment
  instructions on the PDF) and an undated invoice takes its issue date. Each
  backfill is logged. It then rebuilds eight tables to add the constraint. It
  also drops eight indexes that duplicated another index or served no query. The
  rebuild rewrites most of the database, so take a backup before upgrading; the
  documented deploy procedure already does. Migrations now run in a single
  transaction with foreign keys off, so a failed upgrade leaves the database as
  it was. An upgrade that creates a foreign key violation is rolled back;
  violations already in the database are logged as a warning and do not block
  startup.

### Fixed

- An open dialog no longer carries over to another invoice or client when you
  press Back. The send dialog could email one client's invoice to another
  client, and Record payment could book the amount on the wrong invoice.
- A Stripe payment that arrives after you marked the invoice paid now replaces
  the "Marked paid" entry instead of being counted next to it, which doubled
  that income in Received. Activity shows what was removed.
- When a client pays online and the payment cannot be recorded, because the
  invoice was cancelled, moved to the trash or is in another currency, it now
  appears in the invoice's Activity and at the top of Needs attention. Before,
  only the server log mentioned it. The item goes away once you record a payment
  on that invoice, or after 30 days.
- An online payment on an invoice you had put back to draft marks it as sent and
  counts as received.
- Turning off tax on an invoice that was marked paid also lowers the amount
  recorded as paid.
- Adding lines to an invoice that was marked paid while empty makes it owed
  again.
- A payment and an edit made at the same moment no longer leave an invoice
  marked paid with money still due.
- Pausing, editing or triggering a recurring schedule while it catches up on
  missed periods takes effect at once, as does moving its client to the trash.
  Before, the remaining invoices were still sent, and a period could be billed
  twice.
- Generate now on a due schedule followed by a change of frequency the same day
  no longer bills that day again.
- The hourly retry of a failed automatic email skips an invoice you have edited
  since, and one whose client is in the trash.
- Marking a draft as paid or cancelled while its email was being sent was undone
  when the send finished.
- An invoice changed or paid while it was being emailed kept its old PDF, which
  was then sent with later emails.
- A client who paid, or whom you reminded by hand, while the reminder run was in
  progress could still be sent a reminder for the old balance.
- A slow response no longer shows one invoice under another's address, opens a
  reminder dialog on another invoice, or changes the recipient of an email you
  are about to send.
- After a send that may or may not have arrived, the activity says the app will
  not repeat it, and the send dialog warns before you send again.
- Editing a recurring schedule that was set to charge no tax keeps it that way.
  Saving any change used to switch it to the client's or default tax setting.
- Editing or duplicating an invoice without notes of its own shows the default
  notes it prints.
- Long links in invoice notes and in the email preview no longer make the page
  scroll sideways on a phone.
- Pressing Back while an invoice or client is still being saved no longer pulls
  you away from the page you went back to.
- Moving an invoice's due date while a reminder for it was being sent could stop
  the reminders for the new date.
- A message refused by the mail server is explained in words instead of a raw
  Python error.
- Dashboard tiles no longer break amounts across lines on narrow windows.
- One hourly line made the PDF head the whole quantity column "Hours". It now
  says "Hours" only when every line is hourly; a mixed document says "Qty" and
  marks the hours.
- The tax line on invoices and PDFs shows 10% instead of 10.00%.
- "Hours" was cut off in the line item type dropdown.
- Marking an invoice paid twice at the same moment recorded two payments.
- Lowering the total of an invoice marked paid left it overpaid when its lines
  were saved together.
- The paid date did not follow a corrected payment date, or an invoice marked
  paid again after being reverted.
- Payments, invoices and reports near midnight used the UTC date instead of the
  business date, which could move income into the wrong year.
- Moving a due date did not restart payment reminders.
- Exchange rates captured before a change of default currency were applied to
  the new currency in the converted totals.
- Yen and other currencies without cents could get fractional line totals, tax
  and totals.
- A client with a tax rate made the client list fail with a server error.
- Out-of-range ids, page numbers, prices and dates, and invalid client tax rates
  and currencies, return an explanation instead of a server error.
- CSV exports send rows in batches instead of one at a time.
- S3 backup cleanup could delete unrelated files whose names started with the
  backup prefix, and looked at only the first 1,000. It now touches only this
  app's own backups.
- A cleared S3 path prefix put backups in a folder named `None/`. The default
  prefix is used now. Copies already in `None/` are no longer listed or pruned;
  move or delete them by hand.
- A mail server that stopped answering could keep the app from starting.
- One Stripe checkout could be recorded as two payments, and an unrelated sale
  on the same Stripe account could be recorded against an invoice.
- Stripe payments are dated when the client paid, and payments entered without a
  date use today's date, both in the business timezone instead of UTC.
- The pay page said a payment was received before it had arrived.
- A balance Stripe cannot charge, such as a fraction of a yen, returned a server
  error.
- Emails failed for addresses with an apostrophe or an international domain, for
  several addresses in one field, and for subjects built from multi-line text.
- Outgoing email had no Date or Message-ID header.
- Browsers could show an old invoice PDF after a correction, or the old app
  after an upgrade.
- The Books Machine export no longer holds up other requests while it is built.
- Changing the day of a recurring schedule could bill a period twice or skip it.
- Custom email templates on recurring schedules were sent with their
  placeholders unfilled.
- Triggering a schedule could fail when another invoice was created at the same
  moment.
- Out-of-range ids and prices on recurring schedules returned a server error.
- The bot skill file's email examples put a literal `\n` into messages.
- The PDF footer covered whatever was at the bottom of the page: a line item,
  the totals or the bank details, depending on the number of lines.
- Changing bank details, address, logo or accent color now updates existing PDFs
  the next time they are downloaded or emailed. The old ones were still sent.
- Chinese, Japanese and Korean text and emoji printed as empty boxes in PDFs
  made by the Docker image.
- A long unbroken word or reference no longer pushes amounts and dates off the
  page, and amounts such as "1,500.00 EUR" stay on one line.
- The state and postal code are printed when the city is empty.
- Clicking a field in the recurring schedule or payment method dialog no longer
  closes it.
- Record payment opens as a dialog over the page instead of at the end of it.
- A line item missing its price, description or quantity stops the save and is
  pointed out. It used to be dropped without a word.
- A schedule can no longer be saved without a line item.
- Escape and Tab keep working in a dialog after an action in it fails, and a
  dialog stays open while its request is running.
- Status buttons are disabled while a change is being saved.
- Emptied SMTP fields and an emptied default tax rate are cleared instead of
  keeping the old value.
- Generate Now says when the invoice was created but its email could not be
  sent.
- Send Email fills in the address the server would use.
- New Invoice opened from a client keeps that client's currency and terms when
  the business settings load slowly.
- Convert to Invoice is hidden on a quote that was already converted.
- Some buttons had black text in the dark theme.
- A slow response to an earlier filter could replace the results of a newer one
  on the invoice and client lists.
- A failed load on the invoices, clients, recurring and trash pages looked like
  an empty account. It now says so and offers a retry.
- Clicking Invoices or Clients in the sidebar kept the old filters applied.
- Pressing Enter on a client card's Delete button opened the client instead of
  asking to confirm.
- On a 768px-wide screen the menu stayed open after choosing a page. The mobile
  menu also closes on Escape and no longer takes Tab stops while hidden.
- Payment reminders were skipped for the day when the send hour was missed, by
  a DST change skipping that hour or a restart during it. The hourly check now
  sweeps once a day, at the first run at or after the send hour.
- An email the server accepted but whose connection close (QUIT) failed was
  reported as not sent, so a reminder could be sent again.
- Collapsing the MCP or bot key section while a key was being created or
  rotated re-enabled its buttons on reopening, allowing a second request.

## [0.4.0]

### Added

- Request ids: every response carries `X-Request-ID`, every log line for that
  request is stamped with it, and the app logs one access line per request.
  Background jobs log under their own id.
- `GET /api/system/status` reports version, uptime, scheduler ownership, and the
  last outcome of every background job; `GET /health` reports whether the
  process holds the scheduler.
- `SENTRY_DSN` enables error reporting to Sentry, tagged with the request id.

### Changed

- Payment links are permanent: the shared link is `/pay/<token>` on this app,
  and each click opens a fresh Stripe checkout for the balance still due. The
  old links were Stripe Checkout Sessions, which expire within 24 hours, yet
  were printed on PDFs and sent in reminders. Existing links are converted on
  upgrade and their PDFs reprinted. The pay page needs no login; behind
  Cloudflare Access, let `/pay/*` through. Creating a link needs the app base
  URL, and is refused for cancelled invoices.
- `DEFAULT_PAYMENT_TERMS_DAYS`, `DEFAULT_CURRENCY_CODE` and
  `DEFAULT_ACCENT_COLOR` are gone from the settings, compose file and docs. The
  app never read them; those defaults live in Settings.
- `docker-compose.yml` forwards `MAX_LOGO_SIZE_MB`, which it silently dropped.
- Production logs a warning at startup when `SECURE_COOKIES` is off.
- The image installs `libharfbuzz-subset0`, which WeasyPrint uses for font
  subsetting and warned about on every render, and no longer installs the app
  into the venv a second time, so a code change reuses the dependency layer.
- Multiple MCP and bot API keys, each labeled and rotated or revoked on its own,
  under Settings > MCP Integration and Settings > Bot API Key. Existing keys keep
  working and appear as "Migrated MCP key" and "Migrated bot key".
- Bot API keys no longer reach `/api/backups`. A restore would resurrect revoked
  keys, and a download-edit-restore cycle could forge a web session, so backups
  are web-session-only like key management. The bot skill manifest no longer
  lists them.
- `PDF_DIR` and `LOGO_DIR` are gone; both derive from `DATA_DIR`.
- Line item unit prices are quantized to two decimals on save, so the printed
  unit price times quantity equals the line total.
- `paid_at` is the latest payment date, not the moment the payment was recorded,
  so "paid this month" reflects when the money arrived.
- MCP tools report a missing record as an MCP tool error (`isError`) instead of
  a `success: false` dict; validation failures roll back the session and use the
  same error type.
- Reusing a payment `idempotency_key` against a different invoice is an error
  instead of silently returning the other invoice's payment.
- A database created before Alembic (application tables but no
  `alembic_version`) is refused at startup with instructions to migrate it by
  hand (`alembic stamp 001_initial`, then `alembic upgrade head`). It was
  previously given a few missing columns and stamped current, which marked a
  database still missing every table added since as up to date.
- The startup catch-up jobs (overdue check, recurring invoices, payment
  reminders) run only in the worker holding the scheduler lock, so a second
  worker cannot generate the same recurring invoices at boot.
- Minimum versions: `python-multipart` 0.0.31, `weasyprint` 70, `cryptography`
  48.0.1. CI tests on Python 3.11 and 3.14, the version the image ships.
- "Generate Now" on a recurring schedule asks for confirmation first, naming the
  client and whether the invoice will be emailed.
- The dashboard lists outstanding balances in other currencies under the main
  Outstanding figure.
- Error messages show the server's reason (with the field name for validation
  errors) instead of a generic "Failed to ..." message.
- Every dialog keeps keyboard focus inside while open, closes on Escape, and
  returns focus to the button that opened it.
- After a backup restore a dialog reloads the page, so no form keeps
  pre-restore values.
- A recurring schedule saved with "Apply Tax" unchecked now inherits the client
  or global default tax. A schedule stored earlier as explicitly untaxed becomes
  "inherit" the next time it is saved from the UI.
- The invoice edit form recalculates the due date from the issue date and
  payment terms as either changes, and saves the date it shows.
- MCP `get_invoice`, `update_invoice`, `update_invoice_item`, `get_client`,
  `update_client`, `list_payments`, `get_recurring_schedule` and
  `update_recurring_schedule` report a missing record as a tool error instead of
  returning null.
- Updating or deleting a line item through another invoice's URL returns 404
  instead of 400 (update) or 403 (delete).
- MCP profile and email-template tools apply the REST limits: templates up to
  500 (subject) and 10000 (body) characters, payment terms 0-365 days, SMTP port
  1-65535, and the REST field lengths. MCP `get_email_templates` lists all 18
  placeholders, and `update_email_templates` returns the same fields.
- `/api/analytics/clients?client_id=` and MCP `get_client_lifetime_value` report
  a trashed client asked for by id instead of returning nothing.
- The S3 connection test reads the saved configuration the way backups do, so
  unusable credentials report "S3 is not configured" instead of falling back to
  ambient AWS credentials.

### Fixed

- `/api/analytics/revenue` and `/api/analytics/consolidated` answer a malformed
  `from_date` or `to_date` with 422 instead of 500.
- MCP `get_client_invoice_context` statistics covered at most the 500 newest
  invoices; they now come from the same SQL aggregates as the REST client
  analytics, including its dominant-currency rule. Its recent invoices no
  longer come back short when the client's newest documents are quotes.
- Creating a payment link again for an unchanged invoice within a day failed
  with a Stripe idempotency error, because a random value was sent with the
  same idempotency key.
- WeasyPrint 70 (clears PYSEC-2026-3940). It removed the function-style URL
  fetcher the PDF renderer used, so the renderer now uses WeasyPrint's own
  fetcher limited to `data:` URIs; `file:` and `http:` resources are still
  refused. The minimum version is now 70.
- Locked dependencies upgraded (starlette 1.6, fastapi 0.141, mcp 2.1.1,
  pydantic 2.13, pillow 12.3, urllib3 2.7); the previous lock carried 53 known
  advisories. The CI dependency audit now blocks a merge instead of warning.
- Builds are reproducible: the Docker image and CI install exactly `uv.lock`
  (`uv sync --frozen`) instead of resolving `pyproject.toml` floors afresh, and
  CI fails when the lockfile is stale. The dependency audit checks the locked
  tree.
- A failed line-item search index rebuild dropped the old index first and left
  search on the slow LIKE fallback until the next rebuild. The new index is now
  built and populated before the old one is replaced.
- `GET /mcp/status` returned 500 since the MCP 2026-07-28 upgrade (#24).
- Production emitted no application logs after startup: the in-process Alembic
  upgrade reset the root logger.
- One failing reminder or recurring schedule aborted the rest of the sweep with
  `MissingGreenlet`; each item is now re-fetched after a rollback.
- Two simultaneous payments could overpay an invoice past the overpayment guard.
- Creating an invoice for a nonexistent client retried six times and reported
  an invoice-number collision.
- A paid, partially paid, or converted document could be flipped between quote
  and invoice.
- Sent quotes were marked overdue by the nightly job.
- Each reminder bumped `updated_at`, forcing a PDF re-render on the next fetch.
- The pre-restore safety copy was a raw file copy that could miss uncheckpointed
  WAL data; it now uses the online backup API.
- MCP `add_invoice_item` raised on a missing invoice instead of returning an
  error.
- A Stripe checkout paid in a different currency than the invoice is logged and
  skipped instead of recorded against the invoice.
- Editing payment terms on an existing invoice was silently ignored.
- Clearing an optional client or profile field (email, phone, address, notes,
  app base URL) did not save; the old value came back on reload.
- Saving an invoice edit form opened before a Stripe payment arrived reverted
  the invoice to unpaid.
- Recording a payment shared the payment list's rate limit and could return 429
  after the payment was committed.
- Emptying the trash, and the nightly trash cleanup, failed for good once a
  trashed client had a recurring schedule. The schedule is now deleted with the
  client.
- Payment terms of 0 days ("due on receipt") became 30 days on invoices, quote
  conversions, and recurring invoices.
- A draft paid in full stayed "sent" with nothing due once sent, bulk-marked
  sent, or emailed. It is now marked paid.
- Editing a line item's description, unit, or order kept serving the old PDF.
- A PDF missing from disk (for example after a restore) was not regenerated,
  so downloads returned 404 and email sends failed.
- Marking an invoice paid while changing its tax in the same save left a
  balance due.
- Moving an overdue invoice's due date to today or later now returns it to
  sent.
- Tax rates outside 0-100, payment terms outside 0-365 days, and unknown
  document types were accepted from MCP tools.
- Resuming a paused recurring schedule, or restoring its trashed client,
  generated and emailed an invoice for every missed period. It now resumes at
  the next period on or after today.
- Purging a converted invoice left its quote unconvertible.
- CSV exports prefix text cells that start with `=`, `+`, `-`, `@`, tab, or
  carriage return with `'` so spreadsheets do not run them as formulas. Money
  columns are unchanged; a phone number such as `+1 555 0100` now exports as
  `'+1 555 0100`.
- The consolidated "Paid" figure on Reports included payments on draft and
  cancelled invoices.
- Selecting invoices in the list never showed the bulk action bar.
- Opening New Invoice from a client page left the required client field blank.
- Changing an invoice to Paid in the edit form recorded the "Marked paid"
  payment for the balance before the edited line items were saved.
- Editing an invoice's issue date or payment terms never recalculated its due
  date.
- Line items priced at 0 were dropped when saving an invoice.
- Payment terms of 0 days (due on receipt) were replaced with 30 in the invoice,
  client, and settings forms.
- Dates could show one day early west of UTC: recurring "Next Invoice", the top
  clients "since" year, and the default date for new invoices and payments.
- The invoice edit form warned about unsaved changes when nothing had changed.
- Deleting the last invoices on the last page left an empty page.
- Cancelling a recurring schedule edit kept the line item changes on screen.
- Hitting a rate limit showed "Request failed: 429" instead of the server's
  message.
- The reminders timezone list had no UTC entry, the default.
- The exchange rate currency list offered the separator line as a currency.
- A failed status change left the status menu showing the new status.
- The PDF opened after "Generate PDF" could be blocked as a popup.
- "Marked paid" payments were listed with their internal method name.
- Help text for API keys and invoice creation matched an older UI.

### Security

- Changing the SMTP host, port, or username, or turning TLS off, now requires
  the SMTP password in the same request, from the web UI, a bot key, or MCP.
  An API key cannot read the stored password, and could previously point it at
  a server of its choosing.
- Bot API keys no longer reach `/api/settings/payments`, so a leaked key cannot
  swap the Stripe keys and collect payments into another account.
- Restoring a backup keeps the current password and API keys, ends every
  session, and marks cached PDFs stale. A backup previously brought back its
  own password hash, sessions, and keys, reviving a changed password, a stolen
  session, or a revoked key. Expect to sign in again after a restore.
- With `TRUST_PROXY_HEADERS=true`, the client IP falls back to the last
  `X-Forwarded-For` hop, the one the proxy appended, instead of the first,
  which the client controls. The README now says to publish the port on
  `127.0.0.1` when proxy headers are trusted.
- `GET /mcp/status` no longer reports whether an MCP key exists; it needs no
  login.
- The Docker entrypoint migrates through the same path as the app: a legacy
  `invoicely.db` is renamed first, old revision ids are remapped, and a
  database that predates Alembic is refused instead of partially migrated.

## [0.3.0]

### Added

- Password change from Settings > Account. Other sessions are revoked; the
  current session stays signed in.
- Marking an invoice paid now records the outstanding balance as a payment so
  the ledger, Stripe links, and amount-due stay consistent.

### Fixed

- SMTP STARTTLS used Python's default `CERT_NONE` context, so a mail server
  certificate was never verified. It now uses `ssl.create_default_context()`.
- A stored SMTP password that failed to decrypt was sent to the server as the
  ciphertext itself. That now fails with a re-save instruction.
- Emailing an invoice joined `data_dir` to the stored `pdf_path` without
  confinement, unlike the PDF download endpoint.
- Adding a line item to a fully-paid invoice left the status as paid after the
  new total exceeded `amount_paid`.
- A concurrent Stripe webhook that raced past the external-id lookup could 500
  instead of returning the payment the unique index already recorded.
- FastAPI validation errors surfaced in the UI as `[object Object]`.
- Document title was missing for Reports, Recurring, and Email Templates.
- Package/app version still said `0.1.0` after the 0.2.0 release.

### Changed

- `CF-Connecting-IP` and `X-Forwarded-For` are ignored unless
  `TRUST_PROXY_HEADERS=true`. Set that behind Cloudflare or another proxy that
  overwrites the headers.
- Hashed MCP/bot API keys and encrypted SMTP passwords now declare column
  widths that actually fit the stored values (`hash:<salt>:<digest>` is 102
  characters; Fernet ciphertext of a long SMTP password exceeds 255).
- Logo, PDF, and backup path checks go through one `confined_file` helper that
  uses `Path.relative_to` rather than a string prefix.
- A successful login upgrades a leftover SHA-256 password hash to PBKDF2.
- Two concurrent first-run `/setup` requests can no longer create two admins.
- Client-page outstanding used the paper total and ignored partial payments.
- The record-payment modal seeded $0 because it mounted before the invoice
  balance was known.
- Fully prepaid sent invoices were still flipped to overdue.
- Production now refuses to start without `INVOICE_MACHINE_ENCRYPTION_KEY`, and
  hides `/docs` / OpenAPI.
- A failed `/auth/status` no longer dumps a first-run user onto the login page.
- S3 backup endpoints resolving to loopback or link-local addresses are refused,
  matching the SMTP SSRF guard.
- Quote-to-invoice conversion and recurring generation now commit the new
  invoice and the schedule/quote link in one transaction. A quote can convert
  only once (`uq_invoices_converted_from`).
- Reminder sweeps align to the UTC hour boundary and run once at startup, so a
  restart no longer skips the send hour.
- Purging trash no longer 500s when a recurring schedule still pointed at a
  deleted invoice.
- Removed the drifted `designdoc.md`. README is the source of truth.
- Session cookies are stored as SHA-256 digests. Leftover plaintext rows are
  upgraded on the next request. A stored digest presented as the cookie is
  rejected.
- Add-item is a JSON body, not query parameters.
- Overdue and recurring "today" use the business timezone.
- Unused frontend data stores and the no-op `hooks.server.js` are gone.
- `npm audit` high (nanoid) is patched.

## [0.2.0]

### Fixed (in this release)

- Dashboard and revenue "outstanding" totals summed the full invoice total for
  sent/overdue invoices, ignoring partial payments — a half-paid invoice was
  reported as fully owed. Both now report the balance still owed, consistent
  with A/R aging and the consolidated roll-up.
- Payments and payment links could be recorded against quotes. The UI and PDF
  already treated quotes as unpayable; the API, MCP tools and webhook path now
  enforce it too, with a clear error pointing at quote conversion.

### Added

- **Payment tracking with partial payments.** Record what clients actually pay,
  against a running balance. An invoice settles itself once payments cover the
  total, and reverts to sent or overdue if a payment is removed.
- **Accounts receivable aging.** Outstanding balances bucketed by how far past
  due, per currency, with the overdue invoices listed.
- **Hosted card payments through Stripe.** A Checkout link per invoice covering
  the outstanding balance, appearing on the PDF and in emails. Completed
  payments are reconciled through a signature-verified webhook.
- **Automated payment reminders** on a schedule of day offsets around the due
  date, sent in the business's own timezone at a chosen hour.
- **CSV export** of invoices, line items, payments and clients.
- **Quote to invoice conversion** that keeps the quote as the accepted record
  and links the two documents.
- **Per-invoice exchange rates** captured at issue time, with an opt-in
  single-currency roll-up that reports what it could not convert.
- `CONTRIBUTING.md`, `SECURITY.md`, issue and pull request templates,
  Dependabot, and an `.editorconfig`.
- A dependency-free browser smoke test (`npm run test:smoke`) that drives the
  running app and fails on any console error, plus API typedefs kept honest by
  a contract test against the serializers.

### Changed

- CI now builds the Docker image and boots it, checks formatting, runs against
  two Python versions, and audits dependencies. The coverage gate moved from
  60% to 70%.
- The in-app help was rewritten for the features above and corrected in two
  places where it described behaviour the app no longer had.
- The README was rewritten and shortened.
- Backups are now a tar archive containing the database and your uploaded
  logos. Database-only backups from earlier versions still restore.

### Fixed

- **Every PDF fetch re-rendered the document.** `updated_at`'s `onupdate`
  default is applied at flush time, always landing after the `pdf_generated_at`
  written in the same statement, so an invoice was permanently stale.
- **Distinct invoice numbers could share one PDF file.** Filename sanitization
  drops dots, so `INV.001` and `INV001` collided and one invoice's PDF could be
  served or emailed for another.
- **Recurring schedule settings were silently discarded.** The yearly month,
  quarterly month, payment instructions and auto-email options existed in the
  UI and the database but were never mapped on the model, so a schedule set to
  bill yearly in March billed in whatever month it was created.
- **Editing any recurring schedule field reset the next invoice date**, skipping
  or duplicating a billing period.
- **Restoring a backup did not apply migrations**, so a backup from an older
  release came back with missing columns.
- **Invoices marked paid before payment tracking existed reported a full balance
  due.** Migration 015 backfills them.
- Three-decimal currencies (BHD, JOD, KWD, OMR, TND) were charged as if they had
  two decimal places, undercharging by a factor of ten.
- `default_tax_rate` accepted arbitrary strings: a non-numeric value returned
  500, and `999` silently set a 999% default rate on every new invoice.
- Purging the trash left generated PDFs on disk; uploading a logo left the
  previous file behind.
- The email `From` header was assembled by string interpolation, so a comma or
  angle bracket in the display name forged or broke the address.
- Search fell back from full-text to a `LIKE` scan silently, and did not escape
  SQL wildcards in the user's query.
- Sixteen endpoints had no rate limit, including the PDF route that can trigger
  a full render.
- Restoring a backup lost your uploaded logo, because backups held only the
  database while the restored rows still referenced the file.
- The Content Security Policy only allowed the app's own bootstrap script when
  a Cloudflare header was present, so any deployment not behind Cloudflare
  served a blank page.
- The recurring schedule modal never offered its auto-email option, because it
  read SMTP status from an endpoint that does not return it.

### Security

- Stripe credentials and webhook secrets are encrypted at rest and never
  returned by the API.
- The webhook endpoint verifies an HMAC signature with a replay window before
  parsing the request body, and records each event at most once.
- Logo uploads take their file type from magic bytes rather than the supplied
  filename.

## [0.1.0]

Initial release: invoices and quotes, clients, PDF generation, recurring
schedules, tax, SMTP delivery, full-text search, backups, analytics, MCP server,
and a bot API.
