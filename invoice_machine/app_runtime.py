"""Application startup, migration, and background task orchestration."""

from __future__ import annotations

import asyncio
import io
import logging
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import IO

from fastapi import FastAPI

from invoice_machine.api.mcp import streamable_http_lifespan
from invoice_machine.config import get_settings
from invoice_machine.database import close_db
from invoice_machine.observability import run_job
from invoice_machine.runtime_schema import ensure_database_schema
from invoice_machine.utils import utc_now

logger = logging.getLogger(__name__)
settings = get_settings()

# How long to wait between rechecks while a restore is in progress.
_RESTORE_WAIT_SECONDS = 60


def _seconds_until_hour(target_hour_utc: int) -> float:
    """Return seconds until the next occurrence of the given UTC clock hour."""
    now = utc_now()
    target = now.replace(hour=target_hour_utc, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def _wait_out_restore(app: FastAPI) -> None:
    """Block while a backup restore is in progress (recheck periodically)."""
    while getattr(app.state, "restore_in_progress", False):
        await asyncio.sleep(_RESTORE_WAIT_SECONDS)


def _seconds_until_next_hour() -> float:
    """Seconds until the next UTC hour boundary (minimum 1s)."""
    now = utc_now()
    target = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return max(1.0, (target - now).total_seconds())


async def _run_hourly_task(app: FastAPI, name: str, job) -> None:
    """Run a task at each UTC hour. A failure is logged but never kills the loop."""
    while True:
        await asyncio.sleep(_seconds_until_next_hour())
        await _wait_out_restore(app)
        await run_job(app.state.jobs, name, job)


async def _run_daily_task(app: FastAPI, hour_utc: int, name: str, job) -> None:
    """Run a task daily at a given UTC hour. Waits out restores instead of
    skipping a whole day, and logs (does not propagate) failures."""
    while True:
        await asyncio.sleep(_seconds_until_hour(hour_utc))
        await _wait_out_restore(app)
        await run_job(app.state.jobs, name, job)


async def _session_cleanup_job() -> None:
    """Clean up expired sessions."""
    from invoice_machine.api.auth import run_session_cleanup

    await run_session_cleanup()


async def _scheduled_backup_job() -> None:
    """Create scheduled backups and prune old ones."""
    # Reuse the API's builder so the scheduler decrypts S3 credentials the same
    # way the manual-backup endpoint does.
    from invoice_machine.api.backup import get_backup_service
    from invoice_machine.database import BusinessProfile, async_session_maker

    async with async_session_maker() as session:
        profile = await BusinessProfile.get(session)
        if not profile or not profile.backup_enabled:
            return

        backup_service = await get_backup_service(session)
        # Snapshot + gzip + S3 upload are blocking; keep them off the event loop.
        result = await asyncio.to_thread(backup_service.create_backup, compress=True)
        await asyncio.to_thread(backup_service.cleanup_old_backups)

        # create_backup swallows S3 errors into the result so a failed upload does
        # not lose the local snapshot — but it must not be reported as a success.
        if result.get("s3_error"):
            logger.error(
                "Scheduled backup %s written locally, but the S3 upload failed: %s",
                result.get("filename"),
                result["s3_error"],
            )
        else:
            logger.info("Scheduled backup completed successfully: %s", result.get("filename"))


# A backup older than this at startup means the nightly run was missed.
_BACKUP_MAX_AGE = timedelta(hours=24)


async def _backup_catch_up_job() -> None:
    """Take the nightly backup now if the machine was off when it was due."""
    from invoice_machine.api.backup import get_backup_service
    from invoice_machine.database import BusinessProfile, async_session_maker

    async with async_session_maker() as session:
        profile = await BusinessProfile.get(session)
        if not profile or not profile.backup_enabled:
            return
        service = await get_backup_service(session)
    newest = await asyncio.to_thread(service.newest_backup_at)
    if newest is None or utc_now() - newest > _BACKUP_MAX_AGE:
        await _scheduled_backup_job()


async def _trash_cleanup_job() -> None:
    """Purge expired trash items."""
    from invoice_machine.tasks.cleanup_trash import cleanup_trash

    await cleanup_trash()


async def _overdue_check_job() -> None:
    """Mark due invoices as overdue."""
    from invoice_machine.database import async_session_maker
    from invoice_machine.service.invoices import InvoiceService

    async with async_session_maker() as session:
        count = await InvoiceService.update_overdue_invoices(session)
        if count > 0:
            logger.info("Marked %s invoices as overdue", count)


async def _recurring_invoice_job() -> None:
    """Process due recurring schedules."""
    from invoice_machine.database import async_session_maker
    from invoice_machine.service.recurring import RecurringService

    async with async_session_maker() as session:
        results = await RecurringService.process_due_schedules(session)
        if results:
            success_count = sum(1 for result in results if result.get("success"))
            logger.info(
                "Processed %s recurring schedules, %s invoices created",
                len(results),
                success_count,
            )


async def _auto_email_retry_job() -> None:
    """Resend scheduled invoices whose automatic email failed."""
    from invoice_machine.database import async_session_maker
    from invoice_machine.service import recurring

    async with async_session_maker() as session:
        await recurring.retry_failed_auto_emails(session)


# Process-local, so a restart sweeps once more that day; offsets already sent
# are recorded and skipped.
_last_reminder_sweep: date | None = None


async def _payment_reminder_job() -> None:
    """Send payment reminders once a day, at the first hourly run at or after the send hour.

    Checked hourly rather than at a fixed UTC hour so the mail lands during the
    user's working day wherever they are, and so a send hour skipped by a DST
    change or a restart is caught up the same day. One sweep per local day: a
    failed send retries tomorrow rather than hourly.
    """
    global _last_reminder_sweep
    from invoice_machine.database import BusinessProfile, async_session_maker
    from invoice_machine.service.reminders import business_now, send_due_reminders

    async with async_session_maker() as session:
        profile = await BusinessProfile.get(session)
        if not profile or not profile.reminders_enabled:
            return

        local = business_now(profile)
        send_hour = profile.reminder_send_hour if profile.reminder_send_hour is not None else 9
        if local.hour < send_hour or _last_reminder_sweep == local.date():
            return

        results = await send_due_reminders(session, today=local.date())
        _last_reminder_sweep = local.date()
        if results:
            sent = sum(1 for result in results if result.get("success"))
            failed = len(results) - sent
            logger.info("Payment reminders: %s sent, %s failed", sent, failed)


async def _rebuild_search_indexes() -> None:
    """Rebuild FTS indexes on startup when required."""
    from invoice_machine.database import async_session_maker
    from invoice_machine.service.search import SearchService

    async with async_session_maker() as session:
        reindex_result = await SearchService.reindex_fts(session)
        if reindex_result.get("skipped"):
            logger.info("FTS rebuild skipped: %s", reindex_result.get("reason", "no data"))
        elif reindex_result.get("error"):
            logger.warning("FTS rebuild error: %s", reindex_result.get("error"))
        elif reindex_result.get("rebuilt"):
            logger.info(
                "FTS rebuild complete: %s invoices, %s clients, %s line items indexed",
                reindex_result.get("invoices_indexed", 0),
                reindex_result.get("clients_indexed", 0),
                reindex_result.get("line_items_indexed", 0),
            )


def _acquire_scheduler_lock() -> IO[str] | None:
    """Acquire a single-instance lock so only one process runs the scheduler.

    Returns the open file handle (which must be kept alive to hold the lock) or
    None if another process already holds it. Best-effort; on platforms without
    fcntl the scheduler simply runs.
    """
    try:
        import fcntl
    except ImportError:
        # No advisory locking available; run unconditionally. StringIO is a
        # closeable stand-in so the shutdown path stays uniform.
        return io.StringIO()

    lock_path = settings.data_dir / "scheduler.lock"
    handle = open(lock_path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


async def _run_scheduler(app: FastAPI) -> None:
    """Catch up on jobs missed while the app was down, then run the periodic loops.

    In the background because these jobs send mail and upload backups: awaited in the
    lifespan, one unresponsive mail server kept the port closed. The loops start only
    afterwards, since a loop and its catch-up run overlapping would send the same
    reminder or bill the same period twice.
    """
    for name, job in (
        ("Overdue check", _overdue_check_job),
        ("Recurring invoices", _recurring_invoice_job),
        ("Payment reminders", _payment_reminder_job),
        ("Backup catch-up", _backup_catch_up_job),
    ):
        # The app already serves requests, so a restore can start at any time.
        await _wait_out_restore(app)
        await run_job(app.state.jobs, name, job)

    # Not gather: cancelled, it returns at the first loop to stop, without waiting for
    # one that is finishing an email.
    async with asyncio.TaskGroup() as loops:
        for loop in (
            _run_hourly_task(app, "Session cleanup", _session_cleanup_job),
            _run_daily_task(app, 0, "Scheduled backup task", _scheduled_backup_job),
            _run_daily_task(app, 3, "Trash cleanup task", _trash_cleanup_job),
            # Hourly, so an invoice turns overdue as the business's own day begins
            # rather than up to a day later.
            _run_hourly_task(app, "Overdue check task", _overdue_check_job),
            _run_daily_task(app, 2, "Recurring invoice task", _recurring_invoice_job),
            _run_hourly_task(app, "Auto-email retry task", _auto_email_retry_job),
            # Hourly, because the send time is the user's local hour rather than
            # a fixed UTC one. The job itself decides whether this hour qualifies.
            _run_hourly_task(app, "Payment reminder task", _payment_reminder_job),
        ):
            loops.create_task(loop)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan manager."""
    logger.info("Starting Invoice Machine...")
    from invoice_machine.crypto import require_production_encryption_key

    require_production_encryption_key()
    logger.info("Running database migrations...")
    await ensure_database_schema(apply_migrations=True)
    logger.info("Database initialized.")

    logger.info("Rebuilding FTS search indexes...")
    try:
        await _rebuild_search_indexes()
    except Exception as exc:
        logger.warning("FTS rebuild failed (non-fatal): %s", exc, exc_info=True)

    scheduler: asyncio.Task | None = None
    scheduler_lock = _acquire_scheduler_lock()
    if scheduler_lock is None:
        logger.warning(
            "Another process holds the scheduler lock; background tasks will not "
            "run in this worker (expected with multiple workers)."
        )
    else:
        app.state.scheduler_active = True
        logger.info("Starting background tasks...")
        # Only under the lock: a second worker would double-generate recurring
        # invoices.
        scheduler = asyncio.create_task(_run_scheduler(app))
    logger.info("Invoice Machine ready! Listening on port %s", settings.port)

    # MCP Streamable HTTP needs a running session manager for the app's lifetime.
    async with streamable_http_lifespan():
        yield

    if scheduler is not None:
        scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass
    if scheduler_lock is not None and hasattr(scheduler_lock, "close"):
        scheduler_lock.close()
    await close_db()
