"""Three-decimal tax rates, invoice activity, quote responses and client links.

DECIMAL(5,2) read a stored 8.875 back as 8.88, so editing any field of an invoice
recomputed its tax at the wrong rate. SQLite kept the exact value on every invoice
created through the API, so widening the column is enough to recover those.
Profile, client and schedule rates saved through a rounded form cannot be
recovered. Totals are deliberately not recomputed: issued documents stay as sent.

The PDF template lost line items under its footer, and cached files keep the
damage, so every cached PDF is marked for re-rendering on next use.

Two rules that are new in this version would otherwise act on old invoices the moment
it starts: clients no longer see a draft that was never sent, and reminders go to the
client's current address. Drafts whose link was already shared stay visible, and
reminders that passed while an invoice had no usable address are not sent in arrears.

Revision ID: 024_delivery_record
Revises: 023_enforce_not_null
Create Date: 2026-12-22

"""

import json
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from alembic import op

revision: str = "024_delivery_record"
down_revision: str | None = "023_enforce_not_null"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TAX_COLUMNS = {
    "business_profile": ("default_tax_rate", False),
    "clients": ("tax_rate", True),
    "invoices": ("tax_rate", False),
    "recurring_schedules": ("tax_rate", True),
}


def _trigger_sql(conn: sa.Connection, table: str) -> dict[str, str]:
    rows = conn.execute(
        sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t"),
        {"t": table},
    )
    return {row.name: row.sql for row in rows}


def _retype_tax_rates(old: sa.types.TypeEngine, new: sa.types.TypeEngine) -> None:
    conn = op.get_bind()
    for table, (column, nullable) in _TAX_COLUMNS.items():
        # The rebuild drops the table's triggers, including the FTS sync ones.
        triggers = _trigger_sql(conn, table)
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(column, existing_type=old, type_=new, existing_nullable=nullable)
        for sql in triggers.values():
            conn.exec_driver_sql(sql)
        missing = triggers.keys() - _trigger_sql(conn, table).keys()
        if missing:
            raise RuntimeError(f"Triggers on {table} were not restored: {sorted(missing)}")


# The one address the previous version could send to, and the offsets it used when none
# were set. Copied: a migration must not change when the app's own rules do.
_OLD_ADDRESS = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
_OLD_DEFAULT_OFFSETS = (-3, 1, 7, 14)


def _offsets(stored: str | None) -> set[int]:
    """Reminder offsets from their JSON column; unreadable ones count as none."""
    try:
        parsed = json.loads(stored or "[]")
    except ValueError:
        return set()
    values = parsed if isinstance(parsed, list) else []
    return {int(value) for value in values if isinstance(value, int | float)}


