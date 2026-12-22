# Invoice Machine Bot Skill

Automate invoicing, client management, recurring billing, analytics, and more over HTTP.

## Authentication

Every request requires a Bot API Key in the `Authorization` header:

```
Authorization: Bearer im_bot_...
```

Keys are created in the web UI at **Settings > Bot API Key**. Each one is
labeled and can be rotated or revoked on its own, and its plaintext is shown
once at creation. Store it securely.

Key management lives at `/api/api-keys` and is web-session-only: a bearer token
is rejected there, so a bot cannot mint or revoke keys.

## Base URL

```
__BASE_URL__/api
```

All endpoints below are relative to this base unless noted otherwise.

## Content Type

- Send JSON bodies with `Content-Type: application/json`
- Responses are JSON unless noted (e.g. PDF download)

---

## Business Profile

### Get profile
```
GET /api/profile
```
Returns business name, address, contact info, tax defaults, payment methods, accent color, default notes, SMTP status, and email template settings.

### Update profile
```
PUT /api/profile
```
Body (all fields optional):
```json
{
  "name": "Your Name",
  "business_name": "Acme LLC",
  "address_line1": "123 Main St",
  "address_line2": "Suite 4",
  "city": "Springfield",
  "state": "IL",
  "postal_code": "62701",
  "country": "US",
  "email": "you@example.com",
  "phone": "+1-555-0100",
  "ein": "12-3456789",
  "accent_color": "#0891b2",
  "default_payment_terms_days": 30,
  "default_notes": "Thank you for your business!",
  "default_payment_instructions": "Pay via ACH or check",
  "default_currency_code": "USD",
  "theme_preference": "system",
  "default_tax_enabled": true,
  "default_tax_rate": 8.25,
  "default_tax_name": "Sales Tax",
  "payment_methods": "[...]"
}
```

### Upload logo
```
POST /api/profile/logo
Content-Type: multipart/form-data
```
Field: `file` (PNG, JPG, JPEG, GIF, or WEBP).

### Delete logo
```
DELETE /api/profile/logo
```

---

## Clients

### List clients
```
GET /api/clients?search=acme&include_deleted=false
```

### Create client
```
POST /api/clients
```
```json
{
  "name": "Jane Doe",
  "business_name": "Acme Corp",
  "address_line1": "456 Oak Ave",
  "city": "Portland",
  "state": "OR",
  "postal_code": "97201",
  "country": "US",
  "email": "jane@acme.com",
  "phone": "+1-555-0200",
  "payment_terms_days": 30,
  "notes": "Net 30, prefers email",
  "preferred_currency": "USD",
  "tax_enabled": 1,
  "tax_rate": 8.25,
  "tax_name": "Sales Tax"
}
```
`tax_enabled`: `null` = use global default, `0` = disabled, `1` = enabled.

### Get client
```
GET /api/clients/{id}
```

### Update client
```
PUT /api/clients/{id}
```
Body: same fields as create, all optional.

### Delete client (soft)
```
DELETE /api/clients/{id}
```
Returns `204`. Client moves to trash.

### Restore client
```
POST /api/clients/{id}/restore
```

---

## Invoices & Quotes

### List invoices
```
GET /api/invoices?status=draft&client_id=1&from_date=2025-01-01&to_date=2025-12-31&sort_by=issue_date&sort_dir=desc&limit=50
```
`sort_by`: `created_at` | `issue_date` | `due_date` | `client` | `invoice_number` | `total` | `status`

### List invoices (paginated)
```
GET /api/invoices/paginated?page=1&per_page=25&status=sent&document_type=invoice
```
Returns `{"items": [...], "pagination": {"page": 1, "per_page": 25, "total": 42, "total_pages": 2, "has_next": true, "has_prev": false}}`.

### List clients (paginated)
```
GET /api/clients/paginated?page=1&per_page=25&search=acme
```
Returns `{"clients": [...], "page": 1, "per_page": 25, "total": 42, "total_pages": 2, "has_next": true, "has_prev": false}`.

