"""MCP prompts: user-invoked starting points for the common jobs.

Each one leaves the irreversible step to the user: none tell the model to send
anything on its own initiative, because sending cannot be taken back.
"""

from __future__ import annotations

from .context import mcp


@mcp.prompt(
    name="draft_invoice",
    title="Draft an invoice",
    description="Draft a new invoice for a client, matching their past invoices.",
)
def draft_invoice(client: str, work: str = "") -> str:
    """Draft an invoice, using the client's history to match rates and wording."""
    described = f" The work to bill: {work}." if work.strip() else ""
    return (
        f"Draft a new invoice for {client}.{described}\n\n"
        "Before writing it:\n"
        f"1. Find {client} with the search or list_clients tool, and confirm you "
        "have the right one if several match.\n"
        "2. Call get_client_invoice_context for their recent invoices, and match "
        "the rates, line-item wording, currency, and payment terms they have "
        "been billed with before.\n"
        "3. Check the business profile for defaults where the client has none.\n\n"
        "Then create the invoice as a draft and show me what you have written. "
        "Do not email it - I will review it first."
    )


@mcp.prompt(
    name="chase_overdue",
    title="Chase overdue invoices",
    description="Review what is overdue and propose reminders, without sending.",
)
def chase_overdue() -> str:
    """Triage the overdue list and propose what to send."""
    return (
        "Help me chase what I am owed.\n\n"
        "1. Call get_needs_attention for the overdue invoices, when each was last "
        "reminded, emails that failed, and clients with no email address. Read "
        "invoices://outstanding too for what is owed but not late yet.\n"
        "2. Group what is overdue by client and tell me: who owes what, how many "
        "days late each invoice is, when I last chased it, and the total overdue "
        "per currency.\n"
        "3. Say which ones you would remind now, leaving out any reminded in the "
        "last few days, and which need an email address or a retry first.\n\n"
        "Do not send anything. Show me the list, and I will tell you which "
        "reminders to send."
    )


@mcp.prompt(
    name="month_end_summary",
    title="Month-end summary",
    description="Summarise revenue, outstanding balances, and top clients.",
)
def month_end_summary(period: str = "") -> str:
    """Pull the numbers for a month-end review."""
    window = period.strip() or "the month just ended"
    return (
        f"Give me a month-end summary for {window}.\n\n"
        "Use get_revenue_summary for the period, and get_client_lifetime_value "
        "for the top clients. Report:\n"
        "- Total invoiced and total paid, per currency\n"
        "- What is still outstanding, and how much of it is overdue\n"
        "- The largest clients by amount paid in the period\n"
        "- Anything that looks off: an unusually quiet month, a client who has "
        "stopped paying, invoices left sitting in draft\n\n"
        "Keep it short. Lead with the numbers, then anything I should act on."
    )