def _business_today(timezone: str | None) -> date:
    try:
        zone = ZoneInfo(timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    return datetime.now(UTC).astimezone(zone).date()


def _skip_reminders_never_sendable(conn: sa.Connection) -> None:
    """Mark reminders that came due while an invoice had no usable address as sent.

    The previous version read only the address copied onto the invoice, so one without a
    usable copy was never chased. This one also finds the client's current address and
    accepts several, and would mail all those clients on first start, however old the
    invoice. The next offset still goes out.
    """
    profile = conn.execute(
        sa.text(
            "SELECT reminder_offsets, business_timezone FROM business_profile "
            "WHERE reminders_enabled = 1"
        )
    ).first()
    if profile is None:
        return
    offsets = _offsets(profile.reminder_offsets) or set(_OLD_DEFAULT_OFFSETS)
    today = _business_today(profile.business_timezone)

    owed = conn.execute(
        sa.text(
            "SELECT id, client_email, due_date, reminders_sent FROM invoices "
            "WHERE document_type = 'invoice' AND status IN ('sent', 'overdue') "
            "AND due_date IS NOT NULL AND COALESCE(amount_paid, 0) < total"
        )
    ).fetchall()
    for invoice in owed:
        if _OLD_ADDRESS.fullmatch((invoice.client_email or "").strip()):
            continue
        elapsed = (today - date.fromisoformat(str(invoice.due_date)[:10])).days
        sent = _offsets(invoice.reminders_sent)
        passed = {offset for offset in offsets if offset <= elapsed}
        if passed <= sent:
            continue
        # last_reminder_sent_at stays as it is: nothing was sent.
        conn.execute(
            sa.text("UPDATE invoices SET reminders_sent = :sent WHERE id = :id"),
            {"sent": json.dumps(sorted(sent | passed)), "id": invoice.id},
        )


def upgrade() -> None:
    _retype_tax_rates(sa.DECIMAL(5, 2), sa.DECIMAL(6, 3))

    op.add_column(
        "business_profile",
        sa.Column("client_links_enabled", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("invoices", sa.Column("first_sent_at", sa.DateTime(), nullable=True))
    op.add_column("invoices", sa.Column("quote_response", sa.String(10), nullable=True))
    op.add_column("invoices", sa.Column("quote_responded_at", sa.DateTime(), nullable=True))
    op.add_column("invoices", sa.Column("quote_responded_name", sa.String(255), nullable=True))
    op.add_column("recurring_schedules", sa.Column("last_period_date", sa.Date(), nullable=True))

    op.create_table(
        "invoice_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "invoice_id",
            sa.Integer(),
            sa.ForeignKey("invoices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("type", sa.String(30), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("idx_invoice_events_invoice", "invoice_events", ["invoice_id", "created_at"])

    conn = op.get_bind()
    # Every UPDATE below fires the search index's trigger, and an index out of step with
    # its table fails that with "database disk image is malformed". The app would not
    # start, over something a rebuild repairs.
    if sa.inspect(conn).has_table("invoices_fts"):
        op.execute("INSERT INTO invoices_fts(invoices_fts) VALUES('rebuild')")

    # A link on a draft used to work and its card said to share it. Unsent drafts are now
    # hidden from clients, so count these as sent when the link was made. That is the one
    # guess here: if the draft was not shared, only its owner has the link.
    op.execute(
        "UPDATE invoices SET first_sent_at = COALESCE(payment_link_created_at, created_at) "
        "WHERE status = 'draft' AND payment_link_id IS NOT NULL"
    )
    _skip_reminders_never_sendable(conn)

    # Events hold only what the database already knows. When an old invoice was emailed
    # was never recorded, so no such event is invented for it.
    op.execute(
        "INSERT INTO invoice_events (invoice_id, type, created_at) "
        "SELECT id, 'created', created_at FROM invoices"
    )
    op.execute(
        "INSERT INTO invoice_events (invoice_id, type, detail, created_at) "
        "SELECT p.invoice_id, 'payment_recorded', "
        "json_object('amount', printf('%.2f', p.amount), 'currency_code', p.currency_code, "
        "'payment_date', p.payment_date), p.created_at "
        "FROM payments p JOIN invoices i ON i.id = p.invoice_id"
    )
    op.execute(
        "INSERT INTO invoice_events (invoice_id, type, created_at) "
        "SELECT id, 'reminder_sent', last_reminder_sent_at FROM invoices "
        "WHERE last_reminder_sent_at IS NOT NULL"
    )

    op.execute("UPDATE invoices SET pdf_generated_at = NULL")


def downgrade() -> None:
    op.drop_index("idx_invoice_events_invoice", table_name="invoice_events")
    op.drop_table("invoice_events")
    op.drop_column("recurring_schedules", "last_period_date")
    for column in ("quote_responded_name", "quote_responded_at", "quote_response"):
        op.drop_column("invoices", column)
    op.drop_column("invoices", "first_sent_at")
    op.drop_column("business_profile", "client_links_enabled")
    _retype_tax_rates(sa.DECIMAL(6, 3), sa.DECIMAL(5, 2))