### Create invoice or quote
```
POST /api/invoices
```
```json
{
  "client_id": 1,
  "issue_date": "2025-06-15",
  "due_date": "2025-07-15",
  "payment_terms_days": 30,
  "currency_code": "USD",
  "notes": "Due upon receipt",
  "document_type": "invoice",
  "client_reference": "PO-4567",
  "show_payment_instructions": true,
  "selected_payment_methods": "[\"pm_id_1\",\"pm_id_2\"]",
  "invoice_number_override": "CUSTOM-001",
  "tax_enabled": true,
  "tax_rate": 8.25,
  "tax_name": "Sales Tax",
  "items": [
    {"description": "Consulting", "quantity": 10, "unit_price": 150.00, "unit_type": "hours"},
    {"description": "License fee", "quantity": 1, "unit_price": 500.00, "unit_type": "qty"}
  ]
}
```
- `document_type`: `"invoice"` (default) or `"quote"` (uses Q-YYYYMMDD-N numbering).
- `unit_type`: `"qty"` (default) or `"hours"`.
- Omit `currency_code` to use the client's `preferred_currency`, then the business default. It cannot be changed after creation.
- Omit `issue_date` to default to today. Omit `due_date` to auto-calculate from `payment_terms_days`.
- Omit `invoice_number_override` for auto-generated numbers (YYYYMMDD-N format).
- Items are optional; you can add them later.

### Get invoice
```
GET /api/invoices/{id}
```
Returns full invoice with line items.

### Update invoice
```
PUT /api/invoices/{id}
```
```json
{
  "status": "sent",
  "issue_date": "2025-06-20",
  "due_date": "2025-07-20",
  "notes": "Updated terms",
  "document_type": "invoice",
  "client_reference": "PO-9999",
  "show_payment_instructions": true,
  "selected_payment_methods": "[\"pm_id_1\"]",
  "tax_enabled": true,
  "tax_rate": 10.0,
  "tax_name": "VAT"
}
```
`status`: `draft` | `sent` | `paid` | `overdue` | `cancelled`
Note: Changing `issue_date` regenerates the invoice number.

`items` is optional. When sent, it replaces the whole list: a line with an `id` is updated, a line without one is added, and any line you leave out is deleted.
```json
{"items": [{"id": 7, "description": "Design", "quantity": 2, "unit_price": 150}, {"description": "Hosting", "unit_price": 40}]}
```

### List what happened to an invoice or quote
```
GET /api/invoices/{id}/events
```
Newest first: created, emailed, reminded, failed emails, payments, status changes, link opened, and a quote's answer. `emailed` means the mail server accepted the message, and `link_opened` can be a mail scanner; neither proves the client read it.

### Delete invoice (soft)
```
DELETE /api/invoices/{id}
```

### Restore invoice
```
POST /api/invoices/{id}/restore
```

### Bulk actions
```
POST /api/invoices/bulk
```
```json
{
  "action": "mark_paid",
  "invoice_ids": [1, 2, 3]
}
```
`action`: `mark_sent` | `mark_paid` | `delete`. Max 100 IDs per request.

### Convert a quote to an invoice
```
POST /api/invoices/{quote_id}/convert
```
```json
{"issue_date": "2025-06-20", "payment_terms_days": 30, "invoice_number_override": "CUSTOM-002"}
```
All fields optional; the body can be omitted. Returns `201` with the new draft invoice. The quote is kept, and the two are linked through `converted_to_invoice_id` and `converted_from_invoice_id`. A quote converts only once: a second attempt returns `400`.

### Duplicate an invoice or quote
```
POST /api/invoices/{id}/duplicate
```
Optional body: `{"issue_date": "2025-07-01"}` (default: today). Returns `201` with a new draft: same client, type, line items, tax, currency, payment terms, notes and payment instructions, with its own number and no payments. `client_reference` is not copied. Returns `400` if the client is in the trash.

---

## Line Items

### Add item
```
POST /api/invoices/{id}/items
```
```json
{"description": "Consulting", "quantity": 10, "unit_price": 150.00, "unit_type": "hours"}
```

### Update item
```
PUT /api/invoices/{invoice_id}/items/{item_id}
```
```json
{"description": "Updated", "quantity": 5, "unit_price": 200.00, "unit_type": "hours"}
```

### Remove item
```
DELETE /api/invoices/{invoice_id}/items/{item_id}
```

### Find past items and their latest price
```
GET /api/line-history?q=design&client_id=1&currency_code=USD&limit=8
```
All parameters are optional. Each distinct description and unit type is listed once, this client's first, at the price they were last charged. `same_client` is `false` when the price comes from another client. Only one currency is returned: the one given, else the client's, else the business default.

