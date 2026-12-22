"""Reusing past line items: one current price per line, per client and currency."""

from datetime import date

import pytest

from invoice_machine.database import Client
from invoice_machine.mcp import analytics_tools, client_tools, invoice_tools
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.line_history import past_line_items


async def _bill(session, client, day, lines, currency="USD", **fields):
    """An invoice with ``lines`` as (description, price) or (description, price, unit)."""
    return await InvoiceService.create_invoice(
        session,
        client_id=client.id if client else None,
        issue_date=date(2026, 1, day),
        currency_code=currency,
        items=[
            {"description": line[0], "unit_price": line[1], "unit_type": (*line, "qty")[2]}
            for line in lines
        ],
        **fields,
    )


@pytest.fixture
async def other_client(db_session, business_profile):
    client = Client(business_name="Other Co", preferred_currency="EUR")
    db_session.add(client)
    await db_session.commit()
    return client


def _brief(lines):
    return [(line["description"], line["unit_price"]) for line in lines]


async def test_each_line_is_offered_once_at_its_latest_price(
    db_session, business_profile, client_record
):
    await _bill(db_session, client_record, 2, [("Design", 150, "hours")])
    # Entered last but dated first: the date decides which price is current.
    await _bill(db_session, client_record, 1, [("design ", 90, "hours"), ("Design", 2000)])

    lines = await past_line_items(db_session, client_id=client_record.id)

    assert [(line["description"], line["unit_type"], line["unit_price"]) for line in lines] == [
        ("Design", "hours", "150.00"),
        ("Design", "qty", "2000.00"),
    ]
    assert (lines[0]["last_used"], lines[0]["times_used"]) == ("2026-01-02", 2)


async def test_a_clients_own_rate_beats_a_newer_one_from_another_client(
    db_session, business_profile, client_record, other_client
):
    await _bill(db_session, client_record, 1, [("Design", 100)])
    await _bill(db_session, other_client, 9, [("Design", 175), ("Hosting", 20)])

    lines = await past_line_items(db_session, client_id=client_record.id, currency_code="USD")

    assert _brief(lines) == [("Design", "100.00"), ("Hosting", "20.00")]
    assert [line["same_client"] for line in lines] == [True, False]
    assert lines[1]["client_name"] == "Other Co"
    # Before a client is chosen, the most recent price wins.
    assert _brief(await past_line_items(db_session, currency_code="USD"))[0] == ("Design", "175.00")


async def test_prices_never_cross_currencies(
    db_session, business_profile, client_record, other_client
):
    await _bill(db_session, client_record, 1, [("Design", 100)])
    await _bill(db_session, other_client, 1, [("Design", 80)], currency="EUR")

    assert _brief(await past_line_items(db_session, currency_code="EUR")) == [("Design", "80.00")]
    assert await past_line_items(db_session, currency_code="GBP") == []
    # Unstated, it is the currency a new document for that client would get.
    (line,) = await past_line_items(db_session, client_id=other_client.id)
    assert (line["unit_price"], line["currency_code"]) == ("80.00", "EUR")


async def test_trashed_documents_are_ignored(db_session, business_profile, client_record):
    kept = await _bill(db_session, client_record, 1, [("Design", 100)])
    trashed = await _bill(db_session, client_record, 2, [("Design", 999), ("Mistake", 1)])
    await InvoiceService.delete_invoice(db_session, trashed.id)

    (line,) = await past_line_items(db_session)

    assert (line["unit_price"], line["last_used"]) == ("100.00", kept.issue_date.isoformat())


async def test_search_matches_every_word_and_no_wildcards(
    db_session, business_profile, client_record
):
    await _bill(
        db_session,
        client_record,
        1,
        [("Website design", 1), ("Logo design", 2), ("100% cotton", 3)],
    )

    async def found(query):
        return [line["description"] for line in await past_line_items(db_session, query=query)]

    assert await found("DESIGN web") == ["Website design"]
    assert await found("%") == ["100% cotton"]
    assert await found("nothing") == []
    assert len(await past_line_items(db_session, limit=2)) == 2


async def test_mcp_finds_past_lines(mcp_db):
    client = await client_tools.create_client(name="Retainer Co")
    await invoice_tools.create_invoice(
        client_id=client["id"],
        issue_date="2026-01-31",
        items=[{"description": "Monthly retainer", "unit_price": 2000}],
    )

    (line,) = await analytics_tools.find_past_line_items("retainer", client_id=client["id"])

    assert (line["unit_price"], line["last_used"]) == ("2000.00", "2026-01-31")
