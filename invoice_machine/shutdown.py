"""Letting work that cannot be repeated finish when the app is stopped."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import ContextVar, copy_context
from typing import Any, ParamSpec, TypeVar

import anyio

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_T = TypeVar("_T")

# Together these must stay under stop_grace_period in docker-compose.yml, or the
# container is killed first.
FINISH_SECONDS = 35
WRAP_UP_SECONDS = 5

_sheltered: ContextVar[bool] = ContextVar("sheltered", default=False)


def finish_before_cancel(
    work: Callable[_P, Coroutine[Any, Any, _T]],
) -> Callable[_P, Awaitable[_T]]:
    """Hold a cancellation back until ``work`` is done, for at most FINISH_SECONDS.

    Cancelling a send does not stop the thread that talks to the mail server, so the
    message goes out unrecorded and the next start sends it again. Work still running at
    the limit is cancelled and gets WRAP_UP_SECONDS to record that.
    """

    @functools.wraps(work)
    async def sheltered(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        if _sheltered.get():
            # The outer caller is already waiting; a second wait would double the limit.
            return await work(*args, **kwargs)
        context = copy_context()
        context.run(_sheltered.set, True)
        task = asyncio.create_task(work(*args, **kwargs), context=context)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # MCP cancels a tool through anyio, which cancels again on every turn of the
            # loop and would end these waits at once.
            with anyio.CancelScope(shield=True):
                await asyncio.wait({task}, timeout=FINISH_SECONDS)
                if not task.done():
                    task.cancel()
                    await asyncio.wait({task}, timeout=WRAP_UP_SECONDS)
            if task.done() and not task.cancelled() and (error := task.exception()):
                logger.error("%s failed during shutdown: %s", work.__name__, error)
            raise

    return sheltered