---

## Payments

Record what a client paid instead of setting `status` to `paid`: the invoice becomes
`paid` by itself once its payments cover the total, and part payments keep a balance.

### List payments
```
GET /api/invoices/{id}/payments
```
Returns `total`, `amount_paid`, `amount_due`, `is_partially_paid` and `payments`. Amounts are strings in the invoice's currency.

### Record a payment
```
POST /api/invoices/{id}/payments
Idempotency-Key: acme-wire-2025-07-02
```
```json
{
  "amount": "500.00",
  "payment_date": "2025-07-02",
  "method": "bank_transfer",
  "reference": "TXN-8841",
  "notes": "First half",
  "allow_overpayment": false
}
```
Only `amount` is required. Returns `201` with the same body as the list.
- Always send an `Idempotency-Key` header (8-255 characters, new for each real payment). Repeating a request with the same key returns the payment already recorded, so a retry cannot record it twice.
- More than the balance is refused with `400` unless `allow_overpayment` is `true`.
- Quotes and cancelled invoices are refused with `400`.

### Update a payment
```
PUT /api/payments/{payment_id}
```
Body: `amount`, `payment_date`, `method`, `reference`, `notes`, all optional.

### Delete a payment
```
DELETE /api/payments/{payment_id}
```
Returns `204`. An invoice this leaves short goes back to `sent` or `overdue`.

### Create a client link
```
POST /api/invoices/{id}/client-link
```
A private web page for an invoice or quote. The client needs no login to read it, download the PDF, pay by card (when online payments are on), or accept or decline a quote. Returns `{"invoice_id": 1, "url": "...", "can_pay": true, "warning": null}`; repeating the call returns the same link, which is also the document's `payment_link_url`. A draft shows "not available yet" until it is emailed or marked as sent. Returns `400` when the app base URL is not one clients can reach.

A client's answer is on the quote as `quote_response` (`accepted` or `declined`), `quote_responded_name` and `quote_responded_at`; the reason and the total they agreed to are in `GET /api/invoices/{id}/events`. Changing the quote's lines or tax withdraws the answer. Accepting does not convert the quote.

### Replace a client link
```
POST /api/invoices/{id}/client-link/replace
```
For a link that reached the wrong person. Same response. The old link stops working at once, also in emails and PDFs already sent, so confirm with the user first.

### Create an online payment link
```
POST /api/invoices/{id}/payment-link
```
The client link again, but refused unless the invoice can be paid online right now. Returns `{"invoice_id": 1, "payment_link_url": "...", "amount_due": "500.00", "currency_code": "USD", "provider": "stripe"}`. The link is permanent: repeating the call returns the same one, and it always charges the current balance.

Online payments must be turned on in the web UI, which bot keys cannot do. Returns `400` when they are off, for a quote or cancelled invoice, and when nothing is owed.

---

## PDF Generation

### Generate / regenerate PDF
```
POST /api/invoices/{id}/generate-pdf
```
Returns `{"invoice_id": 1, "invoice_number": "20250615-1", "pdf_url": "...", "generated_at": "..."}`.

### Download PDF
```
GET /api/invoices/{id}/pdf
```
Returns the PDF file directly (`application/pdf`). Auto-generates if missing or stale.

---

## Email

Requires SMTP to be configured (see SMTP Settings below).

### Send invoice email
```
POST /api/invoices/{id}/send-email
```
```json
{
  "recipient_email": "client@example.com",
  "subject": "Invoice #20250615-1",
  "body": "Please find your invoice attached."
}
```
All fields optional — defaults to client's email and saved templates. PDF is auto-generated if needed. Draft invoices are automatically marked as `sent` on success. Separate several addresses with commas.

### Send a payment reminder now
```
POST /api/invoices/{id}/send-reminder
```
For a sent or overdue invoice with a balance. This emails the client. It works with automatic reminders off.

### Preview email (template expansion)
```
POST /api/invoices/{id}/email-preview
```
```json
{
  "subject_template": "Invoice {invoice_number} from {business_name}",
  "body_template": "Hi {client_name},\n\nPlease find invoice {invoice_number} for {total}."
}
```
Returns the expanded subject and body without sending.

### Get email templates
```
GET /api/settings/email-templates
```
Returns current templates, defaults, and available placeholders:
`{invoice_number}`, `{quote_number}`, `{document_type}`, `{client_name}`, `{client_business_name}`, `{client_email}`, `{total}`, `{amount}`, `{subtotal}`, `{due_date}`, `{issue_date}`, `{your_name}`, `{business_name}`, `{payment_summary}`, `{document_link}`, `{payment_link}` (blank unless the client can pay there), `{amount_due}`, `{amount_paid}`, `{line_items}`.

### Update email templates
```
PUT /api/settings/email-templates
```
```json
{
  "email_subject_template": "Invoice {invoice_number} from {business_name}",
  "email_body_template": "Hi {client_name},\n\nAttached is invoice {invoice_number} for {total}, due {due_date}."
}
```
Set to empty string `""` to reset to defaults.

---

## SMTP Settings

### Get SMTP settings
```
GET /api/settings/smtp
```

### Update SMTP settings
```
PUT /api/settings/smtp
```
Changing `smtp_host`, `smtp_port`, `smtp_username`, or turning `smtp_use_tls` off
requires `smtp_password` in the same request.
```json
{
  "smtp_enabled": true,
  "smtp_host": "smtp.example.com",
  "smtp_port": 587,
  "smtp_username": "user@example.com",
  "smtp_password": "secret",
  "smtp_from_email": "invoices@example.com",
  "smtp_from_name": "Acme Billing",
  "smtp_use_tls": true
}
```

### Test SMTP connection
```
POST /api/settings/smtp/test
```

---

## Recurring Invoices

### List schedules
```
GET /api/recurring?client_id=1&active_only=true
```

### Create schedule
```
POST /api/recurring
```
```json
{
  "client_id": 1,
  "name": "Monthly Retainer",
  "frequency": "monthly",
  "schedule_day": 1,
  "currency_code": "USD",
  "payment_terms_days": 30,
  "notes": "Recurring monthly charge",
  "next_invoice_date": "2025-07-01",
  "tax_enabled": 1,
  "tax_rate": 8.25,
  "tax_name": "Sales Tax",
  "line_items": [
    {"description": "Monthly retainer", "quantity": 1, "unit_price": 2000.00, "unit_type": "qty"}
  ]
}
```
- `frequency`: `daily` | `weekly` | `monthly` | `quarterly` | `yearly`
- `schedule_day`: day of month (1-31) for monthly/quarterly/yearly, or day of week (0=Mon, 6=Sun) for weekly. It sets every date after the first. If omitted, it is taken from `next_invoice_date`, else 1.
- `next_invoice_date`: the first invoice date. Omit it to start on the next scheduled day.
- `schedule_month`: calendar month (1-12) for yearly schedules.
- `quarter_month`: month within each quarter (1-3) for quarterly schedules.
- `currency_code`: defaults to the client's `preferred_currency`, then the business default.
- `line_items`: an empty list is refused with `400`.
- `auto_email_enabled`: `true` emails each invoice to the client when it is generated. `email_subject_template` and `email_body_template` override the default email and take the same placeholders.

### Get schedule
```
GET /api/recurring/{id}
```

### Update schedule
```
PUT /api/recurring/{id}
```
Body: same fields as create except `client_id`, all optional. Also accepts `is_active`.
Changing only the day or month moves the next invoice within its own period, so nothing is billed twice or skipped.

### Delete schedule
```
DELETE /api/recurring/{id}
```

### Pause / resume
```
POST /api/recurring/{id}/pause
POST /api/recurring/{id}/resume
```

### Trigger now
```
POST /api/recurring/{id}/trigger
```
Creates an invoice from the schedule dated today, and emails it if `auto_email_enabled` is on. The next date only advances if it was already due. Returns `invoice_id`, `invoice_number`, `next_invoice_date` and, when emailing was attempted, `emailed` with any `email_error`.

---

## Analytics

### What needs attention
```
GET /api/analytics/attention?limit=50
```
Online payments that could not be recorded, failed emails, accepted quotes, overdue invoices, old drafts and unanswered quotes, most pressing first. Each item has a `reason` and an `action`: `send_reminder`, `send_email`, `follow_up`, `convert`, `add_email`, `review` or `open`. `total` counts everything, including items past `limit`.

For the kind `payment_unrecorded`, `amount` is what the client paid through Stripe. The owner has to refund it there or record it. The item goes away once a payment is recorded on that invoice, or after 30 days. `in_trash` means the invoice must be restored before it can be opened.

### Revenue summary
```
GET /api/analytics/revenue?from_date=2025-01-01&to_date=2025-12-31&group_by=month
```
`group_by`: `month` | `quarter` | `year`
Returns totals (invoiced, paid, received, outstanding, draft, overdue) and breakdown by period. `paid` is what has been paid on the invoices issued in the period; `received` is the payments dated in it, which is the cash-basis figure. Neither counts payments on cancelled, draft or trashed invoices, so money kept from a cancelled job has to be added by hand. The payments CSV lists the payments on cancelled and draft invoices.

### Client lifetime value
```
GET /api/analytics/clients?limit=20
GET /api/analytics/clients?client_id=1
```
Returns total invoiced, total paid, invoice counts, first/last invoice dates per client.

### Accounts-receivable aging
```
GET /api/analytics/aging
GET /api/analytics/aging?as_of=2025-06-30
```
Unpaid balances by days overdue: `current`, `1_30`, `31_60`, `61_90`, `over_90`. Totals are in `by_currency`; `invoices` lists each one, most overdue first. Balances are today's, so `as_of` changes the days overdue, not what has been paid.

### Single-currency roll-up
```
GET /api/analytics/consolidated?from_date=2025-01-01&to_date=2025-12-31
```
Every other figure is reported per currency; never add those together. This one converts using the rate stored on each invoice. Invoices without a rate are left out, so check `coverage.complete`.

---

## Export

```
GET /api/export/{kind}.csv?from_date=2025-01-01&to_date=2025-12-31
```
`kind`: `invoices` | `line_items` | `payments` | `clients`. Returns `text/csv`. Also accepts `include_deleted=true` and, for `invoices` and `line_items`, `document_type=invoice` or `quote`. The client list ignores the dates.

```
GET /api/export/books-machine.json
```
Everything, as a Books Machine import bundle.

---

## Search

```
GET /api/search?q=consulting&invoices=true&clients=true&line_items=true&limit=20
```
Full-text search (FTS5) across invoices, clients, and line items. Returns categorized results.

---

## Trash

### List trashed items
```
GET /api/trash
```
Returns items with `days_until_purge` (auto-purge after 90 days).

### Empty trash
```
POST /api/trash/empty
```
Permanently deletes all trashed items. **Irreversible.**

### Restore from trash
```
POST /api/trash/restore/{type}/{id}
```
`type`: `client` | `invoice`

---

## Typical Workflows

### Create and send an invoice
```bash
# 1. Create client (or skip if exists)
POST /api/clients
  {"business_name": "Acme Corp", "email": "billing@acme.com", "payment_terms_days": 30}

# 2. Create invoice with items
POST /api/invoices
  {"client_id": 1, "items": [{"description": "Consulting", "quantity": 10, "unit_price": 150, "unit_type": "hours"}]}

# 3. Generate PDF
POST /api/invoices/1/generate-pdf

# 4. Send via email (auto-marks as sent)
POST /api/invoices/1/send-email
```

### Set up recurring billing
```bash
# Create a monthly schedule
POST /api/recurring
  {"client_id": 1, "name": "Monthly Retainer", "frequency": "monthly", "schedule_day": 1,
    "line_items": [{"description": "Retainer", "quantity": 1, "unit_price": 2000}]}

# Invoices are created automatically. To trigger manually:
POST /api/recurring/1/trigger
```

### Check revenue
```bash
GET /api/analytics/revenue?from_date=2025-01-01&group_by=quarter
GET /api/analytics/clients?limit=10
```

---

## Error Responses

Errors return JSON with a `detail` field:
```json
{"detail": "Client not found"}
```
Common HTTP status codes: `400` (bad request), `401` (unauthorized), `404` (not found), `422` (validation error), `429` (rate limited).

## Rate Limits

Most read endpoints allow 60-120 requests/minute. Most writes allow 30-120/minute, but creating clients, invoices, converted quotes, PDFs and payment links is limited to 30-60/hour. The `Retry-After` header indicates when to retry after a `429`.

